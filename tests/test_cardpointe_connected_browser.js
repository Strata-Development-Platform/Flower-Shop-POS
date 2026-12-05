const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const {chromium} = require('playwright');

test('register uses live hosted test card entry and the isolated POS payment endpoint', async t => {
  const browser=await chromium.launch({executablePath:process.env.POS_TEST_CHROMIUM,args:['--no-sandbox']});
  t.after(()=>browser.close());
  const context=await browser.newContext({ignoreHTTPSErrors:true});
  const session=fs.readFileSync(process.env.UAT_SESSION_FILE,'utf8').trim();
  await context.addCookies([{name:'pos_session',value:session,domain:'127.0.0.1',path:'/',secure:true,httpOnly:true}]);
  const page=await context.newPage(), network=[];
  page.on('requestfailed',r=>{if(r.url().includes('cardconnect.com'))network.push({type:'failed',url:r.url().split('?')[0],error:r.failure()?.errorText});});
  page.on('response',r=>{if(r.url().includes('cardconnect.com'))network.push({type:'response',url:r.url().split('?')[0],status:r.status()});});
  await page.addInitScript(() => { window.uatEvents=[]; window.addEventListener('message',e=>{try{const d=JSON.parse(e.data); window.uatEvents.push({origin:e.origin, keys:Object.keys(d), expiry:d.expiry, messageLength:typeof d.message==='string'?d.message.length:null, errorCode:d.errorCode});}catch{}}); });
  await page.goto('https://127.0.0.1:18443/register');
  await page.locator('#manual-name').fill('Synthetic flowers');
  await page.locator('#manual-item [name=price]').fill('1.00');
  await page.locator('#manual-item button[type=submit]').click();
  await page.waitForFunction(() => document.querySelector('#receipt-total')?.textContent.includes('1.07'));
  await page.locator('#payment-method').selectOption('credit_card');
  await page.waitForFunction(() => document.querySelector('#receipt-credit-total')?.textContent.includes('1.07'));
  await page.getByRole('button',{name:'Test card payment (UAT)'}).click();
  const dialog=page.locator('dialog[open]');
  const forgeReady=page.waitForResponse(r=>r.url().includes('/itoke/js/forge.min.js') && r.status()===200);
  await dialog.getByRole('button',{name:'Validate test order'}).click();
  await forgeReady;
  const frame=dialog.frameLocator('iframe');
  await frame.locator('#ccnumfield').fill('4111111111111111');
  await frame.locator('#ccexpirymonth').selectOption('01');
  await frame.locator('#ccexpiryyear').selectOption('2030');
  await frame.locator('#ccnumfield').focus();
  await dialog.locator('[data-close]').focus();
  await dialog.getByRole('button',{name:'Submit sandbox payment'}).waitFor({state:'visible'});
  try { await page.waitForFunction(() => !document.querySelector('dialog[open] [data-charge]').disabled, null, {timeout:30000}); }
  catch(e) { console.log('Sanitized iframe events:',await page.evaluate(()=>window.uatEvents)); console.log('Dialog status:',await dialog.locator('[role=status]').textContent()); console.log('Network diagnostics:',network); throw e; }
  const gatewayResult=page.waitForResponse(r=>r.url().endsWith('/api/register/cardpointe/uat-submit'));
  await dialog.getByRole('button',{name:'Submit sandbox payment'}).click();
  const resultResponse=await gatewayResult;
  const payment=await resultResponse.json();
  console.log('Sandbox attempt:',payment.id,'status:',payment.status);
  if(process.env.UAT_REAL_GATEWAY==='1') {
    assert.equal(payment.status,'approved');
    const reversal=await context.request.post('https://127.0.0.1:18443/api/settings/cardpointe/sandbox/'+encodeURIComponent(payment.id)+'/reversal/reverse',
      {headers:{origin:'https://127.0.0.1:18443'},data:{}});
    const reversed=await reversal.json();
    console.log('Sandbox reversal:',reversed.kind,reversed.status);
    assert.equal(reversed.status,'verified');
  }
  await page.waitForFunction(() => document.querySelector('dialog[open] [role=status]')?.textContent.includes('Sandbox result: approved'), null, {timeout:30000});
  const result=await dialog.locator('[role=status]').textContent();
  assert.match(result,/No order saved/);
});
