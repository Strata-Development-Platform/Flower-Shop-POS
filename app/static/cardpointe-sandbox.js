(function(root) {
  "use strict";
  function paymentLabel(value) {
    return ({voided:"Voided", refunded:"Refunded",
      partially_refunded:"Partially refunded", approved:"Approved",
      declined:"Declined", review:"Needs review", uncertain:"Needs review"})[value] || value;
  }
  async function bind(panel, api) {
    panel.innerHTML = '<h3>Sandbox payment tools</h3><p role="status">Loading sandbox…</p><div data-content></div>';
    const status = panel.querySelector('[role="status"]'), content = panel.querySelector('[data-content]');
    const endpoint = "/api/settings/cardpointe/sandbox";
    let config;
    async function refresh() {
      config = await api.get(endpoint);
      content.replaceChildren();
      const note = document.createElement("p");
      note.textContent = config.ledger_enabled ? "Test cards only. Test sales are saved in the POS and must be refunded and removed before production." : "Test cards only. No orders or sales ledger entries will be created.";
      content.append(note);
      const reload = document.createElement("button");
      reload.type = "button"; reload.textContent = "Refresh attempts";
      reload.onclick = () => refresh().catch(() => {status.textContent = "Could not refresh sandbox attempts.";});
      content.append(reload);
      if (config.submit_enabled && (!config.ledger_enabled || config.pos_checkout_enabled !== false)) {
        const start = document.createElement("button");
        start.type = "button"; start.textContent = "Open test payment";
        start.onclick = () => openTest(config.site, null, {terminal:config.terminal_enabled ? '/api/orders/cardpointe/uat-terminal' : null});
        content.append(start);
      } else if (config.submit_enabled && config.ledger_enabled && config.pos_checkout_enabled === false) {
        const hint = document.createElement('p');
        hint.textContent = 'Select “Offer CardPointe during POS checkout” to create sandbox test sales. Existing attempts remain available for review and refunds.';
        content.append(hint);
      }
      for (const row of config.attempts) {
        const line = document.createElement("div");
        line.className = "bar";
        const label = document.createElement("span");
        label.textContent = row.id + " · $" + (row.amount_cents/100).toFixed(2) + " · " + (row.recorded_return ? paymentLabel(row.recorded_return) + " (POS record)" : paymentLabel(row.status)) + (row.order_number ? " · Test order " + row.order_number : "");
        const inspect = document.createElement("button");
        inspect.type = "button"; inspect.textContent = "Check gateway";
        inspect.onclick = async () => {
          inspect.disabled = true;
          try {
            const result = await api.post(endpoint + "/" + encodeURIComponent(row.id) + "/inspect", {});
            const verified = ["voided","refunded","partially_refunded"].includes(result.observed_status);
            status.textContent = "Attempt " + row.id + " · Original payment status: " + result.local_status +
              " · Latest inquiry: " + paymentLabel(result.observed_status) + (verified ? " — Verified" : "") + ". " + (result.diagnostic || "") +
              (["review","uncertain"].includes(result.observed_status) ? " Check the transaction history. Do not resubmit." : "") +
              " No records changed.";
          } catch (_) { status.textContent = "Inquiry failed. Do not retry the charge."; }
          finally { inspect.disabled = false; }
        };
        line.append(label, inspect);
        if (Number.isSafeInteger(row.order_id) && row.order_id > 0) {
          const order=document.createElement("a");
          order.href="/pos?register-ticket="+encodeURIComponent(row.order_id);
          order.textContent="Open test order";
          line.append(order);
        }
        if(row.status==="approved" && !row.recorded_return){
          const receipt=document.createElement("button");receipt.type="button";receipt.textContent="Review test receipt data";
          receipt.onclick=async()=>{
            receipt.disabled=true;
            try{
              const result=await api.post(endpoint+"/"+encodeURIComponent(row.id)+"/receipt-preview",{});
              const data=result.preview;
              status.textContent="Sandbox only · $"+(data.amount_cents/100).toFixed(2)+
                " · Retrieval reference "+data.retrieval_reference+
                " · Auth "+(data.authorization_code||"not returned")+
                " · AVS "+(data.avs_code||"not returned")+
                " · CVV result "+(data.cvv_code||"not returned")+
                " · Receipt data "+(data.receipt_data_present?"available":"not returned")+
                " · EMV data "+(data.emv_data_present?"available":"not returned")+
                ". Preview only; not a complete or qualified receipt.";
            }catch(_){status.textContent="Test receipt evidence could not be verified. No payment sent.";}
            finally{receipt.disabled=false;}
          };
          line.append(receipt);
        }
        if (["uncertain","review"].includes(row.status)) {
          const recover=document.createElement("button");
          recover.type="button";recover.textContent="Reconcile";
          recover.onclick=async()=>{
            recover.disabled=true;
            try {
              const result=await api.post(endpoint+"/"+encodeURIComponent(row.id)+"/reconcile",{});
              await refresh();
              status.textContent = (["review","uncertain"].includes(result.status)
                ? "Payment still unconfirmed. Select Check gateway for details. Do not resubmit."
                : "Verified status: " + result.status + ".") + " No payment resent or order saved.";
            } catch(e){status.textContent=e.message;}
            finally {recover.disabled=false;}
          };
          line.append(recover);
        }
        if (row.reversal_status && row.reversal_status !== "verified") {
          const detail=document.createElement("span");
          detail.textContent=" · "+row.reversal_kind+": "+row.reversal_status;
          line.append(detail);
        }
        if (config.submit_enabled && row.status==="approved" && (!row.reversal_status || ["uncertain","review"].includes(row.reversal_status))) {
          const reverse=document.createElement("button");reverse.type="button";
          const retry=Boolean(row.reversal_status);
          reverse.textContent=retry?"Verify reversal":"Reverse full test payment";
          reverse.onclick=async()=>{
            if(!retry && !confirm("Reverse this full sandbox payment? The processor will determine void or refund."))return;
            reverse.disabled=true;
            try {
              const result=await api.post(endpoint+"/"+encodeURIComponent(row.id)+"/reversal/"+(retry?"reconcile":"reverse"),{});
              await refresh();
              status.textContent=result.kind+": "+result.status+". No accounting records changed.";
            }catch(e){status.textContent=e.message;}
            finally{reverse.disabled=false;}
          };
          line.append(reverse);
        }
        content.append(line);
      }
      status.textContent = config.submit_enabled ? "Sandbox submission enabled." : "Sandbox inquiry only.";
    }
    function openTest(site, suppliedOrder, routes = {}) {
      const dialog = document.createElement("dialog");
      dialog.innerHTML = '<h3>CardPointe sandbox payment</h3><p>Use only a synthetic test order and Fiserv test card. This does not save an order.</p><label>Validated test checkout JSON<textarea rows="8" autocomplete="off"></textarea></label><label><input type="checkbox" data-uat-cvv> Include CVV in Fiserv test card entry</label><div class="bar"><button type="button" data-validate>Validate test order</button><button type="button" data-external hidden>Record payment from existing terminal</button><button type="button" data-close>Close</button></div><p role="status"></p><div data-frame></div><button type="button" data-charge disabled>Submit sandbox payment</button>';
      if (api.ledgerEnabled || config?.ledger_enabled) dialog.querySelector('p').textContent = routes.submit?.startsWith('/api/collections/') ? 'Test cards and designated test accounts only. Refund the test payment and remove its test order before production.' : 'Test cards only. A successful payment saves a test order that must be refunded and removed before production.';
      document.body.append(dialog);
      const msg = dialog.querySelector('[role="status"]'), input = dialog.querySelector("textarea"), validate = dialog.querySelector("[data-validate]"), charge = dialog.querySelector("[data-charge]");
      const cvv = dialog.querySelector("[data-uat-cvv]");
      const external = dialog.querySelector("[data-external]");
      let order, token, destroy, outcome, busy = false, submitted = false;
      const terminal=document.createElement('button');terminal.type='button';terminal.textContent='Send test payment to assigned terminal';terminal.disabled=true;terminal.hidden=!routes.terminal;dialog.append(terminal);
      if (suppliedOrder) { input.value = JSON.stringify(suppliedOrder); input.readOnly = true; input.parentElement.hidden = true; }
      external.hidden = !suppliedOrder || !routes.allowExternal;
      if (!external.hidden) {
        validate.textContent = 'Charge with CardPointe (sandbox)';
        const note = document.createElement('p');
        note.textContent = 'CardPointe uses test cards in Sandbox. You can also record a payment already completed on your existing terminal.';
        external.parentElement.before(note);
      }
      external.onclick = () => {
        if (busy || submitted || !routes.allowExternal) return;
        if (root.confirm('Confirm that this payment was successfully completed on your existing terminal for the reviewed amount. This records the payment in the POS and does not send a CardPointe test payment.')) {
          outcome = {external:true};dialog.close();
        }
      };
      function cleanup() { if (destroy) destroy(); token = null; order = null; input.value = ""; dialog.remove(); }
      dialog.addEventListener("close", cleanup, {once:true});
      dialog.addEventListener("cancel", e => { if(busy) e.preventDefault(); });
      dialog.querySelector("[data-close]").onclick = () => { if (!busy) dialog.close(); };
      validate.onclick = async () => {
        if (busy || submitted) return;
        busy = true; validate.disabled = true;
        try {
          order = JSON.parse(input.value);
          if (!order || typeof order !== "object" || Array.isArray(order)) throw new Error();
          // Keep the generated reference visible for recovery if the response is lost.
          order.request_key = order.request_key || crypto.randomUUID();
          input.value = JSON.stringify(order);
          const result = await api.post(routes.preflight || "/api/orders/cardpointe/preflight", order);
          msg.textContent = "Validated $" + (result.amount_cents/100).toFixed(2) + " · " + order.request_key;
          input.readOnly = true;
          terminal.disabled = false;
          cvv.disabled = true;
          destroy = root.POSCardPointeTokenizer.mount(dialog.querySelector("[data-frame]"), site, data => {
            if(!busy && !submitted && !terminal.dataset.used){token = data; charge.disabled = false;}
          }, () => { msg.textContent = "Test card could not be tokenized."; }, {uatCvv:cvv.checked});
        } catch (error) {
          msg.textContent = error?.message || "Could not validate the test checkout or open secure card entry.";
          input.readOnly = Boolean(suppliedOrder); validate.disabled = false; cvv.disabled = false;
        } finally { busy = false; }
      };
      charge.onclick = async () => {
        if (busy || submitted || !token || !order) return;
        busy = true; submitted = true; charge.disabled = true; terminal.disabled = true; external.disabled = true;validate.disabled = true;
        const data = token; token = null;
        if (destroy) {destroy();destroy=null;}
        try {
          const result = await api.post(routes.submit || "/api/orders/cardpointe/uat-submit", {order, token:data.token, expiry:data.expiry});
          outcome = result;
          msg.textContent = result.collection_saved ? 'Sandbox account payment approved and recorded. Refund it and remove the test order before production.' : result.order_saved ? "Sandbox payment approved; test order " + result.order.increment_id + " saved. Refund and remove it before production." : "Sandbox result: " + result.status + " · " + result.id + ". No order saved.";
        } catch (error) {
          const detail = error?.details;
          const id = /^[a-f0-9]{32}$/.test(detail?.attempt_id) ? detail.attempt_id : null;
          const state = {
            review: "The POS could not verify the gateway response.",
            uncertain: "The POS could not confirm the gateway outcome.",
            declined: "The gateway decline was verified.",
            sending: "Payment is still being checked."
          }[detail?.payment_status];
          msg.textContent = (id && typeof state === "string" ? state + " Attempt " + id + "." :
            "No confirmed checkout result" + (Number.isInteger(error?.status) ? " (HTTP " + error.status + ")" : "") + ".") +
            (detail?.order_saved === false ? " No order saved." : "") +
            " Do not resubmit. In Payment processing, select Check gateway under Sandbox payment tools. Checkout reference " + order.request_key;
        } finally {
          data.token = ""; data.expiry = ""; busy = false;
          if (panel.isConnected) refresh().catch(() => {});
        }
      };
      terminal.onclick=async()=>{
        if(busy||submitted||!order||!routes.terminal||terminal.dataset.used)return;
        if(!confirm("Use a Fiserv test card only. Send this sandbox amount to the assigned terminal?"))return;
        busy=true;submitted=true;terminal.dataset.used="1";terminal.disabled=true;charge.disabled=true;validate.disabled=true;external.disabled=true;
        if(destroy){destroy();destroy=null;}token=null;
        msg.textContent="Follow the assigned terminal prompts. Do not close or repeat payment.";
        try{
          const result=await api.post(routes.terminal,order);
          msg.textContent="Terminal sandbox result: "+result.status+" · "+result.id+". No order saved.";
        }catch(_){
          msg.textContent="Terminal outcome unknown. Do not resubmit. Review checkout reference "+order.request_key;
        }finally{busy=false;if(panel.isConnected)refresh().catch(()=>{});}
      };
      dialog.showModal();
      return new Promise(resolve => dialog.addEventListener("close", () => resolve(outcome), {once:true}));
    }
    if (api.checkout) return openTest(api.site, api.checkout, api.routes);
    try { await refresh(); }
    catch (_) { status.textContent = "Sandbox tools unavailable or disabled."; }
  }
  root.POSCardPointeSandbox = Object.freeze({bind, async checkout(order, api, routes) {
    const scope = routes?.submit?.startsWith('/api/collections/') ? '' : routes?.submit?.startsWith('/api/register/') ? 'register' : 'order';
    const config = await api.get("/api/settings/cardpointe/sandbox" + (scope ? '?scope=' + scope : ''));
    if (!config.submit_enabled) throw new Error("Sandbox submission is disabled.");
    const existingAttempt = Array.isArray(config.attempts) && config.attempts.some(attempt=>
      attempt.checkout_key===order.request_key && attempt.status!=='declined');
    const resolved={...routes, allowExternal:Boolean(scope && config.allow_external && !existingAttempt && !routes?.processorOnly), terminal:config.terminal_enabled ? (routes ? routes.terminal : '/api/orders/cardpointe/uat-terminal') : null};
    return bind(document.createElement("section"), {...api, checkout:order, site:config.site, routes:resolved, ledgerEnabled:config.ledger_enabled});
  }});
})(window);
