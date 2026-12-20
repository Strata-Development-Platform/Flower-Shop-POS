"use strict";
let fsnAudio=null;
let orderVoice=null, loadingOrderVoice=null;
let defaultOrderSound="order-received";
const ORDER_RECORDINGS={"order-received":"/static/new-order-received.wav","attention-order":"/static/demo-attention.wav"};

// Browser speech options have no recording to fetch.
function loadOrderVoice(){
  if(!ORDER_RECORDINGS[defaultOrderSound])return;
  if(!loadingOrderVoice && fsnAudio?.decodeAudioData && typeof fetch==="function"){
    loadingOrderVoice=fetch(ORDER_RECORDINGS[defaultOrderSound]).then(response=>{
      if(!response.ok)throw new Error("Order voice unavailable");
      return response.arrayBuffer();
    }).then(bytes=>fsnAudio.decodeAudioData(bytes)).then(buffer=>{orderVoice=buffer;}).catch(()=>{});
  }
  return loadingOrderVoice;
}
const FSN_TONES = {chime: [660, 880], bell: [784, 523], urgent: [880, 1047, 880],
  "shop-bell": [1568, 2093, 1568, 2093, 1568, 2093],
  "shop-alarm": [740, 1480, 740, 1480, 740, 1480], silent: []};
const FSN_GAIN = {standard: .11, loud: .44, maximum: .8};
const FSN_BELLS = {
  "counter-bell": {notes:[[1047,0]],partials:[1,2.756,5.404,8.933],decay:2.6},
  "double-bell": {notes:[[1047,0],[1047,.38]],partials:[1,2.756,5.404,8.933],decay:2.1},
  "door-chime": {notes:[[659,0],[523,.48]],partials:[1,2,3.01,4.2],decay:1.9},
  "garden-chimes": {notes:[[784,0],[988,.23],[1175,.46],[1568,.69]],partials:[1,2.01,4.03,6.1],decay:1.5},
};
const FSN_SPOKEN = {"youve-got-order":"You've got a new order!", "order-received":"New order received.",
  "attention-order":"Attention please. A new order is waiting."};
const fsnSoundSources = new Set();
let fsnSpeech = null;
let fsnSpeechTimer = null;
let fsnSoundGeneration = 0;
let fsnPlaybackPurpose = null;

function fsnVolumePercent(value) {
  if (value === "standard") return 14;
  if (value === "loud" || value == null) return 55;
  if (value === "maximum") return 100;
  const number = Number(value);
  return Number.isFinite(number) ? Math.max(0,Math.min(100,number)) : 55;
}

function stopFsnSound() {
  ++fsnSoundGeneration;
  fsnPlaybackPurpose=null;
  if (fsnSpeechTimer !== null) {clearTimeout(fsnSpeechTimer);fsnSpeechTimer=null;}
  if (fsnSpeech) {globalThis.speechSynthesis?.cancel();fsnSpeech=null;}
  for (const source of fsnSoundSources) {try {source.stop();} catch { /* Already ended. */ }}
  fsnSoundSources.clear();
}

function trackFsnSource(source, envelope) {
  fsnSoundSources.add(source);
  source.onended=()=>{fsnSoundSources.delete(source);source.disconnect?.();envelope?.disconnect?.();};
  return source;
}

function playFsnBell(kind, peak, start=fsnAudio.currentTime) {
  const bell=FSN_BELLS[kind] || FSN_BELLS['counter-bell'];
  for(const [frequency,offset] of bell.notes) {
    // Inharmonic partials and independently decaying overtones model struck metal,
    // rather than a sequence of plain notification beeps. Keep headroom when rings overlap.
    bell.partials.forEach((ratio,index)=>{
      const envelope=fsnAudio.createGain(), tone=trackFsnSource(fsnAudio.createOscillator(),envelope);
      const time=start+offset, duration=bell.decay/(1+index*.42), strength=peak*[.46,.23,.12,.06][index];
      tone.type='sine';tone.frequency.value=frequency*ratio;
      envelope.gain.setValueAtTime(.00001,time);
      envelope.gain.exponentialRampToValueAtTime(Math.max(.00002,strength),time+.004);
      envelope.gain.exponentialRampToValueAtTime(.00001,time+duration);
      tone.connect(envelope).connect(fsnAudio.destination);
      tone.start(time);tone.stop(time+duration+.02);
    });
  }
}

function playFsnSpeech(sound, percent, peak) {
  const synthesis=globalThis.speechSynthesis, Utterance=globalThis.SpeechSynthesisUtterance;
  // An audible bell remains available on devices without speech support.
  playFsnBell('counter-bell',peak*.7);
  if(!synthesis || !Utterance)return;
  const generation=fsnSoundGeneration;
  const speak=()=>{
    fsnSpeechTimer=null;
    if(generation!==fsnSoundGeneration)return;
    const message=new Utterance(FSN_SPOKEN[sound]);
    message.lang='en-US';message.volume=percent/100;message.rate=.96;message.pitch=1;
    const voices=synthesis.getVoices?.() || [];
    const voice=voices.find(v=>v.localService && /^en[-_]US$/i.test(v.lang))
      || voices.find(v=>v.default && /^en\b/i.test(v.lang)) || voices.find(v=>/^en\b/i.test(v.lang));
    if(voice)message.voice=voice;
    fsnSpeech=message;
    const clear=()=>{if(fsnSpeech===message)fsnSpeech=null;};
    message.onend=clear;message.onerror=clear;
    try{synthesis.speak(message);}catch{clear();}
  };
  if(fsnPlaybackPurpose==="preview")fsnSpeechTimer=setTimeout(speak,260);
  else speak();
}

function playFsnTone(sound, alertVolume = "loud", purpose = "alert") {
  stopFsnSound();
  if (fsnAudio?.state !== "running") return;
  const percent=fsnVolumePercent(alertVolume);
  if(percent===0 || sound==='silent')return;
  fsnPlaybackPurpose=purpose;
  const peak = FSN_GAIN[alertVolume] ?? .8*percent/100;
  if(FSN_BELLS[sound]) {playFsnBell(sound,peak);return;}
  if(sound===defaultOrderSound && ORDER_RECORDINGS[sound] && orderVoice){
    const gain=fsnAudio.createGain(),voice=trackFsnSource(fsnAudio.createBufferSource(),gain);
    gain.gain.value=percent/100;voice.buffer=orderVoice;
    voice.connect(gain).connect(fsnAudio.destination);voice.start();
    return;
  }
  if(FSN_SPOKEN[sound]) {playFsnSpeech(sound,percent,peak);return;}
  const start = fsnAudio.currentTime;
  const shop = sound === "shop-bell" || sound === "shop-alarm";
  const step = shop ? .52 : .19, duration = shop ? .43 : .17;
  for (const [index, frequency] of (FSN_TONES[sound] ?? FSN_TONES.urgent).entries()) {
    const time = start + index * step;
    const volume = fsnAudio.createGain();
    const tone = trackFsnSource(fsnAudio.createOscillator(),volume);
    tone.frequency.value = frequency;
    tone.type = shop ? "square" : "sine";
    volume.gain.setValueAtTime(.001, time);
    volume.gain.exponentialRampToValueAtTime(peak, time + .02);
    if (shop) volume.gain.setValueAtTime(peak, time + duration - .07);
    volume.gain.exponentialRampToValueAtTime(.001, time + duration - .01);
    tone.connect(volume).connect(fsnAudio.destination);
    tone.start(time);
    tone.stop(time + duration);
  }
}


const orderNotifications=(()=>{
  let prefs={alert_enabled:true,alert_sound:defaultOrderSound,alert_volume:"loud"};
  let fsnKeys=[], webKeys=[], acknowledged=new Set(), selected="", storageKey="", lastPlayed=0;
  let started=false;
  const el=s=>typeof $==="function" ? $(s) : document.querySelector(s);
  const load=key=>{try{return localStorage.getItem(key);}catch{return null;}};
  const save=(key,value)=>{try{localStorage.setItem(key,value);}catch{}};
  const sound=()=>selected || prefs.alert_sound || defaultOrderSound;
  const webEnabled=()=>prefs.alert_web_enabled!==false;
  const wireEnabled=()=>prefs.alert_wire_enabled!==false;
  const audible=()=>prefs.alert_enabled!==false && prefs.alert_sound!=="silent" && sound()!=="silent"
    && fsnVolumePercent(prefs.alert_volume)>0 && (webEnabled() || wireEnabled());
  const webCount=()=>webKeys.filter(k=>!acknowledged.has(k)).length;
  const pending=()=>fsnKeys.length>0 || webCount()>0;
  // A muted inbox still needs its banner, review link and acknowledgement.
  const shouldRing=()=>audible() && ((wireEnabled() && fsnKeys.length>0) || (webEnabled() && webCount()>0));
  function message(selector,value){
    const label=el(selector);
    if(label && label.textContent!==value)label.textContent=value;
  }
  function paint(){
    const group=el("#order-alert"), web=el("#web-order-alert"), fsn=el("#fsn-order-alert");
    if(group)group.hidden=!pending();
    if(web)web.hidden=!webCount();
    if(fsn)fsn.hidden=!fsnKeys.length;
    message("#web-order-message",webCount()+" storefront order"+(webCount()===1?" needs":"s need")+" attention");
    updateFsnSoundButtons();
  }
  function notify(fresh=false){
    if(!shouldRing() || fsnAudio?.state!=="running")return;
    const play=()=>{
      if(!shouldRing() || fsnAudio?.state!=="running")return;
      const now=Date.now(), previous=Math.max(lastPlayed,Number(load(storageKey+".played"))||0);
      if(previous && now-previous<(fresh?1800:12000))return;
      lastPlayed=now;
      if(storageKey)save(storageKey+".played",String(now));
      playFsnTone(sound(),prefs.alert_volume);
    };
    if(storageKey && globalThis.navigator?.locks) {
      void navigator.locks.request(storageKey+".audio",play).catch(()=>play());
    }else play();
  }
  function update(data,freshSource){
    const was=shouldRing(), prior=sound(), volume=prefs.alert_volume;
    if(data.alert_sound){
      const {alert_enabled,alert_sound,alert_volume,alert_web_enabled,alert_wire_enabled}=data;
      prefs={alert_enabled,alert_sound,alert_volume,alert_web_enabled,alert_wire_enabled};
    }
    if(fsnPlaybackPurpose==="alert" && (!shouldRing() || prior!==sound() || volume!==prefs.alert_volume))stopFsnSound();
    paint();
    if(!was && shouldRing())lastPlayed=0;
    const fresh=(freshSource==="wire" && wireEnabled()) || (freshSource==="web" && webEnabled());
    notify(fresh || !was);
  }
  function fsn(data){
    const keys=data.alerts.map(r=>JSON.stringify([data.environment,r.order_id,r.revision]));
    const fresh=keys.some(k=>!fsnKeys.includes(k));fsnKeys=keys;
    message("#fsn-order-alert-message",(data.environment==="development"?"Test inbox · ":"")+
      (keys.length===100?"100+":keys.length)+" FSN order"+(keys.length===1?" is":"s are")+" waiting for approval");
    update(data,fresh && "wire");
  }
  function web(data){
    const keys=data.rows.map(r=>JSON.stringify([r.source,r.key,r.status]));
    const fresh=keys.some(k=>!webKeys.includes(k) && !acknowledged.has(k));webKeys=keys;
    acknowledged=new Set(keys.filter(k=>acknowledged.has(k)));
    update(data,fresh && "web");return keys;
  }
  function readAcknowledged(){
    try{const value=JSON.parse(load(storageKey+".web")||"[]");return new Set(Array.isArray(value)?value:[]);}
    catch{return new Set();}
  }
  function start(user,location,webPoll,fsnPoll,sounds,demoGeneration){
    if(started || !el("#order-alert"))return;
    if(demoGeneration){
      // A prior visitor's browser override or acknowledgement must not outlive the demo shop.
      user="demo."+demoGeneration+"."+user;
      defaultOrderSound="youve-got-order";
      prefs.alert_sound=defaultOrderSound;
      FSN_SPOKEN["attention-order"]="Attention, a new order is waiting.";
    }
    started=true;storageKey="pos.order-notifications."+JSON.stringify([user,location]);
    const preference="pos.order-sound."+String(user);
    const selector=el("#order-alert-sound");
    if(sounds)selector.replaceChildren(new Option("Shop default",""),
      ...Object.entries(sounds).map(([value,label])=>new Option(label,value)));
    const readSound=()=>{selector.value=load(preference)||"";selected=selector.value;};
    readSound();acknowledged=readAcknowledged();
    el("#order-audio-options").hidden=false;
    selector.onchange=()=>{selected=selector.value;save(preference,selected);stopFsnSound();paint();if(audible())void previewFsnSound(sound(),prefs.alert_volume);};
    el("#order-alert-test").onclick=()=>previewFsnSound(sound(),prefs.alert_volume);
    el("#fsn-enable-sound").onclick=async()=>{await enableFsnSound();notify(true);};
    el("#web-ack").onclick=()=>{
      acknowledged=new Set(webKeys);save(storageKey+".web",JSON.stringify(webKeys));update({},false);
    };
    window.addEventListener("storage",event=>{
      if(event.key===preference){readSound();stopFsnSound();paint();}
      if(event.key===storageKey+".web"){acknowledged=readAcknowledged();update({},false);}
    });
    for(const event of ["pointerdown","keydown"])document.addEventListener(event,armFsnSound,{capture:true,passive:true});
    if(globalThis.navigator?.userActivation?.hasBeenActive)armFsnSound();
    // The server holds the web alert request for five seconds. Network completion also wakes the FSN check in a background window.
    async function monitor(){
      let wait=false;
      while(true){
        const startTime=Date.now();
        const [,webResult]=await Promise.allSettled([fsnPoll(),webPoll(wait)]);
        if(webResult.status==="rejected" || (wait && Date.now()-startTime<1000))
          await new Promise(resolve=>setTimeout(resolve,5000));
        wait=true;
      }
    }
    void monitor();
  }
  return {start,fsn,web,notify,audible,shouldRing,wireEnabled,applySettings:update};
})();

function playFsnAlert(){orderNotifications.notify(true);}
function updateFsnSoundButtons(){
  const hide=fsnAudio?.state==="running" || !orderNotifications.audible();
  const buttons=typeof $$==="function" ? $$("#fsn-enable-sound, #fsn-inbox-sound") :
    document.querySelectorAll("#fsn-enable-sound, #fsn-inbox-sound");
  for(const button of buttons)button.hidden=hide ||
    (button.id==="fsn-inbox-sound" ? !orderNotifications.wireEnabled() : !orderNotifications.shouldRing());
}
async function enableFsnSound(quiet=false){
  try{fsnAudio ||= new AudioContext();await fsnAudio.resume();updateFsnSoundButtons();await loadOrderVoice();}
  catch{if(!quiet){const note=document.querySelector("#order-audio-status");if(note)note.textContent="Sound is blocked. Allow sound for this POS in your browser.";}}
}
function armFsnSound(){
  if(orderNotifications.audible() && fsnAudio?.state!=="running")void enableFsnSound(true).then(()=>orderNotifications.notify(true));
}
function stopOrderPreview(){
  if(fsnPlaybackPurpose==="preview")stopFsnSound();
}
async function previewFsnSound(sound,volume){
  stopFsnSound();
  fsnPlaybackPurpose="preview";
  const generation=fsnSoundGeneration;
  await enableFsnSound();
  if(generation===fsnSoundGeneration)playFsnTone(sound,volume,"preview");
}
