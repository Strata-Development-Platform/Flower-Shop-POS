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
const fullBalanceMethod=extract("function fullBalanceMethod(","async function quoteOrderPayment(");
const quote=extract("async function quoteOrderPayment(","function taxPreview(",{fullBalanceMethod});
const blank={payment_method:"credit_card",payment:null};
const custom="custom-d70e72b0cc4b272b33e64f23";

test("blank credit amounts follow edits and use the pre-fee balance exactly once",async()=>{
  for(const base of [10.53,57.92]){
    const calls=[];
    const result=await quote(blank,async(url,body)=>{
      assert.equal(url,"/api/orders/quote");
      calls.push(body);
      return {before_credit_fee:base,grand_total:base+0.30,payment_total:body.payment?base+0.30:null};
    });
    assert.equal(calls.length,2);
    assert.equal(calls[1].payment.amount,base.toFixed(2));
    assert.equal(result.defaultPayment,calls[1].payment);
    assert.equal(result.defaultPayment.method,"credit_card");
    assert.equal(blank.payment,null);
  }
});
test("a blank custom payment uses the current full balance and retains the shop's method",async()=>{
  const input={payment_method:custom,payment:null};
  for(const total of [32.10,40.15]){
    const result=await quote(input,async(_,body)=>({
      before_credit_fee:total,grand_total:total,payment_total:body.payment?Number(body.payment.amount):null
    }));
    assert.equal(result.defaultPayment.method,custom);
    assert.equal(result.defaultPayment.amount,total.toFixed(2));
    assert.equal(result.payment_total,total);
    assert.equal(input.payment,null);
  }
});
test("manual amounts, zero totals, cash, checks and unpaid workflows never default a payment",async()=>{
  for(const input of [{...blank,payment:{method:"credit_card",amount:"4"}},
    {payment_method:custom,payment:{method:custom,amount:"3.50"}},
    {payment_method:"cash"},{payment_method:"check"},{payment_method:"cod"},{payment_method:"write_off"},
    {payment_method:"house_account",charge_to_house_account:true},{payment_method:""}]){
    let count=0;
    const result=await quote(input,async()=>{count++;return {before_credit_fee:10}});
    assert.equal(count,1);
    assert.equal(result.defaultPayment,undefined);
  }
  assert.equal((await quote(blank,async()=>({before_credit_fee:0}))).defaultPayment,undefined);
});
test("a changing quote blocks payment",async()=>{
  for(const method of ["credit_card",custom]){
    await assert.rejects(quote({payment_method:method},async(_,b)=>({before_credit_fee:b.payment?11:10})),/total changed/);
  }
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
  const quoteResult = await quote(inputs, async (_, body) => {
    calls.push(body);
    return {before_credit_fee:107,grand_total:107,payment_total:body.payment ? 107 : null};
  });
  assert.deepEqual(calls.map(body=>body.waive_credit_card_fee), [true,true]);
  assert.equal(quoteResult.defaultPayment.amount,"107.00");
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
