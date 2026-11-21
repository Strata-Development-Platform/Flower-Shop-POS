"""Delivery evidence immutability, shared report access and weekly grid boundaries."""
import base64
from datetime import date
from io import BytesIO
import unittest
from unittest.mock import patch
from uuid import uuid4

from PIL import Image
from app import timeclock as tc, timeclock_grid
import test_locations as fixtures


class GridTests(unittest.TestCase):
    def card(self, started, ended, breaks=(), **values):
        return dict(id=1, worker=7, name='<Worker>', location_name='Main shop',
                    started=tc.timestamp(started), ended=tc.timestamp(ended) if ended else None,
                    breaks=list(breaks), **values)

    def test_dst_overnight_breaks_and_totals_use_elapsed_seconds(self):
        for day, start, stop, expected in (
            ('2026-03-08', '2026-03-07T23:00:00-05:00', '2026-03-08T04:00:00-04:00', 4 * 3600),
            ('2026-11-01', '2026-10-31T23:00:00-04:00', '2026-11-01T04:00:00-05:00', 6 * 3600),
        ):
            first = date.fromisoformat(start[:10])
            a, b = tc.timestamp(start), tc.timestamp(stop)
            pause = {'started': a + 1800, 'ended': a + 5400, 'kind': 'unpaid'}
            card = self.card(start, stop, [pause])
            grid = timeclock_grid.grids([card], first.isoformat(), day, 'America/New_York', b, a, b)
            cells = grid[0]['rows'][0]['cells']
            self.assertEqual(sum(s['elapsed'] for c in cells for s in c['shifts']), expected)
            self.assertEqual(sum(c['paid'] for c in cells), expected - 3600)
            self.assertTrue(cells[0]['shifts'][0]['continues'])
            self.assertTrue(cells[1]['shifts'][0]['continued'])
            self.assertEqual(sum(p['end'] - p['start'] for c in cells for s in c['shifts'] for p in s['breaks']), 3600)
            html = timeclock_grid.render(grid)
            self.assertIn('&lt;Worker&gt;', html)
            self.assertIn('Unpaid break:', html)
            self.assertIn('Clock out', html)
            self.assertNotIn('<Worker>', html)

    def test_open_shift_break_and_range_are_clipped_without_false_clock_out(self):
        a = tc.timestamp('2026-11-09T08:00:00-05:00')
        now = a + 7200
        card = self.card('2026-11-09T08:00:00-05:00', None,
                         [{'started': a + 3600, 'ended': None, 'kind': 'paid'}])
        grid = timeclock_grid.grids([card], '2026-11-09', '2026-11-15', 'America/New_York', now, a + 1800, now + 3600)
        shift = grid[0]['rows'][0]['cells'][0]['shifts'][0]
        self.assertEqual(shift['elapsed'], 5400)
        self.assertTrue(shift['continued'])
        self.assertTrue(shift['open'])
        self.assertTrue(shift['breaks'][0]['open'])
        self.assertEqual(shift['paid'], 5400)
        html = timeclock_grid.render(grid)
        self.assertIn('On clock as of', html)
        self.assertIn('(open)', html)
        self.assertNotIn('Clock out', html)
        self.assertEqual(len(grid[0]['days']), 7)


class DeliveryTimesheetTests(unittest.TestCase):
    # Reuse the integration fixture without inheriting its full regression suite.
    for name in ('setUp', 'client', 'sign_in_temporary', 'change_temporary_password',
                 'post', 'get', 'share_driver_location', 'add_staff'):
        locals()[name] = getattr(fixtures.LocationTest, name)

    def driver(self):
        _, driver, _ = self.add_staff('evidence-driver', [(1, 'driver')])
        self.assertEqual(self.owner.put(f'/api/admin/delivery-log/codes/{driver}', json={'code':'EvidenceCode1'}).status_code, 200)
        phone = self.client()
        self.post(phone, '/delivery-log/api/session', {'code':'EvidenceCode1'})
        return phone, driver

    def test_shared_reports_keep_submission_location_images_and_ticket_after_tracking_and_restore(self):
        phone, driver = self.driver()
        desk, _, _ = self.add_staff('read-only-clock', [(self.branch, 'timeclock_only')])
        with self.main.get_rw() as db:
            db.execute("UPDATE orders SET shipping_name='Delivery Recipient',shipping_addr_raw='12 Test Road',delivery_date='2026-11-13',order_type='Phone / Delivery' WHERE entity_id=1")
        image = BytesIO()
        Image.new('RGB', (20, 12), 'blue').save(image, format='PNG')
        proof = base64.b64encode(image.getvalue()).decode()
        key = self.share_driver_location(phone)
        self.post(phone, '/delivery-log/api/stops/1/delivered', {'location_share_key': key, 'photo': proof,
            'signature': proof, 'recipient': 'Alex', 'note': '<script>unsafe</script>', 'actual_miles': '4.25'})
        self.post(phone, '/delivery-log/api/location', {'action':'update', 'share_key':key,
            'latitude':34.1,'longitude':-81.2,'accuracy':99})
        self.assertTrue(self.post(phone, '/delivery-log/api/stops/1/delivered', {'location_share_key':key})['already_delivered'])
        url = '/api/delivery-history/report/order/1'
        response = desk.get(url)
        self.assertEqual(response.status_code, 200, response.text)
        for text in ('33.490000, -80.860000', '± 25 m', 'Alex', '4.25', 'data:image/jpeg;base64,',
                     'data:image/png;base64,', '/api/delivery-history/ticket/order/1', '&lt;script&gt;unsafe&lt;/script&gt;'):
            self.assertIn(text, response.text)
        self.assertNotIn('34.100000', response.text)
        self.assertIn('no-store', response.headers['cache-control'])
        self.assertEqual(self.client().get(url).status_code, 303)
        self.assertEqual(desk.get('/api/order/1').status_code, 403)
        ticket = desk.get('/api/delivery-history/ticket/order/1')
        self.assertEqual(ticket.status_code, 200, ticket.text)
        self.assertIn('Delivery Recipient', ticket.text)
        self.assertEqual(desk.get('/api/delivery-history/report/unknown/1').status_code, 404)
        self.get(desk, '/api/delivery-history?date=2026-11-13')
        self.post(phone, '/delivery-log/api/logout', {})
        self.assertIn('33.490000, -80.860000', desk.get(url).text)
        with self.main.get_rw() as db:
            from pathlib import Path
            db.executescript(Path('src/schema_reference.sql').read_text())
        backup = self.owner.get('/api/admin/backup/download?category=records')
        self.assertEqual(backup.status_code, 200)
        restored = self.owner.post('/api/admin/backup/restore?category=records', content=backup.content,
                                  headers={'Content-Type':'application/zip', 'X-POS-Restore':'replace',
                                           'X-POS-Backup-Digest':self.owner.post('/api/admin/backup/preview', content=backup.content, headers={'Content-Type':'application/zip'}).json()['digest']})
        self.assertEqual(restored.status_code, 200, restored.text)
        self.owner.post('/login', data={'username':'admin','password':'owner password long'})
        self.assertIn('33.490000, -80.860000', self.owner.get(url).text)
        with self.main.get_db() as db:
            self.assertEqual(db.execute('SELECT count(*) FROM delivery_log_delivery_locations').fetchone()[0], 1)
            self.assertEqual(db.execute('SELECT count(*) FROM delivery_log_locations').fetchone()[0], 0)

    def test_paper_location_survives_link_and_office_record_has_no_invented_location(self):
        phone, driver = self.driver()
        entry = {'date':'2026-11-13','time':'14:30','location_id':1,'destination':'Paper Recipient',
                 'address':'Paper Road','request_key':uuid4().hex,'location_share_key':self.share_driver_location(phone)}
        paper = self.post(phone, '/delivery-log/api/paper', entry)['id']
        url = f'/api/delivery-history/report/paper/{paper}'
        self.assertIn('33.490000', self.owner.get(url).text)
        self.assertIn('No linked POS ticket', self.owner.get(url).text)
        self.post(phone, '/delivery-log/api/location', {'action':'update', 'share_key':entry['location_share_key'],
            'latitude':34.1,'longitude':-81.2,'accuracy':99})
        image = BytesIO()
        Image.new('RGB', (20,12), 'blue').save(image, format='PNG')
        self.post(phone, f'/delivery-log/api/proof/paper/{paper}',
                  {'signature':base64.b64encode(image.getvalue()).decode(), 'location_share_key':entry['location_share_key']})
        self.assertIn('33.490000', self.owner.get(url).text)
        self.assertNotIn('34.100000', self.owner.get(url).text)
        self.assertEqual(self.owner.get(f'/api/delivery-history/ticket/paper/{paper}').status_code, 404)
        with self.main.get_rw() as db:
            db.execute("UPDATE orders SET order_type='Phone / Delivery',delivery_date='2026-11-13' WHERE entity_id=1")
        self.assertEqual(self.owner.put(f'/api/admin/delivery-history/paper/{paper}/order', json={'entity_id':1}).status_code, 200)
        linked = self.owner.get(url)
        self.assertIn(f'/api/delivery-history/ticket/paper/{paper}', linked.text)
        self.assertIn('33.490000', linked.text)
        office = self.post(self.owner, '/api/admin/delivery-history/paper',
                           {**entry,'request_key':uuid4().hex,'driver_id':driver})['id']
        self.assertIn('No delivery location was captured', self.owner.get(f'/api/delivery-history/report/paper/{office}').text)

    def test_weekly_grid_is_worker_scoped_and_manager_location_scoped(self):
        worker, wid, _ = self.add_staff('grid-worker', [(1,'timeclock_only')])
        other, oid, _ = self.add_staff('private-worker', [(self.branch,'timeclock_only')])
        manager, _, _ = self.add_staff('grid-manager', [(1,'time_approve')])
        base = '/api/timeclock/'
        sid = self.post(self.owner, base+'schedule', {'name':'Grid Weekly','employer':'Shop','zone':'America/New_York',
            'jurisdiction':'US-SC','currency':'USD','frequency':'weekly','anchor':'2026-11-09'})['id']
        for client, worker_id, location in ((worker,wid,1),(other,oid,self.branch)):
            self.post(self.owner, base+'profile', {'worker':worker_id,'relationship':'employee','basis':'hourly','enabled':True,'schedule':sid})
            from app import timeclock_api
            with patch.object(timeclock_api,'time',return_value=1794229200):
                auth = self.post(client,base+'verify',{'username':'grid-worker' if worker_id == wid else 'private-worker','password':'staff permanent password'})
                self.post(client,base+'punch',{'nonce':auth['nonce'],'request_key':uuid4().hex,'action':'in'})
            with patch.object(timeclock_api,'time',return_value=1794232800):
                auth = self.post(client,base+'verify',{'username':'grid-worker' if worker_id == wid else 'private-worker','password':'staff permanent password'})
                self.post(client,base+'punch',{'nonce':auth['nonce'],'request_key':uuid4().hex,'action':'break_unpaid'})
        mine = self.get(worker,base+'mine?date=2026-11-09&worker='+str(oid))
        self.assertIn('grid-worker',mine['weekly_grid'])
        self.assertNotIn('private-worker',mine['weekly_grid'])
        self.assertIn('Unpaid break:',mine['weekly_grid'])
        dashboard = self.get(manager,base+'dashboard?from=2026-11-09&through=2026-11-15')
        self.assertIn('grid-worker',dashboard['weekly_grid'])
        self.assertNotIn('private-worker',dashboard['weekly_grid'])
        self.get(manager,base+'dashboard?location='+str(self.branch),403)
        printed = worker.get(base+'print?date=2026-11-09')
        self.assertEqual(printed.status_code,200)
        self.assertIn('timesheet-grid',printed.text)
        self.assertIn('Unpaid break:',printed.text)
