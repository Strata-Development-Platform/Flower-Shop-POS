const test=require("node:test"),assert=require("node:assert/strict"),vm=require("node:vm"),fs=require("node:fs");
test("background FSN and storefront orders share sound, banner, reminders and preferences",async()=>{
  const ids=new Map(),memory=new Map(),sounds=[],listeners={};
  const $=id=>{if(!ids.has(id))ids.set(id,{});return ids.get(id);};
  let clock=20000;
  const context={Date:{now:()=>clock},$, $$:()=>[],document:{hidden:true,addEventListener:(name,fn)=>listeners[name]=fn},
    window:{addEventListener(){}},localStorage:{getItem:k=>memory.get(k),setItem:(k,v)=>memory.set(k,v)},
    AudioContext:class{state="running";resume(){}},setTimeout,clearTimeout};
  vm.createContext(context);
  vm.runInContext(fs.readFileSync("app/static/order-notifications.js","utf8"),context);
  vm.runInContext("globalThis.alerts=orderNotifications; orderNotifications.start(1,2,()=>new Promise(()=>{}),()=>{})",context);
  context.playFsnTone=(...args)=>sounds.push(args);
  await context.enableFsnSound();
  const row={source:"request",key:"one",status:"pending"};
  context.alerts.web({rows:[row]});
  assert.equal($("#order-alert").hidden,false);assert.equal($("#web-order-alert").hidden,false);
  assert.equal(sounds[0][0],"order-received");
  context.alerts.fsn({enabled:true,environment:"production",alerts:[{order_id:"2",revision:1}]});
  assert.equal($("#fsn-order-alert").hidden,false);assert.equal(sounds.length,1);
  $("#web-ack").onclick();assert.equal($("#web-order-alert").hidden,true);assert.equal($("#order-alert").hidden,false);
  clock+=15000;context.alerts.fsn({environment:"production",alerts:[]});
  assert.equal($("#order-alert").hidden,true);
  $("#order-alert-sound").value="door-chime";$("#order-alert-sound").onchange();
  await new Promise(r=>setImmediate(r));sounds.length=0;
  context.alerts.web({rows:[row,{...row,key:"two"}]});assert.equal(sounds[0][0],"door-chime");
  assert.equal(memory.get("pos.order-sound.1"),"door-chime");
  $("#web-ack").onclick();clock+=15000;context.alerts.web({rows:[row]});assert.equal(sounds.length,1);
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
