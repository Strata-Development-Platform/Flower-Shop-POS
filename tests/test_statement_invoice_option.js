const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const test = require("node:test");
const vm = require("node:vm");
const path = require("node:path");
const source = readFileSync(path.join(__dirname, "../app/static/app.js"), "utf8");
const snippet = source.slice(source.indexOf("function statementReviewDialog()"), source.indexOf("function bindStatementEmail("));
const tick = () => new Promise(setImmediate);
function fixture(post) {
  const fields = new Map(), tables = [];
  const dialog = {open:false, showModal() {this.open=true;}, close() {this.open=false;}, addEventListener() {},
    querySelector(selector) {if(!fields.has(selector)) fields.set(selector, {validity:{valid:true},replaceChildren(){}}); return fields.get(selector);}};
  const context = vm.createContext({jpost:post, selectedStatements:new Set(), uniquePaymentKey:()=>"option-request-key",
    formatCount:String, clearTimeout(){}, setTimeout(){}, financeTable:(rows, columns) => {tables.push(columns); return "recipient preview";}});
  vm.runInContext(snippet,context);
  return {fields, tables, dialog, review:context.bindStatementReview(dialog),
    option:dialog.querySelector("#statement-email-include-unpaid"), send:dialog.querySelector("#statement-email-send")};
}
function response(digest, count) {return {rows:[{account_key:"customer:1",name:"Buyer",email:"buyer@example.test",
  open_balance:25,unpaid_invoice_count:count}], digest};}

test("statement review defaults to no invoice copies and sends the reviewed attachment choice", async () => {
  const requests=[];
  const ui=fixture(async (url,body) => {requests.push({url,body});
    return url.endsWith("/send") ? {sent:["customer:1"],failed:[],skipped:[],uncertain:[],not_attempted:[]}
      : response(body.include_unpaid_invoices ? "with-invoices" : "statement-only", body.include_unpaid_invoices ? 2 : 0);});
  await ui.review("Customer statement",{account_keys:["customer:1"]});
  assert.equal(ui.option.checked,false);
  assert.equal(requests[0].body.include_unpaid_invoices,undefined);
  ui.option.checked=true;ui.option.onchange();
  assert.equal(ui.send.disabled,true);
  assert.equal(ui.send.onclick,null);
  await tick();
  assert.equal(ui.send.disabled,false);
  assert.ok(ui.tables.at(-1).some(column => column[0]==="unpaid_invoice_count"));
  await ui.send.onclick();
  const sent=requests.at(-1);
  assert.equal(sent.body.include_unpaid_invoices,true);
  assert.equal(sent.body.digest,"with-invoices");
  assert.equal(ui.option.disabled,true);
});

test("switching invoice copies off invalidates an older pending preview", async () => {
  const pending=[], sent=[];
  let first=true;
  const ui=fixture((url,body) => {
    if(url.endsWith("/send")) {sent.push(body);return Promise.resolve({sent:[],failed:[],skipped:[],uncertain:[],not_attempted:[]});}
    if(first) {first=false;return Promise.resolve(response("initial",0));}
    return new Promise(resolve => pending.push({resolve,body}));
  });
  await ui.review("Customer statement",{account_keys:["customer:1"]});
  ui.option.checked=true;ui.option.onchange();
  ui.option.checked=false;ui.option.onchange();
  pending[1].resolve(response("latest-without-invoices",0));await tick();
  pending[0].resolve(response("stale-with-invoices",2));await tick();
  await ui.send.onclick();
  assert.equal(sent[0].include_unpaid_invoices,undefined);
  assert.equal(sent[0].digest,"latest-without-invoices");
});
