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
    if(!response.ok){const error=new Error(result.error||"Online payment unavailable.");error.status=response.status;
      error.scheduleChanged=result.schedule_changed===true && (endpoint==="quote" ||
        (endpoint==="submit" && body?.request_key && result.request_key===body.request_key));
      throw error;}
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
  // Keep the receipt capability only in memory, never in a URL or browser storage.
  const receiptProof = new WeakMap();
  function withReceipt(result, saved) {
    receiptProof.set(result, {request_key:saved.request_key, secret:saved.secret});
    return result;
  }
  async function receipt(result, email=false) {
    const proof = receiptProof.get(result);
    if (!proof) throw new Error("Receipt reference is unavailable. Contact the shop.");
    return call(email ? "receipt-email" : "receipt", proof);
  }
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
    if(confirmed(evidence)){clear();return withReceipt(evidence,saved);}
    if(evidence.status==="posted")throw new Error("Payment confirmation is unavailable. Keep the original reference and contact the shop.");
    if(evidence.status==="declined"||evidence.status==="expired"&&!saved.submitted){clear();return {released:true};}
    if(saved.submitted){
      const result=await call("submit",{request_key:saved.request_key,secret:saved.secret,token:null,expiry:null});
      if(!confirmed(result))throw new Error("Payment is not yet verified.");
      clear();return withReceipt(result,saved);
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
    if(typeof quote.site!=="string"||quote.site.toLowerCase()!==String(config.site).toLowerCase())
      throw new Error("Payment configuration changed. Reload checkout before paying.");
    const dialog=document.getElementById("storefront-payment")?.content.querySelector("dialog")?.cloneNode(true);
    if(!dialog)throw new Error("Card entry is unavailable. Reload checkout before paying.");
    const saved={request_key:quote.request_key,secret:quote.secret,submitted:false};
    const status=dialog.querySelector('[role="status"]'),button=dialog.querySelector("[data-pay]"),
      close=dialog.querySelector("[data-close]"),change=dialog.querySelector("[data-change]");
    dialog.querySelector(".payment-sandbox").hidden=!quote.sandbox;
    dialog.querySelector("[data-subtotal]").textContent=money(quote.subtotal_cents);
    dialog.querySelector("[data-delivery-row]").hidden=order.fulfillment==="pickup" && !quote.delivery_cents;
    dialog.querySelector("[data-delivery-fee]").textContent=money(quote.delivery_cents);
    const wireRow=dialog.querySelector("[data-wire-row]"),wireNotice=dialog.querySelector("[data-wire-notice]");
    if(wireRow)wireRow.hidden=!quote.wire_out;
    const wireAmount=dialog.querySelector("[data-wire-fee]");
    if(wireAmount)wireAmount.textContent=quote.wire_out?money(quote.wire_fee_cents||0):"";
    if(wireNotice)wireNotice.hidden=!quote.wire_out;
    dialog.querySelector("[data-fee-row]").hidden=!(quote.fee_cents>0);
    dialog.querySelector("[data-fee]").textContent=money(quote.fee_cents);
    dialog.querySelector("[data-tax]").textContent=money(quote.tax_cents);
    dialog.querySelector("[data-total]").textContent=money(quote.amount_cents);
    dialog.querySelector("[data-reference]").textContent=saved.request_key;
    button.textContent=quote.sandbox?"Submit test payment":"Pay "+money(quote.amount_cents);
    save(saved);
    return await new Promise((resolve,reject)=>{
      let token=null,destroy=null,busy=false,done=false;
      function resetCard(){
        if(destroy){destroy();destroy=null;}
        if(token){token.token="";token.expiry="";token=null;}
        button.disabled=true;change.hidden=true;
      }
      function finish(error,result){
        if(done)return;done=true;resetCard();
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
        busy=true;button.disabled=true;close.disabled=true;change.hidden=true;
        status.textContent="Processing. Do not submit again.";
        const data=token;token=null;
        if(destroy){destroy();destroy=null;}
        try{
          const result=await call("submit",{request_key:saved.request_key,secret:saved.secret,token:data.token,expiry:data.expiry});
          if(!confirmed(result))throw new Error("Payment not confirmed.");
          clear();finish(null,withReceipt(result,saved));
        }catch(error){
          if(error.scheduleChanged){clear();finish(error);return;}
          status.textContent="The outcome needs verification. Close and check the original payment; do not send another order or charge.";
          dialog.querySelector(".payment-reference").open=true;
          close.textContent="Close and keep payment reference";
        }finally{data.token="";data.expiry="";busy=false;close.disabled=false;}
      };
      function enterCard(){
        if(done||busy||saved.submitted)return;
        resetCard();
        status.textContent="";
        try{
          destroy=root.POSCardPointeTokenizer.mount(dialog.querySelector("[data-frame]"),config.site,value=>{
            if(done||saved.submitted)return;
            token=value;button.disabled=false;change.hidden=false;
            status.textContent="Card ready. Review your total before paying.";
          },()=>{status.textContent="Check your card details and try again.";},
          {requireCvv:true,storefront:true});
        }catch(error){clear();finish(error);}
      }
      change.onclick=enterCard;
      try{
        document.body.append(dialog);
        dialog.showModal();
        enterCard();
      }catch(error){clear();finish(error);}
    });
    });
    }finally{paymentInProgress=false;}
  }
  root.POSStorefrontPayment=Object.freeze({context,pay,recover,getPending,receipt});
})(window);
