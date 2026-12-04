/* Transfer an in-memory synthetic POS order to the isolated Stripe sandbox. */
(function(root){
  'use strict';
  async function checkout(order){
    if(!order || typeof order!=='object' || Array.isArray(order))throw new Error('A test order is required.');
    const text=JSON.stringify(order);
    if(text.length>200000)throw new Error('Test order is too large.');
    const popup=root.open('/stripe-uat','_blank','popup,width=850,height=800');
    if(!popup)throw new Error('Allow pop-ups to open the Stripe test.');
    return new Promise((resolve,reject)=>{
      let timer;
      function finish(error){root.removeEventListener('message',receive);root.clearTimeout(timer);error?reject(error):resolve();}
      function receive(event){
        if(event.origin!==root.location.origin || event.source!==popup || event.data?.type!=='STRIPE_SANDBOX_READY')return;
        popup.postMessage({type:'STRIPE_SANDBOX_ORDER',order:text},root.location.origin);
        finish();
      }
      root.addEventListener('message',receive);
      timer=root.setTimeout(()=>finish(new Error('The Stripe test could not open. Check the test configuration.')),15000);
    });
  }
  root.POSStripeSandbox=Object.freeze({checkout});
})(window);
