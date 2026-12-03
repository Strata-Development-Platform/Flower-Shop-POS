const assert=require("node:assert/strict");
const test=require("node:test");
const vm=require("node:vm");
const fs=require("node:fs");
const path=require("node:path");
const source=fs.readFileSync(path.join(__dirname,"../app/static/cardpointe-production.js"),"utf8");
const key="production-test-001",old="production-test-002";
function app(previous){
  const store=new Map(previous?[["pos-cardpointe-unresolved-reference",previous]]:[]);
  const window={sessionStorage:{getItem:k=>store.get(k)||null,setItem:(k,v)=>store.set(k,v),removeItem:k=>store.delete(k)}};
  vm.runInNewContext(source,{window});
  return {checkout:window.POSCardPointeProduction.checkout,store};
}
const routes={preflight:"/preflight",submit:"/submit"};
test("disabled integration uses offline behavior when no unresolved reference exists",async()=>{
  const {checkout}=app();
  const result=await checkout({request_key:key},{get:async()=>({enabled:false}),post:async()=>assert.fail("No payment call")},routes);
  assert.equal(result.offline,true);
});
test("disabled integration cannot fall back offline after an uncertain payment",async()=>{
  const {checkout}=app(old);
  await assert.rejects(checkout({request_key:key},{get:async url=>url.endsWith("/context")?{enabled:false}:{status:"uncertain"},post:async()=>assert.fail("No payment call")},routes),/prior payment remains unresolved/);
});
test("approved reference posts with null token rather than charging again",async()=>{
  const {checkout,store}=app(key);
  const posts=[];
  const result=await checkout({request_key:key},{get:async url=>url.endsWith("/context")?{enabled:true}:{status:"approved"},post:async(url,body)=>{posts.push({url,body});return {ok:true,entity_id:1};}},routes);
  assert.equal(result.result.entity_id,1);
  assert.equal(posts.length,1);
  assert.equal(posts[0].body.token,null);
  assert.equal(posts[0].body.expiry,null);
  assert.equal(store.size,0);
});
test("unknown previous reference blocks any new card checkout",async()=>{
  const {checkout}=app(old);
  await assert.rejects(checkout({request_key:key},{get:async url=>url.endsWith("/context")?{enabled:true}:{status:"review"},post:async()=>assert.fail("No payment call")},routes),/prior payment is review/);
});
test("decline releases saved reference without sending another authorization",async()=>{
  const {checkout,store}=app(key);
  await assert.rejects(checkout({request_key:key},{get:async url=>url.endsWith("/context")?{enabled:true}:{status:"declined"},post:async()=>assert.fail("No payment call")},routes),/Card declined/);
  assert.equal(store.size,0);
});
