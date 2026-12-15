"""Optional Chromium test against the isolated POS, with a simulated Mini."""
import os
import unittest
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

from test_clover_usb import CloverUsbFixture, SALE


class CloverRegisterBrowser(CloverUsbFixture, unittest.TestCase):
    def test_decline_reload_and_retry(self):
        submissions, errors = [], []

        def serve(route):
            # Route all browser traffic through the same in-process app and paired
            # session as the API tests. Never send a request to a merchant or gateway.
            request = route.request
            url = urlsplit(request.url)
            if url.netloc != 'pos.example.test':
                errors.append(url.netloc)
                return route.abort()
            if url.path in ('/api/fsn/inbox', '/api/web-orders'):
                return route.fulfill(json={'alerts': []})
            if url.path == SALE:
                submissions.append(request.post_data_json)
            headers = {k: v for k, v in request.headers.items()
                       if k in ('x-pos-location', 'x-pos-register', 'origin', 'content-type', 'accept')}
            response = self.owner.request(request.method, url.path + ('?' + url.query if url.query else ''),
                                          headers=headers, content=request.post_data_buffer)
            route.fulfill(status=response.status_code, body=response.content,
                          content_type=response.headers.get('content-type', 'application/octet-stream'))

        playwright = self.enterContext(sync_playwright())
        browser = playwright.chromium.launch(executable_path=os.getenv('POS_TEST_CHROMIUM'))
        self.addCleanup(browser.close)
        page = browser.new_page(viewport={'width': 1440, 'height': 940})
        page.route('**/*', serve)
        page.on('pageerror', lambda error: errors.append(str(error)))
        page.on('dialog', lambda dialog: dialog.accept())
        page.goto('https://pos.example.test/register')
        status = page.locator('#register-status')
        complete = page.locator('#complete-sale')
        expect(page.locator('#payment-method option[value=credit_card]')).to_have_text('Credit card · Clover terminal')
        for total in ('$11.04', '$22.08'):
            page.fill('#register-sku', 'ROSE')
            page.press('#register-sku', 'Enter')
            expect(page.locator('#receipt-credit-total')).to_have_text(total)
        page.select_option('#payment-method', 'credit_card')
        expect(page.locator('#card-confirmation')).to_be_hidden()
        complete.click()
        expect(status).to_contain_text('USB-connected')
        expect(complete).to_be_disabled()
        first = self.poll()
        self.assertEqual((first['amount'], first['action']), (2208, 'sale'))
        self.report(first, 'declined')
        expect(status).to_contain_text('declined')
        expect(complete).to_be_enabled()
        expect(page.locator('#sale-result')).to_be_hidden()
        self.body = submissions[-1]
        self.check_ledger('declined', 'released')

        complete.click()
        expect(status).to_contain_text('USB-connected')
        second = self.poll()
        self.assertNotEqual(second['id'], first['id'])
        self.assertNotEqual(submissions[-1]['request_key'], self.body['request_key'])
        self.body = submissions[-1]
        self.check_ledger('pending', 'reserved')
        page.reload()
        expect(complete).to_have_text('Retry same sale')
        expect(page.locator('#clear-sale')).to_be_disabled()
        expect(status).to_contain_text('$22.08')
        with self.main.get_rw() as db, db:
            db.execute('UPDATE clover_usb_jobs SET next_check=0')
        lookup = self.poll()
        self.assertEqual(lookup, dict(second, action='lookup'))
        self.report(lookup, 'approved')
        complete.click()
        expect(page.locator('#sale-result')).to_be_visible()
        expect(complete).to_be_disabled()
        self.assertEqual(submissions[-1], self.body)
        receipt = self.owner.get(page.get_by_text('Print receipt', exact=True).get_attribute('href'))
        self.assertEqual(receipt.status_code, 200)
        self.assertIn('22.08', receipt.text)
        self.check_ledger('posted', 'consumed', 0, 1)
        self.assertIsNone(self.poll())
        page.get_by_text('New sale', exact=True).click()
        expect(page.locator('#receipt-total')).to_have_text('$0.00')
        expect(page.locator('#sale-result')).to_be_hidden()
        self.assertEqual(errors, [])
