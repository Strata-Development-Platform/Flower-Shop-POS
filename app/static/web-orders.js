"use strict";
const webInbox = {current:[],busy:false,filter:"pending",review:null,request:0};
async function pollWebOrders(wait=false){
  if(webInbox.busy)return;
  webInbox.busy=true;
  try{
    const data=await jget("/api/web-orders?alerts=true"+(wait?"&wait=true":""));
    const keys=orderNotifications.web(data);
    const changed=JSON.stringify(keys)!==JSON.stringify(webInbox.current);
    webInbox.current=keys;
    if(changed && state.tab==="web-orders" && $("#web-inbox") && !webInbox.review?.open && !$("#web-inbox [data-busy]"))
      await renderWebOrders();
  }finally{webInbox.busy=false;}
}
function startWebOrderAlerts(){
  if(!mayOpen("web-orders") || window.self!==window.top)return;
  orderNotifications.start(activeStaff.staff_id,activeStaff.location,
    wait=>pollWebOrders(wait),()=>pollFsnAlerts(),activeStaff.order_sounds,activeStaff.demo_generation);
}
function requestWebReturnApproval(order,amount){
  const dialog=document.createElement("dialog");
  dialog.setAttribute("aria-labelledby","web-approval-title");
  dialog.innerHTML=`<form method="dialog" autocomplete="off">
    <h2 id="web-approval-title">Refund approval required</h2>
    <p data-summary></p>
    <label>Reason for rejection <textarea name="reason" maxlength="500" required></textarea></label>
    <p>Ask an administrator or a refund approver at this store to confirm. You will stay signed in.</p>
    <label>Approver username or email <input name="username" maxlength="254" autocapitalize="none" required></label>
    <label>Approver password <input name="password" type="password" maxlength="256" autocomplete="off" required></label>
    <div class="bar"><button type="submit" value="approve"></button>
    <button type="button" class="secondary">Cancel</button></div></form>`;
  const form=dialog.querySelector("form"),fields=form.elements;
  const checking=Boolean(order.reversal);
  dialog.querySelector("[data-summary]").textContent=(order.sandbox?"Sandbox · ":"")+order.location+
    " · "+order.key.slice(0,12).toUpperCase()+" · "+order.details.sender_name+" · "+
    (checking?"Verify the existing return of ":"Reject this order and return ")+amount+
    (checking?". No second return will be sent.":" to the original card.");
  fields.reason.value=order.decision?.reason||"";
  fields.reason.readOnly=Boolean(order.decision);
  dialog.querySelector('[type="submit"]').textContent=checking?"Confirm and check return":"Approve rejection and return "+amount;
  dialog.querySelector('[type="button"]').onclick=()=>dialog.close("cancel");
  document.body.append(dialog);
  return new Promise(resolve=>{
    dialog.addEventListener("close",()=>{
      const result=dialog.returnValue==="approve"?{reason:fields.reason.value.trim(),
        approval:{username:fields.username.value.trim(),password:fields.password.value}}:null;
      fields.password.value="";
      dialog.remove();
      resolve(result);
    },{once:true});
    dialog.showModal();
  });
}
function webOrderMoney(cents){
  return Number.isSafeInteger(cents)
    ? new Intl.NumberFormat("en-US",{style:"currency",currency:"USD"}).format(cents/100)
    : "Not saved";
}
function webOrderUnitCents(item){
  if(item.unit_cents!=null)return Number.isSafeInteger(item.unit_cents)?item.unit_cents:null;
  if(item.price==null || String(item.price).trim()==="")return null;
  const cents=Math.round(Number(item.price)*100);
  return Number.isSafeInteger(cents)?cents:null;
}
function webOrderText(parent,tag,value,className=""){
  const element=document.createElement(tag);
  if(className)element.className=className;
  element.textContent=value;
  parent.append(element);
  return element;
}
function webOrderAmount(parent,label,cents){
  const row=document.createElement("div");
  webOrderText(row,"dt",label);
  webOrderText(row,"dd",webOrderMoney(cents));
  parent.append(row);
}
function webOrderReviewItems(parent,order){
  webOrderText(parent,"h3","Products and add-ons");
  const items=order.details?.items||[];
  if(!items.length)webOrderText(parent,"p","No product details were saved with this order.","sub");
  items.forEach((item,index)=>{
    const row=document.createElement("article");row.className="web-review-item";
    const photo=document.createElement("div");photo.className="web-review-photo";
    const fallback=webOrderText(photo,"p",item.photo_url?"Product photo unavailable.":"No product photo saved with this order.","sub");
    fallback.dataset.webPhotoError="";
    const expectedPhoto="/api/web-orders/"+encodeURIComponent(order.source)+"/"+encodeURIComponent(order.key)+"/items/"+index+"/photo";
    if(item.photo_url===expectedPhoto){
      const link=document.createElement("a");link.href=expectedPhoto;link.target="_blank";link.rel="noopener noreferrer";
      link.setAttribute("aria-label","Enlarge "+(item.name||"product")+" photo");
      const image=document.createElement("img");image.alt=item.name||"Purchased product";image.loading="lazy";
      image.dataset.webProductImage="";
      image.onerror=()=>{link.hidden=true;fallback.hidden=false;};
      image.src=expectedPhoto;link.append(image);photo.prepend(link);fallback.hidden=true;
    }
    const detail=document.createElement("div");
    webOrderText(detail,"h4",item.name||"Product name not saved");
    if(item.is_addon===true)webOrderText(detail,"span","Add-on","pill web-review-addon");
    webOrderText(detail,"p","Selected option: "+(item.variant||"No option recorded"),"web-review-text");
    const amounts=document.createElement("dl");amounts.className="web-review-item-amounts";
    const quantity=Number(item.qty??item.quantity);
    const quantityRow=document.createElement("div");
    webOrderText(quantityRow,"dt","Quantity");
    webOrderText(quantityRow,"dd",Number.isFinite(quantity)&&quantity>0?String(quantity):"Not saved");
    amounts.append(quantityRow);
    webOrderAmount(amounts,"Unit price",webOrderUnitCents(item));
    webOrderAmount(amounts,"Line total",item.line_total_cents);
    detail.append(amounts);
    webOrderText(detail,"h5","Recipe");
    webOrderText(detail,"p",item.recipe||"No recipe saved with this order.","web-review-text web-review-recipe");
    row.append(photo,detail);parent.append(row);
  });
}
function webOrderReviewTotals(parent,order){
  const details=order.details||{},totals=details.totals||{};
  const values=[
    ["Merchandise subtotal",totals.subtotal_cents??details.subtotal_cents],
    ["Delivery fee",totals.delivery_cents],
    ...(details.storefront_wire_out ? [["Wire-Out service fee",totals.wire_fee_cents??0]] : []),
    ["Tax",totals.tax_cents],
    ["Card fee",totals.fee_cents],
    ["Order total",totals.amount_cents??(order.source==="card"?order.cents:null)],
  ];
  const section=document.createElement("section");section.className="web-review-totals";
  webOrderText(section,"h3","Saved order amounts");
  const list=document.createElement("dl");
  values.forEach(([label,cents])=>webOrderAmount(list,label,cents));section.append(list);
  webOrderText(section,"p",order.source==="card"?(order.status==="payment_review"?"Quoted card amount: ":"Original card payment: ")+webOrderMoney(order.cents):
    "Unpaid website request; no card payment recorded.","sub");
  if(values.some(([,cents])=>!Number.isSafeInteger(cents)))
    webOrderText(section,"p","Amounts marked “Not saved” were not recorded with this order.","sub");
  parent.append(section);
}
function openWebOrderReview(order,data,card){
  if(webInbox.review?.open)return;
  const details=order.details||{},paid=order.source==="card",decision=order.decision;
  const location=activeStaff.location;
  const dialog=document.createElement("dialog");dialog.className="web-order-review";
  dialog.setAttribute("aria-labelledby","web-review-title");
  const heading=webOrderText(dialog,"h2","Review web order");heading.id="web-review-title";
  heading.tabIndex=-1;heading.setAttribute("autofocus","");
  webOrderText(dialog,"p",(order.sandbox?"SANDBOX · ":"")+order.key.slice(0,12).toUpperCase()+" · "+order.location+" · "+
    ({pending:"Awaiting acceptance",accepted:"Accepted",rejected:"Rejected",refund_review:"Return needs verification",payment_review:"Payment needs verification"}[order.status]||order.status),"sub");
  if(details.demo)webOrderText(dialog,"p","Fictional demo order. No payment was collected.","notice");
  else if(order.status==="pending")webOrderText(dialog,"p","Review the purchased products and original charges before accepting.");
  if(details.storefront_wire_out)webOrderText(dialog,"p","Storefront Wire-Out: accept this paid order, then review the filling florist and send through the wire service. Do not place it on a local delivery route.","notice");
  const parties=document.createElement("div");parties.className="web-review-parties";
  const group=(title,lines)=>{
    const section=document.createElement("section");webOrderText(section,"h3",title);
    lines.filter(Boolean).forEach(value=>webOrderText(section,"p",value,"web-review-text"));parties.append(section);
  };
  group("Order and delivery",[details.order_type||details.fulfillment,details.delivery_date||details.date,
    details.pickup_time||details.time,details.occasion?"Occasion: "+details.occasion:"",order.created?"Received "+order.created:""]);
  group("Sender",[details.sender_name||details.name,details.sender_phone||details.phone,details.sender_email||details.email]);
  group("Recipient",[details.recipient_name||details.recipient,details.recipient_phone,details.shipping_address||details.address]);
  dialog.append(parties);
  if(details.acknowledgments){
    webOrderText(dialog,"h3","Policies accepted · "+details.acknowledgments.accepted_at);
    for(const text of Object.values(details.acknowledgments.policies))webOrderText(dialog,"p",text);
  }
  const products=document.createElement("section");webOrderReviewItems(products,order);dialog.append(products);
  if(details.card_message||details.message){
    webOrderText(dialog,"h3","Card message");webOrderText(dialog,"p",details.card_message||details.message,"web-review-text");
  }
  if(details.delivery_instructions||details.instructions){
    webOrderText(dialog,"h3","Delivery instructions");webOrderText(dialog,"p",details.delivery_instructions||details.instructions,"web-review-text");
  }
  webOrderReviewTotals(dialog,order);
  if(decision)webOrderText(dialog,"p",[decision.reviewer,decision.decided_at,decision.reason,
    order.approver?"Return approved by "+order.approver:"",order.reversal].filter(Boolean).join(" · "),"web-review-text");
  if(order.status==="payment_review")webOrderText(dialog,"p","Check the original payment before accepting or rejecting. Do not charge again.","notice");
  if(paid&&!data.can_refund&&["pending","refund_review"].includes(order.status))
    webOrderText(dialog,"p","An authorized user can approve this return here.","sub");
  const status=webOrderText(dialog,"p","", "web-review-status");status.setAttribute("role","alert");
  const actions=document.createElement("div");actions.className="bar web-review-actions";dialog.append(actions);
  const button=(label,fn,secondary=false)=>{
    const element=webOrderText(actions,"button",label,secondary?"secondary":"");element.type="button";element.onclick=fn;return element;
  };
  button("Back to orders",()=>dialog.close("back"),true);
  const isCurrent=()=>state.tab==="web-orders"&&activeStaff.location===location;
  async function decide(action){
    if(dialog.dataset.busy)return;
    if(!isCurrent()){dialog.close("changed");return;}
    dialog.dataset.busy="1";card.dataset.busy="1";status.textContent="";
    for(const element of actions.children)element.disabled=true;
    const payload={action,reason:""};
    try{
      if(action==="reject"){
        if(paid&&!data.can_refund){
          const answer=await requestWebReturnApproval(order,webOrderMoney(order.cents));
          if(!answer)return;
          Object.assign(payload,answer);
        }else{
          payload.reason=decision?.reason||prompt("Why are you rejecting this order?")?.trim();
          if(!payload.reason)return;
          if(paid&&!order.reversal&&!confirm("Reject this order and return "+webOrderMoney(order.cents)+" to the original card?"))return;
        }
      }
      if(!isCurrent()){dialog.close("changed");return;}
      const result=await jpost("/api/web-orders/"+order.source+"/"+order.key,payload);
      dialog.close("decided");
      if(!isCurrent())return;
      if(action==="check")toast("Payment status — "+result.status);
      if(result.order_id)await openOrder(result.order_id,()=>show("web-orders"),null,{previewTicket:true});
      else await show("web-orders");
    }catch(error){
      toast(error.message,false);
      if(dialog.isConnected)status.textContent=error.message;
      else if(isCurrent())await show("web-orders");
    }finally{
      if(payload.approval)payload.approval.password="";
      delete dialog.dataset.busy;delete card.dataset.busy;
      for(const element of actions.children)element.disabled=false;
      void pollWebOrders().catch(()=>{});
    }
  }
  if(order.status==="payment_review")button("Check original payment",()=>decide("check"));
  if(["pending","refund_review"].includes(order.status))button(order.status==="refund_review"?
    (order.reversal?"Check return":"Retry rejection"):paid?"Reject and return payment":"Reject",()=>decide("reject"),true);
  if(order.status==="pending")button("Accept and open ticket",()=>decide("accept"));
  dialog.addEventListener("cancel",event=>{if(dialog.dataset.busy)event.preventDefault();});
  dialog.addEventListener("close",()=>{
    dialog.remove();
    if(webInbox.review===dialog)webInbox.review=null;
    if((dialog.returnValue==="back"||!dialog.returnValue)&&isCurrent())
      void renderWebOrders().catch(error=>toast(error.message,false));
  },{once:true});
  webInbox.request+=1;webInbox.review=dialog;
  document.body.append(dialog);dialog.showModal();
}
async function renderWebOrders(){
  const request=++webInbox.request,location=activeStaff.location;
  const data=await jget("/api/web-orders");
  if(state.tab!=="web-orders"||activeStaff.location!==location||request!==webInbox.request||webInbox.review?.open)return;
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
  for(const r of rows){
    const d=r.details||{},paid=r.source==="card",decision=r.decision;
    const card=document.createElement("article");card.className="card";
    const line=(tag,value)=>{const el=document.createElement(tag);el.textContent=value;card.append(el);};
    line("h2",(r.sandbox?"SANDBOX · ":"")+r.key.slice(0,12).toUpperCase()+" · "+labels[r.status]);
    if(d.acknowledgments?.policies?.same_day)line("strong","Same-day delivery requested");
    line("p",[r.location,r.created,d.order_type||d.fulfillment,d.delivery_date||d.date,d.pickup_time||d.time].filter(Boolean).join(" · "));
    line("p",[d.sender_name||d.name,d.sender_phone||d.phone,d.sender_email||d.email].filter(Boolean).join(" · "));
    line("p",[d.recipient_name||d.recipient,d.recipient_phone,d.shipping_address||d.address].filter(Boolean).join(" · "));
    for(const i of d.items||[])line("div",[(i.qty??i.quantity??"?")+" × "+(i.name||"Product name not saved"),i.variant,i.is_addon===true?"Add-on":""].filter(Boolean).join(" · "));
    if(d.demo)line("strong","Demo order · Unpaid · "+webOrderMoney(d.totals?.amount_cents));
    else line("strong",paid?"Card · "+webOrderMoney(r.cents):"Unpaid request · Merchandise "+webOrderMoney(d.totals?.subtotal_cents??d.subtotal_cents));
    if(decision)line("p",[decision.reviewer,decision.decided_at,decision.reason,r.approver?"Return approved by "+r.approver:"",r.reversal].filter(Boolean).join(" · "));
    const actions=document.createElement("div");actions.className="bar";card.append(actions);list.append(card);
    const button=(label,fn)=>{const el=document.createElement("button");el.textContent=label;el.onclick=fn;actions.append(el);};
    if(decision?.order_id)button("Open ticket",()=>openOrder(decision.order_id,()=>show("web-orders")));
    if(r.status==="payment_review")line("p","Check the original payment before accepting or rejecting. Do not charge again.");
    button(["accepted","rejected"].includes(r.status)?"View order details":"Review order",()=>openWebOrderReview(r,data,card));
  }
}
