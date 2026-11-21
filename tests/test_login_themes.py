from datetime import date, datetime, timezone
import unittest

from app import login_themes
import test_locations


class LoginCalendarTest(unittest.TestCase):
    def test_seasons_and_southern_hemisphere(self):
        for month, north, south in [(1,'winter','summer'),(3,'spring','autumn'),(6,'summer','winter'),(9,'autumn','spring'),(12,'winter','summer')]:
            with self.subTest(month=month):
                day=date(2028,month,1)
                self.assertEqual(login_themes.automatic_theme(day,holidays='off'),north)
                self.assertEqual(login_themes.automatic_theme(day,holidays='off',hemisphere='south'),south)
        self.assertEqual(login_themes.automatic_theme(date(2028,2,29),holidays='off'),'winter')

    def test_holiday_windows_and_seasonal_fallback(self):
        cases=[('2026-01-31','winter'),('2026-02-01','valentines'),('2026-02-14','valentines'),('2026-02-15','winter'),
               ('2026-04-25','spring'),('2026-04-26','mothers-day'),('2026-05-10','mothers-day'),('2026-05-11','spring'),
               ('2026-10-31','autumn'),('2026-11-01','thanksgiving'),('2026-11-26','thanksgiving'),
               ('2026-11-27','christmas'),('2026-12-31','christmas'),('2027-01-01','winter')]
        for value,expected in cases:
            with self.subTest(day=value):self.assertEqual(login_themes.automatic_theme(date.fromisoformat(value)),expected)
        self.assertEqual(login_themes.automatic_theme(date(2026,2,14),hemisphere='south'),'valentines')
        self.assertEqual(login_themes.automatic_theme(date(2026,2,14),hemisphere='south',holidays='off'),'summer')

    def test_movable_holidays_are_recalculated_each_year(self):
        for year,mothers,thanks in [(2023,14,23),(2026,10,26),(2027,9,25),(2028,14,23),(2029,13,22)]:
            with self.subTest(year=year):
                self.assertEqual(login_themes.weekday_in_month(year,5,6,2),date(year,5,mothers))
                self.assertEqual(login_themes.weekday_in_month(year,11,3,4),date(year,11,thanks))
                self.assertEqual(login_themes.automatic_theme(date(year,5,mothers)),'mothers-day')
                self.assertEqual(login_themes.automatic_theme(date(year,11,thanks)),'thanksgiving')

    def test_shop_local_date_controls_the_new_year_boundary(self):
        early=datetime(2027,1,1,1,tzinfo=timezone.utc)
        late=datetime(2027,1,1,12,tzinfo=timezone.utc)
        self.assertEqual(login_themes.appearance({},zone='America/New_York',now=early)['theme'],'christmas')
        self.assertEqual(login_themes.appearance({},zone='UTC',now=early)['theme'],'winter')
        self.assertEqual(login_themes.appearance({},zone='America/New_York',now=late)['theme'],'winter')

    def test_fixed_themes_preview_and_invalid_imported_settings(self):
        moment=datetime(2026,12,25,tzinfo=timezone.utc)
        self.assertEqual(login_themes.appearance({'login_theme':'workshop'},now=moment)['theme'],'workshop')
        self.assertEqual(login_themes.appearance({'login_theme':'workshop'},now=moment,preview='spring')['theme'],'spring')
        self.assertEqual(login_themes.appearance({},now=moment,preview='<script>')['theme'],'christmas')
        self.assertEqual(login_themes.appearance({'login_theme':'../../private'},now=moment)['theme'],'christmas')
        for key,value in [('login_theme','unknown'),('login_theme_hemisphere','invalid'),('login_theme_holidays',True)]:
            with self.assertRaises(ValueError):login_themes.validated_settings({key:value})


class LoginAppearanceAPITest(unittest.TestCase):
    def setUp(self):
        self.fixture=test_locations.LocationTest('runTest');self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_public_appearance_and_admin_only_settings(self):
        f=self.fixture
        saved=f.post(f.owner,'/api/settings',{'login_theme':'summer','login_theme_hemisphere':'south','login_theme_holidays':'off'})
        self.assertTrue(saved['ok'])
        anonymous=f.client()
        appearance=f.get(anonymous,'/api/login-theme')
        self.assertEqual(appearance,{'theme':'summer','label':'Summer','background':'/static/login-themes/summer.webp'})
        response=anonymous.get('/login')
        self.assertIn('data-login-theme="summer"',response.text)
        self.assertNotIn('%%LOGIN_',response.text)
        self.assertIn("frame-ancestors 'none'",response.headers['Content-Security-Policy'])
        self.assertIn("script-src 'self'",response.headers['Content-Security-Policy'])
        self.assertEqual(anonymous.post('/api/settings',json={'login_theme':'christmas'}).status_code,303)
        cashier,_,_=f.add_staff('theme-cashier',[(1,'sales')])
        f.post(cashier,'/api/settings',{'login_theme':'christmas'},403)
        f.post(f.owner,'/api/settings',{'login_theme':'invalid'},400)
        self.assertEqual(f.get(anonymous,'/api/login-theme')['theme'],'summer')

    def test_preview_does_not_change_settings_or_relax_staff_access(self):
        f=self.fixture
        f.post(f.owner,'/api/settings',{'login_theme':'workshop'})
        page=f.owner.get('/login?theme=valentines')
        self.assertEqual(page.status_code,200)
        self.assertIn('data-login-theme="valentines"',page.text)
        self.assertIn('data-theme-preview="true"',page.text)
        self.assertEqual(f.get(f.client(),'/api/login-theme')['theme'],'workshop')
        cashier,_,_=f.add_staff('theme-preview-cashier',[(1,'sales')])
        self.assertEqual(cashier.get('/login?theme=valentines').status_code,303)
        self.assertNotIn('<script>alert',f.client().get('/login?theme=%3Cscript%3Ealert').text)

    def test_every_bundled_background_and_control_is_publicly_available(self):
        anonymous=self.fixture.client()
        for _,background in login_themes.THEMES.values():
            with self.subTest(background=background):
                response=anonymous.get(background)
                self.assertEqual(response.status_code,200)
                self.assertEqual(response.headers['content-type'],'image/webp')
                self.assertLess(len(response.content),600000)
        for path in ['/static/login.css','/static/login.js']:
            self.assertEqual(anonymous.get(path).status_code,200)
