/* Qualified staff checkout only. Never retain card tokens or checkout PII. */
(function(root){
  "use strict";
  const storageKey="pos-cardpointe-unresolved-reference";
  const contextUrl=kind=>"/api/cardpointe/production/context"+
    (["order","register"].includes(kind)?"?scope="+kind:"");
  const recoveryUrl=key=>"/api/cardpointe/production/recovery/"+encodeURIComponent(key);
  function pending(){return root.sessionStorage.getItem(storageKey);}
  function remember(key){root.sessionStorage.setItem(storageKey,key);}
  function clear(key){if(pending()===key)root.sessionStorage.removeItem(storageKey);}
  function unresolved(message,key){
    const error=new Error(message+" Reference: "+key+". Do not collect another card payment until this is resolved.");
    error.uncertain=true;
    return error;
  }
  function declined(){const error=new Error("Card declined. Start a new reviewed checkout.");error.declined=true;return error;}
  function notSent(key){
    const error=new Error("The POS stopped this checkout before sending a charge. Review the order and start a new payment. Reference: "+key+".");
    error.notSent=true;
    return error;
  }
  function resolved(key){
    const error=new Error("An administrator confirmed this payment was not processed. Review the balance and start a new payment. Reference: "+key+".");
    error.notSent=true;
    return error;
  }
  function checkoutKind(routes){
    return routes.submit==="/api/orders/cardpointe/production/submit"?"order":
      routes.submit==="/api/register/cardpointe/production/submit"?"register":"collection";
  }
  function choosePaymentMethod(order){
    return new Promise(resolve=>{
      const dialog=document.createElement("dialog");
      dialog.innerHTML='<h3>Card payment</h3><p data-total></p><p>Choose CardPointe secure card entry, or record a payment already taken on your existing terminal.</p><div class="bar"><button type="button" data-cardpointe>Charge with CardPointe</button><button type="button" data-external>Record payment from existing terminal</button><button type="button" data-close>Cancel</button></div>';
      const amount=Number(order.expected_payment_total ?? order.amount_paid ?? order.payment?.amount ?? order.payment_amount);
      dialog.querySelector("[data-total]").textContent=Number.isFinite(amount)&&amount>0
        ?"Payment amount: "+amount.toLocaleString("en-US",{style:"currency",currency:"USD"}):"Use the reviewed payment amount for this sale.";
      let done=false;
      function finish(choice){if(done)return;done=true;dialog.close();dialog.remove();resolve(choice);}
      dialog.querySelector("[data-cardpointe]").onclick=()=>finish("cardpointe");
      dialog.querySelector("[data-external]").onclick=()=>{
        if(root.confirm("Confirm that this payment was successfully completed on your existing terminal for the reviewed amount. This records the payment in the POS and does not charge the card."))finish("external");
      };
      dialog.querySelector("[data-close]").onclick=()=>finish("cancelled");
      dialog.addEventListener("cancel",event=>{event.preventDefault();finish("cancelled");});
      document.body.append(dialog);dialog.showModal();
    });
  }
  function confirmedUnpaid(row,key){
    if(row?.status!=="not_processed")return false;
    if(row.checkout_key!==key)throw unresolved("The resolution belongs to a different checkout.",key);
    return true;
  }
  async function checkout(order,api,routes){
    const kind=checkoutKind(routes),config=await api.get(contextUrl(kind));
    let key=order.request_key;
    if(Array.isArray(config.unresolved) && (config.unresolved.length>1 ||
        (pending() && config.unresolved.length && config.unresolved[0]?.reference!==pending())))
      throw unresolved("Multiple payment references require administrator review.",pending()||config.unresolved[0]?.reference);
    if(!pending() && Array.isArray(config.unresolved) && config.unresolved.length){
      const prior=config.unresolved[0]?.reference;
      if(typeof prior!=="string"||!/^[A-Za-z0-9_-]{16,80}$/.test(prior))
        throw new Error("A prior payment requires review. Ask an administrator before collecting another card payment.");
      try{remember(prior);}catch(_){throw unresolved("Payment reference storage unavailable.",prior);}
    }
    if(!config.enabled&&!config.recovery_enabled){
      const prior=pending();
      if(prior){
        let evidence;
        try{evidence=await api.get(recoveryUrl(prior));}catch(_){throw unresolved("A prior card payment remains unresolved.",prior);}
        if(confirmedUnpaid(evidence,prior)||["posted","declined","not_sent"].includes(evidence.status))clear(prior);
        else throw unresolved("Integrated payments are disabled but a prior payment remains unresolved.",prior);
      }
      return {offline:true};
    }
    if(!config.enabled&&!pending())return {offline:true};
    if(typeof key!=="string"||!/^[A-Za-z0-9_-]{16,80}$/.test(key))throw new Error("Stable payment reference required.");
    const previous=pending();
    if(previous && previous!==key){
      let evidence;
      try{evidence=await api.get(recoveryUrl(previous));}
      catch(_){throw unresolved("A prior payment could not be verified.",previous);}
      if(confirmedUnpaid(evidence,previous)||["declined","not_sent"].includes(evidence.status))clear(previous);
      else if(["pending","sending","review","uncertain","approved","posted"].includes(evidence.status)){
        let restored=null;
        {
          try{
            const draft=await api.get(recoveryUrl(previous)+'/draft');
            const collection=routes.submit.match(/^\/api\/collections\/accounts\/([^/]+)\/cardpointe\/production\/submit$/);
            const expected=routes.submit==='/api/orders/cardpointe/production/submit'?'order':
              routes.submit==='/api/register/cardpointe/production/submit'?'register':collection?'collection':null;
            if(draft?.kind && expected && draft.kind!==expected)
              throw unresolved("The saved payment belongs to a different checkout. Recover it from its original screen.",previous);
            if(draft?.kind==='collection' && collection && draft.body?.customer_id!==decodeURIComponent(collection[1]))
              throw unresolved("The saved payment belongs to a different customer.",previous);
            const saved=draft?.kind==='collection'?draft.body?.checkout:draft?.body;
            if(draft?.kind===expected && saved?.request_key===previous)restored=saved;
          }catch(error){if(error.uncertain)throw error;if(error.status!==404)throw unresolved("The saved checkout could not be retrieved.",previous);}
        }
        const prompt=restored
          ?"Restore the original saved checkout (reference "+previous+")? "+(evidence.status==='pending'?"You may still need to charge the card.":"The existing payment will be checked without another charge.")
          :evidence.status==="pending"
          ?"A previous checkout needs attention (reference "+previous+"). Have you re-entered the exact original checkout? Select OK to review it; you may still need to charge the card."
          :"A previous card payment needs attention (reference "+previous+"). Have you re-entered the exact original checkout? Select OK to verify and recover it without another charge, or Cancel to stop.";
        if(!root.confirm(prompt))
          throw unresolved("The prior payment requires review.",previous);
        key=previous;
        order=restored || {...order,request_key:key};
      }else throw unresolved("A prior payment is "+evidence.status+". Ask an administrator to review it.",previous);
    }
    let existing=null;
    try{existing=await api.get(recoveryUrl(key));}
    catch(error){if(error.status!==404)throw unresolved("Payment status unavailable.",key);}
    if(existing){
      if(confirmedUnpaid(existing,key)){clear(key);throw resolved(key);}
      if(existing.status==="not_sent"){clear(key);throw notSent(key);}
      if(existing.status==="declined"){clear(key);throw declined();}
      if(existing.status!=="pending"){
        remember(key);
        if(["sending","review","uncertain"].includes(existing.status)){
          try{existing=await api.post(recoveryUrl(key),{});}catch(_){throw unresolved("Processor verification unavailable.",key);}
        }
        if(confirmedUnpaid(existing,key)){clear(key);throw resolved(key);}
        if(existing.status==="declined"){clear(key);throw declined();}
        if(!["approved","posted"].includes(existing.status))throw unresolved("Payment status is "+existing.status+".",key);
        try{
          const result=await api.post(routes.submit,{checkout:order,token:null,expiry:null});
          clear(key);return {result};
        }catch(_){throw unresolved("The existing payment could not be posted.",key);}
      }
    }else if(pending()===key){
      // A lost submit may still be in progress. A missing row is not permission to re-charge.
      throw unresolved("The previous submission has no verified processor record.",key);
    }
    if(!config.enabled){
      if(existing||pending())throw unresolved("New CardPointe payments are disabled and this checkout still needs review.",key);
      return {offline:true};
    }
    if(config.allow_external&&!existing&&!routes.processorOnly){
      const method=await choosePaymentMethod(order);
      if(method==="external")return {external:true};
      if(method==="cancelled")return {cancelled:true};
    }
    const quote=await api.post(routes.preflight,order);
    if(!quote.ok||quote.checkout_key!==key||!Number.isSafeInteger(quote.amount_cents)||quote.amount_cents<=0)throw new Error("Invalid payment quote.");
    return new Promise((resolve,reject)=>{
      const dialog=document.createElement("dialog");
      dialog.innerHTML='<h3>CardPointe card payment</h3><p data-total></p><p data-reference></p><div data-frame></div><p role="status"></p><div class="bar"><button type="button" data-pay disabled>Charge with CardPointe</button><button type="button" data-terminal hidden>Charge assigned terminal</button><button type="button" data-close>Cancel</button></div>';
      document.body.append(dialog);
      const status=dialog.querySelector('[role="status"]'),pay=dialog.querySelector("[data-pay]"),close=dialog.querySelector("[data-close]");
      dialog.querySelector("[data-total]").textContent="Total to charge: "+(quote.amount_cents/100).toLocaleString("en-US",{style:"currency",currency:"USD"});
      dialog.querySelector("[data-reference]").textContent="Payment reference: "+key;
      let token=null,destroy=null,busy=false,done=false,submitted=false;
      let warning="Payment verification is incomplete. Ask an administrator to check the CardPointe transaction register.";
      const terminal=dialog.querySelector("[data-terminal]");
      terminal.hidden=!config.terminal_enabled;
      function finish(error,value){
        if(done)return;
        done=true;
        if(destroy)destroy();
        if(token){token.token="";token.expiry="";token=null;}
        dialog.close();dialog.remove();
        if(error)reject(error);else resolve(value);
      }
      dialog.addEventListener("cancel",e=>{e.preventDefault();if(!busy)finish(submitted?unresolved(warning,key):null,{cancelled:true});});
      close.onclick=()=>{if(!busy)finish(submitted?unresolved(warning,key):null,{cancelled:true});};
      async function submit(useTerminal){
        if(busy||submitted||(!useTerminal&&!token)|| (useTerminal&&!config.terminal_enabled))return;
        if(useTerminal&&!confirm("Send the displayed total to the assigned payment terminal?"))return;
        try{remember(key);}catch(_){finish(new Error("Payment reference storage unavailable. No charge sent."));return;}
        busy=true;submitted=true;pay.disabled=true;close.disabled=true;terminal.disabled=true;
        status.textContent=useTerminal?"Follow the assigned terminal prompts. Do not repeat.":"Processing payment. Do not repeat.";
        const data=token||{token:null,expiry:null};token=null;
        if(destroy){destroy();destroy=null;}
        try{
          const result=await api.post(routes.submit+(useTerminal?"?terminal=1":""),{checkout:order,token:useTerminal?null:data.token,expiry:useTerminal?null:data.expiry});
          clear(key);finish(null,{result});
        }catch(error){
          const blocked=error.status===409 && error.details?.code==="prior_payment_unresolved" &&
            error.details?.request_key===key && typeof error.details?.prior_reference==="string" &&
            /^[A-Za-z0-9_-]{16,80}$/.test(error.details.prior_reference);
          if(blocked){
            const prior=error.details.prior_reference;
            try{remember(prior);}catch(_){}
            finish(unresolved("An earlier payment needs review; no new payment was sent.",prior));
            return;
          }
          // One inquiry only. Never replay credentials or the terminal flag.
          data.token="";data.expiry="";
          status.textContent="Checking the original payment with CardPointe. Do not charge again.";
          const matches=row=>row?.checkout_key===key && row.amount_cents===quote.amount_cents;
          let evidence;
          try{
            evidence=await api.get(recoveryUrl(key));
            if(matches(evidence) && ["sending","uncertain","review"].includes(evidence.status))
              evidence=await api.post(recoveryUrl(key),{});
          }catch(_){evidence=null;}
          if(matches(evidence)){
            if(evidence.status==="not_processed"){clear(key);finish(resolved(key));return;}
            if(evidence.status==="not_sent"){clear(key);finish(notSent(key));return;}
            if(evidence.status==="declined"){clear(key);finish(declined());return;}
            if(["approved","posted"].includes(evidence.status)){
              warning=evidence.status==="posted"
                ?"Payment already recorded. Check the original receipt or recover the saved checkout."
                :"CardPointe approved this payment. Recover the original checkout to finish recording it.";
              status.textContent="Payment confirmed. Retrieving the original checkout without charging again…";
              try{
                const result=await api.post(routes.submit,{checkout:order,token:null,expiry:null});
                if(result?.ok===true){clear(key);finish(null,{result});return;}
              }catch(_){ /* Preserve the original reference for manual recovery. */ }
            }else if(evidence.status==="pending"){
              warning="The checkout is reserved. Recover the original checkout to check its status.";
            }
          }
          status.textContent=warning+" Do not charge again.";
          close.textContent="Close and keep reference";
        }finally{data.token="";data.expiry="";busy=false;close.disabled=false;}
      }
      pay.onclick=()=>submit(false);terminal.onclick=()=>submit(true);
      try{
        dialog.showModal();
        destroy=root.POSCardPointeTokenizer.mount(dialog.querySelector("[data-frame]"),config.site,data=>{
          if(!submitted&&!done){token=data;pay.disabled=false;status.textContent="Card token received. Confirm the total before charging.";}
        },()=>{status.textContent="Card entry could not be tokenized.";},{requireCvv:true});
      }catch(error){finish(error);}
    });
  }
  async function recoveryNotice(api,screen,customerId){
    const config=await api.get(contextUrl(screen));
    const entries=Array.isArray(config.unresolved)?config.unresolved:[];
    const local=pending();
    if(entries.length>1 || (local && entries.length && entries[0]?.reference!==local))
      return "Multiple previous card payments need administrator review. Do not collect another card payment.";
    const key=local||entries[0]?.reference;
    if(!key)return "";
    if(typeof key!=="string"||!/^[A-Za-z0-9_-]{16,80}$/.test(key))
      return "A previous card payment needs administrator review. Do not collect another card payment.";
    if(local){
      try{
        const previous=await api.get(recoveryUrl(local));
        if(previous?.checkout_key===local && previous.status==="not_processed"){
          clear(local);
          return resolved(local).message;
        }
      }catch(_){ /* Keep the reference until a verified result is available. */ }
    }
    if(!config.enabled&&!config.recovery_enabled)
      return "A previous card payment needs review while integrated payments are unavailable. Ask an administrator before collecting another card payment.";
    let draft;
    try{draft=await api.get(recoveryUrl(key)+"/draft");}
    catch(_){return "A previous card payment needs review. Use the original register or ask an administrator before collecting another card payment.";}
    if(!["order","register","collection"].includes(draft?.kind))
      return "A previous card payment needs administrator review. Do not collect another card payment.";
    const name={order:"Take Order",register:"Retail Register",collection:"House Account payments"}[draft.kind];
    if(draft.kind!==screen)
      return "A previous card payment needs review. Open "+name+" to recover it before collecting another card payment.";
    if(screen==="collection" && draft.body?.customer_id!==String(customerId))
      return "A previous House Account payment needs review. Select its original customer before collecting another card payment.";
    return "A previous card payment needs review. Select the recovery button before collecting another card payment.";
  }
  async function restore(kind,api,customerId){
    const config=await api.get(contextUrl(kind));
    if(!config.enabled&&!config.recovery_enabled)throw new Error("Integrated payments are unavailable. Ask an administrator to review the payment.");
    const entries=Array.isArray(config.unresolved)?config.unresolved:[];
    if(entries.length>1 || (pending() && entries.length && entries[0]?.reference!==pending()))
      throw new Error("Multiple payment references require administrator review.");
    const key=pending()||entries[0]?.reference;
    if(typeof key!=="string"||!/^[A-Za-z0-9_-]{16,80}$/.test(key))throw new Error("No saved checkout is available for this employee and register.");
    if(pending()===key){
      const state=await api.get(recoveryUrl(key));
      if(state?.checkout_key===key && state.status==="not_processed"){clear(key);throw resolved(key);}
      if(state?.checkout_key===key && state.status==="not_sent"){clear(key);throw notSent(key);}
      if(state?.checkout_key===key && state.status==="declined"){clear(key);throw declined();}
    }
    const draft=await api.get(recoveryUrl(key)+"/draft");
    if(draft?.kind!==kind)throw new Error("The saved checkout belongs to a different screen. Recover it there.");
    if(kind==="collection" && draft.body?.customer_id!==String(customerId))throw new Error("The saved payment belongs to a different customer. Select the original customer.");
    const body=kind==="collection"?draft.body?.checkout:draft.body;
    if(body?.request_key!==key)throw new Error("The original checkout is unavailable. Ask an administrator to review it.");
    const amount=body.expected_payment_total==null?NaN:Number(body.expected_payment_total);
    const accountAmount=body.amount==null?NaN:Number(body.amount);
    const details=["Reference: "+key,kind==="collection"?"Customer account: "+customerId:"Customer: "+(body.sender_name||body.sender?.name||"Not provided"),
      ...(kind==="collection"?[]:["Recipient: "+(body.recipient_name||body.recipient?.name||"Not provided")]),
      ...(Number.isFinite(amount)?["Payment: "+amount.toLocaleString("en-US",{style:"currency",currency:"USD"})]:
        kind==="collection" && Number.isFinite(accountAmount)?["Account payment before card fees: "+accountAmount.toLocaleString("en-US",{style:"currency",currency:"USD"})]:[])].join("\n");
    if(!root.confirm("Recover this original "+(kind==="collection"?"account payment":kind==="register"?"register sale":"Take Order checkout")+"?\n\n"+details+"\n\nThe payment status will be checked. If no charge was sent, card entry may still be required."))return {cancelled:true};
    const endpoint=kind==="collection"?"/api/collections/accounts/"+encodeURIComponent(customerId):
      kind==="register"?"/api/register":"/api/orders";
    return checkout(body,api,{preflight:endpoint+"/cardpointe/production/preflight",submit:endpoint+"/cardpointe/production/submit"});
  }
  root.POSCardPointeProduction=Object.freeze({checkout,recoveryNotice,restoreOrder:api=>restore("order",api),
    restoreRegister:api=>restore("register",api),restoreCollection:(api,id)=>restore("collection",api,id)});
})(window);
