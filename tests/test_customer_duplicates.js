const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const vm=require('node:vm');
const test=require('node:test');
const source=readFileSync('app/static/customer-duplicates.js','utf8');
const esc=value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const summary={open_balance_cents:3210,store_credit_cents:930,order_count:4,payment_count:3,proposal_count:1,unverified_invoices:0};
function review(primary=1,duplicate=2,blockers=[]){
  return {primary_id:primary,duplicate_id:duplicate,profiles:[{customer_id:primary,name:'Main <Customer>'},{customer_id:duplicate,name:'Other & Customer'}],
    before:[summary,summary],combined:summary,choices:{name:primary},digest:'review-digest',blockers,additional_order_ids:[],
    fields:[{key:'name',label:'Name',source_id:primary,conflict:true,values:[{customer_id:primary,value:'Main <Customer>'},{customer_id:duplicate,value:'Other & Customer'}]}]};
}
function app(){
  const nodes=new Map(),fields=[{dataset:{mergeField:'name'},value:'1',focus(){this.focused=true;}}];
  const target={isConnected:true,querySelectorAll:selector=>selector==='[data-merge-field]'?fields:selector==='button,select'?[...nodes.values(),...fields]:[],
    querySelector:selector=>selector==='h2'?{focus(){}}:fields[0],scrollIntoView(){},replaceChildren(){}};
  nodes.set('#duplicate-review',target);
  const get=selector=>{if(!nodes.has(selector))nodes.set(selector,{});return nodes.get(selector);};
  const calls=[];
  const context=vm.createContext({TypeError,$:get,money:value=>'$'+Number(value).toFixed(2),esc,uniquePaymentKey:()=> 'a'.repeat(32),
    confirm:()=>true,toast(){},jpost:async(url,body)=>{calls.push({url,body});return review(body.primary_id,body.duplicate_id);},renderCustomerDetail:async()=>{}});
  vm.runInContext(source,context);
  return {context,calls,nodes,fields,target};
}

test('duplicate review escapes all saved contacts and presents exact balances and original details',async()=>{
  const {context,target}=app();
  await context.openCustomerMerge(1,2);
  assert.match(target.innerHTML,/Main &lt;Customer&gt;/);
  assert.match(target.innerHTML,/Other &amp; Customer/);
  assert.match(target.innerHTML,/\$32\.10/);
  assert.match(target.innerHTML,/\$9\.30/);
  assert.match(target.innerHTML,/Different saved values/);
  assert.match(target.innerHTML,/All original profiles/);
  assert.doesNotMatch(context.duplicateOriginalsMarkup([{customer_id:1,name:'<script>alert(1)</script>',phone:'<img onerror=x>'}]),/<script>|<img /);
});

test('merge requires explicit confirmation and retries an uncertain result using the exact reviewed request',async()=>{
  const {context,calls,nodes}=app();
  let opened,allow=false,fail=true;
  context.confirm=()=>allow;
  context.renderCustomerDetail=async key=>{opened=key;};
  context.jpost=async(url,body)=>{
    calls.push({url,body});
    if(url.endsWith('/preview'))return review();
    if(fail){fail=false;throw new TypeError('Connection lost');}
    return {ok:true,account_key:'customer:1',combined:summary};
  };
  await context.openCustomerMerge(1,2);
  await nodes.get('#merge-confirm').onclick();
  assert.equal(calls.length,1);
  allow=true;await nodes.get('#merge-confirm').onclick();
  assert.equal(nodes.get('#merge-confirm').textContent,'Retry same merge');
  await nodes.get('#merge-confirm').onclick();
  assert.equal(calls.length,3);
  assert.deepEqual(calls[1].body,calls[2].body);
  assert.equal(calls[2].body.confirmed,true);assert.equal(calls[2].body.digest,'review-digest');
  assert.equal(opened,'customer:1');
});

test('balance blockers prevent merge and stale comparisons never replace a newer review',async()=>{
  const {context,calls,nodes,target}=app();
  context.jpost=async(url,body)=>{calls.push({url,body});return review(1,2,['Balances do not match']);};
  await context.openCustomerMerge(1,2);
  assert.match(target.innerHTML,/Balances do not match/);
  assert.match(target.innerHTML,/id="merge-confirm"[^>]*disabled/);
  await nodes.get('#merge-confirm').onclick();assert.equal(calls.length,1);
  let finish;
  context.jpost=async(url,body)=>body.primary_id===1?new Promise(resolve=>finish=resolve):review(3,4);
  const first=context.openCustomerMerge(1,2);
  await context.openCustomerMerge(3,4);
  finish(review(1,2));await first;
  assert.match(target.innerHTML,/value="3" selected/);
  assert.doesNotMatch(target.innerHTML,/value="1" selected/);
});

test('changing retained contact values requests a fresh preview, and administration is gated',async()=>{
  const {context,calls,fields}=app();
  await context.openCustomerMerge(1,2);
  fields[0].value='2';await fields[0].onchange();
  assert.equal(calls[1].body.choices.name,2);
  assert.match(readFileSync('app/static/staff.js','utf8'),/"customer-duplicates": "admin"/);
  assert.match(readFileSync('app/static/index.html','utf8'),/data-tab="customer-duplicates"/);
  assert.match(readFileSync('app/static/index.html','utf8'),/src="\/static\/customer-duplicates.js"/);
});

test('bulk pair selection forms transitive groups without combining separate customers',()=>{
  const {context}=app();
  const pair=(a,b)=>({primary:{customer_id:a},duplicate:{customer_id:b}});
  const groups=context.duplicateMergeGroups([pair(3,2),pair(1,2),pair(3,1),pair(8,9),pair(9,8)]);
  assert.deepEqual(JSON.parse(JSON.stringify(groups)),[
    {primary_id:1,duplicate_ids:[2,3],choices:{}},{primary_id:8,duplicate_ids:[9],choices:{}}
  ]);
});

function batchReview(blocked=false){
  const group=review();group.duplicate_ids=[2];
  return {groups:[group],merge_count:1,blocked,digest:'batch-digest'};
}

test('bulk review confirms selected groups and retries the same request after lost connection',async()=>{
  const {context,nodes,target,calls}=app();
  let allow=false,fail=true,rendered=false;
  context.confirm=()=>allow;context.renderCustomerDuplicates=async()=>{rendered=true;};
  context.jpost=async(url,body)=>{
    calls.push({url,body});
    if(url.endsWith('/batch-preview'))return batchReview();
    if(fail){fail=false;throw new TypeError('Lost connection');}
    return {merge_count:1};
  };
  await context.openCustomerBatchMerge([{primary_id:1,duplicate_ids:[2],choices:{}}]);
  assert.match(target.innerHTML,/Confirm all selected merges/);
  assert.match(target.innerHTML,/Main &lt;Customer&gt;/);
  await nodes.get('#batch-merge-confirm').onclick();assert.equal(calls.length,1);
  allow=true;await nodes.get('#batch-merge-confirm').onclick();
  assert.equal(nodes.get('#batch-merge-confirm').textContent,'Retry same merges');
  await nodes.get('#batch-merge-confirm').onclick();
  assert.deepEqual(calls[1].body,calls[2].body);
  assert.equal(calls[2].body.digest,'batch-digest');assert.equal(rendered,true);
});

test('blocked or stale bulk reviews cannot post merges or overwrite the current review',async()=>{
  const {context,nodes,target,calls}=app();
  context.jpost=async(url,body)=>{calls.push({url,body});return batchReview(true);};
  await context.openCustomerBatchMerge([{primary_id:1,duplicate_ids:[2]}]);
  assert.match(target.innerHTML,/id="batch-merge-confirm"[^>]*disabled/);
  await nodes.get('#batch-merge-confirm').onclick();assert.equal(calls.length,1);
  let finish;
  context.jpost=()=>new Promise(resolve=>finish=resolve);
  const pending=context.openCustomerBatchMerge([{primary_id:1,duplicate_ids:[2]}]);
  context.jpost=async()=>review(3,4);
  await context.openCustomerMerge(3,4);
  finish(batchReview());await pending;
  assert.match(target.innerHTML,/value="3" selected/);
  assert.doesNotMatch(target.innerHTML,/Confirm all selected merges/);
});

test('selection persists between pages, supports all matches, clears on filter changes and requests larger pages',async()=>{
  const {context,nodes}=app();
  const rows=[1,2,3].map(id=>({primary:{customer_id:id,name:'Main '+id},duplicate:{customer_id:id+10,name:'Other '+id},reasons:['Same phone'],confidence:'Possible match'}));
  const form={elements:{q:{value:''},page_size:{value:'50'}}};nodes.set('#duplicate-scan',form);
  nodes.set('#duplicate-selection',{isConnected:true});
  let boxes=[],pageButtons=[],urls=[];
  const candidates={isConnected:true,querySelectorAll:selector=>selector==='[data-duplicate-select]'?boxes:selector==='[data-duplicate-page]'?pageButtons:[]};
  nodes.set('#duplicate-candidates',candidates);
  nodes.set('#duplicate-history',{closest:()=>({addEventListener(){}})});
  context.pageHeading=x=>x;context.bindAccountLookup=()=>{};context.URLSearchParams=URLSearchParams;
  context.jget=async url=>{
    urls.push(url);const params=new URLSearchParams(url.split('?')[1]),page=Number(params.get('page')||1),size=params.get('page_size');
    const visible=size==='all'?rows:[rows[page-1]];
    boxes=visible.map(row=>({dataset:{duplicateSelect:`${row.primary.customer_id}:${row.duplicate.customer_id}`}}));
    pageButtons=[{dataset:{duplicatePage:String(page+1)}}];
    return {rows:visible,total:3,page,page_size:size==='all'?3:1};
  };
  await context.renderCustomerDuplicates();
  boxes[0].checked=true;boxes[0].onchange();
  assert.match(nodes.get('#duplicate-selection').innerHTML,/1 pairs selected/);
  await pageButtons[0].onclick();
  assert.equal(boxes[0].checked,false);
  nodes.get('#duplicate-page-all').onchange({target:{checked:true}});
  assert.match(nodes.get('#duplicate-selection').innerHTML,/2 pairs selected/);
  await nodes.get('#duplicate-select-all').onclick();
  assert.match(nodes.get('#duplicate-selection').innerHTML,/3 pairs selected/);
  assert.match(urls.at(-1),/page_size=all/);
  form.elements.page_size.value='250';await form.elements.page_size.onchange();
  assert.match(urls.at(-1),/page_size=250/);assert.equal(boxes[0].checked,true);
  form.elements.q.value='New customer';form.onsubmit({preventDefault(){}});
  await new Promise(resolve=>setImmediate(resolve));
  assert.match(nodes.get('#duplicate-selection').innerHTML,/0 pairs selected/);
});
