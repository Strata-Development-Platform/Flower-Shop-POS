const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const vm=require('node:vm');
const test=require('node:test');
const read=file=>readFileSync('app/static/'+file,'utf8');
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
function workspace(extra={}) {const context=vm.createContext({esc,businessDay:()=> '2026-11-23',...extra});vm.runInContext(read('workspaces.js'),context);return context;}

test('event calendar lays out Monday to Sunday across month, leap day and year boundaries',()=>{
  const app=workspace();
  const november=app.eventMonthGrid('2026-11');
  assert.equal(november.days[0],'2026-10-26');assert.equal(november.days[6],'2026-11-01');
  assert.equal(new Set(november.days).size,42);
  assert.ok(app.eventMonthGrid('2028-02').days.includes('2028-02-29'));
  assert.equal(app.eventMonthGrid('2026-12').next,'2027-01');
  assert.equal(app.eventMonthGrid('2026-01').previous,'2025-12');
  assert.throws(()=>app.eventMonthGrid('2026-13'),/valid calendar month/);
});

test('calendar keeps multiple events and unscheduled proposals and escapes saved content',()=>{
  const app=workspace();
  const html=app.eventCalendarMarkup('2026-11',[
    {entity_id:1,title:'<script>Wedding</script>',event_date:'2026-11-23T14:00',location_name:'<b>Venue</b>',status_name:'Approved'},
    {entity_id:2,title:'Dinner',event_date:'2026-11-23T18:00'},
    {entity_id:3,title:'Unscheduled',event_date:null},
  ]);
  assert.match(html,/Monday.*Tuesday.*Wednesday.*Thursday.*Friday.*Saturday.*Sunday/);
  for(const id of [1,2,3])assert.match(html,new RegExp(`data-event-open="${id}"`));
  assert.match(html,/Unscheduled proposals/);assert.doesNotMatch(html,/<script>|<b>/);
});

test('a late calendar response cannot replace another workspace or a newer month',async()=>{
  const targets=[],pending=[];let current;
  const app=workspace({state:{tab:'event-calendar'},pageHeading:()=>'',actionButton:()=>'',
    $:selector=>selector==='#view'?{set innerHTML(value){if(current)current.isConnected=false;current={isConnected:true};targets.push(current);}}:current,
    jget:()=>new Promise(resolve=>pending.push(resolve))});
  const first=app.renderEventCalendar(),second=app.renderEventCalendar();
  app.state.tab='orders';pending[1]({rows:[]});await second;pending[0]({rows:[]});await first;
  assert.ok(targets.every(target=>target.innerHTML===undefined));
});

test('review queues retain distinct evidence types and do not mutate invoice data',()=>{
  const state={};let calls=0;const app=workspace({reportState:state,renderReports:()=>calls++});
  app.openAccountingReviewQueue('archive');assert.equal(state.type,'accounts-receivable');assert.equal(state.receivableView,'archive');
  app.openAccountingReviewQueue('payments');assert.equal(state.type,'flagged-for-review');
  app.openAccountingReviewQueue('reconcile');assert.equal(state.type,'reconciliation');
  app.openAccountingReviewQueue('missing');assert.equal(calls,3);
  assert.match(app.reportBasisLabel('payments'),/Invoice-date.*payment-date/);
  assert.match(app.reportBasisLabel('ar-aging'),/not a historical balance/);
});

test('shared tender rules calculate exact change and reject incomplete or short payments',()=>{
  const app=vm.createContext({});vm.runInContext(read('pos-common.js'),app);const common=vm.runInContext('POSCommon',app);
  assert.deepEqual(JSON.parse(JSON.stringify(common.cashQuote('10.70','20'))),{received_cents:2000,change_cents:930});
  assert.equal(common.cashQuote('10.70','').change_cents,0);
  assert.equal(common.cashQuote(null,''),null);
  for(const [total,cash] of [['10.70','9'],[null,'20'],['NaN','20'],['-1','2'],['0','20']])assert.throws(()=>common.cashQuote(total,cash));
  assert.equal(common.postalAddress({company:'Company',street:'10 Road',unit:'Suite 2',city:'Orangeburg',state:'SC',zip:'29115'}),'Company\n10 Road\nSuite 2\nOrangeburg, SC 29115');
});

test('ticket and history proof links share media flags and preserve protected source URLs',()=>{
  const app=vm.createContext({});vm.runInContext(read('pos-common.js'),app);const common=vm.runInContext('POSCommon',app);
  const html=common.proofLinks({has_photo:true,has_signature:false},kind=>`/api/delivery-history/proof/paper/7/${kind}`);
  assert.match(html,/proof\/paper\/7\/photo/);assert.doesNotMatch(html,/Signature/);assert.match(html,/rel="noopener"/);
  assert.equal(common.proofLinks(null,()=>assert.fail('No proof URL expected')),'');
  const malicious=common.proofLinks({has_photo:true},()=>'/safe?x=" onmouseover="bad');
  assert.doesNotMatch(malicious,/href="[^"]*" onmouseover/);
});

test('employee section navigation keeps one staff identity and opens the existing time/payroll editors',async()=>{
  const opened=[],button={dataset:{employeeId:'9',employeeSection:'time'}};
  const app=vm.createContext({esc,show:async tab=>opened.push(tab),selectedTimeWorker:null,timeDashboardSection:'cards',
    payrollQuery:{},payrollView:'overview',timeRead:async()=>({profiles:[{worker:9,schedule:3}]}),toast:()=>{}});
  vm.runInContext(read('staff.js'),app);vm.runInContext('activeStaff={admin:true,permissions:[]}',app);
  assert.match(app.employeeProfileTabs(9,'identity'),/data-employee-id="9"/);
  app.bindEmployeeProfileTabs({querySelectorAll:()=>[button]});
  await button.onclick();assert.equal(app.selectedTimeWorker,9);assert.equal(app.timeDashboardSection,'workers');
  button.dataset.employeeSection='payroll';await button.onclick();assert.equal(app.payrollQuery.schedule,3);assert.equal(app.payrollView,'process');
  assert.deepEqual(opened,['timeclock-dashboard','payroll']);
  vm.runInContext('activeStaff={admin:false,permissions:["time_self"]}',app);
  assert.equal(app.employeeProfileTabs(9,'time'),'');
});

function accountPickerFixture() {
  const nodes=new Map(),elements=[];const list={children:[],append(x){this.children.push(x);},replaceChildren(){this.children=[];}};
  const filter={value:''},sort={value:'name'},status={},scope={};
  nodes.set('[data-account-list]',list);nodes.set('[data-account-filter]',filter);nodes.set('[data-account-sort]',sort);nodes.set('[data-account-count]',status);nodes.set('[data-account-scope]',scope);nodes.set('[data-account-refresh]',{});
  const root={isConnected:true,setAttribute(){},querySelector:s=>nodes.get(s)};
  const pending=[],app=vm.createContext({jget:url=>{pending.push({url});return new Promise(resolve=>pending.at(-1).resolve=resolve);},money:value=>'$'+value,
    document:{body:{dataset:{}},createElement:()=>{const el={children:[],setAttribute(){},append(...children){this.children.push(...children);}};elements.push(el);return el;}}});
  vm.runInContext(read('retail-workflow.js'),app);
  return {app,root,list,filter,sort,status,scope,pending};
}

test('shared due-account picker supports guest keys, scoped lists, sorting and refresh races',async()=>{
  const ui=accountPickerFixture(),chosen=[];
  const picker=ui.app.createRetailAccountPicker(ui.root,id=>chosen.push(id),{endpoint:'/api/collections/open-accounts'});
  assert.equal(ui.pending[0].url,'/api/collections/open-accounts');
  ui.pending[0].resolve({scope:'location',review_count:2,rows:[{customer_id:null,account_key:'guest:abc',name:'Guest Buyer',company:'',email:'guest@example.test',balance_cents:1500,open_invoices:1},{customer_id:7,account_key:'customer:7',name:'Alpha Buyer',company:'',balance_cents:500,open_invoices:1}]});
  await new Promise(setImmediate);
  assert.equal(ui.list.children[0].children[0].children[0].textContent,'Alpha Buyer');
  ui.sort.value='amount';ui.sort.onchange();ui.list.children[0].children[0].onclick();assert.equal(chosen[0],'guest:abc');
  ui.filter.value='guest@example.test';ui.filter.oninput();assert.equal(ui.list.children.length,1);assert.match(ui.scope.textContent,/active location.*2 invoice/);
  const old=picker.refresh(),fresh=picker.refresh();ui.pending[2].resolve({scope:'location',rows:[]});await fresh;ui.pending[1].resolve({scope:'location',rows:[{name:'Stale'}]});await old;
  assert.match(ui.status.textContent,/0 of 0/);
});

test('an old employee payroll lookup cannot switch sections after a newer navigation',async()=>{
  const opened=[],pending=[],button={isConnected:true,dataset:{employeeId:'9',employeeSection:'payroll'}};
  const app=vm.createContext({esc,show:async tab=>opened.push(tab),selectedTimeWorker:null,timeDashboardSection:'cards',payrollQuery:{},payrollView:'overview',
    timeRead:()=>new Promise(resolve=>pending.push(resolve)),toast:()=>{}});
  vm.runInContext(read('staff.js'),app);vm.runInContext('activeStaff={admin:true,permissions:[]}',app);
  app.bindEmployeeProfileTabs({querySelectorAll:()=>[button]});const old=button.onclick();
  button.dataset.employeeSection='identity';await button.onclick();pending[0]({profiles:[{worker:9,schedule:3}]});await old;
  assert.deepEqual(opened,['staff-admin']);
});


test('house accounts use a plain description for each view and other reports keep their scope',()=>{
  const app=workspace();
  assert.equal(app.reportDescription('accounts-receivable','open','Company'),'Customer accounts with an outstanding balance.');
  assert.match(app.reportDescription('accounts-receivable','current','Company'),/review before payment/);
  assert.match(app.reportDescription('accounts-receivable','archive','Company'),/Older invoices/);
  assert.match(app.reportDescription('accounts-receivable','archive_resolved','Company'),/Previous balance review/);
  assert.match(app.reportDescription('payments','open','West Shop'),/Scope: West Shop\./);
});
