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

test('Unconfigured installs explain Connect and keep manual sandbox setup available',options,async t=>{
  const {chromium}=require('playwright');
  const browser=await chromium.launch({executablePath,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
  t.after(()=>browser.close());
  const page=await browser.newPage();
  const app=fs.readFileSync('app/static/app.js','utf8');
  await page.setContent(app.slice(app.indexOf('<div data-provider-panel="stripe"'),app.indexOf('<div data-provider-panel="clover"')));
  await page.addScriptTag({content:app.slice(app.indexOf('async function bindStripeTestSettings('),app.indexOf('async function bindStripeTestReaders('))});
  await page.evaluate(()=>{
    const panel=document.querySelector('[data-provider-panel="stripe"]');
    panel.hidden=false;
    window.jget=async()=>({configured:false,connect:false});
    return window.bindStripeTestSettings(panel);
  });
  assert.equal(await page.getByText('Stripe Connect setup',{exact:true}).isVisible(),true);
  assert.equal(await page.locator('input:visible').count(),0);
  await page.getByRole('button',{name:'Advanced sandbox settings'}).click();
  assert.equal(await page.locator('input:visible').count(),2);
  assert.equal(await page.getByRole('button',{name:'Test saved secret key'}).isDisabled(),true);
});

test('Managed Stripe settings show both account paths and refresh status without requesting keys',options,async t=>{
  const {chromium}=require('playwright');
  const browser=await chromium.launch({executablePath,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
  t.after(()=>browser.close());
  const page=await browser.newPage({viewport:{width:390,height:844}});
  const app=fs.readFileSync('app/static/app.js','utf8');
  const panel=app.slice(app.indexOf('<div data-provider-panel="stripe"'),app.indexOf('<div data-provider-panel="clover"'));
  const bind=app.slice(app.indexOf('async function bindStripeTestSettings('),app.indexOf('async function bindStripeTestReaders('));
  await page.setContent(panel);
  await page.addStyleTag({path:'app/static/app.css'});
  await page.evaluate(()=>{
    window.stage='available';
    window.calls=[];
    window.open=()=>({location:{replace(url){window.destination=url;}}});
    window.jget=async()=>({onboarding_mode:'test'});
    window.jpost=async(url,{action})=>{
      window.calls.push(action);
      if(action!=='status')return {url:'https://connect.stripe.com/oauth/authorize?state=example'};
      return {stage:window.stage,account:window.stage==='connected'?'acct_Florist123':null,
              submitted:true,cards:true,payouts:false,created:false};
    };
  });
  await page.addScriptTag({content:bind});
  await page.evaluate(()=>{
    const panel=document.querySelector('[data-provider-panel="stripe"]');
    panel.hidden=false;
    return window.bindStripeTestSettings(panel);
  });
  const button=name=>page.getByRole('button',{name,exact:true});
  assert.equal(await button('Create new Stripe account').isVisible(),true);
  assert.equal(await page.locator('input:visible').count(),0);
  await button('Connect with Stripe').click();
  assert.deepEqual(await page.evaluate(()=>window.calls),['status','authorize']);
  assert.equal(await button('Create new Stripe account').isVisible(),false);
  await page.evaluate(()=>{window.stage='connected';window.dispatchEvent(new Event('focus'));});
  await page.waitForSelector('[data-onboarding] dl:visible');
  assert.deepEqual(await page.locator('[data-onboarding] dd').allTextContents(),['Submitted','Enabled','Unavailable']);
  assert.equal(await page.getByRole('link',{name:'Open Stripe Dashboard'}).isVisible(),true);
  assert.equal(await page.locator('input:visible').count(),0);
  assert.equal(await page.evaluate(()=>document.body.scrollWidth<=innerWidth),true);
});

test('Return page removes the receipt before completing a connection and handles cancellation',options,async t=>{
  const {chromium}=require('playwright');
  const browser=await chromium.launch({executablePath,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
  t.after(()=>browser.close());
  const page=await browser.newPage();
  await page.route('https://pos.test/**',route=>route.fulfill({contentType:'text/html',body:'<p id="return-status"></p>'}));
  const receipt='a'.repeat(43);
  for(const [suffix,expected] of [['#'+receipt,'finish'],['?cancelled=1',null],['?expired=1',null],['','status']]){
    await page.goto('https://pos.test/stripe-connect-return'+suffix);
    await page.evaluate(()=>{
      window.sent=null;
      window.fetch=async(url,opts)=>{
        window.sent={url,body:JSON.parse(opts.body),at:location.href};
        return {ok:true,json:async()=>({stage:'connected',account:'acct_Florist123',cards:false})};
      };
    });
    await page.addScriptTag({path:'app/static/stripe-return.js'});
    const result=await page.evaluate(()=>window.sent);
    if(!expected){assert.equal(result,null);continue;}
    assert.equal(result.at,'https://pos.test/stripe-connect-return');
    assert.equal(result.url,'/api/settings/stripe/onboarding');
    assert.deepEqual(result.body,expected==='finish'?{action:expected,receipt}:{action:expected});
    assert.match(await page.locator('#return-status').innerText(),/acct_Florist123/);
  }
});

test('Fresh Stripe discovery waits for the owner, then qualifies a single hosted checkout',options,async t=>{
  const {chromium}=require('playwright');
  const browser=await chromium.launch({executablePath,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
  t.after(()=>browser.close());
  const page=await browser.newPage({viewport:{width:375,height:812}});
  const source=fs.readFileSync('app/static/app.js','utf8');
  await page.setContent(source.slice(source.indexOf('<div data-provider-panel="stripe"'),source.indexOf('<div data-provider-panel="clover"')));
  await page.addStyleTag({path:'app/static/app.css'});
  await page.addScriptTag({content:source.slice(source.indexOf('async function bindStripeTestSettings('),source.indexOf('async function bindStripeTestReaders('))});
  await page.evaluate(()=>{
    const panel=document.querySelector('[data-provider-panel="stripe"]');
    panel.hidden=false;
    window.calls=[];
    window.open=()=>({location:{replace(url){window.destination=url;}}});
    window.jget=async()=>({owner:true,discovery:true,onboarding_mode:'test'});
    window.settings={stage:'connected',account:'acct_Example123',cards:true,submitted:true,payouts:true,
                     sandbox:{channels:[],last:null}};
    window.jpost=async(url,body)=>{
      window.calls.push(body);
      if(body.action==='authorize')return {url:'https://connect.stripe.com/oauth/authorize?state=test'};
      if(body.action==='checkout')return {url:'https://checkout.stripe.com/c/pay/cs_test_abc'};
      if(body.action==='channels')window.settings.sandbox.channels=body.channels;
      return window.settings;
    };
    return window.bindStripeTestSettings(panel);
  });
  const button=name=>page.getByRole('button',{name,exact:true});
  assert.equal(await page.locator('input:visible').count(),0);
  assert.deepEqual(await page.evaluate(()=>window.calls),[]);
  await button('Connect with Stripe').click();
  assert.deepEqual(await page.evaluate(()=>window.calls),[{action:'authorize'}]);
  await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
  await page.getByLabel('Website payments').check();
  await button('Save sandbox settings').click();
  assert.deepEqual(await page.evaluate(()=>window.calls.at(-1)),{action:'channels',channels:['website']});
  await button('Open $1 test checkout').click();
  const checkout=await page.evaluate(()=>window.calls.at(-1));
  assert.equal(checkout.channel,'website');
  assert.match(checkout.reference,/^[a-f0-9]{32}$/);
  assert.equal(await button('Open $1 test checkout').isVisible(),false);
  await page.evaluate(()=>{
    window.settings.sandbox.last={channel:'website',status:'open',reference:'a'.repeat(32),cents:100};
    window.dispatchEvent(new Event('focus'));
  });
  await button('Resume test checkout').waitFor({state:'visible',timeout:3000});
  assert.equal(await button('Disconnect account').isVisible(),false);
  assert.equal(await page.evaluate(()=>document.body.scrollWidth<=innerWidth),true);
  await page.evaluate(()=>{window.settings.sandbox.last.status='paid';window.confirm=()=>false;});
  await button('Refresh status').click();
  await button('Disconnect account').click();
  assert.equal(await page.evaluate(()=>window.calls.at(-1).action),'status');
  assert.match(await page.locator('[data-evidence]').innerText(),/Verified test payment/);
});
