"""Manual synthetic benchmark; never connects to a shop database.

Run from a checkout: python tests/benchmark_pos_reads.py [--repo OTHER_CHECKOUT]
Requires the normal test dependencies. Output hashes allow comparing exact payloads.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import sys
from time import perf_counter


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repo',type=Path,default=Path(__file__).resolve().parents[1])
    args=parser.parse_args()
    root=args.repo.resolve()
    sys.path[:0]=[str(root),str(root/'tests')]
    os.chdir(root)
    from test_locations import LocationTest
    fixture=LocationTest('runTest');fixture.setUp()
    try:
        pos=fixture.main
        with pos.get_rw() as db:
            db.executemany('INSERT INTO customers(customer_id,name,email) VALUES(?,?,?)',
                           [(i,f'Customer {i:04}',f'customer{i}@example.test') for i in range(1,1001)])
            db.executemany('''INSERT INTO orders(entity_id,increment_id,customer_id,created_at,currency,
                grand_total,base_grand_total,total_paid,tax,source,payment_method)
                VALUES(?,?,?,'2026-11-20 10:00:00','USD',107,107,?,7,'archive',?)''',
                [(i,str(i)+'-HA' if i%3==0 else str(i),999 if i%4==0 else i%1000+1,
                  0 if i%3==0 else 107,'house account' if i%3==0 else 'cash') for i in range(2,12788)])
            db.executemany("INSERT INTO order_items(entity_id,line_no,name,qty,price,row_total) VALUES(?,1,'Arrangement',1,100,100)",
                           [(i,) for i in range(2,12788)])
            db.executemany('INSERT INTO payments(entity_id,method,amount,raw) VALUES(?,?,?,?)',
                [(i,'recorded',0,'House account') if i%3==0 else (i,'cash',107,'Captured amount of $107.00 cash.')
                 for i in range(2,12788)])
            db.executemany('INSERT INTO report_sales_tax(data) VALUES(?)',
                [(json.dumps({'Order #':str(i)+'-HA' if i%3==0 else str(i),'Grand Total':'107.00','Tax':'7.00'}),)
                 for i in range(2,12788)])
        token=fixture.staff.CURRENT.set(pos.current_staff(fixture.owner.cookies.get(pos.COOKIE)))
        try:
            daily={'from':'2026-11-23','to':'2026-11-23'}
            cases=[('customers_cold',lambda:pos.customer_history({})),
                   ('large_profile_cold',lambda:pos.customer_history({},cid=999)),
                   ('other_profile',lambda:pos.customer_history({},cid=998)),
                   ('large_profile_revisit',lambda:pos.customer_history({},cid=999)),
                   ('accounting_first',lambda:pos._financial_report('reconciliation',daily)),
                   ('accounting_activity',lambda:pos._financial_report('recorded-activity',daily)),
                   ('house_accounts_after_accounting',lambda:pos._financial_report('accounts-receivable',{})),
                   ('house_accounts_repeat',lambda:pos._financial_report('accounts-receivable',{})),
                   ('house_accounts_sort',lambda:pos._financial_report('accounts-receivable',{'sort':'name','dir':'ASC'})),
                   ('house_ticket_warm',lambda:pos.order_detail(3))]
            output=[]
            for label,callback in cases:
                started=perf_counter();payload=callback();elapsed=perf_counter()-started
                output.append({'screen':label,'seconds':round(elapsed,4),
                               'payload_sha256':sha256(json.dumps(payload,sort_keys=True,default=str).encode()).hexdigest()})
            pos.CUSTOMER_DIRECTORY.close()
            started=perf_counter();payload=pos.order_detail(3)
            output.append({'screen':'house_ticket_cold','seconds':round(perf_counter()-started,4),
                           'payload_sha256':sha256(json.dumps(payload,sort_keys=True,default=str).encode()).hexdigest()})
            print(json.dumps({'synthetic_orders':12787,'synthetic_customers':1000,'results':output},indent=2))
        finally:
            fixture.staff.CURRENT.reset(token)
            pos.CUSTOMER_DIRECTORY.close()
    finally:
        fixture.doCleanups()


if __name__=='__main__':main()
