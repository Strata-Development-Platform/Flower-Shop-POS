const test=require('node:test');
const assert=require('node:assert/strict');
const vm=require('node:vm');
const fs=require('node:fs');
const path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../app/static/quick-ticket.js'),'utf8');
function batch() {
  let serial=0;
  const context=vm.createContext({document:{getElementById:()=>null},key:()=>`quick-ticket-request-${++serial}`});
  vm.runInContext(source,context);
  return vm.runInContext('new QuickTicketBatch(key)',context);
}
const copy=x=>JSON.parse(JSON.stringify(x));

test('successive paper tickets get separate save references and session results',async()=>{
  const b=batch(),calls=[];
  const post=async body=>{calls.push(copy(body));return {ok:true,entity_id:calls.length,increment_id:String(1000+calls.length)};};
  await b.save(post,{paper_number:'P-1',sender:{name:'First payer'}});
  await b.save(post,{paper_number:'P-2',sender:{name:'Second payer'}});
  assert.equal(b.count,2);assert.equal(b.saved[0].entity_id,2);assert.equal(b.saved[1].entity_id,1);
  assert.notEqual(calls[0].request_key,calls[1].request_key);assert.equal(b.frozen,null);
});

test('a lost response freezes the exact ticket and retry counts its replay once',async()=>{
  const b=batch(),calls=[],draft={paper_number:'P-1',items:[{name:'Flowers',price:'20'}]};
  await assert.rejects(b.save(async body=>{calls.push(copy(body));const error=new Error('Lost response');error.uncertain=true;throw error;},draft));
  draft.items[0].price='999';
  assert.equal(b.count,0);assert.equal(b.frozen.items[0].price,'20');
  await b.save(async body=>{calls.push(copy(body));return {ok:true,entity_id:7,increment_id:'1007'};},{paper_number:'Different'});
  assert.deepEqual(calls[0],calls[1]);assert.equal(b.count,1);assert.equal(b.frozen,null);
});

test('validation failures preserve the batch and allow a corrected ticket with a new reference',async()=>{
  const b=batch();let failed;
  await assert.rejects(b.save(async body=>{failed=copy(body);throw Error('Missing address');},{sender:{name:'Buyer'}}));
  assert.equal(b.frozen,null);assert.equal(b.count,0);
  await b.save(async body=>{assert.notEqual(body.request_key,failed.request_key);assert.equal(body.sender.street,'10 Buyer St');return {ok:true,entity_id:1};},{sender:{name:'Buyer',street:'10 Buyer St'}});
  assert.equal(b.count,1);
});

test('double clicks cannot submit two concurrent saves',async()=>{
  const b=batch();let resolve,calls=0;
  const first=b.save(async()=>{calls++;return await new Promise(r=>{resolve=r;});},{paper_number:'P-1'});
  assert.equal(await b.save(async()=>{calls++;return {ok:true};},{paper_number:'P-2'}),null);
  resolve({ok:true,entity_id:1});await first;
  assert.equal(calls,1);assert.equal(b.count,1);
});

test('an unconfirmed response never clears the ticket or advances the batch',async()=>{
  const b=batch();await assert.rejects(b.save(async()=>({}),{paper_number:'P-1'}));
  assert.equal(b.count,0);assert.equal(b.frozen.paper_number,'P-1');assert.equal(b.busy,false);
});

test('Quick Ticket Entry appears immediately below the register and ships separate dialog assets',()=>{
  const html=fs.readFileSync(path.join(__dirname,'../app/static/index.html'),'utf8');
  assert.match(html,/id="retail-register-link"[^>]*>Retail register<\/a>\s*<button[^>]*id="quick-ticket-entry"/);
  assert.match(html,/quick-ticket\.css/);assert.match(html,/quick-ticket\.js/);
});
