const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = readFileSync(path.join(__dirname, "../app/static/app.js"), "utf8");
const shell = readFileSync(path.join(__dirname, "../app/static/index.html"), "utf8");
const wireSource = ["order-notifications.js","fsn-orders.js"].map(name=>readFileSync(path.join(__dirname,"../app/static",name),"utf8")).join("\n");

test("payment provider settings display only the saved selection and recover from save failure", async () => {
  const {context} = loadApp();
  const select={value:"stripe",disabled:false},status={textContent:""};
  const views=["stripe","cardpointe","external"].map(provider=>({dataset:{providerPanel:provider},hidden:false}));
  const panel={querySelector(selector){
    if(selector==="[data-payment-provider]")return select;
    if(selector==="[data-provider-status]")return status;
    return views.find(view=>selector===`[data-provider-panel="${view.dataset.providerPanel}"]`);
  },querySelectorAll:()=>views};
  let loaded=0,writes=[];
  context.bindCardPointeSettings=()=>{loaded++};
  context.bindStripeTestSettings=()=>{};
  context.jpost=async(url,body)=>{writes.push({url,body});return {ok:true}};
  context.bindPaymentProcessingSettings(panel);
  assert.deepEqual(views.map(view=>view.hidden),[false,true,true]);
  assert.equal(loaded,0);
  select.value="cardpointe";await select.onchange();
  assert.deepEqual(views.map(view=>view.hidden),[true,false,true]);
  assert.equal(loaded,1);
  assert.equal(writes[0].body.payment_settings_provider,"cardpointe");
  context.jpost=async()=>{throw Error("Save failed")};
  select.value="external";await select.onchange();
  assert.equal(select.value,"cardpointe");
  assert.deepEqual(views.map(view=>view.hidden),[true,false,true]);
  assert.equal(status.textContent,"Save failed");
});

function standaloneStripePanel(form, attemptsPanel, status) {
  const connect = {hidden:false, querySelector:()=>({})};
  const controls = new Map([
    ["form",form], ['[role="status"]',status], ['[data-stripe-attempts]',attemptsPanel],
    ['[data-stripe-connect]',connect], ['[data-stripe-uat-link]',{}], ['[data-stripe-readers]',{}],
  ]);
  return {querySelector:selector=>controls.get(selector)};
}

test("Stripe settings save test keys without showing the saved secret", async () => {
  const {context}=loadApp();
  const fields={publishable_key:{value:""},secret_key:{value:""}};
  const submit={disabled:false},testButton={disabled:true};
  const form={elements:fields,querySelector:()=>testButton,querySelectorAll:()=>[submit,testButton]};
  const status={textContent:""},attemptsPanel={hidden:true,querySelector:()=>({})};
  const panel=standaloneStripePanel(form,attemptsPanel,status);
  const writes=[];
  context.jget=async()=>({configured:true,publishable_key:"pk_test_12345678",live_enabled:false});
  context.jpost=async(url,body,method)=>{writes.push({url,body,method});return {ok:true}};
  context.FormData=function(){return Object.entries(fields).map(([key,field])=>[key,field.value]);};
  await context.bindStripeTestSettings(panel);
  assert.equal(panel.querySelector('[data-stripe-connect]').hidden,true);
  assert.equal(form.hidden,false);
  assert.equal(fields.publishable_key.value,"pk_test_12345678");
  assert.equal(fields.secret_key.value,"");
  fields.secret_key.value="sk_test_12345678";
  await form.onsubmit({preventDefault(){}});
  assert.equal(writes[0].body.secret_key,"sk_test_12345678");
  assert.equal(fields.secret_key.value,"");
  assert.doesNotMatch(status.textContent,/sk_test/);
  assert.equal(testButton.disabled,false);
});

test("Stripe test attempts show only operator references and allow review without charging", async () => {
  const {context}=loadApp();
  const fields={publishable_key:{value:""},secret_key:{value:""}},submit={disabled:false},testButton={disabled:true};
  const form={elements:fields,querySelector:()=>testButton,querySelectorAll:()=>[submit,testButton]};
  const status={textContent:""},note={textContent:""},reload={},children=[];
  const list={replaceChildren(){children.length=0},append(item){children.push(item)}};
  const attemptsPanel={hidden:true,querySelector:s=>s==='[data-attempt-list]'?list:s==='[data-refresh-attempts]'?reload:note};
  const panel=standaloneStripePanel(form,attemptsPanel,status);
  context.document.createElement=()=>({children:[],append(...nodes){this.children.push(...nodes)}});
  context.jget=async url=>url.endsWith('/attempts')?{attempts:[{id:'attempt1',checkout_key:'TEST-REF',amount_cents:1200,status:'uncertain'}]}:
    {configured:true,publishable_key:'pk_test_12345678',uat_enabled:true};
  let call;
  context.jpost=async(url,body)=>{call={url,body};return {status:'review'}};
  await context.bindStripeTestSettings(panel);
  assert.equal(attemptsPanel.hidden,false);
  assert.match(children[0].children[0].textContent,/TEST-REF/);
  await children[0].children[1].onclick();
  assert.equal(call.url,'/api/settings/stripe/test/attempt/attempt1/reconcile');
  assert.match(note.textContent,/No order was saved/);
});

test("Stripe test reader discovery only saves selected compatible assignments", async () => {
  const {context}=loadApp();
  const note={textContent:""},discover={},save={disabled:true},labels=[];
  const list={replaceChildren(){labels.length=0},append(node){labels.push(node)},
    querySelectorAll(){return labels.map(label=>label.children[0])}};
  const panel={querySelector:s=>s==='[role="status"]'?note:s==='[data-reader-list]'?list:s==='[data-discover]'?discover:save};
  context.document.createElement=()=>({dataset:{},children:[],append(node){this.children.push(node)}});
  const config={registers:[{id:1,name:'Front',location_id:2}],assignments:{}};
  context.jget=async()=>config;
  let saved;
  context.jpost=async(url,body,method)=>url.endsWith('/discover')?
    {account_id:'acct_12345678',has_more:false,readers:[{id:'tmr_12345678',label:'Counter',type:'simulated_wisepos_e',status:'online',supported:true}]}:
    (saved={url,body,method},{ok:true});
  await context.bindStripeTestReaders(panel);
  assert.equal(save.disabled,true);
  await discover.onclick();
  labels[0].children[0].value='tmr_12345678';
  await save.onclick();
  assert.equal(saved.method,'PUT');
  assert.equal(saved.body.account_id,'acct_12345678');
  assert.equal(saved.body.registers['1'],'tmr_12345678');
  assert.match(note.textContent,/No payment was sent/);
});

test("overpayment prompts require a deliberate choice and bind the exact store-credit amount", () => {
  const {context} = loadApp();
  let prompt, allow = false;
  context.confirm = message => {prompt=message;return allow;};
  assert.equal(context.storeCreditConfirmation(1250,"Test Buyer"),null);
  assert.match(prompt,/Test Buyer/);
  assert.match(prompt,/\$12.50/);
  allow=true;
  const approved=context.storeCreditConfirmation(1250,"Test Buyer");
  assert.equal(approved.allow_store_credit,true);
  assert.equal(approved.store_credit_cents,1250);
  context.confirm = () => {throw new Error("Exact payments must not prompt");};
  assert.equal(Object.keys(context.storeCreditConfirmation(0)).length,0);
});

test("check-number field appears only for checks and preserves its textual reference", () => {
  const {context} = loadApp();
  const events = {}, label = {hidden:true};
  const method = {value:"cash",addEventListener(name, handler) {events[name]=handler;}};
  const input = {value:"001234",closest: () => label};
  context.bindCheckNumber(method,input);
  assert.equal(label.hidden,true);
  assert.equal(input.disabled,true);
  method.value="check"; events.change();
  assert.equal(label.hidden,false);
  assert.equal(input.disabled,false);
  assert.equal(input.value,"001234");
  method.value="credit_card"; events.change();
  assert.equal(label.hidden,true);
  assert.equal(input.disabled,true);
});

test("financial history displays Late-Fee separately from invoice accounting classification", () => {
  const {context} = loadApp();
  const rows = [{kind:"Invoice", record_type:"Late-Fee"}, {kind:"Invoice", record_type:"Invoice"},
    {kind:"Cancelled", record_type:"Cancelled"}, {kind:"Invoice", record_type:"Late-Fee · Review"}];
  const html = context.financeTable(rows, [["kind", "Record type"]], "History");
  assert.match(html, /<td class="">Late-Fee<\/td>/);
  assert.match(html, /<td class="">Invoice<\/td>/);
  assert.match(html, /<td class="">Cancelled<\/td>/);
  assert.match(html, /Late-Fee · Review/);
  assert.equal(rows[0].kind, "Invoice");
});

test("history rows open their own invoice and keep embedded actions and text selection separate", () => {
  const {context} = loadApp();
  let clicked = 0, selected = "";
  const row = {classList:{add: value => assert.equal(value, "invoice-history-row")}};
  const button = {closest: selector => selector === "tr" ? row : null, click: () => clicked++};
  const container = {querySelectorAll: selector => {assert.equal(selector, "[data-finance-order]"); return [button];}};
  context.document.getSelection = () => ({toString: () => selected});
  context.bindInvoiceHistoryRows(container);
  row.onclick({target:{closest: () => null}});
  assert.equal(clicked, 1);
  row.onclick({target:{closest: () => ({tagName:"BUTTON"})}});
  assert.equal(clicked, 1);
  selected = "Copy invoice details";
  row.onclick({target:{closest: () => null}});
  assert.equal(clicked, 1);
});

test("history invoice links honor order access and the active selling location", () => {
  const {context} = loadApp();
  context.permissions = () => true;
  context.activeStaff = {location:1,admin:true};
  assert.equal(context.canOpenHistoryInvoice({entity_id:7,selling_location_id:1}), true);
  assert.equal(context.canOpenHistoryInvoice({entity_id:7,selling_location_id:2}), false);
  assert.equal(context.canOpenHistoryInvoice({entity_id:null,selling_location_id:1}), false);
  context.activeStaff.location = null;
  assert.equal(context.canOpenHistoryInvoice({entity_id:7,selling_location_id:2}), true);
  context.permissions = () => false;
  assert.equal(context.canOpenHistoryInvoice({entity_id:7,selling_location_id:2}), false);
});

test("open house-account report displays the complete list without pagination controls", () => {
  const {context} = loadApp();
  context.activeStaff = {location:1};
  context.permissions = () => true;
  context.financeMoney = value => "$" + value;
  context.metric = (label, value) => `<div>${label} ${value}</div>`;
  context.financeTable = (rows, columns) => {
    assert.ok(columns.some(([key, label, kind]) => key === "contact" && label === "Contact" && kind === "customer-contact"));
    return `<table>${rows.length} accounts</table>`;
  };
  context.financePager = () => {throw Error("Open account list must not paginate");};
  const html = context.reportBody("accounts-receivable", {rows:Array.from({length:300}, () => ({})),
    total:300, open_accounts:300, open_invoices:300, open_balance:1000});
  assert.match(html, /Showing all 300 matching accounts/);
  assert.match(html, /<table>300 accounts<\/table>/);
  assert.doesNotMatch(html, /data-finance-page/);
});

test("returning to the visible House Accounts Due list refreshes it without interrupting a review or search", () => {
  const {context} = loadApp();
  vm.runInContext('state.tab = "ledger-receivables"', context);
  const search = {value: ""};
  let refreshes = 0, reviewing = false, onList = true;
  context.renderReports = () => refreshes++;
  context.document.querySelector = selector => ({
    "#ar-accounts-filter": onList ? {elements: {query: search}} : null,
    "#report-body": {dataset: {printShop: "{}"}},
    "dialog[open]": reviewing ? {} : null,
  })[selector];
  context.refreshVisibleHouseAccounts();
  assert.equal(refreshes, 1);
  reviewing = true;
  context.refreshVisibleHouseAccounts();
  reviewing = false;
  search.value = "draft filter";
  context.refreshVisibleHouseAccounts();
  search.value = "";
  onList = false;
  context.refreshVisibleHouseAccounts();
  assert.equal(refreshes, 1);
});

test("customer references in order search open their resolved account without opening the order", () => {
  const {context} = loadApp();
  const row = {customer_name:"Former <Buyer>",customer_account_key:"customer:7"};
  assert.match(context.searchCustomerReference(row), /data-record-customer="customer:7"/);
  assert.match(context.searchCustomerReference(row), /Former &lt;Buyer&gt;/);
  let stopped = false, opened;
  const button = {dataset:{recordCustomer:"customer:7"}};
  const back = () => {};
  context.renderCustomerDetail = (key, page, goBack) => {opened = {key,page,goBack};};
  context.bindSearchCustomerReferences({querySelectorAll: () => [button]}, back);
  button.onclick({stopPropagation: () => {stopped = true;}});
  assert.equal(stopped,true);
  assert.equal(opened.key,"customer:7");
  assert.equal(opened.page,1);
  assert.equal(opened.goBack,back);
  assert.doesNotMatch(context.searchCustomerReference({customer_name:"Unlinked Guest"}), /data-record-customer/);
  context.mayOpen = () => false;
  assert.doesNotMatch(context.searchCustomerReference(row), /data-record-customer/);
});

function loadApp() {
  const view = {innerHTML: "", focus() {}, querySelectorAll: () => []};
  const control = {addEventListener() {}};
  const fsnControls = new Map(["settings", "enabled", "environment", "save", "status", "test",
    "token-form", "username", "password", "get-token", "inbox", "check-inbox", "orders",
    "notifications-link", "live-wire-out"].map(key =>
    [`#fsn-${key}`, {isConnected: true, replaceChildren() {}}]));
  const context = vm.createContext({
    document: {
      addEventListener() {},
      querySelector: selector => selector === "#view" ? view : fsnControls.get(selector) || control,
    },
    wireOutIntake: null,
    highlightCheckoutRequirements: () => [],
    startStaffWorkspace: () => new Promise(() => {}),
    terminalPrint: {start() {}, editor: () => ""},
    businessDay: () => "2026-11-17",
    Option: function (label, value) { this.label = label; this.value = value; },
    mayOpen: () => true,
    setWorkspace() {},
    setMenu() {},
  });
  vm.runInContext(readFileSync(path.join(__dirname,"../app/static/pos-common.js"),"utf8"), context);
  vm.runInContext(source, context, {filename: "app.js"});
  context.renderToday = () => { view.innerHTML = "Today dashboard"; };
  context.renderNewOrder = () => { view.innerHTML = "Take Order"; };
  return {context, view, fsnControls};
}

test("internal card details separate payments, show missing data and clear stale values", () => {
  const {context} = loadApp(), panel = {hidden:true, innerHTML:""};
  context.renderInternalCards(panel, [
    {row_id:"10", card:{source:"POS", type:"MasterCard", number:"xxxx-xxxx-xxxx-0001", expiration:"08/2033"}},
    {row_id:"11", card:{source:"Floranext", type:"Visa", number:"xxxx-xxxx-xxxx-0022", expiration:null}},
  ]);
  assert.equal(panel.hidden, false);
  for (const text of ["Card Type", "Credit Card Number", "Expiration Date", "MasterCard",
    "xxxx-xxxx-xxxx-0001", "08/2033", "Floranext order", "Visa", "Unavailable"]) {
    assert.ok(panel.innerHTML.includes(text), text);
  }
  context.renderInternalCards(panel, [{card:{number:"4".repeat(16)}}, {field:"Payment card"}]);
  assert.equal(panel.hidden, true);
  assert.equal(panel.innerHTML, "");
});

function loadWireAddressControls() {
  const {context} = loadApp();
  vm.runInContext(readFileSync(path.join(__dirname, "../app/static/wire-out.js"), "utf8"), context);
  return context;
}

test("gift card redemption retries reuse the approved amount and request after a lost response", async () => {
  const saved = new Map(), calls = [];
  const {context} = loadApp();
  let button, prompts = 0, releases;
  const panel = {
    set innerHTML(value) { button = {dataset: {gid: "7"}, textContent: "redeem"}; },
    querySelectorAll: () => [button],
  };
  context.document.querySelector = selector => selector === "#gc-panel" ? panel : {};
  context.jget = async () => ({rows: [{id: 7, amount: 25, balance: 25}]});
  context.jpost = (url, body) => {
    calls.push({url, ...body});
    if (calls.length === 1) return new Promise((_, reject) => { releases = reject; });
    return Promise.resolve({ok: true, balance: 20});
  };
  context.financeMoney = amount => "$" + amount;
  context.prompt = () => { prompts++; return "5.00"; };
  context.uniquePaymentKey = () => "fixed-redemption-reference";
  context.toast = () => {};
  context.sessionStorage = {
    getItem: key => saved.get(key),
    setItem: (key, value) => saved.set(key, value),
    removeItem: key => saved.delete(key),
  };
  await context.renderGiftCardsPanel();
  const inFlight = button.onclick();
  await button.onclick();
  assert.equal(calls.length, 1);
  releases(new Error("Response lost"));
  await inFlight;
  await context.renderGiftCardsPanel();
  assert.equal(button.textContent, "Retry $5 redemption");
  await button.onclick();
  assert.equal(prompts, 1);
  assert.deepEqual(calls, [
    {url: "/api/gift-cards/7/redeem", amount: "5.00", request_key: "fixed-redemption-reference"},
    {url: "/api/gift-cards/7/redeem", amount: "5.00", request_key: "fixed-redemption-reference"},
  ]);
  assert.equal(saved.size, 0);
});

test("issuing an automatic gift card suppresses double clicks and retries after a lost response", async () => {
  const saved = new Map(), calls = [];
  const {context} = loadApp();
  let fields, rejectFirst;
  const panel = {
    set innerHTML(value) {
      fields = new Map(["code", "amount", "recipient", "issue"].map(key => [`#gc-${key}`, {value: ""}]));
    },
    querySelectorAll: () => [],
  };
  context.document.querySelector = selector => selector === "#gc-panel" ? panel : fields.get(selector);
  context.jget = async () => ({rows: []});
  context.jpost = (url, body) => {
    calls.push({url, ...body});
    if (calls.length === 1) return new Promise((_, reject) => { rejectFirst = reject; });
    return Promise.resolve({ok: true, code: "GC-SAMPLE"});
  };
  context.uniquePaymentKey = () => "fixed-issuance-reference";
  context.toast = () => {};
  context.sessionStorage = {
    getItem: key => saved.get(key),
    setItem: (key, value) => saved.set(key, value),
    removeItem: key => saved.delete(key),
  };
  await context.renderGiftCardsPanel();
  fields.get("#gc-amount").value = "25.00";
  fields.get("#gc-recipient").value = "Sample buyer";
  const issue = fields.get("#gc-issue");
  const inFlight = issue.onclick();
  await issue.onclick();
  assert.equal(calls.length, 1);
  rejectFirst(new Error("Response lost"));
  await inFlight;
  await context.renderGiftCardsPanel();
  assert.equal(fields.get("#gc-issue").textContent, "Retry gift card issue");
  assert.equal(fields.get("#gc-amount").value, "25.00");
  assert.equal(fields.get("#gc-amount").disabled, true);
  await fields.get("#gc-issue").onclick();
  assert.equal(calls.length, 2);
  assert.deepEqual(calls[0], calls[1]);
  assert.equal(calls[1].request_key, "fixed-issuance-reference");
  assert.equal(saved.size, 0);
});

test("failed saves retain actionable server details and preserve generic error messages", async () => {
  const {context} = loadApp();
  const payload = {error:"Check the recipient address",code:"wire_out_address_mismatch",address_comparison:{fields:[]}};
  context.staffLocationHeaders = () => ({});
  context.fetch = async () => ({ok:false,redirected:false,json:async()=>payload});
  await assert.rejects(context.jpost("/api/order", {}), error => {
    assert.equal(error.message,payload.error);
    assert.equal(error.details,payload);
    return true;
  });
  context.fetch = async () => ({ok:false,redirected:false,json:async()=>null});
  await assert.rejects(context.jpost("/api/order", {}), /The POS could not save your changes/);
});

test("Wire-Out address errors escape displayed addresses and focus the indicated field", () => {
  const context = loadWireAddressControls();
  let focused=0, scrolled=0, revealed;
  const parent={tagName:"DETAILS",open:false};
  const field={parentElement:parent,classList:{add(value){assert.equal(value,"checkout-required-missing");}},
    setAttribute(key,value){assert.equal(key,"aria-invalid");assert.equal(value,"true");},
    scrollIntoView(){scrolled++;},focus(){focused++;}};
  const button={},target={innerHTML:"",querySelector:()=>button};
  context.revealRetailWorkflowField = value => {revealed=value;};
  const error={details:{code:"wire_out_address_mismatch",address_comparison:{order_address:"<script>order</script>",
    wire_address:"10 Main St\nColumbia, SC 29201",fields:[{key:"street",label:"Street address"}]}}};
  assert.equal(context.showWireAddressError(error,target,{elements:{street:field}}),true);
  assert.match(target.innerHTML,/Fields to check: Street address/);
  assert.match(target.innerHTML,/&lt;script&gt;order&lt;\/script&gt;/);
  assert.doesNotMatch(target.innerHTML,/<script>/);
  button.onclick();
  assert.equal(parent.open,true);assert.equal(focused,1);assert.equal(scrolled,1);assert.equal(revealed,field);
  assert.equal(context.showWireAddressError(new Error("Other error"),target),false);
});

test("copying an order address preserves venue unit and country and invalidates florist eligibility", () => {
  const context=loadWireAddressControls();
  for(const parts of [
    {company:"Example Venue",street:"10 Main St",unit:"Room 4",city:"Columbia",state:"SC",postal:"29201",country:"US"},
    {company:"",street:"20 Queen St",unit:"Suite 2",city:"Toronto",state:"ON",postal:"M5H 2N2",country:"Canada"},
  ]) {
    const elements=Object.fromEntries(["company","street","unit","city","state","postal","country"].map(key=>
      [key,{value:"Previous",classList:{remove(){}},removeAttribute(){}}]));
    let changed=0;const status={};
    assert.equal(context.copyWireRecipientAddress(context.formattedIntakeAddress(parts),{elements},{changedAddress(){changed++;}},status),true);
    for(const [key,value] of Object.entries(parts))assert.equal(elements[key].value,value,key);
    assert.equal(changed,1);assert.match(status.textContent,/Recheck the filling florist/);
  }
});

test("copying an ambiguous address preserves routing fields and asks for manual correction", () => {
  const context=loadWireAddressControls();
  const elements={street:{value:"Keep existing address"}},status={};
  assert.equal(context.copyWireRecipientAddress("10 Main St Columbia SC 29201",{elements},{changedAddress(){throw Error("Must not invalidate unchanged routing");}},status),false);
  assert.equal(elements.street.value,"Keep existing address");
  assert.match(status.textContent,/enter the Wire-Out fields manually/);
});

test("Wire-Out checkout uses one address snapshot for the ticket and FSN routing", async () => {
  const context=loadWireAddressControls();
  const nodes=new Map();
  context.document.querySelector=selector=>{
    if(!nodes.has(selector))nodes.set(selector,{value:"",dataset:{},disabled:false,isConnected:false,classList:{add(){},remove(){}}});
    return nodes.get(selector);
  };
  context.document.querySelector("#f-fulfillment").value="Wire Out";
  context.document.querySelector("#f-recipient").value="Test Recipient";
  context.reviewCustomerUpdate=async()=>({});context.cashPaymentData=()=>({});
  context.setOrderSaveDisabled=()=>{};context.orderPriceInputs=()=>({});
  context.senderCustomerProfile=()=>({});context.senderMatchController=()=>null;
  context.intakeSenderContact=()=>({name:"Test Sender",phone:"8035550100"});
  context.senderAddressValues=()=>({street:"5 Shop St",city:"Columbia",state:"SC",postal:"29201"});
  context.intakeAddressValues=()=>{throw Error("Do not read a second recipient snapshot");};
  context.uniquePaymentKey=()=>"test-checkout";context.toast=()=>{};
  const address={street:"10 Main Street",city:"Columbia",state:"SC",postal:"29201",company:"Venue",unit:"Room 4",country:"US"};
  let snapshots=0,saved;
  context.wireDraftForTest={hasProvider:()=>true,value:()=>{snapshots++;return {provider:"fsn",routing:"auto",address};}};
  vm.runInContext('wireOutIntake=wireDraftForTest;orderQuote={grand_total:20,payment_total:20};',context);
  context.jpost=async(url,body)=>{assert.equal(url,"/api/orders");saved=body;return {ok:true,entity_id:1,increment_id:"1001"};};
  await context.saveOrder(false);
  assert.equal(snapshots,1);
  assert.equal(saved.shipping_address,context.formattedIntakeAddress(saved.wire_out.address));
  assert.match(saved.shipping_address,/Venue\n10 Main Street\nRoom 4\nColumbia, SC 29201\nUS/);
});

test("House Account checkout Cancel preserves the editable ticket and OK submits one confirmed send for either routing choice", async () => {
  for (const routing of ["auto", "florist"]) {
    const context = loadWireAddressControls();
    const nodes = new Map();
    context.document.querySelector = selector => {
      if (!nodes.has(selector)) nodes.set(selector, {value: "", dataset: {}, disabled: false, isConnected: false,
        classList: {add() {}, remove() {}}});
      return nodes.get(selector);
    };
    context.document.querySelector("#f-fulfillment").value = "Wire Out";
    context.document.querySelector("#f-recipient").value = "Test Recipient";
    context.document.querySelector("#p-method").value = "house_account";
    context.reviewCustomerUpdate = async () => ({});
    context.cashPaymentData = () => ({});
    context.setOrderSaveDisabled = () => {};
    context.orderPriceInputs = () => ({payment_method: "house_account", charge_to_house_account: true});
    context.intakeSenderContact = () => ({name: "Wire Buyer", phone: "8035550100"});
    context.senderAddressValues = () => ({street: "5 Buyer St"});
    context.uniquePaymentKey = () => "confirmed-house-wire";
    context.toast = () => {};
    const draft = {provider: "fsn", routing, address: {street: "10 Main Street", city: "Columbia", state: "SC", postal: "29201"},
      ...(routing === "florist" ? {florist_id: "221", florist_name: "TWO PEAS IN A POD"} : {})};
    context.wireDraftForTest = {hasProvider: () => true, value: () => draft};
    vm.runInContext('wireOutIntake=wireDraftForTest;orderQuote={grand_total:66.34,payment_total:0};cust={customer_id:7,name:"Wire Buyer"};formItems.push({name:"Roses",price:50});', context);
    let allowed = false, prompts = 0;
    context.confirm = message => {
      prompts++;
      assert.match(message, /Charge \$66.34 to Wire Buyer/);
      assert.match(message, /send this order/);
      return allowed;
    };
    const writes = [];
    context.jpost = async (url, body) => {
      writes.push({url, body});
      return {ok: true, entity_id: 1, increment_id: "1001", wire_out_queued: true};
    };
    await context.saveOrder(false);
    assert.equal(prompts, 1);
    assert.equal(writes.length, 0);
    assert.equal(vm.runInContext("formItems.length", context), 1);
    assert.equal(vm.runInContext("cust.customer_id", context), 7);
    assert.equal(nodes.get("#f-recipient").value, "Test Recipient");
    assert.equal(vm.runInContext("savingOrder", context), false);
    allowed = true;
    await context.saveOrder(false);
    assert.equal(prompts, 2);
    assert.equal(writes.length, 1);
    assert.equal(writes[0].url, "/api/orders");
    assert.equal(writes[0].body.wire_out.routing, routing);
    assert.deepEqual(JSON.parse(JSON.stringify(writes[0].body.wire_house_confirmation)),
      {confirmed: true, account_name: "Wire Buyer", cents: 6634});
    assert.equal(writes[0].body.expected_payment_total, 0);
    assert.equal(vm.runInContext("formItems.length", context), 0);
  }
});

test("mileage lookup sends structured postal fields and retains the full printable address", async () => {
  const {context} = loadApp();
  const fields = {company:"Simmons Funeral Home",street:"20 Columbia Road",unit:"Room 4",
    city:"Example",state:"SC",postal:"29115",country:""};
  assert.equal(context.formattedRoutingAddress(fields), "20 Columbia Road\nExample, SC 29115");
  assert.equal(context.formattedIntakeAddress(fields), "Simmons Funeral Home\n20 Columbia Road\nRoom 4\nExample, SC 29115");
  const nodes = new Map();
  context.document.querySelector = selector => {
    if (!nodes.has(selector)) nodes.set(selector, {isConnected:true});
    return nodes.get(selector);
  };
  context.isLocalDelivery = () => true;
  context.completeDeliveryAddress = () => true;
  context.intakeAddressValues = () => fields;
  context.setOrderSaveDisabled = () => {};
  context.routeRequired = () => false;
  context.wireOutSuggestion = () => {};
  context.clearTimeout = () => {};
  let request;
  context.jpost = async (url, body) => {
    request = {url, body};
    return {one_way_miles:2.13,round_trip_miles:4.25,charge:null,requires_override:false,token:"fixture"};
  };
  await context.refreshDeliveryRoute();
  assert.equal(request.url,"/api/delivery/quote");
  assert.equal(request.body.address,context.formattedIntakeAddress(fields));
  assert.equal(request.body.address_fields,fields);
  assert.match(nodes.get("#delivery-route-output").textContent,/2.13 mi one way/);
});

function takeOrderPaymentFields() {
  const {context} = loadApp();
  const nodes = new Map(Object.entries({
    "#f-fulfillment": {value: "Taken"}, "#p-method": {value: ""}, "#p-amount": {value: ""}, "#p-waive-fee": {checked:false},
    "#p-waive-fee-field": {}, "#p-waive-fee-help": {},
    "#f-ddate": {value: "2026-11-20", validity: {valid: true}},
    "#f-suffix": {value: ""}, "#f-delivery": {value: "0"}, "#f-wireoutfee": {value: ""},
    "#f-tip": {value: ""}, "#checkout-blocker": {}, "#save-order": {}, "#save-email-receipt": {}, "#nc-name": {value: "Buyer"},
    "#f-sender": {value: "Buyer"}, "#f-sender-phone": {value: "8035550100"},
    "#f-sender-address-street": {value: "12 Buyer Lane"},
    ...Object.fromEntries(["company", "unit", "city", "state", "postal", "country"].map(key => ["#f-sender-address-" + key, {value: ""}])),
  }));
  context.document.querySelector = selector => nodes.get(selector) || null;
  context.document.getElementById = id => nodes.get("#" + id) || {value: ""};
  context.deliveryApproved = () => true;
  return {context, nodes};
}

test("Take Order credits the signed-in user unless a different employee is chosen on this ticket", async () => {
  const {context, nodes} = takeOrderPaymentFields();
  context.activeStaff = {staff_id: 102, name: "Riley & Co", admin: false};
  context.jget = async url => {
    assert.equal(url, "/api/order-taker");
    return {selected_id: 103, employees: [{id:103,name:"Casey <Design>"},{id:102,name:"Riley & Co"}]};
  };
  const options = await context.orderTakerOptions();
  assert.equal(options, '<option value="102" selected>Riley &amp; Co</option><option value="103">Casey &lt;Design&gt;</option>');
  assert.doesNotMatch(source, /jpost\("\/api\/order-taker"|id="intake-employee"[^>]*required/);
  nodes.set("#intake-employee", {value:"103"});
  assert.equal(context.orderTakerFields().employee_id, 103);
  context.jget = async () => { throw new Error("Unavailable"); };
  assert.equal(await context.orderTakerOptions(), '<option value="102" selected>Riley &amp; Co</option>');
  nodes.set("#p-method", {value:"cash", dataset:{}});
  nodes.get("#p-amount").value = "15";
  vm.runInContext(readFileSync(path.join(__dirname, "../app/static/wire-out.js"), "utf8"), context);
  for (const employee of [{value:"102"}, {value:""}, {value:"",disabled:true}, null]) {
    nodes.set("#intake-employee", employee);
    assert.equal("employee_id" in context.orderTakerFields(), false);
    assert.equal(context.checkoutRequirements().length, 0);
    context.setOrderSaveDisabled(false);
    assert.equal(nodes.get("#save-order").disabled, false);
  }
});

test("Take Order shows the card fee choice before pricing and keeps it through edits", async () => {
  const {context, nodes} = takeOrderPaymentFields();
  const method = nodes.get("#p-method"), waiver = nodes.get("#p-waive-fee");
  const field = nodes.get("#p-waive-fee-field"), help = nodes.get("#p-waive-fee-help");
  for (const id of ["#counter-total-label", "#counter-total", "#counter-mobile-label", "#counter-mobile-total",
    "#use-full-balance", "#p-amount-field", "#f-tax-exempt-id"]) nodes.set(id, {});
  nodes.set("#tax-preview", {isConnected:true});
  nodes.set("#counter-amounts", {replaceChildren(){}});
  nodes.set("#item-rows", {querySelectorAll:()=>[]});
  nodes.set("#f-tax-exempt", {dataset:{}});
  nodes.get("#p-amount").validity = {};
  let quote, enabled = true;
  context.clearTimeout = () => {};
  context.setTimeout = fn => { quote = fn; };
  context.jpost = async () => ({subtotal:30, grand_total:32.10, before_credit_fee:32.10, can_waive_card_fee:enabled});
  assert.match(source, /id="p-waive-fee"[^>]*> Do not charge credit card fee/);
  context.taxPreview();
  assert.equal(field.hidden, false);
  assert.equal(waiver.disabled, true);
  assert.match(help.textContent, /Select Credit/);
  for (const choice of ["credit_card", "credit_card_offline"]) {
    method.value = choice;
    context.taxPreview();
    assert.equal(field.hidden, false);
    assert.equal(waiver.disabled, false);
    waiver.checked = true;
    vm.runInContext('formItems.push({name:"Flowers",price:"30"})', context);
    context.taxPreview();
    assert.equal(waiver.checked, true);
    await quote();
    assert.equal(waiver.checked, true);
    assert.match(nodes.get("#tax-preview").textContent, /Card fee waived/);
    vm.runInContext('formItems.length = 0', context);
    method.value = "cash";
    context.taxPreview();
    assert.equal(field.hidden, true);
    assert.equal(waiver.checked, false);
  }
  enabled = false;
  method.value = "credit_card";
  waiver.checked = true;
  vm.runInContext('formItems.push({name:"Flowers",price:"30"})', context);
  context.taxPreview();
  await quote();
  assert.equal(field.hidden, false);
  assert.equal(waiver.disabled, true);
  assert.equal(waiver.checked, false);
  assert.match(help.textContent, /does not charge a credit card fee/);
  context.taxPreview();
  assert.equal(waiver.disabled, true);
  enabled = true;
  await quote();
  assert.equal(waiver.disabled, false);
  assert.equal(help.textContent, "");
});

test("checkout offers a blank amount for a positive balance and blocks zero for every payment type", () => {
  const {context, nodes} = takeOrderPaymentFields();
  context.setOrderSaveDisabled(false);
  assert.equal(nodes.get("#save-order").disabled, true);
  assert.equal(nodes.get("#save-email-receipt").disabled, true);
  assert.match(nodes.get("#checkout-blocker").textContent, /Select a payment type/);
  nodes.set("#save-print-receipt", {});
  vm.runInContext("orderQuote = {before_credit_fee:32.10}", context);
  for (const [method, cardMode] of [["cash", ""], ["check", ""], ["custom-voucher", "production"], ["credit_card", ""], ["credit_card", "production"], ["credit_card_offline", "production"]]) {
    nodes.set("#p-method", {value:method, dataset:{cardMode}});
    for (const amount of ["", "0", "-1", "15.00"]) {
      nodes.get("#p-amount").value = amount;
      context.setOrderSaveDisabled(false);
      for (const id of ["#save-order", "#save-email-receipt", "#save-print-receipt"]) {
        assert.equal(nodes.get(id).disabled, amount !== "" && !(Number(amount) > 0), method + " / " + amount);
      }
      if (amount === "0") assert.match(nodes.get("#checkout-blocker").textContent, /Use full balance/);
    }
  }
  nodes.get("#p-amount").value = "";
  nodes.set("#p-method", {value:"credit_card", dataset:{cardMode:"production"}});
  context.setOrderSaveDisabled(false);
  assert.equal(nodes.get("#save-order").disabled, false);
  nodes.get("#p-method").value = "cash";
  context.setOrderSaveDisabled(false);
  assert.equal(nodes.get("#save-order").disabled, false);
  assert.equal(nodes.get("#save-email-receipt").disabled, false);
  nodes.get("#f-ddate").value = "";
  context.setOrderSaveDisabled(false);
  assert.equal(nodes.get("#save-order").disabled, true);
  assert.match(nodes.get("#checkout-blocker").textContent, /fulfillment date/);
  nodes.get("#f-ddate").value = "2026-11-20";
  const inputs = context.orderPriceInputs();
  assert.equal(inputs.payment_method, "cash");
  assert.equal(inputs.payment, null);
  nodes.get("#p-method").value = "house_account";
  const house = context.orderPriceInputs();
  assert.equal(house.charge_to_house_account, true);
  assert.equal(house.payment_method, "house_account");
  assert.equal(house.payment, null);
  assert.match(source, /id="p-method"[^>]* required><option value="" selected disabled>Select payment type/);
});

test("Take Order confirms blank amounts, skips typed payments and preserves the selected method", async () => {
  for (const [choice, cardMode, amount, paid, due] of [
    ["cash", "", "", 32.10, "$0.00"],
    ["cash", "", "15.00", 15, "$17.10"],
    ["check", "", "", 32.10, "$0.00"],
    ["check", "", "15.00", 15, "$17.10"],
    ["credit_card", "production", "", 33.13, "$0.00"],
    ["credit_card", "production", "32.10", 33.13, "$0.00"],
    ["custom-voucher", "production", "", 32.10, "$0.00"],
    ["custom-voucher", "", "32.10", 32.10, "$0.00"],
    ["custom-voucher", "", "15.00", 15, "$17.10"],
    ["credit_card", "", "", 33.13, "$0.00"],
    ["credit_card_offline", "production", "", 33.13, "$0.00"],
    ["credit_card", "", "32.10", 33.13, "$0.00"],
    ["credit_card_offline", "production", "15.00", 15.48, "$17.10"],
  ]) {
    const {context} = loadApp(), nodes = new Map(), saves = [], prompts = [];
    const field = context.document.querySelector = selector => {
      if (!nodes.has(selector)) nodes.set(selector, {value:"", dataset:{}, validity:{valid:true},
        isConnected:selector === "#tax-preview", replaceChildren(){}, querySelectorAll:()=>[],
        classList:{add(){},remove(){}}});
      return nodes.get(selector);
    };
    let preview, approved = false, useBalance = false, focused = false;
    context.setTimeout = fn => { preview = fn; };
    context.clearTimeout = () => {};
    context.reviewCustomerUpdate = async () => ({});
    context.senderCustomerProfile = context.senderAddressValues = context.intakeSenderContact = () => ({});
    context.senderMatchController = () => null;
    context.setOrderSaveDisabled = context.toast = () => {};
    context.uniquePaymentKey = () => "terminal-test";
    context.confirm = message => {
      prompts.push(message);
      return message.startsWith("Use the full balance") ? useBalance : approved;
    };
    context.POSCardPointeProduction = {checkout:async (body, api, options) => {
      saves.push({url:options.submit, body});
      return {result:{ok:true, entity_id:1, increment_id:"1001"}};
    }};
    context.window = {POSCardPointeProduction:context.POSCardPointeProduction};
    field("#f-fulfillment").value = "Taken";
    field("#p-method").value = choice;
    field("#p-method").dataset.cardMode = cardMode;
    field("#p-amount").value = amount;
    field("#p-amount").focus = () => { focused = true; };
    vm.runInContext('formItems.push({name:"Flowers",price:"30"});', context);
    const card = choice.startsWith("credit_card");
    const integrated = choice === "credit_card" && cardMode === "production";
    const name = integrated ? "Credit (CardPointe)" : card ? "Credit (Offline / Terminal)"
      : choice === "cash" ? "Cash" : choice === "check" ? "Check" : "Gift voucher";
    if (choice === "cash") field("#p-cash").value = "40";
    if (choice === "check") field("#p-check-number").value = "001234";
    field("#p-method").selectedOptions = [{textContent:name}];
    const method = card ? "credit_card" : choice;
    const total = card ? (amount === "15.00" ? 32.58 : 33.13) : 32.10;
    context.jpost = async (url, body) => {
      if (url === "/api/orders/quote") return {subtotal:30, before_credit_fee:32.10,
        grand_total:body.payment ? total : 32.10, payment_total:body.payment ? paid : null,
        credit_card_fee:card && body.payment ? (paid === 33.13 ? 0.96 : 0.45) : 0};
      saves.push({url, body});
      return {ok:true, entity_id:1, increment_id:"1001"};
    };
    context.taxPreview();
    await preview();
    if (!amount) {
      assert.equal(field("#counter-total").textContent, "$32.10");
      await context.saveOrder(false);
      assert.equal(prompts.length, 1);
      assert.ok(prompts[0].includes("Use the full balance of $" + paid.toFixed(2)));
      assert.ok(prompts[0].includes(name));
      assert.ok(focused);
      assert.equal(field("#p-amount").value, "");
      assert.equal(saves.length, 0);
      useBalance = true;
    }
    if (card && !integrated) {
      await context.saveOrder(false);
      assert.ok(prompts.at(-1).includes("$" + paid.toFixed(2) + " was approved"));
      assert.equal(saves.length, 0);
      approved = true;
    }
    await context.saveOrder(false);
    assert.equal(prompts.filter(message => message.startsWith("Use the full balance")).length, amount ? 0 : 2);
    assert.equal(field("#p-amount").value, amount || "32.10");
    assert.equal(field("#counter-total").textContent, due, field("#tax-preview").textContent);
    assert.equal(field("#counter-mobile-total").textContent, due);
    assert.match(field("#counter-amounts").innerHTML, /Order total.*Payment applied/);
    assert.equal(saves.length, 1);
    const [{url, body}] = saves;
    assert.equal(url, integrated ? "/api/orders/cardpointe/production/submit" : "/api/orders");
    if (integrated) assert.match(field("#tax-preview").textContent, /Pay by card/);
    if (choice === "cash") assert.equal(body.cash_received, "40.00");
    if (choice === "check") assert.equal(body.check_number, "001234");
    assert.equal(body.payment.method, method);
    assert.equal(body.payment.amount, amount || "32.10");
    assert.equal(body.expected_total, total);
    assert.equal(body.expected_payment_total, paid);
    assert.equal(Boolean(body.external_card_confirmed), card && !integrated);
  }
});

test("a pending full balance request ignores repeated checkout clicks and discards a stale quote", async () => {
  const {context} = loadApp();
  const nodes = new Map(Object.entries({
    "#p-method":{value:"custom-voucher", dataset:{}, selectedOptions:[{textContent:"Voucher"}]},
    "#p-amount":{value:""}, "#save-order":{}, "#use-full-balance":{}, "#save-msg":{},
  }));
  context.document.querySelector = selector => nodes.get(selector);
  context.orderPriceInputs = () => ({payment_method:"custom-voucher"});
  context.setOrderSaveDisabled = () => {};
  const calls = [], prompts = [];
  let resolveQuote;
  context.jpost = (url, body) => {
    calls.push(url);
    return new Promise(resolve => { resolveQuote = resolve; });
  };
  context.confirm = message => { prompts.push(message); return false; };
  vm.runInContext("orderQuote = {before_credit_fee:25}", context);
  const pending = context.saveOrder(true);
  await context.saveOrder(false);
  vm.runInContext("orderQuote = {before_credit_fee:35}", context);
  resolveQuote({before_credit_fee:25, grand_total:25, payment_total:25});
  await pending;
  assert.deepEqual(calls, ["/api/orders/quote"]);
  assert.deepEqual(prompts, []);
  assert.equal(nodes.get("#p-amount").value, "");
  assert.equal(vm.runInContext("savingOrder", context), false);
  assert.equal(vm.runInContext("orderQuote.before_credit_fee", context), 35);
});

test("Checkout settings include a single POS wire fee and keep website fees separate", async () => {
  const {context, view} = loadApp();
  context.jget = async () => [
    {key: "tax_rate", label: "Shop sales tax rate (%)", kind: "percent", value: "7"},
    {key: "credit_card_fee_rate", label: "Credit-card fee (%)", kind: "percent", value: "3"},
    {key: "wire_service_fee", label: "Wire service fee ($)", kind: "money", value: "8.50"},
    {key: "storefront_wire_service_fee", label: "Website fee", kind: "money", value: "15.00"},
  ];
  context.pageHeading = title => `<h1>${title}</h1>`;
  await context.show("settings");
  const checkout = view.innerHTML.split('id="settings-checkout"')[1].split("</section>")[0];
  assert.match(checkout, /data-key="tax_rate"/);
  assert.match(checkout, /data-key="credit_card_fee_rate"/);
  assert.match(checkout, /type="number" min="0" step="0.01" data-key="wire_service_fee" data-kind="money" value="8.50"/);
  assert.doesNotMatch(checkout, /storefront_wire_service_fee/);
  assert.equal(view.innerHTML.split('data-key="wire_service_fee"').length, 2);
  assert.match(source, /id="f-delivery"[^>]*><\/label>\s*<label id="intake-wire-charge" class="intake-wide"/);
});

test("Wire-Out delivery and service fees are editable and FSN total includes product delivery and tax", () => {
  const {context} = loadApp();
  const nodes = new Map(Object.entries({
    "#f-fulfillment": {value: "Wire Out"}, "#p-method": {value: "cash"}, "#p-amount": {value: ""},
    "#f-suffix": {value: "Wire Out"}, "#f-delivery": {value: "15", readOnly: true},
    "#f-wireoutfee": {value: ""}, "#f-tip": {value: "2"}, "#intake-wire-charge": {},
    "#intake-delivery-charge": {classList: {toggle() {}}}, "#delivery-charge-label": {}, "#wire-charge-help": {},
  }));
  context.document.querySelector = selector => nodes.get(selector) || null;
  vm.runInContext('shopSettings = {wire_service_fee: "8.50", storefront_wire_service_fee: "15.00"}', context);
  context.syncFulfillmentCharges("Wire Out");
  assert.equal(context.orderPriceInputs().wire_out_fee, "8.50");
  nodes.get("#f-wireoutfee").value = "9";
  context.syncFulfillmentCharges("Wire Out");
  assert.equal(nodes.get("#intake-delivery-charge").hidden, false);
  assert.equal(nodes.get("#intake-wire-charge").hidden, false);
  assert.equal(nodes.get("#f-delivery").readOnly, false);
  assert.match(nodes.get("#delivery-charge-label").textContent, /Wire-Out/);
  vm.runInContext('orderQuote = {subtotal: 56, discount: 6, tax: 4.13}', context);
  assert.equal(context.wireOutRelayAmount(), 69.13);
  assert.equal(context.orderPriceInputs().wire_out_fee, "9");
  nodes.get("#f-fulfillment").value = "Pickup";
  context.syncFulfillmentCharges("Pickup");
  assert.equal(nodes.get("#f-delivery").value, "0");
  assert.equal(context.orderPriceInputs().wire_out_fee, "0");
  assert.equal(nodes.get("#intake-wire-charge").hidden, true);
  nodes.get("#f-fulfillment").value = "Wire Out";
  context.syncFulfillmentCharges("Wire Out");
  assert.equal(context.orderPriceInputs().wire_out_fee, "9");
  nodes.get("#f-wireoutfee").value = "0";
  context.syncFulfillmentCharges("Wire Out");
  assert.equal(context.orderPriceInputs().wire_out_fee, "0");
});

test("ticket payment correction requires an explicit type and reason and refreshes after saving", async () => {
  const {context} = loadApp();
  let closeHandler, posted, refreshed = false;
  const status = {}, close = {}, help = {}, picker = {value: "", focus() {}, addEventListener() {}}, reason = {value: ""};
  const checkNumber = {value: "", closest: () => ({hidden:true})};
  const markPaid = {checked: false, addEventListener() {}};
  const form = {elements: {method: picker, reason, check_number: checkNumber, mark_paid: markPaid}, reportValidity: () => Boolean(picker.value && reason.value.trim()),
    querySelector: () => status, querySelectorAll: () => [picker, reason, close]};
  const dialog = {isConnected: false, setAttribute() {}, showModal() {}, querySelectorAll: () => [],
    querySelector(selector) { return selector === "form" ? form : selector === "[data-close]" ? close : selector === "[data-house-help]" ? help : status; },
    addEventListener(name, callback) { if (name === "close") closeHandler = callback; },
    close() { closeHandler(); }, remove() { this.isConnected = false; }};
  context.document.createElement = () => dialog;
  context.document.getElementById = () => null;
  context.document.body = {append() { dialog.isConnected = true; }};
  context.jget = async () => ({method: "recorded", digest: "current-ticket", has_payment: true,
    types: {rows: [{code: "cash", name: "Cash"}, {code: "check", name: "Check"}]}});
  context.jpost = async (url, body) => { posted = {url, body}; return {ok: true}; };
  context.toast = () => {};
  await context.openPaymentTypeCorrection(72, async () => { refreshed = true; });
  assert.equal(picker.value, "");
  await form.onsubmit({preventDefault() {}});
  assert.equal(posted, undefined);
  picker.value = "house_account";
  markPaid.checked = true;
  picker.onchange();
  assert.equal(markPaid.checked, false);
  picker.value = "check";
  checkNumber.value = "000091";
  markPaid.checked = true;
  reason.value = "Corrected register entry";
  await form.onsubmit({preventDefault() {}});
  assert.equal(posted.url, "/api/order/72/payment-type");
  assert.equal(posted.body.method, "check");
  assert.equal(posted.body.check_number, "000091");
  assert.equal(posted.body.digest, "current-ticket");
  assert.equal(posted.body.reason, reason.value);
  assert.equal(posted.body.mark_paid, true);
  assert.equal("amount" in posted.body, false);
  assert.equal(dialog.isConnected, false);
  assert.equal(refreshed, true);
});

test("single email review sends only to the last previewed recipient", async () => {
  const {context} = loadApp();
  const fields = new Map();
  const dialog = {
    open: false,
    showModal() { this.open = true; },
    addEventListener() {},
    querySelector(selector) {
      if (!fields.has(selector)) fields.set(selector, {validity: {valid: true}, replaceChildren() {}});
      return fields.get(selector);
    },
  };
  const requests = [];
  let refresh;
  context.clearTimeout = () => {};
  context.setTimeout = callback => { refresh = callback; };
  context.uniquePaymentKey = () => "fixture";
  context.jpost = async (path, body) => {
    requests.push({path, body});
    if (path.endsWith("/send")) return {sent: ["customer:1"], skipped: [], failed: [], uncertain: [], not_attempted: []};
    const email = body.recipient_email || "customer@example.test";
    return {rows: [{account_key: "customer:1", name: "Customer", email, account_email: "customer@example.test",
      recipient_editable: true, open_balance: 10}], digest: email};
  };
  await context.bindStatementReview(dialog)("Account statement", {account_keys: ["customer:1"]});
  const address = dialog.querySelector("#statement-email-address");
  const send = dialog.querySelector("#statement-email-send");
  assert.equal(address.value, "customer@example.test");
  assert.equal(dialog.querySelector("#statement-email-recipient").hidden, false);
  address.value = "billing@example.test";
  address.oninput();
  assert.equal(send.disabled, true);
  assert.equal(send.onclick, null);
  await refresh();
  assert.equal(send.disabled, false);
  await send.onclick();
  assert.equal(requests.length, 3);
  assert.equal(requests[2].body.recipient_email, "billing@example.test");
  assert.equal(requests[2].body.digest, "billing@example.test");
  assert.equal(address.disabled, true);
});

test("statement queue progress updates without another preview or send", async () => {
  const {context} = loadApp();
  const fields = new Map(), requests = [];
  const dialog = {
    open: false,
    showModal() { this.open = true; },
    addEventListener() {},
    querySelector(selector) {
      if (!fields.has(selector)) fields.set(selector, {validity: {valid: true}, replaceChildren() {}});
      return fields.get(selector);
    },
  };
  let poll, statusChecks = 0;
  context.setTimeout = handler => { poll = handler; };
  context.uniquePaymentKey = () => "fixture";
  context.jget = async (path) => {
    assert.equal(path, "/api/email/batches/fixture");
    statusChecks++;
    return {sent: ["customer:1", "customer:2", "customer:3"], queued: [], not_attempted: [],
      uncertain: ["customer:4"], failed: [], skipped: []};
  };
  context.jpost = async (path, body) => {
    requests.push({path, body});
    if (path.endsWith("/send")) return {sent: ["customer:1"], queued: ["customer:2", "customer:3"], not_attempted: [],
      uncertain: ["customer:4"], failed: [], skipped: [], issue: "The SMTP relay requested a pause."};
    const keys = body.account_keys || ["customer:1", "customer:2", "customer:3", "customer:4"];
    return {rows: keys.map(key => ({account_key: key, email: "customer@example.test"})), digest: "reviewed"};
  };
  await context.bindStatementReview(dialog)("All open accounts", {all_open: true, include_unpaid_invoices: true});
  const send = dialog.querySelector("#statement-email-send");
  await send.onclick();
  assert.equal(send.textContent, "Sending automatically");
  assert.equal(send.disabled, true);
  assert.match(dialog.querySelector("#statement-email-status").textContent, /2 queued/);
  await poll();
  assert.equal(send.textContent, "Batch complete");
  assert.equal(statusChecks, 1);
  assert.equal(requests.length, 2);
});

test("a missing delivery history script only affects Delivery Log", async () => {
  const {context, view} = loadApp();

  await context.show("today");
  assert.equal(view.innerHTML, "Today dashboard");

  await context.show("delivery-history");
  assert.match(view.innerHTML, /role="alert".*Delivery Log could not load/);
  assert.match(view.innerHTML, /data-tab="delivery-history">Retry/);

  await context.show("new");
  assert.equal(view.innerHTML, "Take Order");

  context.renderDeliveryHistory = async () => { view.innerHTML = "Delivery Log"; };
  await context.show("delivery-history");
  assert.equal(view.innerHTML, "Delivery Log");
});

test("workspace navigation handles synchronous and asynchronous renderer errors", async () => {
  const {context, view} = loadApp();

  context.renderOrders = () => { throw new Error("Orders unavailable"); };
  await context.show("orders");
  assert.match(view.innerHTML, /role="alert".*Orders unavailable/);

  context.renderOrders = async () => { throw new Error("Orders request failed"); };
  await context.show("orders");
  assert.match(view.innerHTML, /role="alert".*Orders request failed/);

  await context.show("today");
  assert.equal(view.innerHTML, "Today dashboard");
});

test("Shop settings own order sounds and saving an FSN connection cannot overwrite them", async () => {
  const {context, view, fsnControls} = loadApp();
  const requests = [];
  context.jget = async url => {
    requests.push(url);
    if (url === "/api/settings/fsn") return {enabled:true, configured:true, environment:"development"};
    return [
      {key:"fsn_alert_enabled",kind:"bool",label:"Enable order sounds for all users",value:"1"},
      {key:"order_alert_web",kind:"bool",label:"Website orders",value:"1"},
      {key:"order_alert_wire",kind:"bool",label:"Wire service orders",value:"0"},
      {key:"fsn_alert_sound",value:"urgent",options:[["urgent","Urgent"],["silent","Silent"]]},
      {key:"fsn_alert_volume",value:"loud",percent:55},
    ];
  };
  context.pageHeading = title => `<h1>${title}</h1>`;
  let saved;
  context.jpost = async (url, body) => { saved = {url, body}; return {ok:true}; };

  await context.show("settings");
  assert.deepEqual(requests, ["/api/settings"]);
  assert.match(view.innerHTML, /data-settings-tab="notifications"[^>]*>Notifications</);
  assert.match(view.innerHTML, /<option value="urgent" selected>Urgent/);
  assert.match(view.innerHTML, /id="notification-volume"[^>]*value="55"/);
  for (const key of ["fsn_alert_enabled","fsn_alert_sound","fsn_alert_volume","order_alert_web","order_alert_wire"]) {
    assert.equal(view.innerHTML.split('data-key="' + key + '"').length, 2);
  }
  assert.doesNotMatch(view.innerHTML, /id="fsn-settings"/);

  await context.show("wire-services");
  assert.match(view.innerHTML, /<h1>Wire Service settings<\/h1>/);
  assert.match(view.innerHTML, /<summary>FSN<\/summary>\s*<form id="fsn-settings">/);
  assert.doesNotMatch(view.innerHTML, /fsn-alert-enabled|fsn-sound|fsn-volume|notification-preview/);
  assert.match(view.innerHTML, /id="fsn-notifications-link"/);
  const testButton = fsnControls.get("#fsn-test");
  const environment = fsnControls.get("#fsn-environment");
  assert.equal(testButton.disabled, false);
  assert.equal(fsnControls.get("#fsn-get-token").disabled, false);
  assert.equal(fsnControls.get("#fsn-check-inbox").disabled, false);
  await fsnControls.get("#fsn-settings").onsubmit({preventDefault() {}});
  assert.equal(saved.url, "/api/settings");
  assert.deepEqual({...saved.body}, {fsn_enabled:"1", fsn_environment:"development", fsn_live_wire_out:false});
  environment.value = "production";
  environment.onchange();
  assert.equal(testButton.disabled, true);
  assert.equal(fsnControls.get("#fsn-get-token").disabled, true);
  assert.equal(fsnControls.get("#fsn-check-inbox").disabled, true);
  context.show = tab => assert.equal(tab, "settings");
  await fsnControls.get("#fsn-notifications-link").onclick();
  assert.equal(vm.runInContext("settingsPanel", context), "notifications");
});

test("wire alerts arm on ordinary interaction and follow shared enable, sound and volume changes", async () => {
  const handlers = new Map(), frequencies = [], peaks = [];
  const provider = {}, menu = {querySelector: () => provider};
  const nodes = new Map([["#nav-wire-services",menu], ["#fsn-order-alert",{}], ["#fsn-order-alert-message",{}],
    ["#fsn-enable-sound",{}], ["#fsn-acknowledge",{}]]);
  let audioCount = 0;
  const context = vm.createContext({
    $: selector => nodes.get(selector), $$: () => [nodes.get("#fsn-enable-sound")],
    mayOpen: () => true, setInterval() {}, document: {addEventListener: (name, handler) => handlers.set(name,handler)},
    AudioContext: class {
      state = "suspended"; currentTime = 0;
      constructor() {audioCount++;}
      async resume() {this.state="running";}
      createOscillator() {return {frequency:{},connect: node => node, start() {frequencies.push(this.frequency.value);},stop() {}};}
      createGain() {return {connect() {},gain:{setValueAtTime() {},exponentialRampToValueAtTime(value) {if(value>.001)peaks.push(value);}}};}
    },
  });
  vm.runInContext(wireSource,context,{filename:"fsn-orders.js"});
  context.pollFsnAlerts = async () => {};
  const pending = {enabled:true,environment:"production",alert_enabled:true,alert_sound:"urgent",alert_volume:"loud",
    alerts:[{order_id:"123",revision:1}]};
  context.displayFsnAlerts(pending);
  for(const id of ["#order-alert","#order-alert-sound","#order-audio-options","#order-alert-test","#web-ack"])nodes.set(id,{});
  context.window={addEventListener(){}};
  vm.runInContext("orderNotifications.start(1,1,()=>new Promise(()=>{}),()=>{})",context);
  assert.equal(audioCount,0);
  context.displayFsnAlerts({...pending,alert_enabled:false});
  handlers.get("pointerdown")();
  assert.equal(audioCount,0);
  context.displayFsnAlerts(pending);
  handlers.get("pointerdown")();
  await Promise.resolve();
  context.playFsnAlert();
  assert.deepEqual(frequencies,[880,1047,880]);
  context.displayFsnAlerts({...pending,alert_enabled:false});
  context.playFsnAlert();
  assert.equal(frequencies.length,3);
  assert.equal(nodes.get("#fsn-order-alert").hidden,false);
  assert.equal(nodes.get("#fsn-enable-sound").hidden,true);
  context.displayFsnAlerts({...pending,alert_sound:"bell",alert_volume:"standard"});
  assert.deepEqual(frequencies.slice(3),[784,523]);
  assert.deepEqual(peaks.slice(-2),[.11,.11]);
  context.displayFsnAlerts({...pending,alert_sound:"silent"});
  context.playFsnAlert();
  assert.equal(frequencies.length,5);
  handlers.get("keydown")();
  assert.equal(audioCount,1);
});

test("FSN loud and maximum alerts increase gain and busy-shop alarms last longer", async () => {
  const peaks = [], frequencies = [], stops = [], shapes = [];
  const context = vm.createContext({
    $: () => ({}), $$: () => [],
    AudioContext: class {
      currentTime = 0;
      state = "running";
      async resume() {}
      createOscillator() {
        const oscillator = {frequency: {}, connect: node => node, start() { frequencies.push(this.frequency.value); shapes.push(this.type); }, stop(time) { stops.push(time); }};
        return oscillator;
      }
      createGain() {
        return {connect() {}, gain: {setValueAtTime() {}, exponentialRampToValueAtTime(value) {
          if (value > .001) peaks.push(value);
        }}};
      }
    }
  });
  vm.runInContext(wireSource, context, {filename: "fsn-orders.js"});
  await context.previewFsnSound("bell", "standard");
  await context.previewFsnSound("bell", "loud");
  await context.previewFsnSound("silent", "loud");
  assert.deepEqual(frequencies, [784, 523, 784, 523]);
  assert.deepEqual(peaks, [.11, .11, .44, .44]);
  await context.previewFsnSound("shop-alarm", "maximum");
  assert.equal(peaks.filter(value => value === .8).length, 6);
  assert.deepEqual(shapes.slice(-6), Array(6).fill("square"));
  assert.ok(stops.at(-1) > 3);
  assert.ok(Math.max(...peaks) < 1);
});

test("sidebar keeps Wire Services inside collapsible Settings and Administration last", () => {
  const settings = shell.match(/<details id="nav-settings"[\s\S]*?<\/details>\s*<\/details>/)[0];
  assert.match(settings, /<details id="nav-wire-services"/);
  for (const tab of ["fsn-orders", "wire-services", "wire-ledger", "settings", "branch-settings"]) {
    assert.ok(settings.includes('data-tab="' + tab + '"'));
    assert.equal(shell.match(new RegExp('data-tab="' + tab + '"', "g")).length, tab === "fsn-orders" ? 2 : 1);
  }
  const admin = shell.indexOf('id="nav-admin"');
  assert.ok(admin > shell.indexOf('data-tab="profile"'));
  assert.match(shell.slice(admin), /<\/div>\s*<\/div>\s*<\/nav>/);
});

test("the Wire Services menu tracks enabled providers", () => {
  assert.match(shell, /id="nav-wire-services"[^>]*hidden>[\s\S]*?Wire Services[\s\S]*?data-wire-provider="fsn"[^>]*>Flower Shop Network/);
  const provider = {};
  const menu = {open: true, querySelector: selector => selector.includes(":not") && provider.hidden ? null : provider};
  const nodes = {"#nav-wire-services": menu, "#fsn-order-alert": {}, "#fsn-order-alert-message": {}};
  const context = vm.createContext({$: selector => nodes[selector], $$: () => []});
  vm.runInContext(wireSource, context, {filename: "fsn-orders.js"});
  context.displayFsnAlerts({enabled: true, environment: "production", alerts: [], alert_sound: "bell"});
  assert.equal(provider.hidden, false);
  assert.equal(menu.hidden, false);
  context.displayFsnAlerts({enabled: false, environment: "production", alerts: []});
  assert.equal(menu.hidden, true);
  assert.equal(menu.open, false);
});

test("payment review selects matching copies and confirms the full date range", async () => {
  const {context} = loadApp();
  const reason = {value: "", focus() {}};
  const form = {elements: {reason}};
  const confirmation = {}, status = {}, save = {}, cancel = {}, refresh = {};
  const controls = {"form": form, "[data-review-confirmation]": confirmation, "[role=status]": status,
    "[type=submit]": save, "[data-review-close]": cancel, "[data-review-refresh]": refresh};
  const dialog = {
    querySelector: selector => controls[selector],
    addEventListener() {},
    showModal() { this.open = true; },
    close() { this.open = false; },
  };
  const page = {}, resolveSelected = {}, resolveAll = {};
  const first = {dataset: {paymentReviewKey: "same"}};
  const duplicate = {dataset: {paymentReviewKey: "same"}};
  const other = {dataset: {paymentReviewKey: "other"}};
  const elements = {"#resolve-payment-reviews": dialog, "#review-select-page": page,
    "#resolve-selected-reviews": resolveSelected, "#resolve-all-reviews": resolveAll};
  const target = {isConnected: true, querySelector: selector => elements[selector],
    querySelectorAll: () => [first, duplicate, other]};
  const range = {from: "2024-03-01", to: "2024-03-31"};
  const rows = [{review_key: "same", review_row_count: 2}, {review_key: "same", review_row_count: 2},
    {review_key: "other", review_row_count: 1}];
  let post;
  context.jpost = async (path, body) => { post = {path, body}; return {resolved: 10}; };
  context.toast = () => {};
  context.renderReports = async () => {};
  context.bindPaymentReview(target, {rows, total: 10, review_digest: "preview-digest"}, range);

  first.checked = true;
  first.onchange();
  assert.equal(duplicate.checked, true);
  assert.equal(page.indeterminate, true);
  assert.equal(resolveSelected.textContent, "Resolve selected (2)");
  resolveSelected.onclick();
  assert.match(confirmation.textContent, /2 selected flags/);
  cancel.onclick();

  resolveAll.onclick();
  assert.match(confirmation.textContent, /all 10 pending flags/);
  reason.value = "Reviewed the source export.";
  await form.onsubmit({preventDefault() {}});
  assert.equal(dialog.open, false);
  assert.deepEqual(JSON.parse(JSON.stringify(post)), {
    path: "/api/reports/flagged-for-review/resolve",
    body: {...range, review_digest: "preview-digest", reason: "Reviewed the source export."},
  });
});

test("SMTP presets apply connection defaults and retain custom ports", () => {
  const {context} = loadApp();
  const provider = {}, help = {};
  const host = {value: "smtp.gmail.com"}, port = {value: "587"}, security = {value: "starttls"};
  const controls = {"#smtp-provider": provider, "#smtp-provider-help": help,
    '[data-key="smtp_host"]': host, '[data-key="smtp_port"]': port, '[data-key="smtp_security"]': security};
  const presets = {
    gmail: {host: "smtp.gmail.com", security: "starttls", help: "Use a Google app password."},
    aol: {host: "smtp.aol.com", security: "tls", help: "Use an AOL app password."},
  };
  context.bindSmtpPresets({querySelector: selector => controls[selector]}, presets, {tls: "465", starttls: "587"});
  assert.equal(provider.value, "gmail");
  provider.value = "aol";
  provider.onchange();
  assert.deepEqual([host.value, port.value, security.value, help.textContent],
    ["smtp.aol.com", "465", "tls", "Use an AOL app password."]);
  security.value = "starttls";
  security.onchange();
  assert.equal(port.value, "587");
  port.value = "2525";
  security.value = "tls";
  security.onchange();
  assert.equal(port.value, "2525");
  host.value = "relay.example.test";
  host.oninput();
  assert.equal(provider.value, "");
});


test("browser ticket confirmation can be disabled there and restored from a preview", async () => {
  const ticketScript = readFileSync(path.join(__dirname, "../app/static/order-ticket.js"), "utf8");
  const storage = new Map();
  const recorded = [];
  function preview(eid) {
    const elements = new Map();
    const events = new Map();
    const dialog = {
      dataset: {order: eid}, open: false, addEventListener() {},
      showModal() { this.open = true; },
      close() { this.open = false; },
    };
    elements.set("ticket-print-confirmation", dialog);
    const get = id => {
      if (!elements.has(id)) elements.set(id, {hidden: true, textContent: ""});
      return elements.get(id);
    };
    const context = vm.createContext({
      document: {
        getElementById: get, querySelector: () => null, querySelectorAll: () => [],
        body: {classList: {remove() {}, toggle() {}}},
      },
      window: {addEventListener(event, listener) {
        const listeners = events.get(event) || [];
        listeners.push(listener);
        events.set(event, listeners);
      }},
      localStorage: {
        getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value),
        removeItem: key => storage.delete(key),
      },
      fetch: async (url, options) => {
        assert.equal(url, "/api/order/" + eid + "/ticket-printed");
        assert.equal(options.method, "POST");
        assert.equal(JSON.parse(options.body).printed, true);
        recorded.push(eid);
        return {ok: true, json: async () => ({ticket_is_printed: true})};
      },
    });
    vm.runInContext(ticketScript, context, {filename: "order-ticket.js"});
    return {dialog, get, afterPrint: () => Promise.all(events.get("afterprint").map(handler => handler()))};
  }
  const first = preview("101");
  assert.deepEqual(recorded, []);
  await first.afterPrint();
  assert.equal(first.dialog.open, true);
  assert.deepEqual(recorded, []);
  first.get("skip-ticket-print-confirmation").checked = true;
  await first.get("confirm-ticket-printed").onclick();
  assert.equal(first.dialog.open, false);
  assert.deepEqual(recorded, ["101"]);

  const second = preview("102");
  await second.afterPrint();
  assert.equal(second.dialog.open, false);
  assert.deepEqual(recorded, ["101", "102"]);
  const restore = second.get("restore-ticket-print-confirmation");
  assert.equal(restore.hidden, false);
  restore.onclick();
  assert.equal(restore.hidden, true);

  const third = preview("103");
  await third.afterPrint();
  assert.equal(third.dialog.open, true);
  third.get("leave-ticket-unprinted").onclick();
  assert.equal(third.dialog.open, false);
  assert.deepEqual(recorded, ["101", "102"]);
});


test("driver adds a pending paper ticket from a custom list and completes it on the master list", async () => {
  const nodes = new Map(), calls = [], date = "2026-11-18", id = "d".repeat(32);
  let rows = [], prompts = 0;
  function element() {
    const events = {};
    return {value: "", children: [], classList: {toggle() {}}, hidden: false,
      getContext: () => ({fillRect() {}}), reset() {}, setAttribute(name, value) { this[name] = value; },
      addEventListener(name, fn) { events[name] = fn; },
      replaceChildren(...items) { this.children = items; },
      append(...items) { this.children.push(...items); }, prepend(child) { this.children.unshift(child); },
      showModal() { this.open = true; }, close() { this.open = false; events.close?.(); }};
  }
  function get(name) {
    if (!nodes.has(name)) nodes.set(name, element());
    return nodes.get(name);
  }
  const context = vm.createContext({
    document: {getElementById: get, addEventListener() {}, createElement: element},
    window: {confirm() { prompts++; return true; }, addEventListener() {}, matchMedia: () => ({}),
      sessionStorage: {getItem: () => "paused"}},
    navigator: {}, setInterval() {}, Option: function(label, value) { this.value = String(value); },
    deliveryRequestKey: () => id,
    bindDeliveryPhoto: () => ({reset() {}, payload: async () => "photo-at-door"}),
    fetch: async (url, options) => {
      if (options.body) {
        const data = JSON.parse(options.body);
        calls.push({url, data});
        if (url.endsWith("/paper-stops")) rows = [{paper_stop_id:id, delivery_date:date, outcome:"pending",
          recipient:data.destination, ticket_reference:data.ticket_reference}];
        else rows = [{paper_id:7, outcome:"delivered", has_photo:true}];
      }
      return {ok:true, json:async () => ({today:date, date, rows, locations:[{id:1,name:"Main"}],
        lists:[{id:2,name:"South"}]})};
    },
  });
  vm.runInContext(readFileSync(path.join(__dirname, "../app/static/delivery-log/delivery.js"), "utf8"), context);
  const refresh = () => new Promise(resolve => setImmediate(resolve));
  await refresh();
  get("driver-list").value = "2";
  get("log-paper").onclick();
  assert.equal(get("proof-title").textContent, "Add a Paper Ticket Delivery");
  for (const field of ["proof-location","proof-details","proof-photo-fields","signature-box"])
    assert.equal(get(field).hidden, true);
  get("paper-destination").value = "Taylor";
  get("paper-reference").value = "PT-42";
  get("paper-location").value = "1";
  await get("complete").onsubmit({preventDefault() {}});
  await refresh();
  assert.equal(prompts, 0);
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, "/delivery-log/api/paper-stops");
  assert.equal(calls[0].data.date, date);
  assert.equal("photo" in calls[0].data, false);
  assert.equal(get("driver-list").value, "");
  const card = get("pending-stops").children[0];
  assert.match(card.children[0].textContent, /Paper ticket PT-42/);
  const complete = card.children.at(-1).children[0];
  assert.equal(complete.textContent, "Mark delivered");
  complete.onclick();
  assert.equal(get("paper-fields").hidden, true);
  for (const field of ["proof-location","proof-details","proof-photo-fields","signature-box"])
    assert.equal(get(field).hidden, false);
  await get("complete").onsubmit({preventDefault() {}});
  await refresh();
  assert.equal(prompts, 1);
  assert.equal(calls[1].url, "/delivery-log/api/paper-stops/" + id + "/delivered");
  assert.equal(calls[1].data.photo, "photo-at-door");
  assert.equal(calls[1].data.signature, null);
  assert.equal(get("delivered-title").textContent, "Delivered (1)");
  assert.equal(get("delivered-group").open, true);
  const viewPhoto = get("delivered-stops").children[0].children.at(-1).children[0];
  assert.equal(viewPhoto.textContent, "View photo");
  assert.equal(viewPhoto["aria-haspopup"], "dialog");
});

test("driver proof prompts on missing GPS and only omits it after confirmation", async () => {
  const driverSource = readFileSync(path.join(__dirname, "../app/static/delivery-log/delivery.js"), "utf8")
    .replace(/\nrefreshStops\(\);\s*$/, "\n");
  const nodes = new Map(), requests = [];
  let permission = false, proceed = false, prompts = 0, rejectPosition = false;
  function element() {
    const events = {};
    return {value: "", hidden: false, disabled: false, open: false, files: [], classList: {toggle() {}},
      children: [], append(...items) { this.children.push(...items); }, prepend(child) { this.children.unshift(child); },
      addEventListener(name, handler) { events[name] = handler; },
      getContext: () => ({fillRect() {}}), querySelector: () => element(),
      reset() {}, replaceChildren() {}, removeAttribute() {},
      showModal() { this.open = true; },
      close() { this.open = false; events.close?.(); }};
  }
  function get(id) {
    if (!nodes.has(id)) nodes.set(id, element());
    return nodes.get(id);
  }
  const context = vm.createContext({
    document: {hidden: false, getElementById: get, addEventListener() {}, createElement: element},
    window: {confirm() { prompts++; return proceed; }, isSecureContext: true, addEventListener() {}, matchMedia: () => ({matches: false})},
    navigator: {geolocation: {
      watchPosition: () => 1, clearWatch() {},
      getCurrentPosition(resolve, reject, options) {
        assert.equal(options.maximumAge, 0);
        if (!permission) reject({code: 1});
        else resolve({timestamp: Date.now(), coords: {latitude: 33.49, longitude: -80.86, accuracy: 25}});
      },
    }},
    setInterval: () => 1, clearInterval() {},
    URL: {revokeObjectURL() {}},
    fetch: async (url, options = {}) => {
      const body = options.body ? JSON.parse(options.body) : null;
      requests.push({url, body});
      let result = {ok: true};
      if (url.endsWith("/location") && body.action === "start") result.share_key = "fixture-location-share";
      if (url.includes("/stops/42/delivered") && !body.without_location) {
        assert.equal(body.location_share_key, "fixture-location-share");
        if (rejectPosition) return {ok: false, status: 409, json: async () => ({location_required: true})};
      }
      if (url.includes("/api/stops") && !options.method) {
        result = {name: "Driver", today: "2026-11-18", date: "2026-11-18", rows: [], locations: []};
      }
      return {ok: true, json: async () => result};
    },
  });
  vm.runInContext(readFileSync(path.join(__dirname, "../app/static/delivery-log/photo.js"), "utf8"), context);
  vm.runInContext(driverSource, context, {filename: "delivery.js"});
  const call = context.stopCard({recipient_phone: "+1 (803) 555-0103 ext. 42"}).children.find(el => el.href);
  assert.equal(call.textContent, "Call +1 (803) 555-0103 ext. 42");
  assert.equal(call.href, "tel:+18035550103;ext=42");
  assert.equal(context.stopCard({sender_phone: "8035550101"}).children.some(el => el.href), false);
  context.openProof({entity_id: 42, delivery_date: "2026-11-18", recipient: "Recipient"});
  assert.equal(get("save-proof").disabled, false);
  await get("proof-enable-location").onclick();
  assert.equal(get("save-proof").disabled, false);
  assert.match(get("proof-location-status").textContent, /Allow location access/);

  permission = true;
  await get("proof-enable-location").onclick();
  assert.equal(get("save-proof").disabled, false);
  assert.equal(get("proof-enable-location").hidden, true);
  get("gallery-photo").files = [new Blob(["not a photo"])];
  await get("gallery-photo").onchange();
  await get("proof-enable-location").onclick();
  assert.equal(get("save-proof").disabled, true);
  await get("complete").onsubmit({preventDefault() {}});
  assert.equal(requests.some(item => item.url.endsWith("/delivered")), false);
  get("remove-photo").onclick();
  assert.equal(get("save-proof").disabled, false);
  permission = false;
  await get("complete").onsubmit({preventDefault() {}});
  assert.equal(get("save-proof").disabled, false);
  assert.equal(requests.some(item => item.url.endsWith("/delivered")), false);

  assert.equal(prompts, 1);
  assert.equal(get("proof").open, true);
  proceed = true;
  get("proof-note").value = "Desk";
  await get("complete").onsubmit({preventDefault() {}});
  const fallback = requests.find(item => item.url.endsWith("/delivered")).body;
  assert.equal(fallback.without_location, true);
  assert.equal(fallback.note, "Desk");
  assert.equal("location_share_key" in fallback, false);
  assert.equal(prompts, 2);

  permission = true;
  context.openProof({entity_id: 42, delivery_date: "2026-11-18"});
  await get("proof-enable-location").onclick();
  await get("complete").onsubmit({preventDefault() {}});
  assert.equal(requests.filter(item => item.url.endsWith("/delivered")).length, 2);
  assert.equal(prompts, 2);
  rejectPosition = true;
  context.openProof({entity_id: 42, delivery_date: "2026-11-18"});
  await get("proof-enable-location").onclick();
  await get("complete").onsubmit({preventDefault() {}});
  assert.equal(prompts, 3);
  const retry = requests.filter(item => item.url.endsWith("/delivered")).at(-1).body;
  assert.equal(retry.without_location, true);
  assert.equal("location_share_key" in retry, false);
});


test("POS report date shortcuts handle week and year boundaries without local timezone drift", () => {
  const {context} = loadApp();
  assert.equal(JSON.stringify(context.reportDateRange("yesterday", "2027-01-01")), '{"from":"2026-12-31","to":"2026-12-31"}');
  assert.equal(JSON.stringify(context.reportDateRange("week", "2027-01-03")), '{"from":"2026-12-28","to":"2027-01-03"}');
  assert.equal(JSON.stringify(context.reportDateRange("month", "2026-11-18")), '{"from":"2026-11-01","to":"2026-11-18"}');
  assert.equal(JSON.stringify(context.reportDateRange("year", "2026-11-18")), '{"from":"2026-01-01","to":"2026-11-18"}');
});

test("standard POS report renders its financial basis and numeric totals", () => {
  const {context} = loadApp();
  const html = context.reportBody("pos-summary", {standard_pos: true, title: "POS sales summary",
    basis: "POS cash uses receipt dates", metrics: [{label: "Money returned", value: 0, kind: "money"}],
    rows: [], columns: [], total: 0, page: 1, pageSize: 100});
  assert.match(html, /POS cash uses receipt dates/);
  assert.match(html, /Money returned/);
  assert.match(html, /No matching records/);
});

test("card search preserves leading zeroes and can narrow global results to card matches", async () => {
  const {context, view} = loadApp();
  context.activeStaff = {admin: false};
  assert.equal(context.cardSearchToggle("0012"), "");
  context.activeStaff.admin = true;
  for (const text of ["012", "00012", "card:12", "x0012"]) assert.equal(context.cardSearchToggle(text), "");
  context.URLSearchParams = URLSearchParams;
  context.pageHeading = title => title;
  context.dateTimeLabel = () => "Nov 19";
  const toggle = {dataset: {cardQuery: "card:0012"}};
  view.firstElementChild = {isConnected: true};
  view.querySelectorAll = selector => selector === "[data-card-query]" ? [toggle] : [];
  const requests = [];
  context.jget = async url => {
    requests.push(new URLSearchParams(url.split("?")[1]).get("q"));
    return {customers: [], products: [], orders: [{entity_id: 42, increment_id: "501", grand_total: 20, card_match: true}]};
  };
  await context.renderGlobalSearch("0012");
  assert.match(view.innerHTML, /data-card-query="card:0012">Card matches only/);
  assert.match(view.innerHTML, />Card match</);
  await toggle.onclick();
  assert.deepEqual(requests, ["0012", "card:0012"]);
  assert.match(view.innerHTML, /data-card-query="0012">Include text matches/);
  assert.match(view.innerHTML, /data-search-group="customers" hidden/);
});

test("global search groups customers and orders, pages independently and restores the order's search", async () => {
  const {context, view} = loadApp();
  context.URLSearchParams = URLSearchParams;
  context.pageHeading = title => `<h1>${title}</h1>`;
  context.dateTimeLabel = () => "Nov 19";
  const requests = [];
  const groups = ["customers", "orders", "catalog"].map(kind => ({dataset: {searchGroup: kind}, hidden: false}));
  const tabs = ["all", "customers", "orders"].map(kind => ({dataset: {searchScope: kind}, classList: {toggle() {}}, setAttribute() {}}));
  const next = {dataset: {searchKind: "orders", searchPage: "2"}};
  const row = {dataset: {eid: "42"}};
  view.firstElementChild = {isConnected: true};
  view.querySelectorAll = selector => ({"[data-search-scope]": tabs, "[data-search-group]": groups,
    "[data-search-page]": [next], "tr[data-eid]": [row], "tr[data-cid]": []}[selector] || []);
  context.jget = async url => {
    requests.push(url);
    const params = new URLSearchParams(url.split("?")[1]);
    return {orders: [{entity_id: 42, increment_id: "501", customer_name: "Avery", items_summary: "Roses", grand_total: 20}],
      customers: [{customer_id: 1, name: "Avery", company: "Memorial Chapel"}], products: [],
      order_results: {total: 35, page: Number(params.get("orders_page")), page_size: 20},
      customer_results: {total: 1, page: 1, page_size: 20}};
  };
  let opened;
  context.openOrder = (eid, back) => { opened = {eid, back}; };
  await context.renderGlobalSearch("Avery");
  assert.match(view.innerHTML, /Customers \(1\)/);
  assert.match(view.innerHTML, /Orders \(35\)/);
  assert.match(view.innerHTML, /Memorial Chapel/);
  tabs[2].onclick();
  assert.equal(groups[0].hidden, true);
  assert.equal(groups[1].hidden, false);
  await next.onclick();
  assert.match(requests.at(-1), /orders_page=2/);
  assert.match(requests.at(-1), /customers_page=1/);
  assert.match(view.innerHTML, /data-search-group="customers" hidden/);
  row.onclick();
  assert.equal(opened.eid, "42");
  await opened.back();
  assert.match(requests.at(-1), /q=Avery&orders_page=2/);
});

test("search pagination reports total matches instead of silently limiting to twenty", () => {
  const {context} = loadApp();
  const html = context.searchResultPager("customers", {total: 45, page: 2, page_size: 20});
  assert.match(html, /Page 2 of 3/);
  assert.match(html, /45 matches/);
  assert.match(html, /data-search-page="3"/);
  assert.equal(context.searchResultPager("orders", {total: 2, page: 1, page_size: 20}), "");
});

test("checkout blocks missing sender and delivery recipient contacts but accepts deliberate local placeholders", () => {
  const {context} = loadApp();
  const nodes = new Map(["f-sender", "f-sender-phone", "nc-name", "nc-phone", "f-recipient", "f-recipient-phone", "f-address-street",
    ...["f-sender-address-", "nc-"].flatMap(prefix => ["company", "street", "unit", "city", "state", "postal", "country", "zip"].map(key => prefix + key))]
    .map(id => [id, {value: ""}]));
  nodes.set("f-fulfillment", {value: "Delivery"});
  context.document.querySelector = selector => nodes.get(selector.slice(1)) || null;
  context.document.getElementById = id => nodes.get(id);
  assert.match(context.requiredContactIssue(), /sender name/);
  nodes.get("f-sender").value = "x";
  assert.match(context.requiredContactIssue(), /sender street address/);
  nodes.get("f-sender-address-street").value = "x";
  assert.match(context.requiredContactIssue(), /sender phone/);
  nodes.get("f-sender-phone").value = "x";
  assert.match(context.requiredContactIssue(), /recipient name/);
  nodes.get("f-recipient").value = "x";
  assert.match(context.requiredContactIssue(), /recipient street address/);
  nodes.get("f-address-street").value = "x";
  assert.match(context.requiredContactIssue(), /recipient phone/);
  nodes.get("f-recipient-phone").value = "x";
  assert.equal(context.requiredContactIssue(), "");
  nodes.get("f-recipient-phone").value = "  ";
  for (const mode of ["Pickup", "Taken"]) {
    nodes.get("f-fulfillment").value = mode;
    assert.equal(context.requiredContactIssue(), "");
  }
  assert.match(source, /id="f-sender-phone"[^>]*required/);
  assert.match(source, /id="f-recipient-phone"[^>]*required/);
});

function wireRoutingFixture(draft = null) {
  const nodes = Object.fromEntries(["provider-select", "route", "search", "florist-list", "florists", "route-status", "route-label"]
    .map(key => [key, {value: "", textContent: "", replaceChildren(...options) { this.options = options; this.value = options[0]?.value || ""; }}]));
  nodes["provider-select"].value = "fsn";
  nodes.route.value = "florist";
  const panel = {isConnected: true, querySelector: selector => nodes[selector.slice(11, -1)]};
  let address = {street: "12 Recipient Road", city: "Orangeburg", state: "SC", postal: "29115"}, amount = 69.13, requested;
  const context = vm.createContext({
    Option: function(label, value) { this.label = label; this.value = value; },
    jpost: async (path, body) => { requested = {path, body}; return {rows: [...Array.from({length: 150}, (_, i) =>
      ({id: String(i + 1), name: `Florist ${i + 1}`})), {id: "999", name: "Blocked", blocked: true}]}; },
  });
  vm.runInContext(readFileSync(path.join(__dirname, "../app/static/wire-out.js"), "utf8"), context);
  context.openWireFloristPicker = () => ({close(){},setChoices(){},setStatus(){}});
  const controller = context.bindWireRouting(panel, () => address, () => "8035550100", () => amount, () => {}, draft);
  return {nodes, panel, context, controller, request: () => requested,
    setAmount: value => { amount = value; }, setAddress: value => { address = {...address, ...value}; }};
}

test("Wire-Out routing waits for priced merchandise and current totals, even when delivery is positive", () => {
  const {context} = loadApp();
  const controls = {}, status = {}, delivery = {value: "15"};
  context.document.querySelector = selector => ({"#wire-out-controls": controls, "#wire-out-readiness": status, "#f-delivery": delivery})[selector] || null;
  context.syncWireOutReadiness();
  assert.equal(controls.disabled, true);
  assert.match(status.textContent, /Add a priced product/);
  vm.runInContext('formItems.push({name:"Arrangement",price:"50"});', context);
  context.syncWireOutReadiness();
  assert.equal(controls.disabled, true);
  assert.match(status.textContent, /Waiting for current ticket totals/);
  vm.runInContext('orderQuote={subtotal:50,discount:5,tax:4.20};', context);
  context.syncWireOutReadiness();
  assert.equal(controls.disabled, false);
  assert.match(status.textContent, /\$64.20/);
  vm.runInContext('orderQuote=null;', context);
  context.syncWireOutReadiness();
  assert.equal(controls.disabled, true);
  vm.runInContext('orderQuote={subtotal:50,discount:50,tax:1};', context);
  context.syncWireOutReadiness();
  assert.equal(controls.disabled, true);
  assert.equal(context.wireOutRelayAmount(), 0);
  assert.match(status.textContent, /positive total after discounts/);
  vm.runInContext('formItems.splice(0);orderQuote=null;', context);
  context.syncWireOutReadiness();
  assert.equal(controls.disabled, true);
  assert.match(status.textContent, /Add a priced product/);
});

test("florist lookup cannot open or use cached choices while ticket totals are unavailable", async () => {
  const f = wireRoutingFixture();
  let opened = 0, closed = 0, choose;
  f.context.openWireFloristPicker = (choices, selected, onChoose) => {
    opened++; choose = onChoose;
    return {close(){closed++;},setChoices(){},setStatus(){}};
  };
  f.setAmount(0); f.controller.refresh();
  assert.equal(f.nodes.search.disabled, true);
  await f.nodes.search.onclick();
  assert.equal(opened, 0);
  assert.equal(f.request(), undefined);
  f.setAmount(69.13); f.controller.refresh();
  assert.equal(f.nodes.search.disabled, false);
  await f.nodes.search.onclick();
  assert.equal(opened, 1);
  choose({id:"150"});
  assert.equal(f.controller.value().florist_id, "150");
  f.setAmount(0); f.controller.refresh();
  assert.ok(closed > 0);
  choose({id:"149"});
  await f.nodes.search.onclick();
  assert.equal(opened, 1);
  f.setAmount(69.13); f.controller.refresh();
  assert.equal(f.controller.value().florist_id, "150");
});

test("a pending florist lookup is canceled when pricing changes and a new lookup uses the updated amount", async () => {
  const f = wireRoutingFixture();
  let finish;
  f.context.jpost = () => new Promise(resolve => {finish = resolve;});
  const pending = f.nodes.search.onclick();
  assert.equal(f.nodes.search.disabled, true);
  f.setAmount(0); f.controller.refresh();
  finish({rows:[{id:"old",name:"Old price florist"}]});
  await pending;
  assert.equal(f.nodes["florist-list"].options.length, 0);
  f.setAmount(80); f.controller.refresh();
  let sent;
  f.context.jpost = async (path, body) => {sent=body;return {rows:[{id:"new",name:"New price florist"}]};};
  await f.nodes.search.onclick();
  assert.equal(sent.amount, "80.00");
  assert.equal(f.nodes["florist-list"].options[1].value, "new");
});

test("Wire-Out falls back to auto-routing when no florist was selected", () => {
  const f = wireRoutingFixture();
  assert.equal(f.controller.issue(), "");
  assert.equal(f.controller.value().routing, "auto");
  assert.equal(f.controller.value().florist_id, undefined);
});

test("Wire-Out shows all FSN results, excludes blocked florists, and invalidates address or amount changes", async () => {
  const f = wireRoutingFixture();
  await f.nodes.search.onclick();
  assert.equal(f.request().path, "/api/fsn/florists/search");
  assert.equal(f.request().body.amount, "69.13");
  assert.equal(f.request().body.postal, "29115");
  assert.equal(f.nodes["florist-list"].options.length, 151);
  assert.match(f.nodes["route-status"].textContent, /150 eligible florists/);
  assert.match(f.nodes["route-status"].textContent, /1 blocked florist/);
  f.nodes["florist-list"].value = "150";
  assert.equal(f.controller.issue(), "");
  assert.equal(f.controller.value().florist_id, "150");
  f.setAmount(0); // A quote in flight does not discard a still-matching selection.
  f.controller.refresh();
  assert.match(f.controller.issue(), /positive order total/);
  f.setAmount(69.13);
  f.controller.refresh();
  assert.equal(f.controller.value().florist_id, "150");
  f.setAmount(70);
  f.controller.refresh();
  assert.match(f.controller.issue(), /Choose a florist/);
  assert.equal(f.controller.value().florist_id, undefined);
  await f.nodes.search.onclick();
  f.nodes["florist-list"].value = "150";
  f.setAddress({postal: "29201"});
  f.controller.changedAddress();
  assert.match(f.controller.issue(), /Choose a florist/);
});

test("Wire-Out ignores a late directory response after recipient changes and rechecks saved selections", async () => {
  const f = wireRoutingFixture({provider: "fsn", routing: "florist", florist_id: "150", florist_name: "Old selection"});
  assert.match(f.controller.issue(), /Choose a florist/);
  let finish;
  f.context.jpost = () => new Promise(resolve => { finish = resolve; });
  const pending = f.nodes.search.onclick();
  f.setAddress({postal: "29201"});
  f.controller.changedAddress();
  finish({rows: [{id: "150"}]});
  await pending;
  assert.equal(f.nodes["florist-list"].options.length, 0);
  assert.equal(f.controller.value().florist_id, undefined);
});

test("required checkout fields are highlighted, listed and focusable before payment", () => {
  const {context} = loadApp();
  vm.runInContext(readFileSync(path.join(__dirname, "../app/static/wire-out.js"), "utf8"), context);
  const fake = (tag = "INPUT") => ({tagName: tag, value: "", hidden: false, children: [], dataset: {}, validity: {valid: true},
    attrs: {}, marked: new Set(), classList: {add(name) { this.owner.marked.add(name); }, remove(name) { this.owner.marked.delete(name); }},
    setAttribute(name, value) { this.attrs[name] = value; }, removeAttribute(name) { delete this.attrs[name]; },
    append(...items) { this.children.push(...items); }, replaceChildren(...items) { this.children = items; },
    focus() { this.focused = true; }, scrollIntoView() { this.scrolled = true; }});
  const ids = ["checkout-required-fields", "wire-auto-send-help", "f-sender", "f-sender-address-street", "f-sender-phone", "f-recipient", "f-recipient-phone",
    "f-address-street", "f-address-city", "f-address-state", "f-address-postal", "f-ddate", "p-method", "f-fulfillment"];
  const nodes = new Map(ids.map(id => { const field = fake(); field.classList.owner = field; return [id, field]; }));
  context.document.querySelector = selector => nodes.get(selector.slice(1));
  context.document.getElementById = id => nodes.get(id);
  context.document.querySelectorAll = () => [...nodes.values()].filter(field => field.marked.has("checkout-required-missing"));
  context.document.createElement = tag => { const field = fake(tag); field.classList.owner = field; return field; };
  nodes.get("f-fulfillment").value = "Wire Out";
  context.intakeSenderContact = () => ({name: nodes.get("f-sender").value, address: "", phone: nodes.get("f-sender-phone").value});
  context.senderAddressValues = () => ({street: nodes.get("f-sender-address-street").value});
  context.intakeAddressValues = () => ({street: nodes.get("f-address-street").value, city: nodes.get("f-address-city").value,
    state: nodes.get("f-address-state").value, postal: nodes.get("f-address-postal").value, country: "US"});
  vm.runInContext("wireOutIntake = {hasProvider: () => true, missingFields: () => []}", context);
  const issues = context.highlightCheckoutRequirements();
  assert.ok(issues.some(issue => issue.message === "Recipient first and last name"));
  assert.ok(issues.some(issue => issue.message === "Delivery date (today or later)"));
  assert.equal(nodes.get("f-recipient-phone").attrs["aria-invalid"], "true");
  assert.equal(nodes.get("checkout-required-fields").hidden, false);
  assert.equal(nodes.get("wire-auto-send-help").hidden, false);
  const details = {tagName: "DETAILS", open: false};
  nodes.get("f-sender").parentElement = details;
  nodes.get("checkout-required-fields").children[1].children[0].children[0].onclick();
  assert.equal(details.open, true);
  assert.equal(nodes.get("f-sender").focused, true);
  for (const id of ["f-sender", "f-sender-address-street", "f-sender-phone", "f-address-street", "f-address-city"]) nodes.get(id).value = "x";
  nodes.get("f-recipient").value = "Test Recipient";
  nodes.get("f-recipient-phone").value = "8035550100";
  nodes.get("f-address-state").value = "SC";
  nodes.get("f-address-postal").value = "29115";
  nodes.get("f-ddate").value = "2026-11-18";
  nodes.get("p-method").value = "cash";
  assert.equal(context.highlightCheckoutRequirements().length, 0);
  assert.equal(nodes.get("checkout-required-fields").hidden, true);
  assert.equal(nodes.get("f-recipient-phone").attrs["aria-invalid"], undefined);
  for (const mode of ["Taken", "Delivery"]) {
    nodes.get("f-fulfillment").value = mode;
    nodes.get("f-ddate").value = "";
    const required = context.highlightCheckoutRequirements();
    assert.ok(required.some(issue => issue.element === nodes.get("f-ddate")));
    assert.equal(nodes.get("f-ddate").attrs["aria-invalid"], "true");
    nodes.get("f-ddate").value = "2026-11-20";
    assert.equal(context.highlightCheckoutRequirements().length, 0);
  }
});

test("open order list receives FSN status updates without reloading the customer's work", async () => {
  const {context} = loadApp();
  vm.runInContext(readFileSync(path.join(__dirname, "../app/static/wire-out.js"), "utf8"), context);
  const cell = {dataset: {wireStatus: "42"}, isConnected: true, innerHTML: "Old status"};
  context.document.querySelectorAll = () => [cell];
  let deliveryEvents;
  context.showWireDeliveries = events => { deliveryEvents = events; };
  context.jget = async url => {
    assert.equal(url, "/api/wire-out/updates?ids=42");
    return {statuses: {42: {label: "FSN · Delivered", state: "sent"}}, deliveries: [{id: 4, entity_id: 42}]};
  };
  await context.pollWireOutUpdates();
  assert.match(cell.innerHTML, /FSN · Delivered/);
  assert.equal(deliveryEvents[0].entity_id, 42);
  assert.match(context.wireOrderStatus({wire_out_status: {label: "<script>bad</script>", state: "uncertain", error: "<img>"}}), /&lt;script&gt;/);
});

test("Wire-Out payment messages and controls distinguish House Account confirmation from paid tenders", () => {
  const {context} = loadApp();
  vm.runInContext(readFileSync(path.join(__dirname, "../app/static/wire-out.js"), "utf8"), context);
  context.permissions = () => true;
  const order = {wire_out: {state: "ready", auto_send: 1, fully_paid: true, send_enabled: true, label: "FSN",
    provider: "fsn", environment: "development", address: {}, phone: "8035550100", routing: "auto"}};
  const paid = context.wireOutOrderPanel(order);
  assert.match(paid, /sends to FSN automatically after full payment/);
  assert.doesNotMatch(paid, /data-wire-review/);
  order.wire_out.fully_paid = false;
  assert.match(context.wireOutOrderPanel(order), /Waiting for full payment/);
  assert.doesNotMatch(context.wireOutOrderPanel(order), /data-wire-review|Send before payment/);
  order.payment_method = "house_account";
  const unapproved = context.wireOutOrderPanel(order);
  assert.match(unapproved, /House Account send confirmation required/);
  assert.match(unapproved, /No customer payment is required/);
  assert.doesNotMatch(unapproved, /Waiting for full payment|automatically after full payment|Send before payment|Edit Wire-Out routing|data-wire-review|data-wire-send/);
  order.wire_out.house_send_approved = true;
  const approved = context.wireOutOrderPanel(order);
  assert.match(approved, /House Account charge confirmed · queued to send/);
  assert.match(approved, /no further send action is required/);
  assert.match(approved, /customer’s account remains due/);
  assert.doesNotMatch(approved, /Waiting for full payment|automatically after full payment|Edit Wire-Out routing|data-wire-review|data-wire-send|Send before payment|Review relay/);
  order.wire_out.house_send_approved = false;
  // The API flag also identifies older tickets whose payment label differs.
  order.payment_method = "House Account";
  order.wire_out.house_account = true;
  assert.match(context.wireOutOrderPanel(order), /House Account send confirmation required/);
  order.wire_out.house_account = false;
  order.wire_out.auto_send = 0;
  assert.doesNotMatch(context.wireOutOrderPanel(order), /Review relay/);
  order.wire_out.fully_paid = true;
  assert.match(context.wireOutOrderPanel(order), /Review relay/);
});

test("Wire-Out verification keeps recovery paused and exposes correction controls for both payment types", () => {
  const {context}=loadApp();
  vm.runInContext(readFileSync(path.join(__dirname, "../app/static/wire-out.js"), "utf8"), context);
  context.permissions=()=>true;
  const draft={state:"uncertain",recovery_hold:0,label:"FSN",provider:"fsn",environment:"production",
    address:{},phone:"8035550100",routing:"auto",fully_paid:true,send_enabled:true};
  const order={wire_out:draft,shipping_addr_raw:"10 Main Street"};
  const uncertain=context.wireOutOrderPanel(order);
  assert.match(uncertain,/verified that the order was never sent/);
  assert.match(uncertain,/will not send automatically/);
  assert.doesNotMatch(uncertain,/data-wire-edit|data-wire-review/);
  draft.state="ready";draft.recovery_hold=1;
  for(const house of [false,true]) {
    draft.house_account=house;draft.house_send_approved=house;
    const paused=context.wireOutOrderPanel(order);
    assert.match(paused,/Paused for correction/);
    assert.match(paused,/data-wire-edit/);
    assert.match(paused,/data-wire-review/);
    assert.match(paused,/data-wire-attach/);
    assert.doesNotMatch(paused,/queued to send|sends to FSN automatically after full payment/);
  }
});

test("Orders default columns include Recipient and hide Taken by and Designer", () => {
  const {context} = loadApp();
  context.dateLabel = value => value || "—";
  context.dateTimeLabel = value => value || "—";
  context.financeMoney = value => "$" + value.toFixed(2);
  context.statusBadge = value => value;
  context.ticketPrintBadge = () => "Not printed";
  const row = {entity_id: 42, increment_id: "1042", customer_name: "Buyer", recipient_name: "Recipient <Family>",
    employee: "Hidden Employee", designer: "Hidden Designer", grand_total: 12, detail_status: "Received"};
  const html = context.orderResultTable([row]);
  assert.doesNotMatch(html, />Card match</);
  assert.match(context.orderResultTable([{...row, card_match: true}]), />Card match</);
  assert.match(html, /data-sort="recipient"/);
  assert.match(html, /Recipient &lt;Family&gt;/);
  assert.doesNotMatch(html, /Taken by|Designer|Hidden Employee|Hidden Designer/);
  const custom = context.orderResultTable([row], {columns: ["order", "recipient", "employee"]});
  assert.match(custom, /Taken by/);
  assert.match(custom, /Hidden Employee/);
  assert.doesNotMatch(custom, /data-wire-status|Hidden Designer/);
  assert.equal((custom.match(/<td/g) || []).length, 3);
  assert.match(custom, /--order-table-min-width:18rem/);
  assert.deepEqual(Array.from(context.visibleOrderColumns({columns: ["recipient"]})), ["order", "recipient"]);
});

test("Orders column chooser saves to the login endpoint, resets and preserves mandatory Order", async () => {
  const {context} = loadApp();
  const preferences = {columns: ["order", "recipient"], defaults: ["order", "customer", "recipient"],
    available: [{key: "order", label: "Order", required: true}, {key: "customer", label: "Customer"}, {key: "recipient", label: "Recipient"}]};
  const order = {dataset: {orderColumn: "order"}, checked: true, disabled: true};
  const recipient = {dataset: {orderColumn: "recipient"}, checked: true, disabled: false};
  const save = {disabled: false, focus() {}}, reset = {disabled: false, focus() {}};
  const status = {}, details = {open: true};
  const controls = [order, recipient, save, reset];
  const form = {querySelector: selector => selector === "[data-reset-columns]" ? reset : status,
    querySelectorAll: selector => selector === "[data-order-column]:checked" ? [order, recipient] : controls};
  const container = {isConnected: true, dataset: {}, querySelector: selector => selector === "details" ? details : selector === "form" ? form
    : selector === "[data-reset-columns]" ? reset : selector === '[type="submit"]' ? save : status};
  const requests = [], saved = [];
  context.jpost = async (path, body) => { requests.push({path, body}); return body.reset ? {...preferences, columns: preferences.defaults} : preferences; };
  context.bindOrderColumnChooser(container, preferences, result => saved.push(result));
  await form.onsubmit({preventDefault() {}});
  assert.equal(requests[0].path, "/api/staff/order-columns");
  assert.deepEqual(Array.from(requests[0].body.columns), ["order", "recipient"]);
  assert.equal(order.disabled, true);
  assert.equal(recipient.disabled, false);
  await reset.onclick();
  assert.equal(requests[1].body.reset, true);
  assert.equal(saved[1].columns, preferences.defaults);
  assert.match(status.textContent, /Default columns restored/);
  context.jpost = async () => { throw new Error("Unable to save"); };
  await form.onsubmit({preventDefault() {}});
  assert.equal(saved.length, 2);
  assert.equal(status.textContent, "Unable to save");
  assert.equal(container.dataset.saving, undefined);
});

function catalogPickerFixture() {
  const source = readFileSync(path.join(__dirname, "../app/static/workspaces.js"), "utf8");
  let dialog = null, timer, pending = [], calls = [], added = [];
  const search = {value: "", focus() { this.focused = true; }};
  const category = {value: "", append() {}};
  const status = {}, feedback = {}, close = {};
  const result = {buttons: [], replaceChildren() { this.buttons = []; this._html = ""; },
    set innerHTML(value) { this._html = value; this.buttons = [...value.matchAll(/data-catalog-(add|page)="(-?\d+)"/g)]
      .map(match => ({dataset: {[match[1] === "add" ? "catalogAdd" : "catalogPage"]: match[2]}})); },
    get innerHTML() { return this._html; }, querySelectorAll(selector) { return this.buttons.filter(button => selector.includes("add") ? button.dataset.catalogAdd != null : button.dataset.catalogPage != null); }};
  const form = {elements: {q: search, category}};
  const opener = {isConnected: true, focus() { this.focused = true; }};
  const context = vm.createContext({
    document: {body: {append(element) { dialog = element; dialog.isConnected = true; }}, createElement() {
      const listeners = {};
      return {isConnected: false, setAttribute() {}, addEventListener(name, fn) { listeners[name] = fn; },
        querySelector: selector => selector === "form" ? form : selector === "[data-catalog-status]" ? status
          : selector === "[data-catalog-results]" ? result : selector === "[data-catalog-added]" ? feedback : selector === '[name="q"]' ? search : close,
        showModal() {}, remove() { this.isConnected = false; dialog = null; }, close() { listeners.close(); }};
    }},
    $: () => dialog,
    esc: value => String(value ?? "").replaceAll("&", "&amp;").replaceAll("<", "&lt;").replaceAll('"', "&quot;"),
    money: value => value == null ? "" : "$" + Number(value).toFixed(2), URLSearchParams, AbortController,
    Option: function() {}, setTimeout: fn => { timer = fn; return 1; }, clearTimeout: () => { timer = null; },
    jget: async (url, signal) => {
      if (url === "/api/categories") return [{category: "Flowers"}];
      calls.push(url); return await new Promise(resolve => pending.push({resolve, signal}));
    },
  });
  vm.runInContext(source.slice(source.indexOf("function catalogProductChoices(")), context);
  context.openOrderCatalogPicker(item => added.push(item), opener);
  return {context, search, category, status, result, feedback, close, form, opener, calls, pending, added,
    runTimer: () => timer(), getDialog: () => dialog};
}

test("catalog pop-up searches, pages, adds products without leaving the order, and cancels stale results", async () => {
  const f = catalogPickerFixture();
  const first = {id: 1, name: "Old result", price: 10};
  f.search.value = "Roses";
  f.search.oninput();
  assert.equal(f.pending[0].signal.aborted, true);
  f.runTimer();
  assert.match(f.calls[1], /q=Roses/);
  const product = {id: 2, fn_id: "R2", name: "Rose <Bouquet>", sku: "ROSE", price: 25, category: "Flowers"};
  f.pending[1].resolve({rows: [product], total: 60, page: 1, pageSize: 50});
  await new Promise(setImmediate);
  f.pending[0].resolve({rows: [first], total: 1, page: 1, pageSize: 50});
  await new Promise(setImmediate);
  assert.match(f.result.innerHTML, /Rose &lt;Bouquet>/);
  assert.doesNotMatch(f.result.innerHTML, /Old result/);
  f.result.buttons.find(button => button.dataset.catalogAdd === "0").onclick();
  assert.equal(f.added[0], product);
  assert.ok(f.getDialog());
  const next = f.result.buttons.find(button => button.dataset.catalogPage === "2").onclick();
  assert.match(f.calls[2], /page=2/);
  f.pending[2].resolve({rows: [], total: 60, page: 2, pageSize: 50});
  await next;
  f.close.onclick();
  assert.equal(f.getDialog(), null);
  assert.equal(f.opener.focused, true);
});

test("previous recipients ignore stale buyer responses and never overwrite details until selected", async () => {
  const {context} = loadApp();
  const select = {isConnected: true, value: "", options: [], replaceChildren(...options) {this.options = options;}, add(option) {this.options.push(option);}};
  const status = {};
  const fields = new Map(["f-recipient", "f-recipient-phone", "f-recipient-email", "recipient-search", "venue-search"].map(id => ["#" + id, {value: "Untouched", focus() {this.focused = true;}}]));
  context.document.querySelector = selector => selector === "#previous-recipient" ? select : selector === "#previous-recipient-status" ? status
    : fields.get(selector) || {replaceChildren() {}};
  const pending = [];
  context.jget = url => new Promise(resolve => pending.push({url, resolve}));
  const copied = [];
  context.fillDeliveryLocation = address => copied.push(address);
  context.setOrderSaveDisabled = () => {};
  const first = {customer_id: 1}, second = {customer_id: 2};
  context.nextBuyer = first;
  vm.runInContext("cust = nextBuyer", context);
  const firstLoad = context.loadPreviousRecipients(first);
  context.nextBuyer = second;
  vm.runInContext("cust = nextBuyer", context);
  const secondLoad = context.loadPreviousRecipients(second);
  pending[1].resolve({rows: [{name: "Chosen Person", address: "50 Hospital Rd\nRoom 212\nExample, SC 29115", phone: "8035550100", email: "person@example.test", last_order: "1020"}]});
  await secondLoad;
  pending[0].resolve({rows: [{name: "Wrong Buyer Recipient", address: "10 Wrong Rd"}]});
  await firstLoad;
  assert.match(pending[1].url, /customers\/2\/previous-recipients/);
  assert.equal(select.options.length, 2);
  assert.match(select.options[1].label, /Chosen Person/);
  assert.equal(fields.get("#f-recipient").value, "Untouched");
  assert.equal(copied.length, 0);
  select.value = "0";
  select.onchange();
  assert.equal(fields.get("#f-recipient").value, "Chosen Person");
  assert.equal(fields.get("#f-recipient-phone").value, "8035550100");
  assert.equal(fields.get("#f-recipient-email").value, "person@example.test");
  assert.equal(copied[0], "50 Hospital Rd\nRoom 212\nExample, SC 29115");
  assert.match(status.textContent, /1020/);
  fields.get("#f-recipient").value = "Edited Person";
  vm.runInContext("cust = null", context);
  await context.loadPreviousRecipients(null);
  assert.equal(select.disabled, true);
  assert.equal(select.onchange, null);
  assert.equal(fields.get("#f-recipient").value, "Edited Person");
});

test("previous recipient addresses preserve company and unit and use delivery invalidation", () => {
  const {context} = loadApp();
  const nodes = new Map(["company", "street", "unit", "city", "state", "postal", "country"].map(key => ["#f-address-" + key, {value: "", dispatchEvent(event) {this.event = event;}}]));
  nodes.set("#f-address-type", {value: "Funeral Home"});
  context.document.querySelector = selector => nodes.get(selector);
  context.Event = function (type, options) {this.type = type; Object.assign(this, options);};
  context.fillDeliveryLocation("Example Hospital\n50 Hospital Rd\nRoom 212\nExample, SC 29115");
  assert.equal(nodes.get("#f-address-company").value, "Example Hospital");
  assert.equal(nodes.get("#f-address-street").value, "50 Hospital Rd");
  assert.equal(nodes.get("#f-address-unit").value, "Room 212");
  assert.equal(nodes.get("#f-address-city").value, "Example");
  assert.equal(nodes.get("#f-address-state").value, "SC");
  assert.equal(nodes.get("#f-address-postal").value, "29115");
  assert.equal(nodes.get("#f-address-type").value, "");
  assert.equal(nodes.get("#f-address-postal").event.type, "input");
  assert.equal(nodes.get("#f-address-postal").event.bubbles, true);
  assert.match(source, /previous-recipient.*addEventListener\("change", \(\) => \{ selectedVenue = null;/);
});

test("previous recipients keep manual entry available for empty history or lookup failure", async () => {
  const {context} = loadApp();
  const select = {isConnected: true, replaceChildren() {}, add() {}};
  const status = {};
  context.document.querySelector = selector => selector === "#previous-recipient" ? select : status;
  context.nextBuyer = {customer_id: 1};
  vm.runInContext("cust = nextBuyer", context);
  context.jget = async () => ({rows: []});
  await context.loadPreviousRecipients(context.nextBuyer);
  assert.equal(select.disabled, true);
  assert.match(status.textContent, /No previous delivery recipients/);
  context.jget = async () => {throw new Error("Offline");};
  await context.loadPreviousRecipients(context.nextBuyer);
  assert.equal(select.disabled, true);
  assert.match(status.textContent, /still enter a recipient/);
});


test("FSN orders display their order value while provider payments remain separate", () => {
  const {context} = loadApp();
  const summary = context.wireOrderPaymentSummary({invoice_total: 115.75, kind: "Wire service order"});
  assert.match(summary, /115.75/);
  assert.match(summary, /Payment handled by Flower Shop Network/);
  assert.doesNotMatch(summary, /Amount due|Recorded paid|<strong>Paid/);
  assert.match(context.wireOrderPaymentSummary({invoice_total: null}), /Not supplied by FSN/);
  assert.match(source, /financial\?\.kind === "Wire service order" \? wireOrderPaymentSummary\(financial\)/);
});

test("previous card messages ignore stale customer responses and copy exact text only when chosen", async () => {
  const {context} = loadApp();
  const select = {isConnected: true, value: "", options: [], replaceChildren(...options) {this.options = options;}, add(option) {this.options.push(option);}};
  const status = {}, card = {value: "My draft", dispatchEvent(event) {this.event = event;}, focus() {this.focused = true;}};
  context.document.querySelector = selector => ({"#previous-card-message": select, "#previous-card-message-status": status, "#f-card": card})[selector];
  context.Event = function (type, options) {this.type = type; Object.assign(this, options);};
  const pending = [];
  context.jget = url => new Promise(resolve => pending.push({url, resolve}));
  const first = {customer_id: 1}, other = {customer_id: 2};
  context.nextBuyer = first;
  vm.runInContext("cust = nextBuyer", context);
  const firstLoad = context.loadPreviousCardMessages(first);
  context.nextBuyer = other;
  vm.runInContext("cust = nextBuyer", context);
  const otherLoad = context.loadPreviousCardMessages(other);
  context.nextBuyer = first;
  vm.runInContext("cust = nextBuyer", context);
  const newestLoad = context.loadPreviousCardMessages(first);
  const message = "\n  With love\n\n\tFrom <Family> & Friends\n";
  pending[2].resolve({rows: [{message, last_order: "1050", order_count: 3}]});
  await newestLoad;
  pending[1].resolve({rows: [{message: "Other buyer private text", last_order: "1040", order_count: 1}]});
  await otherLoad;
  pending[0].resolve({rows: [{message: "Old response for first buyer", last_order: "1030", order_count: 1}]});
  await firstLoad;
  assert.equal(select.options.length, 2);
  assert.match(select.options[1].label, /With love.*1050.*3 uses/);
  assert.match(pending[2].url, /customers\/1\/previous-card-messages/);
  assert.equal(card.value, "My draft");
  select.value = "0";
  select.onchange();
  assert.equal(card.value, message);
  assert.equal(card.event.type, "input");
  assert.equal(card.focused, true);
  assert.match(status.textContent, /1050/);
  card.value = "My edited message";
  vm.runInContext("cust = null", context);
  await context.loadPreviousCardMessages(null);
  assert.equal(select.disabled, true);
  assert.equal(select.onchange, null);
  assert.equal(card.value, "My edited message");
});

test("previous card history supports empty and unavailable results without touching manual text", async () => {
  const {context} = loadApp();
  const select = {isConnected: true, replaceChildren() {}, add() {}};
  const status = {}, card = {value: "Manual message"};
  context.document.querySelector = selector => ({"#previous-card-message": select, "#previous-card-message-status": status, "#f-card": card})[selector];
  context.nextBuyer = {customer_id: 1};
  vm.runInContext("cust = nextBuyer", context);
  context.jget = async () => ({rows: []});
  await context.loadPreviousCardMessages(context.nextBuyer);
  assert.equal(select.disabled, true);
  assert.match(status.textContent, /No previous card messages/);
  context.jget = async () => {throw new Error("Offline");};
  await context.loadPreviousCardMessages(context.nextBuyer);
  assert.equal(select.disabled, true);
  assert.match(status.textContent, /still write a message/);
  assert.equal(card.value, "Manual message");
  let resolve;
  context.jget = () => new Promise(done => {resolve = done;});
  const detached = context.loadPreviousCardMessages(context.nextBuyer);
  select.isConnected = false;
  resolve({rows: [{message: "Late message", last_order: "1001", order_count: 1}]});
  await detached;
  assert.equal(select.disabled, true);
  assert.equal(select.onchange, null);
  assert.equal(card.value, "Manual message");
});

test("late-fee notice review retains the stored recipient and statement scope for single and bulk sends", async () => {
  const {context} = loadApp();
  const fields = new Map();
  const dialog = {open: false, showModal() {this.open = true;}, addEventListener() {},
    querySelector(selector) {if (!fields.has(selector)) fields.set(selector, {validity: {valid: true}, replaceChildren() {}}); return fields.get(selector);}};
  context.uniquePaymentKey = () => 'notice-key';
  const requests = [];
  context.jpost = async (path, body) => {
    requests.push({path, body});
    if (path.endsWith('/send')) return {sent: ['customer:1'], failed: [], uncertain: [], not_attempted: []};
    return {digest: 'reviewed-fees', rows: [{account_key: 'customer:1', name: 'Buyer', email: 'buyer@example.test',
      account_email: 'buyer@example.test', recipient_editable: true, open_balance: 26.4, late_fees: 5}]};
  };
  const review = context.bindStatementReview(dialog);
  await review('Late-fee notice with statement', {account_keys: ['customer:1'], notice: 'late_fee'});
  assert.equal(fields.get('#statement-email-address').value, 'buyer@example.test');
  assert.equal(fields.get('#statement-email-recipient').hidden, false);
  assert.match(fields.get('#statement-email-title').textContent, /late-fee notice/);
  await fields.get('#statement-email-send').onclick();
  assert.equal(requests.at(-1).body.notice, 'late_fee');
  assert.equal(requests.at(-1).body.digest, 'reviewed-fees');
  await review('Bulk notices', {account_keys: ['customer:1', 'customer:2'], notice: 'late_fee'});
  assert.equal(fields.get('#statement-email-recipient').hidden, true);
});

test("late-fee workspace exposes rule timing, scoped removals and updated-statement notices", async () => {
  const {context, view} = loadApp();
  const nodes = new Map();
  context.activeStaff = {admin: true};
  context.URLSearchParams = URLSearchParams;
  context.dateLabel = value => value;
  context.money = value => "$" + Number(value).toFixed(2);
  context.pageHeading = title => `<h1>${title}</h1>`;
  context.bindAccountLookup = () => {};
  context.bindStatementReview = () => async () => {};
  context.document.querySelectorAll = () => [];
  context.document.querySelector = selector => selector === '#view' ? view : (nodes.has(selector) ? nodes.get(selector) : (nodes.set(selector, {}), nodes.get(selector)));
  context.jget = async () => ({rows: [{id: 'native:5', account_key: 'customer:1', name: 'Buyer', date: '2026-11-20',
    source: 'POS', amount_cents: 500, remaining_cents: 500, status: 'Outstanding', fee_invoice_id: 5}],
    pageSize: 100, total: 1, outstanding_count: 1, outstanding_amount: 5, account_keys: ['customer:1'],
    policy: {enabled: false, kind: 'fixed', value: '5.00', days_overdue: 7, repeat_days: 30, taxable: false}});
  vm.runInContext("state.tab = 'late-fees'", context);
  await context.renderLateFees();
  assert.match(view.innerHTML, /First fee: days after invoice due date/);
  assert.match(view.innerHTML, /Percentage of unpaid invoice/);
  assert.match(view.innerHTML, /Remove all outstanding fees in this scope/);
  assert.match(view.innerHTML, /Send all late-fee notices in this scope/);
  assert.match(view.innerHTML, /Show removed and paid fees/);
  const posts = [];
  context.jpost = async (path, body) => {posts.push({path, body}); return {assessed: 0};};
  context.toast = () => {};
  const form = {elements: {enabled: {checked: true}, taxable: {checked: true}, kind: {value: 'percentage'}, value: {value: '2'},
    days_overdue: {value: '10'}, repeat_days: {value: '30'}}, querySelector: () => ({})};
  await nodes.get('#late-fee-policy').onsubmit({preventDefault() {}, currentTarget: form});
  assert.equal(posts[0].path, '/api/accounting/late-fees/policy');
  assert.equal(posts[0].body.days_overdue, 10);
  assert.equal(posts[0].body.repeat_days, 30);
  assert.equal(posts[0].body.taxable, true);
});

function senderMatchFixture() {
  const {context} = loadApp();
  function element() {
    return {children: [], isConnected: true, value: '', append(...children) { this.children.push(...children); },
      replaceChildren(...children) { this.children = children; this.text = ''; },
      set textContent(value) { this.text = value; this.children = []; }, get textContent() { return this.text || ''; },
      addEventListener(kind, callback) { this[kind] = callback; }};
  }
  const section = element(), results = element();
  const nodes = new Map(['f-sender', 'f-sender-phone', 'f-sender-email', ...['company', 'street', 'unit', 'city', 'state', 'postal', 'country'].map(k => 'f-sender-address-' + k)].map(id => [id, element()]));
  nodes.set('intake-sender', section); nodes.set('sender-matches', results);
  nodes.get('f-sender').value = 'Jordan Example'; nodes.get('f-sender-phone').value = '8035550100';
  nodes.get('f-sender-address-street').value = '12 Example Lane';
  context.document.querySelector = selector => nodes.get(selector.slice(1)) || null;
  context.document.getElementById = id => nodes.get(id);
  context.document.createElement = element;
  const timers = new Map(); let next = 0;
  context.setTimeout = callback => { timers.set(++next, callback); return next; };
  context.clearTimeout = id => timers.delete(id);
  context.AbortController = AbortController; context.URLSearchParams = URLSearchParams;
  context.setOrderSaveDisabled = () => {};
  context.chargingHouseAccount = () => false;
  context.fillSenderFromBuyer = () => { context.picked = vm.runInContext('cust', context); };
  context.showSelectedCustomer = () => { if (vm.runInContext('cust', context)) section.customerMatches.reset(); };
  context.jget = async () => ({total: 1, review_token: 'review-1', rows: [{customer_id: 90, name: 'Jordan Example', phone: '8035550100', match_reasons: ['Same phone']}]});
  context.bindSenderCustomerMatches();
  return {context, section, results, nodes, async flush() { const batch = [...timers.values()]; timers.clear(); await Promise.all(batch.map(fn => fn())); }};
}

test('sender details replace the redundant form, require match review and invalidate a create-new choice after editing', async () => {
  const {context, section, results, nodes, flush} = senderMatchFixture();
  assert.doesNotMatch(source, /id="new-cust"|id="nc-name"/);
  assert.match(section.customerMatches.issue(), /Checking/);
  await flush();
  assert.match(section.customerMatches.issue(), /Review the possible sender matches/);
  const create = results.children.find(child => child.textContent === 'Continue creating a new account');
  create.onclick();
  assert.equal(section.customerMatches.issue(), '');
  assert.equal(section.customerMatches.token(), 'review-1');
  assert.equal(nodes.get('f-sender').value, 'Jordan Example');
  nodes.get('f-sender-phone').value = '8035550101'; section.input();
  assert.equal(section.customerMatches.token(), null);
  assert.match(section.customerMatches.issue(), /Checking/);
  await flush();
  results.children.find(child => child.textContent.includes('Same phone')).onclick();
  assert.equal(context.picked.customer_id, 90);
  assert.equal(section.customerMatches.issue(), '');
  let refreshed = false;
  context.setOrderSaveDisabled = () => { refreshed = true; };
  section.customerMatches.reset();
  assert.equal(refreshed, true, 'selecting an account through any lookup immediately refreshes checkout');
});

test('sender match requests ignore stale responses and require retry after lookup failure', async () => {
  const {context, section, results, nodes, flush} = senderMatchFixture();
  let finish;
  context.jget = () => new Promise(resolve => { finish = resolve; });
  const old = flush();
  nodes.get('f-sender').value = 'Another Sender'; section.input();
  finish({total: 1, review_token: 'stale', rows: [{name: 'Wrong customer', match_reasons: []}]});
  await old;
  assert.match(section.customerMatches.issue(), /Checking/);
  assert.equal(results.children.length, 0);
  context.jget = async () => { throw new Error('offline'); };
  await flush();
  assert.match(section.customerMatches.issue(), /Retry/);
  context.jget = async () => ({total: 0, rows: [], review_token: 'no-match'});
  results.children[0].onclick(); await flush();
  assert.equal(section.customerMatches.issue(), '');
  assert.match(results.textContent, /new account will be created/);
  nodes.get('f-sender-address-unit').value = 'Suite 4';
  assert.equal(context.senderCustomerProfile().street, '12 Example Lane\nSuite 4');
});

test("bulk order selection spans pages and freezes the selected revisions", () => {
  const {context} = loadApp();
  const selection = context.createOrderSelection();
  const rows = Array.from({length: 125}, (_, index) => ({entity_id: index+1, status_revision: 'revision-'+index}));
  selection.page(rows.slice(0,50), true);
  selection.page(rows.slice(50,100), true);
  selection.select(rows[124], true);
  assert.equal(selection.size,101);
  assert.equal(selection.has('125'),true);
  assert.equal(selection.has(120),false);
  rows[0].status_revision = 'changed-after-selection';
  assert.equal(selection.payload()[0].status_revision,'revision-0');
  const payload = selection.payload();
  payload[0].status_revision = 'payload-was-edited';
  assert.equal(selection.payload()[0].status_revision,'revision-0');
  selection.page(rows.slice(50,100),false);
  assert.equal(selection.size,51);
  selection.replace(rows);
  assert.equal(selection.size,125);
  selection.select(rows[2],false);
  assert.equal(selection.size,124);
  assert.equal(selection.has(3),false);
  selection.clear();
  assert.equal(selection.size,0);
});

test("order result checkboxes are independent of optional columns and escape references", () => {
  const {context} = loadApp();
  context.dateLabel = value => value || '—';
  context.dateTimeLabel = value => value || '—';
  context.financeMoney = value => '$'+value.toFixed(2);
  context.statusBadge = value => value;
  context.ticketPrintBadge = () => 'Not printed';
  const rows = [{entity_id: 42,increment_id:'42 <Test> "order"',status_revision:'v1'},
                {entity_id:43,increment_id:'43',status_revision:'v2'}];
  const selected = context.createOrderSelection();
  selected.select(rows[0],true);
  const html = context.orderResultTable(rows,{columns:['order']},selected);
  assert.match(html,/data-select-order-page aria-label="Select all orders on this page"/);
  assert.match(html,/data-select-order="42"[\s\S]*?aria-label="Select order 42 &lt;Test&gt; &quot;order&quot;" checked/);
  assert.match(html,/data-select-order="43"[\s\S]*?aria-label="Select order 43">/);
  assert.match(html,/data-open-order="42"/);
  assert.equal((html.match(/<th scope="col"/g)||[]).length,2);
});

function bulkOrdersFixture() {
  const {context} = loadApp();
  context.activeStaff={staff_id:4,location:1};
  const rows = Array.from({length:125}, (_, index) => ({entity_id:index+1,increment_id:'B-'+(index+1),
    detail_status:'Order Received',status_revision:String(index).padStart(64,'0')}));
  const node = () => ({value:'',isConnected:true,disabled:false,hidden:false,dataset:{},classList:{toggle(){}},
    focus(){},setCustomValidity(){},setAttribute(){},querySelectorAll:()=>[],querySelector:()=>null});
  const nodes = new Map();
  const get = selector => { if(!nodes.has(selector))nodes.set(selector,node()); return nodes.get(selector); };
  context.document.querySelector = get;
  const fields = Object.fromEntries(['q','status','type','channel','employee','designer','payment_review','date_from','date_to'].map(key=>[key,node()]));
  get('#order-filters').elements=fields;
  get('#order-filters').reportValidity=()=>true;
  get('#order-sort').value='order';get('#order-direction').value='DESC';
  const results = get('#order-result-table');
  let html='',checks=[],tableRows=[],pagers=[];
  const header=node(),table={scrollLeft:0};
  Object.defineProperty(results,'innerHTML',{get:()=>html,set:value=>{
    html=value;
    checks=[...value.matchAll(/data-select-order="(\d+)"/g)].map(m=>{
      const row={...node(),dataset:{eid:m[1]}};
      tableRows.push(row);
      return {...node(),dataset:{selectOrder:m[1]},closest:()=>row};
    });
    pagers=[...value.matchAll(/data-order-page="(\d+)"/g)].map(m=>({...node(),dataset:{orderPage:m[1]}}));
  }});
  results.replaceChildren=()=>{html='';checks=[];tableRows=[];pagers=[];};
  results.querySelector=selector=>selector==='[data-select-order-page]'?(checks.length?header:null):
    selector==='.order-table-scroll'?table:selector==='[data-open-order]'?node():null;
  results.querySelectorAll=selector=>selector==='[data-select-order]'?checks:selector==='tr[data-eid]'?tableRows:
    selector==='[data-order-page]'?pagers:[];
  context.URLSearchParams=URLSearchParams;
  context.permissions=()=>true;
  context.pageHeading=()=>'<h1>Orders</h1>';
  context.formatCount=String;
  context.dateLabel=context.dateTimeLabel=value=>value||'—';
  context.financeMoney=value=>'$'+value.toFixed(2);
  context.statusBadge=value=>value;
  context.ticketPrintBadge=()=>'';
  context.confirm=()=>true;
  let getAll=async()=>({rows,total:rows.length});
  context.jget=async url=>{
    if(url==='/api/filters')return{};
    if(url.startsWith('/api/orders/status-selection?'))return getAll(url);
    const p=new URL(url,'http://fixture.test').searchParams;
    const filtered=p.get('q')==='one'?rows.slice(0,1):rows;
    const page=Number(p.get('page')||1),pageSize=50;
    return{rows:filtered.slice((page-1)*pageSize,page*pageSize),total:filtered.length,page,pageSize};
  };
  const posts=[];
  context.jpost=async(url,body)=>{posts.push({url,body});return{updated:body.orders.length,unchanged:0,status:body.status};};
  return{context,get,fields,rows,header,checks:()=>checks,pagers:()=>pagers,posts,setAll:fn=>{getAll=fn;}};
}
const bulkTick=()=>new Promise(resolve=>setImmediate(resolve));

test("Orders defers filter choices and previews Back only until fresh rows arrive",async()=>{
  const f=bulkOrdersFixture(), c=f.context;
  c.window={scrollY:0,scrollTo(){}};
  c.innerHeight=900;
  const heading=f.get('#order-results-title');
  heading.getBoundingClientRect=()=>({top:20,bottom:40});
  let filters=0,back,resolve;
  const read=c.jget;
  c.jget=async url=>{if(url==='/api/filters')filters++;return read(url);};
  c.openOrder=async (eid,goBack)=>{back=goBack;};
  await c.renderOrders();
  assert.equal(filters,0);
  const panel=f.get('#order-search-panel');
  panel.open=true;
  panel.ontoggle();
  panel.ontoggle();
  assert.equal(filters,1);
  panel.open=false;
  panel.ontoggle();
  await f.get('#order-result-table').querySelectorAll('tr[data-eid]')[0].onclick();
  c.jget=()=>new Promise(done=>{resolve=done;});
  const pending=back();
  assert.match(f.get('#order-result-table').innerHTML,/B-1/);
  assert.match(f.get('#order-result-count').textContent,/Refreshing/);
  assert.equal(f.header.disabled,true);
  resolve({rows:[{...f.rows[0],increment_id:"UPDATED"}],total:1,page:1,pageSize:50});
  await pending;
  assert.match(f.get('#order-result-table').innerHTML,/UPDATED/);
  assert.equal(f.header.disabled,false);
  vm.runInContext('orderWriteVersion++',c);
  const afterWrite=back();
  assert.equal(f.get('#order-result-table').innerHTML,'');
  resolve({rows:[],total:0,page:1,pageSize:50});
  await afterWrite;
});

test("Print options ignore detached tickets and preserve receipt warnings",async()=>{
  const {context:c}=loadApp(), notice={};
  c.terminalPrint.hasReceipt=()=>false;
  const panel={isConnected:true,innerHTML:'',querySelectorAll:()=>[]};
  c.jget=async()=>({invoice:true,receipt_status:"uncertain"});
  const old=c.loadOrderPrints({},123,null,null,true,panel,notice);
  panel.isConnected=false;
  await old;
  assert.equal(panel.innerHTML,"");
  panel.isConnected=true;
  await c.loadOrderPrints({},456,null,null,true,panel,notice);
  assert.match(panel.innerHTML,/456\/invoice/);
  assert.match(notice.textContent,/unconfirmed/);
});

test("Only transient session errors get one startup retry",async()=>{
  const c=vm.createContext({setTimeout:fn=>fn()});
  vm.runInContext(readFileSync(path.join(__dirname,"../app/static/staff.js"),"utf8"),c);
  for(const [status,expected] of [[500,2],[503,2],[401,1],[403,1],[409,1]]){
    let calls=0;
    c.jget=async()=>{calls++;throw Object.assign(Error("failed"),{status});};
    await assert.rejects(c.readStaffSession(),/failed/);
    assert.equal(calls,expected);
  }
});

test('Orders page preserves selection through pagination, selects all matches and submits only selected IDs',async()=>{
  const f=bulkOrdersFixture();await f.context.renderOrders();
  f.header.checked=true;f.header.onchange();
  assert.equal(f.get('#order-selection-count').textContent,'50 selected across pages');
  f.pagers().find(b=>b.dataset.orderPage==='2').onclick();await bulkTick();
  assert.equal(f.get('#order-selection-count').textContent,'50 selected across pages');
  const check=f.checks()[0];let stopped=false;
  check.onclick({stopPropagation(){stopped=true;}});check.checked=true;check.onchange();
  assert.equal(stopped,true);
  assert.equal(f.get('#order-selection-count').textContent,'51 selected across pages');
  await f.get('#order-select-all').onclick();
  assert.equal(f.get('#order-selection-count').textContent,'125 selected across pages');
  check.checked=false;check.onchange();
  const status=f.get('#order-bulk-status');status.value='In Progress';status.onchange();
  f.context.confirm=()=>false;
  await f.get('#order-bulk-status-form').onsubmit({preventDefault(){}});
  assert.equal(f.posts.length,0);
  f.context.confirm=()=>true;
  await f.get('#order-bulk-status-form').onsubmit({preventDefault(){}});
  assert.equal(f.posts.length,1);
  assert.equal(f.posts[0].url,'/api/orders/bulk-status');
  assert.equal(f.posts[0].body.orders.length,124);
  assert.equal(f.posts[0].body.orders.some(o=>o.entity_id===51),false);
  assert.equal(f.get('#order-selection-count').textContent,'0 selected');
  assert.match(f.get('#order-bulk-feedback').textContent,/124 orders updated/);
});

test('payment review in Orders is read-only, explains receipt checks and clears with the filters', async () => {
  const f = bulkOrdersFixture();
  f.rows[0].payment_method_print = "Voucher <shop>";
  await f.context.renderOrders();
  f.fields.payment_review.value = "missing";
  f.get("#order-filters").onsubmit({preventDefault() {}});
  await bulkTick();
  assert.equal(f.context.filterParams().get("payment_review"), "missing");
  assert.match(f.get("#order-active-filters").innerHTML, /Verify each payment/);
  assert.match(f.get("#order-result-table").innerHTML, /Voucher &lt;shop&gt;/);
  f.get("#order-clear-filters").onclick();
  await bulkTick();
  assert.equal(f.context.filterParams().has("payment_review"), false);
  assert.doesNotMatch(f.get("#order-active-filters").innerHTML, /Verify each payment/);
  assert.equal(f.posts.length, 0);
});

test('narrowing Orders to a card clears the previous mixed selection and keeps leading zeroes', async () => {
  const f = bulkOrdersFixture();
  f.context.activeStaff = {admin: true};
  await f.context.renderOrders();
  const filters = f.get('#order-active-filters');
  const toggle = {dataset: {cardQuery: 'card:0012'}};
  filters.querySelectorAll = () => [toggle];
  f.fields.q.value = '0012';
  f.get('#order-filters').onsubmit({preventDefault() {}});
  await bulkTick();
  assert.match(filters.innerHTML, /data-card-query="card:0012"/);
  f.header.checked = true;
  f.header.onchange();
  await toggle.onclick();
  assert.equal(f.fields.q.value, 'card:0012');
  assert.match(filters.innerHTML, /data-card-query="0012"/);
  assert.equal(f.get('#order-selection-count').textContent, '0 selected');
});

test('filter changes discard stale select-all responses and clear the selected scope',async()=>{
  const f=bulkOrdersFixture();await f.context.renderOrders();
  f.header.checked=true;f.header.onchange();
  let finish;f.setAll(()=>new Promise(resolve=>{finish=resolve;}));
  const pending=f.get('#order-select-all').onclick();
  f.fields.q.value='one';f.get('#order-filters').onsubmit({preventDefault(){}});await bulkTick();
  finish({rows:f.rows,total:f.rows.length});await pending;
  assert.equal(f.get('#order-selection-count').textContent,'0 selected');
  assert.equal(f.get('#order-select-all').textContent,'Select all 1 matching orders');
  assert.equal(f.checks().length,1);
  assert.equal(f.get('#order-apply-status').disabled,true);
});

test('bulk submit prevents duplicate requests and retains selection after a rejected save',async()=>{
  const f=bulkOrdersFixture();await f.context.renderOrders();
  f.header.checked=true;f.header.onchange();
  f.get('#order-bulk-status').value='In Progress';f.get('#order-bulk-status').onchange();
  let reject,calls=0;
  f.context.jpost=()=>{calls++;return new Promise((resolve,failed)=>{reject=failed;});};
  const first=f.get('#order-bulk-status-form').onsubmit({preventDefault(){}});
  await f.get('#order-bulk-status-form').onsubmit({preventDefault(){}});
  assert.equal(calls,1);
  assert.equal(f.get('#order-apply-status').disabled,true);
  reject(new Error('No orders updated. Order changed.'));await first;
  assert.equal(f.get('#order-selection-count').textContent,'50 selected across pages');
  assert.match(f.get('#order-bulk-feedback').textContent,/No orders updated/);
  assert.equal(f.get('#order-refresh-selection').disabled,false);
});


test("editing a selected sender retains the buyer and reviews only changed contact fields", async () => {
  const {context, section, nodes, flush} = senderMatchFixture();
  await flush();
  const baseline = JSON.parse(JSON.stringify(context.senderCustomerProfile()));
  context.selected = {customer_id:90,name:"Jordan Example",record_revision:"current",intakeBaseline:baseline};
  vm.runInContext("cust = selected", context);
  nodes.get("f-sender-phone").value = "8035550999";
  section.input();
  assert.equal(vm.runInContext("cust.customer_id", context),90);
  assert.equal(section.customerMatches.issue(),"");
  assert.deepEqual(JSON.parse(JSON.stringify(context.customerProfileChanges())),{phone:"8035550999"});
  const choices = new Map(["update","order","cancel"].map(choice => [choice,{dataset:{choice}}]));
  let dialog, cancel;
  context.document.body = {append(value) {dialog=value;}};
  context.document.createElement = () => ({setAttribute(){}, addEventListener(type, handler) {if(type==="cancel")cancel=handler;},
    querySelectorAll: () => [...choices.values()],showModal(){},close(){},remove(){}});
  let pending = context.reviewCustomerUpdate();
  assert.match(dialog.innerHTML,/Update the customer record/);
  assert.match(dialog.innerHTML,/8035550999/);
  choices.get("update").onclick();
  const accepted = await pending;
  assert.equal(accepted.customer_update.expected_revision,"current");
  assert.equal(accepted.customer_update.fields.phone,"8035550999");
  pending = context.reviewCustomerUpdate();choices.get("order").onclick();
  assert.equal(Object.keys(await pending).length,0);
  pending = context.reviewCustomerUpdate();cancel({preventDefault(){}});
  assert.equal(await pending,null);
});

test("cash tender shows live change, validates short cash and never adds change to payment", () => {
  const {context} = loadApp();
  const events = {}, output = {}, label = {querySelector:()=>output};
  const method = {value:"cash",addEventListener(type, fn){events.method=fn;}};
  const input = {value:"50",closest:()=>label,addEventListener(type,fn){events.input=fn;},setCustomValidity(value){this.error=value;}};
  let applied = 40;
  context.bindCashTender(method,input,()=>applied);
  assert.equal(output.textContent,"Change expected: $10.00");
  assert.equal(context.cashPaymentData("cash",input,40).cash_received,"50.00");
  assert.equal(Object.keys(context.cashPaymentData("cash",input,40)).length,1);
  applied = 12.35;events.input();
  assert.equal(output.textContent,"Change expected: $37.65");
  input.value="10";events.input();
  assert.match(input.error,/less than/);
  assert.throws(()=>context.cashPaymentData("cash",input,40),/less than/);
  input.value="";events.input();
  assert.equal(output.textContent,"Change expected: $0.00");
  method.value="credit_card";events.method();
  assert.equal(label.hidden,true);assert.equal(input.disabled,true);assert.equal(input.error,"");
  assert.equal(Object.keys(context.cashPaymentData("check",input,40)).length,0);
  assert.match(context.cashTenderFields("cash"),/name="cash_received"/);
  assert.match(context.cashTenderSummary({cash_received_cents:5000,cash_change_cents:1000}),/Cash received \$50.00.*Change \$10.00/);
});

test('receiving florist popup selects a shop, filters all results and closes without changing selection on Escape', () => {
  const nodes = new Map();
  const make = () => ({value:'',children:[],textContent:'',setAttribute(name,value){this[name]=value;},
    append(...children){this.children.push(...children);},replaceChildren(){this.children=[];}});
  let dialog, closed = 0, selected;
  const document = {body:{append(value){dialog=value;}},createElement(tag){
    if(tag !== 'dialog') return make();
    const events = {};
    return {open:false,setAttribute(){},querySelector(selector){if(!nodes.has(selector))nodes.set(selector,make());return nodes.get(selector);},
      addEventListener(name,fn){events[name]=fn;},showModal(){this.open=true;},remove(){this.removed=true;},
      close(){this.open=false;events.close?.();}};
  }};
  const context = vm.createContext({document});
  vm.runInContext(readFileSync(path.join(__dirname,'../app/static/wire-out.js'),'utf8'),context);
  const florists = [{id:'1',name:'<Garden & Gate>',city:'Orangeburg',state:'SC',phoneNumber:'8035550100'},
    {id:'2',name:'Second Shop',preferred:true}];
  context.openWireFloristPicker(florists,'2',value=>{selected=value;},()=>closed++,()=>{});
  assert.equal(dialog.open,true);
  const buttons = nodes.get('[data-choices]').children;
  assert.equal(buttons.length,2);
  assert.equal(buttons[0].textContent,'<Garden & Gate> · Orangeburg · SC · 8035550100');
  assert.equal(buttons[1]['aria-pressed'],'true');
  nodes.get('[data-filter]').value='8035550100';nodes.get('[data-filter]').oninput();
  assert.equal(nodes.get('[data-choices]').children.length,1);
  nodes.get('[data-choices]').children[0].onclick();
  assert.equal(selected.id,'1');assert.equal(dialog.open,false);assert.equal(closed,1);
  nodes.get('[data-filter]').value='';
  context.openWireFloristPicker(florists,'1',value=>{selected=value;},()=>closed++,()=>{});
  // Escape invokes the native dialog close behavior; there is no cancelled selection callback.
  dialog.close();
  assert.equal(selected.id,'1');assert.equal(closed,2);assert.equal(dialog.removed,true);
});

test('cached florist popup cancellation preserves the chosen florist and changes invalidate it', async () => {
  const f = wireRoutingFixture();
  let choose, cancel, count = 0;
  f.context.openWireFloristPicker = (choices,selected,onChoose,onClose) => {
    count++;choose = value => {onChoose(value);onClose();};cancel=onClose;
    return {close:onClose,setChoices(){},setStatus(){}};
  };
  await f.nodes.search.onclick();
  choose({id:'150',name:'Florist 150'});
  assert.equal(f.controller.value().florist_id,'150');
  await f.nodes.search.onclick();
  cancel();
  assert.equal(count,2);assert.equal(f.controller.value().florist_id,'150');
  f.setAddress({postal:'29201'});f.controller.refresh();
  assert.equal(f.controller.value().florist_id,undefined);
});

test('a manual delivery fee remains editable when a pending route quote returns', async () => {
  const {context}=loadApp(), nodes=new Map();
  context.document.querySelector=selector=>{
    if(!nodes.has(selector))nodes.set(selector,{isConnected:true,value:'',readOnly:false});
    return nodes.get(selector);
  };
  context.isLocalDelivery=()=>true;context.completeDeliveryAddress=()=>true;
  context.intakeAddressValues=()=>({street:'20 Recipient Street',city:'Example',state:'SC',postal:'29115'});
  context.setOrderSaveDisabled=()=>{};context.routeRequired=()=>true;
  context.wireOutSuggestion=()=>{};context.clearTimeout=()=>{};context.taxPreview=()=>{};
  let resolve;
  context.jpost=()=>new Promise(done=>{resolve=done;});
  const pending=context.refreshDeliveryRoute();
  nodes.get('#f-delivery') || context.document.querySelector('#f-delivery');
  nodes.get('#f-delivery').value='4.25';
  vm.runInContext('deliveryFeeOverride = true',context);
  resolve({charge:10,token:'signed-route',one_way_miles:1,round_trip_miles:2,requires_override:false});
  await pending;
  assert.equal(nodes.get('#f-delivery').value,'4.25');
  assert.equal(nodes.get('#f-delivery').readOnly,false);
  assert.match(nodes.get('#delivery-fee-status').textContent,/Manual delivery fee.*\$10.00/);
  assert.equal(nodes.get('#delivery-fee-reset').hidden,false);
  vm.runInContext('deliveryFeeOverride = false',context);
  context.jpost=async()=>({charge:12,token:'new-signed-route',one_way_miles:1,round_trip_miles:2,requires_override:false});
  await context.refreshDeliveryRoute();
  assert.equal(nodes.get('#f-delivery').value,'12.00');
  assert.equal(nodes.get('#f-delivery').readOnly,false);
  assert.equal(nodes.get('#delivery-fee-status').hidden,true);
});

test("customer profile editor escapes contacts and includes independent home/cell and saved addresses", () => {
  const {context} = loadApp();
  const html = context.customerProfileEditorMarkup({name:'<script>bad</script>', email:'" onfocus="bad',
    phone_home:'8035550100', phone_cell:'8035550200', shipping_raw:'</textarea><script>bad</script>'});
  assert.doesNotMatch(html, /<script>|onfocus="bad/);
  for (const key of ['name','company','email','phone','phone_home','phone_cell','street','city','state','zip','country','shipping_raw','attention','billing_raw','fax','grp','since','dob','gender','vat','confirmed','account_lock']) {
    assert.ok(html.includes(`name="${key}"`), key);
  }
  assert.match(html, /&lt;\/textarea&gt;/);
});

function profileEditorApp() {
  const {context} = loadApp();
  const profile={customer_id:7,record_revision:'saved-revision',name:'Saved Buyer',email:'old@example.test',street:'10 Road'};
  const elements=Object.fromEntries(['name','company','email','phone','phone_home','phone_cell','street','city','state','zip','country','shipping_raw','attention','billing_raw','fax','grp','since','dob','gender','vat','confirmed','account_lock']
    .map(key=>[key,{value:profile[key]||'',focus(){}}]));
  const cancel={},error={},submit={};
  const controls=[...Object.values(elements),cancel,submit];
  const form={elements,reportValidity:()=>true,querySelectorAll:()=>controls};
  const handlers={};
  const dialog={setAttribute(){},addEventListener:(name,handler)=>handlers[name]=handler,
    querySelector:selector=>selector==='form'?form:selector==='[data-profile-error]'?error:cancel,
    showModal(){this.open=true;},close(){this.open=false;},remove(){this.removed=true;}};
  const opener={isConnected:true,focus(){this.focused=true;}};
  context.document.createElement=()=>dialog;
  context.document.body={append(){}};
  context.jget=async()=>profile;
  context.toast=()=>{};
  return {context,profile,elements,controls,form,error,dialog,opener,handlers};
}

test("profile save submits only changed contacts with the reviewed revision and refreshes on success", async () => {
  const ui=profileEditorApp();let sent,refresh=0,finish;
  ui.context.jpost=(url,body)=>{sent={url,body};return new Promise(resolve=>finish=resolve);};
  await ui.context.openCustomerProfileEditor(7,()=>refresh++,ui.opener);
  ui.elements.attention.value='Accounts Payable';
  ui.elements.phone_cell.value='8035550100';
  const saving=ui.form.onsubmit({preventDefault(){}});
  assert.equal(sent.url,'/api/customer/7/profile');
  assert.equal(sent.body.expected_revision,'saved-revision');
  assert.equal(JSON.stringify(sent.body.fields),JSON.stringify({attention:'Accounts Payable',phone_cell:'8035550100'}));
  assert.ok(ui.controls.every(control=>control.disabled));
  ui.handlers.cancel({preventDefault(){}});
  assert.equal(ui.dialog.open,true);
  finish({ok:true});await saving;
  assert.equal(refresh,1);assert.equal(ui.dialog.removed,true);assert.equal(ui.opener.focused,true);
});

test("conflicting profile edits retain typed values, show errors, and cancel without a write", async () => {
  const ui=profileEditorApp();let calls=0;
  ui.context.jpost=async()=>{calls++;throw new Error('Profile changed. Reopen the editor.');};
  await ui.context.openCustomerProfileEditor(7,()=>assert.fail('Must not refresh a failed save'),ui.opener);
  ui.elements.name.value='Typed correction';
  await ui.form.onsubmit({preventDefault(){}});
  assert.equal(ui.dialog.open,true);assert.match(ui.error.textContent,/Profile changed/);
  assert.equal(ui.elements.name.value,'Typed correction');assert.ok(ui.controls.every(control=>!control.disabled));
  ui.handlers.cancel({preventDefault(){}});
  assert.equal(ui.dialog.removed,true);assert.equal(calls,1);
  const untouched=profileEditorApp();
  untouched.context.jpost=async()=>assert.fail('No changes must not write');
  await untouched.context.openCustomerProfileEditor(7,()=>{},untouched.opener);
  await untouched.form.onsubmit({preventDefault(){}});
  assert.equal(untouched.dialog.removed,true);
});

test("legacy collection navigation opens the due home but account shortcuts and retail keep their payment flow", async () => {
  const {context}=loadApp();const opened=[];
  context.pendingCollection=null;context.retailWorkflowMode=null;
  context.renderReports=async()=>opened.push('due');context.renderCollection=async()=>opened.push('payment');
  await context.show('collections');
  assert.equal(vm.runInContext('state.tab',context),'ledger-receivables');
  context.pendingCollection={account:'customer:7'};
  await context.show('collections');
  assert.equal(vm.runInContext('state.tab',context),'collections');
  context.pendingCollection=null;context.retailWorkflowMode='house-payment';
  await context.show('collections');
  assert.deepEqual(opened,['due','payment','payment']);
});

test("proposal wizard walks through type, customer and venue without losing entered information", async () => {
  const {context,view}=loadApp(), nodes=new Map(), calls=[], steps=["type","customer","venue"].map(name=>({dataset:{pnStep:name},hidden:name!=="type"}));
  const types=["event","wedding"].map(name=>({dataset:{pnType:name}}));
  const backs=["type","customer"].map(name=>({dataset:{pnGo:name}}));
  function node(selector) {if(!nodes.has(selector)) nodes.set(selector,{value:"",hidden:false,disabled:false,isConnected:false,replaceChildren(){}});return nodes.get(selector);}
  context.document.querySelector=selector=>selector==="#view"?view:node(selector);
  context.document.querySelectorAll=selector=>({"[data-pn-step]":steps,"[data-pn-type]":types,"[data-pn-go]":backs})[selector]||[];
  context.jget=async()=>({templates:{event:{},wedding:{}}});
  context.proposalTermsFields=()=>""; context.proposalTermsValues=()=>({}); context.proposalDepositValue=()=>null;
  let selectCustomer, nameChanged;
  context.bindProposalDeposit=()=>{}; context.bindProposalCustomerLookup=(name,phone,results,select,onName)=>{selectCustomer=select;nameChanged=onName;}; context.toast=()=>{};
  context.jpost=async(url,body)=>{calls.push({url,body});return {ok:true,entity_id:42};};
  await context.renderNewProposal();
  assert.match(view.innerHTML,/General Event/);assert.match(view.innerHTML,/Wedding/);
  types[1].onclick();assert.equal(steps[1].hidden,false);assert.equal(node("#pn-role-wrap").hidden,false);
  assert.doesNotMatch(view.innerHTML,/pn-customer-mode/);
  node("#pn-customer-name").value="Sample Client";node("#pn-customer-next").onclick();assert.equal(steps[2].hidden,false);
  node("#pn-title").value="Sample Wedding";node("#pn-venue").value="Example Hall";node("#pn-venue-state").value="SC";
  node("#pn-role").value="Bride";backs[1].onclick();assert.equal(steps[1].hidden,false);node("#pn-customer-next").onclick();
  await node("#pn-save").onclick({currentTarget:node("#pn-save")});
  assert.equal(calls.length,1);assert.equal(calls[0].body.type,"wedding");assert.equal(calls[0].body.customer_role,"Bride");
  assert.equal(calls[0].body.venue.state,"SC");assert.equal(calls[0].body.new_customer.name,"Sample Client");
  selectCustomer({customer_id:7,name:"Existing Client",street:"1 Main\nSuite 3",city:"Orangeburg",state:"SC",phone:"8035550100"});
  assert.equal(node("#pn-customer-street").value,"1 Main");assert.equal(node("#pn-customer-state").value,"SC");
  assert.equal(node("#pn-customer-address2").value,"Suite 3");
  node("#pn-customer-phone").value="8035559999";
  await node("#pn-save").onclick({currentTarget:node("#pn-save")});
  assert.equal(calls[1].body.customer_id,7);assert.equal(calls[1].body.customer_details.phone,"8035559999");
  assert.equal(calls[1].body.new_customer,undefined);
  node("#pn-customer-name").value="Different Client";nameChanged();
  await node("#pn-save").onclick({currentTarget:node("#pn-save")});
  assert.equal(calls[2].body.new_customer.name,"Different Client");assert.equal(calls[2].body.customer_id,undefined);
  types[0].onclick();assert.equal(node("#pn-role-wrap").hidden,true);
});

test("proposal email prepares automatically and retries the same request after an interrupted send", async () => {
  const {context} = loadApp(), nodes = new Map(), calls = [];
  const dialog = {open:false, events:{}, showModal(){this.open=true;}, close(){this.open=false;this.events.close?.();}, addEventListener(name, fn){this.events[name]=fn;}};
  function node(selector) {if (!nodes.has(selector)) nodes.set(selector, {value:"", textContent:"", disabled:false, validity:{valid:true}}); return nodes.get(selector);}
  context.document.querySelector = selector => selector === "#p-email-dialog" ? dialog : selector === "#p-email-review" ? null : node(selector);
  context.uniquePaymentKey = () => "a".repeat(32);
  let attempt=0;
  context.jpost = async (url,body) => {calls.push({url,body}); if(url.endsWith("/preview")) return {rows:[{email:body.recipient_email}],digest:"verified"};
    if(++attempt===1) throw new Error("Network interrupted"); return {sent:["proposal:7"],failed:[],uncertain:[],not_attempted:[],skipped:[]};};
  context.bindProposalEmail(7);
  assert.doesNotMatch(source, /id="p-email-review"/);
  node("#p-email-address").value="client@example.test";
  const preparing = node("#p-email").onclick();
  assert.equal(node("#p-email-send").disabled,true);
  await preparing;
  assert.equal(calls[0].url,"/api/proposal/7/email/preview");
  assert.equal(calls[0].body.recipient_email,"client@example.test");
  assert.equal(node("#p-email-send").disabled,false);
  await node("#p-email-send").onclick();
  assert.match(node("#p-email-status").textContent,/Network interrupted/);
  await node("#p-email-send").onclick();
  assert.equal(calls.length,3);assert.deepEqual(calls[1],calls[2]);
  assert.match(node("#p-email-status").textContent,/accepted by the email server/);
  assert.equal(node("#p-email-send").disabled,true);
});

test("quick proposal status saves only the status and restores the selection if saving fails", async () => {
  const {context}=loadApp(), nodes=new Map(), calls=[];
  function node(selector){if(!nodes.has(selector))nodes.set(selector,{value:"",disabled:false,innerHTML:"",textContent:""});return nodes.get(selector);}
  context.document.querySelector=selector=>node(selector);
  context.jpost=async(url,body,method)=>{calls.push({url,body,method}); if(body.status==="200")throw Error("Save failed");};
  const proposal={status:1,status_names:{"1":"Send Estimate","102":"Proposal Sent","200":"Cancelled"}};
  context.bindProposalStatus(7,proposal);
  const control=node("#p-quick-status");control.value="102";
  await control.onchange({currentTarget:control});
  assert.equal(proposal.status,102);assert.equal(node("#pe-status").value,"102");
  assert.deepEqual(JSON.parse(JSON.stringify(calls[0].body)),{status:"102"});
  control.value="200";await control.onchange({currentTarget:control});
  assert.equal(control.value,"102");assert.equal(proposal.status,102);assert.match(node("#p-quick-status-result").textContent,/Save failed/);
});

test("proposal pricing checks original totals against saved item cents, separate charges and exact tax", () => {
  const {context} = loadApp();
  const p = {pricing_review:{revision:"v1", subtotal_cents:100001}, subtotal:900, total_paid_amount:50};
  const rows = [{label:" Delivery ", amount:"20.10"}, {label:"Setup", amount:"15"}];
  const request = context.proposalPricingRequest(p, rows, "50.01", "$1,085.12");
  assert.deepEqual(JSON.parse(JSON.stringify(request)), {
    revision:"v1", charges:[{label:"Delivery", amount_cents:2010}, {label:"Setup", amount_cents:1500}],
    tax_cents:5001, total_cents:108512,
  });
  assert.throws(() => context.proposalPricingRequest(p, rows, "50", "1085.12"), /\$1,085\.11/);
  assert.throws(() => context.proposalPricingRequest(p, [], "1001", "2001.01"), /Tax cannot/);
  assert.throws(() => context.proposalPricingRequest(p, [{label:" ", amount:"10"}], "0", "1010.01"), /name/);
  assert.throws(() => context.proposalPricingRequest(p, [{label:"Setup", amount:"0"}], "0", "1000.01"), /positive/);
  for (const tax of ["", "-1", "1.001", "2e2", "1,01", "1000000", "NaN"])
    assert.throws(() => context.proposalPricingRequest(p, [], tax, "1000.01"), /dollars and cents/);
  assert.equal(context.proposalPricingRequest(p, [], ".09", "1000.10").total_cents, 100010);
  p.total_paid_amount = 1000.02;
  assert.throws(() => context.proposalPricingRequest(p, [], "0", "1000.01"), /payments already applied/);
});

test("proposal pricing review compares totals before saving, keeps entries on Back and blocks stale retries", async () => {
  const {context} = loadApp();
  const calls = [], fields = {tax:{value:"1.15",focus(){}},total:{value:"30.00"}};
  const nodes = {form:{elements:fields}, table:{focus(){}},
    "[data-charges]":{children:[],append(row){this.children.push(row);}}};
  const dialog = {setAttribute(){},querySelector:key=>nodes[key] ||= {},showModal(){this.open=true;},close(){this.open=false;}};
  const row = {button:{}, "[name=label]":{}, "[name=amount]":{}, querySelector(key){return this[key];}};
  context.document.createElement = tag => tag==="dialog" ? dialog : row;
  const button = {isConnected:true,closest:()=>({append:e=>assert.equal(e,dialog)})};
  const p = {title:"Sample",grand_total:41.00,pricing_review:{revision:"v2",item_count:3,subtotal_cents:2300},
    contract:{reviewed_pricing:{charges:[{label:"Delivery & <setup>",amount_cents:585}]}}};
  let finish;
  context.jpost = async (url,body) => {
    calls.push({url,body});
    return new Promise((_, reject) => {finish=reject;});
  };
  context.reviewProposalPricing(button, -7, p);
  assert.equal(dialog.open, true);
  assert.equal(row["[name=amount]"].value, "5.85");
  nodes.form.onsubmit({preventDefault(){}});
  assert.equal(nodes.form.hidden, true);
  assert.match(nodes.table.innerHTML, /Current total.*\$41\.00/);
  assert.match(nodes.table.innerHTML, /Delivery &amp; &lt;setup&gt;.*\$5\.85/);
  assert.match(nodes.table.innerHTML, /New total.*\$30\.00/);
  nodes["[data-back]"].onclick();
  assert.equal(nodes.form.hidden, false);
  assert.equal(fields.tax.value, "1.15");
  fields.total.value="30.01";
  nodes.form.onsubmit({preventDefault(){}});
  assert.match(nodes['[role="alert"]'].textContent, /add up/);
  await nodes["[data-save]"].onclick();
  assert.equal(calls.length,0);
  fields.total.value="30.00";
  nodes.form.onsubmit({preventDefault(){}});
  const saving = nodes["[data-save]"].onclick();
  await nodes["[data-save]"].onclick();
  assert.equal(calls.length,1);
  assert.equal(calls[0].url,"/api/proposal/-7/pricing");
  assert.equal(calls[0].body.revision, "v2");
  finish(Object.assign(new Error("Reopen proposal."), {status:409}));
  await saving;
  assert.equal(nodes['[role="alert"]'].textContent,"Reopen proposal.");
  assert.equal(nodes["[data-save]"].disabled,true);
  nodes["[data-cancel]"].onclick();
  assert.equal(dialog.open,false);
});

test("reviewed proposal charges appear for staff while only eligible event admins can review", async () => {
  const {context, view} = loadApp();
  const nodes = {"#view":view}, p = {source:"floranext",labor:15,subtotal:200,tax_amount:9.99,
    grand_total:234.99,total_paid_amount:35,contract:{reviewed_pricing:{charges:[{label:"Setup",amount_cents:2500}]}}};
  context.document.querySelector = key => key==="#p-pay-add" ? null : nodes[key] ||= {};
  context.document.querySelectorAll = () => [];
  context.statusBadge = () => "";
  context.bindProposalEmail = context.bindProposalStatus = context.bindProposalDeposit = () => {};
  context.renderProposalImages = context.renderProposalPayments = context.renderProposalSections = () => {};
  context.activeStaff = {admin:true};
  context.permissions = name => name==="events";
  context.jget = async () => p;
  await context.openProposal(7);
  assert.doesNotMatch(view.innerHTML,/Review pricing|>Labor<|id="pe-taxpct"|id="pe-labor"/);
  assert.match(view.innerHTML,/Setup<\/td>.*\$25\.00/);
  assert.match(view.innerHTML,/Tax<\/td>.*\$9\.99/);
  assert.match(view.innerHTML,/Proposal total<\/td>.*\$234\.99/);
  assert.match(view.innerHTML,/Balance due<\/td>.*\$199\.99/);
  p.pricing_review = {revision:"v3",item_count:2,subtotal_cents:20000};
  await context.openProposal(7);
  assert.match(view.innerHTML,/Review pricing/);
  context.activeStaff.admin = false;
  await context.openProposal(7);
  assert.doesNotMatch(view.innerHTML,/Review pricing/);
  assert.match(view.innerHTML,/Setup<\/td>.*\$25\.00/);
  p.source = "clone";
  p.contract = {};
  context.activeStaff.admin = true;
  context.permissions = () => false;
  await context.openProposal(-7);
  assert.doesNotMatch(view.innerHTML,/Review pricing/);
  assert.match(view.innerHTML,/Labor<\/td>.*\$15\.00/);
  assert.match(view.innerHTML,/id="pe-taxpct"/);
});

test("proposal customer suggestions reject stale lookups and select the clicked customer", async () => {
  const {context}=loadApp(), requests=[], picked=[], buttons=[];
  const name={value:""},phone={value:""},results={isConnected:true,textContent:"",replaceChildren(){buttons.length=0;},append(button){buttons.push(button);}};
  context.setTimeout=setTimeout;context.clearTimeout=clearTimeout;context.AbortController=AbortController;context.URLSearchParams=URLSearchParams;
  context.document.createElement=()=>({});
  context.jget=url=>new Promise(resolve=>requests.push({url,resolve}));
  let nameEdits=0;
  context.bindProposalCustomerLookup(name,phone,results,p=>picked.push(p),()=>nameEdits++);
  name.value="Sa";name.oninput();await new Promise(resolve=>setTimeout(resolve,180));
  phone.value="803";phone.oninput();await new Promise(resolve=>setTimeout(resolve,180));
  requests[0].resolve([{customer_id:1,name:"Stale Customer"}]);
  requests[1].resolve([{customer_id:2,name:"Chosen Customer",phone:"8035550100"}]);
  await new Promise(resolve=>setTimeout(resolve,0));
  assert.equal(buttons.length,1);assert.match(buttons[0].textContent,/Chosen Customer/);
  buttons[0].onclick();assert.equal(picked[0].customer_id,2);assert.equal(nameEdits,1);
});

test("order invoice email prepares automatically and retains the request when a response is lost", async () => {
  const {context}=loadApp(), nodes=new Map(), calls=[];
  const dialog={open:false,events:{},showModal(){this.open=true;},close(){this.open=false;this.events.close?.();},addEventListener(name,fn){this.events[name]=fn;}};
  function node(selector){if(!nodes.has(selector))nodes.set(selector,{value:"",textContent:"",disabled:false,validity:{valid:true}});return nodes.get(selector);}
  context.document.querySelector=selector=>selector==="#invoice-email-dialog"?dialog:node(selector);
  context.uniquePaymentKey=()=>"b".repeat(32);
  let sends=0;
  context.jpost=async(url,body)=>{calls.push({url,body});if(url.endsWith("/preview"))return {rows:[{email:body.recipient_email}],digest:"verified"};
    if(++sends===1)throw Error("Network interrupted");return {sent:["order-invoice:8"],uncertain:[],failed:[],not_attempted:[],skipped:[]};};
  context.bindDocumentEmail("invoice-email","/api/order/8/email-invoice","invoice");
  assert.doesNotMatch(source,/id="invoice-email-review"/);
  node("#invoice-email-address").value="client@example.test";
  const preparing=node("#invoice-email").onclick();
  assert.equal(node("#invoice-email-send").disabled,true);
  await preparing;
  assert.equal(node("#invoice-email-send").disabled,false);
  await node("#invoice-email-send").onclick();await node("#invoice-email-send").onclick();
  assert.deepEqual(calls[1],calls[2]);assert.equal(calls[2].url,"/api/order/8/email-invoice/send");
  assert.match(node("#invoice-email-status").textContent,/Invoice accepted/);
  assert.equal(node("#invoice-email-send").disabled,true);
});

test("receipt email uses the buyer, warns about an earlier receipt and only sends on confirmation", async () => {
  const {context} = loadApp(), nodes = new Map(), sent = [];
  function node(key) {
    if (!nodes.has(key)) nodes.set(key, {validity:{valid:true}, addEventListener(){}, showModal(){this.open=true;}});
    return nodes.get(key);
  }
  context.document.querySelector = node;
  context.uniquePaymentKey = () => "1".repeat(32);
  context.jpost = async (url, body) => {
    if (url.endsWith("/preview")) return {rows:[{email:"buyer@example.test",previous_receipt:{state:"queued"}}],digest:"checked"};
    sent.push({url,body});
    return {sent:["order-receipt:9"]};
  };
  context.bindDocumentEmail("receipt-email","/api/order/9/email-receipt","receipt");
  await node("#receipt-email").onclick();
  assert.equal(node("#receipt-email-address").value, "buyer@example.test");
  assert.equal(sent.length, 0);
  assert.match(node("#receipt-email-status").textContent, /already queued/);
  const send = node("#receipt-email-send");
  assert.equal(send.textContent, "Send another copy");
  await Promise.all([send.onclick(), send.onclick()]);
  assert.equal(sent.length, 1);
  assert.equal(sent[0].url, "/api/order/9/email-receipt/send");
  assert.equal(sent[0].body.digest, "checked");
  assert.match(node("#receipt-email-status").textContent, /Receipt accepted/);
});

test("invoice address changes invalidate old previews and never send automatically", async () => {
  const {context}=loadApp(), nodes=new Map(), requests=[];
  const node=key=>{
    if (!nodes.has(key)) nodes.set(key,{value:"",validity:{valid:true},addEventListener(){},showModal(){this.open=true;}});
    return nodes.get(key);
  };
  context.document.querySelector=node;
  let timer;
  context.setTimeout=fn=>{timer=fn;};
  context.clearTimeout=()=>{};
  context.uniquePaymentKey=()=>"key";
  context.jpost=(url,body)=>new Promise(resolve=>requests.push({url,body,resolve}));
  context.bindDocumentEmail("invoice-email","/invoice","invoice");
  const address=node("#invoice-email-address"), send=node("#invoice-email-send");
  address.value="first@example.test";
  const first=node("#invoice-email").onclick();
  address.value="second@example.test";
  address.oninput();
  const second=timer();
  requests[0].resolve({rows:[{email:"first@example.test"}],digest:"old"});
  await first;
  assert.equal(send.disabled,true);
  requests[1].resolve({rows:[{email:address.value}],digest:"new"});
  await second;
  assert.equal(send.disabled,false);
  assert.deepEqual(requests.map(r=>r.url),["/invoice/preview","/invoice/preview"]);
  const sent=send.onclick();
  assert.equal(requests[2].body.recipient_email,address.value);
  assert.equal(requests[2].body.digest,"new");
  requests[2].resolve({sent:["invoice"]});
  await sent;
});

test("statement selection prepares inline and only Send submits the latest batch", async () => {
  const {context}=loadApp(), fields=new Map(), calls=[], panel={};
  const node=key=>{
    if (!fields.has(key)) fields.set(key,{hidden:true,isConnected:true,options:[{}],replaceChildren(){},
      addEventListener(){},querySelector:node,closest:()=>panel});
    return fields.get(key);
  };
  const boxes=["a","b"].map(emailSelect=>({dataset:{emailSelect}}));
  const target={querySelector:node,querySelectorAll:key=>key==="[data-email-select]"?boxes:[]};
  let timer;
  context.setTimeout=fn=>{timer=fn;};
  context.clearTimeout=()=>{};
  context.uniquePaymentKey=()=>"batch-key";
  context.jpost=(url,body)=>new Promise(resolve=>calls.push({url,body,resolve}));
  context.bindStatementEmail(target,{rows:[{account_key:"a"},{account_key:"b"}]},"selected");
  const batch=node("#batch-email-dialog"), send=node("#batch-email-send");
  assert.equal(batch.hidden,true);
  boxes[0].checked=true;
  boxes[0].onchange();
  const first=timer();
  boxes[1].checked=true;
  boxes[1].onchange();
  const second=timer();
  calls[0].resolve({rows:[{account_key:"a"}],digest:"old"});
  await first;
  assert.equal(send.disabled,true);
  calls[1].resolve({rows:[{account_key:"a"},{account_key:"b"}],digest:"new"});
  await second;
  assert.equal(batch.hidden,false);
  assert.equal(send.disabled,false);
  assert.equal(calls.length,2);
  const sent=send.onclick();
  assert.equal(calls[2].url,"/api/receivables/email/send");
  assert.deepEqual([...calls[2].body.account_keys],["a","b"]);
  assert.equal(calls[2].body.digest,"new");
  calls[2].resolve({sent:["a","b"],failed:[],skipped:[],uncertain:[],not_attempted:[]});
  await sent;
  assert.equal(send.disabled,true);
  assert.equal(panel.inert,false);
  node("#batch-email-close").onclick();
  assert.equal(batch.hidden,true);
});

test("Today is the default even when wire service is available, with permission and deep link fallbacks", async () => {
  const nodes = new Map(), opened = [];
  const context = vm.createContext({
    $: key => {
      if (!nodes.has(key)) nodes.set(key, {dataset:{}, parentElement:{}, replaceChildren() {}});
      return nodes.get(key);
    },
    $$: () => [], Option: function(){}, location: {hash:""},
    matchMedia: () => ({addEventListener(){}}), syncSettingsNavigation(){},
    bindAdminNavigation(){}, loadWorkspaceBrand(){}, WORKSPACES:{orders:true},
    show: tab => opened.push(tab)
  });
  vm.runInContext(readFileSync(path.join(__dirname,"../app/static/staff.js"),"utf8"),context);
  context.bindDisplaySettings = () => {};
  const staff = {locations:[],permissions:["sell","orders"]};
  context.jget = async () => staff;
  await context.startStaffWorkspace();
  context.location.hash = "#orders";
  await context.startStaffWorkspace();
  staff.permissions = ["sell"];
  await context.startStaffWorkspace();
  // Web Orders is the first available workspace for a sell-only login.
  assert.deepEqual(opened,["today","orders","web-orders"]);
});

test("event staff can open Flowers/Supplies from the proposal list without admin access", async () => {
  const {context} = loadApp(), nodes = new Map();
  let opened = 0;
  context.activeStaff = {admin:false, permissions:["events"]};
  context.window = {ProposalComponents:{manage(){opened++;}}};
  context.document.querySelector = key => {
    if (!nodes.has(key)) nodes.set(key,{});
    return nodes.get(key);
  };
  context.actionButton = context.pageHeading = () => "";
  context.drawProposals = async () => {};
  await context.renderProposals();
  assert.match(nodes.get("#view").innerHTML,/id="p-manage-components">Flowers\/Supplies/);
  nodes.get("#p-manage-components").onclick();
  assert.equal(opened, 1);
});

test("editing an event item opens a populated dialog and saves to the existing item", async () => {
  const {context} = loadApp(), edit = {dataset:{iid:"9"},closest:()=>null,classList:{contains:()=>false},isConnected:true,getBoundingClientRect:()=>({top:100})};
  const controls = {}, fields = {namedItem:key=>fields[key],item:{},description:{},qty:{},price:{}};
  const form = {elements:fields,querySelector:key=>controls[key] ||= {}};
  const dialog = {setAttribute(){},querySelector:()=>form,showModal(){this.open=true;},close(){this.open=false;}};
  const recipe={lines:[],notes:"Internal",rates:{floral:"1.00",supply:"1.00",labor:"0.00"}};
  context.window={ProposalComponents:{bindRecipe:()=>()=>recipe}};
  const sections = {querySelectorAll:key=>key===".pi-edit, .pi-build"?[edit]:[],append(node){assert.equal(node,dialog);}};
  context.document.querySelector = key => key==="#p-sections"?sections:key==="#p-section-add"?{}:null;
  context.document.querySelectorAll = () => [];
  context.document.createElement = tag => {assert.equal(tag,"dialog");return dialog;};
  context.jget = async () => ({sections:[{id:1,name:"Flowers"}],items:[{id:9,section_id:1,name:"Roses",qty:2,price:5}]});
  const calls=[];
  context.jpost = async (url,body) => calls.push({url,body});
  context.toast = context.openProposal = () => {};
  await context.renderProposalSections(7,true,"event");
  edit.onclick();
  assert.equal(dialog.open,true);
  assert.equal(fields.item.value,"Roses");
  fields.qty.value="4";
  await form.onsubmit({preventDefault(){}});
  assert.equal(dialog.open,false);
  assert.equal(calls.length,1);
  assert.equal(calls[0].url,"/api/proposal/7/items/9");
  assert.equal(calls[0].body.qty,"4");
  assert.equal(calls[0].body.recipe,recipe);
});

test("component prices use per-line rounding, separate markups and percentage labor", () => {
  const window={};
  vm.runInNewContext(readFileSync(path.join(__dirname,"../app/static/proposal-components.js"),"utf8"),{window});
  const {guideline}=window.ProposalComponents;
  const rates={floral:"3.50",supply:"2.00",labor:"25.00"};
  const rose={type:"Floral",qty:"1",cost:"1.20"};
  assert.equal(guideline([rose],rates).total,525);
  const mixed=guideline([rose,{type:"Supply",qty:"0.50",cost:"2.01"}],rates);
  assert.equal(mixed.supply,101);
  assert.equal(mixed.supplies,202);
  assert.equal(mixed.labor,156);
  assert.equal(mixed.total,778);
  assert.equal(guideline([{...rose,cost:"0"}],rates).total,0);
});

function todaySelectionFixture() {
  const rows = [11,12,13].map(entity_id => ({entity_id,increment_id:"D"+entity_id,status_revision:"revision"+entity_id,
    order_type:entity_id === 12 ? "Phone / Pickup" : "Phone / Delivery",can_mark_delivered:entity_id !== 12}));
  const checks = rows.map(row => ({dataset:{todayCheck:String(row.entity_id)},closest:()=>({classList:{toggle(){}}})}));
  const editors = rows.map(row => ({isConnected:true,dataset:{todayOrderStatus:String(row.entity_id)},options:[{defaultSelected:true},{}]}));
  const all = {}, count = {}, submit = {isConnected:true}, filters = [{disabled:false}];
  const status = {value:"",options:[{value:"Taken/Delivered"}]}, apply = {isConnected:true};
  const elements = {"[data-today-all]":all,"[data-today-selected]":count,"[data-today-deliver]":submit,
    "[data-today-status]":status,"[data-today-apply]":apply};
  const list = {querySelector:key=>elements[key],querySelectorAll:key=>key==="[data-today-check]"?checks:editors};
  const calls = [], confirmations = [];
  const state = {approved:false,refreshed:0};
  const context = vm.createContext({
    confirm:message=>{confirmations.push(message);return state.approved;},
    jpost:async(url,body)=>{calls.push({url,body});return {updated:body.orders.length};},
    toast(){},
  });
  vm.runInContext(source.slice(source.indexOf("function createOrderSelection()"),source.indexOf("async function renderOrders(")),context);
  vm.runInContext(readFileSync(path.join(__dirname,"../app/static/workspaces.js"),"utf8"),context);
  context.bindTodaySelection(list,rows,"2026-12-15",filters,()=>{state.refreshed++;});
  return {rows,checks,editors,all,count,submit,filters,status,apply,calls,confirmations,state};
}

test("Today confirms only checked deliveries once, with their original revisions and displayed day", async () => {
  const {checks,all,count,submit,calls,confirmations,state} = todaySelectionFixture();
  assert.equal(submit.disabled,true);
  all.checked=true;all.onchange();
  assert.ok(checks.every(input=>input.checked));
  assert.equal(submit.disabled,true);
  checks[1].checked=false;checks[1].onchange();
  assert.equal(all.indeterminate,true);
  assert.equal(count.textContent,"2 of 3 selected");
  await submit.onclick();
  assert.equal(calls.length,0);
  assert.match(confirmations[0],/2 orders/);
  assert.doesNotMatch(confirmations[0],/D12/);
  assert.equal(submit.disabled,false);
  state.approved=true;
  await Promise.all([submit.onclick(),submit.onclick()]);
  assert.equal(calls.length,1);
  assert.equal(calls[0].url,"/api/orders/bulk-status");
  assert.deepEqual(JSON.parse(JSON.stringify(calls[0].body)),{
    delivery_day:"2026-12-15",status:"Taken/Delivered",
    orders:[{entity_id:11,status_revision:"revision11"},{entity_id:13,status_revision:"revision13"}],
  });
  assert.equal(state.refreshed,1);
});

test("Today applies a general status to mixed orders and disables navigation during the update", async () => {
  const {checks,all,submit,apply,status,calls,confirmations,state,filters,editors,rows} = todaySelectionFixture();
  rows[2].can_complete=false;
  all.checked=true;all.onchange();
  assert.ok(submit.disabled && apply.disabled && status.options[0].disabled);
  checks[2].checked=false;checks[2].onchange();
  assert.equal(status.options[0].disabled,false);
  status.value="In Progress";status.onchange();
  assert.equal(apply.disabled,false);
  state.approved=true;
  await Promise.all([apply.onclick(),apply.onclick()]);
  assert.equal(calls.length,1);
  assert.match(confirmations[0],/2 orders.*In Progress/);
  assert.match(confirmations[0],/December 15, 2026/);
  assert.ok(filters[0].disabled && editors.every(e=>e.disabled));
  assert.deepEqual(JSON.parse(JSON.stringify(calls[0].body)),{
    order_day:"2026-12-15",status:"In Progress",
    orders:[{entity_id:11,status_revision:"revision11"},{entity_id:12,status_revision:"revision12"}],
  });
  assert.equal(state.refreshed,1);
});

test("Today inline status always edits just one order, regardless of the checked rows", async () => {
  const {editors,all,calls,confirmations,state} = todaySelectionFixture();
  all.checked=true;all.onchange();
  const editor=editors[1];
  editor.value="Ready for Delivery";
  await editor.onchange();
  assert.equal(calls.length,0);
  assert.equal(editor.selectedIndex,0);
  assert.match(confirmations[0],/1 order.*Ready for Delivery/);
  assert.doesNotMatch(confirmations[0],/D11|D13/);
  state.approved=true;
  await editor.onchange();
  assert.deepEqual(JSON.parse(JSON.stringify(calls[0].body)),{
    order_day:"2026-12-15",status:"Ready for Delivery",orders:[{entity_id:12,status_revision:"revision12"}],
  });
});

test("Today keeps the active group through date navigation, retry, and Today reset", async () => {
  const calls=[], controls={}, list={querySelectorAll:()=>[]};
  const title={focus(){}}, pickup={dataset:{todayFilter:"pickups"},setAttribute(){}};
  const date={validity:{valid:true},stepUp(delta){
    const value=new Date(this.value+"T00:00Z");
    value.setUTCDate(value.getUTCDate()+delta);
    this.value=value.toISOString().slice(0,10);
  }};
  const retry={};
  const target={isConnected:true,querySelectorAll:()=>[pickup],querySelector:key=>({
    ".today-order-list":list,"#today-queue-title":title,"button":retry,
  })[key]||{}};
  controls["#today-content"]=target;
  controls["#today-date"]=date;
  let fail=false;
  const context=vm.createContext({
    activeStaff:{location:1},esc:String,mayOpen:()=>false,$:key=>controls[key]||={},
    jget:async url=>{calls.push(url);if(fail)throw Error("Offline");return {rows:[]};},
  });
  vm.runInContext(readFileSync(path.join(__dirname,"../app/static/workspaces.js"),"utf8"),context);
  context.businessDay=()=>"2028-03-01";
  await context.renderToday();
  pickup.onclick();
  await controls["#today-prev"].onclick();
  assert.match(calls.at(-1),/date=2028-02-29&all=1&scope=sales/);
  assert.equal(title.textContent,"Pickups");
  date.value="2028-12-31";await date.onchange();
  fail=true;await controls["#today-next"].onclick();
  fail=false;await retry.onclick();
  assert.match(calls.at(-1),/date=2029-01-01/);
  assert.equal(title.textContent,"Pickups");
  await controls["#today-reset"].onclick();
  assert.match(calls.at(-1),/date=2028-03-01/);
  assert.equal(title.textContent,"Pickups");
});

test("Today shows the scheduled date even when method and time are missing", async () => {
  const list = {querySelectorAll:()=>[]};
  const target = {isConnected:true, querySelectorAll:()=>[],
    querySelector:key=>key===".today-order-list" ? list : {}};
  const context = vm.createContext({
    activeStaff:{location:1}, esc:String, mayOpen:()=>false,
    $:key=>key==="#today-content" ? target : {},
    jget:async()=>({rows:[{entity_id:1,increment_id:"101",delivery_date:"2026-12-07",
      scheduled_delivery:"2026-12-07 00:00:00",order_type:null,channel_suffix:null}]})
  });
  vm.runInContext(readFileSync(path.join(__dirname,"../app/static/workspaces.js"),"utf8"),context);
  await context.renderToday();
  assert.match(list.innerHTML,/Dec 7, 2026/);
  assert.match(list.innerHTML,/Method not recorded/);
  assert.match(list.innerHTML,/Time not set/);
  assert.doesNotMatch(list.innerHTML,/12:00 AM/);
  const mode = context.fulfillmentMode;
  assert.equal(mode({channel_suffix:" PU-HA "}),"Pickup");
  assert.equal(mode({order_type:"Phone / Pick-up"}),"Pickup");
  assert.equal(mode({order_type:"Phone / Delivery",channel_suffix:"Wire Out-HA"}),"Wire Out");
  assert.equal(mode({channel_suffix:"Taken"}),"Taken");
  assert.equal(mode({order_type:"Subscription / Standing Order"}),"Delivery");
  assert.equal(mode({shipping_addr_raw:"123 Main St"}),"Method not recorded");
});

test("FSN confirmation opens the printable ticket once even when focus pauses inbox repainting", async () => {
  const inbox = {isConnected: true, dataset: {}, contains: () => true};
  const opened = [], paths = [];
  const row = {order_id: "765", revision: 2, state: "accepting", entity_id: null};
  const context = vm.createContext({
    state: {tab: "fsn-orders"}, activeStaff: {location: 1}, document: {activeElement: {}},
    $: () => inbox, inbox, URLSearchParams, clearTimeout() {}, setTimeout() {},
    jget: async path => {
      paths.push(path);
      return {enabled: true, environment: "production", rows: [], review_order: {...row}};
    },
    openOrder: (...args) => opened.push(args),
  });
  vm.runInContext(wireSource, context);
  vm.runInContext(`
    displayFsnAlerts = () => {};
    fsnReviewAfterAccept = {target: inbox, orderId: "765", revision: 2, environment: "production", location: 1};
  `, context);
  await context.pollFsnAlerts();
  assert.equal(opened.length, 0);
  Object.assign(row, {state: "accepted", entity_id: 42});
  await context.pollFsnAlerts();
  await context.pollFsnAlerts();
  assert.equal(paths[1], "/api/fsn/inbox?alerts=1&review_order=765");
  assert.equal(paths[2], "/api/fsn/inbox?alerts=1");
  assert.equal(opened.length, 1);
  assert.equal(opened[0][0], 42);
  assert.equal(opened[0][3].previewTicket, true);
});

test("FSN never opens a ticket for a rejected, revised or out-of-location decision", async () => {
  const inbox = {isConnected: true};
  const opened = [];
  const context = vm.createContext({inbox, state: {tab: "fsn-orders"}, activeStaff: {location: 1},
    openOrder: id => opened.push(id)});
  vm.runInContext(wireSource, context);
  for (const [location, state, revision] of [[1, "rejected", 2], [1, "accepted", 3], [2, "accepted", 2]]) {
    context.activeStaff.location = location;
    vm.runInContext('fsnReviewAfterAccept = {target: inbox, orderId: "765", revision: 2, environment: "production", location: 1}', context);
    await context.reviewAcceptedFsnOrder(inbox, {enabled: true, environment: "production",
      review_order: {order_id: "765", revision, state, entity_id: 42}});
    assert.equal(vm.runInContext("fsnReviewAfterAccept", context), null);
  }
  assert.deepEqual(opened, []);
});

test("driver directions use the device for every stop and every section of a claimed route", async () => {
  const element = () => ({
    children: [], dataset: {}, append(...items) { this.children.push(...items); },
    prepend(item) { this.children.unshift(item); }, showModal() {},
  });
  const links = el => el.href ? [el] : el.children.flatMap(links);
  const stops = ["1 Main St", "2 Rose St", "3 Pine St", "4 Elm St", "5 Oak St"];
  const body = element();
  const context = vm.createContext({
    URLSearchParams, document: {body, createElement: element}, window: {open: () => null},
    navigator: {userAgent: "iPhone"}, refreshStops() {}, message: assert.fail,
    api: async () => ({origin: "Shop", stops, saved: [...stops].reverse(), note: "Test route"}),
  });
  const driver = readFileSync(path.join(__dirname, "../app/static/delivery-log/delivery.js"), "utf8");
  vm.runInContext(driver.slice(driver.indexOf("function node("), driver.indexOf("function loggedOut(")), context);
  vm.runInContext(readFileSync(path.join(__dirname, "../app/static/route-map.js"), "utf8"), context);
  function destinations(link) {
    const url = new URL(link.href), params = url.searchParams;
    assert.equal(url.origin + url.pathname, "https://www.google.com/maps/dir/");
    assert.equal(params.has("origin"), false);
    assert.equal(params.get("travelmode"), "driving");
    return [...(params.get("waypoints")?.split("|") || []), params.get("destination")];
  }
  for (const state of [{}, {ready:true}, {route:1}, {started:true}, {out_for_delivery:true},
                       {paper_id:2}, {outcome:"delivered"}]) {
    const card = context.stopCard({...state, address: "1 Rose & Vine\nUnit #4", directions_origin: "Shop"});
    assert.deepEqual(links(card).map(destinations), [["1 Rose & Vine, Unit #4"]]);
  }
  assert.equal(links(context.stopCard({directions_origin:"Shop"})).length, 0);
  await context.routeButton("Map route", {id:1, state:"claimed", revision:2}, "map").onclick();
  const mapped = links(body).map(destinations);
  const saved = [...stops].reverse();
  // Mobile offers one app link and two browser sections for each ordering.
  assert.deepEqual(mapped, [stops, stops.slice(0,4), stops.slice(4), saved, saved.slice(0,4), saved.slice(4)]);
});

test("Google Maps links include every destination in order across desktop, mobile and URL limits", () => {
  const context = vm.createContext({URLSearchParams});
  vm.runInContext(readFileSync(path.join(__dirname,"../app/static/route-map.js"),"utf8"),context);
  for (const [count,limit,size] of [[1,10,1],[10,10,1],[23,10,1],[9,4,1],[9,10,100]]) {
    const stops=Array.from({length:count},(_,i)=>i+" Main & Rose #"+i+" "+ "é".repeat(size));
    const parts=context.routeMapLinks("Shop",stops,limit);
    let origin="Shop";
    const mapped=[];
    for(const part of parts){
      assert.ok(part.href.length<=2048);
      const url=new URL(part.href), q=url.searchParams;
      assert.equal(url.origin+url.pathname,"https://www.google.com/maps/dir/");
      assert.equal(q.get("travelmode"),"driving");
      assert.equal(q.get("origin"),origin);
      const via=q.has("waypoints")?q.get("waypoints").split("|"):[];
      assert.ok(via.length<limit);
      origin=q.get("destination");
      mapped.push(...via,origin);
    }
    assert.deepEqual(mapped,stops);
    if(size===1)assert.equal(parts.length,Math.ceil(count/limit));
  }
  const long=context.routeMapLinks("Shop",["é".repeat(180),"ø".repeat(180)],10);
  assert.equal(long.length,2);
  assert.equal(long[1].currentLocation,true);
  assert.equal(new URL(long[1].href).searchParams.get("destination"),"ø".repeat(180));
  assert.equal(new URL(context.routeMapLinks(null,["Stop"],4)[0].href).searchParams.has("origin"),false);
});

test("Take Order preserves a handwritten sympathy acknowledgment until staff restore sender details", () => {
  const {context} = loadApp();
  const ack = {value: "", dataset: {}, focus() {}};
  const occasion = {value: "Funeral"}, reset = {}, section = {};
  const fields = {"#f-ack": ack, "#f-occasion": occasion, "#f-ack-reset": reset, "#intake-acknowledgment": section};
  context.document.querySelector = selector => fields[selector];
  let sender = "Alice";
  context.intakeSenderContact = () => ({name: sender, address: "10 Main St"});
  context.bindIntakeAcknowledgment();
  context.syncIntakeAcknowledgment();
  assert.equal(section.open, true);
  assert.equal(ack.value, "Alice\n10 Main St");
  ack.value = "With sympathy,\nThe Smith family";
  ack.oninput();
  sender = "Bob";
  occasion.value = "Birthday";
  context.syncIntakeAcknowledgment();
  occasion.value = "Sympathy";
  context.syncIntakeAcknowledgment();
  assert.equal(ack.value, "With sympathy,\nThe Smith family");
  assert.equal(reset.hidden, false);
  reset.onclick();
  assert.equal(ack.value, "Bob\n10 Main St");
  assert.equal(reset.hidden, true);
  occasion.value = "Birthday";
  context.syncIntakeAcknowledgment();
  assert.equal(ack.value, "");
});

test("Today displays weekday, delivery address and instructions, and filters pickups by fulfillment store", async () => {
  const list = {querySelectorAll:()=>[]}, title={focus(){}}, filter={}, select={};
  const pickup={dataset:{todayFilter:"pickups"},setAttribute(){}};
  const delivery={dataset:{todayFilter:"deliveries"},setAttribute(){}};
  const target={isConnected:true,querySelectorAll:()=>[pickup,delivery],querySelector:key=>({
    ".today-order-list":list,"#today-queue-title":title,"#today-pickup-filter":filter,
    "#today-pickup-location":select,
  })[key]||{}};
  const controls={"#today-content":target};
  const rows=[
    {entity_id:101,increment_id:"D101",delivery_date:"2026-12-17",order_type:"Delivery",
      display_address:"12 Main St\nWest Point, VA 23181",delivery_instructions:"Call <before> arrival"},
    {entity_id:102,increment_id:"P102",delivery_date:"2026-12-17",order_type:"Pickup",
      fulfillment_location_id:2,fulfillment_location_name:"West Point",delivery_instructions:"Pickup after 2 PM"},
    {entity_id:103,increment_id:"P103",delivery_date:"2026-12-17",order_type:"Pickup",
      fulfillment_location_id:1,fulfillment_location_name:"King William",delivery_instructions:"Front counter"},
    {entity_id:104,increment_id:"P104",delivery_date:"2026-12-17",order_type:"Pickup",
      fulfillment_location_id:2,fulfillment_location_name:"West Point",is_draft:true},
  ];
  const esc=v=>String(v??"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;");
  const context=vm.createContext({activeStaff:{location:1},esc,mayOpen:()=>false,
    $:key=>controls[key]||={},jget:async()=>({rows})});
  vm.runInContext(readFileSync(path.join(__dirname,"../app/static/workspaces.js"),"utf8"),context);
  await context.renderToday("orders",null,"2026-12-17");
  assert.match(list.innerHTML,/Thursday, Dec 17, 2026/);
  assert.match(list.innerHTML,/12 Main St\s+West Point, VA 23181/);
  assert.match(list.innerHTML,/Call &lt;before&gt; arrival/);
  assert.match(list.innerHTML,/Pickup after 2 PM/);
  assert.equal(filter.hidden,true);
  assert.match(target.innerHTML,/<option value="2">West Point<\/option>/);
  assert.match(target.innerHTML,/<option value="1">King William<\/option>/);
  pickup.onclick();
  assert.equal(filter.hidden,false);
  assert.match(list.innerHTML,/P102/);assert.match(list.innerHTML,/P103/);
  assert.doesNotMatch(list.innerHTML,/D101|P104/);
  select.value="2";select.onchange();
  assert.match(list.innerHTML,/P102/);assert.doesNotMatch(list.innerHTML,/P103/);
  delivery.onclick();assert.equal(filter.hidden,true);assert.match(list.innerHTML,/D101/);
  pickup.onclick();assert.match(list.innerHTML,/P102/);assert.doesNotMatch(list.innerHTML,/P103/);
  select.value="";select.onchange();assert.match(list.innerHTML,/P102/);assert.match(list.innerHTML,/P103/);
});

test("order draft autosave persists only allowed fields and flushes before leaving", async () => {
  const {context}=loadApp();
  const status={}, controls={"#intake-draft-status":status,"#f-sender":{value:"Buyer"},"#f-recipient":{value:"Recipient"},
    "#p-amount":{value:"50"},"#p-check-number":{value:"987"},"#f-tax-exempt":{checked:false,dataset:{}},"#f-ack":{value:"",dataset:{}}};
  context.document.querySelector=key=>controls[key]||null;
  context.uniquePaymentKey=()=>"a".repeat(32);
  context.setInterval=fn=>{context.tick=fn;return 1;};
  context.clearInterval=()=>{};
  context.window={addEventListener(){},removeEventListener(){}};
  const calls=[];
  context.jpost=async(url,body,method)=>{calls.push({url,body:JSON.parse(JSON.stringify(body)),method});
    return {draft_id:"a".repeat(32),revision:calls.length};};
  vm.runInContext('formItems.push({name:"Roses",qty:1,price:"25",token:"do-not-store"});',context);
  const root={isConnected:true};
  context.attachIntakeDraft(root);
  controls["#f-sender"].value="Updated buyer";
  controls["#intake-employee"]={value:"103"};
  assert.equal(await context.leaveIntakeDraft(),true);
  assert.equal(calls.length,1);
  assert.equal(calls[0].method,"PUT");
  assert.equal(calls[0].body.payload.fields["f-sender"],"Updated buyer");
  assert.equal(calls[0].body.payload.fields["intake-employee"],"103");
  assert.deepEqual(calls[0].body.payload.items,[{name:"Roses",qty:1,price:"25"}]);
  assert.equal(calls[0].body.payload.fields["p-amount"],undefined);
  assert.equal(calls[0].body.payload.fields["p-check-number"],undefined);
  assert.equal(vm.runInContext("activeIntakeDraft",context),null);
});

test("failed autosave keeps current form open instead of silently losing it",async()=>{
  const {context}=loadApp();
  const status={},sender={value:"Initial"};
  context.document.querySelector=key=>key==="#intake-draft-status"?status:key==="#f-sender"?sender:null;
  context.uniquePaymentKey=()=>"b".repeat(32);context.setInterval=()=>1;context.clearInterval=()=>{};
  context.window={addEventListener(){},removeEventListener(){}};context.toast=()=>{};
  context.jpost=async()=>{throw Error("Offline")};
  context.attachIntakeDraft({isConnected:true});sender.value="Changed";
  assert.equal(await context.leaveIntakeDraft(),false);
  assert.match(status.textContent,/Draft not saved: Offline/);
  assert.ok(vm.runInContext("activeIntakeDraft",context));
  context.jpost=async()=>({draft_id:"b".repeat(32),revision:1});
  assert.equal(await context.leaveIntakeDraft(),true);
});

test("Today keeps active orders first and labels completed orders within each filtered list", async () => {
  const list = {querySelectorAll: () => []}, count = {}, controls = {};
  const target = controls["#today-content"] = {
    isConnected: true, querySelectorAll: () => [],
    querySelector: key => ({".today-order-list": list, ".today-queue-count": count})[key] || {},
  };
  const order = (id, detail_status, time, store) => ({
    entity_id: id, increment_id: String(id), detail_status, delivery_date: "2026-12-17",
    order_type: store ? "Pickup" : "Delivery", fulfillment_location_id: store,
    pickup_time: store && time, scheduled_delivery: time && `2026-12-17 ${time}`,
  });
  const rows = [
    {...order(1, "Taken/Delivered", "08:30"), order_status: "Ready for Delivery", delivery_recorded: 1},
    order(2, "Taken", "09:00", 2), order(3, "Out for Delivery", "15:00"),
    order(4, "In Progress", "14:00", 2), order(5, "Delivered", "08:00"),
    order(6, "Incomplete"), order(7, "Not delivered", "13:00"), order(8, "Complete", "", 1),
    {...order(9, "Cancelled", "07:00"), status_revision: "stale"}, {...order(10, "Taken", "", 2), is_draft: true},
    order(11, " CANCELED ", "06:30", 2), order(12, "Void"), order(13, "Voided"),
  ];
  const context = vm.createContext({activeStaff: {location: 1}, esc: String, mayOpen: () => false,
    $: key => controls[key] ||= {}, jget: async () => ({rows})});
  vm.runInContext(readFileSync(path.join(__dirname, "../app/static/workspaces.js"), "utf8"), context);
  async function check(group, active, completed, store = "", cancelled = []) {
    await context.renderToday(group, null, "2026-12-17", store);
    assert.doesNotMatch(target.innerHTML, /Orders could not be loaded/);
    const tickets = [...list.innerHTML.matchAll(/data-today-order="(\d+)"(.*?)<\/td>/gs)];
    assert.deepEqual(tickets.map(match => Number(match[1])), [...active, ...completed, ...cancelled]);
    const shaded = [...list.innerHTML.matchAll(/<tr class="today-closed">[^]*?data-today-order="(\d+)"/g)];
    assert.deepEqual(shaded.map(match => Number(match[1])), [...completed, ...cancelled]);
    assert.doesNotMatch(list.innerHTML, /data-today-(check|order-status)="9"/);
    assert.equal((list.innerHTML.match(/data-tone="alert">Cancelled/g) || []).length, cancelled.length);
    assert.deepEqual(tickets.filter(match => match[2].includes("Completed")).map(match => Number(match[1])), completed);
    assert.equal(count.textContent, `${tickets.length} orders` + (completed.length ? ` · ${completed.length} completed` : "") +
      (cancelled.length ? ` · ${cancelled.length} cancelled` : ""));
  }
  await check("orders", [7, 4, 3, 6], [5, 1, 2, 8], "", [11, 9]);
  await check("deliveries", [7, 3, 6], [5, 1]);
  await check("pickups", [4], [2], "2");
  await check("attention", [7, 3, 6], []);
  rows[1].detail_status = "In Progress";
  rows[3].detail_status = "Completed";
  await check("pickups", [2], [4], "2");
});

test("Today keeps order actions in view and reserves a compact right column for summaries", t => {
  const {execFileSync, spawnSync} = require("node:child_process");
  const {mkdtempSync, rmSync, writeFileSync} = require("node:fs");
  const {tmpdir} = require("node:os");
  const {pathToFileURL} = require("node:url");
  const chrome = [process.env.POS_TEST_CHROMIUM, "google-chrome", "chromium", "chromium-browser"]
    .find(bin => bin && spawnSync(bin, ["--version"]).status === 0);
  if (process.env.GITHUB_ACTIONS && process.env.RUNNER_OS === "Linux") assert.ok(chrome, "Chrome missing from runner");
  if (!chrome) return t.skip("Chrome or Chromium required for layout checks");
  const dir = mkdtempSync(path.join(tmpdir(), "today-layout-"));
  t.after(() => rmSync(dir, {recursive: true, force: true}));
  const file = path.join(dir, "today.html");
  const asset = name => pathToFileURL(path.join(__dirname, "../app/static", name)).href;
  writeFileSync(file, `<!doctype html><meta charset="utf-8">
    <link rel="stylesheet" href="${asset("app.css")}">
    <body data-page="today">
    <div class="pos-shell"><aside class="sidebar"></aside><div class="workspace"><main id="view"></main></div></div>
    <script src="${asset("workspaces.js")}"></script>
    <script>
      const $ = selector => document.querySelector(selector), activeStaff = {}, esc = String, mayOpen = () => true;
      const createOrderSelection = () => new Set();
      const orderStatusOptions = () => '<option>Ready for Delivery</option><option>Taken/Delivered</option>';
      const jget = async () => ({rows: [
        {entity_id: 3, increment_id: "SAMPLE-3", detail_status: "Cancelled"},
        {entity_id: 2, increment_id: "SAMPLE-2", detail_status: "Taken/Delivered", scheduled_delivery: "2026-12-18 08:00"},
        {
          entity_id: 1, increment_id: "SAMPLE-123456789-FSN-Web", order_type: "Delivery", status_revision: 1,
          can_mark_delivered: true, recipient_name: "Example recipient", delivery_date: "2026-12-18",
          display_address: "Example Avenue, Suite 111", delivery_instructions: "LongInstruction".repeat(8)
        }
      ]});
      renderToday().then(() => {
        const list = $(".today-order-list"), scroll = $(".table-scroll"), side = $(".side-stack");
        const check = (ok, label) => { if (!ok) throw new Error(label); };
        const rect = element => element.getBoundingClientRect();
        const [open, done, cancelled] = document.querySelectorAll(".today-order-list tbody tr");
        check(open.querySelector('[data-today-order="1"]') && done.querySelector('[data-today-order="2"]') &&
          cancelled.querySelector('[data-today-order="3"]'), "active, completed, cancelled sequence");
        const color = el => getComputedStyle(el).backgroundColor;
        check(color(open) !== color(done) && color(done) === color(cancelled), "closed row shading");
        const oneLine = el => {
          const range = document.createRange();
          range.selectNodeContents(el);
          return rect(range).height < 1.6 * parseFloat(getComputedStyle(el).lineHeight);
        };
        check(rect(side).left > rect(list).right && side.clientWidth <= 205 && list.clientWidth >= 800, "sidebar");
        document.title = "Today widths " + side.clientWidth + " sidebar / " + list.clientWidth + " list";
        check(oneLine(open.querySelector("[data-today-order]")), "ticket number wrapped");
        for (const badge of side.querySelectorAll("strong")) badge.textContent = "123";
        for (const scale of [100, 115, 130, 150]) {
          document.documentElement.dataset.textSize = scale;
          for (const width of [1056, 1480, 945, 832, 831, 645, 420, 320]) {
            $("#today-content").style.width = width + "px";
            if (width >= 832 * scale / 100) {
              check(rect(side).left > rect(list).right, "summaries moved");
              for (const el of side.querySelectorAll("h2, button")) {
                check(oneLine(el) && el.scrollWidth <= el.clientWidth + 1 &&
                  rect(el).right <= rect(side).right, "summary label " + el.textContent);
              }
            }
            check(scroll.scrollWidth <= scroll.clientWidth + 1, "overflow " + width + "/" + scale);
            for (const el of list.querySelectorAll("button, select")) {
              check(rect(el).width && rect(el).left >= rect(list).left - 1 &&
                rect(el).right <= rect(list).right + 1, "control " + width + "/" + scale);
            }
          }
        }
        document.body.textContent = "passed";
      }).catch(error => document.body.textContent = "failed " + error.message);
    </script>`);
  const html = execFileSync(chrome, ["--headless", "--disable-gpu", "--disable-background-networking",
    "--user-data-dir=" + dir, "--window-size=1363,936", "--dump-dom", pathToFileURL(file).href],
    {encoding: "utf8", timeout: 30000, stdio: ["ignore", "pipe", "pipe"]});
  t.diagnostic(html.match(/<title>(Today widths [^<]+)/)?.[1] || "No width measurements");
  assert.match(html, />passed<\/body>/, html.match(/failed [^<]+/)?.[0] || "Today layout did not render");
});

test("proposal fee edits preview the new balance and only submit fee data", () => {
  const {context}=loadApp();
  const editor={fixed_cents:9135, paid_cents:4000, revision:"f1"};
  const result=context.editedProposalFees(editor,[{label:"Delivery and Setup",amount:"25.50"},{label:"Repurposing",amount:"10"}]);
  assert.equal(result.total,12685);
  assert.equal(result.balance,8685);
  assert.deepEqual(JSON.parse(JSON.stringify(result.body)),{fee_revision:"f1",service_fees:[
    {label:"Delivery and Setup",amount_cents:2550},{label:"Repurposing",amount_cents:1000}]});
  assert.equal(context.editedProposalFees(editor,[]).total,9135);
  for(const amount of ["0","-1","0.009","1e2",""])assert.throws(()=>context.editedProposalFees(editor,[{label:"Fee",amount}]));
  assert.throws(()=>context.editedProposalFees({...editor, paid_cents:10000},[]), /below payments/);
});
