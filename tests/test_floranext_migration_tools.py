import contextlib
import copy
import csv
import hashlib
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location('floranext_migration_tools', ROOT/'migration-tools/floranext/migrate.py')
tools = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tools)


class MigrationToolsTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.package = self.root/'run'
        self.mapping = {'account_id':'Account','customer_id':'Customer','due':'Due','credit':'Credit',
                        'late_fees':'Fees','due_basis':'gross_due_including_late_fees'}
        self.raw = self.root/'balances.csv'
        self.raw.write_text('Account,Customer,Due,Credit,Fees,Other\n'
                            '001,101,105.00,0.00,5.00,keep me\n'
                            '002,102,0.00,20.00,0.00,credit\n'
                            '003,103,0.00,0.00,0.00,settled\n')
        tools.initialize(self.package,'shop','source-instance','USD',2,'2026-11-20T18:00:00-05:00',3,'America/New_York')
        self.capture = tools.capture(self.package,self.raw,'account_balances',True)
        tools.normalize_balances(self.package,self.capture['file_id'],self.mapping)
        self.source = tools.load_json(self.package/'normalized/source-balances.json')
        self.target = copy.deepcopy(self.source)
        for row in self.target['accounts']:
            row['account_id'] = 'customer:'+row['source_customer_id']
            row['source_customer_ids'] = [row['source_customer_id']]

    def tearDown(self):
        self.temp.cleanup()

    def test_clean_accounts_match_automatically_without_individual_approvals(self):
        result = tools.reconcile(self.package,self.target)
        self.assertEqual(result['status'],'passed')
        self.assertEqual(result['passed_accounts'],3)
        self.assertEqual(result['exceptions'],[])
        self.assertEqual(result['totals']['source'],result['totals']['target'])
        self.assertEqual(self.source['accounts'][0]['account_id'],'001')

    def test_large_clean_migration_needs_no_manual_row_decisions(self):
        raw=self.root/'many.csv'
        with raw.open('w',newline='') as stream:
            writer=csv.writer(stream);writer.writerow(['Account','Customer','Due','Credit','Fees'])
            for i in range(2000):writer.writerow([f'A{i}',str(i),'10.01','0.01','0.00'])
        package=self.root/'large-run'
        tools.initialize(package,'shop','source-instance','USD',2,'2026-11-20T18:00:00-05:00',2000,'America/New_York')
        captured=tools.capture(package,raw,'account_balances',True)
        tools.normalize_balances(package,captured['file_id'],self.mapping)
        target=tools.load_json(package/'normalized/source-balances.json')
        for row in target['accounts']:
            row['source_customer_ids']=[row['source_customer_id']]
            row['account_id']='customer:'+row['source_customer_id']
        result=tools.reconcile(package,target)
        self.assertEqual((result['status'],result['passed_accounts'],result['exceptions']),('passed',2000,[]))

    def test_offsetting_one_cent_errors_do_not_pass_aggregate_parity(self):
        self.target['accounts'][0]['due_minor'] += 1
        self.target['accounts'][0]['net_minor'] += 1
        self.target['accounts'][2]['due_minor'] += 1
        self.target['accounts'][2]['net_minor'] += 1
        self.target['accounts'][0]['due_minor'] -= 2
        self.target['accounts'][0]['net_minor'] -= 2
        result = tools.reconcile(self.package,self.target)
        self.assertEqual(result['totals']['source'],result['totals']['target'])
        self.assertEqual(result['status'],'blocked')
        self.assertEqual(len(result['exceptions']),2)

    def test_equal_net_does_not_hide_different_credit_and_due(self):
        row=self.target['accounts'][0]
        row['due_minor'] += 100
        row['credit_minor'] += 100
        result=tools.reconcile(self.package,self.target)
        self.assertEqual(result['status'],'blocked')
        self.assertEqual(result['accounts'][0]['differences']['net_minor'],0)

    def test_missing_zero_account_fails_even_when_totals_match(self):
        self.target['accounts'].pop()
        self.target['expected_accounts']=2
        self.assertEqual(tools.reconcile(self.package,self.target)['status'],'blocked')

    def test_extra_zero_target_account_fails(self):
        self.target['accounts'].append({'account_id':'customer:999','due_minor':0,'credit_minor':0,'net_minor':0})
        self.target['expected_accounts']=4
        self.assertEqual(tools.reconcile(self.package,self.target)['exceptions'][0]['reasons'],['unexpected_target_account'])

    def test_never_assumes_equal_account_ids_mean_equal_people(self):
        for original, target in zip(self.source['accounts'],self.target['accounts']):
            target['account_id']=original['account_id']
            target.pop('source_customer_ids')
        self.assertEqual(tools.reconcile(self.package,self.target)['status'],'blocked')
        links=[{'source_account_id':r['account_id'],'target_account_id':r['account_id']} for r in self.source['accounts']]
        self.assertEqual(tools.reconcile(self.package,self.target,links)['status'],'passed')

    def test_many_source_accounts_cannot_share_target_mapping(self):
        links=[{'source_account_id':r['account_id'],'target_account_id':'customer:101'} for r in self.source['accounts']]
        with self.assertRaises(tools.MigrationError):tools.reconcile(self.package,self.target,links)

    def test_ambiguous_customer_crosswalk_fails(self):
        self.target['accounts'][1]['source_customer_ids']=['101']
        with self.assertRaises(tools.MigrationError):tools.reconcile(self.package,self.target)

    def test_cutoff_tenant_currency_and_precision_cannot_be_mixed(self):
        for field, value in [('tenant_id','different'),('cutoff_at','2026-11-21T23:00:00+00:00'),
                             ('currency','CAD'),('source_instance_key','other'),('minor_unit_digits',0)]:
            with self.subTest(field=field):
                changed=copy.deepcopy(self.target);changed[field]=value
                with self.assertRaises(tools.MigrationError):tools.reconcile(self.package,changed)

    def test_missing_fee_component_is_exception(self):
        self.target['accounts'][0].pop('late_fees_minor')
        result=tools.reconcile(self.package,self.target)
        self.assertIn('missing_component:late_fees_minor',result['exceptions'][0]['reasons'])

    def test_incomplete_snapshot_unknown_balance_and_duplicate_ids_fail(self):
        for mode in ['incomplete','count','unknown','duplicate','bool','float']:
            with self.subTest(mode=mode):
                value=copy.deepcopy(self.target)
                if mode=='incomplete':value['coverage_complete']=False
                if mode=='count':value['expected_accounts']=4
                if mode=='unknown':value['accounts'][0]['unresolved_balance']=True
                if mode=='duplicate':value['accounts'][1]['account_id']=value['accounts'][0]['account_id']
                if mode=='bool':value['accounts'][0]['due_minor']=True
                if mode=='float':value['accounts'][0]['due_minor']=10500.0
                with self.assertRaises(tools.MigrationError):tools.reconcile(self.package,value)

    def test_money_is_exact_and_never_invents_blank_zero(self):
        for value in ['',None,True,1.005,'1.005','$1.00','NaN','1e2','1,00.00']:
            with self.subTest(value=value):
                with self.assertRaises(tools.MigrationError):tools.minor(value,2)
        self.assertEqual(tools.minor('1,234.56',2),123456)
        self.assertEqual(tools.minor('12',0),12)
        self.assertEqual(tools.minor('12.345',3),12345)

    def test_changed_raw_or_normalized_file_fails_before_staging(self):
        normalized=self.package/'normalized/source-balances.json'
        normalized.write_text(normalized.read_text().replace('10500','10501'))
        output=self.root/'never-created.sqlite'
        with self.assertRaises(tools.MigrationError):tools.stage(self.package,output)
        self.assertFalse(output.exists())

    def test_changed_raw_capture_fails_integrity(self):
        manifest=tools.manifest(self.package)
        path=tools.safe_path(self.package,manifest['files'][0]['path'])
        path.write_text(path.read_text()+'extra')
        with self.assertRaises(tools.MigrationError):tools.validate(self.package)

    def test_snapshot_policy_has_no_balance_override(self):
        value=tools.manifest(self.package)
        value['verification_policy']['balance_tolerance_minor_units']=1
        tools.write_json(self.package/'manifest.json',value)
        with self.assertRaises(tools.MigrationError):tools.validate(self.package)
        # POLICY is not shared with JSON-loaded metadata.
        self.assertEqual(tools.POLICY['balance_tolerance_minor_units'],0)

    def test_capture_retains_unknown_fields_and_is_idempotent(self):
        file=self.root/'customers.csv'
        file.write_text('ID,Customer Notes,Unknown Field\n0001,original notes,kept\n')
        first=tools.capture(self.package,file,'customers')
        second=tools.capture(self.package,file,'customers')
        self.assertEqual(second,{'status':'unchanged','file_id':first['file_id']})
        output=self.root/'history.sqlite'
        tools.stage(self.package,output)
        with sqlite3.connect(output) as db:
            raw=json.loads(db.execute("SELECT original_json FROM source_records WHERE kind='customers'").fetchone()[0])
            self.assertEqual(raw,{'ID':'0001','Customer Notes':'original notes','Unknown Field':'kept'})
            self.assertEqual(db.execute("SELECT value FROM migration_meta WHERE key='archive_kind'").fetchone()[0],
                             'floranext_preservation_not_pos_database')
            self.assertEqual(db.execute('SELECT count(*) FROM opening_balance_evidence').fetchone()[0],3)
            self.assertEqual(db.execute('PRAGMA integrity_check').fetchone()[0],'ok')
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='orders'").fetchone())
        checksum=tools.file_digest(output)
        with self.assertRaises(tools.MigrationError):tools.stage(self.package,output)
        self.assertEqual(checksum,tools.file_digest(output))

    def test_capture_refuses_secret_fields_session_links_and_malformed_csv(self):
        examples=['ID,password\n1,secret\n','ID,Info\n1,https://example.test/key/'+'a'*64+'\n',
                  'ID,ID\n1,2\n','ID,Other\n1\n','ID,Other\n1,2,3\n']
        for i,content in enumerate(examples):
            file=self.root/f'bad{i}.csv';file.write_text(content)
            with self.subTest(i=i):
                with self.assertRaises(tools.MigrationError):tools.capture(self.package,file,'customers')

    def test_json_duplicate_keys_nonfinite_and_traversal_refused(self):
        for i, content in enumerate(['[{"ID":1,"ID":2}]','[{"ID":NaN}]']):
            file=self.root/f'bad{i}.json';file.write_text(content)
            with self.assertRaises((tools.MigrationError,ValueError)):tools.capture(self.package,file,'customers')
        with self.assertRaises(tools.MigrationError):tools.safe_path(self.package,'../other')
        linked=self.package/'link';linked.symlink_to(self.raw)
        with self.assertRaises(tools.MigrationError):tools.safe_path(self.package,'link')

    def test_new_balance_capture_invalidates_old_snapshot(self):
        other=self.root/'next.csv';other.write_text(self.raw.read_text().replace('105.00','106.00'))
        tools.capture(self.package,other,'account_balances',True)
        with self.assertRaises(tools.MigrationError):tools.validate(self.package)

    def test_cli_returns_blocked_and_preserves_existing_report(self):
        row=self.target['accounts'][0];row['due_minor']+=1;row['net_minor']+=1
        target=self.root/'target.json';tools.write_json(target,self.target)
        report=self.root/'report.json'
        args=['reconcile',str(self.package),'--target',str(target),'--output',str(report)]
        with contextlib.redirect_stdout(io.StringIO()),contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(tools.main(args),2)
            checksum=tools.file_digest(report)
            self.assertEqual(tools.main(args),1)
            self.assertEqual(tools.file_digest(report),checksum)

    def test_cli_validate_does_not_claim_target_parity(self):
        output=io.StringIO()
        with contextlib.redirect_stdout(output):self.assertEqual(tools.main(['validate',str(self.package)]),0)
        self.assertEqual(json.loads(output.getvalue())['target_parity'],'not_checked')

    def test_outputs_cannot_be_created_in_source_checkout(self):
        with self.assertRaises(tools.MigrationError):tools.private_output(ROOT/'migration-tools/private-run')

    def test_pos_export_uses_real_ledger_and_preserves_database_bytes(self):
        database=self.root/'frozen.sqlite'
        with sqlite3.connect(database) as db:
            db.executescript((ROOT/'src/schema.sql').read_text())
            db.execute('ALTER TABLE orders ADD COLUMN is_draft INTEGER NOT NULL DEFAULT 0')
            db.execute("INSERT INTO customers(customer_id,name,email) VALUES (1,'Fictional','sample@example.test')")
            db.execute("INSERT INTO orders(entity_id,increment_id,customer_id,source,grand_total,total_paid,created_at) "
                       "VALUES (1,'1001-HA',1,'clone',105,0,'2026-11-20 12:00:00')")
            db.execute('CREATE TABLE imported_customer_ids(source_id INTEGER PRIMARY KEY,customer_id INTEGER)')
            db.execute('INSERT INTO imported_customer_ids VALUES (101,1)')
            db.execute('CREATE TABLE store_credit_entries(customer_id INTEGER,cents INTEGER)')
            db.executemany('INSERT INTO store_credit_entries VALUES (1,?)',[(3000,),(-500,)])
        db.close()
        checksum=tools.file_digest(database)
        result=tools.export_pos(self.package,database,'USD')
        self.assertEqual(tools.file_digest(database),checksum)
        self.assertEqual(result['accounts'][0]['due_minor'],10500)
        self.assertEqual(result['accounts'][0]['credit_minor'],2500)
        self.assertEqual(result['accounts'][0]['net_minor'],8000)
        self.assertEqual(result['accounts'][0]['source_customer_ids'],['101'])
        Path(str(database)+'-wal').write_bytes(b'pending')
        with self.assertRaises(tools.MigrationError):tools.export_pos(self.package,database,'USD')

    def test_pos_export_refuses_unknown_archived_balance(self):
        database=self.root/'unknown.sqlite'
        with sqlite3.connect(database) as db:
            db.executescript((ROOT/'src/schema.sql').read_text())
            db.execute('ALTER TABLE orders ADD COLUMN is_draft INTEGER NOT NULL DEFAULT 0')
            db.execute("INSERT INTO customers(customer_id,name) VALUES (1,'Fictional')")
            db.execute("INSERT INTO orders(entity_id,increment_id,customer_id,source,grand_total,payment_method,created_at) "
                       "VALUES (1,'1001-HA',1,'archive',100,'house_account','2026-11-20 12:00:00')")
        db.close()
        with self.assertRaises(tools.MigrationError):tools.export_pos(self.package,database,'USD')


if __name__=='__main__':
    unittest.main()
