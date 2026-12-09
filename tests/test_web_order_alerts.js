const test=require("node:test"),assert=require("node:assert/strict"),vm=require("node:vm"),fs=require("node:fs");
test("acknowledge silences the current web alert and a new order alerts again",async()=>{
  let rows=[{source:"card",key:"first",status:"pending"}],sounds=0,clock=15000;
  const message={},banner={hidden:true,querySelector:()=>message},ack={},sound={};
  const context={state:{tab:"today"},Date:{now:()=>clock},mayOpen:()=>true,
    $:id=>({"#web-order-alert":banner,"#web-ack":ack,"#web-sound":sound})[id],
    document:{addEventListener(){}},setInterval(){},jget:async()=>({rows}),playFsnTone(){sounds++;}};
  vm.runInNewContext(fs.readFileSync("app/static/web-orders.js","utf8"),context);
  context.startWebOrderAlerts();
  await new Promise(resolve=>setImmediate(resolve));
  assert.equal(banner.hidden,false);
  assert.equal(sounds,1);
  ack.onclick();
  clock+=15000;
  await context.pollWebOrders();
  assert.equal(banner.hidden,true);
  assert.equal(sounds,1);
  rows.push({source:"request",key:"second",status:"pending"});
  await context.pollWebOrders();
  assert.equal(banner.hidden,false);
  assert.equal(sounds,2);
  rows=[];
  await context.pollWebOrders();
  assert.equal(banner.hidden,true);
});
