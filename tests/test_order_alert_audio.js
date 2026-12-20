const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const path=require('node:path');
const test=require('node:test');
const vm=require('node:vm');
const source=['order-notifications.js','fsn-orders.js'].map(name=>readFileSync(path.join(__dirname,'../app/static',name),'utf8')).join('\n');

function audio({speech=true}={}) {
  const tones=[],envelopes=[],spoken=[],timers=new Map();let nextTimer=0,cancels=0;
  const provider={},nodes=new Map([['#nav-wire-services',{querySelector:()=>provider}],['#fsn-order-alert',{}],
    ['#fsn-order-alert-message',{}],['#fsn-enable-sound',{}]]);
  class AudioContext {
    state='running';currentTime=0;
    async resume(){}
    createOscillator(){
      const tone={frequency:{},starts:[],stops:[],connect:node=>node,start(time){this.starts.push(time);},stop(time){this.stops.push(time);},disconnect(){}};
      tones.push(tone);return tone;
    }
    createGain(){
      const values=[];envelopes.push(values);
      return {gain:{setValueAtTime(value,time){values.push({value,time});},exponentialRampToValueAtTime(value,time){values.push({value,time});}},connect(){return this;},disconnect(){}};
    }
  }
  const context=vm.createContext({AudioContext,$:selector=>nodes.get(selector),$$:()=>[],toast(){},
    setTimeout(fn){const id=++nextTimer;timers.set(id,fn);return id;},clearTimeout:id=>timers.delete(id),
    ...(speech?{SpeechSynthesisUtterance:class {constructor(text){this.text=text;}},
      speechSynthesis:{getVoices:()=>[{name:'Device English',lang:'en-US',localService:true}],speak:message=>spoken.push(message),cancel(){cancels++;}}}:{})});
  vm.runInContext(source,context);
  return {context,tones,envelopes,spoken,nodes,timers,get cancels(){return cancels;},
    runTimers(){const queued=[...timers.values()];timers.clear();queued.forEach(fn=>fn());}};
}
const pending=(sound='youve-got-order',volume='55')=>({enabled:true,environment:'production',alert_enabled:true,
  alert_sound:sound,alert_volume:volume,alerts:[{order_id:'1',revision:1}]});

test('every musical alert honors mute and a continuous volume level without clipping',async()=>{
  const ui=audio();
  const sounds=['chime','bell','urgent','shop-bell','shop-alarm','counter-bell','double-bell','door-chime','garden-chimes'];
  for(const sound of sounds) {
    const before=ui.tones.length;
    await ui.context.previewFsnSound(sound,'0');assert.equal(ui.tones.length,before,sound+' muted');
    let start=ui.envelopes.length;
    await ui.context.previewFsnSound(sound,'37');
    const low=Math.max(...ui.envelopes.slice(start).flat().map(v=>v.value));
    start=ui.envelopes.length;
    await ui.context.previewFsnSound(sound,'100');
    const high=Math.max(...ui.envelopes.slice(start).flat().map(v=>v.value));
    assert.ok(low>0 && low<high && high<=.8,sound);
    assert.ok(Math.abs(low/high-.37)<.001,sound+' exact relative level');
  }
});

test('bell and chime options have resonant overtones and audible decaying rings',async()=>{
  for(const sound of ['counter-bell','double-bell','door-chime','garden-chimes']) {
    const ui=audio();await ui.context.previewFsnSound(sound,75);
    assert.ok(ui.tones.length>=4,sound);
    assert.ok(new Set(ui.tones.map(t=>t.frequency.value)).size>=4,sound+' overtones');
    assert.ok(Math.max(...ui.tones.flatMap(t=>t.stops).filter(Number.isFinite))>1.4,sound+' decay');
    assert.ok(ui.envelopes.every(values=>values.at(-1).value<.001),sound+' fades out');
  }
});

test('all spoken announcements use the exact phrase and selected 0–100% volume',async()=>{
  const ui=audio();
  for(const [sound,text] of [['youve-got-order',"You've got a new order!"],['order-received','New order received.'],
      ['attention-order','Attention please. A new order is waiting.']]) {
    for(const percent of [1,37,100]) {
      await ui.context.previewFsnSound(sound,String(percent));ui.runTimers();
      const message=ui.spoken.at(-1);assert.equal(message.text,text);assert.equal(message.volume,percent/100);
      assert.equal(message.voice.name,'Device English');
    }
  }
  const count=ui.spoken.length;
  await ui.context.previewFsnSound('youve-got-order','0');ui.runTimers();assert.equal(ui.spoken.length,count);
});

test('Stop preview cancels queued speech and ringing, and a newer preview replaces an older one',async()=>{
  const ui=audio();
  await ui.context.previewFsnSound('youve-got-order',70);
  ui.context.stopFsnSound();ui.runTimers();assert.equal(ui.spoken.length,0);
  assert.ok(ui.tones.every(t=>t.stops.includes(undefined)));
  await ui.context.previewFsnSound('youve-got-order',70);
  await ui.context.previewFsnSound('order-received',25);ui.runTimers();
  assert.equal(ui.spoken.length,1);assert.equal(ui.spoken[0].text,'New order received.');
  ui.context.stopFsnSound();assert.equal(ui.cancels,1);
});

test('acknowledging, muting and disabling outstanding alerts immediately cancel speech',async()=>{
  for(const update of [{alerts:[]},{alert_volume:'0'},{alert_enabled:false},{alert_sound:'silent'}]) {
    const ui=audio();await ui.context.enableFsnSound();
    ui.context.displayFsnAlerts(pending());ui.runTimers();assert.equal(ui.spoken.length,1);
    ui.context.displayFsnAlerts({...pending(),...update});
    assert.equal(ui.cancels,1);ui.context.playFsnAlert();ui.runTimers();assert.equal(ui.spoken.length,1);
    assert.equal(ui.nodes.get('#fsn-order-alert').hidden,!({...pending(),...update}).alerts.length);
  }
});

test('settings previews survive normal empty-inbox polls and speech-less devices retain an audible fallback',async()=>{
  const ui=audio();await ui.context.previewFsnSound('youve-got-order',60);
  ui.context.displayFsnAlerts({...pending(),alerts:[]});ui.runTimers();assert.equal(ui.spoken.length,1);
  const fallback=audio({speech:false});await fallback.context.previewFsnSound('youve-got-order',60);
  assert.ok(fallback.tones.length>=4);assert.equal(fallback.timers.size,0);
});

test('muting one source keeps both banners and only rings for the enabled inbox',async()=>{
  for(const active of ['web','wire']){
    const ui=audio();
    ui.nodes.set('#web-order-alert',{});
    ui.nodes.set('#order-alert',{});
    await ui.context.enableFsnSound();
    const alerts=vm.runInContext('orderNotifications',ui.context);
    const prefs={alert_enabled:true,alert_sound:'double-bell',alert_volume:'37',
      alert_web_enabled:active==='web',alert_wire_enabled:active==='wire'};
    const inbox={
      web: rows=>alerts.web({...prefs,rows}),
      wire: orders=>alerts.fsn({...prefs,environment:'production',alerts:orders})
    };
    const orders={web:[{source:'card',key:'1',status:'pending'}],wire:[{order_id:'1',revision:1}]};
    const muted=active==='wire'?'web':'wire';
    inbox[muted](orders[muted]);
    assert.equal(ui.nodes.get('#order-alert').hidden,false);
    assert.equal(ui.tones.length,0);
    inbox[active](orders[active]);
    assert.equal(ui.tones.length,8);
    assert.equal(ui.nodes.get('#web-order-alert').hidden,false);
    assert.equal(ui.nodes.get('#fsn-order-alert').hidden,false);
    inbox[active]([]);
    assert.equal(ui.nodes.get('#order-alert').hidden,false);
    assert.ok(ui.tones.every(t=>t.stops.includes(undefined)));
    assert.equal(alerts.shouldRing(),false);
    inbox[muted]([]);
    assert.equal(ui.nodes.get('#order-alert').hidden,true);
  }
});

test('Stop preview also cancels a preview that is still waiting for the audio device',async()=>{
  const ui=audio();
  let resume;
  ui.context.AudioContext.prototype.resume=()=>new Promise(resolve=>{resume=resolve;});
  const loading=ui.context.previewFsnSound('double-bell',60);
  ui.context.stopOrderPreview();
  resume();
  await loading;
  assert.equal(ui.tones.length,0);
});

test('default announcement plays the packaged voice buffer while the document is hidden',async()=>{
  const ui=audio(),starts=[];
  const bytes=readFileSync(path.join(__dirname,'../app/static/new-order-received.wav'));
  assert.equal(bytes.toString('ascii',0,4),'RIFF');
  assert.equal(bytes.toString('ascii',8,12),'WAVE');
  ui.context.document={hidden:true};
  ui.context.fetch=async url=>{
    assert.equal(url,'/static/new-order-received.wav');
    return {ok:true,arrayBuffer:async()=>bytes};
  };
  const buffer={duration:1.52};
  ui.context.AudioContext.prototype.decodeAudioData=async value=>{assert.equal(value,bytes);return buffer;};
  ui.context.AudioContext.prototype.createBufferSource=function(){
    return {connect:n=>n,start(){starts.push(this.buffer);},stop(){}};
  };
  await ui.context.enableFsnSound();
  ui.context.displayFsnAlerts(pending('order-received'));
  assert.deepEqual(starts,[buffer]);
  assert.equal(ui.spoken.length,0);
});

test('both demo inboxes play the shared You’ve got a new order recording and ignore a previous shop override',async()=>{
  for(const first of ['web','wire']){
    const ui=audio({speech:false}),starts=[],requests=[];
    const bytes=readFileSync(path.join(__dirname,'../app/static/demo-youve-got-order.wav'));
    assert.equal(bytes.toString('ascii',0,4),'RIFF');
    assert.equal(bytes.toString('ascii',8,12),'WAVE');
    for(const key of ['order-alert','web-order-alert','order-alert-sound','order-audio-options','order-alert-test','web-ack']){
      ui.nodes.set('#'+key,{});
    }
    ui.context.document={hidden:true,addEventListener(){}};
    ui.context.window={addEventListener(){}};
    ui.context.localStorage=new Map([['pos.order-sound.102','silent'],['pos.order-sound.demo.previous.102','silent']]);
    ui.context.localStorage.getItem=key=>ui.context.localStorage.get(key);
    ui.context.localStorage.setItem=(key,value)=>ui.context.localStorage.set(key,value);
    ui.context.fetch=async url=>{requests.push(url);return {ok:true,arrayBuffer:async()=>bytes};};
    ui.context.AudioContext.prototype.decodeAudioData=async value=>value;
    ui.context.AudioContext.prototype.createBufferSource=()=>({
      connect(node){this.gain=node.gain;return node;},start(){starts.push([this.buffer,this.gain.value]);},stop(){}
    });
    const alerts=vm.runInContext('orderNotifications',ui.context);
    const idle=()=>new Promise(()=>{});
    alerts.start(102,1,idle,idle,null,'fresh');
    await ui.context.enableFsnSound();
    const prefs={alert_enabled:true,alert_sound:'youve-got-order',alert_volume:'loud',
      alert_web_enabled:true,alert_wire_enabled:true};
    const send={
      web:()=>alerts.web({...prefs,rows:[{source:'request',key:'abc',status:'pending'}]}),
      wire:()=>alerts.fsn({...prefs,environment:'development',alerts:[{order_id:'123',revision:1}]})
    };
    send[first]();
    assert.deepEqual(starts,[[bytes,.55]]);
    send[first==='web'?'wire':'web']();
    assert.equal(starts.length,1);
    assert.deepEqual(requests,['/static/demo-youve-got-order.wav']);
    for(const key of ['#order-alert','#web-order-alert','#fsn-order-alert'])assert.equal(ui.nodes.get(key).hidden,false);
  }
});
