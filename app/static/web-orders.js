"use strict";
const webInbox = {seen:new Set(), current:[], lastSound:0, busy:false, started:false, filter:"pending"};
async function pollWebOrders(){
  const banner=$("#web-order-alert");
  if(!banner || webInbox.busy)return;
  if(!mayOpen("web-orders")){banner.hidden=true;return;}
  webInbox.busy=true;
  try{
    const {rows}=await jget("/api/web-orders?alerts=true");
    const keys=rows.map(r=>r.source+r.key+r.status);
    const changed=keys.join()!==webInbox.current.join();
    webInbox.current=keys;
    const count=keys.filter(k=>!webInbox.seen.has(k)).length;
    banner.hidden=!count;
    const message=count+" web order"+(count===1?" needs":"s need")+" attention";
    if(banner.querySelector("strong").textContent!==message)banner.querySelector("strong").textContent=message;
    if(count && Date.now()-webInbox.lastSound>12000){
      webInbox.lastSound=Date.now();
      playFsnTone("shop-bell","loud","web");
    }
    if(changed && state.tab==="web-orders" && $("#web-inbox") && !$("#web-inbox [data-busy]"))
      await renderWebOrders();
  }catch{ /* Keep outstanding alerts visible during a network interruption. */ }
  finally{webInbox.busy=false;}
}
function startWebOrderAlerts(){
  if(webInbox.started || !$("#web-order-alert"))return;
  webInbox.started=true;
  $("#web-ack").onclick=()=>{
    webInbox.current.forEach(k=>webInbox.seen.add(k));
    $("#web-order-alert").hidden=true;
  };
  $("#web-sound").onclick=async()=>{await enableFsnSound();playFsnTone("shop-bell","loud","web");};
  document.addEventListener("pointerdown",()=>enableFsnSound(true),{once:true});
  void pollWebOrders();
  setInterval(pollWebOrders,5000);
}
async function renderWebOrders(){
  const data=await jget("/api/web-orders");
  if(state.tab!=="web-orders")return;
  const view=$("#view");
  const labels={pending:"Awaiting acceptance",accepted:"Accepted",rejected:"Rejected",
    refund_review:"Return needs verification",payment_review:"Payment needs verification"};
  const section=r=>["accepted","rejected"].includes(r.status)?r.status:"pending";
  const rows=data.rows.filter(r=>section(r)===webInbox.filter);
  view.innerHTML='<section id="web-inbox"><h1>Web Orders</h1><div class="bar">'+
    ["pending","accepted","rejected"].map(f=>`<button data-filter="${f}" aria-pressed="${f===webInbox.filter}"
      class="${f===webInbox.filter?"":"secondary"}">${f[0].toUpperCase()+f.slice(1)} (${data.rows.filter(r=>section(r)===f).length})</button>`).join("")+
    '<button data-refresh class="secondary">Refresh</button></div><div data-list></div></section>';
  for(const button of view.querySelectorAll("[data-filter]"))button.onclick=()=>{webInbox.filter=button.dataset.filter;show("web-orders");};
  view.querySelector("[data-refresh]").onclick=()=>show("web-orders");
  const list=view.querySelector("[data-list]");
  if(!rows.length)list.textContent="No orders in this queue.";
  const money=n=>new Intl.NumberFormat("en-US",{style:"currency",currency:"USD"}).format(n/100);
  for(const r of rows){
    const d=r.details,paid=r.source==="card",decision=r.decision;
    const card=document.createElement("article");card.className="card";
    const line=(tag,value)=>{const el=document.createElement(tag);el.textContent=value;card.append(el);};
    line("h2",(r.sandbox?"SANDBOX · ":"")+r.key.slice(0,12).toUpperCase()+" · "+labels[r.status]);
    line("p",[r.location,r.created,d.order_type||d.fulfillment,d.delivery_date||d.date,d.pickup_time||d.time].filter(Boolean).join(" · "));
    line("p",[d.sender_name||d.name,d.sender_phone||d.phone,d.sender_email||d.email].filter(Boolean).join(" · "));
    line("p",[d.recipient_name||d.recipient,d.recipient_phone,d.shipping_address||d.address].filter(Boolean).join(" · "));
    for(const i of d.items||[])line("div",[(i.qty||i.quantity)+" × "+i.name,i.variant,money(i.unit_cents??Math.round(Number(i.price)*100))+" each"].filter(Boolean).join(" · "));
    if(d.card_message||d.message)line("p","Card message — "+(d.card_message||d.message));
    if(d.delivery_instructions||d.instructions)line("p",d.delivery_instructions||d.instructions);
    line("strong",paid?"Card · "+money(r.cents):"Unpaid request · Merchandise "+money(d.subtotal_cents));
    if(decision)line("p",[decision.reviewer,decision.decided_at,decision.reason,r.reversal].filter(Boolean).join(" · "));
    const actions=document.createElement("div");actions.className="bar";card.append(actions);list.append(card);
    const button=(label,fn)=>{const el=document.createElement("button");el.textContent=label;el.onclick=fn;actions.append(el);};
    if(decision?.order_id)button("Open ticket",()=>openOrder(decision.order_id,()=>show("web-orders")));
    if(r.status==="payment_review")line("p","Check the original payment before accepting or rejecting. Do not charge again.");
    async function decide(action){
      let reason="";
      if(action==="reject"){
        reason=decision?.reason||prompt("Why are you rejecting this order?")?.trim();
        if(!reason)return;
        if(paid && !r.reversal && !confirm("Reject this order and return "+money(r.cents)+" to the original card?"))return;
      }
      card.dataset.busy="1";
      for(const el of actions.children)el.disabled=true;
      try{
        const result=await jpost("/api/web-orders/"+r.source+"/"+r.key,{action,reason});
        if(action==="check")toast("Payment status — "+result.status);
        if(result.order_id)await openOrder(result.order_id,()=>show("web-orders"),null,{previewTicket:true});
        else await show("web-orders");
      }catch(error){toast(error.message,false);await show("web-orders");}
      finally{delete card.dataset.busy;void pollWebOrders();}
    }
    if(r.status==="payment_review")button("Check original payment",()=>decide("check"));
    if(r.status==="pending")button("Accept and open ticket",()=>decide("accept"));
    if(["pending","refund_review"].includes(r.status)){
      if(!paid||data.can_refund)button(r.status==="refund_review"?(r.reversal?"Check return":"Retry rejection"):paid?"Reject and return payment":"Reject",()=>decide("reject"));
      else line("p","A user with refund approval permission must reject a paid order.");
    }
  }
}
