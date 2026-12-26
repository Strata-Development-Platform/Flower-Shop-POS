/* The short-lived receipt is never sent in a query, stored, or passed to the opener. */
(async function(){
  const receipt=location.hash.slice(1), query=new URLSearchParams(location.search);
  history.replaceState(null,'',location.pathname);
  const note=document.getElementById('return-status');
  if(query.has('cancelled')){
    note.textContent='Authorization cancelled. Return to Stripe settings to try again.';
    return;
  }
  if(query.has('expired')){
    note.textContent='This setup link expired. Return to Stripe settings and choose Continue setup.';
    return;
  }
  try{
    if(receipt&&!/^[a-zA-Z0-9_-]{43}$/.test(receipt))throw Error();
    const response=await fetch('/api/settings/stripe/onboarding',{
      method:'POST',headers:{'Content-Type':'application/json'},
      body:JSON.stringify(receipt?{action:'finish',receipt}:{action:'status'})
    });
    if(!response.ok||response.redirected)throw Error();
    const data=await response.json();
    if(data.stage!=='connected')throw Error();
    if(query.has('checkout')){
      note.textContent=data.sandbox?.last?.reference===query.get('checkout')&&data.sandbox.last.status==='paid'
        ?'Stripe confirmed the test payment. No order or customer balance was changed.'
        :'Payment is not confirmed. Return to Shop Settings and refresh status before trying again.';
      return;
    }
    note.textContent='Stripe account '+data.account+' connected. '+
      (data.cards?'Stripe has enabled card payments. ':'Stripe still needs information or review. ')+
      'Return to Shop Settings to check the connection. POS processing remains off.';
  }catch{
    note.textContent='Connection unverified. Return to the original shop and check status before trying again.';
  }
})();
