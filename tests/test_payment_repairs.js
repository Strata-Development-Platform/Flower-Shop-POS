const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");
const source = readFileSync(path.join(__dirname,"../app/static/payment-repairs.js"),"utf8");
const esc = value => String(value ?? "").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll('"',"&quot;").replaceAll("'","&#39;");
const endpoint = "/api/admin/payment-repairs";
const result = () => ({repair_key:"a".repeat(64),invoice:"1001-HA",customer:"Example buyer",amount:100,
  original:{method:"online",method_label:"Unclassified payment",paid_at:null,check_number:null},
  verified:{method:"Check / Money order",business_date:"2026-11-17",check_number:"0077"},
  review_note:"Compared the complete source statement.",preview_token:"signed-preview"});

function fixture() {
  const nodes = new Map(), calls = [], state = {rows:[],post:async url => url.endsWith("/preview") ? result() : {status:"applied"}};
  function get(selector) {
    if (!nodes.has(selector)) {
      const value = {isConnected:true,innerHTML:"",textContent:"",hidden:false,disabled:false,files:[],dataset:{},
        focus(){this.focused=true;}};
      Object.defineProperty(value,"value",{get(){return this.savedValue || "";},set(text){this.savedValue=text;if(text === "")this.files=[];}});
      nodes.set(selector,value);
    }
    return nodes.get(selector);
  }
  const panel = {isConnected:true,innerHTML:"",querySelector:get,querySelectorAll:selector => selector === "button" ?
    [get("[data-preview]"),get("[data-commit]"),get("[data-cancel]")] : []};
  get("[data-history]").querySelectorAll = selector => state.rows.flatMap(row => {
    if (selector === "[data-invoice]") return [{dataset:{invoice:row.entity_id}}];
    if (selector === "[data-reverse]" && row.status !== "Reversed") {
      const button=get("reverse-button");button.dataset.reverse=row.repair_key;return [button];
    }
    return [];
  });
  const context = vm.createContext({esc,money:n=>"$"+Number(n).toFixed(2),dateLabel:esc,dateTimeLabel:esc,
    jget:async url=>{calls.push({method:"get",url});return {rows:state.rows,max_file_bytes:65536};},
    jpost:async(url,body)=>{calls.push({method:"post",url,body});return state.post(url,body);},
    openOrder:eid=>{state.opened=eid;},show() {}});
  vm.runInContext(source,context);
  const choose = (text='{"plan":{}}',size=text.length) => {
    get("[data-repair-file]").files=[{size,text:async()=>text}];
    get("[data-repair-file]").onchange();
  };
  return {context,panel,get,state,calls,choose};
}

test("review escapes captured details and keeps a date-only receipt on its source date",()=>{
  const {context}=fixture();
  const data=result();data.invoice='<img src=x onerror="bad">';data.review_note='<script>bad()</script>';
  data.verified.check_number='00<script>';
  const html=context.paymentRepairReview(data,false);
  assert.match(html,/2026-11-17/);
  assert.match(html,/Unclassified payment/);
  assert.match(html,/&lt;script>/);
  assert.doesNotMatch(html,/<script>|<img/);
  assert.match(html,/Payment amounts and account balances will stay the same/);
  assert.equal(context.paymentRepairBackupLink("javascript:bad()"),"");
  assert.equal(context.paymentRepairBackupLink("https://elsewhere.example/file"),"");
});

test("apply is unavailable until a preview succeeds and a changed file clears that preview",async()=>{
  const h=fixture();await h.context.bindPaymentRepairSettings(h.panel);
  assert.equal(h.get("[data-commit]").disabled,true);
  assert.equal(h.get("[data-preview]").disabled,true);
  h.choose();await h.get("[data-preview]").onclick();
  assert.equal(h.get("[data-review]").hidden,false);
  assert.equal(h.get("[data-commit]").disabled,false);
  assert.equal(h.get("#payment-repair-review-title").focused,true);
  h.choose('{"plan":{"changed":true}}');
  assert.equal(h.get("[data-review]").hidden,true);
  assert.equal(h.get("[data-commit]").disabled,true);
});

test("invalid and oversized files never reach the preview endpoint",async()=>{
  const h=fixture();await h.context.bindPaymentRepairSettings(h.panel);
  h.choose("not JSON");await h.get("[data-preview]").onclick();
  assert.match(h.get("[data-status]").textContent,/valid reviewed/);
  h.choose("{}",65537);await h.get("[data-preview]").onclick();
  assert.match(h.get("[data-status]").textContent,/64 KB/);
  assert.equal(h.calls.filter(c=>c.method === "post").length,0);
  assert.equal(h.get("[data-commit]").disabled,true);
});

test("duplicate clicks submit once and success clears the reviewed action",async()=>{
  const h=fixture();await h.context.bindPaymentRepairSettings(h.panel);
  h.choose();await h.get("[data-preview]").onclick();
  let finish;
  h.state.post=async()=>new Promise(resolve=>{finish=resolve;});
  const saving=h.get("[data-commit]").onclick();
  await h.get("[data-commit]").onclick();
  assert.equal(h.calls.filter(c=>c.url.endsWith("/apply")).length,1);
  assert.equal(h.calls.at(-1).body.preview_token,"signed-preview");
  finish({status:"applied",backup_url:endpoint+"/backups/"+"b".repeat(32)});
  await saving;
  assert.match(h.get("[data-status]").textContent,/balances were preserved/);
  assert.match(h.get("[data-backup]").innerHTML,/Download safety backup/);
  assert.equal(h.get("[data-review]").hidden,true);
  assert.equal(h.get("[data-commit]").disabled,true);
});

test("a backup or stale-preview failure requires a fresh review before another apply",async()=>{
  const h=fixture();await h.context.bindPaymentRepairSettings(h.panel);
  h.choose();await h.get("[data-preview]").onclick();
  h.state.post=async()=>{throw new Error("The safety backup could not be saved.");};
  await h.get("[data-commit]").onclick();
  assert.match(h.get("[data-status]").textContent,/backup could not/);
  assert.equal(h.get("[data-commit]").disabled,true);
  assert.equal(h.get("[data-review]").hidden,true);
});

test("reversal has its own preview and submits the signed repair state",async()=>{
  const h=fixture();
  h.state.rows=[{...result(),entity_id:7,invoice:"1001-HA",status:"Applied",business_date:"2026-11-17",
    method:"Check",check_number:"0077",verified_at:"2026-11-20T12:00:00Z",verified_by:"Owner"}];
  h.state.post=async url=>url.endsWith("/preview") ? {...result(),state_sha256:"b".repeat(64),preview_token:"reverse-preview"} : {status:"reversed"};
  await h.context.bindPaymentRepairSettings(h.panel);
  await h.get("reverse-button").onclick();
  assert.match(h.get("[data-details]").innerHTML,/Review reversal/);
  assert.match(h.get("[data-details]").innerHTML,/Newer orders and payments are preserved/);
  assert.equal(h.get("[data-commit]").textContent,"Reverse these details");
  await h.get("[data-commit]").onclick();
  const call=h.calls.find(c=>c.url.endsWith("/reverse"));
  assert.equal(call.body.repair_key,"a".repeat(64));
  assert.equal(call.body.state_sha256,"b".repeat(64));
  assert.equal(call.body.preview_token,"reverse-preview");
  assert.equal("packet" in call.body,false);
});

test("a delayed preview cannot arm apply after the file changes",async()=>{
  const h=fixture();await h.context.bindPaymentRepairSettings(h.panel);
  let finish;
  h.state.post=async()=>new Promise(resolve=>{finish=resolve;});
  h.choose();const reading=h.get("[data-preview]").onclick();
  await new Promise(setImmediate);
  h.choose('{"plan":{"new":true}}');
  finish(result());await reading;
  assert.equal(h.get("[data-commit]").disabled,true);
  assert.equal(h.get("[data-review]").hidden,true);
});

test("already-applied files show their status instead of offering a duplicate apply",async()=>{
  const h=fixture();await h.context.bindPaymentRepairSettings(h.panel);
  h.state.post=async()=>({status:"already_applied",backup_url:"javascript:bad()"});
  h.choose();await h.get("[data-preview]").onclick();
  assert.match(h.get("[data-status]").textContent,/already applied/);
  assert.equal(h.get("[data-commit]").disabled,true);
  assert.equal(h.get("[data-backup]").innerHTML,"");
});
