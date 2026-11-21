const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const vendorSource = readFileSync(path.join(__dirname,"../app/static/vendor-billing.js"),"utf8");
const workspaceSource = readFileSync(path.join(__dirname,"../app/static/workspaces.js"),"utf8");
const esc = value => String(value ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;");

function fixture(source) {
  const nodes = new Map();
  const get = key => {
    if(!nodes.has(key))nodes.set(key,{isConnected:true,innerHTML:"",querySelectorAll:()=>[]});
    return nodes.get(key);
  };
  const context = vm.createContext({$:get,URLSearchParams,activeStaff:{location:1},businessDay:()=>"2024-03-31",
    esc,money:value=>"$"+Number(value).toFixed(2),financeMoney:value=>"$"+Number(value).toFixed(2),dateLabel:esc,
    pageHeading:title=>`<h1>${title}</h1>`,metric:(name,value)=>`<div>${name}: ${value}</div>`,actionButton:label=>`<button>${label}</button>`,
    financeTable:rows=>JSON.stringify(rows),bindFinance() {},reportState:{},setTimeout() {}});
  vm.runInContext(source,context);
  context.businessDay=()=>"2024-03-31";
  context.pageHeading=title=>`<h1>${title}</h1>`;
  context.metric=(name,value)=>`<div>${name}: ${value}</div>`;
  context.actionButton=label=>`<button>${label}</button>`;
  return {context,nodes,get};
}

test("vendor spending renders the chosen period, escapes names and exports the full filter",async()=>{
  const {context,get} = fixture(vendorSource);
  const calls=[];let download;
  context.window={location:{assign:url=>download=url}};
  context.jget=async url=>{
    calls.push(url);
    if(url.endsWith("/vendors"))return [{id:7,name:"Supplier <One>"}];
    return {from:"2024-01-01",to:"2024-03-31",page:1,pageSize:50,total:0,rows:[],
      basis:"Uses invoice date",totals:{total_cents:12345,paid_cents:2345,outstanding_cents:10000,invoice_count:2},
      by_vendor:[{vendor_id:7,vendor_name:"Supplier <One>",total_cents:12345,paid_cents:2345,outstanding_cents:10000,invoice_count:2}]};
  };
  await context.renderVendorBilling();
  assert.match(get("#vendor-results").innerHTML,/Invoiced spend: \$123\.45/);
  assert.match(get("#vendor-results").innerHTML,/Supplier &lt;One>/);
  assert.equal(get("#vendor-invoice-add").disabled,false);
  assert.doesNotMatch(get("#view").innerHTML,/Imported|service charges/i);
  get("#vendor-filters").elements={period:{value:"quarterly"},date:{value:"2024-03-31"},vendor_id:{value:"7"},q:{value:"INV"},include_voided:{checked:true}};
  await get("#vendor-filters").onsubmit({preventDefault(){}});
  const url=new URL(calls.at(-1),"https://pos.example.test");
  assert.equal(url.searchParams.get("period"),"quarterly");
  assert.equal(url.searchParams.get("vendor_id"),"7");
  assert.equal(url.searchParams.get("include_voided"),"1");
  get("#vendor-export").onclick();
  assert.match(download,/vendor-billing\/export\?/);
  assert.equal(new URL(download,"https://pos.example.test").searchParams.get("q"),"INV");
  context.activeStaff.location=null;
  await context.renderVendorBilling();
  assert.equal(get("#vendor-invoice-add").disabled,true);
});

test("invoice entry retries with one request key and keeps errors available for correction",async()=>{
  const {context} = fixture(vendorSource);
  const save={},error={},close={};let closed=false,posts=[],fail=true;
  const fields={vendor_id:"7",number:"INV-01",invoice_date:"2024-03-31",due_date:"2024-04-30",total_amount:"123.45",paid_amount:"23.45",description:"Flowers"};
  const form={elements:Object.fromEntries(Object.entries(fields).map(([k,value])=>[k,{value}])),querySelector:selector=>selector.includes("submit")?save:error};
  context.vendorDialog=()=>({querySelector:selector=>selector==="form"?form:selector==="[data-close]"?close:null,close(){closed=true;}});
  context.crypto={randomUUID:()=>"unique-invoice-request-key"};
  context.renderVendorBilling=async()=>{};
  context.jpost=async(url,body,method)=>{
    posts.push({url,body,method});
    if(fail)throw new Error("Connection lost; retry");
    return {invoice_date:fields.invoice_date,vendor_id:7};
  };
  context.openVendorInvoiceEditor([{id:7,name:"Supplier"}]);
  await form.onsubmit({preventDefault(){}});
  assert.equal(error.textContent,"Connection lost; retry");
  assert.equal(closed,false);
  assert.equal(save.disabled,false);
  fail=false;
  await form.onsubmit({preventDefault(){}});
  assert.equal(posts[0].body.request_key,posts[1].body.request_key);
  assert.equal(posts[1].body.vendor_id,7);
  assert.equal(posts[1].body.total_amount,"123.45");
  assert.equal(closed,true);
});

test("daily review uses collection-date receipts instead of invoice-date payment totals, including CSV",async()=>{
  const {context,get} = fixture(workspaceSource);
  let blob;const urls=[];
  context.URL={createObjectURL:value=>{blob=value;return "blob:daily";},revokeObjectURL(){}};
  context.Blob=Blob;
  context.document={createElement:()=>({click(){}})};
  context.jget=async url=>{
    urls.push(url);
    if(url.includes("reconciliation"))return {totals:{net_payments:999,payments:999,refunds:0,tax:7,net_invoiced:100,known_due:0,invoices:1},total:0,issues:{}};
    return {totals:{payments:25,refunds:0,net_payments:25,store_credit_used:0},by_method:[],
      rows:[{entity_id:8,increment_id:"OLD-8",activity:"Account collection",method_label:"Check",check_number:"00123",amount:25}],
      total:1,page:1,pageSize:100,basis:"Uses collection date"};
  };
  await context.renderLedger();
  assert.ok(urls.some(url=>url.includes("/recorded-activity?from=2024-03-31&to=2024-03-31")));
  const html=get("#ledger-content").innerHTML;
  assert.match(html,/Net payments received: \$25\.00/);
  assert.doesNotMatch(html,/999/);
  assert.match(html,/OLD-8/);
  assert.match(html,/00123/);
  assert.match(get("#view").innerHTML,/Business date/);
  get("#ledger-export").onclick();
  assert.match(await blob.text(),/Money received on this day,25/);
});
