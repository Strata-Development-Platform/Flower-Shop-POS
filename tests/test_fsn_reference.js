const assert=require('node:assert/strict');
const {readFileSync}=require('node:fs');
const vm=require('node:vm');
const test=require('node:test');
const context=vm.createContext({Intl,Date,esc:value=>String(value??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]))});
vm.runInContext(readFileSync('app/static/fsn-orders.js','utf8'),context);
vm.runInContext(readFileSync('app/static/fsn-reference.js','utf8'),context);
test('provider text is escaped, marketing descriptions are omitted, and accepted photos use the authenticated POS endpoint',()=>{
  const html=context.fsnReferenceProducts([{name:'Arrangement',variant:'Premium <selected>',price_cents:6500,product:{id:'va1',name:'<img onerror=alert(1)>',
    description:'<script>bad</script>',recipe:'Vase\n2 roses\n4 lilies',image_url:'https://cdn.atwilltech.com/x.jpg',prices:{1:'50',2:'65',3:'80'}}}],42,'USD');
  assert.match(html,/&lt;img onerror/);assert.doesNotMatch(html,/<script>|src="https:/);
  assert.match(html,/src="\/api\/order\/42\/fsn-reference\/image\/1"/);
  assert.match(html,/Vase\n2 roses\n4 lilies/);assert.match(html,/\$50.00/);
  assert.match(html,/Selected option:<\/strong> Premium &lt;selected&gt;/);
  assert.match(html,/Line price:<\/strong> \$65.00/);
  assert.doesNotMatch(html,/bad|&lt;script&gt;/);
  assert.match(html,/Standard \(Price 1\): \$50.00/);
  assert.match(html,/Premium \(Price 2\): \$65.00/);
  assert.match(html,/Deluxe \(Price 3\): \$80.00/);
  assert.match(html,/do not change the ticket/);
});
test('pending references show authenticated photos before acceptance, keeping original zero-based item indexes',()=>{
  const items=[{name:'Chocolate',price_cents:1000},{name:'Bouquet',product:{name:'Bouquet',recipe:'3 roses',
    image_url:'https://cdn.atwilltech.com/arrangement.jpg',prices:{1:'50'}}}];
  const html=context.fsnReferenceProducts(items,null,'USD',{order_id:'123',environment:'development'});
  assert.match(html,/src="\/api\/fsn\/orders\/123\/reference-image\/1\?environment=development"/);
  assert.doesNotMatch(html,/src="https:|Photo available in the accepted POS order|Selected option/);
  assert.match(html,/Standard \(Price 1\): \$50.00/);
  const invalid=context.fsnReferenceProducts(items,null,'USD',{order_id:'123',environment:'invalid'});
  assert.doesNotMatch(invalid,/<img/);
  const accepted=context.fsnReferenceProducts(items,42,'USD',{order_id:'123',environment:'production'});
  assert.match(accepted,/src="\/api\/order\/42\/fsn-reference\/image\/2"/);
});
test('reference image failures reveal the saved recipe fallback, including cached failures',()=>{
  const fallback={hidden:true},link={hidden:false,nextElementSibling:fallback};
  const image={parentElement:link,complete:true,naturalWidth:0};
  context.bindFsnReferenceImages({querySelectorAll:()=>[image]});
  assert.equal(link.hidden,true);assert.equal(fallback.hidden,false);
  link.hidden=false;fallback.hidden=true;image.onerror();
  assert.equal(link.hidden,true);assert.equal(fallback.hidden,false);
});
test('provider cancellation and amount differences are surfaced as reference warnings',()=>{
  const html=context.fsnReferencePanel({entity_id:8,grand_total:100,fsn_reference:{environment:'production',order_id:'77',
    checked_at:'2026-11-22T06:00:00Z',status:'Cancelled',fill_cents:12000,payout_cents:9600,split_percent:'80',
    currency:'USD',products:[],alternate_phone:'8035550111',filler:{contact:'Shop <script>',phone:'8035550222'}}});
  assert.match(html,/provider fill value differs/);assert.match(html,/FSN reports an order needing review/);
  assert.match(html,/8035550111/);assert.match(html,/href="tel:8035550222"/);assert.doesNotMatch(html,/<script>/);
  assert.match(html,/80% to filling florist/);assert.match(html,/No arrangement reference saved/);
});
