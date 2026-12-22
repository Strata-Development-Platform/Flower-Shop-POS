/* Optional payment requests share the existing document preview and email confirmation. */
globalThis.POSPaymentRequests = (() => {
  "use strict";
  const endpoint = "/api/payment-requests",
    pretty = (c) => money(c / 100);
  let config, latest, timer;
  async function sync() {
    const button = document.getElementById("payment-requests");
    if (!button) return;
    try {
      config = await jget(endpoint + "?summary=true");
      button.hidden = !config.admin && !config.active;
      button.onclick = dashboard;
      if (latest !== undefined && config.latest && latest !== config.latest) {
        button.textContent = "Payment requests • New";
        toast("Online payment received. Open Payment requests for details.");
      }
      latest = config.latest;
    } catch {
      config = null;
    }
  }
  async function start() {
    if (!activeStaff?.admin && !activeStaff?.company_reports && !(permissions("events") && permissions("sell")))
      return;
    await sync();
    if (!timer && config)
      timer = setInterval(() => {
        if (!document.hidden) sync();
      }, 60000);
  }
  function controls(dialog, before, proposal, single, change) {
    dialog.querySelector(".request-controls")?.remove();
    if (!config?.active || !(proposal ? config.events : config.accounts)) return;
    const panel = document.createElement("fieldset");
    panel.className = "request-controls";
    panel.innerHTML = `<label class="choice"><input type="checkbox" data-link> Include an online payment link</label>
 <div data-fields hidden>
 ${
   proposal
     ? `<label>Request<select data-kind>
 <option value="payment">Remaining balance</option>
 <option value="deposit">Deposit</option><option value="retainer">Retainer</option>
 <option value="custom">Custom amount</option><option value="schedule">Installment schedule</option>
 </select></label>`
     : ""
 }
 <div data-plan hidden><p>Send the schedule now and a payment email on each date. No automatic charges.</p>
 <div data-installments></div><button type="button" class="secondary" data-add>Add installment</button></div>
 <label data-amount-wrap>Amount in dollars ${proposal ? "" : "(leave blank for the payable balance)"}<input data-amount type="number" min="0.01" step="0.01"></label>
 <label class="choice"><input type="checkbox" data-partial> Allow partial payments</label>
 <label class="choice"><input type="checkbox" data-waive> Waive the card fee for this request</label>
 <label class="choice"><input type="checkbox" data-private> Payment only, without the document or invoice details</label>
 <label class="choice"><input type="checkbox" data-accept> Require electronic acceptance and confirm this event when paid</label>
 <small>Links expire after ${config.days} days. Only send documents to authorized recipients.</small>
 </div>`;
    before.before(panel);
    const find = (s) => panel.querySelector("[data-" + s + "]"),
      checked = (s) => find(s).checked;
    const kind = () => find("kind")?.value || "payment";
    const note = dialog.querySelector("[data-pdf-note]");
    if (note && !note.dataset.initial) note.dataset.initial = note.textContent;
    const original = note?.dataset.initial;
    const invoiceOption = dialog.querySelector('[id$="-invoice-option"]');
    const add = () => {
      const row = document.createElement("div");
      row.className = "request-date";
      row.innerHTML = `<label>Send on<input type="date" min="${config.today}"></label>
     <label>Amount ($)<input type="number" min="0.01" step="0.01"></label>
     <button type="button" aria-label="Remove installment" class="secondary">Remove</button>`;
      row.querySelector("button").onclick = () => {
        row.remove();
        change();
      };
      find("installments").append(row);
    };
    find("add").onclick = () => {
      add();
      change();
    };
    function show() {
      const deposit = ["deposit", "retainer"].includes(kind()),
        plan = kind() === "schedule";
      const minimal = checked("link") && checked("private");
      find("fields").hidden = !checked("link");
      find("plan").hidden = !plan;
      if (plan && !find("installments").children.length) {
        add();
        add();
      }
      find("amount-wrap").hidden = proposal ? kind() !== "custom" : !single;
      find("accept").parentElement.hidden = !deposit || minimal;
      find("partial").parentElement.hidden = deposit || plan;
      if (note)
        note.textContent = minimal ? "Only a payment link will be sent. No document will be attached." : original;
      if (invoiceOption) {
        invoiceOption.hidden = minimal;
        if (minimal) invoiceOption.querySelector("input").checked = false;
      }
    }
    find("partial").checked = proposal ? false : config.partial;
    find("link").checked = !proposal && config.statements;
    panel.oninput = (e) => {
      if (e.target === find("kind")) find("accept").checked = ["deposit", "retainer"].includes(kind());
      show();
      change();
    };
    show();
    return {
      panel,
      read() {
        if (!checked("link")) return {};
        const opt = {
          kind: ["retainer", "deposit"].includes(kind()) ? kind() : "payment",
          partial: !find("partial").parentElement.hidden && checked("partial"),
          waive: checked("waive"),
          private: checked("private"),
          accept: !find("accept").parentElement.hidden && checked("accept")
        };
        function cents(el) {
          if (!el.value || !el.validity.valid) throw new Error("Enter each amount in dollars and cents.");
          return Math.round(Number(el.value) * 100);
        }
        if (kind() === "schedule") {
          opt.schedule = Array.from(find("installments").children, (row) => ({
            date: row.querySelector("[type=date]").value,
            cents: cents(row.querySelector("[type=number]"))
          }));
          if (!opt.schedule.length || opt.schedule.some((x) => !x.date))
            throw new Error("Enter a date and amount for each installment.");
        } else if (!find("amount-wrap").hidden && (proposal || find("amount").value))
          opt.cents = cents(find("amount"));
        return { payment_request: opt };
      }
    };
  }
  async function dashboard() {
    const dialog = document.createElement("dialog");
    dialog.className = "request-panel";
    document.body.append(dialog);
    dialog.onclose = () => dialog.remove();
    dialog.showModal();
    document.getElementById("payment-requests").textContent = "Payment requests";
    let busy = false;
    async function render() {
      const data = await jget(endpoint);
      dialog.innerHTML = `<div class="bar"><h2>Payment requests</h2><button data-done class="secondary">Close</button></div>
 <p>Send a request from Email statement or Email proposal.</p>
 ${
   data.admin
     ? `<details ${data.active ? "" : "open"}><summary>Online payment settings</summary>
 <form>
 <p>${data.eligible ? "Use the shop’s public HTTPS address below." : "Activate production CardPointe website payments and use HTTPS to enable links."}</p>
 <label class="choice"><input type="checkbox" name="enabled" ${data.enabled ? "checked" : ""}> Enable payment links at ${esc(location.origin)}</label>
 <label>Days until expiration <input type="number" name="days" min="1" max="365" value="${data.days}" required></label>
 <label class="choice"><input type="checkbox" name="statements" ${data.statements ? "checked" : ""}> Include links on statements by default</label>
 <label class="choice"><input type="checkbox" name="partial" ${data.partial ? "checked" : ""}> Allow partial account payments by default</label>
 <button>Save settings</button></form></details>`
     : ""
 }
 <p role="status"></p><label>Find a request <input type="search" placeholder="Customer email, proposal or status"></label>
 <div data-results></div>`;
      const notice = dialog.querySelector("[role=status]");
      dialog.querySelector("[data-done]").onclick = () => dialog.close();
      async function run(body) {
        if (busy) return;
        busy = true;
        dialog.inert = true;
        try {
          const response = await jpost(endpoint, body);
          if (response.url) {
            await navigator.clipboard.writeText(response.url);
            notice.textContent = "Link copied. Share only with the intended recipient.";
            toast("Payment link copied.");
            return;
          }
          await sync();
          await render();
          dialog.querySelector("[role=status]").textContent = response.status
            ? "Payment status · " + response.status
            : body.action === "resend"
              ? "Request updated. Check delivery status."
              : "Changes saved.";
        } catch (e) {
          notice.textContent = e.message;
          toast(e.message, false);
        } finally {
          busy = false;
          dialog.inert = false;
        }
      }
      const form = dialog.querySelector("form");
      if (form)
        form.onsubmit = (e) => {
          e.preventDefault();
          const f = form.elements;
          run({
            action: "settings",
            origin: location.origin,
            enabled: f.enabled.checked,
            partial: f.partial.checked,
            statements: f.statements.checked,
            days: Number(f.days.value)
          });
        };
      const box = dialog.querySelector("[data-results]");
      function rows() {
        const term = dialog.querySelector("[type=search]").value.toLowerCase();
        box.replaceChildren();
        for (const r of data.items) {
          if (![r.recipient, r.label, r.state, r.target].join(" ").toLowerCase().includes(term)) continue;
          const article = document.createElement("article");
          article.innerHTML = `<div class="bar"><strong>${esc(r.label)}</strong><span>${esc(r.state)}</span></div>
     <div>${esc(r.recipient)} · ${esc(r.due)}</div>
     <div>${pretty(r.paid)} received of ${pretty(r.cap)} requested${r.waived ? " · fee waived" : ""}${r.private ? " · payment only" : ""}</div>
     <small>Expires ${esc(r.expires)}${r.mail ? " · Email " + esc(r.mail) : ""}</small>
     ${r.issue ? `<p>${esc(r.issue)}</p>` : ""}
     ${r.payments
       .map(
         (
           p
         ) => `<p>${esc(new Date(p.posted).toLocaleString())} · ${pretty(p.amount + p.fee + p.tax)} charged · ${esc(p.ledger_key)}
     ${p.signer ? "<br>Accepted by " + esc(p.signer) + " · " + esc(new Date(p.agreed_at).toLocaleString()) : ""}</p>`
       )
       .join("")}
     <div class="bar" data-actions></div>`;
          const buttons = article.querySelector("[data-actions]");
          function button(title, action, question) {
            const b = document.createElement("button");
            b.className = "secondary";
            b.textContent = title;
            b.onclick = () => {
              if (!question || confirm(question)) run({ id: r.id, action });
            };
            buttons.append(b);
          }
          if (r.pending && data.admin) button("Verify with processor", "verify");
          if (!r.pending && !["settled", "cancelled", "paid"].includes(r.state)) {
            if (data.active && !["expired", "scheduled"].includes(r.state)) {
              if (r.state !== "review") button("Copy link", "copy");
              button("Resend email", "resend", "Send another payment request to " + r.recipient + "?");
            }
            const date = document.createElement("input");
            date.type = "date";
            date.value = r.expires;
            date.setAttribute("aria-label", "Expiration date");
            const save = document.createElement("button");
            save.className = "secondary";
            save.textContent = "Change expiry";
            save.onclick = () => run({ action: "expires", id: r.id, date: date.value });
            buttons.append(date, save);
            button("Cancel request", "cancel", "Disable this request and its payment link?");
          }
          box.append(article);
        }
        if (!box.childElementCount) box.textContent = "No matching requests.";
      }
      dialog.querySelector("[type=search]").oninput = rows;
      rows();
    }
    try {
      await render();
    } catch (e) {
      dialog.close();
      toast(e.message, false);
    }
  }
  return { start, controls };
})();
