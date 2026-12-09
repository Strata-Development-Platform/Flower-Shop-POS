/* Public storefront: server-priced checkout. No card data stored. */
(function(root){
  "use strict";
  const storageKey="flower-shop-payment-reference";
  let paymentInProgress=false;
  async function withPaymentLock(action){
    const locks=root.navigator && root.navigator.locks;
    if(!locks || typeof locks.request!=="function")
      throw new Error("Online payment needs a browser that supports secure payment coordination. Contact the shop.");
    return locks.request("flower-shop-storefront-payment",{mode:"exclusive",ifAvailable:true},async lock=>{
      if(!lock)throw new Error("A payment is already in progress in another tab. Return to that tab.");
      return await action();
    });
  }
  async function call(endpoint,body){
    const response=await fetch("/checkout/payment/"+endpoint,body===undefined?{}:{
      method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(body)});
    const result=await response.json();
    if(!response.ok){const error=new Error(result.error||"Online payment unavailable.");error.status=response.status;throw error;}
    return result;
  }
  function getPending(){
    function read(storage){
      const data=JSON.parse(storage.getItem(storageKey)||"null");
      if(data===null)return null;
      if(!data||typeof data.request_key!=="string"||typeof data.secret!=="string"||typeof data.submitted!=="boolean")
        throw new Error("Original payment reference is unavailable.");
      return data;
    }
    const shared=read(localStorage),legacy=read(sessionStorage);
    if(shared&&legacy&&(shared.request_key!==legacy.request_key||shared.secret!==legacy.secret))
      throw new Error("Multiple payment references require shop review.");
    if(shared&&legacy)return {...shared,submitted:shared.submitted||legacy.submitted};
    return shared||legacy;
  }
  function save(data){localStorage.setItem(storageKey,JSON.stringify(data));sessionStorage.removeItem(storageKey);}
  function clear(){sessionStorage.removeItem(storageKey);localStorage.removeItem(storageKey);}
  async function context(){return call("context");}
  function money(cents){return (cents/100).toLocaleString("en-US",{style:"currency",currency:"USD"});}
  function confirmed(result){
    return Boolean(result.reference && ((result.status==="posted" && result.confirmation) ||
      (["awaiting_acceptance","refund_review","rejected"].includes(result.status) &&
       Number.isSafeInteger(result.amount_cents) && result.amount_cents>0)));
  }
  async function recover(){
    if(paymentInProgress)throw new Error("A payment is already in progress.");
    paymentInProgress=true;
    try{
    return await withPaymentLock(async()=>{
    const saved=getPending();
    if(!saved)return null;
    // Preserve legacy tab-only references before starting an asynchronous inquiry.
    save(saved);
    const evidence=await call("status",{request_key:saved.request_key,secret:saved.secret});
    if(confirmed(evidence)){clear();return evidence;}
    if(evidence.status==="posted")throw new Error("Payment confirmation is unavailable. Keep the original reference and contact the shop.");
    if(evidence.status==="declined"||evidence.status==="expired"&&!saved.submitted){clear();return {released:true};}
    if(saved.submitted){
      const result=await call("submit",{request_key:saved.request_key,secret:saved.secret,token:null,expiry:null});
      if(!confirmed(result))throw new Error("Payment is not yet verified.");
      clear();return result;
    }
    if(evidence.status==="ready"){clear();return {released:true};}
    throw new Error("The original payment requires review. Contact the shop with reference "+saved.request_key+".");
    });
    }finally{paymentInProgress=false;}
  }
  async function pay(order,config){
    if(paymentInProgress)throw new Error("A payment is already in progress.");
    paymentInProgress=true;
    try{
    return await withPaymentLock(async()=>{
    if(getPending())throw new Error("Recover the original payment before starting another.");
    const quote=await call("quote",order);
    if(!Number.isSafeInteger(quote.amount_cents)||quote.amount_cents<=0)throw new Error("Invalid payment quote.");
    if(Boolean(quote.sandbox)!==Boolean(config.sandbox)||Boolean(quote.sandbox)!==/-uat$/i.test(config.site))
      throw new Error("Payment mode changed. Reload checkout before paying.");
    const saved={request_key:quote.request_key,secret:quote.secret,submitted:false};
    save(saved);
    return await new Promise((resolve,reject)=>{
      const dialog=document.createElement("dialog");
      dialog.innerHTML='<h2>Review payment</h2><p data-total></p><p data-reference></p><div data-frame></div><p role="status"></p><button type="button" data-pay disabled>Pay now</button> <button type="button" data-close>Cancel</button>';
      if(quote.sandbox){
        dialog.querySelector("h2").textContent="Sandbox test order";
        dialog.querySelector("[data-pay]").textContent="Submit test payment";
      }
      document.body.append(dialog);
      dialog.querySelector("[data-total]").textContent="Subtotal "+money(quote.subtotal_cents)+
        (quote.delivery_cents?" + delivery "+money(quote.delivery_cents):"")+
        (quote.fee_cents?" + card fee "+money(quote.fee_cents):"")+" + tax "+money(quote.tax_cents)+" = "+money(quote.amount_cents);
      dialog.querySelector("[data-reference]").textContent=(quote.sandbox?"Use a test card only. No money will be collected. The shop will not fulfill this order. ":"")+"Payment reference: "+saved.request_key;
      const status=dialog.querySelector('[role="status"]'),button=dialog.querySelector("[data-pay]"),close=dialog.querySelector("[data-close]");
      let token=null,destroy=null,busy=false,done=false;
      function finish(error,result){
        if(done)return;done=true;if(destroy)destroy();
        if(token){token.token="";token.expiry="";token=null;}
        dialog.close();dialog.remove();if(error)reject(error);else resolve(result);
      }
      function dismiss(){
        if(busy)return;
        if(saved.submitted){finish(new Error("Payment not confirmed. Check your original payment reference "+saved.request_key+"."));}
        else {clear();finish(null,{cancelled:true});}
      }
      close.onclick=dismiss;
      dialog.addEventListener("cancel",e=>{e.preventDefault();dismiss();});
      button.onclick=async()=>{
        if(!token||busy||saved.submitted)return;
        saved.submitted=true;
        try{save(saved);}catch(_){saved.submitted=false;finish(new Error("Payment reference unavailable; no charge sent."));return;}
        busy=true;button.disabled=true;close.disabled=true;
        status.textContent="Processing. Do not submit again.";
        const data=token;token=null;
        if(destroy){destroy();destroy=null;}
        try{
          const result=await call("submit",{request_key:saved.request_key,secret:saved.secret,token:data.token,expiry:data.expiry});
          if(!confirmed(result))throw new Error("Payment not confirmed.");
          clear();finish(null,result);
        }catch(_){
          status.textContent="The outcome needs verification. Close and check the original payment; do not send another order or charge.";
          close.textContent="Close and keep payment reference";
        }finally{data.token="";data.expiry="";busy=false;close.disabled=false;}
      };
      try{
        dialog.showModal();
        destroy=root.POSCardPointeTokenizer.mount(dialog.querySelector("[data-frame]"),config.site,value=>{
          if(!done&&!saved.submitted){token=value;button.disabled=false;status.textContent="Confirm the total before paying.";}
        },()=>{status.textContent="Card entry incomplete.";},{uatCvv:Boolean(quote.sandbox)});
      }catch(error){clear();finish(error);}
    });
    });
    }finally{paymentInProgress=false;}
  }
  root.POSStorefrontPayment=Object.freeze({context,pay,recover,getPending});
})(window);
