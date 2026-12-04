/* Optional real-browser test using only synthetic Stripe responses. */
const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const executablePath=process.env.POS_TEST_CHROMIUM;
const options={skip:!executablePath&&'Set POS_TEST_CHROMIUM to run browser tests.'};

test('Stripe sandbox keeps the client secret out of browser storage',options,async t=>{
  const {chromium}=require('playwright');
  const browser=await chromium.launch({executablePath,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
  t.after(()=>browser.close());
  const page=await browser.newPage();
  const html=fs.readFileSync('app/templates/stripe-sandbox.html','utf8').replace(/<script[^>]*><\/script>/g,'');
  await page.route('https://pos.test/**',route=>route.fulfill({contentType:'text/html',body:html}));
  await page.goto('https://pos.test/');
  await page.evaluate(()=>{
    window.confirmations=0;
    window.Stripe=()=>({elements:()=>({create:()=>({mount(){},destroy(){}})}),
      confirmCardPayment:async()=>{window.confirmations++;return {}}});
    window.fetch=async url=>({ok:true,json:async()=>url.endsWith('/uat-preflight')?{amount_cents:1000}:
      url.endsWith('/uat-create')?{attempt_id:'a'.repeat(32),client_secret:'test-client-secret',publishable_key:'pk_test_12345678',amount_cents:1000}:
      {status:'approved'}});
  });
  await page.addScriptTag({path:'app/static/stripe-sandbox.js'});
  await page.locator('#test-order').fill('{"items":[]}');
  await page.locator('#create-test').click();
  await page.locator('#confirm-test').click();
  await page.locator('#verify-test').click();
  assert.equal(await page.evaluate(()=>window.confirmations),1);
  assert.doesNotMatch(await page.evaluate(()=>localStorage.getItem('pos-stripe-uat-reference')),/test-client-secret/);
  await page.locator('#finish-test').click();
  await page.waitForFunction(()=>localStorage.getItem('pos-stripe-uat-reference')===null);
  assert.equal(await page.evaluate(()=>localStorage.getItem('pos-stripe-uat-reference')),null);
});
