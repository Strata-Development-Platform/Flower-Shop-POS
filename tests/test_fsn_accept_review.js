const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const vm=require('node:vm');
const test=require('node:test');
const source=readFileSync('app/static/fsn-orders.js','utf8');
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function order(state='pending',extra={}) {
  return {order_id:'1200',revision:1,state,entity_id:null,details:{sender:{name:'Sender'},recipient:{name:'Recipient'},
    items:[],currency:'USD',delivery_date:'2026-11-24'},...extra};
}
function app() {
  const data={enabled:true,environment:'production',alerts:[],rows:[order()]};
  const nodes=new Map(),posts=[],gets=[],opened=[],messages=[],navigation=[];
  let target,reviewRecord;
  function makeTarget() {
    const buildSections=()=>data.rows.map(row=>{
      const accept={},reveal={},submit={},reason={value:'Cannot fulfill',focus(){}},form={elements:{reason},reportValidity:()=>true};
      const controls={'[data-fsn-accept]':accept,'[data-fsn-show-reject]':reveal,form,'[data-fsn-local]':null};
      form.querySelector=()=>submit;
      return {dataset:{fsnOrder:row.order_id},querySelector:s=>controls[s],accept,form};
    });
    let sections=buildSections();
    return {isConnected:true,dataset:{},get sections(){return sections;},set innerHTML(value){this.markup=value;sections=buildSections();},
      contains:()=>false,querySelectorAll:s=>s==='[data-fsn-order]'?sections:[]};
  }
  nodes.set('#view',{set innerHTML(value){if(target)target.isConnected=false;target=makeTarget();target.markup=value;nodes.set('#fsn-inbox-body',target);}});
  for(const name of ['#fsn-inbox-check','#fsn-inbox-refresh','#fsn-inbox-sound'])nodes.set(name,{});
  const context=vm.createContext({setTimeout:()=>1,clearTimeout(){},URLSearchParams,esc,$:s=>nodes.get(s),$$:()=>[],activeStaff:{location:1,locations:[{id:1,name:'Main'}]},
    state:{tab:'fsn-orders'},document:{activeElement:null},pageHeading:()=>'',bindFsnReferenceImages(){},fsnReferenceProducts:()=>'',
    toast:(...args)=>messages.push(args),show:tab=>navigation.push(tab),openOrder:async(...args)=>opened.push(args),
    jget:async url=>{gets.push(url);const copy=structuredClone(data);const id=new URLSearchParams(url.split('?')[1]).get('review_order');
      if(id)copy.review_order=structuredClone(reviewRecord===undefined?data.rows.find(row=>row.order_id===id)||null:reviewRecord);return copy;},
    jpost:async(url,body)=>{posts.push({url,body});return {ok:true};}});
  vm.runInContext(source,context);
  context.displayFsnAlerts=()=>{};context.updateFsnSoundButtons=()=>{};
  return {context,data,nodes,posts,gets,opened,messages,navigation,get target(){return target;},set review(value){reviewRecord=value;}};
}

test('explicit accept waits for confirmed POS ticket, opens once, and Back returns to inbox',async()=>{
  const a=app();await a.context.renderFsnOrders();
  a.context.jpost=async(url,body)=>{a.posts.push({url,body});a.data.rows=[order('accepting')];return {ok:true};};
  await a.target.sections[0].accept.onclick();
  assert.equal(a.posts.length,1);assert.equal(a.posts[0].body.action,'accept');assert.equal(a.opened.length,0);
  assert.match(a.gets.at(-1),/review_order=1200/);
  a.data.rows=[order('accepted',{entity_id:73,reference:'500-FSN-In'})];
  await a.context.pollFsnAlerts();
  assert.equal(a.opened.length,1);assert.equal(a.opened[0][0],73);
  await a.context.pollFsnAlerts();assert.equal(a.opened.length,1);
  a.opened[0][1]();assert.deepEqual(a.navigation,['fsn-orders']);
});

test('immediately confirmed acceptance opens the ticket and already accepted inbox rows never auto-open',async()=>{
  const a=app();await a.context.renderFsnOrders();
  a.context.jpost=async()=>{a.data.rows=[order('accepted',{entity_id:81})];return {ok:true};};
  await a.target.sections[0].accept.onclick();assert.equal(a.opened[0][0],81);
  const b=app();b.data.rows=[order('accepted',{entity_id:82})];await b.context.renderFsnOrders();
  await b.context.pollFsnAlerts();assert.equal(b.opened.length,0);
});

test('the selected order status opens a confirmed ticket even outside the inbox page limit',async()=>{
  const a=app();await a.context.renderFsnOrders();
  await a.target.sections[0].accept.onclick();
  a.review=order('accepted',{entity_id:99});a.data.rows=[];
  await a.context.pollFsnAlerts();assert.equal(a.opened[0][0],99);
});

test('failed acceptance and rejection never open a ticket',async()=>{
  const a=app();await a.context.renderFsnOrders();
  a.context.jpost=async()=>{throw new Error('FSN request failed');};
  await a.target.sections[0].accept.onclick();
  assert.match(a.messages[0][0],/FSN request failed/);
  a.data.rows=[order('accepted',{entity_id:90})];await a.context.pollFsnAlerts();assert.equal(a.opened.length,0);
  const b=app();await b.context.renderFsnOrders();
  b.context.jpost=async(url,body)=>{b.posts.push({url,body});b.data.rows=[];return {ok:true};};
  b.target.sections[0].form.onsubmit({preventDefault(){}});
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(b.posts[0].body.action,'reject');assert.equal(b.opened.length,0);
});

test('revised, uncertain, rejected and invalid ticket results do not auto-open',async()=>{
  for(const record of [order('accepted',{revision:2,entity_id:70}),order('review',{entity_id:70}),order('rejected'),
                       order('accepted',{entity_id:null}),order('accepted',{entity_id:'70'})]){
    const a=app();await a.context.renderFsnOrders();await a.target.sections[0].accept.onclick();
    a.data.rows=[record];await a.context.pollFsnAlerts();assert.equal(a.opened.length,0);
  }
});

test('navigating away, switching location or environment prevents delayed automatic opening',async()=>{
  for(const change of [a=>{a.target.isConnected=false;a.context.state.tab='orders';},
                       a=>{a.context.activeStaff.location=2;},a=>{a.data.environment='development';}]){
    const a=app();await a.context.renderFsnOrders();await a.target.sections[0].accept.onclick();
    change(a);a.data.rows=[order('accepted',{entity_id:80})];await a.context.pollFsnAlerts();
    a.context.state.tab='fsn-orders';a.context.activeStaff.location=1;a.data.environment='production';
    await a.context.renderFsnOrders();assert.equal(a.opened.length,0);
  }
});

test('an acceptance response arriving after navigation does not reopen the inbox',async()=>{
  const a=app();await a.context.renderFsnOrders();let finish;
  a.context.jpost=()=>new Promise(resolve=>finish=resolve);
  const pending=a.target.sections[0].accept.onclick();
  a.context.state.tab='orders';a.target.isConnected=false;finish({ok:true});await pending;
  assert.equal(a.opened.length,0);assert.equal(a.gets.length,1);
});

test('a newer inbox refresh wins over an older asynchronous response',async()=>{
  const a=app();let finish;let calls=0;
  a.context.jget=async()=>++calls===1?new Promise(resolve=>finish=resolve):{...a.data,rows:[order('accepted',{entity_id:50})]};
  const first=a.context.renderFsnOrders();await a.context.renderFsnOrders();const target=a.target;
  finish(a.data);await first;assert.equal(a.target,target);assert.equal(a.opened.length,0);
});

test('ticket-opening failures do not resend acceptance or print automatically',async()=>{
  const a=app();await a.context.renderFsnOrders();
  a.context.jpost=async(url,body)=>{a.posts.push({url,body});a.data.rows=[order('accepted',{entity_id:70})];return {ok:true};};
  a.context.openOrder=async()=>{throw new Error('Connection lost');};
  await a.target.sections[0].accept.onclick();
  assert.equal(a.posts.length,1);assert.match(a.messages.at(-1)[0],/FSN accepted.*Open POS order/);
  await a.context.pollFsnAlerts();assert.equal(a.posts.length,1);
});

test('confirmation polling waits while the user is typing in another inbox form',async()=>{
  const a=app();await a.context.renderFsnOrders();
  a.context.jpost=async()=>{a.data.rows=[order('accepting')];return {ok:true};};
  await a.target.sections[0].accept.onclick();
  assert.match(a.target.markup,/saved ticket will open here/);
  const field={matches:selector=>selector.split(",").map(part=>part.trim()).includes("textarea")};
  a.context.document.activeElement=field;a.target.contains=node=>node===field;
  a.data.rows=[order('accepted',{entity_id:42})];
  await a.context.pollFsnAlerts();assert.equal(a.opened.length,0);assert.match(a.gets.at(-1),/alerts=1/);
  a.context.document.activeElement=null;await a.context.pollFsnAlerts();assert.equal(a.opened[0][0],42);
});

test('an older inbox refresh cannot overwrite the ticket opened by confirmation polling',async()=>{
  const a=app();await a.context.renderFsnOrders();await a.target.sections[0].accept.onclick();
  const previous=a.target;let finish,calls=0;
  a.context.jget=async()=>++calls===1?new Promise(resolve=>finish=resolve):{...a.data,rows:[order('accepted',{entity_id:72})]};
  a.context.openOrder=async id=>{a.opened.push([id]);previous.isConnected=false;};
  const refresh=a.context.renderFsnOrders();await a.context.pollFsnAlerts();
  assert.equal(a.opened[0][0],72);finish(a.data);await refresh;
  assert.equal(a.target,previous);
});

test('wire-in review separates items, optional delivery and the reported relay split',async()=>{
  const a=app();
  const details=a.data.rows[0].details;
  Object.assign(details,{type:'R',items:[{price_cents:3500},{price_cents:1250}],delivery_cents:0,split_percent:'80.00'});
  await a.context.renderFsnOrders();
  assert.match(a.target.markup,/Items total<\/dt><dd>\$47\.50/);
  assert.match(a.target.markup,/Delivery fee<\/dt><dd>\$0\.00/);
  assert.match(a.target.markup,/F2F split<\/strong> 80\/20/);
  Object.assign(details,{delivery_cents:null,split_percent:null});
  details.items[1].price_cents=null;
  await a.context.renderFsnOrders();
  assert.match(a.target.markup,/Items total<\/dt><dd>Not supplied/);
  assert.match(a.target.markup,/F2F split<\/strong> Not supplied/);
  assert.match(a.target.markup,/Delivery fee<\/dt><dd>Not supplied/);
  Object.assign(details,{type:'W',split_percent:'80'});
  await a.context.renderFsnOrders();
  assert.doesNotMatch(a.target.markup,/F2F split/);
});

test('pending review uses provider tax and total values without estimating missing amounts',async()=>{
  const a=app(),details=a.data.rows[0].details;
  Object.assign(details,{type:'W',items:[{name:'Bouquet',price_cents:3500}],delivery_cents:700,
    taxes:[{label:'State <tax>',cents:210},{label:'Local tax',cents:35}],discount_cents:200,fill_cents:4245});
  await a.context.renderFsnOrders();
  assert.match(a.target.markup,/Tax<\/dt><dd>\$2\.45/);
  assert.match(a.target.markup,/Discount<\/dt><dd>\$2\.00/);
  assert.match(a.target.markup,/FSN order total<\/dt><dd>\$42\.45/);
  assert.match(a.target.markup,/State &lt;tax&gt;: \$2\.10/);
  details.taxes[1].cents=null;details.fill_cents=null;
  await a.context.renderFsnOrders();
  assert.match(a.target.markup,/Tax<\/dt><dd>Not supplied/);
  assert.match(a.target.markup,/FSN order total<\/dt><dd>Not supplied/);
  details.taxes=[];await a.context.renderFsnOrders();
  assert.match(a.target.markup,/Tax<\/dt><dd>Not supplied/);
});

test('website review omits marketing descriptions and wire-in custom design instructions remain visible',async()=>{
  const a=app(),details=a.data.rows[0].details;
  Object.assign(details,{type:'W',items:[{name:'Bouquet',description:'Marketing <script>copy</script>',variant:'Deluxe',price_cents:6500},
    {description:'Marketing fallback',price_cents:1000}]});
  await a.context.renderFsnOrders();
  assert.doesNotMatch(a.target.markup,/Marketing|<script>/);
  assert.match(a.target.markup,/Selected option:<\/strong> Deluxe/);
  assert.match(a.target.markup,/Product name not supplied/);
  Object.assign(details,{type:'R',items:[{name:'Custom bouquet',description:'Use pink roses\nNo lilies <please>',price_cents:6500},
    {description:'Wrapped tulips only',price_cents:1000}]});
  await a.context.renderFsnOrders();
  assert.match(a.target.markup,/Use pink roses\nNo lilies &lt;please&gt;/);
  assert.match(a.target.markup,/Wrapped tulips only/);
});
