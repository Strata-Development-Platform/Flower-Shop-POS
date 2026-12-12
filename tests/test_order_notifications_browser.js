const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const http=require("node:http");
const {chromium}=require("playwright");

test("an inactive POS tab plays the shared sound for each inbox",async t=>{
  const read=name=>fs.readFileSync("app/static/"+name,"utf8");
  const markup=read("index.html").match(/<details id="order-audio-options"[\s\S]*?(?=<section id="standing-alerts")/)[0];
  let web=[],fsn=[];
  const server=http.createServer((req,res)=>{
    if(req.url==="/"){
      res.setHeader("Content-Type","text/html");
      return res.end(markup+'<div id="nav-wire-services"><span data-wire-provider="fsn"></span></div>');
    }
    if(req.url==="/static/new-order-received.wav"){
      res.setHeader("Content-Type","audio/wav");
      return res.end(fs.readFileSync("app/static/new-order-received.wav"));
    }
    if(req.url.startsWith("/api/fsn/inbox"))return res.end(JSON.stringify({environment:"production",enabled:true,alerts:fsn}));
    if(req.url.startsWith("/api/web-orders"))return setTimeout(()=>res.end(JSON.stringify({rows:web})),req.url.includes("wait=true")?1200:0);
    res.writeHead(404).end();
  });
  await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));
  t.after(()=>{server.closeAllConnections();server.close();});
  const browser=await chromium.launch({executablePath:process.env.POS_TEST_CHROMIUM,headless:process.env.POS_TEST_HEADLESS==="1",
    ignoreDefaultArgs:["--disable-background-timer-throttling","--disable-renderer-backgrounding","--disable-backgrounding-occluded-windows"]});
  t.after(()=>browser.close());
  const context=await browser.newContext(),page=await context.newPage();
  await page.goto("http://127.0.0.1:"+server.address().port);
  await page.addScriptTag({content:`
    const $=s=>document.querySelector(s), $$=s=>document.querySelectorAll(s);
    const state={tab:"today"},activeStaff={staff_id:42,location:1};
    const mayOpen=()=>true,jget=async url=>(await fetch(url)).json();
    const started=[];
    const start=AudioBufferSourceNode.prototype.start;
    AudioBufferSourceNode.prototype.start=function(...args){started.push({background:document.hidden,running:this.context.state});return start.apply(this,args);};
  `});
  for(const name of ["order-notifications.js","fsn-orders.js","web-orders.js"])await page.addScriptTag({content:read(name)});
  await page.evaluate(()=>{startWebOrderAlerts();startFsnOrderAlerts();});
  await page.locator("summary").click();
  await page.waitForFunction(()=>fsnAudio?.state==="running" && orderVoice?.duration>0);
  const other=await context.newPage();
  const devtools=await context.newCDPSession(page);
  await devtools.send("Emulation.setFocusEmulationEnabled",{enabled:false});
  await other.bringToFront();
  await page.waitForFunction(()=>document.hidden,null,{polling:100});
  web=[{source:"request",key:"first",status:"pending"}];
  await page.waitForFunction(()=>started.some(s=>s.background && s.running==="running"),null,{polling:100});
  assert.equal(await page.locator("#web-order-alert").isVisible(),true);
  web=[];await page.waitForFunction(()=>document.querySelector("#order-alert").hidden,null,{polling:100});
  const before=await page.evaluate(()=>started.length);
  fsn=[{order_id:"123",revision:1}];
  await page.waitForFunction(n=>started.length>n,before,{polling:100});
  assert.equal(await page.locator("#fsn-order-alert").isVisible(),true);
  assert.equal(await page.evaluate(()=>document.hidden),true);
});
