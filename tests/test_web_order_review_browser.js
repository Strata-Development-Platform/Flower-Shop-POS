/* Run with POS_TEST_CHROMIUM=/path/to/chromium and Playwright installed. */
const test=require('node:test');
const assert=require('node:assert/strict');
const executablePath=process.env.POS_TEST_CHROMIUM;
const options={skip:!executablePath&&'Set POS_TEST_CHROMIUM to run browser tests.'};
const pixel=Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+/l9sAAAAASUVORK5CYII=','base64');

async function browserPage(t,{failPhoto=false}={}){
  const {chromium}=require('playwright');
  const browser=await chromium.launch({executablePath,headless:true,args:['--no-sandbox','--disable-dev-shm-usage']});
  t.after(()=>browser.close());
  const page=await browser.newPage();
  const errors=[],requests=[];
  page.on('pageerror',error=>errors.push(error.message));
  await page.route('**/*',route=>{
    const url=route.request().url();requests.push(url);
    if(url.includes('/photo')||url.includes('/reference-image/'))return route.fulfill(failPhoto?
      {status:404,body:'Photo unavailable'}:{contentType:'image/png',body:pixel});
    return route.fulfill({contentType:'text/html',body:'<!doctype html><title>Order review test</title><main id="view"></main>'});
  });
  await page.goto('https://pos.test/');
  await page.addStyleTag({path:'app/static/app.css'});
  await page.addStyleTag({path:'app/static/fsn-reference.css'});
  t.after(()=>assert.deepEqual(errors,[]));
  return {page,requests};
}

function webOrder(){
  const key='saved-order';
  return {source:'card',key,status:'pending',location:'King William Florist',created:'2026-12-15 10:30',cents:19590,
    details:{sender_name:'Alex <Sender>',sender_email:'alex@example.test',sender_phone:'555-0101',
      recipient_name:'Pat Recipient',recipient_phone:'555-0102',shipping_address:'123 Garden Lane\nKing William, VA',
      order_type:'Delivery',delivery_date:'2026-12-17',card_message:'Love & joy <always>',delivery_instructions:'Use side door',
      items:[{name:'Ruby <Bouquet>',variant:'Premium',qty:2,unit_cents:6000,line_total_cents:12000,
        recipe:'Glass vase\n12 red roses\n4 stems <greens>',description:'MARKETING DESCRIPTION',
        photo_url:`/api/web-orders/card/${key}/items/0/photo`,is_addon:false},
        {name:'Chocolates',variant:'12-piece box',qty:1,unit_cents:1800,line_total_cents:1800,recipe:'',is_addon:true},
        {name:'Balloon',variant:'Birthday',qty:1,unit_cents:1200,line_total_cents:1200,recipe:'',is_addon:true},
        {name:'Stuffed bear',variant:'Small',qty:1,unit_cents:2000,line_total_cents:2000,recipe:'',is_addon:true}],
      totals:{subtotal_cents:17000,delivery_cents:1200,tax_cents:1075,fee_cents:315,amount_cents:19590}}};
}

async function webPage(t,order=webOrder(),config={}){
  const app=await browserPage(t,config),page=app.page;
  await page.evaluate(({order,canRefund})=>{
    window.$=selector=>document.querySelector(selector);
    window.state={tab:'web-orders'};window.activeStaff={location:1};
    window.orderData={rows:[order],can_refund:canRefund};
    window.posts=[];window.gets=[];window.opened=[];window.messages=[];
    window.holdPost=false;window.postError='';window.postResult={order_id:77};
    window.jget=async url=>{gets.push(url);return structuredClone(orderData);};
    window.jpost=async(url,body)=>{
      posts.push({url,body:structuredClone(body)});
      if(holdPost)await new Promise(resolve=>window.finishPost=resolve);
      if(postError)throw Error(postError);
      return structuredClone(postResult);
    };
    window.openOrder=async(id,back,unused,options)=>{opened.push({id,options});state.tab='orders';$('#view').textContent='Saved ticket';};
    window.show=async tab=>{state.tab=tab;if(tab==='web-orders')await renderWebOrders();};
    window.toast=(message,ok)=>messages.push({message,ok});
    window.orderNotifications={web:data=>data.rows.map(row=>[row.source,row.key,row.status].join(':'))};
  },{order,canRefund:config.canRefund!==false});
  await page.addScriptTag({path:'app/static/web-orders.js'});
  await page.evaluate(()=>renderWebOrders());
  return app;
}

test('native web orders show a complete review before a single acceptance, with saved prices and escaped product data',options,async t=>{
  const {page}=await webPage(t);
  assert.equal(await page.getByRole('button',{name:'Accept and open ticket',exact:true}).count(),0);
  assert.equal(await page.evaluate(()=>posts.length),0);
  await page.getByRole('button',{name:'Review order',exact:true}).click();
  const dialog=page.locator('dialog.web-order-review');
  await dialog.waitFor({state:'visible'});
  const text=await dialog.innerText();
  for(const value of ['Ruby <Bouquet>','Premium','12 red roses','4 stems <greens>','Chocolates','Balloon','Stuffed bear',
    '$60.00','$120.00','$170.00','$12.00','$10.75','$3.15','$195.90','Love & joy <always>','Use side door'])assert.ok(text.includes(value),value);
  assert.equal(await dialog.locator('.web-review-addon').count(),3);
  assert.equal(await dialog.locator('script').count(),0);
  assert.doesNotMatch(text,/MARKETING DESCRIPTION/);
  assert.equal(await dialog.locator('[data-web-product-image]').getAttribute('src'),'/api/web-orders/card/saved-order/items/0/photo');
  await page.waitForFunction(()=>document.querySelector('[data-web-product-image]').naturalWidth>0);
  assert.equal(await dialog.evaluate(element=>element.scrollTop),0);
  await page.evaluate(()=>{
    holdPost=true;
    const accept=[...document.querySelectorAll('.web-review-actions button')].find(button=>button.textContent==='Accept and open ticket');
    void accept.onclick();void accept.onclick();
  });
  assert.equal(await page.evaluate(()=>posts.length),1);
  await page.keyboard.press('Escape');assert.equal(await dialog.isVisible(),true);
  assert.equal(await dialog.getByRole('button',{name:'Back to orders'}).isDisabled(),true);
  await page.evaluate(()=>finishPost());
  await page.waitForFunction(()=>opened.length===1);
  assert.deepEqual(await page.evaluate(()=>posts),[{url:'/api/web-orders/card/saved-order',body:{action:'accept',reason:''}}]);
  assert.deepEqual(await page.evaluate(()=>opened),[{id:77,options:{previewTicket:true}}]);
  await dialog.waitFor({state:'detached'});
});

test('legacy order review preserves known payment amounts and honestly marks missing details',options,async t=>{
  const order=webOrder();
  order.cents=7520;order.details={sender_name:'Legacy customer',items:[{name:'Old bouquet',qty:1,price:60,
    description:'Do not turn marketing text into a recipe',photo_url:'https://untrusted.test/tracker.png'}]};
  const {page,requests}=await webPage(t,order);
  await page.getByRole('button',{name:'Review order',exact:true}).click();
  const dialog=page.locator('dialog.web-order-review'),text=await dialog.innerText();
  assert.match(text,/No option recorded/);assert.match(text,/No recipe saved with this order/);
  assert.match(text,/Product photo unavailable/);assert.match(text,/Not saved/);
  assert.match(text,/\$60\.00/);assert.match(text,/\$75\.20/);
  assert.doesNotMatch(text,/\$0\.00|NaN|marketing/);
  assert.equal(await dialog.locator('img').count(),0);
  assert.equal(requests.some(url=>url.includes('untrusted.test')),false);
  await page.getByRole('button',{name:'Back to orders'}).click();
  await dialog.waitFor({state:'detached'});
  assert.equal(await page.evaluate(()=>posts.length),0);
});

test('a missing native product photo leaves the recipe and complete order available on a small screen',options,async t=>{
  const {page}=await webPage(t,webOrder(),{failPhoto:true});
  await page.setViewportSize({width:375,height:740});
  await page.getByRole('button',{name:'Review order',exact:true}).click();
  const dialog=page.locator('dialog.web-order-review');
  await page.waitForFunction(()=>document.querySelector('[data-web-product-image]').parentElement.hidden);
  assert.equal(await dialog.getByText('Product photo unavailable.',{exact:true}).isVisible(),true);
  assert.match(await dialog.locator('.web-review-recipe').first().innerText(),/12 red roses/);
  assert.equal(await dialog.evaluate(element=>element.scrollWidth<=element.clientWidth),true);
  await dialog.getByRole('button',{name:'Accept and open ticket'}).scrollIntoViewIfNeeded();
  assert.equal(await dialog.getByRole('button',{name:'Accept and open ticket'}).isVisible(),true);
  assert.equal(await page.evaluate(()=>posts.length),0);
});

test('incoming notifications preserve an open review and closing it refreshes the queue',options,async t=>{
  const {page}=await webPage(t);
  await page.getByRole('button',{name:'Review order',exact:true}).click();
  await page.evaluate(async()=>{
    orderData.rows[0].key='new-order';orderData.rows[0].details.items[0].name='New incoming arrangement';
    await pollWebOrders();await renderWebOrders();
  });
  const dialog=page.locator('dialog.web-order-review');
  assert.match(await dialog.innerText(),/Ruby <Bouquet>/);
  assert.doesNotMatch(await dialog.innerText(),/New incoming arrangement/);
  await dialog.getByRole('button',{name:'Back to orders'}).click();
  await page.getByText('2 × New incoming arrangement · Premium',{exact:true}).waitFor();
  assert.equal(await page.evaluate(()=>posts.length),0);
});

test('changing stores while reviewing prevents an action from being sent to another location',options,async t=>{
  const {page}=await webPage(t);
  await page.getByRole('button',{name:'Review order',exact:true}).click();
  await page.evaluate(()=>activeStaff.location=2);
  await page.getByRole('button',{name:'Accept and open ticket',exact:true}).click();
  await page.locator('dialog.web-order-review').waitFor({state:'detached'});
  assert.equal(await page.evaluate(()=>posts.length),0);
});

test('review rejection keeps the one-time refund approval and cancels without sending a return',options,async t=>{
  const {page}=await webPage(t,webOrder(),{canRefund:false});
  await page.getByRole('button',{name:'Review order',exact:true}).click();
  await page.getByRole('button',{name:'Reject and return payment',exact:true}).click();
  let approval=page.locator('dialog[aria-labelledby="web-approval-title"]');
  await approval.waitFor({state:'visible'});
  assert.match(await approval.innerText(),/\$195\.90/);
  await approval.getByRole('button',{name:'Cancel',exact:true}).click();
  await approval.waitFor({state:'detached'});
  assert.equal(await page.evaluate(()=>posts.length),0);
  await page.getByRole('button',{name:'Reject and return payment',exact:true}).click();
  approval=page.locator('dialog[aria-labelledby="web-approval-title"]');
  await approval.locator('[name="reason"]').fill('Cannot fill this order');
  await approval.locator('[name="username"]').fill('manager');
  await approval.locator('[name="password"]').fill('temporary approval fixture');
  await page.evaluate(()=>{
    window.approvalPassword=document.querySelector('dialog[aria-labelledby="web-approval-title"] [name="password"]');
    postResult={status:'rejected'};orderData.rows[0].status='rejected';
  });
  await approval.getByRole('button',{name:'Approve rejection and return $195.90',exact:true}).click();
  await page.waitForFunction(()=>posts.length===1);
  assert.equal(await page.evaluate(()=>approvalPassword.value),'');
  assert.deepEqual(await page.evaluate(()=>posts[0].body),{action:'reject',reason:'Cannot fill this order',
    approval:{username:'manager',password:'temporary approval fixture'}});
  assert.equal(await page.evaluate(()=>opened.length),0);
});

test('a failed decision keeps the reviewed order visible and never resends automatically',options,async t=>{
  const {page}=await webPage(t);
  await page.getByRole('button',{name:'Review order',exact:true}).click();
  await page.evaluate(()=>postError='Order was updated; refresh and review it again.');
  await page.getByRole('button',{name:'Accept and open ticket',exact:true}).click();
  await page.locator('.web-review-status').getByText('Order was updated; refresh and review it again.',{exact:true}).waitFor();
  assert.equal(await page.locator('dialog.web-order-review').isVisible(),true);
  assert.equal(await page.evaluate(()=>posts.length),1);
  assert.equal(await page.evaluate(()=>opened.length),0);
});

test('FSN pending review shows a protected photo, option, recipe, add-on, and saved tax and total before accepting once',options,async t=>{
  const {page}=await browserPage(t,{failPhoto:true});
  await page.evaluate(()=>{
    window.$=selector=>document.querySelector(selector);window.$$=selector=>document.querySelectorAll(selector);
    window.esc=value=>String(value??'').replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]));
    window.state={tab:'fsn-orders'};window.activeStaff={location:1,locations:[{id:1,name:'King William Florist'}]};
    window.fsnData={enabled:true,environment:'production',alerts:[],rows:[{order_id:'123',revision:1,state:'pending',details:{
      type:'W',sender:{name:'Alex'},recipient:{name:'Pat'},delivery_date:'2026-12-17',currency:'USD',
      items:[{name:'Ruby bouquet',variant:'Deluxe',description:'MARKETING ITEM COPY',price_cents:12500,
        product:{id:'roses',name:'Ruby bouquet',description:'MARKETING PRODUCT COPY',recipe:'Vase\n12 roses <red>',
          image_url:'https://cdn.atwilltech.com/bouquet.jpg',prices:{1:'100',2:'115',3:'125'}}},
        {name:'Chocolates',variant:'Large box',is_addon:true,price_cents:2500}],delivery_cents:1200,
      taxes:[{label:'State tax',cents:600},{label:'Local tax',cents:225}],discount_cents:500,fill_cents:16525,payout_cents:16525}}]};
    window.posts=[];window.opened=[];
    window.jget=async()=>structuredClone(fsnData);
    window.jpost=async(url,body)=>{posts.push({url,body:JSON.parse(JSON.stringify(body))});await new Promise(resolve=>window.finishPost=resolve);return {};};
    window.pageHeading=title=>'<h1>'+esc(title)+'</h1>';
    window.toast=()=>{};window.show=async()=>{};
    window.openOrder=async id=>{opened.push(id);state.tab='orders';};
  });
  await page.addScriptTag({path:'app/static/fsn-orders.js'});
  await page.addScriptTag({path:'app/static/fsn-reference.js'});
  await page.evaluate(()=>{displayFsnAlerts=()=>{};window.updateFsnSoundButtons=()=>{};return renderFsnOrders();});
  const review=page.locator('.fsn-incoming-order'),text=await review.innerText();
  for(const value of ['Ruby bouquet','Deluxe','12 roses <red>','Chocolates','Large box','Add-on','$150.00','$12.00','$8.25','$5.00','$165.25'])assert.ok(text.includes(value),value);
  assert.doesNotMatch(text,/MARKETING/);
  assert.equal(await review.locator('[data-fsn-reference-image]').getAttribute('src'),'/api/fsn/orders/123/reference-image/0?environment=production');
  await page.waitForFunction(()=>document.querySelector('[data-fsn-reference-image]').parentElement.hidden);
  assert.equal(await review.locator('[data-fsn-photo-error]').isVisible(),true);
  assert.equal(await page.evaluate(()=>posts.length),0);
  await page.evaluate(()=>{const accept=document.querySelector('[data-fsn-accept]');void accept.onclick();void accept.onclick();});
  assert.equal(await page.evaluate(()=>posts.length),1);
  await page.evaluate(()=>{fsnData.rows[0].state='accepted';fsnData.rows[0].entity_id=88;finishPost();});
  await page.waitForFunction(()=>opened.length===1);
  assert.deepEqual(await page.evaluate(()=>posts),[{url:'/api/fsn/inbox/123/decision',body:{environment:'production',revision:1,action:'accept'}}]);
  assert.deepEqual(await page.evaluate(()=>opened),[88]);
});
