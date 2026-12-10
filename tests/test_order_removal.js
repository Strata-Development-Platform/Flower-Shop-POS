const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const path=require('node:path');
const test=require('node:test');
const vm=require('node:vm');
const source=readFileSync(path.join(__dirname,'../app/static/order-removal.js'),'utf8');
const workspaces=readFileSync(path.join(__dirname,'../app/static/workspaces.js'),'utf8');
const wire=readFileSync(path.join(__dirname,'../app/static/wire-out.js'),'utf8');
const tick=()=>new Promise(setImmediate);
const escape=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const preview=()=>({entity_id:7,increment_id:'1042',state:'preview',workflow_key:null,customer_name:'Buyer <script>',
  draft:false,house:false,charge_cents:10000,refund_cents:10000,remaining_refund_cents:10000,
  account_before_cents:0,account_after_cents:0,credit_before_cents:0,credit_after_cents:0,digest:'version-1',blockers:[],can_complete:false,
  returns:[{kind:'checkout',payment_id:11,method:'cash',label:'Cash',cents:10000,received_cents:10000,completed:false,restore_credit:false,reference_required:false}]});

function app(handler,admin=true,wirePanel=null) {
  let html='',nodes=new Map(),forms=[],closed=0,focused=0,saved=0;
  const listeners={};
  const dialog={id:'',className:'',isConnected:true,setAttribute(){},showModal(){},
    addEventListener(name,fn){listeners[name]=fn;},remove(){this.isConnected=false;},
    close(){closed++;listeners.close?.();},
    get innerHTML(){return html;},set innerHTML(value){
      html=value;nodes=new Map();forms=[];
      for(const name of ['close','refresh','status','complete','cancel','wire']) {
        const selector=`[data-removal-${name}]`;
        if(value.includes(`data-removal-${name}`))nodes.set(selector,{disabled:false,textContent:''});
      }
      if(value.includes('data-removal-start'))nodes.set('[data-removal-start]',{reportValidity:()=>true,elements:{
        reason:{value:'Customer cancellation'},username:{value:'admin'},password:{value:'admin password'}}});
      for(const match of value.matchAll(/<form data-removal-return="(\d+)"/g))forms.push({dataset:{removalReturn:match[1]},
        reportValidity:()=>true,elements:{returned:{checked:true},reference:{value:'processor-123'}}});
      nodes.set('[role="status"]',{textContent:''});
    },
    querySelector(selector){return nodes.get(selector)||null;},
    querySelectorAll(selector){return selector==='[data-removal-return]'?forms:selector==='button'?[...nodes.values()].filter(n=>'disabled'in n):[];}};
  const calls=[];
  const context=vm.createContext({money:n=>'$'+Number(n).toFixed(2),esc:escape,activeStaff:{admin,time_zone:"America/New_York"},
    uniquePaymentKey:()=> 'removal-ui-stable-key',toast(){},document:{activeElement:{focus(){focused++;}},getElementById:id=>id==="order-wire-out"?wirePanel:null,
      createElement:()=>dialog,body:{append(){}}},jpost:async(url,body)=>{
        calls.push({url,body:JSON.parse(JSON.stringify(body))});return handler(url,body);
      }});
  vm.runInContext(workspaces,context);
  vm.runInContext(source,context);
  return {context,dialog,calls,get html(){return html;},get forms(){return forms;},get closed(){return closed;},get focused(){return focused;},
    onSaved:async()=>{saved++;},get saved(){return saved;}};
}

test('closing the removal preview leaves payments untouched and restores focus',async()=>{
  const ui=app(()=>preview());
  await ui.context.openOrderRemoval({entity_id:7},ui.onSaved);
  assert.match(ui.html,/Buyer &lt;script&gt;/);assert.doesNotMatch(ui.html,/<script>/);
  ui.dialog.querySelector('[data-removal-close]').onclick();
  assert.equal(ui.calls.length,1);assert.match(ui.calls[0].url,/\/preview$/);
  assert.equal(ui.closed,1);assert.equal(ui.focused,1);
});

test('a Wire Out blocker opens the original ticket verification without submitting anything',async()=>{
  let focus=0;
  const details={open:false,querySelector:()=>({focus(){focus++;}})};
  const panel={querySelector:selector=>selector==='[data-wire-recover]'?{closest:()=>details}:null};
  const ui=app(()=>({...preview(),blockers:[{message:'Verify the original relay',action:'wire_out'}]}),true,panel);
  await ui.context.openOrderRemoval({entity_id:7},ui.onSaved);
  assert.match(ui.html,/Verify the original relay/);
  assert.equal(ui.dialog.querySelector('[data-removal-start]'),null);
  ui.dialog.querySelector('[data-removal-wire]').onclick();
  assert.equal(details.open,true);
  assert.equal(focus,1);
  assert.equal(ui.closed,1);
  assert.equal(ui.calls.length,1);
});

test('approval, refund recording and final removal are separate deliberate steps with stable references',async()=>{
  let state=preview();
  const ui=app((url,body)=>{
    if(url.endsWith('/preview'))return state;
    if(body.action==='start'){state={...state,state:'pending',workflow_key:body.request_key,digest:'version-2'};}
    if(body.action==='return'){state={...state,returns:state.returns.map(r=>({...r,completed:true,reference:''})),can_complete:true,remaining_refund_cents:0,digest:'version-3'};}
    if(body.action==='complete')return {...state,state:'complete'};
    return state;
  },false);
  await ui.context.openOrderRemoval({entity_id:7},ui.onSaved);
  ui.dialog.querySelector('[data-removal-start]').onsubmit({preventDefault(){}});await tick();
  assert.equal(ui.calls[1].body.action,'start');assert.equal(ui.calls[1].body.admin.username,'admin');
  assert.match(ui.html,/Removal pending/);assert.equal(ui.dialog.querySelector('[data-removal-complete]'),null);
  ui.forms[0].onsubmit({preventDefault(){}});await tick();
  assert.equal(ui.calls[2].body.action,'return');assert.equal(ui.calls[2].body.payment_id,11);assert.equal(ui.calls[2].body.returned,true);
  assert.equal(ui.calls[2].body.request_key,ui.calls[1].body.request_key);
  assert.match(ui.html,/Recorded — do not return again/);
  assert.equal(ui.saved,0);
  await ui.dialog.querySelector('[data-removal-complete]').onclick();
  assert.equal(ui.calls[3].body.digest,'version-3');assert.equal(ui.saved,1);assert.equal(ui.closed,1);
});

test('a lost refund response keeps the pending workflow and refresh discovers the recorded return',async()=>{
  let state={...preview(),state:'pending',workflow_key:'existing-workflow'};
  const ui=app((url,body)=>{
    if(body.action==='return'){
      state={...state,returns:state.returns.map(r=>({...r,completed:true})),can_complete:true,remaining_refund_cents:0};
      throw Error('Connection lost');
    }
    return state;
  });
  await ui.context.openOrderRemoval({entity_id:7},ui.onSaved);
  ui.forms[0].onsubmit({preventDefault(){}});await tick();
  assert.match(ui.dialog.querySelector('[data-removal-status]').textContent,/Completed refunds remain recorded/);
  await ui.dialog.querySelector('[data-removal-refresh]').onclick();
  assert.equal(ui.forms.length,0);assert.match(ui.html,/Recorded — do not return again/);
  assert.equal(ui.calls.filter(r=>r.body.action==='return').length,1);assert.equal(ui.saved,0);
});

test('retained removal receipts distinguish restored credit and escape all references',()=>{
  const ui=app(()=>preview());
  const result=ui.context.removalReceiptMarkup({...preview(),state:'complete',reason:'<script>',workflow_key:'key',
    returns:[{label:'Credit',cents:7000,reference:'<img>',restore_credit:false},{cents:3000,restore_credit:true}],removed_at:'2026-11-24'});
  assert.match(result,/Store credit restored: \$30\.00/);assert.match(result,/Refund · Credit: \$70\.00/);
  assert.match(result,/&lt;img&gt;/);assert.doesNotMatch(result,/<script>/);assert.match(result,/\/print\/7\/ticket/);
});

test('archived tickets show the local removal time, reversal and retained ticket link',()=>{
  const {context}=app(()=>preview());
  const receipt={...preview(),state:'complete',reason:'Sandbox cleanup',workflow_key:'test-ref',
    removed_at:'2026-12-10T03:15:00+00:00',remaining_refund_cents:0};
  const html=context.removalReceiptMarkup(receipt);
  assert.match(html,/Dec 9, 2026.*10:15 PM/);
  assert.match(html,/Sandbox cleanup · Reference test-ref/);
  assert.ok(html.includes('Charge reversed: $100.00. Amount due: $0.00. Money returned: $100.00.'));
  assert.ok(html.includes('/print/7/ticket?format=current'));
  assert.ok(context.removalReceiptMarkup({...receipt,removed_at:null}).includes('— · Sandbox cleanup'));
});

test('unknown date styles safely use the full date',()=>{
  const {context}=app(()=>preview());
  for(const style of ['long','unsupported','constructor']){
    assert.equal(context.dateLabel('2026-12-09',style),'Wednesday, December 9, 2026');
  }
  assert.equal(context.dateLabel('2026-12-09','short'),'Dec 9, 2026');
});

test('House Account Wire-Out confirmation includes the exact account and amount and cancellation authorizes nothing',()=>{
  let accepted=false,message;
  const ctx=vm.createContext({money:n=>'$'+n.toFixed(2),confirm:text=>{message=text;return accepted;}});
  vm.runInContext(wire,ctx);
  assert.equal(ctx.confirmHouseWireSend('Garden Buyer',6634),null);
  assert.match(message,/Garden Buyer/);assert.match(message,/\$66\.34/);assert.match(message,/send this order/);
  accepted=true;
  assert.deepEqual(JSON.parse(JSON.stringify(ctx.confirmHouseWireSend('Garden Buyer',6634))),{confirmed:true,account_name:'Garden Buyer',cents:6634});
});
