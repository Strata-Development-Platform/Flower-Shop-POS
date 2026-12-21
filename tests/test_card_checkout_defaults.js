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
const quoteFullPayment=extract("async function quoteFullPayment(","function taxPreview(");
const requiresAmount=extract("function requiresPaymentAmount(","function orderCardMode(");

test("every collection method requires an amount, including integrated and offline cards",()=>{
  for (const method of ["cash","check","credit_card","credit_card_offline","custom-voucher"]) {
    assert.equal(requiresAmount(method), true, method);
  }
  for (const method of ["","cod","write_off","house_account"]) {
    assert.equal(requiresAmount(method), false, method);
  }
});

test("the proposed full payment follows edits and uses the pre-fee balance once",async()=>{
  for(const method of ["cash","check","credit_card","custom-voucher"]){
    for(const base of [10.53,57.92]){
      const inputs={payment_method:method,payment:null};
      const calls=[];
      const result=await quoteFullPayment(inputs,base,async(url,body)=>{
        assert.equal(url,"/api/orders/quote");
        calls.push(body);
        const total=method==="credit_card" ? base+0.30 : base;
        return {before_credit_fee:base,grand_total:total,payment_total:total};
      });
      assert.equal(calls.length,1);
      assert.equal(calls[0].payment.amount,base.toFixed(2));
      assert.equal(result.payment,calls[0].payment);
      assert.equal(result.payment.method,method);
      assert.equal(inputs.payment,null);
    }
  }
});

test("a zero, changed or incomplete full payment cannot be accepted",async()=>{
  const inputs={payment_method:"credit_card"};
  await assert.rejects(quoteFullPayment(inputs,0,async()=>assert.fail()),/greater than zero/);
  for (const changed of [{before_credit_fee:11,grand_total:11,payment_total:11},
    {before_credit_fee:10,grand_total:10,payment_total:9}]) {
    await assert.rejects(quoteFullPayment(inputs,10,async()=>changed),/total changed/);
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

test("the full balance offer preserves the per-sale card fee waiver", async () => {
  const inputs = {payment_method:"credit_card", payment:null, waive_credit_card_fee:true};
  const result = await quoteFullPayment(inputs, 107, async (_, body) => {
    assert.equal(body.waive_credit_card_fee, true);
    return {before_credit_fee:107,grand_total:107,payment_total:107};
  });
  assert.equal(result.payment.amount,"107.00");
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
