/* Shared contact and tender rules for intake, collection, proposals and retail. */
"use strict";
const POSCommon = Object.freeze({
  postalAddress({company,street,unit,city,state,postal,zip,country} = {}) {
    const locality = [[city,state].filter(Boolean).join(", "),postal || zip].filter(Boolean).join(" ");
    return [company,street,unit,locality,country].filter(Boolean).join("\n");
  },
  proofLinks(record, href, cssClass = "", labels = {photo:"Photo",signature:"Signature"}) {
    const escape=value=>String(value).replace(/[&<>"']/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
    return ["photo","signature"].filter(kind=>record?.["has_"+kind]).map(kind=>`<a class="${escape(cssClass)}" target="_blank" rel="noopener" href="${escape(href(kind))}">${escape(labels[kind])}</a>`).join(" ");
  },
  cashQuote(total, raw) {
    raw = String(raw ?? "").trim();
    if (total === null || total === undefined || total === "") {
      if (raw) throw new Error("Enter the payment amount before entering cash received.");
      return null;
    }
    const cents = Math.round(Number(total) * 100);
    const received = raw ? Math.round(Number(raw) * 100) : cents;
    if (!Number.isFinite(cents) || cents < 0 || !Number.isFinite(received) || received < cents || received < 0)
      throw new Error("Cash received is less than the payment amount.");
    if (!cents && received) throw new Error("Enter the payment amount before entering cash received.");
    return {received_cents:received,change_cents:received-cents};
  },
  trackEmailBatch(result, key, isOpen, display, request) {
    if (!isOpen()) return;
    display(result);
    if (!result.queued?.length) return;
    setTimeout(async () => {
      if (!isOpen()) return;
      let updated = result;
      try { updated = await request("/api/email/batches/" + encodeURIComponent(key)); }
      catch { /* The server continues draining the queue if this tab loses contact. */ }
      POSCommon.trackEmailBatch(updated, key, isOpen, display, request);
    }, 3000);
  },

  documentEmailHandler(prefix, endpoint, label, request, newKey) {
    const $ = selector => document.querySelector(selector);
    const dialog = $("#" + prefix + "-dialog"), address = $("#" + prefix + "-address"), status = $("#" + prefix + "-status");
    const send = $("#" + prefix + "-send"), close = $("#" + prefix + "-close");
    let revision = 0, sending = false, links;
    let pending;
    function open() {
      status.textContent = "";
      send.disabled = true;
      if (label === "proposal") links = globalThis.POSPaymentRequests?.controls(dialog,status,true,true,() => address.oninput());
      dialog.showModal();
      return prepare(++revision, label === "receipt");
    }
    address.oninput = () => {
      const current = ++revision;
      if (pending) clearTimeout(pending);
      send.disabled = true;
      send.onclick = null;
      status.textContent = "Checking recipient…";
      pending = setTimeout(() => prepare(current), 300);
    };
    async function prepare(current, useBuyer = false) {
      if (!dialog.open || current !== revision) return;
      send.disabled = true;
      if (!useBuyer && !address.validity.valid) {status.textContent = "Enter a valid recipient email address."; return;}
      const scope = useBuyer ? {} : {recipient_email: address.value.trim()};
      status.textContent = `Preparing ${label}…`;
      try {
        if (links) Object.assign(scope, links.read());
        const result = await request(`${endpoint}/preview`, scope);
        if (!dialog.open || current !== revision) return;
        const row = result.rows[0];
        if (useBuyer) address.value = row?.email || "";
        if (!row || row.reason) {status.textContent = row?.reason || "Cannot prepare this email."; return;}
        status.textContent = `Ready to send the ${label} to ${row.email}.`;
        if (row.payment_summary) status.textContent += " " + row.payment_summary;
        if (row.previous_receipt) {
          const previous = row.previous_receipt.state;
          const warning = previous === "sent" ? "A receipt was already sent." :
            previous === "uncertain" ? "An earlier delivery is unconfirmed." : "A receipt is already queued.";
          status.textContent = warning + " Only send another copy if requested.";
          send.textContent = "Send another copy";
        } else {
          send.textContent = `Send ${label}`;
        }
        const request_key = newKey();
        send.disabled = false;
        send.onclick = async () => {
          if (sending || current !== revision || !dialog.open) return;
          sending = true;
          if (links) links.panel.disabled = true;
          address.disabled = send.disabled = close.disabled = true;
          status.textContent = `Sending ${label}…`;
          try {
            const outcome = await request(`${endpoint}/send`, {...scope, digest: result.digest, request_key});
            POSCommon.trackEmailBatch(outcome, request_key, () => dialog.open && current === revision, result => {
              status.textContent = result.queued?.length
                ? "Email queued. The POS will send it automatically. " + (result.issue || "")
                : result.sent.length ? `${label[0].toUpperCase() + label.slice(1)} accepted by the email server.`
                : result.issue || (result.uncertain.length ? "The email server did not confirm delivery. Check before retrying." : `The ${label} was not sent.`);
            }, request);
            send.disabled = true; close.textContent = "Done";
          } catch (error) {
            if (error.status === 409 && label === "receipt") {
              status.textContent = "Receipt details changed. Close and reopen the receipt to review it before sending.";
              close.textContent = "Close";
              return;
            }
            status.textContent = error.message + " You can retry this same request.";
            if (links) links.panel.disabled = false;
            send.textContent = "Retry email"; send.disabled = false;
          } finally {sending = false; close.disabled = false;}
        };
      } catch (error) {if (dialog.open && current === revision) status.textContent = error.message;}
    }
    close.onclick = () => dialog.close();
    dialog.addEventListener("cancel", event => {if (sending) event.preventDefault();});
    dialog.addEventListener("close", () => {revision++; if (pending) clearTimeout(pending); address.disabled = false; send.disabled = true; send.textContent = `Send ${label}`; close.textContent = "Cancel";});
    return open;
  },
  openReceiptEmail(eid, request, paymentId = null) {
    if (document.getElementById("receipt-email-dialog")) return;
    const dialog = document.createElement("dialog");
    dialog.id = "receipt-email-dialog";
    dialog.setAttribute("aria-labelledby", "receipt-email-title");
    dialog.innerHTML = `<h2 id="receipt-email-title">Email receipt</h2>
      <p>Confirm the customer’s email address for this order. The PDF receipt shows payments and any balance due.</p>
      <label class="proposal-field">Customer email
        <input id="receipt-email-address" type="email" maxlength="254" autocomplete="off" required autofocus>
      </label>
      <p><a id="receipt-email-preview" target="_blank" rel="noopener">Preview receipt</a></p>
      <p id="receipt-email-status" role="status"></p>
      <div class="bar">
        <button type="button" id="receipt-email-send" disabled>Send receipt</button>
        <button type="button" id="receipt-email-close" class="secondary">Cancel</button>
      </div>`;
    dialog.querySelector("#receipt-email-preview").href = `/print/${eid}/receipt`+(paymentId?"?payment="+paymentId:"");
    if(paymentId){
      dialog.querySelector("p").textContent="Enter this contributor’s email. The PDF includes only the selected payment.";
      const send=request;
      request=(url,body)=>send(url,body?{...body,payment_id:paymentId}:body);
    }
    document.body.append(dialog);
    dialog.addEventListener("close", () => dialog.remove(), {once: true});
    const key = () => Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("");
    const open = POSCommon.documentEmailHandler("receipt-email", `/api/order/${eid}/email-receipt`, "receipt", request, key);
    return open();
  },
});
