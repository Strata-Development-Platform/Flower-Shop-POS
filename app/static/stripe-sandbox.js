/* Isolated administrator-only Stripe test tool. No card details enter the POS. */
(function(root){
  'use strict';
  const key='pos-stripe-uat-reference';
  const doc=root.document, input=doc.querySelector('#test-order'),create=doc.querySelector('#create-test');
  const confirm=doc.querySelector('#confirm-test'),verify=doc.querySelector('#verify-test'),finish=doc.querySelector('#finish-test');
  const cancel=doc.querySelector('#cancel-test');
  const status=doc.querySelector('#stripe-status'),reference=doc.querySelector('#test-reference');
  let stripe=null,card=null,clientSecret=null,ownAttempt=null,verifiedReference=null;
  let imported=false;
  function read(){
    const row=JSON.parse(root.localStorage.getItem(key)||'null');
    if(row===null)return null;
    if(!row||typeof row.reference!=='string'||!/^[A-Za-z0-9_-]{16,80}$/.test(row.reference)||
       !(row.attempt===null||typeof row.attempt==='string'&&/^[a-f0-9]{32}$/.test(row.attempt))||typeof row.submitted!=='boolean')
      throw new Error('The saved test reference is unreadable. Contact the administrator.');
    return row;
  }
  function save(row){root.localStorage.setItem(key,JSON.stringify(row));}
  function show(row){reference.textContent=row?'Checkout reference: '+row.reference:'';create.disabled=Boolean(row);verify.disabled=!row;cancel.disabled=!row;}
  async function locked(fn){
    if(!root.navigator?.locks?.request)throw new Error('This browser cannot safely coordinate payment tests.');
    return root.navigator.locks.request('pos-stripe-uat',{mode:'exclusive',ifAvailable:true},async lock=>{
      if(!lock)throw new Error('A Stripe test is already active in another tab.');
      return fn();
    });
  }
  async function api(url,body){
    const response=await root.fetch(url,body===undefined?{}:{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(body)});
    const data=await response.json();
    if(!response.ok)throw new Error(data.error||'The test could not be verified.');
    return data;
  }
  create.onclick=async()=>{
    create.disabled=true;
    try{await locked(async()=>{
      if(read())throw new Error('Check the existing test before starting another.');
      let order;
      try{order=JSON.parse(input.value)}catch(_){throw new Error('Enter valid test checkout JSON.');}
      if(!order||typeof order!=='object'||Array.isArray(order))throw new Error('Enter a test checkout.');
      order.request_key=root.crypto.randomUUID();
      await api('/api/orders/stripe/uat-preflight',order);
      const row={reference:order.request_key,attempt:null,submitted:false};
      save(row);show(row);
      const result=await api('/api/orders/stripe/uat-create',order);
      if(typeof result.attempt_id!=='string'||!/^[a-f0-9]{32}$/.test(result.attempt_id))throw new Error('Keep the original reference and check the test.');
      row.attempt=result.attempt_id;save(row);
      if(!result.client_secret||!result.publishable_key)throw new Error('Keep the original reference and check the test.');
      if(typeof root.Stripe!=='function')throw new Error('Stripe test card entry could not load. Keep the reference.');
      if(result.connected_account!=null && (typeof result.connected_account!=='string' ||
          !/^acct_[A-Za-z0-9]{8,128}$/.test(result.connected_account)))throw new Error('Check the florist account before continuing.');
      stripe=result.connected_account?root.Stripe(result.publishable_key,{stripeAccount:result.connected_account})
        :root.Stripe(result.publishable_key);
      card=stripe.elements().create('card');
      card.mount('#stripe-card');clientSecret=result.client_secret;ownAttempt=row.attempt;
      input.value='';input.disabled=true;confirm.disabled=false;
      status.textContent='Test amount: $'+(result.amount_cents/100).toFixed(2)+'. Enter a Stripe test card.';
    });}catch(err){status.textContent=err.message||'Keep the original reference and check the test.';try{show(read())}catch(_){create.disabled=true;}}
  };
  confirm.onclick=async()=>{
    confirm.disabled=true;
    try{await locked(async()=>{
      const row=read();
      if(!row||row.attempt!==ownAttempt||row.submitted||!stripe||!card||!clientSecret)throw new Error('Check the original test before continuing.');
      row.submitted=true;save(row);
      status.textContent='Submitting test payment. Do not submit again.';
      const secret=clientSecret;clientSecret=null;
      try{await stripe.confirmCardPayment(secret,{payment_method:{card}})}finally{card.destroy();card=null;}
      status.textContent='Check Stripe for the verified outcome. No POS order was saved.';
    });}catch(_){status.textContent='The test outcome needs verification. Check the original reference; do not submit again.';}
  };
  verify.onclick=async()=>{
    verify.disabled=true;
    try{await locked(async()=>{
      const row=read();if(!row)throw new Error('No saved test reference.');
      if(!row.attempt){
        const data=await api('/api/settings/stripe/test/attempts');
        const matches=data.attempts.filter(item=>item.checkout_key===row.reference);
        if(matches.length!==1)throw new Error('The test cannot be identified. Keep the reference and contact the administrator.');
        row.attempt=matches[0].id;save(row);
      }
      const result=await api('/api/settings/stripe/test/attempt/'+encodeURIComponent(row.attempt)+'/reconcile',{});
      verifiedReference=['approved','declined'].includes(result.status)?{reference:row.reference,attempt:row.attempt}:null;
      finish.disabled=!verifiedReference;
      status.textContent='Stripe test status: '+result.status+'. No POS order was saved.';
    });}catch(err){status.textContent=err.message||'The original test could not be verified.';}
    finally{verify.disabled=false;}
  };
  cancel.onclick=async()=>{
    if(!root.confirm('Cancel this unresolved Stripe test payment?'))return;
    cancel.disabled=true;confirm.disabled=true;
    try{await locked(async()=>{
      const row=read();if(!row)throw new Error('No saved test reference.');
      if(!row.attempt){
        const data=await api('/api/settings/stripe/test/attempts');
        const matches=data.attempts.filter(item=>item.checkout_key===row.reference);
        if(matches.length!==1)throw new Error('The test cannot be identified. Keep the reference and contact the administrator.');
        row.attempt=matches[0].id;save(row);
      }
      const result=await api('/api/settings/stripe/test/attempt/'+encodeURIComponent(row.attempt)+'/cancel',{confirmation:'CANCEL TEST'});
      verifiedReference=['approved','declined'].includes(result.status)?{reference:row.reference,attempt:row.attempt}:null;
      finish.disabled=!verifiedReference;
      status.textContent='Stripe test status: '+result.status+'. No POS order was saved.';
    });}catch(err){status.textContent=err.message||'Cancellation was not verified. Keep the original reference.';}
    finally{cancel.disabled=false;}
  };
  finish.onclick=async()=>{
    try{await locked(async()=>{
      const row=read();
      if(!verifiedReference||!row||row.reference!==verifiedReference.reference||row.attempt!==verifiedReference.attempt)
        throw new Error('Verify the current test first.');
      root.localStorage.removeItem(key);verifiedReference=null;finish.disabled=true;
      if(card){card.destroy();card=null;}clientSecret=null;ownAttempt=null;input.disabled=false;show(null);
      status.textContent='Verified test finished. No POS order was saved.';
    });}catch(err){status.textContent=err.message;}
  };
  try{show(read());status.textContent=read()?'Check the existing test before starting another.':'Ready for a Stripe test.';}
  catch(err){create.disabled=true;verify.disabled=true;cancel.disabled=true;status.textContent=err.message;}
  if(root.opener && typeof root.addEventListener==='function'){
    root.addEventListener('message',event=>{
      if(imported || event.origin!==root.location.origin || event.source!==root.opener || event.data?.type!=='STRIPE_SANDBOX_ORDER')return;
      try{
        if(read())throw new Error('Check the existing test before importing another.');
        if(typeof event.data.order!=='string' || event.data.order.length>200000)throw new Error('The test order is invalid.');
        const order=JSON.parse(event.data.order);
        if(!order || typeof order!=='object' || Array.isArray(order))throw new Error('The test order is invalid.');
        input.value=JSON.stringify(order,null,2);imported=true;
        status.textContent='POS order loaded. Use synthetic details, then validate before entering a test card.';
      }catch(err){status.textContent=err.message||'The test order could not be loaded.';}
    });
    root.opener.postMessage({type:'STRIPE_SANDBOX_READY'},root.location.origin);
  }
})(window);
