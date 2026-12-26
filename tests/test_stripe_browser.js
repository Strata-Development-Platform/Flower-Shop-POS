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
    window.Stripe=(pk,opts)=>{window.florist=opts?.stripeAccount;return {elements:()=>({create:()=>({mount(){},destroy(){}})}),
      confirmCardPayment:async()=>{window.confirmations++;return {}}}};
    window.fetch=async url=>({ok:true,json:async()=>url.endsWith('/uat-preflight')?{amount_cents:1000}:
      url.endsWith('/uat-create')?{attempt_id:'a'.repeat(32),connected_account:'acct_Florist123',client_secret:'test-client-secret',publishable_key:'pk_test_12345678',amount_cents:1000}:
      {status:'approved'}});
  });
  await page.addScriptTag({path:'app/static/stripe-sandbox.js'});
  await page.locator('#test-order').fill('{"items":[]}');
  await page.locator('#create-test').click();
  await page.locator('#confirm-test').click();
  await page.locator('#verify-test').click();
  assert.equal(await page.evaluate(()=>window.confirmations),1);
  assert.equal(await page.evaluate(()=>window.florist),'acct_Florist123');
  assert.doesNotMatch(await page.evaluate(()=>localStorage.getItem('pos-stripe-uat-reference')),/test-client-secret/);
  await page.locator('#finish-test').click();
  await page.waitForFunction(()=>localStorage.getItem('pos-stripe-uat-reference')===null);
  assert.equal(await page.evaluate(()=>localStorage.getItem('pos-stripe-uat-reference')),null);
});

test('Local florist setup hides keys and waits for a verified account',options,async t=>{
  const {chromium}=require('playwright');
  const browser=await chromium.launch({executablePath,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
  t.after(()=>browser.close());
  const page=await browser.newPage();
  const app=fs.readFileSync('app/static/app.js','utf8');
  const panel=app.slice(app.indexOf('<div data-provider-panel="stripe"'),app.indexOf('<div data-provider-panel="clover"'));
  const bind=app.slice(app.indexOf('async function bindStripeTestSettings('),app.indexOf('async function bindStripeTestReaders('));
  await page.setContent(panel);
  await page.evaluate(()=>{
    window.account=null;
    window.ready=false;
    window.open=()=>({location:{replace(url){window.destination=url;}}});
    window.jget=async url=>url.endsWith('/attempts')?{attempts:[]}:
      {configured:!!window.account,connect:true,connected_account:window.account,uat_enabled:true};
    window.jpost=async(url,{action})=>{
      if(action==='create'){
        window.account='acct_Florist123';
        return {url:'https://accounts.stripe.com/r/test#transient'};
      }
      return {account:window.account,cards:window.ready,payouts:false,submitted:true};
    };
  });
  await page.addScriptTag({content:bind});
  await page.evaluate(()=>{
    const panel=document.querySelector('[data-provider-panel="stripe"]');
    panel.hidden=false;
    return window.bindStripeTestSettings(panel);
  });
  assert.equal(await page.locator('input[name=secret_key]').isVisible(),false);
  await page.getByRole('button',{name:'Set up test florist'}).click();
  assert.equal(await page.evaluate(()=>window.destination),'https://accounts.stripe.com/r/test#transient');
  await page.getByRole('button',{name:'Check status'}).click();
  assert.equal(await page.locator('[data-stripe-uat-link]').isVisible(),false);
  await page.evaluate(()=>window.ready=true);
  await page.getByRole('button',{name:'Check status'}).click();
  assert.equal(await page.locator('[data-stripe-uat-link]').isVisible(),true);
  assert.match(await page.locator('[data-connect-shop]').textContent(),/acct_Florist123/);
  assert.doesNotMatch(await page.locator("body").innerText(),/#transient/);
});
