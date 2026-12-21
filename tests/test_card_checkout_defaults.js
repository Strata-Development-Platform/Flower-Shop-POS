const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const app = fs.readFileSync("app/static/app.js","utf8");
function extract(start,end,context={}) {
  const a=app.indexOf(start), b=app.indexOf(end,a);
  assert.ok(a>=0 && b>a);
  return vm.runInNewContext("("+app.slice(a,b)+")",context);
}
const quoteFullPayment=extract("async function quoteFullPayment(","async function quoteOrderPayment(");
const quote=extract("async function quoteOrderPayment(","function taxPreview(",{quoteFullPayment});
const blank={payment_method:"credit_card",payment:null};

test("blank integrated amount follows edits and uses the pre-fee balance exactly once",async()=>{
  for(const base of [10.53,57.92]){
    const calls=[];
    const result=await quote(blank,"sandbox",async(url,body)=>{
      assert.equal(url,"/api/orders/quote");
      calls.push(body);
      return {before_credit_fee:base,grand_total:base+0.30,payment_total:body.payment?base+0.30:null};
    });
    assert.equal(calls.length,2);
    assert.equal(calls[1].payment.amount,base.toFixed(2));
    assert.equal(result.defaultCardPayment,calls[1].payment);
    assert.equal(result.defaultCardPayment.method,"credit_card");
    assert.equal(blank.payment,null);
  }
});
test("manual amounts, offline cards and other tenders stay unchanged",async()=>{
  for(const [mode,input] of [["",blank],["sandbox",{...blank,payment:{method:"credit_card",amount:"4"}}],
    ["production",{payment_method:"custom-voucher",payment:null}],
    ["",{payment_method:"custom-voucher",payment:{method:"custom-voucher",amount:"3.50"}}],
    ["sandbox",{payment_method:"cash"}],["sandbox",{charge_to_house_account:true}]]){
    let count=0;
    const result=await quote(input,mode,async()=>{count++;return {before_credit_fee:10}});
    assert.equal(count,1);
    assert.equal(result.defaultCardPayment,undefined);
  }
});
test("a changing quote blocks payment",async()=>{
  await assert.rejects(quote(blank,"production",async(_,b)=>({before_credit_fee:b.payment?11:10})),/total changed/);
});
test("only integrated Take Order shows the processor label",()=>{
  const options=extract("function paymentOptions(","async function openPaymentTypeCorrection(",{esc:String});
  const types={credit_mode:"offline",rows:[{code:"credit_card",name:"Credit"}]};
  assert.match(options(types,true,"sandbox"),/CardPointe sandbox/);
  assert.match(options(types,true,"production"),/Credit \(CardPointe\)/);
  assert.match(options(types),/Credit \(Offline \/ Terminal\)/);
  const production=options({...types,order_card_allow_external:true},true,"production");
  assert.match(production,/value="credit_card">Credit \(CardPointe\)/);
  assert.match(production,/value="credit_card_offline">Credit \(Offline \/ Terminal\)/);
  const sandbox=options({...types,order_card_allow_external:true},true,"sandbox");
  assert.match(sandbox,/Credit \(CardPointe sandbox\)/);
  assert.match(sandbox,/Credit \(Offline \/ Terminal\)/);
});
test("Check gateway distinguishes a recorded reversal from fresh confirmation",async()=>{
  const nodes=[],status={};
  const document={createElement:()=>{const node={append(){}};nodes.push(node);return node}};
  const window={};
  vm.runInNewContext(fs.readFileSync("app/static/cardpointe-sandbox.js","utf8"),{window,document});
  const panel={querySelector:key=>key==="[data-content]"?{append(){},replaceChildren(){}}:status};
  await window.POSCardPointeSandbox.bind(panel,{
    get:async()=>({attempts:[{id:"sale",amount_cents:5792,status:"posted",recorded_return:"voided"}]}),
    post:async()=>({local_status:"posted",observed_status:"voided"})
  });
  assert.ok(nodes.some(n=>n.textContent?.includes("Voided (POS record)")));
  await nodes.find(n=>n.textContent==="Check gateway").onclick();
  assert.match(status.textContent,/Voided — Verified/);
  assert.doesNotMatch(status.textContent,/unconfirmed/);
});

test("integrated full-balance quotes keep the per-sale waiver in both requests", async () => {
  const inputs = {...blank, waive_credit_card_fee:true};
  const calls = [];
  const quoteResult = await quote(inputs, "production", async (_, body) => {
    calls.push(body);
    return {before_credit_fee:107,grand_total:107,payment_total:body.payment ? 107 : null};
  });
  assert.deepEqual(calls.map(body=>body.waive_credit_card_fee), [true,true]);
  assert.equal(quoteResult.defaultCardPayment.amount,"107.00");
});

test("Take Order sends a waiver only for a checked card tender", () => {
  const method = {value:"credit_card"}, waiver = {checked:false};
  const fields = {"#p-method":method, "#p-waive-fee":waiver};
  const inputs = extract("function orderPriceInputs(", "function requiredContactIssue(", {
    $:id=>fields[id] || {value:""}, formItems:[], cust:null,
    deliveryFeeOverride:false, chargingHouseAccount:()=>false
  });
  assert.equal(inputs().waive_credit_card_fee, undefined);
  waiver.checked = true;
  for (const tender of ["credit_card", "credit_card_offline"]) {
    method.value = tender;
    assert.equal(inputs().payment_method, "credit_card");
    assert.equal(inputs().waive_credit_card_fee, true);
  }
  method.value = "cash";
  assert.equal(inputs().waive_credit_card_fee, undefined);
});
