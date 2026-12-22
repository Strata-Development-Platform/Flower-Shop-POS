/* Run with POS_TEST_CHROMIUM=/path/to/chromium and Playwright installed. */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const executablePath = process.env.POS_TEST_CHROMIUM;
const options = {skip: !executablePath && 'Set POS_TEST_CHROMIUM to run browser tests.'};
async function browserPage(t) {
  const {chromium} = require('playwright');
  const browser = await chromium.launch({executablePath, headless:true, args:['--no-sandbox','--disable-dev-shm-usage']});
  t.after(() => browser.close());
  const page = await browser.newPage();
  await page.route('https://pos.test/**', route => route.fulfill({contentType:'text/html',body:'<!doctype html><title>Test</title><div id="mount"></div>'}));
  await page.goto('https://pos.test/');
  return page;
}

async function cardPointeSettingsPage(t, settings = {}) {
  const page = await browserPage(t);
  await page.addScriptTag({path:'app/static/cardpointe-sandbox.js'});
  const source = fs.readFileSync('app/static/app.js', 'utf8');
  const start = source.indexOf('function bindCardPointeSettlement(');
  const end = source.indexOf('\nfunction bindPaymentProcessingSettings(', start);
  assert.ok(start >= 0 && end > start);
  await page.evaluate(async ({code, settings}) => {
    window.settingsState = {
      environment:'uat', sandbox_ledger_available:true, activation_available:false, activation:{enabled:false},
      storefront_activation:{enabled:false,merchant_approved:false,activation_available:false,merchant_id:'',site:'',
        reason:'Save production gateway credentials first.'},
      environments:{
        uat:{configured:true, site:'fts-uat', merchant_id:'111', username:'sandbox-user'},
        production:{configured:false, site:'', merchant_id:'', username:''},
      }, ...settings,
    };
    window.savedPasswords = {uat:settingsState.environments.uat.configured ? 'sandbox-secret' : '',
      production:settingsState.environments.production.configured ? 'production-secret' : ''};
    window.posCheckoutStates = Object.fromEntries(['uat','production'].map(environment=>[environment,{
      environment,enabled:false,stored_enabled:false,merchant_approved:false,allow_external:true,
      activation_available:settingsState.environments[environment].configured,
      merchant_id:settingsState.environments[environment].merchant_id,site:settingsState.environments[environment].site,
      reason:'CardPointe is not offered during POS checkout.',
    }]));
    if(settings.pos_checkout)posCheckoutStates[settings.pos_checkout.environment]=structuredClone(settings.pos_checkout);
    settingsState.pos_checkout=structuredClone(posCheckoutStates[settingsState.environment]);
    window.requests = [];window.getRequests = [];
    window.modeError = window.saveError = window.testError = window.activationError = '';
    window.holdActivation = false;window.activationConnectionChecks = 0;
    window.holdPosCheckout = false;window.posConnectionChecks = 0;window.posCheckoutError = '';
    window.holdTestEnvironment = window.holdTerminalEnvironment = '';
    window.holdNextConfigRead = false;
    window.esc = value => String(value ?? '').replace(/[&<>"']/g,
      char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
    window.money = value => '$' + Number(value).toFixed(2);
    window.jget = async url => {
      getRequests.push(url);
      if (url === '/api/settings/cardpointe') {
        const snapshot = structuredClone(settingsState);
        if (holdNextConfigRead) {holdNextConfigRead=false;await new Promise(resolve=>{window.finishConfigRead=resolve;});}
        return snapshot;
      }
      if (url === '/api/settings/cardpointe/test-accounts') return {accounts:[]};
      if (url === '/api/settings/cardpointe/sandbox') return {attempts:[],submit_enabled:false,
        ledger_enabled:settingsState.environment==='uat',site:settingsState.environments.uat.site};
      if (url === '/api/settings/cardpointe/production/review') return {attempts:[],refunds:[],recent_posted:[]};
      const terminal = url.match(/^\/api\/settings\/cardpointe-terminal\?environment=(uat|production)$/);
      if (terminal) {
        if (holdTerminalEnvironment===terminal[1]) {holdTerminalEnvironment='';await new Promise(resolve=>{window.finishTerminalRead=resolve;});}
        return {configured:false,merchant_id:terminal[1]==='uat'?'111':'222',registers:{},available_registers:[]};
      }
      throw Error('Unexpected settings request: ' + url);
    };
    window.jpost = async (url, body, method = 'POST') => {
      requests.push({url, body:structuredClone(body), method});
      if (url === '/api/settings/cardpointe-mode') {
        if (modeError) throw Error(modeError);
        if (body.environment==='uat'&&!settingsState.environments.uat.configured) throw Error('Configure sandbox credentials before switching.');
        settingsState.environment = body.environment;
        settingsState.pos_checkout=structuredClone(posCheckoutStates[body.environment]);
        return {environment:body.environment,pos_checkout:structuredClone(settingsState.pos_checkout)};
      }
      if (url === '/api/settings/cardpointe-storefront-activation') {
        if (holdActivation) {holdActivation=false;await new Promise(resolve=>{window.finishActivation=resolve;});}
        if (activationError) throw Error(activationError);
        const saved=settingsState.environments.production;
        if (body.enabled) {
          if (settingsState.environment!=='production'||!settingsState.storefront_activation.activation_available||
              body.merchant_approved!==true||body.confirmation!=='ACTIVATE WEBSITE'||
              body.site!==saved.site||body.merchant_id!==saved.merchant_id) throw Error('Review the current merchant before activating.');
          activationConnectionChecks++;
          if (testError) throw Error(testError);
        }
        settingsState.storefront_activation={...settingsState.storefront_activation,enabled:body.enabled,
          merchant_approved:settingsState.storefront_activation.merchant_approved||body.merchant_approved,
          site:saved.site,merchant_id:saved.merchant_id,reason:body.enabled?'':'Live website payments are disabled.'};
        return structuredClone(settingsState.storefront_activation);
      }
      if (url === '/api/settings/cardpointe-pos-checkout') {
        if(holdPosCheckout){holdPosCheckout=false;await new Promise(resolve=>{window.finishPosCheckout=resolve;});}
        if(posCheckoutError)throw Error(posCheckoutError);
        const saved=settingsState.environments[body.environment], current=posCheckoutStates[body.environment];
        if(settingsState.environment!==body.environment)throw Error('Checkout environment changed. Reload Settings.');
        if(body.enabled){
          if(!current.activation_available||body.site!==saved.site||body.merchant_id!==saved.merchant_id)
            throw Error('Review the current merchant before enabling POS checkout.');
          if(body.environment==='production'){
            if(body.merchant_approved!==true||body.confirmation!=='ACTIVATE POS')throw Error('Confirm staff-entered Gateway API approval.');
            posConnectionChecks++;
            if(testError)throw Error(testError);
          }
        }
        settingsState.pos_checkout={...current,enabled:body.enabled,stored_enabled:body.enabled,
          merchant_approved:current.merchant_approved||body.merchant_approved,
          merchant_id:saved.merchant_id,site:saved.site,reason:body.enabled?'':'CardPointe is not offered during POS checkout.'};
        posCheckoutStates[body.environment]=structuredClone(settingsState.pos_checkout);
        return structuredClone(settingsState.pos_checkout);
      }
      if (url === '/api/settings/cardpointe-settlement/report') return {transaction_count:0,rows:[]};
      if (url === '/api/settings/cardpointe-funding/report') return {summary:{},bank_difference_cents:null,rows:[],page:body.page,page_size:0,may_have_more:false};
      const match = url.match(/^\/api\/settings\/cardpointe\/(uat|production)(\/test)?$/);
      if (!match) throw Error('Unexpected payment or activation request: ' + url);
      const environment = match[1];
      if (match[2]) {
        if (holdTestEnvironment===environment) {holdTestEnvironment='';await new Promise(resolve=>{window.finishConnectionTest=resolve;});}
        if (testError) throw Error(testError);
        assertSaved();
        return {ok:true, charged:false};
      }
      if (saveError) throw Error(saveError);
      settingsState.environments[environment] = {configured:true,
        site:environment === 'uat' ? 'fts-uat' : 'fts', merchant_id:body.merchant_id, username:body.username};
      if (environment==='production') settingsState.storefront_activation={enabled:false,merchant_approved:false,
        activation_available:true,site:'fts',merchant_id:body.merchant_id,reason:'Live website payments are disabled.'};
      const posState=posCheckoutStates[environment],saved=settingsState.environments[environment];
      if(posState.merchant_id!==saved.merchant_id||posState.site!==saved.site)posCheckoutStates[environment]={...posState,
        enabled:false,stored_enabled:false,merchant_approved:false,activation_available:true,merchant_id:saved.merchant_id,site:saved.site};
      if(settingsState.environment===environment)settingsState.pos_checkout=structuredClone(posCheckoutStates[environment]);
      if (body.password) savedPasswords[environment] = body.password;
      return {ok:true};
      function assertSaved() {
        if (!settingsState.environments[environment].configured || !savedPasswords[environment]) {
          throw Error('Save gateway credentials first.');
        }
      }
    };
    document.querySelector('#mount').innerHTML = '<section id="settings"><p role="status" data-global-status></p><div data-cardpointe-config></div></section>';
    (0, eval)(code);
    await bindCardPointeSettings(document.querySelector('#settings'));
  }, {code:source.slice(start, end), settings});
  return page;
}

async function fillProductionCredentials(page) {
  if (await page.locator('[data-cardpointe-mode]').inputValue() !== 'production') {
    await page.locator('[data-cardpointe-mode]').selectOption('production');
  }
  const form = page.locator('form[data-env="production"]');
  await form.locator('[name="site"]').fill('fts.cardconnect.com');
  await form.locator('[name="merchant_id"]').fill('222');
  await form.locator('[name="username"]').fill('production-user');
  await form.locator('[name="password"]').fill('production-secret');
  return form;
}

async function waitForSettingsStatus(form, message) {
  await form.locator('[data-credential-status]').filter({hasText:message}).waitFor();
}

function websiteActivationSettings(overrides = {}) {
  return {environment:'production', activation:{enabled:false},
    storefront_activation:{enabled:false,merchant_approved:false,activation_available:true,
      merchant_id:'222',site:'fts',reason:'Website payments are not activated.'},
    environments:{uat:{configured:true,site:'fts-uat',merchant_id:'111',username:'sandbox-user'},
      production:{configured:true,site:'fts',merchant_id:'222',username:'production-user'}},...overrides};
}

test('POS checkout is an explicit sandbox opt-in and keeps website settings separate', options, async t => {
  const page=await cardPointeSettingsPage(t);
  const view=page.locator('[data-cardpointe-environment="uat"]');
  const choice=view.locator('[data-pos-checkout-enabled]'),save=view.locator('[data-save-pos-checkout]');
  assert.equal(await choice.isChecked(),false);
  assert.equal(await save.isDisabled(),true);
  assert.match(await view.locator('[data-pos-checkout-summary]').textContent(),/existing terminal/);
  await choice.check();
  assert.equal(await page.evaluate(()=>requests.length),0);
  assert.equal(await view.locator('[data-pos-approval]').isHidden(),true);
  await save.click();
  await view.locator('[data-pos-checkout-status]').filter({hasText:'Existing terminal payments remain available.'}).waitFor();
  assert.deepEqual(await page.evaluate(()=>requests),[{url:'/api/settings/cardpointe-pos-checkout',method:'PUT',
    body:{environment:'uat',enabled:true,merchant_approved:false,merchant_id:'111',site:'fts-uat',confirmation:''}}]);
  assert.equal(await page.evaluate(()=>settingsState.pos_checkout.enabled),true);
  assert.equal(await page.evaluate(()=>settingsState.storefront_activation.enabled),false);
  assert.equal(await page.evaluate(()=>settingsState.activation.enabled),false);
  assert.equal(await page.evaluate(()=>posConnectionChecks),0);
  await choice.uncheck();await save.click();
  await view.locator('[data-pos-checkout-status]').filter({hasText:'removed from new POS checkouts'}).waitFor();
  assert.equal(await page.evaluate(()=>settingsState.pos_checkout.enabled),false);
});

test('production POS opt-in requires merchant approval, locks its controls and preserves external payments', options, async t => {
  const page=await cardPointeSettingsPage(t,websiteActivationSettings());
  const view=page.locator('[data-cardpointe-environment="production"]');
  const choice=view.locator('[data-pos-checkout-enabled]'),save=view.locator('[data-save-pos-checkout]');
  await choice.check();
  assert.equal(await save.isDisabled(),true);
  await save.evaluate(button=>button.onclick());
  assert.equal(await page.evaluate(()=>requests.length),0);
  await view.locator('[data-pos-merchant-approved]').check();
  await page.evaluate(()=>{holdPosCheckout=true;});
  await save.click();
  await page.waitForFunction(()=>typeof finishPosCheckout==='function');
  assert.equal(await choice.isDisabled(),true);
  assert.equal(await page.locator('[data-cardpointe-mode]').isDisabled(),true);
  assert.equal(await view.locator('form[data-env="production"] [name="merchant_id"]').isDisabled(),true);
  assert.equal(await page.locator('[data-enable-website-payments]').isDisabled(),true);
  await save.evaluate(button=>button.onclick());
  await page.evaluate(()=>finishPosCheckout());
  await view.locator('[data-pos-checkout-status]').filter({hasText:'No payment was charged.'}).waitFor();
  const result=await page.evaluate(()=>({requests,settingsState,posConnectionChecks}));
  assert.deepEqual(result.requests,[{url:'/api/settings/cardpointe-pos-checkout',method:'PUT',body:{environment:'production',
    enabled:true,merchant_approved:true,merchant_id:'222',site:'fts',confirmation:'ACTIVATE POS'}}]);
  assert.equal(result.settingsState.pos_checkout.enabled,true);
  assert.equal(result.settingsState.pos_checkout.allow_external,true);
  assert.equal(result.settingsState.storefront_activation.enabled,false);
  assert.equal(result.settingsState.activation.enabled,false);
  assert.equal(result.posConnectionChecks,1);
  assert.equal(await page.locator('[data-cardpointe-mode]').isEnabled(),true);
});

test('POS activation errors allow retry and disabling POS leaves live website payments enabled', options, async t => {
  const settings=websiteActivationSettings();
  settings.storefront_activation.enabled=true;settings.storefront_activation.merchant_approved=true;
  const page=await cardPointeSettingsPage(t,settings);
  const view=page.locator('[data-cardpointe-environment="production"]');
  const choice=view.locator('[data-pos-checkout-enabled]'),save=view.locator('[data-save-pos-checkout]');
  await choice.check();await view.locator('[data-pos-merchant-approved]').check();
  await page.evaluate(()=>{posCheckoutError='Could not verify the production connection. POS checkout was not enabled.';});
  await save.click();
  await view.locator('[data-pos-checkout-status]').filter({hasText:'not enabled'}).waitFor();
  assert.equal(await page.evaluate(()=>settingsState.pos_checkout.enabled),false);
  assert.equal(await save.isEnabled(),true);
  await page.evaluate(()=>{posCheckoutError='';});
  await save.click();
  await view.locator('[data-pos-checkout-status]').filter({hasText:'now offered'}).waitFor();
  await choice.uncheck();await save.click();
  await view.locator('[data-pos-checkout-status]').filter({hasText:'removed from new POS checkouts'}).waitFor();
  const result=await page.evaluate(()=>({settingsState,posConnectionChecks,requests}));
  assert.equal(result.settingsState.pos_checkout.enabled,false);
  assert.equal(result.settingsState.pos_checkout.merchant_approved,true);
  assert.equal(result.settingsState.storefront_activation.enabled,true);
  assert.equal(result.posConnectionChecks,1);
  assert.equal(result.requests.every(request=>request.url==='/api/settings/cardpointe-pos-checkout'),true);
});

test('POS checkout follows the applied environment and a changed merchant needs a fresh approval', options, async t => {
  const page=await cardPointeSettingsPage(t,websiteActivationSettings());
  await page.locator('[data-cardpointe-mode]').selectOption('uat');
  const sandbox=page.locator('[data-cardpointe-environment="uat"]');
  assert.equal(await sandbox.locator('[data-pos-checkout-enabled]').isDisabled(),true);
  assert.match(await sandbox.locator('[data-pos-checkout-summary]').textContent(),/Use Sandbox for checkout/);
  await page.locator('[data-save-mode]').click();
  await page.locator('[data-mode-status]').filter({hasText:'changed to Sandbox'}).waitFor();
  assert.equal(await sandbox.locator('[data-pos-checkout-enabled]').isEnabled(),true);
  assert.equal(await sandbox.locator('[data-pos-checkout-enabled]').isChecked(),false);
  await page.locator('[data-cardpointe-mode]').selectOption('production');
  await page.locator('[data-save-mode]').click();
  await page.locator('[data-mode-status]').filter({hasText:'changed to Production'}).waitFor();
  const view=page.locator('[data-cardpointe-environment="production"]');
  await view.locator('[data-pos-checkout-enabled]').check();
  await view.locator('[data-pos-merchant-approved]').check();
  const form=view.locator('form[data-env="production"]');
  await form.locator('[name="merchant_id"]').fill('333');
  await form.locator('[name="password"]').fill('new-test-secret');
  await form.locator('[type="submit"]').click();
  await waitForSettingsStatus(form,'Production credentials saved.');
  assert.equal(await view.locator('[data-pos-checkout-enabled]').isChecked(),false);
  await view.locator('[data-pos-checkout-enabled]').check();
  assert.equal(await view.locator('[data-pos-merchant-approved]').isChecked(),false);
  assert.equal(await view.locator('[data-save-pos-checkout]').isDisabled(),true);
  assert.match(await view.locator('[data-pos-checkout-identity]').textContent(),/Merchant 333/);
});

test('a stale sandbox credential refresh cannot overwrite a newer production POS choice', options, async t => {
  const page=await cardPointeSettingsPage(t,websiteActivationSettings());
  await page.locator('[data-cardpointe-mode]').selectOption('uat');
  const sandbox=page.locator('form[data-env="uat"]');
  await page.evaluate(()=>{holdNextConfigRead=true;});
  await sandbox.locator('[type="submit"]').click();
  await page.waitForFunction(()=>typeof finishConfigRead==='function');
  await page.locator('[data-cardpointe-mode]').selectOption('production');
  const production=page.locator('[data-cardpointe-environment="production"]');
  await production.locator('[data-pos-checkout-enabled]').check();
  await production.locator('[data-pos-merchant-approved]').check();
  await production.locator('[data-save-pos-checkout]').click();
  await production.locator('[data-pos-checkout-status]').filter({hasText:'now offered'}).waitFor();
  await page.evaluate(()=>finishConfigRead());
  await sandbox.locator('[data-credential-status]').filter({hasText:'Sandbox credentials saved.'}).waitFor({state:'attached'});
  assert.equal(await production.locator('[data-pos-checkout-enabled]').isChecked(),true);
  assert.match(await production.locator('[data-pos-checkout-summary]').textContent(),/CardPointe is available/);
  assert.equal(await production.locator('[data-save-pos-checkout]').isDisabled(),true);
  assert.equal(await page.evaluate(()=>settingsState.pos_checkout.enabled),true);
});

test('a stored POS opt-in can be disabled under a production policy restriction without a connection test', options, async t => {
  const page=await cardPointeSettingsPage(t,websiteActivationSettings({pos_checkout:{environment:'production',
    stored_enabled:true,enabled:false,merchant_approved:true,activation_available:false,allow_external:true,
    merchant_id:'222',site:'fts',reason:'Production payments are disabled by the deployment.'}}));
  const view=page.locator('[data-cardpointe-environment="production"]');
  assert.equal(await view.locator('[data-pos-checkout-enabled]').isChecked(),true);
  assert.match(await view.locator('[data-pos-checkout-summary]').textContent(),/disabled by the deployment/);
  await view.locator('[data-pos-checkout-enabled]').uncheck();
  await view.locator('[data-save-pos-checkout]').click();
  await view.locator('[data-pos-checkout-status]').filter({hasText:'removed from new POS checkouts'}).waitFor();
  assert.equal(await page.evaluate(()=>settingsState.pos_checkout.stored_enabled),false);
  assert.equal(await page.evaluate(()=>posConnectionChecks),0);
});

test('website activation requires merchant approval and only changes website payment permission', options, async t => {
  const page = await cardPointeSettingsPage(t, websiteActivationSettings());
  const enable = page.locator('[data-enable-website-payments]');
  const disable = page.locator('[data-disable-website-payments]');
  const approval = page.locator('[data-website-merchant-approved]');
  const status = page.locator('[data-website-activation-status]');
  assert.match(await page.locator('[data-website-activation-identity]').textContent(), /Merchant 222.*fts.cardconnect.com/);
  assert.equal(await enable.isDisabled(), true);
  await enable.evaluate(button=>button.onclick());
  assert.equal(await page.evaluate(()=>requests.length), 0);
  await approval.check();
  await enable.click();
  await status.filter({hasText:'Live website payments enabled. No payment was charged by activation.'}).waitFor();
  assert.equal(await enable.isHidden(), true);
  assert.equal(await disable.isVisible(), true);
  assert.equal(await approval.isHidden(), true);
  const active = await page.evaluate(()=>({requests,settingsState,activationConnectionChecks,savedPasswords}));
  assert.deepEqual(active.requests,[{url:'/api/settings/cardpointe-storefront-activation',method:'PUT',
    body:{enabled:true,merchant_approved:true,merchant_id:'222',site:'fts',confirmation:'ACTIVATE WEBSITE'}}]);
  assert.equal(active.settingsState.storefront_activation.enabled,true);
  assert.equal(active.settingsState.activation.enabled,false);
  assert.equal(active.settingsState.environment,'production');
  assert.equal(active.activationConnectionChecks,1);
  assert.equal(active.savedPasswords.production,'production-secret');
  await disable.click();
  await status.filter({hasText:'Existing payments remain available for review and refunds.'}).waitFor();
  assert.equal(await enable.isVisible(),true);
  assert.equal(await enable.isDisabled(),true);
  assert.equal(await approval.isChecked(),false);
  assert.deepEqual(await page.evaluate(()=>requests.at(-1)),{url:'/api/settings/cardpointe-storefront-activation',method:'PUT',
    body:{enabled:false,merchant_approved:false,merchant_id:'222',site:'fts',confirmation:''}});
  assert.equal(await page.evaluate(()=>activationConnectionChecks),1);
  assert.equal(await page.evaluate(()=>settingsState.activation.enabled),false);
});

test('activation failure leaves checkout off and allows a corrected connection retry', options, async t => {
  const page = await cardPointeSettingsPage(t, websiteActivationSettings());
  await page.evaluate(()=>{testError='Could not verify the saved production connection. Website payments were not activated.';});
  await page.locator('[data-website-merchant-approved]').check();
  await page.locator('[data-enable-website-payments]').click();
  await page.locator('[data-website-activation-status]').filter({hasText:'Website payments were not activated.'}).waitFor();
  assert.equal(await page.evaluate(()=>settingsState.storefront_activation.enabled),false);
  assert.equal(await page.locator('[data-enable-website-payments]').isEnabled(),true);
  assert.equal(await page.locator('[data-cardpointe-mode]').isEnabled(),true);
  assert.equal(await page.locator('form[data-env="production"] [type="submit"]').isEnabled(),true);
  await page.evaluate(()=>{testError='';});
  await page.locator('[data-enable-website-payments]').click();
  await page.locator('[data-website-activation-status]').filter({hasText:'Live website payments enabled.'}).waitFor();
  assert.equal(await page.evaluate(()=>settingsState.storefront_activation.enabled),true);
  assert.equal(await page.evaluate(()=>activationConnectionChecks),2);
});

test('activation locks the merchant and checkout controls until the connection check completes', options, async t => {
  const page = await cardPointeSettingsPage(t, websiteActivationSettings());
  await page.evaluate(()=>{holdActivation=true;});
  await page.locator('[data-website-merchant-approved]').check();
  await page.locator('[data-enable-website-payments]').click();
  await page.waitForFunction(()=>typeof finishActivation==='function');
  assert.equal(await page.locator('[data-cardpointe-mode]').isDisabled(),true);
  assert.equal(await page.locator('[data-save-mode]').isDisabled(),true);
  assert.equal(await page.locator('[data-website-merchant-approved]').isDisabled(),true);
  assert.equal(await page.locator('form[data-env="production"]').evaluate(form=>[...form.elements].every(control=>control.disabled)),true);
  await page.evaluate(async()=>{
    document.querySelector('[data-enable-website-payments]').onclick();
    document.querySelector('[data-save-mode]').onclick();
    await document.querySelector('form[data-env="production"] [data-test]').onclick();
  });
  assert.equal(await page.evaluate(()=>requests.length),1);
  await page.evaluate(()=>finishActivation());
  await page.locator('[data-website-activation-status]').filter({hasText:'Live website payments enabled.'}).waitFor();
  assert.equal(await page.locator('[data-cardpointe-mode]').isEnabled(),true);
  assert.equal(await page.locator('form[data-env="production"] [data-test]').isEnabled(),true);
});

test('website activation follows the applied environment and respects deployment restrictions', options, async t => {
  const page = await cardPointeSettingsPage(t, websiteActivationSettings({environment:'uat'}));
  await page.locator('[data-cardpointe-mode]').selectOption('production');
  assert.equal(await page.locator('[data-website-merchant-approved]').isDisabled(),true);
  assert.equal(await page.locator('[data-enable-website-payments]').isDisabled(),true);
  assert.match(await page.locator('[data-website-activation-summary]').textContent(),/Use Production for checkout/);
  await page.locator('[data-save-mode]').click();
  await page.locator('[data-mode-status]').filter({hasText:'Checkout environment changed to Production.'}).waitFor();
  assert.equal(await page.locator('[data-website-merchant-approved]').isEnabled(),true);
  await page.evaluate(()=>{
    settingsState.storefront_activation.activation_available=false;
    settingsState.storefront_activation.reason="Website payments are disabled by this deployment's production payment setting.";
    return bindCardPointeSettings(document.querySelector('#settings'));
  });
  assert.equal(await page.locator('[data-website-merchant-approved]').isDisabled(),true);
  assert.match(await page.locator('[data-website-activation-summary]').textContent(),/deployment's production payment setting/);
  assert.equal(await page.locator('form[data-env="production"] [data-test]').isEnabled(),true);
  assert.equal(await page.evaluate(()=>requests.some(request=>request.url.includes('activation'))),false);
});

test('saving a different production merchant requires fresh website approval', options, async t => {
  const page = await cardPointeSettingsPage(t, websiteActivationSettings());
  await page.locator('[data-website-merchant-approved]').check();
  const form = page.locator('form[data-env="production"]');
  await form.locator('[name="merchant_id"]').fill('333');
  await form.locator('[name="password"]').fill('new-merchant-secret');
  await form.locator('[type="submit"]').click();
  await waitForSettingsStatus(form,'Production credentials saved.');
  assert.equal(await page.locator('[data-website-merchant-approved]').isChecked(),false);
  assert.equal(await page.locator('[data-enable-website-payments]').isDisabled(),true);
  assert.match(await page.locator('[data-website-activation-identity]').textContent(),/Merchant 333/);
  await page.locator('[data-website-merchant-approved]').check();
  await page.locator('[data-enable-website-payments]').click();
  await page.locator('[data-website-activation-status]').filter({hasText:'Live website payments enabled.'}).waitFor();
  assert.equal(await page.evaluate(()=>requests.at(-1).body.merchant_id),'333');
});

test('an older sandbox settings refresh cannot hide a completed website activation', options, async t => {
  const page = await cardPointeSettingsPage(t, websiteActivationSettings());
  await page.locator('[data-cardpointe-mode]').selectOption('uat');
  await page.evaluate(()=>{holdNextConfigRead=true;});
  await page.locator('form[data-env="uat"] [type="submit"]').click();
  await page.waitForFunction(()=>typeof finishConfigRead==='function');
  await page.locator('[data-cardpointe-mode]').selectOption('production');
  await page.locator('[data-website-merchant-approved]').check();
  await page.locator('[data-enable-website-payments]').click();
  await page.locator('[data-website-activation-status]').filter({hasText:'Live website payments enabled.'}).waitFor();
  await page.evaluate(()=>finishConfigRead());
  await page.waitForFunction(()=>document.querySelector('form[data-env="uat"] [data-credential-status]').textContent.includes('Sandbox credentials saved.'));
  assert.equal(await page.locator('[data-enable-website-payments]').isHidden(),true);
  assert.equal(await page.locator('[data-disable-website-payments]').isVisible(),true);
  assert.match(await page.locator('[data-website-activation-summary]').textContent(),/Live website payments are enabled/);
  assert.equal(await page.evaluate(()=>activationConnectionChecks),1);
});

test('an older sandbox refresh cannot replace a newer approved production merchant', options, async t => {
  const page = await cardPointeSettingsPage(t, websiteActivationSettings());
  await page.locator('[data-cardpointe-mode]').selectOption('uat');
  await page.evaluate(()=>{holdNextConfigRead=true;});
  await page.locator('form[data-env="uat"] [type="submit"]').click();
  await page.waitForFunction(()=>typeof finishConfigRead==='function');
  await page.locator('[data-cardpointe-mode]').selectOption('production');
  const production=page.locator('form[data-env="production"]');
  await production.locator('[name="merchant_id"]').fill('333');
  await production.locator('[name="password"]').fill('new-merchant-secret');
  await production.locator('[type="submit"]').click();
  await waitForSettingsStatus(production,'Production credentials saved.');
  await page.locator('[data-website-merchant-approved]').check();
  await page.locator('[data-enable-website-payments]').click();
  await page.locator('[data-website-activation-status]').filter({hasText:'Live website payments enabled.'}).waitFor();
  await page.evaluate(()=>finishConfigRead());
  await page.waitForFunction(()=>document.querySelector('form[data-env="uat"] [data-credential-status]').textContent.includes('Sandbox credentials saved.'));
  assert.equal(await production.locator('[name="merchant_id"]').inputValue(),'333');
  assert.match(await page.locator('[data-website-activation-identity]').textContent(),/Merchant 333/);
  assert.equal(await page.locator('[data-disable-website-payments]').isVisible(),true);
  await page.locator('[data-disable-website-payments]').click();
  await page.locator('[data-website-activation-status]').filter({hasText:'New website payments disabled.'}).waitFor();
  assert.equal(await page.evaluate(()=>requests.at(-1).body.merchant_id),'333');
});

test('production credentials save and test independently while sandbox checkout and other drafts are retained', options, async t => {
  const page = await cardPointeSettingsPage(t);
  const sandbox = page.locator('form[data-env="uat"]');
  await sandbox.locator('[name="username"]').fill('unsaved-sandbox-user');
  await sandbox.locator('[name="password"]').fill('unsaved-sandbox-secret');
  const production = await fillProductionCredentials(page);
  await production.locator('[type="submit"]').click();
  await waitForSettingsStatus(production, 'Production credentials saved.');
  assert.equal(await production.locator('[name="password"]').inputValue(), '');
  assert.equal(await production.locator('[name="password"]').getAttribute('required'), null);
  assert.equal(await production.locator('[data-test]').isEnabled(), true);
  assert.equal(await sandbox.locator('[name="username"]').inputValue(), 'unsaved-sandbox-user');
  assert.equal(await sandbox.locator('[name="password"]').inputValue(), 'unsaved-sandbox-secret');
  assert.equal(await page.locator('[data-cardpointe-mode]').inputValue(), 'production');
  assert.match(await page.locator('[data-current-mode]').textContent(), /Sandbox/);
  await production.locator('[data-test]').click();
  await waitForSettingsStatus(production, 'Production connection verified');
  const saved = await page.evaluate(() => ({requests, mode:settingsState.environment, passwords:savedPasswords,
    localStorage:localStorage.length, sessionStorage:sessionStorage.length}));
  assert.deepEqual(saved.requests.map(({url, method}) => ({url, method})), [
    {url:'/api/settings/cardpointe/production', method:'PUT'},
    {url:'/api/settings/cardpointe/production/test', method:'POST'},
  ]);
  assert.equal(saved.requests[0].body.site, 'fts.cardconnect.com');
  assert.equal(saved.requests[0].body.password, 'production-secret');
  assert.deepEqual(saved.requests[1].body, {});
  assert.equal(saved.mode, 'uat');
  assert.deepEqual(saved.passwords, {uat:'sandbox-secret', production:'production-secret'});
  assert.equal(saved.localStorage + saved.sessionStorage, 0);
  // Re-saving the same account may retain its saved password; reopening the page never displays it.
  await production.locator('[type="submit"]').click();
  await waitForSettingsStatus(production, 'Production credentials saved.');
  assert.equal(await page.evaluate(() => requests.at(-1).body.password), '');
  assert.equal(await page.evaluate(() => savedPasswords.production), 'production-secret');
  await page.evaluate(() => bindCardPointeSettings(document.querySelector('#settings')));
  assert.equal(await production.locator('[name="site"]').inputValue(), 'fts');
  assert.equal(await production.locator('[name="username"]').inputValue(), 'production-user');
  assert.equal(await production.locator('[name="password"]').inputValue(), '');
  assert.equal(await production.locator('[data-test]').isEnabled(), true);
  assert.equal(await page.locator('[data-cardpointe-mode]').inputValue(), 'uat');
});

test('a blocked checkout switch leaves production credential saving and connection tests available', options, async t => {
  const page = await cardPointeSettingsPage(t);
  await page.evaluate(() => {modeError = 'Refund and remove sandbox orders before switching to Production.';});
  await page.locator('[data-cardpointe-mode]').selectOption('production');
  await page.locator('[data-save-mode]').click();
  await page.locator('[data-mode-status]').filter({hasText:'Refund and remove sandbox orders'}).waitFor();
  assert.equal(await page.locator('[data-cardpointe-mode]').inputValue(), 'production');
  assert.match(await page.locator('[data-current-mode]').textContent(), /Sandbox/);
  const production = await fillProductionCredentials(page);
  await production.locator('[type="submit"]').click();
  await waitForSettingsStatus(production, 'Production credentials saved.');
  await page.evaluate(() => {testError = 'CardPointe rejected the API credentials (HTTP 401).';});
  await production.locator('[data-test]').click();
  await waitForSettingsStatus(production, 'HTTP 401');
  assert.match(await page.locator('[data-global-status]').textContent(), /HTTP 401/);
  assert.equal(await production.locator('[data-test]').isEnabled(), true);
  await page.evaluate(() => {testError = '';});
  await production.locator('[data-test]').click();
  await waitForSettingsStatus(production, 'Production connection verified');
  assert.equal(await page.evaluate(() => settingsState.environment), 'uat');
  assert.equal(await page.locator('[data-cardpointe-mode]').inputValue(), 'production');
  assert.match(await page.locator('[data-mode-status]').textContent(), /Refund and remove sandbox orders/);
  assert.deepEqual(await page.evaluate(() => requests.map(request => request.url)), [
    '/api/settings/cardpointe-mode', '/api/settings/cardpointe/production',
    '/api/settings/cardpointe/production/test', '/api/settings/cardpointe/production/test',
  ]);
});

test('credential save failures show beside the form and preserve independent drafts and control states', options, async t => {
  const page = await cardPointeSettingsPage(t);
  const sandbox = page.locator('form[data-env="uat"]');
  await sandbox.locator('[name="merchant_id"]').fill('333');
  await sandbox.locator('[name="password"]').fill('pending-sandbox-secret');
  const production = await fillProductionCredentials(page);
  await page.evaluate(() => {saveError = 'Enter the assigned CardPointe HTTPS API URL or site identifier.';});
  await production.locator('[type="submit"]').click();
  await waitForSettingsStatus(production, 'Enter the assigned CardPointe');
  assert.match(await page.locator('[data-global-status]').textContent(), /Enter the assigned CardPointe/);
  assert.equal(await production.locator('[type="submit"]').isEnabled(), true);
  assert.equal(await production.locator('[data-test]').isDisabled(), true);
  assert.equal(await production.locator('[name="password"]').inputValue(), '');
  assert.equal(await production.locator('[name="site"]').inputValue(), 'fts.cardconnect.com');
  assert.equal(await sandbox.locator('[name="merchant_id"]').inputValue(), '333');
  assert.equal(await sandbox.locator('[name="password"]').inputValue(), 'pending-sandbox-secret');
  assert.equal(await sandbox.locator('[data-test]').isEnabled(), true);
  assert.equal(await page.evaluate(() => settingsState.environments.production.configured), false);
});

test('checkout mode changes and sandbox credential saves retain production drafts and never activate payments', options, async t => {
  const page = await cardPointeSettingsPage(t);
  const production = await fillProductionCredentials(page);
  await page.locator('[data-cardpointe-mode]').selectOption('production');
  await page.locator('[data-save-mode]').click();
  await page.locator('[data-mode-status]').filter({hasText:'Checkout environment changed to Production.'}).waitFor();
  assert.equal(await production.locator('[name="password"]').inputValue(), 'production-secret');
  assert.equal(await production.locator('[name="site"]').inputValue(), 'fts.cardconnect.com');
  await page.locator('[data-cardpointe-mode]').selectOption('uat');
  const sandbox = page.locator('form[data-env="uat"]');
  await sandbox.locator('[type="submit"]').click();
  await waitForSettingsStatus(sandbox, 'Sandbox credentials saved.');
  await sandbox.locator('[data-test]').click();
  await waitForSettingsStatus(sandbox, 'Sandbox connection verified');
  assert.equal(await production.locator('[name="password"]').inputValue(), 'production-secret');
  assert.equal(await page.locator('[data-cardpointe-mode]').inputValue(), 'uat');
  assert.match(await page.locator('[data-current-mode]').textContent(), /Production/);
  assert.equal(await page.evaluate(() => settingsState.activation.enabled), false);
  assert.deepEqual(await page.evaluate(() => requests.map(request => request.url)), [
    '/api/settings/cardpointe-mode', '/api/settings/cardpointe/uat', '/api/settings/cardpointe/uat/test',
  ]);
});

test('credential configuration remains usable when sandbox checkout is unavailable', options, async t => {
  const page = await cardPointeSettingsPage(t, {sandbox_ledger_available:false});
  assert.equal(await page.locator('[data-cardpointe-mode]').isEnabled(), true);
  assert.equal(await page.locator('[data-cardpointe-mode] [value="uat"]').evaluate(option => option.disabled), false);
  assert.equal(await page.locator('[data-save-mode]').isDisabled(), true);
  const production = await fillProductionCredentials(page);
  await production.locator('[type="submit"]').click();
  await waitForSettingsStatus(production, 'Production credentials saved.');
  await production.locator('[data-test]').click();
  await waitForSettingsStatus(production, 'Production connection verified');
  assert.equal(await page.evaluate(() => settingsState.environment), 'uat');
  assert.deepEqual(await page.evaluate(() => requests.map(request => request.url)), [
    '/api/settings/cardpointe/production', '/api/settings/cardpointe/production/test',
  ]);
});

test('checkout can leave sandbox for production when sandbox posting is no longer available', options, async t => {
  const page = await cardPointeSettingsPage(t, {sandbox_ledger_available:false});
  await page.locator('[data-cardpointe-mode]').selectOption('production');
  assert.equal(await page.locator('[data-save-mode]').isEnabled(), true);
  await page.locator('[data-save-mode]').click();
  await page.locator('[data-mode-status]').filter({hasText:'Checkout environment changed to Production.'}).waitFor();
  assert.match(await page.locator('[data-current-mode]').textContent(), /Production/);
  assert.equal(await page.locator('[data-cardpointe-mode]').inputValue(), 'production');
  await page.locator('[data-cardpointe-mode]').selectOption('uat');
  assert.equal(await page.locator('form[data-env="uat"]').isVisible(), true);
  assert.equal(await page.locator('[data-save-mode]').isDisabled(), true);
  assert.match(await page.locator('[data-current-mode]').textContent(), /Production/);
  assert.equal(await page.evaluate(() => settingsState.activation.enabled), false);
  assert.deepEqual(await page.evaluate(() => requests), [
    {url:'/api/settings/cardpointe-mode', body:{environment:'production'}, method:'PUT'},
  ]);
});

test('settings initially show only the active environment and fetch only its tools', options, async t => {
  for (const environment of ['production','uat']) {
    const page = await cardPointeSettingsPage(t, {environment});
    const other = environment === 'uat' ? 'production' : 'uat';
    const view = page.locator(`[data-cardpointe-environment="${environment}"]`);
    assert.equal(await view.isVisible(), true);
    assert.equal(await page.locator(`[data-cardpointe-environment="${other}"]`).isHidden(), true);
    assert.equal(await page.locator('form[data-env]:visible').count(), 1);
    assert.equal(await page.locator('[data-cardpointe-mode]').inputValue(), environment);
    assert.equal(await page.locator('[data-view-mode]').isHidden(), true);
    assert.equal(await page.locator('[data-save-mode]').isDisabled(), true);
    assert.deepEqual(await view.locator('[data-cardpointe-tool]').evaluateAll(nodes=>nodes.map(node=>node.dataset.cardpointeTool)),
      environment==='uat' ? ['sandbox','test-accounts','pos-checkout','terminal','settlement','funding'] : ['activation','pos-checkout','terminal','settlement','funding','review']);
    assert.equal(await view.locator('select[name="environment"]').count(), 0);
    assert.deepEqual(await page.evaluate(()=>getRequests), environment==='uat' ? [
      '/api/settings/cardpointe','/api/settings/cardpointe/sandbox','/api/settings/cardpointe/test-accounts',
      '/api/settings/cardpointe-terminal?environment=uat',
    ] : [
      '/api/settings/cardpointe','/api/settings/cardpointe-terminal?environment=production',
      '/api/settings/cardpointe/production/review',
    ]);
    assert.equal(await page.evaluate(()=>Boolean(document.querySelector('[data-cardpointe-mode]').compareDocumentPosition(
      document.querySelector('form[data-env]')) & Node.DOCUMENT_POSITION_FOLLOWING)), true);
  }
});

test('changing the settings view retains drafts and loads each environment once without changing checkout', options, async t => {
  const page = await cardPointeSettingsPage(t, {environment:'production'});
  const production = await fillProductionCredentials(page);
  await page.locator('[data-cardpointe-mode]').selectOption('uat');
  const sandbox = page.locator('form[data-env="uat"]');
  assert.equal(await sandbox.isVisible(), true);
  assert.equal(await production.isHidden(), true);
  assert.match(await page.locator('[data-view-mode]').textContent(), /Showing Sandbox settings\. Production is still active for checkout\./);
  await sandbox.locator('[name="username"]').fill('sandbox-draft');
  await sandbox.locator('[name="password"]').fill('sandbox-draft-secret');
  const reads = await page.evaluate(()=>getRequests.length);
  await page.locator('[data-cardpointe-mode]').selectOption('production');
  assert.equal(await production.locator('[name="password"]').inputValue(), 'production-secret');
  assert.equal(await page.locator('[data-cardpointe-environment="production"] [data-cardpointe-tool="review"]').isVisible(), true);
  assert.equal(await page.locator('[data-cardpointe-environment="uat"] [data-cardpointe-tool="sandbox"]').isHidden(), true);
  await page.locator('[data-cardpointe-mode]').selectOption('uat');
  assert.equal(await sandbox.locator('[name="username"]').inputValue(), 'sandbox-draft');
  assert.equal(await sandbox.locator('[name="password"]').inputValue(), 'sandbox-draft-secret');
  assert.equal(await page.evaluate(()=>getRequests.length), reads);
  assert.deepEqual(await page.evaluate(()=>requests), []);
  assert.equal(await page.evaluate(()=>settingsState.environment), 'production');
});

test('missing sandbox credentials can be configured before applying sandbox checkout', options, async t => {
  const page = await cardPointeSettingsPage(t, {environment:'production',environments:{
    uat:{configured:false,site:'',merchant_id:'',username:''},
    production:{configured:true,site:'fts',merchant_id:'222',username:'production-user'},
  }});
  await page.locator('[data-cardpointe-mode]').selectOption('uat');
  await page.locator('[data-save-mode]').click();
  await page.locator('[data-mode-status]').filter({hasText:'Configure sandbox credentials before switching.'}).waitFor();
  assert.match(await page.locator('[data-current-mode]').textContent(), /Production/);
  assert.match(await page.locator('[data-view-mode]').textContent(), /Production is still active for checkout/);
  const sandbox = page.locator('form[data-env="uat"]');
  await sandbox.locator('[name="site"]').fill('fts-uat.cardconnect.com');
  await sandbox.locator('[name="merchant_id"]').fill('111');
  await sandbox.locator('[name="username"]').fill('sandbox-user');
  await sandbox.locator('[name="password"]').fill('sandbox-secret');
  await sandbox.locator('[type="submit"]').click();
  await waitForSettingsStatus(sandbox, 'Sandbox credentials saved.');
  await sandbox.locator('[data-test]').click();
  await waitForSettingsStatus(sandbox, 'Sandbox connection verified');
  assert.equal(await page.evaluate(()=>settingsState.environment), 'production');
  await page.locator('[data-save-mode]').click();
  await page.locator('[data-mode-status]').filter({hasText:'Checkout environment changed to Sandbox.'}).waitFor();
  assert.equal(await page.evaluate(()=>settingsState.environment), 'uat');
  assert.equal(await page.locator('[data-view-mode]').isHidden(), true);
  assert.equal(await page.locator('form[data-env="production"]').isHidden(), true);
  assert.equal(await page.locator('[data-cardpointe-tool="test-accounts"] button').isEnabled(), true);
  assert.deepEqual(await page.evaluate(()=>requests.map(request=>request.url)), [
    '/api/settings/cardpointe-mode','/api/settings/cardpointe/uat','/api/settings/cardpointe/uat/test','/api/settings/cardpointe-mode',
  ]);
});

test('settlement and funding reports use their viewed environment and retain separate inputs', options, async t => {
  const page = await cardPointeSettingsPage(t, {environment:'production'});
  for (const environment of ['production','uat']) {
    await page.locator('[data-cardpointe-mode]').selectOption(environment);
    const view = page.locator(`[data-cardpointe-environment="${environment}"]`);
    const settlement = view.locator('[data-cardpointe-tool="settlement"]');
    const funding = view.locator('[data-cardpointe-tool="funding"]');
    assert.equal(await settlement.locator('[name="batch_id"]').inputValue(), '');
    await settlement.locator('[name="batch_id"]').fill(environment==='production'?'777':'888');
    await funding.locator('[name="funding_date"]').fill('2026-12-14');
    assert.equal(await settlement.locator('[name="environment"]').inputValue(), environment);
    // The submit handler is bound to this view, even if a stale field value is changed programmatically.
    await view.locator('input[name="environment"]').evaluateAll(fields=>fields.forEach(field=>{field.value='incorrect';}));
    await settlement.locator('button').click();
    await settlement.locator('[role="status"]').filter({hasText:'No transactions returned'}).waitFor();
    await funding.locator('button').click();
    await funding.locator('[role="status"]').filter({hasText:'No ledger changes.'}).waitFor();
  }
  assert.deepEqual(await page.evaluate(()=>requests.map(request=>({url:request.url,environment:request.body.environment}))), [
    {url:'/api/settings/cardpointe-settlement/report',environment:'production'},
    {url:'/api/settings/cardpointe-funding/report',environment:'production'},
    {url:'/api/settings/cardpointe-settlement/report',environment:'uat'},
    {url:'/api/settings/cardpointe-funding/report',environment:'uat'},
  ]);
  await page.locator('[data-cardpointe-mode]').selectOption('production');
  const production = page.locator('[data-cardpointe-environment="production"]');
  assert.equal(await production.locator('[name="batch_id"]').inputValue(), '777');
  assert.equal(await production.locator('[name="funding_date"]').inputValue(), '2026-12-14');
});

test('hidden environment responses cannot overwrite the visible status or terminal configuration', options, async t => {
  const page = await cardPointeSettingsPage(t);
  const sandbox = page.locator('form[data-env="uat"]');
  await page.evaluate(()=>{holdTestEnvironment='uat';holdTerminalEnvironment='production';});
  await sandbox.locator('[data-test]').click();
  await page.waitForFunction(()=>typeof finishConnectionTest==='function');
  const production = await fillProductionCredentials(page);
  await page.waitForFunction(()=>typeof finishTerminalRead==='function');
  assert.match(await page.locator('[data-cardpointe-environment="production"] [data-cardpointe-tool="terminal"] h3').textContent(), /Production/);
  await production.locator('[type="submit"]').click();
  await waitForSettingsStatus(production, 'Production credentials saved.');
  await page.evaluate(()=>finishConnectionTest());
  await page.waitForFunction(()=>document.querySelector('form[data-env="uat"] [data-credential-status]').textContent.includes('Sandbox connection verified'));
  assert.match(await page.locator('[data-global-status]').textContent(), /Production credentials saved/);
  assert.equal(await sandbox.isHidden(), true);
  await page.locator('[data-cardpointe-mode]').selectOption('uat');
  await page.evaluate(()=>finishTerminalRead());
  await page.waitForFunction(()=>document.querySelector('[data-cardpointe-environment="production"] [data-cardpointe-tool="terminal"] input[name="merchant_id"]'));
  const activeTerminal=page.locator('[data-cardpointe-environment="uat"] [data-cardpointe-tool="terminal"]');
  assert.match(await activeTerminal.locator('h3').textContent(), /Sandbox \/ UAT/);
  assert.equal(await activeTerminal.locator('[name="merchant_id"]').inputValue(), '111');
  assert.equal(await page.locator('[data-cardpointe-environment="production"]').isHidden(), true);
});

test('an older credential refresh cannot reverse the displayed checkout environment after a successful switch', options, async t => {
  const page = await cardPointeSettingsPage(t);
  const production = await fillProductionCredentials(page);
  await page.evaluate(()=>{holdNextConfigRead=true;});
  await production.locator('[type="submit"]').click();
  await page.waitForFunction(()=>typeof finishConfigRead==='function');
  await page.locator('[data-save-mode]').click();
  await page.locator('[data-mode-status]').filter({hasText:'Checkout environment changed to Production.'}).waitFor();
  await page.evaluate(()=>finishConfigRead());
  await waitForSettingsStatus(production, 'Production credentials saved.');
  assert.equal(await page.evaluate(()=>settingsState.environment), 'production');
  assert.match(await page.locator('[data-current-mode]').textContent(), /Production/);
  assert.equal(await page.locator('[data-view-mode]').isHidden(), true);
  assert.equal(await page.locator('[data-save-mode]').isDisabled(), true);
});

async function posPaymentChoicePage(t,kind='order') {
  const page=await browserPage(t);
  await page.addScriptTag({path:'app/static/cardpointe-production.js'});
  await page.evaluate(kind=>{
    window.calls=[];window.mounts=[];
    window.POSCardPointeTokenizer={mount:(_node,site,done,_failed,options)=>{
      mounts.push({site,options});window.finishCardEntry=done;return ()=>{};
    }};
    const endpoint=kind==='register'?'/api/register':'/api/orders';
    const order={request_key:'optional-pos-checkout-001',expected_payment_total:'26.03',payment:{method:'credit_card',amount:'25.00'},
      expected_total:'100.00',wire_out:{destination:'Synthetic florist'}};
    const api={get:async url=>{
      calls.push({url,method:'GET'});
      if(url.includes('/context'))return {enabled:true,recovery_enabled:true,site:'example',allow_external:true,terminal_enabled:false,unresolved:[]};
      const error=new Error('Not found');error.status=404;throw error;
    },post:async(url,body)=>{
      calls.push({url,method:'POST',body:structuredClone(body)});
      if(url.endsWith('/preflight'))return {ok:true,checkout_key:order.request_key,amount_cents:2603};
      return {ok:true,entity_id:42};
    }};
    window.outcome=POSCardPointeProduction.checkout(order,api,{preflight:endpoint+'/cardpointe/production/preflight',
      submit:endpoint+'/cardpointe/production/submit'});
  },kind);
  return page;
}

test('existing terminal choice works before CardPointe validation, including partial and wire-out drafts', options, async t => {
  for(const kind of ['order','register']){
    const page=await posPaymentChoicePage(t,kind);
    page.on('dialog',dialog=>dialog.accept());
    assert.match(await page.locator('dialog [data-total]').textContent(),/Payment amount: \$26\.03/);
    assert.equal(await page.evaluate(()=>mounts.length),0);
    assert.equal(await page.evaluate(()=>calls.filter(x=>x.method==='POST').length),0);
    await page.getByRole('button',{name:'Record payment from existing terminal'}).click();
    const result=await page.evaluate(async()=>({outcome:await outcome,calls,mounts,pending:sessionStorage.getItem('pos-cardpointe-unresolved-reference')}));
    assert.deepEqual(result.outcome,{external:true});
    assert.equal(result.calls[0].url,'/api/cardpointe/production/context?scope='+kind);
    assert.equal(result.calls.every(call=>call.method==='GET'),true);
    assert.equal(result.mounts.length,0);
    assert.equal(result.pending,null);
  }
});

test('CardPointe choice validates the amount then opens secure entry with CVV and submits once', options, async t => {
  const page=await posPaymentChoicePage(t);
  await page.getByRole('button',{name:'Charge with CardPointe',exact:true}).click();
  await page.waitForFunction(()=>typeof finishCardEntry==='function');
  assert.deepEqual(await page.evaluate(()=>mounts),[{site:'example',options:{requireCvv:true}}]);
  assert.equal(await page.locator('[data-external]').count(),0);
  assert.match(await page.locator('dialog [data-total]').textContent(),/Total to charge: \$26\.03/);
  await page.evaluate(()=>finishCardEntry({token:'9000000000000001',expiry:'1230'}));
  await page.locator('[data-pay]').evaluate(button=>{button.click();button.click();});
  const result=await page.evaluate(async()=>({outcome:await outcome,calls,mounts,pending:sessionStorage.getItem('pos-cardpointe-unresolved-reference')}));
  assert.equal(result.outcome.result.entity_id,42);
  const posts=result.calls.filter(call=>call.method==='POST');
  assert.equal(posts.length,2);
  assert.match(posts[0].url,/\/preflight$/);
  assert.match(posts[1].url,/\/submit$/);
  assert.equal(posts[1].body.token,'9000000000000001');
  assert.equal(posts[1].body.expiry,'1230');
  assert.equal(result.pending,null);
});

test('external payment confirmation can be declined and cancelling the choice never charges', options, async t => {
  const page=await posPaymentChoicePage(t);
  page.on('dialog',dialog=>dialog.dismiss());
  await page.getByRole('button',{name:'Record payment from existing terminal'}).click();
  assert.equal(await page.locator('dialog').count(),1);
  assert.equal(await page.evaluate(()=>calls.filter(call=>call.method==='POST').length),0);
  await page.keyboard.press('Escape');
  const result=await page.evaluate(async()=>({outcome:await outcome,calls,mounts}));
  assert.deepEqual(result.outcome,{cancelled:true});
  assert.equal(result.mounts.length,0);
  assert.equal(result.calls.every(call=>call.method==='GET'),true);
});

test('a fresh browser session recovers a prior reference without sending a card token', options, async t => {
  const page = await browserPage(t);
  await page.addScriptTag({path:'app/static/cardpointe-production.js'});
  page.on('dialog', dialog => dialog.accept());
  const result = await page.evaluate(async () => {
    const calls=[];
    const api={get:async url=>url.split('?')[0].endsWith('/context')?{enabled:true,unresolved:[{reference:'production-test-002',status:'uncertain'}]}:{status:'uncertain'},
      post:async(url,body)=>{calls.push({url,body});return url==='/submit'?{ok:true}:{status:'approved'};}};
    const outcome=await POSCardPointeProduction.checkout({request_key:'production-test-001'},api,
      {preflight:'/preflight',submit:'/submit'});
    return {outcome,calls,pending:sessionStorage.getItem('pos-cardpointe-unresolved-reference')};
  });
  assert.equal(result.calls.length,2);
  assert.match(result.calls[0].url,/production-test-002$/);
  assert.equal(result.calls[1].body.checkout.request_key,'production-test-002');
  assert.equal(result.calls[1].body.token,null);
  assert.equal(result.pending,null);
  assert.equal(result.outcome.result.ok,true);
});

test('saved Take Order checkout can be recovered without re-entering the form', options, async t => {
  const page = await browserPage(t);
  await page.addScriptTag({path:'app/static/cardpointe-production.js'});
  page.on('dialog', dialog => dialog.accept());
  const result = await page.evaluate(async () => {
    const key='production-test-002',calls=[];
    const original={request_key:key,sender_name:'Example customer',recipient_name:'Example recipient',expected_payment_total:45};
    const api={get:async url=>url.split('?')[0].endsWith('/context')?{enabled:true,unresolved:[{reference:key}]}:
      url.endsWith('/draft')?{kind:'order',body:original}:{status:'approved'},
      post:async(url,body)=>{calls.push({url,body});return {ok:true,entity_id:1};}};
    const outcome=await POSCardPointeProduction.restoreOrder(api);
    return {outcome,calls};
  });
  assert.equal(result.outcome.result.entity_id,1);
  assert.equal(result.calls.length,1);
  assert.equal(result.calls[0].body.checkout.sender_name,'Example customer');
  assert.equal(result.calls[0].body.token,null);
});

test('saved account and register checkouts retain their original details in a browser', options, async t => {
  const page=await browserPage(t);
  await page.addScriptTag({path:'app/static/cardpointe-production.js'});
  page.on('dialog', dialog=>dialog.accept());
  const result=await page.evaluate(async()=>{
    const key='production-test-002',calls=[];
    let kind='register';
    const register={request_key:key,method:'credit_card',sender:{name:'Example'}};
    const collection={request_key:key,method:'credit_card',amount:'10'};
    const api={get:async url=>url.split('?')[0].endsWith('/context')?{enabled:true,unresolved:[{reference:key}]}:
      url.endsWith('/draft')?{kind,body:kind==='register'?register:{request_key:key,customer_id:'42',checkout:collection}}:{status:'approved'},
      post:async(url,body)=>{calls.push({url,body});return {ok:true};}};
    await POSCardPointeProduction.restoreRegister(api);
    kind='collection';
    await POSCardPointeProduction.restoreCollection(api,'42');
    return calls;
  });
  assert.equal(result.length,2);
  assert.equal(result[0].url,'/api/register/cardpointe/production/submit');
  assert.equal(result[0].body.checkout.sender.name,'Example');
  assert.equal(result[1].url,'/api/collections/accounts/42/cardpointe/production/submit');
  assert.equal(result[1].body.checkout.amount,'10');
  assert.ok(result.every(call=>call.body.token===null));
});

test('opening a checkout identifies the correct recovery screen without submitting payment', options, async t => {
  const page=await browserPage(t);
  await page.addScriptTag({path:'app/static/cardpointe-production.js'});
  const result=await page.evaluate(async()=>{
    const calls=[];
    const api={get:async url=>{calls.push(url);return url.split('?')[0].endsWith('/context')?
      {enabled:true,unresolved:[{reference:'production-test-002'}]}:
      {kind:'register',body:{request_key:'production-test-002',sender:{name:'Private name'}}};},
      post:async()=>{throw Error('unexpected payment call');}};
    const message=await POSCardPointeProduction.recoveryNotice(api,'order');
    document.querySelector('#mount').textContent=message;
    return {message,calls};
  });
  assert.match(result.message,/Retail Register/);
  assert.doesNotMatch(result.message,/Private name/);
  assert.equal(result.calls.length,2);
});

test('storefront recovery displays only a verified order confirmation without another charge', options, async t => {
  const page=await browserPage(t);
  await page.addScriptTag({path:'app/static/storefront-payment.js'});
  const result=await page.evaluate(async()=>{
    const saved={request_key:'a'.repeat(32),secret:'b'.repeat(43),submitted:true},calls=[];
    sessionStorage.setItem('flower-shop-payment-reference',JSON.stringify(saved));
    window.fetch=async(url,options)=>{
      calls.push({url,body:JSON.parse(options.body)});
      return {ok:true,json:async()=>({status:'posted',reference:'AAAAAAAAAAAA',
        confirmation:{order_number:'100-Web',amount_cents:1000,payment_method:'credit_card'}})};
    };
    const receipt=await POSStorefrontPayment.recover();
    return {receipt,calls,pending:sessionStorage.getItem('flower-shop-payment-reference')};
  });
  assert.equal(result.receipt.confirmation.order_number,'100-Web');
  assert.equal(result.receipt.confirmation.amount_cents,1000);
  assert.equal(result.calls.length,1);
  assert.match(result.calls[0].url,/\/status$/);
  assert.equal(result.pending,null);
});

async function storefrontPage(t) {
  const page=await browserPage(t);
  const template=fs.readFileSync('app/static/storefront-payment.html','utf8')
    .replace('{name}', 'Garden Florist').replace('{logo}', '').replace('{logos}', '');
  await page.setContent('<!doctype html>'+template);
  await page.addStyleTag({path:'app/static/storefront.css'});
  await page.addScriptTag({path:'app/static/storefront-payment.js'});
  return page;
}

test('storefront keeps the payment reference if the order confirmation is missing', options, async t => {
  const page=await storefrontPage(t);
  await page.evaluate(()=>{
    const key='a'.repeat(32),secret='b'.repeat(43);
    window.fetch=async(url)=>({ok:true,json:async()=>url.endsWith('/quote')?
      {request_key:key,secret,site:'example',subtotal_cents:1000,tax_cents:0,delivery_cents:0,fee_cents:0,amount_cents:1000}:
      {status:'posted',reference:'AAAAAAAAAAAA'}});
    window.POSCardPointeTokenizer={mount:(node,site,done)=>{
      setTimeout(()=>done({token:'9000000000000000',expiry:'0129'}),0);return ()=>{};
    }};
    window.outcome=POSStorefrontPayment.pay({fulfillment:'pickup'},{site:'example'}).catch(error=>error.message);
  });
  await page.getByRole('dialog',{name:'Card details'}).waitFor();
  assert.equal(await page.locator('[data-pay]').textContent(),'Pay $10.00');
  for(const selector of ['.payment-sandbox','[data-fee-row]','[data-delivery-row]'])
    assert.equal(await page.locator(selector).isVisible(),false);
  await page.locator('[data-pay]').click();
  await page.waitForFunction(()=>document.querySelector('[data-close]').textContent.includes('keep payment reference'));
  assert.equal(await page.locator('[data-reference]').isVisible(),true);
  await page.locator('[data-close]').click();
  const result=await page.evaluate(async()=>({outcome:await window.outcome,saved:JSON.parse(localStorage.getItem('flower-shop-payment-reference'))}));
  assert.match(result.outcome,/Payment not confirmed/);
  assert.equal(result.saved.submitted,true);
});

test('storefront sandbox shows quoted totals, supports changing cards and only submits once', options, async t => {
  const page=await storefrontPage(t);
  await page.route('https://example-uat.cardconnect.com/**',route=>route.fulfill({
    contentType:'text/html',body:'<!doctype html><title>Mock card entry</title><button>Ready</button>'}));
  await page.addScriptTag({path:'app/static/cardpointe-tokenizer.js'});
  await page.evaluate(()=>{
    window.submits=[];
    window.fetch=async(url,options)=>{
      if(url.endsWith('/quote'))return {ok:true,json:async()=>({request_key:'a'.repeat(32),secret:'b'.repeat(43),
        sandbox:true,site:'example-uat',subtotal_cents:1000,delivery_cents:500,fee_cents:50,tax_cents:100,amount_cents:1650})};
      submits.push(JSON.parse(options.body));
      return {ok:true,json:async()=>({status:'awaiting_acceptance',reference:'TESTONLY',amount_cents:1650})};
    };
    window.start=()=>{window.outcome=POSStorefrontPayment.pay({fulfillment:'delivery'},{site:'example-uat',sandbox:true});};
    start();
  });
  const dialog=page.getByRole('dialog'), pay=page.locator('[data-pay]');
  await dialog.waitFor();
  assert.equal(await dialog.locator('.payment-shop').innerText(),'Garden Florist');
  assert.equal(await pay.textContent(),'Submit test payment');
  assert.equal(await pay.isDisabled(),true);
  assert.equal(await dialog.locator('.payment-sandbox').isVisible(),true);
  assert.equal(await dialog.locator('[data-wire-row]').isVisible(),false);
  assert.deepEqual(await dialog.locator('dd:visible').allTextContents(),['$10.00','$5.00','$0.50','$1.00','$16.50']);
  for(const width of [1024,390,320]){
    await page.setViewportSize({width,height:680});
    assert.equal(await dialog.evaluate(d=>d.scrollWidth<=d.clientWidth),true);
  }
  await page.keyboard.press('Escape');
  assert.deepEqual(await page.evaluate(()=>window.outcome),{cancelled:true});
  assert.equal(await page.evaluate(()=>POSStorefrontPayment.getPending()),null);
  await page.evaluate(()=>window.start());
  async function giveToken(message){
    await page.frameLocator('dialog iframe').getByText('Ready').waitFor();
    const frame=page.frames().find(f=>f.url().startsWith('https://example-uat.cardconnect.com/'));
    assert.equal(new URL(frame.url()).searchParams.get('usecvv'),'true');
    assert.ok(new URL(frame.url()).searchParams.has('css'));
    await frame.evaluate(message=>parent.postMessage(JSON.stringify({message,expiry:'203012'}),'*'),message);
    await page.locator('[data-change]').waitFor();
  }
  await giveToken('9000000000000001');
  await page.getByRole('button',{name:'Use a different card'}).click();
  assert.equal(await pay.isDisabled(),true);
  await giveToken('9000000000000002');
  await pay.evaluate(b=>{b.click();b.click();});
  assert.equal((await page.evaluate(()=>window.outcome)).reference,'TESTONLY');
  assert.deepEqual(await page.evaluate(()=>submits.map(s=>s.token)),['9000000000000002']);
  assert.equal(await page.evaluate(()=>POSStorefrontPayment.getPending()),null);
});

test('sandbox receipt preview only displays validated test fields', options, async t => {
  const page=await browserPage(t);
  await page.addScriptTag({path:'app/static/cardpointe-sandbox.js'});
  await page.evaluate(async()=>{
    window.calls=[];
    const api={get:async()=>({site:'example-uat',submit_enabled:false,attempts:[
      {id:'a'.repeat(32),amount_cents:1000,status:'approved'}]}),
      post:async(url,body)=>{calls.push({url,body});return {preview:{
        amount_cents:1000,retrieval_reference:'123456789012',authorization_code:'A12345',
        avs_code:'Y',cvv_code:'M',receipt_data_present:true,emv_data_present:false}};}};
    await POSCardPointeSandbox.bind(document.querySelector('#mount'),api);
  });
  await page.getByRole('button',{name:'Review test receipt data'}).click();
  const status=await page.locator('[role="status"]').textContent();
  assert.match(status,/Sandbox only/);assert.match(status,/AVS Y/);
  assert.match(status,/not a complete or qualified receipt/);
  const calls=await page.evaluate(()=>window.calls);
  assert.equal(calls.length,1);assert.match(calls[0].url,/receipt-preview$/);
  assert.deepEqual(calls[0].body,{});
});

test('sandbox checkout allows selecting hosted CVV before validating', options, async t => {
  const page=await browserPage(t);
  await page.addScriptTag({path:'app/static/cardpointe-sandbox.js'});
  await page.evaluate(()=>{
    window.mounts=[];window.preflights=[];
    window.POSCardPointeTokenizer={mount:(node,site,done,failed,config)=>{
      mounts.push({site,config});return ()=>{};
    }};
    const api={get:async()=>({site:'example-uat',submit_enabled:true,terminal_enabled:false}),
      post:async(url,body)=>{preflights.push({url,body});return {amount_cents:1000};}};
    window.flow=POSCardPointeSandbox.checkout({payment:{method:'credit_card'}},api,{});
  });
  await page.locator('[data-uat-cvv]').check();
  assert.equal(await page.evaluate(()=>preflights.length),0);
  await page.locator('[data-validate]').click();
  await page.waitForFunction(()=>mounts.length===1);
  assert.deepEqual(await page.evaluate(()=>mounts[0]),{site:'example-uat',config:{uatCvv:true}});
  assert.equal(await page.locator('[data-uat-cvv]').isDisabled(),true);
  await page.locator('[data-close]').click();
});

test('sandbox checkout returns the saved test order and preserves the checkout reference', options, async t => {
  const page=await browserPage(t);
  await page.addScriptTag({path:'app/static/cardpointe-sandbox.js'});
  await page.evaluate(()=>{
    window.requests=[];
    window.POSCardPointeTokenizer={mount:(_node,_site,done)=>{window.completeToken=done;return ()=>{};}};
    const api={get:async()=>({site:'example-uat',submit_enabled:true,ledger_enabled:true,terminal_enabled:false}),
      post:async(url,body)=>{requests.push({url,body});return url.endsWith('preflight')?{amount_cents:1000}:
        {status:'approved',order_saved:true,order:{ok:true,entity_id:7,increment_id:'100-Test'}};}};
    window.flow=POSCardPointeSandbox.checkout({request_key:'sandbox-checkout-123',payment:{method:'credit_card'}},api,{});
  });
  await page.locator('[data-validate]').click();
  await page.waitForFunction(()=>typeof window.completeToken==='function');
  await page.evaluate(()=>window.completeToken({token:'9000000000000000',expiry:'1230'}));
  await page.locator('[data-charge]').click();
  await page.waitForFunction(()=>document.querySelector('dialog [role="status"]').textContent.includes('100-Test'));
  await page.locator('[data-close]').click();
  const result=await page.evaluate(()=>window.flow);
  assert.equal(result.order_saved,true);
  assert.equal(result.order.entity_id,7);
  const calls=await page.evaluate(()=>window.requests);
  assert.equal(calls[1].body.order.request_key,'sandbox-checkout-123');
});

test('sandbox checkout returns the saved test account payment', options, async t => {
  const page=await browserPage(t);
  await page.addScriptTag({path:'app/static/cardpointe-sandbox.js'});
  await page.evaluate(()=>{
    window.POSCardPointeTokenizer={mount:(_node,_site,done)=>{window.completeToken=done;return ()=>{};}};
    const api={get:async()=>({site:'example-uat',submit_enabled:true,ledger_enabled:true,account_enabled:true}),
      post:async(url)=>url.endsWith('preflight')?{amount_cents:500}:
        {status:'approved',collection_saved:true,collection:{ok:true,collection_id:7}}};
    window.flow=POSCardPointeSandbox.checkout({request_key:'sandbox-account-123',method:'credit_card'},api,
      {preflight:'/api/collections/accounts/5/cardpointe/preflight',submit:'/api/collections/accounts/5/cardpointe/uat-submit'});
  });
  assert.match(await page.locator('dialog > p').first().textContent(),/designated test accounts/);
  await page.locator('[data-validate]').click();
  await page.waitForFunction(()=>typeof window.completeToken==='function');
  await page.evaluate(()=>window.completeToken({token:'9000000000000000',expiry:'1230'}));
  await page.locator('[data-charge]').click();
  await page.waitForFunction(()=>document.querySelector('dialog [role="status"]').textContent.includes('account payment approved'));
  await page.locator('[data-close]').click();
  const result=await page.evaluate(()=>window.flow);
  assert.equal(result.collection_saved,true);
  assert.equal(result.collection.collection_id,7);
});

test('sandbox POS external terminal choice sends no test payment or CardPointe preflight', options, async t => {
  const page=await browserPage(t);
  await page.addScriptTag({path:'app/static/cardpointe-sandbox.js'});
  page.on('dialog',dialog=>dialog.accept());
  await page.evaluate(()=>{
    window.calls=[];
    window.POSCardPointeTokenizer={mount:()=>{throw Error('External payments must not open card entry');}};
    const api={get:async url=>{calls.push({url,method:'GET'});return {site:'example-uat',submit_enabled:true,ledger_enabled:true,allow_external:true};},
      post:async(url,body)=>{calls.push({url,body,method:'POST'});throw Error('External payments must not preflight or charge');}};
    window.outcome=POSCardPointeSandbox.checkout({request_key:'sandbox-optional-001',method:'credit_card'},api,
      {preflight:'/api/register/cardpointe/preflight',submit:'/api/register/cardpointe/uat-submit'});
  });
  await page.getByRole('button',{name:'Record payment from existing terminal'}).click();
  const result=await page.evaluate(async()=>({outcome:await outcome,calls}));
  assert.deepEqual(result.outcome,{external:true});
  assert.deepEqual(result.calls,[{url:'/api/settings/cardpointe/sandbox?scope=register',method:'GET'}]);
});

test('sandbox POS cannot switch to an external terminal or resubmit after a test payment is uncertain', options, async t => {
  const page=await browserPage(t);
  await page.addScriptTag({path:'app/static/cardpointe-sandbox.js'});
  await page.evaluate(()=>{
    window.calls=[];window.POSCardPointeTokenizer={mount:(_node,_site,done)=>{window.finishCardEntry=done;return ()=>{};}};
    const api={get:async()=>({site:'example-uat',submit_enabled:true,ledger_enabled:true,allow_external:true}),
      post:async(url,body)=>{
        calls.push({url,body:structuredClone(body)});
        if(url.endsWith('/preflight'))return {amount_cents:1000};
        const error=new Error('Uncertain');error.status=409;error.details={attempt_id:'a'.repeat(32),payment_status:'uncertain',order_saved:false};throw error;
      }};
    window.outcome=POSCardPointeSandbox.checkout({request_key:'sandbox-optional-001',payment:{method:'credit_card'}},api);
  });
  await page.locator('[data-validate]').click();
  await page.waitForFunction(()=>typeof finishCardEntry==='function');
  await page.evaluate(()=>finishCardEntry({token:'9000000000000001',expiry:'1230'}));
  await page.locator('[data-charge]').click();
  await page.locator('dialog [role="status"]').filter({hasText:'Do not resubmit'}).waitFor();
  assert.equal(await page.locator('[data-external]').isDisabled(),true);
  assert.equal(await page.locator('[data-validate]').isDisabled(),true);
  await page.evaluate(()=>{
    finishCardEntry({token:'9000000000000002',expiry:'1230'});
    document.querySelector('[data-charge]').onclick();
    document.querySelector('[data-external]').onclick();
  });
  assert.equal(await page.evaluate(()=>calls.length),2);
  await page.locator('[data-close]').click();
});

test('a reopened sandbox checkout cannot record an external payment over its known original attempt', options, async t => {
  const page=await browserPage(t);
  await page.addScriptTag({path:'app/static/cardpointe-sandbox.js'});
  await page.evaluate(()=>{
    const api={get:async()=>({site:'example-uat',submit_enabled:true,ledger_enabled:true,allow_external:true,
      attempts:[{checkout_key:'sandbox-optional-001',status:'uncertain'},{checkout_key:'unrelated-key',status:'approved'}]}),
      post:async()=>{throw Error('Must not send');}};
    window.outcome=POSCardPointeSandbox.checkout({request_key:'sandbox-optional-001',payment:{method:'credit_card'}},api);
  });
  assert.equal(await page.locator('[data-external]').isHidden(),true);
  await page.locator('[data-close]').click();
});

test('retention cleanup requires a reviewed count and explicit confirmation', options, async t => {
  const page=await browserPage(t);
  const source=fs.readFileSync('app/static/app.js','utf8');
  const start=source.indexOf('async function bindCardPointeReview('),end=source.indexOf('\nasync function bindCardPointeTerminal(',start);
  assert.ok(start>=0 && end>start);
  await page.evaluate(async code=>{
    window.requests=[];window.money=x=>String(x);window.openOrder=()=>{};
    window.jget=async()=>({attempts:[],refunds:[],recent_posted:[]});
    window.jpost=async(url,body)=>{requests.push({url,body});return url.endsWith('/preview')?
      {count:2,cutoff:'2026-01-01',review_hash:'a'.repeat(64)}:{ok:true,count:2};};
    (0,eval)(code);await bindCardPointeReview(document.querySelector('#mount'));
  },source.slice(start,end));
  page.once('dialog',dialog=>dialog.dismiss());
  await page.locator('[data-retention-review]').click();
  assert.equal(await page.evaluate(()=>requests.length),1);
  page.once('dialog',dialog=>dialog.accept());
  await page.locator('[data-retention-review]').click();
  await page.waitForFunction(()=>requests.length===3);
  const requests=await page.evaluate(()=>window.requests);
  assert.equal(requests[2].body.days,90);
  assert.equal(requests[2].body.review_hash,'a'.repeat(64));
  assert.match(await page.locator('[data-retention-status]').textContent(),/Payment records were kept/);
});

test('a concurrent staff checkout retains the earlier payment reference', options, async t => {
  const page=await browserPage(t);
  await page.addScriptTag({path:'app/static/cardpointe-production.js'});
  await page.evaluate(()=>{
    window.POSCardPointeTokenizer={mount:(node,site,onToken)=>{setTimeout(()=>onToken({token:'9000000000000000',expiry:'0129'}),0);return ()=>{};}};
    const current='production-test-001',prior='production-test-002';
    const api={get:async url=>{if(url.split('?')[0].endsWith('/context'))return {enabled:true,site:'example-uat',unresolved:[]};
      const error=new Error('Not found');error.status=404;throw error;},
      post:async(url,body)=>{if(url==='/preflight')return {ok:true,checkout_key:current,amount_cents:1000};
        const error=new Error('Prior payment');error.status=409;error.details={code:'prior_payment_unresolved',
          request_key:current,prior_reference:prior};throw error;}};
    window.result=POSCardPointeProduction.checkout({request_key:current},api,{preflight:'/preflight',submit:'/submit'})
      .then(()=>({ok:true}),error=>({error:error.message,uncertain:error.uncertain}));
  });
  await page.locator('[data-pay]').click();
  const result=await page.evaluate(async()=>({outcome:await window.result,stored:sessionStorage.getItem('pos-cardpointe-unresolved-reference')}));
  assert.equal(result.outcome.uncertain,true);
  assert.match(result.outcome.error,/no new payment was sent/);
  assert.equal(result.stored,'production-test-002');
});

test('a never-sent pending checkout can be reviewed and continued with its original reference', options, async t => {
  const page=await browserPage(t);
  await page.addScriptTag({path:'app/static/cardpointe-production.js'});
  page.on('dialog', dialog => dialog.accept());
  await page.evaluate(()=>{
    window.POSCardPointeTokenizer={mount:(node,site,onToken)=>{setTimeout(()=>onToken({token:'9000000000000000',expiry:'0129'}),0);return ()=>{};}};
    const old='production-test-002';window.submits=[];
    const api={get:async url=>url.split('?')[0].endsWith('/context')?{enabled:true,site:'example-uat',unresolved:[{reference:old,status:'pending'}]}:{status:'pending'},
      post:async(url,body)=>{if(url==='/preflight')return {ok:true,checkout_key:old,amount_cents:1000};
        submits.push(body);return {ok:true};}};
    window.result=POSCardPointeProduction.checkout({request_key:'production-test-001'},api,{preflight:'/preflight',submit:'/submit'});
  });
  await page.locator('[data-pay]').click();
  const result=await page.evaluate(async()=>({outcome:await window.result,submits,stored:sessionStorage.getItem('pos-cardpointe-unresolved-reference')}));
  assert.equal(result.outcome.result.ok,true);
  assert.equal(result.submits.length,1);
  assert.equal(result.submits[0].checkout.request_key,'production-test-002');
  assert.equal(result.stored,null);
});

test('refund dialog allows edits only when the server confirms nothing was sent', options, async t => {
  const page=await browserPage(t);
  const source=fs.readFileSync('app/static/app.js','utf8');
  const start=source.indexOf('function issueOrderRefund('), end=source.indexOf('\nasync function openOrder(',start);
  assert.ok(start>=0 && end>start);
  await page.evaluate(code=>{
    window.activeStaff={admin:true}; window.esc=x=>String(x); window.money=x=>'$'+Number(x).toFixed(2);
    window.toast=()=>{}; window.requests=[]; window.mode='not_sent';
    window.jpost=async(url,body)=>{requests.push(body);const error=new Error('Refund rejected');error.status=409;
      error.details={refund_status:mode,request_key:body.request_key};throw error;};
    (0,eval)(code);
  },source.slice(start,end));
  async function attempt(mode) {
    await page.evaluate(mode=>{document.querySelector('dialog')?.remove();window.mode=mode;window.requests=[];
      issueOrderRefund({increment_id:'123',entity_id:1,checkout_refundable:[{id:1,label:'Credit',remaining_cents:10000,gateway_linked:true}]},()=>{});},mode);
    await page.locator('[name="amount"]').fill('25');await page.locator('[name="reason"]').fill('Return');
    await page.locator('[name="returned"]').check();await page.locator('button[type="submit"]').click();
    await page.locator('[name="amount"]').fill('20');await page.locator('[name="returned"]').check();
    await page.locator('button[type="submit"]').click();
  }
  await attempt('not_sent');
  let keys=await page.evaluate(()=>requests.map(x=>x.request_key));
  assert.equal(keys.length,2);assert.notEqual(keys[0],keys[1]);
  await attempt('uncertain');
  assert.equal(await page.evaluate(()=>requests.length),1);
  assert.match(await page.locator('[data-refund-error]').textContent(),/Resolve the original/);
});

test('tokenizer accepts messages only from its own trusted iframe', options, async t => {
  const page=await browserPage(t);
  await page.route('https://example-uat.cardconnect.com/**',r=>r.fulfill({contentType:'text/html',body:'<!doctype html><title>Mock tokenizer</title>'}));
  await page.route('https://evil.test/**',r=>r.fulfill({contentType:'text/html',body:'<!doctype html><title>Untrusted</title>'}));
  await page.evaluate(()=>{for(const url of ['https://evil.test/','https://example-uat.cardconnect.com/other']){const frame=document.createElement('iframe');frame.src=url;document.body.append(frame);}});
  await page.addScriptTag({path:'app/static/cardpointe-tokenizer.js'});
  await page.evaluate(()=>{window.received=[];POSCardPointeTokenizer.mount(document.querySelector('#mount'),'example-uat',token=>received.push(token),()=>{});});
  await page.waitForFunction(()=>document.querySelector('#mount iframe'));
  await Promise.all([
    page.frameLocator('iframe[src="https://evil.test/"]').locator('title').waitFor({state:'attached'}),
    page.frameLocator('iframe[src="https://example-uat.cardconnect.com/other"]').locator('title').waitFor({state:'attached'}),
    page.frameLocator('#mount iframe').locator('title').waitFor({state:'attached'}),
  ]);
  const message=JSON.stringify({message:'9000000000000000',expiry:'0129'});
  const evil=page.frame({url:'https://evil.test/'}), sibling=page.frame({url:'https://example-uat.cardconnect.com/other'});
  await evil.waitForLoadState();await sibling.waitForLoadState();
  await evil.evaluate(m=>parent.postMessage(m,'*'),message);await sibling.evaluate(m=>parent.postMessage(m,'*'),message);
  await page.waitForTimeout(50);assert.equal(await page.evaluate(()=>received.length),0);
  const trusted=page.frames().find(frame=>frame.url().includes('/itoke/ajax-tokenizer.html'));
  assert.ok(trusted);await trusted.evaluate(m=>parent.postMessage(m,'*'),message);
  await page.waitForFunction(()=>received.length===1);
  assert.deepEqual(await page.evaluate(()=>received),[{token:'9000000000000000',expiry:'0129'}]);
});

test('full account void requires review and retries the same reference after a lost response', options, async t => {
  const page=await browserPage(t);
  const source=fs.readFileSync('app/static/app.js','utf8');
  const start=source.indexOf('function issueOrderRefund('),end=source.indexOf('\nasync function openOrder(',start);
  await page.evaluate(code=>{
    window.activeStaff={admin:true};window.esc=x=>String(x);window.money=x=>'$'+Number(x).toFixed(2);
    window.toast=()=>{};window.requests=[];
    window.jpost=async(url,body)=>{requests.push({url,body});
      if(url.endsWith('/preview'))return {amount_cents:10320,review_hash:'a'.repeat(64),allocations:[{entity_id:7,amount_cents:6192},{entity_id:8,amount_cents:4128}]};
      throw new Error('Response lost');};
    (0,eval)(code);
    issueOrderRefund({increment_id:'123',entity_id:7,refund_collections:[{id:1,label:'Credit',remaining_cents:6000,
      cents:6000,fee_cents:180,fee_tax_cents:12,refunded_fee_cents:0,refunded_tax_cents:0,gateway_linked:true}]},()=>{});
  },source.slice(start,end));
  page.on('dialog',dialog=>dialog.accept());
  await page.locator('[name="reason"]').fill('Full cancellation');
  await page.locator('[data-full-account-void]').click();
  await page.locator('[data-full-account-void]').click();
  const requests=await page.evaluate(()=>window.requests);
  assert.equal(requests.length,3);
  assert.match(requests[0].url,/preview$/);
  assert.match(requests[1].url,/submit$/);
  assert.equal(requests[1].body.request_key,requests[2].body.request_key);
  assert.equal(requests[1].body.expected,10320);
});

test('refund dialog requests an approver unless the current user has store refund authority', () => {
  const vm = require('node:vm');
  const source = fs.readFileSync('app/static/app.js', 'utf8');
  const start = source.indexOf('function issueOrderRefund(');
  const end = source.indexOf('\nasync function openOrder(', start);
  assert.ok(start >= 0 && end > start);
  for (const [activeStaff, needsApproval] of [
    [{admin:true}, false],
    [{admin:false, permissions:['approve_refunds']}, false],
    [{admin:false, permissions:['approvals','refund_collection']}, true],
    [{admin:false, permissions:[]}, true],
  ]) {
    let markup;
    const dialog = {setAttribute(){}, addEventListener(){}, showModal(){},
      set innerHTML(html){markup=html;},
      querySelector(selector){return selector==='form' ? null : {};}};
    const context = {activeStaff, esc:String, money:String,
      document:{createElement:()=>dialog, body:{append(){}}}};
    vm.runInNewContext(source.slice(start,end),context);
    context.issueOrderRefund({increment_id:'test',checkout_refundable:[{label:'Cash',remaining_cents:1000}]},()=>{});
    assert.equal(markup.includes('name="admin_password"'),needsApproval);
    assert.equal(markup.includes('name="admin_username"'),needsApproval);
  }
});

test('lost CardPointe responses get one bounded verification and never a second authorization', options, async t=>{
  const page=await browserPage(t);
  await page.addScriptTag({path:'app/static/cardpointe-production.js'});
  page.on('dialog',d=>d.accept());
  for(const scenario of ['approved','terminal','posted','declined','not_sent','missing','mismatch','review','post_failed']){
    await page.evaluate(scenario=>{
      sessionStorage.clear();
      const key='synthetic-register-001';
      window.calls=[];
      window.POSCardPointeTokenizer={mount:(_node,_site,ready)=>{
        ready({token:'9000000000000000',expiry:'0129'});return ()=>{};
      }};
      const evidence=status=>({checkout_key:key,amount_cents:9398,status});
      const api={
        get:async url=>{
          if(url.includes('/context'))return {enabled:true,site:'example',terminal_enabled:true,unresolved:[]};
          if(!calls.length || scenario==='missing')throw Object.assign(Error('missing'),{status:404});
          if(scenario==='mismatch')return {...evidence('approved'),amount_cents:100};
          return evidence(['posted','not_sent'].includes(scenario)?scenario:'uncertain');
        },
        post:async(url,body)=>{
          if(url==='/preflight')return {ok:true,...evidence('quoted')};
          calls.push({url,body:structuredClone(body)});
          if(calls.length===1)throw Error('lost response');
          if(url.includes('/recovery/'))return evidence(['terminal','post_failed'].includes(scenario)?'approved':scenario);
          if(scenario==='post_failed')throw Error('lost receipt');
          return {ok:true,entity_id:7};
        }
      };
      window.outcome=POSCardPointeProduction.checkout({request_key:key},api,{preflight:'/preflight',submit:'/submit'})
        .catch(error=>({message:error.message}));
    },scenario);
    await page.locator(scenario==='terminal'?'[data-terminal]':'[data-pay]').click();
    const unknown=['missing','mismatch','review','post_failed'].includes(scenario);
    if(unknown)await page.getByText('Close and keep reference').click();
    const r=await page.evaluate(async()=>({result:await outcome,calls,key:sessionStorage.getItem('pos-cardpointe-unresolved-reference')}));
    assert.equal(r.calls.filter(c=>c.body.token || c.url.includes('?terminal')).length,1,scenario);
    assert.equal(r.calls.filter(c=>c.url.includes('/recovery/')).length,
      ['missing','mismatch','posted','not_sent'].includes(scenario)?0:1,scenario);
    assert.equal(Boolean(r.key),unknown,scenario);
    if(unknown){
      assert.match(r.result.message,/Do not collect another/);
      if(scenario==='post_failed')assert.match(r.result.message,/approved/);
    }else if(scenario==='declined')assert.match(r.result.message,/Card declined/);
    else if(scenario==='not_sent')assert.match(r.result.message,/before sending a charge/);
    else{
      assert.equal(r.result.result.entity_id,7);
      assert.equal(r.calls.at(-1).url,'/submit');
      assert.deepEqual(r.calls.at(-1).body,{checkout:{request_key:'synthetic-register-001'},token:null,expiry:null});
    }
  }
});

test('transaction register loads on demand, supports lookup and only inquires on the selected payment',options,async t=>{
  const page=await browserPage(t);
  const source=fs.readFileSync('app/static/app.js','utf8');
  const start=source.indexOf('async function bindCardPointeReview('),end=source.indexOf('\nasync function bindCardPointeTerminal(',start);
  await page.evaluate(async code=>{
    window.calls=[];window.money=x=>String(x);
    window.jget=async url=>{
      calls.push(url);
      if(url.endsWith('/review'))return {attempts:[],refunds:[],recent_posted:[]};
      return {page:1,zone:'America/New_York',rows:[{operation:'payment',channel:'order',id:'attempt1',reference:'checkout1',
        attempt_id:'attempt1',checkout_key:'checkout1',status:'uncertain',amount_cents:9398,employee:'<img src=x>',time:'11:45 AM'}]};
    };
    window.jpost=async(url,body)=>{calls.push({url,body});return {status:'approved'};};
    (0,eval)(code);await bindCardPointeReview(document.querySelector('#mount'));
  },source.slice(start,end));
  assert.equal(await page.evaluate(()=>calls.length),1);
  await page.getByText('CardPointe transaction register').click();
  await page.getByLabel('Reference or order').fill('checkout1');
  await page.getByLabel('Amount ($)').fill('93.98');
  await page.getByLabel('Business date').fill('2026-12-22');
  await page.getByLabel('Employee').fill('Cashier');
  await page.getByText('Search register').click();
  await page.locator('tbody').getByText('Verify original payment').click();
  await page.getByText(/Inquiry for checkout1/).waitFor();
  const calls=await page.evaluate(()=>window.calls);
  assert.ok(calls.some(c=>typeof c==='string' && c.includes('reference=checkout1&amount=93.98&day=2026-12-22&employee=Cashier')));
  assert.deepEqual(calls.filter(x=>x.url),[{url:'/api/settings/cardpointe/production/review/attempt1/inquire',body:{}}]);
  assert.equal(await page.locator('img').count(),0);
});

test('manual resolution needs explicit processor verification, is cancellable and displays the audit record',options,async t=>{
  const page=await browserPage(t);
  const source=fs.readFileSync('app/static/app.js','utf8');
  const start=source.indexOf('async function bindCardPointeReview('),end=source.indexOf('\nasync function bindCardPointeTerminal(',start);
  await page.evaluate(async code=>{
    window.actions=[];window.money=x=>String(x);
    const original={operation:'payment',channel:'order',id:'attempt1',attempt_id:'attempt1',reference:'fixture-checkout-01',
      checkout_key:'fixture-checkout-01',status:'uncertain',amount_cents:9398,employee:'Cashier',time:'11:45 AM',
      updated_at:'original-time',can_resolve:true};
    window.jget=async url=>{
      if(url.endsWith('/review'))return {attempts:[],refunds:[],recent_posted:[]};
      return {page:1,zone:'America/New_York',rows:[actions.length ? {...original,status:'not_processed',can_resolve:false,
        admin_name:'Fixture Admin',verified_by:'CardPointe support',resolved:'1:00 PM',reason:'Interrupted checkout'} : original]};
    };
    window.jpost=async(url,body)=>{actions.push({url,body});return {checkout_key:original.checkout_key,status:'not_processed'};};
    (0,eval)(code);await bindCardPointeReview(document.querySelector('#mount'));
  },source.slice(start,end));
  await page.getByText('CardPointe transaction register').click();
  const resolve=page.getByRole('button',{name:'Resolve as Not Processed'});
  await resolve.click();
  const dialog=page.getByRole('dialog');
  assert.match(await dialog.innerText(),/93.98.*fixture-checkout-01/);
  await dialog.getByText("Cancel").click();
  await resolve.click();
  await dialog.getByText("Confirm resolution").click();
  await dialog.getByLabel("Verification source").selectOption({label:"CardPointe support"});
  await dialog.getByLabel("Reason").selectOption({label:"Interrupted checkout"});
  await dialog.getByText("Confirm resolution").click();
  assert.deepEqual(await page.evaluate(()=>actions),[]);
  await dialog.getByRole("checkbox").check();
  await dialog.getByText("Confirm resolution").click();
  await page.locator("tbody").getByText("Not processed · admin confirmed").waitFor();
  assert.equal(await resolve.count(),0);
  await page.getByText("Processor details").click();
  await page.getByText(/Resolved by · Fixture Admin/).waitFor();
  assert.deepEqual(await page.evaluate(()=>actions),[{url:'/api/settings/cardpointe/production/resolve-not-processed',
    body:{checkout_key:'fixture-checkout-01',attempt_id:'attempt1',status:'uncertain',updated_at:'original-time',
      amount_cents:9398,verified_by:'CardPointe support',reason:'Interrupted checkout',confirmed:true}}]);
});
