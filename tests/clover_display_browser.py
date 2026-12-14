"""Optional hardware-free register test with intercepted device and browser traffic."""
import os
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

import test_clover_display as display


class CloverNetworkBrowser(unittest.TestCase):
    client = display.CloverDisplayTest.client
    post = display.CloverDisplayTest.post
    get = display.CloverDisplayTest.get
    sign_in_temporary = display.CloverDisplayTest.sign_in_temporary
    change_temporary_password = display.CloverDisplayTest.change_temporary_password
    setUp = display.CloverDisplayTest.setUp
    network = display.CloverDisplayTest.network

    def test_idle_decline_payment_recovery_and_restore(self):
        self.network()
        payment = self.enterContext(patch.object(self.main.clover_cloud, 'exchange',
            side_effect=[('declined',None), ('pending',None), ('approved','TESTPAY000001')]))
        with self.main.get_rw() as db, db:
            db.execute("INSERT INTO catalog(sku,name,price,stock_status,stock_quantity) "
                       "VALUES('ROSE','Roses',10,'in-stock',2)")
        idle_url = '/api/register/clover/idle'
        errors, displays = [], []

        def serve(route):
            request = route.request
            url = urlsplit(request.url)
            if url.netloc != 'pos.example.test':
                errors.append(url.netloc)
                return route.abort()
            if url.path in ('/api/fsn/inbox','/api/web-orders'):
                return route.fulfill(json={'alerts':[]})
            headers = {k:v for k,v in request.headers.items()
                       if k in ('x-pos-location','x-pos-register','origin','content-type','accept')}
            response = self.owner.request(request.method, url.path + ('?' + url.query if url.query else ''),
                                          headers=headers, content=request.post_data_buffer)
            if url.path == idle_url:
                displays.append((request.post_data_json, response.json()['display']))
            route.fulfill(status=response.status_code, body=response.content,
                          content_type=response.headers.get('content-type','application/octet-stream'))

        def displayed(response):
            return response.url.endswith(idle_url)

        playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch(executable_path=os.getenv('POS_TEST_CHROMIUM'))
        self.addCleanup(browser.close)
        page = browser.new_page(viewport={'width':1440,'height':940})
        page.set_default_timeout(7000)
        page.route('**/*',serve)
        page.on('pageerror',lambda error: errors.append(str(error)))
        page.on('dialog',lambda dialog: dialog.accept())
        with page.expect_response(displayed):
            page.goto('https://pos.example.test/register')
        self.assertEqual(displays, [({},'started')])
        page.fill('#register-sku','ROSE')
        page.press('#register-sku','Enter')
        expect(page.locator('#receipt-credit-total')).to_have_text('$10.70')
        page.select_option('#payment-method','credit_card')
        complete = page.locator('#complete-sale')
        with page.expect_response(displayed):
            complete.click()
        expect(page.locator('#register-status')).to_contain_text('declined')
        self.assertEqual(displays, [({},'started')]*2)
        complete.click()
        expect(complete).to_have_text('Retry same sale')
        page.reload()
        expect(complete).to_have_text('Retry same sale')
        self.assertEqual(len(displays),2)
        with page.expect_response(displayed):
            complete.click()
        expect(page.locator('#sale-result')).to_be_visible()
        self.assertEqual(displays, [({},'started')]*3)
        self.assertEqual([c.args[2] for c in payment.call_args_list],[True,True,False])
        self.assertEqual(payment.call_args_list[1].args[1]['external_id'],
                         payment.call_args_list[2].args[1]['external_id'])
        self.assertEqual(errors,[])
