"""Delivery reports retain all evidence and branding on a single printed page."""
import json
from io import BytesIO
import unittest
from uuid import uuid4

from PIL import Image, ImageDraw
from pypdf import PdfReader
from weasyprint import CSS, HTML
from weasyprint.urls import URLFetcher

import test_locations as fixtures
from app import shop_branding


class DeliveryReportPrintTests(unittest.TestCase):
    for name in ('setUp', 'client', 'sign_in_temporary', 'change_temporary_password', 'post', 'get', 'add_staff'):
        locals()[name] = getattr(fixtures.LocationTest, name)

    @staticmethod
    def image(kind):
        size = {'logo':(600,200),'photo':(1600,2200),'signature':(1600,500)}[kind]
        image = Image.new('RGB',size,'white')
        draw = ImageDraw.Draw(image)
        if kind == 'logo':
            draw.ellipse((20,20,160,160),fill='#28735b')
            draw.text((185,80),'EXAMPLE FLORIST',fill='#174832',font_size=34)
        elif kind == 'photo':
            draw.rectangle((0,0,1600,2200),fill='#dbe9df')
            draw.rectangle((250,450,1350,2000),fill='#b58862')
            draw.rectangle((350,1200,1100,1450),fill='#3c7053')
            draw.ellipse((450,950,850,1300),fill='#dc879b')
            draw.ellipse((750,800,1100,1200),fill='#e3ac55')
            draw.text((350,1600),'DELIVERED',fill='white',font_size=80)
        else:
            draw.line([(100,350),(250,120),(330,330),(460,170),(600,300),(1100,210),(1450,250)],fill='#183b55',width=12)
        stream=BytesIO()
        image.save(stream,format='JPEG' if kind == 'photo' else 'PNG')
        return stream.getvalue()

    def seed_report(self, *, maximum=False, branch=False):
        _, driver, _=self.add_staff('delivery-driver',[(1,'driver')])
        with self.main.get_rw() as db:
            values={'shop_name':'Example Florist', 'shop_addr1':'10 Shop Lane', 'shop_addr2':'Example, SC 29115',
                    'shop_phone':'803-555-0100', 'shop_email':'orders@example.test', 'shop_website':'www.example.test'}
            db.executemany('INSERT OR REPLACE INTO settings(key,value,label,kind) VALUES(?,?,?,\'text\')',
                           [(key,value,key) for key,value in values.items()])
            shop_branding.save_logo(db,'image/png',self.image('logo'))
            if branch:
                db.execute('UPDATE locations SET settings=? WHERE id=?',
                           (json.dumps({'shop_addr1':'72 West Road','shop_addr2':'Westville, SC 29116','shop_phone':'803-555-0200'}),self.branch))
            if maximum:
                note=('Handed to the recipient at the side entrance.\n' * 20)[:490]+' NOTE-END!'
                address=('Building 12 Suite 20 Delivery Courtyard ' * 20)[:387]+' ADDRESS-END!'
                paper=db.execute('''INSERT INTO delivery_log_paper(location_id,driver_id,created_by,request_key,
                    delivery_day,delivery_time,recorded_at,ticket_reference,destination,address,recipient,note,actual_miles,photo,signature)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)''',
                    (self.branch if branch else 1,driver,driver,uuid4().hex,'2026-11-20','14:35','2026-11-20T19:35:00+00:00',
                     'PAPER-'+'42'*37,('Recipient Destination ' * 8)[:120],address,('Received by recipient ' * 8)[:120],
                     note,14.25,self.image('photo'),self.image('signature'))).lastrowid
                return f'/api/delivery-history/report/paper/{paper}'
            db.execute("UPDATE orders SET shipping_name='Taylor Example',shipping_addr_raw='22 Recipient Avenue,Example,SC,29115',fulfillment_location_id=? WHERE entity_id=1",
                       (self.branch if branch else 1,))
            db.execute('''INSERT INTO delivery_log_proof(entity_id,driver_id,delivered_at,recipient,note,photo,signature)
                VALUES(1,?,'2026-11-20T19:35:00+00:00','Alex','Handed to recipient. Photo and signature collected.',?,?)''',
                (driver,self.image('photo'),self.image('signature')))
            db.execute('''INSERT INTO delivery_log_delivery_locations(entity_id,driver_id,latitude,longitude,accuracy,recorded_at,captured_at)
                VALUES(1,?,33.49,-80.86,25,'2026-11-20T19:34:55+00:00','2026-11-20T19:35:00+00:00')''',(driver,))
        return '/api/delivery-history/report/order/1'

    def assert_one_page(self, source, expected):
        for size in ('letter','A4'):
            with self.subTest(paper=size):
                doc=HTML(string=source,base_url='https://pos.example.test',media_type='print',
                    url_fetcher=URLFetcher(allowed_protocols={'data'},allow_redirects=False,fail_on_errors=True)).render(
                    stylesheets=[CSS(string=f'@page{{size:{size} portrait;margin:10mm}}')])
                self.assertEqual(len(doc.pages),1)
                reader=PdfReader(BytesIO(doc.write_pdf()))
                self.assertEqual(len(reader.pages),1)
                text=' '.join(reader.pages[0].extract_text().split())
                for value in expected:
                    self.assertIn(value,text)
                self.assertEqual(len(reader.pages[0].images),3)

    def test_one_page_has_shop_logo_contacts_photo_signature_location_and_ticket(self):
        url=self.seed_report()
        worker,_,_=self.add_staff('report-reader',[(self.branch,'timeclock_only')])
        with self.main.get_db() as db:
            before=tuple(db.execute('SELECT photo,signature FROM delivery_log_proof WHERE entity_id=1').fetchone())
        report=worker.get(url)
        self.assertEqual(report.status_code,200,report.text)
        self.assertIn('alt="Shop logo"',report.text)
        self.assertNotIn('src="/api/settings/shop-logo"',report.text)
        self.assertIn('/api/delivery-history/ticket/order/1',report.text)
        self.assertIn('no-store',report.headers['cache-control'])
        self.assertIn('q=33.490000,-80.860000&amp;z=19&amp;output=embed',report.text)
        self.assertIn('frame-src https://www.google.com/maps',report.headers['content-security-policy'])
        pdf = self.owner.get(url + '?format=pdf')
        self.assertEqual(pdf.headers['content-type'], 'application/pdf')
        links = [ref.get_object().get('/A', {}).get('/URI', '') for ref in
                 PdfReader(BytesIO(pdf.content)).pages[0].get('/Annots', [])]
        self.assertIn('https://www.google.com/maps?q=33.490000,-80.860000&z=19', links)
        self.assert_one_page(report.text,('Example Florist','10 Shop Lane','803-555-0100','orders@example.test',
            'www.example.test','Taylor Example','Alex','33.490000','-80.860000','Delivery photo','Recipient signature','Open actual ticket #500'))
        with self.main.get_db() as db:
            self.assertEqual(tuple(db.execute('SELECT photo,signature FROM delivery_log_proof WHERE entity_id=1').fetchone()),before)

    def test_long_paper_report_uses_delivering_shop_info_and_retains_all_text(self):
        report=self.owner.get(self.seed_report(maximum=True,branch=True))
        self.assertEqual(report.status_code,200,report.text)
        self.assert_one_page(report.text,('West Shop','72 West Road','Westville, SC 29116','803-555-0200',
            'ADDRESS-END!','NOTE-END!','14.25','No delivery location was captured','No linked POS ticket'))
        self.assertNotIn('10 Shop Lane',report.text)

    def test_report_without_logo_or_proof_remains_single_page_and_escapes_shop_text(self):
        url=self.seed_report()
        with self.main.get_rw() as db:
            db.execute('DELETE FROM shop_print_logo')
            db.execute('UPDATE delivery_log_proof SET photo=NULL,signature=NULL')
            db.execute("UPDATE settings SET value='<script>Shop & Co</script>' WHERE key='shop_name'")
        source=self.owner.get(url).text
        self.assertIn('&lt;script&gt;Shop &amp; Co&lt;/script&gt;',source)
        self.assertNotIn('alt="Shop logo"',source)
        self.assertEqual(source.count('Not collected'),2)
        doc=HTML(string=source,media_type='print').render()
        self.assertEqual(len(doc.pages),1)
