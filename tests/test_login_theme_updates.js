const assert=require('node:assert/strict');
const fs=require('node:fs');
const test=require('node:test');
const vm=require('node:vm');
const source=fs.readFileSync('app/static/login.js','utf8');
function ui({preview=false,fetch=async()=>({ok:true,json:async()=>({theme:'christmas'})})}={}) {
 const attrs={},handlers={};
 const password={type:'password',value:'unchanged sample',};
 const button={hidden:true,addEventListener:(key,fn)=>handlers[key]=fn,setAttribute:(key,value)=>attrs[key]=value};
 const doc={body:{dataset:{loginTheme:'summer',themePreview:String(preview)}},visibilityState:'visible',getElementById:id=>id==='login-password'?password:button,addEventListener:(key,fn)=>handlers[key]=fn};
 const win={addEventListener:(key,fn)=>handlers[key]=fn};
 let refresh;
 vm.runInNewContext(source,{document:doc,window:win,fetch,setInterval:fn=>refresh=fn});
 return {doc,password,button,attrs,handlers,refresh:()=>refresh()};
}
test('calendar changes update only the background and preserve entered credentials',async()=>{
 const page=ui();await page.refresh();assert.equal(page.doc.body.dataset.loginTheme,'christmas');assert.equal(page.password.value,'unchanged sample');
});
test('manual previews stay fixed and hidden pages skip background refresh',async()=>{
 let calls=0;const page=ui({preview:true,fetch:()=>{calls++;}});await page.refresh();assert.equal(calls,0);
 page.doc.body.dataset.themePreview='false';page.doc.visibilityState='hidden';await page.refresh();assert.equal(calls,0);
});
test('unrecognized themes and temporary network errors do not disturb sign-in',async()=>{
 const first=ui({fetch:async()=>({ok:true,json:async()=>({theme:'../../wrong'})})});await first.refresh();assert.equal(first.doc.body.dataset.loginTheme,'summer');
 const second=ui({fetch:async()=>{throw Error('offline');}});await second.refresh();assert.equal(second.password.value,'unchanged sample');
});
test('password visibility resets after returning to the page',()=>{
 const page=ui();assert.equal(page.button.hidden,false);page.handlers.click();assert.equal(page.password.type,'text');assert.equal(page.attrs['aria-label'],'Hide password');page.handlers.pageshow();assert.equal(page.password.type,'password');assert.equal(page.attrs['aria-pressed'],'false');
});
