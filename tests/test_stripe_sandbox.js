const test=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const vm=require('node:vm');
const source=fs.readFileSync('app/static/stripe-sandbox.js','utf8');
const key='pos-stripe-uat-reference',id='a'.repeat(32),ref='synthetic-uuid-123456';

function fixture({failCreate=false,failStorage=false}={}){
  const nodes=new Map(['test-order','create-test','confirm-test','verify-test','cancel-test','finish-test','stripe-status','test-reference'].map(id=>['#'+id,{value:'',disabled:false,textContent:''}]));
  const saved=new Map(),calls=[];let confirmations=0;
  const storage={getItem:k=>saved.get(k)||null,setItem:(k,v)=>{if(failStorage)throw Error('blocked');saved.set(k,v)},removeItem:k=>saved.delete(k)};
  const locks={request:async(name,options,cb)=>cb({name})};
  const card={mount(){},destroy(){}};
  const window={document:{querySelector:selector=>nodes.get(selector)},localStorage:storage,navigator:{locks},
    crypto:{randomUUID:()=>ref},confirm:()=>true,Stripe:()=>({elements:()=>({create:()=>card}),confirmCardPayment:async()=>{confirmations++;return {}}}),
    fetch:async(url,options)=>{
      calls.push({url,body:options?.body});
      if(url.endsWith('uat-preflight'))return {ok:true,json:async()=>({amount_cents:1000})};
      if(url.endsWith('uat-create')){
        if(failCreate)throw Error('connection lost');
        return {ok:true,json:async()=>({attempt_id:id,client_secret:'test-client-secret',publishable_key:'pk_test_12345678',amount_cents:1000})};
      }
      if(url.endsWith('/attempts'))return {ok:true,json:async()=>({attempts:[{checkout_key:ref,id}]})};
      if(url.endsWith('/cancel'))return {ok:true,json:async()=>({status:'declined'})};
      return {ok:true,json:async()=>({status:'approved'})};
    }};
  vm.runInNewContext(source,{window});
  return {nodes,saved,calls,get confirmations(){return confirmations}};
}

test('sandbox confirms once and never stores the client secret',async()=>{
  const f=fixture();f.nodes.get('#test-order').value='{"items":[]}';
  await f.nodes.get('#create-test').onclick();
  assert.doesNotMatch(f.saved.get(key),/client-secret/);
  assert.equal(f.nodes.get('#confirm-test').disabled,false);
  await f.nodes.get('#confirm-test').onclick();
  assert.equal(f.confirmations,1);
  assert.equal(JSON.parse(f.saved.get(key)).submitted,true);
  assert.equal(f.nodes.get('#confirm-test').disabled,true);
  await f.nodes.get('#verify-test').onclick();
  assert.equal(f.nodes.get('#finish-test').disabled,false);
  await f.nodes.get('#finish-test').onclick();
  assert.equal(f.saved.has(key),false);
});

test('canceling a sandbox intent clears it only after verified cancellation',async()=>{
  const f=fixture();f.nodes.get('#test-order').value='{"items":[]}';
  await f.nodes.get('#create-test').onclick();
  await f.nodes.get('#cancel-test').onclick();
  const cancel=f.calls.find(call=>call.url.endsWith('/cancel'));
  assert.deepEqual(JSON.parse(cancel.body),{confirmation:'CANCEL TEST'});
  assert.equal(f.saved.has(key),true);
  assert.equal(f.nodes.get('#finish-test').disabled,false);
  await f.nodes.get('#finish-test').onclick();
  assert.equal(f.saved.has(key),false);
  assert.equal(f.confirmations,0);
});

test('lost creation response retains reference and recovers without another creation',async()=>{
  const f=fixture({failCreate:true});f.nodes.get('#test-order').value='{"items":[]}';
  await f.nodes.get('#create-test').onclick();
  assert.equal(f.saved.has(key),true);
  await f.nodes.get('#create-test').onclick();
  assert.equal(f.calls.filter(call=>call.url.endsWith('uat-create')).length,1);
  await f.nodes.get('#verify-test').onclick();
  assert.equal(f.nodes.get('#finish-test').disabled,false);
  assert.equal(f.confirmations,0);
});

test('unavailable browser storage prevents sending the creation request',async()=>{
  const f=fixture({failStorage:true});f.nodes.get('#test-order').value='{"items":[]}';
  await f.nodes.get('#create-test').onclick();
  assert.equal(f.calls.filter(call=>call.url.endsWith('uat-create')).length,0);
});

test('verified result cannot clear a different pending reference',async()=>{
  const f=fixture();f.nodes.get('#test-order').value='{"items":[]}';
  await f.nodes.get('#create-test').onclick();
  await f.nodes.get('#verify-test').onclick();
  const other={reference:'another-checkout-1234',attempt:'b'.repeat(32),submitted:true};
  f.saved.set(key,JSON.stringify(other));
  await f.nodes.get('#finish-test').onclick();
  assert.equal(JSON.parse(f.saved.get(key)).reference,other.reference);
  assert.match(f.nodes.get('#stripe-status').textContent,/Verify the current test/);
});
