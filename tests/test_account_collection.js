const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = readFileSync(path.join(__dirname, "../app/static/staff.js"), "utf8");
const tick = () => new Promise(setImmediate);
const deferred = () => { let resolve, reject; const promise = new Promise((yes, no) => {resolve = yes; reject = no;}); return {promise, resolve, reject}; };
function app(extra = {}) {
  const context = vm.createContext({money: value => "$" + Number(value).toFixed(2),
    esc: value => String(value ?? "").replace(/[&<>"']/g, c => ({"&":"&amp;", "<":"&lt;", ">":"&gt;", '"':"&quot;", "'":"&#39;"}[c])), ...extra});
  vm.runInContext(source, context);
  return context;
}
function card(method = "cash") {
  const handlers = {};
  const form = {isConnected:true, elements:{method:{value:method, addEventListener(name, handler) {handlers[name] = handler;}}}};
  const total = {hidden:true, textContent:"", innerHTML:"", replaceChildren() {this.innerHTML = this.textContent = "";}};
  return {form, total, change: value => {form.elements.method.value = value; return handlers.change();}};
}

test("choosing credit shows the authoritative full card total including fee tax before review", async () => {
  const calls = [], ui = card();
  const context = app({jpost:async (url, body) => {calls.push({url, body}); return {cents:10000, fee_cents:300, fee_tax_cents:21, total_cents:10321};}});
  context.bindCollectionCardTotal(ui.form, ui.total, "/api/collections/accounts/10", 100, false);
  assert.equal(calls.length, 0);
  await ui.change("credit_card");
  assert.equal(ui.total.hidden, false);
  assert.match(ui.total.innerHTML, /Total due for credit-card payment <strong>\$103\.21/);
  assert.match(ui.total.innerHTML, /Invoice balance \$100\.00 \+ card fee \$3\.00 \+ tax on fee \$0\.21/);
  assert.equal(calls[0].url, "/api/collections/accounts/10/quote");
  assert.equal(calls[0].body.amount, "100.00");
  assert.match(ui.total.innerHTML, /partial payment/);
  await ui.change("check");
  assert.equal(ui.total.hidden, true);
  assert.equal(ui.total.innerHTML, "");
});

test("disabled card fees and non-payable account charges have explicit totals", async () => {
  const ui = card("credit_card"), context = app({jpost:async () => ({cents:2500,fee_cents:0,fee_tax_cents:0,total_cents:2500})});
  context.bindCollectionCardTotal(ui.form, ui.total, "/api/collections/accounts/10", 25, true);
  await tick();
  assert.match(ui.total.innerHTML, /Credit-card total for payable invoices <strong>\$25\.00/);
  assert.match(ui.total.innerHTML, /card fee \$0\.00/);
  assert.doesNotMatch(ui.total.innerHTML, /tax on fee/);
});

test("late card quotes cannot overwrite a new payment method or a replacement account", async () => {
  const pending = [], ui = card();
  const context = app({jpost:() => {const d = deferred(); pending.push(d); return d.promise;}});
  context.bindCollectionCardTotal(ui.form, ui.total, "/api/collections/accounts/10", 25, false);
  const first = ui.change("credit_card");
  await ui.change("cash");
  pending[0].resolve({cents:2500,fee_cents:75,total_cents:2575});
  await first;
  assert.equal(ui.total.hidden, true);
  assert.equal(ui.total.innerHTML, "");
  const second = ui.change("credit_card");
  ui.form.isConnected = false;
  pending[1].resolve({cents:2500,fee_cents:75,total_cents:2575});
  await second;
  assert.equal(ui.total.innerHTML, "");
});

test("a failed fee quote shows unavailable instead of presenting a fee-free total", async () => {
  const ui = card("credit_card"), context = app({jpost:async () => {throw Error("Invoice tax is unverified");}});
  context.bindCollectionCardTotal(ui.form, ui.total, "/api/collections/accounts/10", 25, false);
  await tick();
  assert.equal(ui.total.hidden, false);
  assert.match(ui.total.textContent, /Credit-card total unavailable: Invoice tax is unverified/);
});

function disclosure() {
  const retry = {};
  const content = {textContent:"", innerHTML:"", querySelector:() => retry};
  const panel = {open:false, isConnected:true, dataset:{accountInvoice:"42"}, querySelector:() => content};
  return {panel, content, retry, container:{querySelectorAll:() => [panel]}};
}
test("invoice details load only on expansion, retry failures, and cache successful results", async () => {
  const ui = disclosure(), calls = [];
  const context = app({jget:async url => {calls.push(url); if(calls.length === 1) throw Error("Try again");
    return {recipient:"Jordan",items:[],totals:{invoice_total:25,open_balance:25}};}});
  context.bindCollectionInvoiceDetails(ui.container, "guest:abc");
  assert.equal(calls.length, 0);
  ui.panel.open = true;
  await ui.panel.ontoggle();
  assert.match(ui.content.innerHTML, /Retry invoice details/);
  await ui.retry.onclick();
  assert.equal(calls[1], "/api/collections/accounts/guest%3Aabc/invoices/42");
  assert.match(ui.content.innerHTML, /Jordan/);
  ui.panel.open = false; await ui.panel.ontoggle();
  ui.panel.open = true; await ui.panel.ontoggle();
  assert.equal(calls.length, 2);
});

test("invoice results cannot populate a disconnected customer account", async () => {
  const ui = disclosure(), pending = deferred(), context = app({jget:() => pending.promise});
  context.bindCollectionInvoiceDetails(ui.container, 10);
  ui.panel.open = true;
  const loading = ui.panel.ontoggle();
  ui.panel.isConnected = false;
  pending.resolve({recipient:"Previous account",items:[],totals:{}});
  await loading;
  assert.equal(ui.content.innerHTML, "");
});

test("invoice expansion escapes recipient and items and distinguishes missing costs from zero", () => {
  const context = app();
  const html = context.collectionInvoiceDetailsMarkup({recipient:"Jordan <script>",
    items:[{name:"Roses <large>", variant:"Red & white", qty:2, price:20, discount:0, tax:null, row_total:null}],
    totals:{tax:null, invoice_total:40, open_balance:30, collected:10}});
  assert.match(html, /Jordan &lt;script&gt;/);
  assert.match(html, /Roses &lt;large&gt;/);
  assert.match(html, /Red &amp; white/);
  assert.match(html, /\$0\.00/);
  assert.match(html, /Not recorded/);
  assert.match(html, /Account payments collected/);
  assert.doesNotMatch(html, /NaN|<script>/);
});

test('paid invoice prompt follows a confirmed payment, supports declining and ignores partial payments', async () => {
  const calls = [];let prompts = 0;
  const context = app({jget:async url=>{calls.push(url);return {invoice_ids:[42],invoices:[{invoice_reference:'501'}],name:'Jordan'};},
    confirm:message=>{prompts++;assert.match(message,/paid invoice copy/);assert.match(message,/#501/);return false;}});
  await context.offerPaidInvoiceCopies({collection_id:7});
  assert.equal(prompts,1);assert.equal(calls[0],'/api/collections/receipt/7/paid-invoices');
  context.jget = async()=>({invoice_ids:[],invoices:[]});
  await context.offerPaidInvoiceCopies({collection_id:8});
  assert.equal(prompts,1);
  context.jget = async()=>({invoice_ids:[42],invoices:[{invoice_reference:'501'}],name:'Jordan'});
  await context.offerPaidInvoiceCopies({collection_id:9},{isConnected:false});
  assert.equal(prompts,1);
});

test('accepting paid copies opens review with the receipt-scoped endpoint and confirmed invoice IDs', async () => {
  let reviewed, appended;
  const events = {}, dialog = {addEventListener(type,fn){events[type]=fn;},remove(){this.removed=true;}};
  const context = app({jget:async()=>({account_key:'customer:3',invoice_ids:[42,43],invoices:[{invoice_reference:'501'},{invoice_reference:'502'}],name:'Jordan'}),
    confirm:()=>true, statementEmailDialog:()=>'<dialog></dialog>',
    document:{createElement:()=>({firstElementChild:dialog}),body:{append(value){appended=value;}}},
    bindStatementReview:(target,onSent,endpoint)=>async(heading,scope)=>{reviewed={target,endpoint,heading,scope};}});
  await context.offerPaidInvoiceCopies({collection_id:7});
  assert.equal(appended,dialog);assert.equal(reviewed.endpoint,'/api/collections/receipt/7/paid-invoices');
  assert.equal(reviewed.scope.document,'paid_invoices');
  assert.deepEqual(Array.from(reviewed.scope.invoice_ids),[42,43]);
  events.close();assert.equal(dialog.removed,true);
});

test("house accounts due replaces duplicate collection menus without removing payment access", () => {
  const context=app();
  vm.runInContext('activeStaff={admin:true,company_reports:true,location:1,permissions:["collect"]}',context);
  assert.equal(context.mayNavigate('ledger-receivables'),true);
  assert.equal(context.mayNavigate('collections'),false);
  assert.equal(context.mayOpen('collections'),true);
  vm.runInContext('activeStaff={admin:false,company_reports:false,location:1,permissions:["collect"]}',context);
  assert.equal(context.mayNavigate('ledger-receivables'),false);
  assert.equal(context.mayNavigate('collections'),true);
  vm.runInContext('activeStaff={admin:false,company_reports:false,location:1,permissions:["drive"]}',context);
  assert.equal(context.mayNavigate('ledger-receivables'),false);
  assert.equal(context.mayNavigate('collections'),false);
});

test("manual allocation sends selected invoice amounts in cents and leaves default allocation unchanged", () => {
  const context = app();
  const form = {elements:{allocation_mode:{value:"oldest"}}, querySelectorAll() {return [
    {value:"", dataset:{allocateInvoice:"101"}},
    {value:"10.25", dataset:{allocateInvoice:"102"}},
    {value:"0", dataset:{allocateInvoice:"103"}},
    {value:"0.01", dataset:{allocateInvoice:"104"}}
  ];}};
  assert.equal(context.collectionAllocationPayload(form), null);
  form.elements.allocation_mode.value = "manual";
  assert.deepEqual(JSON.parse(JSON.stringify(context.collectionAllocationPayload(form))),
    [{entity_id:102,cents:1025},{entity_id:104,cents:1}]);
});
