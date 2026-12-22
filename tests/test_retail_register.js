const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');
const source = readFileSync('app/static/retail-register.js','utf8');
class Element {
  constructor(){this.value='';this.hidden=false;this.disabled=false;this.checked=false;this.children=[];this.dataset={};this.classList={toggle(){}};}
  replaceChildren(...children){this.children=children;}
  append(...children){this.children.push(...children);}
  setAttribute(){}
  focus(){}
}
function harness(fetch, {Clock=Date, timeZone, gateways={}, registerContext={}}={}) {
  const elements=new Map(); const el=id=>{if(!elements.has(id))elements.set(id,new Element());return elements.get(id);};
  el('payment-method').value='cash'; el('fulfillment-date').value='2026-11-21';el('pickup-time').value='12:00';
  const document={getElementById:el,querySelector:()=>({value:'pickup'}),querySelectorAll:()=>[],createElement:()=>new Element()};
  const context=vm.createContext({document,window:{addEventListener(){},...gateways},...gateways,location:{origin:'https://pos.example.test'},Intl,Date:Clock,timeZone,crypto:require('node:crypto').webcrypto,fetch,setTimeout:(callback,delay)=>{if(registerContext.clover_terminal && delay===2500)callback();return 1;},clearTimeout(){}});
  const instrumented=source.replace('  boot();',`  window.testRegister={checkout,refreshQuote,changed,reset,draft,editSchedule,setPendingScans(value){pendingScans=value;lock();},init(settings){context={location:1,register:1,can_discount:true,can_collect:true,time_zone:timeZone,...settings};items=[{name:'Flowers',qty:'1',price:'10',discount:'0'}];quote={base_total:'10.70',credit_total:'11.04',delivery_pending:false};},state(){return {busy,frozen,completed,quote,revision};}};`);
  vm.runInContext(readFileSync("app/static/pos-common.js","utf8"),context);
  vm.runInContext(instrumented,context);context.window.testRegister.init(registerContext);
  return {app:context.window.testRegister,el};
}
const response=(data,status=200)=>({ok:status<400,status,redirected:false,json:async()=>data});
const saved={ok:true,entity_id:10,increment_id:'501-PU',receipt_url:'/print/10/receipt',grand_total:10.7,change:'0.00'};

test('pickup defaults follow the shop clock after midnight and preserve manual scheduling',()=>{
  let now='2026-12-02T04:59:00Z';
  class Clock extends Date {constructor(){super(now);}}
  const {app,el}=harness(async()=>response(saved),{Clock,timeZone:'America/New_York'});
  app.reset();
  assert.equal(el('fulfillment-date').value,'2026-12-01');
  assert.equal(el('pickup-time').value,'23:59');
  now='2026-12-02T13:00:00Z';
  const today=app.draft();
  assert.equal(today.delivery_date,'2026-12-02');
  assert.equal(today.pickup_time,'08:00');
  el('fulfillment-date').value='2026-12-05';
  el('pickup-time').value='13:30';
  app.editSchedule();
  now='2026-12-02T15:00:00Z';
  assert.equal(app.draft().delivery_date,'2026-12-05');
  assert.equal(app.draft().pickup_time,'13:30');
  app.reset();
  assert.equal(el('fulfillment-date').value,'2026-12-02');
  assert.equal(el('pickup-time').value,'10:00');
});

test('an unknown save result freezes the sale and retries exactly the same checkout key and payload', async()=>{
  const calls=[];let fail=true;
  const {app,el}=harness(async(url,options)=>{calls.push({url,body:options.body});if(fail){fail=false;throw new TypeError('Network response lost');}return response(saved);});
  await app.checkout();assert.equal(app.state().completed,false);assert.ok(app.state().frozen);
  assert.equal(el('register-entry').disabled,true);assert.equal(el('clear-sale').disabled,true);
  assert.equal(el('complete-sale').textContent,'Retry same sale');
  // Even if a field is changed outside normal disabled controls, retries reuse the frozen payload.
  el('cash-given').value='999';await app.checkout();
  assert.equal(calls.length,2);assert.equal(calls[0].body,calls[1].body);
  assert.equal(app.state().completed,true);assert.equal(el('sale-result').hidden,false);
  assert.equal(el('sale-result').children.filter(child=>child.textContent==='Email receipt').length,1);
  await app.checkout();assert.equal(calls.length,2);
});

test('concurrent completion taps cannot submit a second sale',async()=>{
  let resolve;let calls=0;const {app}=harness(async()=>{calls++;await new Promise(r=>resolve=r);return response(saved);});
  const first=app.checkout();await app.checkout();assert.equal(calls,1);resolve();await first;
});

test('explicit validation failures unlock the sale and retain the actionable error',async()=>{
  const {app,el}=harness(async()=>response({error:'A manager must approve discounts.'},403));
  await app.checkout();assert.equal(app.state().frozen,null);assert.equal(el('register-entry').disabled,false);
  assert.match(el('register-status').textContent,/manager must approve/);assert.equal(el('complete-sale').disabled,true);
});

test('credit and house charges require terminal confirmation or a selected account',async()=>{
  let calls=0;const {app,el}=harness(async()=>{calls++;return response(saved);});
  el('payment-method').value='credit_card';await app.checkout();assert.equal(calls,0);assert.match(el('register-status').textContent,/terminal/);
  el('payment-method').value='house_account';await app.checkout();assert.equal(calls,0);assert.match(el('register-status').textContent,/registered customer/);
  el('payment-method').value='credit_card';el('card-confirmed').checked=true;await app.checkout();assert.equal(calls,1);
});

test('POS opt-out keeps website sandbox configuration from taking over external terminal checkout',async()=>{
  const calls=[], gateways={POSCardPointeSandbox:{checkout:async()=>assert.fail('Sandbox must not open')},
    POSCardPointeProduction:{checkout:async()=>({offline:true})}};
  const {app,el}=harness(async(url,options)=>{
    calls.push({url,body:options.body});
    if(url==='/api/settings/cardpointe/sandbox?scope=register')return response({ledger_enabled:false});
    if(url==='/api/settings/cardpointe/sandbox')return response({ledger_enabled:true});
    return response(saved);
  },{gateways});
  el('payment-method').value='credit_card';
  el('card-confirmed').checked=true;
  await app.checkout();
  assert.equal(app.state().completed,true);
  assert.deepEqual(calls.map(x=>x.url),['/api/settings/cardpointe/sandbox?scope=register','/api/register/checkout']);
  assert.equal(JSON.parse(calls[1].body).card_confirmed,true);
});

test('an external terminal selection retries only its original recording after a lost response',async()=>{
  const calls=[];let choices=0,fail=true;
  const gateways={POSCardPointeProduction:{checkout:async()=>{choices++;return {external:true};}}};
  const {app,el}=harness(async(url,options)=>{
    calls.push({url,body:options.body});
    if(fail){fail=false;throw new TypeError('Recording response lost');}
    return response(saved);
  },{gateways,registerContext:{cardpointe_mode:'production',cardpointe_allow_external:true}});
  el('payment-method').value='credit_card';
  await app.checkout();
  assert.equal(app.state().completed,false);
  assert.equal(app.state().frozen.external_card_confirmed,true);
  assert.equal(app.state().frozen.card_confirmed,true);
  await app.checkout();
  assert.equal(app.state().completed,true);
  assert.equal(choices,1);
  assert.deepEqual(calls.map(x=>x.url),['/api/register/checkout','/api/register/checkout']);
  assert.equal(calls[0].body,calls[1].body);
});

test('sandbox POS checkout can record an existing terminal payment without a test charge',async()=>{
  const calls=[],gateways={POSCardPointeSandbox:{checkout:async()=>({external:true})},
    POSCardPointeProduction:{checkout:async()=>assert.fail('No production payment flow')}};
  const {app,el}=harness(async(url,options)=>{
    calls.push({url,body:options.body});
    return response(url.includes('/sandbox')?{ledger_enabled:true}:saved);
  },{gateways,registerContext:{cardpointe_mode:'sandbox',cardpointe_allow_external:true}});
  el('payment-method').value='credit_card';
  await app.checkout();
  assert.equal(app.state().completed,true);
  assert.deepEqual(calls.map(x=>x.url),['/api/settings/cardpointe/sandbox?scope=register','/api/register/checkout']);
  assert.equal(JSON.parse(calls[1].body).external_card_confirmed,true);
});

test('Clover terminal checkout keeps priority when CardPointe is offered',async()=>{
  const calls=[],gateways={POSCardPointeSandbox:{checkout:async()=>assert.fail('No sandbox choice')},
    POSCardPointeProduction:{checkout:async()=>assert.fail('No CardPointe choice')}};
  const {app,el}=harness(async(url,options)=>{calls.push({url,body:options.body});return response(saved);},
    {gateways,registerContext:{clover_terminal:true,cardpointe_mode:'production',cardpointe_allow_external:true}});
  el('payment-method').value='credit_card';
  await app.checkout();
  assert.equal(app.state().completed,true);
  assert.deepEqual(calls.map(x=>x.url),['/api/terminal-print/register/clover/sale']);
});

test('a changed POS environment blocks silently switching a reviewed production sale to sandbox',async()=>{
  const gateways={POSCardPointeSandbox:{checkout:async()=>assert.fail('No sandbox charge')},
    POSCardPointeProduction:{checkout:async()=>assert.fail('No production charge')}};
  const {app,el}=harness(async()=>response({ledger_enabled:true}),
    {gateways,registerContext:{cardpointe_mode:'production',cardpointe_allow_external:true}});
  el('payment-method').value='credit_card';
  await app.checkout();
  assert.equal(app.state().completed,false);
  assert.match(el('register-status').textContent,/Card processing changed/);
});

test('late pricing responses cannot restore stale checkout totals',async()=>{
  let resolve;const {app,el}=harness(async()=>{await new Promise(r=>resolve=r);return response({base_total:'999',credit_total:'999',line_totals:{},delivery_pending:false});});
  app.changed();const version=app.state().revision;const pending=app.refreshQuote(version);
  app.changed();resolve();await pending;
  assert.equal(app.state().quote,null);assert.equal(el('receipt-total').textContent,'—');assert.equal(el('complete-sale').disabled,true);
});

test('wire-out and collection handoffs accept messages only from the same-origin parent',async()=>{
  const listeners={}, posts=[], fields=new Map();let tab,shows=0,draws=0;
  const get=selector=>{if(!fields.has(selector))fields.set(selector,{value:'',options:[],classList:{add(){}},dispatchEvent(){}});return fields.get(selector);};
  const parent={postMessage:msg=>posts.push(msg)};
  const context=vm.createContext({URLSearchParams,location:{origin:'https://pos.test',search:'?register-workflow=wire-out&register-location=1&register-terminal=1'},window:{parent,addEventListener:(name,fn)=>listeners[name]=fn},activeStaff:{location:1,register:1,staff_id:1},mayOpen:()=>true,$:get,document:{body:{classList:{add(){}}},querySelector:()=>null,getElementById:()=>null},show:async value=>{tab=value;shows++;},Event:class{},formItems:[],cust:null,drawItems:()=>draws++,fillIntakeAddress(){},savedIntakeAddress:x=>x,fillDeliveryLocation(){},taxPreview(){},fillSenderFromBuyer(){},showSelectedCustomer(){}});
  vm.runInContext(readFileSync('app/static/retail-workflow.js','utf8'),context);await context.startRetailEmbeddedWorkflow();
  assert.equal(tab,'new');assert.equal(get('#f-fulfillment').value,'Wire Out');assert.equal(posts[0].type,'retail-workflow-ready');
  const data={type:'retail-workflow-fill',mode:'wire-out',draft:{items:[{name:'Safe item',qty:1,price:5}],sender:{},recipient:{},delivery_date:'2026-11-21'}};
  await listeners.message({origin:'https://evil.test',source:parent,data});assert.equal(draws,0);
  await listeners.message({origin:'https://pos.test',source:{},data});assert.equal(draws,0);
  await listeners.message({origin:'https://pos.test',source:parent,data});assert.equal(draws,1);assert.equal(context.formItems[0].name,'Safe item');
});


test('checkout waits for all scanned SKU lookups to finish',async()=>{
  let calls=0;const {app,el}=harness(async()=>{calls++;return response(saved);});
  app.setPendingScans(2);assert.equal(el('complete-sale').disabled,true);await app.checkout();assert.equal(calls,0);
  app.setPendingScans(1);await app.checkout();assert.equal(calls,0);
  app.setPendingScans(0);assert.equal(el('complete-sale').disabled,false);await app.checkout();assert.equal(calls,1);
});

test('Take Order and the full-screen wire-out place Routing after Items and can reveal it',()=>{
  const appSource=readFileSync('app/static/app.js','utf8');
  const markup=appSource.slice(appSource.indexOf('<div class="counter-fields">'), appSource.indexOf('<section id="counter-checkout"'));
  const ids=[...markup.matchAll(/<section class="panel"([^>]*)>/g)].map(match=>match[1].match(/id="([^"]+)"/)?.[1] || 'fulfillment');
  assert.deepEqual(ids,['fulfillment','counter-customer','counter-recipient','counter-items','wire-out-intake','counter-message']);
  class Node extends Element {
    constructor(){super();this.attributes={};this.tagName='SECTION';}
    setAttribute(key,value){this.attributes[key]=value;}
    prepend(child){this.children.unshift(child);}
    contains(input){return input===this;}
    closest(){return null;}
  }
  const panels=ids.map(id=>{const panel=new Node();panel.id=id;return panel;});
  const fields=new Node();fields.children=panels.slice();
  const actions=new Node(),checkout=new Node();checkout.children=[actions];checkout.querySelector=()=>actions;
  const view={insertBefore(){}};
  let closed=0;
  const context=vm.createContext({window:{POSTouchKeyboard:{close(){closed++;}}},document:{body:{dataset:{}},
    querySelector:selector=>selector==='.counter-fields'?fields:{},getElementById:id=>id==='counter-checkout'?checkout:view,createElement:()=>new Node()}});
  vm.runInContext(readFileSync('app/static/retail-workflow.js','utf8'),context);
  context.compactRetailWireOut();
  const buttons=fields.children[0].children;
  assert.deepEqual(buttons.map(button=>button.textContent),['Order','Customer','Recipient','Items','Routing','Message']);
  context.revealRetailWorkflowField(panels[4]);
  assert.equal(buttons[4].attributes['aria-pressed'],'true');
  assert.equal(buttons[3].attributes['aria-pressed'],'false');
  assert.equal(context.document.body.dataset.flowPane,'details');
  assert.equal(closed,1);
  panels[4].hidden=true; // No enabled Wire-Out provider: do not offer an empty Routing tab.
  fields.children=panels.slice();
  context.compactRetailWireOut();
  assert.equal(fields.children[0].children[4].hidden,true);
});

test('Clover keeps the original total and checkout key across polling and a lost response',async()=>{
  const calls=[];
  const {app,el}=harness(async(url,options)=>{
    calls.push({url,body:options.body});
    if(calls.length===1)return response({waiting_for_usb:true},202);
    if(calls.length===2)throw new TypeError('Connection dropped');
    return response(saved);
  },{registerContext:{clover_terminal:true,clover_required:true}});
  el('payment-method').value='credit_card';
  await app.checkout();
  assert.equal(app.state().completed,false);
  assert.equal(el('complete-sale').textContent,'Retry same sale');
  assert.equal(el('clear-sale').disabled,true);
  const body=JSON.parse(calls[0].body);
  assert.equal(body.expected_total,'11.04');
  assert.equal(body.card_confirmed,false);
  assert.ok(body.request_key);
  await app.checkout();
  assert.equal(app.state().completed,true);
  assert.equal(calls.length,3);
  for(const call of calls){
    assert.equal(call.url,'/api/terminal-print/register/clover/sale');
    assert.equal(call.body,calls[0].body);
  }
});

test('Clover decline releases the screen for a new tender and never shows a paid receipt',async()=>{
  const {app,el}=harness(async()=>response({error:'Clover declined or cancelled the payment.'},402),{registerContext:{clover_terminal:true,clover_required:true}});
  el('payment-method').value='credit_card';
  el('sale-result').hidden=true;
  await app.checkout();
  assert.equal(app.state().completed,false);
  assert.equal(app.state().frozen,null);
  assert.equal(el('register-tender').disabled,false);
  assert.equal(el('sale-result').hidden,true);
  assert.match(el('register-status').textContent,/declined/);
});

test('split payments distribute remainder pennies and respect the selected invoices',()=>{
  const env=vm.createContext({});
  vm.runInContext(readFileSync('app/static/split-payments.js','utf8'),env);
  const {share,allocate}=env.SplitPayments;
  let remaining=25000;
  assert.deepEqual([3,2,1].map(n=>{const value=share(remaining,n);remaining-=value;return value;}),[8334,8333,8333]);
  const rows=[{entity_id:9,cents:300},{entity_id:2,cents:900}];
  assert.deepEqual(JSON.parse(JSON.stringify(allocate(rows,450))),[rows[0],{entity_id:2,cents:150}]);
  assert.throws(()=>allocate(rows,1201),/balances/);
});
