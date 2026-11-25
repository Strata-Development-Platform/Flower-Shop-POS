const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const vm=require('node:vm');
const test=require('node:test');
const source=readFileSync('app/static/pos-touch-keyboard.js','utf8');
function harness(extra={}) {
  const events={}, styles={}, classes=new Set();let submitted=0;
  class Element {
    constructor(tag='div'){this.tagName=tag.toUpperCase();this.children=[];this.dataset={};this.attrs={};this.value='';this.type='text';this.maxLength=254;this.selectionStart=0;this.selectionEnd=0;this.isConnected=true;this.inputMode='';this.events=[];this.labels=[{textContent:'Item name'}];this.classList={contains:key=>classes.has(key),add:key=>classes.add(key),remove:key=>classes.delete(key)};this.style={setProperty:(k,v)=>styles[k]=v};}
    append(...values){for(const value of values){if(value.parentElement)value.parentElement.children=value.parentElement.children.filter(child=>child!==value);value.parentElement=this;}this.children.push(...values);}
    replaceChildren(...values){this.children=values;}
    addEventListener(name,handler){this['on'+name]=handler;}
    setAttribute(key,value){this.attrs[key]=value;}
    getAttribute(key){return this.attrs[key] ?? null;}
    getBoundingClientRect(){return {height:240};}
    matches(selector){return selector===":disabled" ? Boolean(this.disabledParent) : Boolean(this.popoverOpen);}
    showPopover(){this.popoverOpen=true;}
    hidePopover(){this.popoverOpen=false;}
    dispatchEvent(e){this.events.push(e.type);return true;}
    setSelectionRange(a,b){if(this.type==='number')throw Error('Unsupported');this.selectionStart=a;this.selectionEnd=b;}
    closest(selector){return selector==='dialog[open]'?this.modal:selector==='form,dialog'?this.form:selector==='input,textarea'?this:null;}
    focus(){doc.activeElement=this;}
    querySelectorAll(){return [];}
  }
  const body=new Element('body');
  const doc={body,documentElement:new Element('html'),createElement:tag=>new Element(tag),querySelectorAll:()=>[],getElementById:()=>null,addEventListener:(name,handler)=>events[name]=handler};
  const win={parent:null,addEventListener(){}};win.parent=win;
  if(extra.parent)win.parent=extra.parent;
  if(extra.workflow)classes.add('register-workflow');
  vm.runInNewContext(source,{document:doc,window:win,Event:class{constructor(type){this.type=type;}},requestAnimationFrame:()=>{},setTimeout:fn=>fn()});
  const input=new Element('input');input.ownerDocument=doc;input.form={requestSubmit:()=>submitted++,querySelectorAll:()=>[input]};
  return {api:win.POSTouchKeyboard,input,doc,body,events,styles,classes,submits:()=>submitted};
}
test('touch typing replaces selected text, deletes at the caret, and notifies existing input handlers',()=>{
  const {api,input}=harness();input.value='ROSES';input.selectionStart=1;input.selectionEnd=4;api.open(input);api.press('a');assert.equal(input.value,'RaS');
  api.press('Backspace');assert.equal(input.value,'RS');api.press('Clear');assert.equal(input.value,'');
  assert.deepEqual(input.events,['input','change','input','change','input','change']);
});
test('the decimal keypad retains unfinished decimals and never sends an invalid native number value',()=>{
  const {api,input}=harness();input.type='number';input.selectionStart=input.selectionEnd=null;api.open(input);
  for(const key of ['1','2','.','5','0'])api.press(key);assert.equal(input.value,'12.50');
  api.press('.');assert.equal(input.value,'12.50');api.press('Backspace');assert.equal(input.value,'12.5');
  api.press('Clear');api.press('.');assert.equal(input.value,'');api.press('5');assert.equal(input.value,'.5');
});
test('hiding releases reserved screen space and preserves entered text',()=>{
  const {api,input,styles,classes}=harness();api.open(input);api.press('b');assert.equal(styles['--pos-keyboard-height'],'240px');assert.equal(classes.has('register-keyboard-open'),true);
  api.press('Hide');assert.equal(input.value,'b');assert.equal(styles['--pos-keyboard-height'],'0px');assert.equal(classes.has('register-keyboard-open'),false);
});
test('Done and Enter cannot submit a checkout or account payment',()=>{
  const {api,input,submits}=harness();api.open(input);api.press('Enter');assert.equal(submits(),0);
  api.open(input);api.press('Done');assert.equal(submits(),0);
  input.id='register-sku';api.open(input);api.press('Enter');assert.equal(submits(),1);
});
test('read-only and disabled financial inputs cannot be edited',()=>{
  const {api,input}=harness();input.value='locked';api.open(input);input.disabled=true;api.press('9');assert.equal(input.value,'locked');
  input.disabled=false;input.readOnly=true;api.open(input);api.press('8');assert.equal(input.value,'locked');
});
test('multiline text and maximum lengths are respected',()=>{
  const {api,input}=harness();input.tagName='TEXTAREA';input.maxLength=3;api.open(input);api.press('a');api.press('Enter');api.press('b');api.press('c');assert.equal(input.value,'a\nb');
});
test('embedded workflows delegate to one parent keyboard',()=>{
  const calls=[];const parent={POSTouchKeyboard:{enable:doc=>calls.push(doc),press:key=>calls.push(key),close(){},toggle(){}}};
  const {api,doc}=harness({parent,workflow:true});api.enable(doc);api.press('a');assert.equal(calls[0],doc);assert.equal(calls[1],'a');
});
test('tapping an editable field opens the keyboard and Escape dismisses just the keyboard',()=>{
  const {api,input,doc,events,styles}=harness();api.enable(doc);events.pointerdown({target:input});assert.equal(styles['--pos-keyboard-height'],'240px');
  let prevented=false;events.keydown({key:'Escape',preventDefault:()=>prevented=true,stopPropagation(){}});assert.equal(prevented,true);assert.equal(styles['--pos-keyboard-height'],'0px');
});
test('the symbol layout supports names, addresses and email punctuation without submitting',()=>{
  const {api,input,body,submits}=harness();api.open(input);api.press('123');
  const keys=()=>body.children[0].children[1].children.flatMap(row=>row.children.map(key=>key.dataset.key));
  for(const key of ['1',',',"'",'&','_','+','#','/'])assert.ok(keys().includes(key),key);
  for(const key of ['1',',',"'",'&'])api.press(key);assert.equal(input.value,"1,'&");
  api.press('ABC');assert.ok(keys().includes('q'));assert.equal(submits(),0);
});

test('inputs inside a locked fieldset cannot be changed through the touch keyboard',()=>{
  const {api,input}=harness();input.value='locked';api.open(input);input.disabledParent=true;api.press('9');assert.equal(input.value,'locked');
});

test('modal keyboard mounts inside the dialog so keys and Hide remain interactive',()=>{
  const {api,input,body,doc}=harness();
  api.open(input);const panel=body.children[0];
  const modal=doc.createElement('dialog');input.modal=modal;
  api.open(input);
  assert.equal(panel.parentElement,modal);
  assert.equal(body.children.includes(panel),false);
  assert.equal(panel.popoverOpen,true);
  panel.children[0].children[2].onclick();
  assert.equal(panel.hidden,true);
  assert.equal(panel.popoverOpen,false);
});
