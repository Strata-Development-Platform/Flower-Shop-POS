const {test} = require('node:test');
const assert = require('node:assert/strict');
const {chromium} = require('playwright');

test('Fiserv UAT iframe tokenizes a test card through the POS adapter', async t => {
  const browser = await chromium.launch({executablePath: process.env.POS_TEST_CHROMIUM, args:['--no-sandbox']});
  t.after(() => browser.close());
  const page = await browser.newPage();
  await page.setContent('<!doctype html><button id="outside">Continue</button><div id="mount"></div>');
  await page.addScriptTag({path:'app/static/cardpointe-tokenizer.js'});
  await page.evaluate(() => {
    window.testResult = null;
    POSCardPointeTokenizer.mount(document.querySelector('#mount'),'fts-uat',
      data => {window.testResult = {ok:true, expiry:data.expiry, validToken:/^9[0-9]{15}$/.test(data.token)};},
      () => {window.testResult = {ok:false};});
  });
  const frame = page.frameLocator('#mount iframe');
  await frame.locator('#ccnumfield').fill('4111111111111111');
  await frame.locator('#ccexpirymonth').selectOption('12');
  await frame.locator('#ccexpiryyear').selectOption('2030');
  await page.locator('#outside').click();
  await page.waitForFunction(() => window.testResult !== null, null, {timeout:30000});
  const result = await page.evaluate(() => window.testResult);
  assert.deepEqual(result, {ok:true, expiry:'1230', validToken:true});
});
