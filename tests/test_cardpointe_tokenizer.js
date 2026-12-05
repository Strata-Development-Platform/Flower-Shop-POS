const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const source=fs.readFileSync('app/static/cardpointe-tokenizer.js','utf8');

function fixture(){
  const listeners={},frames=[];
  const window={addEventListener:(key,fn)=>{listeners[key]=fn},removeEventListener:key=>{delete listeners[key]}};
  const document={createElement:()=>{const frame={style:{},contentWindow:{},remove(){}};frames.push(frame);return frame;}};
  vm.runInNewContext(source,{window,document,URL});
  return {window,listeners,frames,container:{appendChild(){}}};
}

test('CVV iframe option is UAT only and is off by default',()=>{
  const f=fixture(), mount=f.window.POSCardPointeTokenizer.mount;
  mount(f.container,'example-uat',()=>{},()=>{});
  assert.equal(new URL(f.frames[0].src).searchParams.has('usecvv'),false);
  mount(f.container,'example-uat',()=>{},()=>{},{uatCvv:true});
  assert.equal(new URL(f.frames[1].src).searchParams.get('usecvv'),'true');
  assert.throws(()=>mount(f.container,'example',()=>{},()=>{},{uatCvv:true}),/UAT site/);
  assert.throws(()=>mount(f.container,'example-uat',()=>{},()=>{},{uatCvv:'true'}),/Invalid tokenizer options/);
});

test('UAT CVV tokenization does not pass iframe CVV data to the POS callback',()=>{
  const f=fixture(),received=[];
  f.window.POSCardPointeTokenizer.mount(f.container,'example-uat',value=>received.push(value),()=>{},{uatCvv:true});
  f.listeners.message({origin:'https://example-uat.cardconnect.com',source:f.frames[0].contentWindow,
    data:JSON.stringify({message:'9000000000000000',expiry:'1229',cvv:'123'})});
  assert.equal(received.length,1);
  assert.deepEqual(JSON.parse(JSON.stringify(received[0])),{token:'9000000000000000',expiry:'1229'});
  assert.equal(f.listeners.message,undefined);
});


test('normalizes Fiserv YYYYMM expiry and rejects malformed dates',()=>{
  for(const [expiry,expected] of [['20301','0130'],['20309','0930'],['203001','0130'],['203012','1230'],['1229','1229'],['20300',null],['203013',null],['2030012',null]]){
    const f=fixture(),received=[],errors=[];
    f.window.POSCardPointeTokenizer.mount(f.container,'fts-uat',v=>received.push(v),e=>errors.push(e));
    f.listeners.message({origin:'https://fts-uat.cardconnect.com',source:f.frames[0].contentWindow,
      data:JSON.stringify({message:'9000000000000000',expiry})});
    if(expected){assert.equal(received.length,1);assert.equal(received[0].expiry,expected);}
    else {assert.equal(received.length,0);assert.equal(errors.length,1);}
  }
});
