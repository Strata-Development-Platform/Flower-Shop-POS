"""Monday–Sunday review, exact hours and complete scoped pay-period comparisons."""
from datetime import date
import unittest
from unittest.mock import patch

import test_locations as fixtures
from app import timeclock as tc, timeclock_api


class WeeklyReviewTests(unittest.TestCase):
    for name in ('setUp', 'client', 'sign_in_temporary', 'change_temporary_password', 'post', 'get', 'add_staff'):
        locals()[name] = getattr(fixtures.LocationTest, name)

    def schedule(self, name='Biweekly', **values):
        return self.post(self.owner, '/api/timeclock/schedule', {
            'name':name, 'employer':'Fixture Florist', 'zone':'America/New_York',
            'jurisdiction':'US-SC', 'currency':'USD', 'frequency':'biweekly', 'anchor':'2026-11-05',
            'week_start':6, 'week_time':'04:00', 'day_time':'04:00', **values})['id']

    def worker(self, sid, name='review-worker', location=1):
        client, worker, _ = self.add_staff(name, [(location,'timeclock_only')])
        self.post(self.owner, '/api/timeclock/profile', {'worker':worker, 'relationship':'employee',
                  'basis':'hourly', 'enabled':True, 'schedule':sid})
        with self.main.get_rw() as db:
            db.execute('UPDATE time_profile_terms SET effective=? WHERE worker=?',
                       (tc.timestamp('2026-01-01T00:00:00-05:00'),worker))
        return client, worker

    def card(self, worker, sid, started, ended, pauses=(), location=1):
        with self.main.get_rw() as db:
            card = db.execute('''INSERT INTO time_cards(worker,location,schedule,relationship,basis,zone,
                jurisdiction,job,started,ended) VALUES(?,?,?,'employee','hourly','America/New_York','US-SC','',?,?)''',
                (worker,location,sid,tc.timestamp(started),tc.timestamp(ended) if ended else None)).lastrowid
            for kind, start, stop in pauses:
                db.execute('INSERT INTO time_breaks(card,kind,started,ended) VALUES(?,?,?,?)',
                           (card,kind,tc.timestamp(start),tc.timestamp(stop) if stop else None))
        return card

    @patch.object(timeclock_api, "time", return_value=tc.timestamp("2027-01-04T11:00:00-05:00"))
    def test_admin_and_employee_can_navigate_blank_weeks_across_the_year(self, now):
        worker, wid = self.worker(self.schedule())
        mine = self.get(worker, "/api/timeclock/mine")["week"]
        admin = self.get(self.owner, "/api/timeclock/weekly")
        self.assertEqual(mine["previous"], admin["previous_week"])
        self.assertIsNone(mine["next"])
        self.assertIsNone(admin["next_week"])
        prior = self.get(worker, "/api/timeclock/mine?date=" + mine["previous"])["week"]
        grid = self.get(self.owner, "/api/timeclock/weekly?week=" + admin["previous_week"])
        self.assertEqual((prior["start_day"], prior["end_day"]), ("2026-12-28", "2027-01-03"))
        self.assertEqual((grid["from"], grid["through"]), (prior["start_day"], prior["end_day"]))
        self.assertEqual(prior["paid"], 0)
        self.assertEqual(prior["previous"], "2026-12-21")
        self.assertEqual(prior["next"], grid["next_week"])
        self.assertEqual(prior["current"], "2027-01-04")
        self.assertEqual(self.get(worker, "/api/timeclock/mine?date=" + prior["next"])["week"], mine)

    def test_admin_and_employee_use_monday_sunday_independent_of_payroll_workweek(self):
        sid = self.schedule()
        worker, wid = self.worker(sid)
        self.card(wid,sid,'2026-11-08T23:00:00-05:00','2026-11-09T02:00:00-05:00',[
            ('unpaid','2026-11-08T23:30:00-05:00','2026-11-09T00:30:00-05:00')])
        self.card(wid,sid,'2026-11-10T09:00:00-05:00','2026-11-10T17:00:00-05:00',[
            ('paid','2026-11-10T10:00:00-05:00','2026-11-10T10:15:00-05:00'),
            ('unpaid','2026-11-10T12:00:00-05:00','2026-11-10T12:30:00-05:00')])
        self.card(wid,sid,'2026-11-06T09:00:00-05:00','2026-11-06T13:00:00-05:00')
        self.card(wid,sid,'2026-11-16T09:00:00-05:00','2026-11-16T11:00:00-05:00')
        admin = self.get(self.owner, '/api/timeclock/weekly?week=2026-11-11')
        mine = self.get(worker, '/api/timeclock/mine?date=2026-11-11')
        self.assertEqual((admin['from'],admin['through']),('2026-11-09','2026-11-15'))
        self.assertEqual((mine['week']['start_day'],mine['week']['end_day']),('2026-11-09','2026-11-15'))
        for data in (admin,mine):
            self.assertEqual(data['week_totals'][0]['week']['paid'],9*3600)
            self.assertEqual(data['week_totals'][0]['week']['worked'],31500)
            self.assertEqual(data['week_totals'][0]['week']['paid_break'],900)
            self.assertEqual(data['week_totals'][0]['week']['unpaid_break'],3600)
            self.assertEqual(data['week_totals'][0]['pay_periods'][0]['paid'],16*3600-1800)
            self.assertIn('9:00 (9.00 h)',data['comparison_html'])
            self.assertIn('Mon Nov 09',data['weekly_grid'])
            self.assertIn('Sun Nov 15',data['weekly_grid'])
        self.assertEqual(admin['week_totals'],mine['week_totals'])
        previous = self.get(worker,'/api/timeclock/mine?date='+mine['week']['previous'])
        self.assertEqual(previous['week']['next'],'2026-11-09')
        self.assertEqual(previous['week']['paid'],4*3600+1800)
        with self.main.get_db() as db:
            sched=tc.get_schedule(db,sid)
            self.assertEqual((sched['week_start'],sched['week_time']),(6,'04:00'))
            self.assertEqual(tc.workweek(sched,tc.timestamp('2026-11-09T02:00:00-05:00')),date(2026,11,8))
        printed = worker.get('/api/timeclock/print?date=2026-11-11')
        self.assertEqual(printed.status_code,200)
        self.assertIn('9:00 (9.00 h)',printed.text)
        self.assertIn('Full pay-period paid time',printed.text)

    def test_week_crossing_pay_period_boundary_shows_both_full_periods(self):
        sid=self.schedule()
        worker,wid=self.worker(sid)
        for start,stop in (('2026-10-30T08:00:00-04:00','2026-10-30T15:00:00-04:00'),
                           ('2026-11-03T08:00:00-05:00','2026-11-03T15:30:00-05:00'),
                           ('2026-11-06T08:00:00-05:00','2026-11-06T12:00:00-05:00'),
                           ('2026-11-10T08:00:00-05:00','2026-11-10T10:00:00-05:00')):
            self.card(wid,sid,start,stop)
        for client,url in ((self.owner,'/api/timeclock/weekly?week=2026-11-04'),
                           (worker,'/api/timeclock/mine?date=2026-11-04')):
            row=self.get(client,url)['week_totals'][0]
            self.assertEqual(row['week']['paid'],41400)
            self.assertEqual([(p['start_day'],p['end_day'],p['paid']) for p in row['pay_periods']],
                [('2026-10-22','2026-11-04',52200),('2026-11-05','2026-11-18',21600)])

    def test_period_totals_and_worker_data_stay_within_authorized_locations(self):
        sid=self.schedule()
        worker,wid=self.worker(sid)
        _,other=self.worker(sid,'private-branch-worker',self.branch)
        manager,_,_=self.add_staff('review-manager',[(1,'time_approve')])
        self.card(wid,sid,'2026-11-10T08:00:00-05:00','2026-11-10T10:00:00-05:00')
        self.card(wid,sid,'2026-11-06T08:00:00-05:00','2026-11-06T09:00:00-05:00')
        self.card(wid,sid,'2026-11-10T11:00:00-05:00','2026-11-10T12:00:00-05:00',location=self.branch)
        self.card(other,sid,'2026-11-10T08:00:00-05:00','2026-11-10T16:00:00-05:00',location=self.branch)
        row=self.get(manager,'/api/timeclock/weekly?week=2026-11-10&review=approved')['week_totals'][0]
        self.assertEqual((row['week']['paid'],row['pay_periods'][0]['paid']),(7200,10800))
        hidden=self.get(manager,f'/api/timeclock/weekly?week=2026-11-10&worker={other}')
        self.assertEqual(hidden['week_totals'],[])
        self.assertNotIn('private-branch-worker',hidden['comparison_html'])
        self.get(manager,f'/api/timeclock/weekly?location={self.branch}',403)
        self.get(worker,'/api/timeclock/weekly',403)
        self.assertEqual(worker.get('/api/timeclock/weekly-print').status_code,403)
        printed=manager.get('/api/timeclock/weekly-print?week=2026-11-10')
        self.assertEqual(printed.status_code,200)
        self.assertIn('Week and pay-period totals',printed.text)
        self.assertNotIn('private-branch-worker',printed.text)
        self.assertIn('no-store',printed.headers['cache-control'])
        mine=self.get(worker,f'/api/timeclock/mine?date=2026-11-10&worker={other}')
        self.assertEqual([r['worker'] for r in mine['week_totals']],[wid])
        self.assertEqual(mine['week_totals'][0]['week']['paid'],10800)
        all_rows=self.get(self.owner,'/api/timeclock/weekly?week=2026-11-10&location=all')['week_totals']
        self.assertEqual(next(r for r in all_rows if r['worker']==wid)['pay_periods'][0]['paid'],14400)

    def test_history_uses_then_current_schedule_and_empty_week_has_zero_time(self):
        old=self.schedule('Old weekly',frequency='weekly',anchor='2026-11-05')
        worker,wid=self.worker(old)
        new=self.schedule('New monthly',frequency='monthly',anchor='2026-11-01')
        with self.main.get_rw() as db:
            db.execute('INSERT INTO time_profile_terms(worker,effective,relationship,basis,schedule) VALUES(?,?,\'employee\',\'hourly\',?)',
                       (wid,tc.timestamp('2026-11-16T00:00:00-05:00'),new))
        self.card(wid,old,'2026-11-10T08:00:00-05:00','2026-11-10T09:00:00-05:00')
        for client,url in ((self.owner,'/api/timeclock/weekly?week=2026-11-11'),
                           (worker,'/api/timeclock/mine?date=2026-11-11')):
            row=self.get(client,url)['week_totals'][0]
            self.assertEqual({p['schedule'] for p in row['pay_periods']},{old})
            self.assertEqual(row['week']['paid'],3600)
        empty=self.get(self.owner,'/api/timeclock/weekly?week=2026-11-02')['week_totals'][0]
        self.assertEqual(empty['week']['paid'],0)
        self.assertEqual({p['schedule'] for p in empty['pay_periods']},{old})
        # A change inside the selected week must retain the earlier schedule and
        # all punches when worker type selects that worker's end-of-week profile.
        with self.main.get_rw() as db:
            db.execute("UPDATE time_profile_terms SET effective=?,relationship='contractor' WHERE worker=?",
                       (tc.timestamp('2026-11-12T00:00:00-05:00'),wid))
        card=self.card(wid,new,'2026-11-13T08:00:00-05:00','2026-11-13T09:00:00-05:00')
        with self.main.get_rw() as db:
            db.execute("UPDATE time_cards SET relationship='contractor' WHERE id=?",(card,))
        changed=self.get(self.owner,'/api/timeclock/weekly?week=2026-11-11&relationship=contractor')
        self.assertEqual(changed['week_totals'][0]['week']['paid'],7200)
        self.assertEqual(len(changed['cards']),2)
        self.assertEqual({p['schedule'] for p in changed['week_totals'][0]['pay_periods']},{old,new})

    def test_custom_periods_missing_periods_and_future_week_validation(self):
        sid=self.schedule(frequency='custom')
        worker,wid=self.worker(sid)
        with self.main.get_rw() as db:
            db.execute("INSERT INTO time_periods(schedule,start_day,end_day) VALUES(?,'2026-11-01','2026-11-10')",(sid,))
            db.execute("INSERT INTO time_periods(schedule,start_day,end_day) VALUES(?,'2026-11-11','2026-11-20')",(sid,))
        row=self.get(self.owner,'/api/timeclock/weekly?week=2026-11-12')['week_totals'][0]
        self.assertEqual([(p['start_day'],p['end_day']) for p in row['pay_periods']],
                         [('2026-11-01','2026-11-10'),('2026-11-11','2026-11-20')])
        missing=self.get(worker,'/api/timeclock/mine?date=2026-10-15')
        self.assertEqual(missing['week_totals'][0]['pay_periods'],[])
        self.assertIn('No pay period configured for this week',missing['comparison_html'])
        self.get(self.owner,'/api/timeclock/weekly?week=2099-01-01',400)
        self.get(self.owner,'/api/timeclock/weekly?week=bad-date',400)

    def test_dst_and_seconds_are_not_rounded_in_review_totals(self):
        sid=self.schedule()
        worker,wid=self.worker(sid)
        self.card(wid,sid,'2026-10-31T23:00:00-04:00','2026-11-01T03:00:45-05:00')
        for client,url in ((self.owner,'/api/timeclock/weekly?week=2026-11-01'),
                           (worker,'/api/timeclock/mine?date=2026-11-01')):
            data=self.get(client,url)
            self.assertEqual(data['week_totals'][0]['week']['paid'],18045)
            self.assertIn('5:00:45 (5.01 h)',data['comparison_html'])
            self.assertIn('EDT',data['weekly_grid'])
            self.assertIn('EST',data['weekly_grid'])

    def test_open_shift_and_break_totals_stop_at_current_time(self):
        sid=self.schedule()
        worker,wid=self.worker(sid)
        self.card(wid,sid,'2026-11-10T08:00:00-05:00',None,[
            ('unpaid','2026-11-10T12:00:00-05:00',None)])
        with patch.object(timeclock_api,'time',return_value=tc.timestamp('2026-11-10T12:30:00-05:00')):
            for client,url in ((self.owner,'/api/timeclock/weekly'),(worker,'/api/timeclock/mine')):
                data=self.get(client,url)
                row=data['week_totals'][0]
                self.assertEqual((row['week']['paid'],row['week']['unpaid_break']),(14400,1800))
                self.assertEqual(row['pay_periods'][0]['paid'],14400)
                self.assertIn('On clock as of',data['weekly_grid'])
                self.assertIn('(open)',data['weekly_grid'])
