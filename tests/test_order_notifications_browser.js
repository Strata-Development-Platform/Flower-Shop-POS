const test=require("node:test");
const assert=require("node:assert/strict");
const fs=require("node:fs");
const http=require("node:http");
const chrome=require("puppeteer-core");

test("Shop settings preview and save only shared notification preferences without connecting FSN",async t=>{
  const browser=await chrome.launch({executablePath:process.env.POS_TEST_CHROMIUM,headless:true,args:["--no-sandbox"]});
  t.after(()=>browser.close());
  const page=await browser.newPage();
  const errors=[];
  page.on("pageerror",error=>errors.push(error.message));
  const read=name=>fs.readFileSync("app/static/"+name,"utf8");
  await page.setContent(read("index.html").replace(/<script[^>]*><\/script>/g,""));
  await page.addScriptTag({content:`
    const startStaffWorkspace=()=>new Promise(()=>{}),terminalPrint={start(){},editor:()=>""};
    const mayOpen=()=>true,setMenu=()=>{},setWorkspace=()=>{},pageHeading=()=>"",staffLocationHeaders=()=>({});
    const businessDay=()=>"2026-12-13",wireOutIntake=null,highlightCheckoutRequirements=()=>[];
    const saves=[],played=[];
    const settings=[
      {key:"fsn_alert_enabled",value:"1",kind:"bool",label:"Play order sounds"},
      {key:"order_alert_web",value:"1",kind:"bool",label:"Website orders"},
      {key:"order_alert_wire",value:"1",kind:"bool",label:"Wire service orders"},
      {key:"fsn_alert_sound",value:"urgent",options:[["urgent","Urgent"],["bell","Bell"],["silent","Silent"]]},
      {key:"fsn_alert_volume",value:"loud",percent:55}];
    window.fetch=async(url,options)=>{
      if(url!=="/api/settings")throw Error("Unexpected request "+url);
      if(!options.method)return Response.json(settings);
      saves.push(JSON.parse(options.body));
      return Response.json({ok:true,notifications:{alert_enabled:true,alert_sound:"bell",alert_volume:"37",
        alert_web_enabled:true,alert_wire_enabled:false}});
    };
  `});
  for(const name of ["pos-common.js","order-notifications.js","app.js"])await page.addScriptTag({content:read(name)});
  assert.deepEqual(errors,[]);
  await page.evaluate(async()=>{
    previewFsnSound=(sound,volume)=>{played.push([sound,volume]);fsnPlaybackPurpose="preview";};
    await show("settings");
  });
  await page.click('[data-settings-tab="notifications"]');
  assert.equal(await page.$eval("#notification-level",el=>el.textContent),"55%");
  await page.select("#notification-sound","silent");
  assert.equal(await page.$eval("#notification-preview",el=>el.disabled),true);
  await page.select("#notification-sound","bell");
  await page.$eval("#notification-volume",el=>{el.value="37";el.dispatchEvent(new Event("input",{bubbles:true}));});
  assert.equal(await page.$eval("#notification-level",el=>el.textContent),"37%");
  await page.click("#notification-preview");
  assert.deepEqual(await page.evaluate(()=>played),[["bell","37"]]);
  await page.click("#notification-stop");
  assert.equal(await page.evaluate(()=>fsnPlaybackPurpose),null);
  assert.equal(await page.evaluate(()=>saves.length),0);
  await page.click('[data-key="order_alert_wire"]');
  await page.click('#settings-notifications [data-save-settings]');
  await page.waitForSelector(".toast");
  assert.deepEqual(await page.evaluate(()=>saves),[{fsn_alert_enabled:"1",order_alert_web:"1",
    order_alert_wire:"0",fsn_alert_volume:"37",fsn_alert_sound:"bell"}]);
  assert.equal(await page.evaluate(()=>orderNotifications.wireEnabled()),false);
  assert.deepEqual(errors,[]);
});

for(const demo of [false,true])test("an inactive POS tab plays the shared sound for each inbox in "+(demo?"the demo":"a regular shop"),async t=>{
  const recording="/static/new-order-received.wav";
  const prefs=demo?{alert_sound:"youve-got-order",alert_enabled:true,alert_volume:"loud",
                    alert_web_enabled:true,alert_wire_enabled:true}:{};
  const read=name=>fs.readFileSync("app/static/"+name,"utf8");
  const markup=read("index.html").match(/<details id="order-audio-options"[\s\S]*?(?=<section id="standing-alerts")/)[0];
  let web=[],fsn=[];
  const server=http.createServer((req,res)=>{
    if(req.url==="/"){
      res.setHeader("Content-Type","text/html");
      return res.end(markup+'<div id="nav-wire-services"><span data-wire-provider="fsn"></span></div>');
    }
    if(req.url===recording){
      res.setHeader("Content-Type","audio/wav");
      return res.end(fs.readFileSync("app"+recording));
    }
    if(req.url.startsWith("/api/fsn/inbox"))return res.end(JSON.stringify({...prefs,environment:demo?"development":"production",enabled:true,alerts:fsn}));
    if(req.url.startsWith("/api/web-orders"))return setTimeout(()=>res.end(JSON.stringify({...prefs,rows:web})),req.url.includes("wait=true")?1200:0);
    res.writeHead(404).end();
  });
  await new Promise(resolve=>server.listen(0,"127.0.0.1",resolve));
  t.after(()=>{server.closeAllConnections();server.close();});
  const browser=await chrome.launch({executablePath:process.env.POS_TEST_CHROMIUM,headless:process.env.POS_TEST_HEADLESS==="1",
    args:["--no-sandbox"],ignoreDefaultArgs:["--disable-background-timer-throttling","--disable-renderer-backgrounding","--disable-backgrounding-occluded-windows"]});
  t.after(()=>browser.close());
  const page=await browser.newPage();
  await page.goto("http://127.0.0.1:"+server.address().port);
  await page.addScriptTag({content:`
    const $=s=>document.querySelector(s), $$=s=>document.querySelectorAll(s);
    const state={tab:"today"},activeStaff={staff_id:42,location:1,demo_generation:${demo?'"fresh"':"null"}};
    const mayOpen=()=>true,jget=async url=>(await fetch(url)).json();
    const started=[];
    const speak=speechSynthesis.speak.bind(speechSynthesis);
    speechSynthesis.speak=message=>{
      started.push({background:document.hidden,running:fsnAudio.state,text:message.text,volume:message.volume});
      speak(message);
    };
    const start=AudioBufferSourceNode.prototype.start;
    AudioBufferSourceNode.prototype.start=function(...args){started.push({background:document.hidden,running:this.context.state});return start.apply(this,args);};
  `});
  for(const name of ["order-notifications.js","fsn-orders.js","web-orders.js"])await page.addScriptTag({content:read(name)});
  await page.evaluate(()=>{startWebOrderAlerts();startFsnOrderAlerts();});
  await page.click("summary");
  await page.waitForFunction(()=>fsnAudio?.state==="running");
  if(!demo)await page.waitForFunction(()=>orderVoice?.duration>0);
  // Full Chromium activates the second tab. Headless Shell opens separate windows.
  const other=await browser.newPage();
  await other.bringToFront();
  if(process.env.POS_TEST_HEADLESS==="1" && !await page.evaluate(()=>document.hidden)){
    const session=await page.createCDPSession();
    const {windowId}=await session.send("Browser.getWindowForTarget");
    await session.send("Browser.setWindowBounds",{windowId,bounds:{windowState:"minimized"}});
  }
  await page.waitForFunction(()=>document.hidden,{polling:100});
  web=[{source:"request",key:"first",status:"pending"}];
  await page.waitForFunction(()=>started.some(s=>s.background && s.running==="running"),{polling:100});
  assert.equal(await page.$eval("#web-order-alert",el=>el.checkVisibility()),true);
  web=[];await page.waitForFunction(()=>document.querySelector("#order-alert").hidden,{polling:100});
  const before=await page.evaluate(()=>started.length);
  fsn=[{order_id:"123",revision:1}];
  await page.waitForFunction(n=>started.length>n,{polling:100},before);
  assert.equal(await page.$eval("#fsn-order-alert",el=>el.checkVisibility()),true);
  assert.equal(await page.evaluate(()=>document.hidden),true);
  if(demo){
    const announcements=await page.evaluate(()=>started);
    assert.equal(announcements.length,2);
    for(const voice of announcements){
      assert.equal(voice.text,"You've got a new order!");
      assert.ok(voice.background && Math.abs(voice.volume-.55)<.001);
    }
  }
});
