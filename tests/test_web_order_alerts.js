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

test("one-time approval shows the order and amount, clears credentials and supports cancel",async()=>{
  const fields={reason:{value:""},username:{value:""},password:{value:""}};
  const summary={},submit={},cancel={};
  let close,removed=false;
  const dialog={
    setAttribute(){},showModal(){},remove(){removed=true;},
    querySelector:s=>({"form":{elements:fields},"[data-summary]":summary,
      '[type="submit"]':submit,'[type="button"]':cancel})[s],
    addEventListener:(event,fn)=>{if(event==="close")close=fn;},
    close(value){this.returnValue=value;close();}
  };
  const context={document:{createElement:()=>dialog,body:{append(){}}}};
  vm.runInNewContext(fs.readFileSync("app/static/web-orders.js","utf8"),context);
  const order={location:"West",key:"abcdef123456",details:{sender_name:"Test buyer"}};
  const pending=context.requestWebReturnApproval(order,"$5.27");
  assert.match(summary.textContent,/West.*ABCDEF123456.*Test buyer.*\$5\.27/);
  fields.reason.value="Sold out";fields.username.value="manager";fields.password.value="temporary fixture";
  dialog.close("approve");
  const result=await pending;
  assert.equal(result.reason,"Sold out");
  assert.equal(result.approval.username,"manager");
  assert.equal(fields.password.value,"");
  assert.ok(removed);
  const cancelled=context.requestWebReturnApproval(order,"$5.27");
  fields.password.value="discard";
  cancel.onclick();
  assert.equal(await cancelled,null);
  assert.equal(fields.password.value,"");
});
