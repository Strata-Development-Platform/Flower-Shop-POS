/* One reviewed payment at a time. The original sale is never submitted again. */
(function (root) {
  "use strict";
  const money = (c) => (c / 100).toLocaleString("en-US", { style: "currency", currency: "USD" });
  const cents = (s) => Math.round(Number(s) * 100);
  const key = () =>
    Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) => n.toString(16).padStart(2, "0")).join("");
  const share = (balance, people) => Math.ceil(balance / people);
  function allocate(rows, amount) {
    const applied = [];
    for (const row of rows) {
      const part = Math.min(amount, row.cents);
      if (part > 0) applied.push({ entity_id: row.entity_id, cents: part });
      amount -= part;
    }
    if (amount) throw new Error("Review the remaining invoice balances.");
    return applied;
  }

  async function charge(api, body, mode, endpoint) {
    if (mode === "clover") {
      const path = "/api/terminal-print/register/clover/sale";
      const until = Date.now() + 180000;
      let r = await api.post(path, body);
      while (r.waiting_for_usb && Date.now() < until) {
        await new Promise((resolve) => setTimeout(resolve, 2500));
        r = await api.post(path, body);
      }
      if (r.waiting_for_usb)
        throw Object.assign(new Error("Check the Mini and retry the same payment."), { uncertain: true });
      return r;
    }
    const path = endpoint + "/cardpointe";
    if (mode === "sandbox") {
      const response = await root.POSCardPointeSandbox.checkout(body, api, {
        preflight: path + "/preflight",
        submit: path + "/uat-submit",
        processorOnly: true
      });
      return response?.order || response?.collection || null;
    }
    const response = await root.POSCardPointeProduction.checkout(body, api, {
      preflight: path + "/production/preflight",
      submit: path + "/production/submit",
      processorOnly: true
    });
    if (response.cancelled) return null;
    if (!response.result) throw new Error("Check the card processor settings before continuing.");
    return response.result;
  }

  async function order(eid, api, context) {
    eid = Number(eid);
    if (!Number.isSafeInteger(eid) || eid <= 0) throw new Error("Choose a saved order.");
    const endpoint = `/api/orders/${eid}/split-quote`;
    const load = () => api.post(endpoint, {});
    let initial = await load();
    const settings = context || (await api.get("/api/register/context"));
    if (initial.pending) {
      let saved = settings.clover_pending,
        provider = "clover";
      if (initial.recovery_key) {
        const draft = await api.get(
          "/api/cardpointe/production/recovery/" + encodeURIComponent(initial.recovery_key) + "/draft"
        );
        saved = draft.kind === "order" && draft.body?.request_key === initial.recovery_key ? draft.body : null;
        provider = "production";
      }
      if (saved?.split_order_id !== eid || !saved.request_key?.startsWith("sp" + eid + "_"))
        throw new Error("Resolve the pending card payment on the original register with the original cashier.");
      if (
        !root.confirm(
          "Recover the pending " +
            money(cents(saved.expected_payment_total)) +
            " card payment on order #" +
            initial.increment_id +
            "? Use the original payment reference only."
        )
      )
        throw new Error("Pending payment preserved. Recover it before collecting another payment.");
      const recovered = await charge(api, saved, provider, "/api/orders");
      if (!recovered?.ok || recovered.entity_id !== eid)
        throw new Error("Check the original payment before continuing.");
      initial = await load();
      if (initial.pending) throw new Error("A card payment still needs review.");
    }
    const mode = initial.paper
      ? ""
      : initial.test_ticket
        ? settings.cardpointe_mode === "sandbox"
          ? "sandbox"
          : ""
        : settings.clover_terminal
          ? "clover"
          : settings.cardpointe_mode === "sandbox"
            ? ""
            : settings.cardpointe_mode;
    const external =
      initial.paper ||
      (!initial.test_ticket && !settings.clover_required && settings.cardpointe_allow_external !== false);
    return open({
      title: "Order #" + initial.increment_id,
      initial,
      mode,
      external,
      eid,
      api,
      waiver: !initial.paper,
      paper: initial.paper,
      async review(input, state) {
        const body = { items: [], split_order_id: eid, request_key: "sp" + eid + "_" + key(), ...input };
        const q = await api.post(endpoint, body);
        if (q.paid !== state.paid || q.total !== state.total)
          throw new Error("Balance changed. Close and reopen this order.");
        Object.assign(body, {
          split_total: q.total,
          split_paid: q.paid,
          split_fee: q.fee,
          split_fee_tax: q.fee_tax,
          expected_payment_total: (q.charge / 100).toFixed(2)
        });
        return { ...q, body };
      },
      async commit(q, channel) {
        const body = q.body;
        let result;
        if (channel === "clover") body.method = "credit_card";
        if (channel) result = await charge(api, body, channel, "/api/orders");
        else result = await api.post("/api/orders", body);
        if (!result) return null;
        if (!result.ok || result.entity_id !== eid || result.remaining == null)
          throw Object.assign(new Error("Check the saved payment in Orders."), { uncertain: true });
        if (result.billed) return { ...q, billed: true, due: 0, house: false };
        return load().catch(() => {
          throw Object.assign(new Error("Payment saved. Reopen the order to refresh its balance."), {
            uncertain: true
          });
        });
      }
    });
  }

  async function account(api, customer, rows, name) {
    const endpoint = "/api/collections/accounts/" + encodeURIComponent(customer);
    const invoices = rows.map((row) => ({ ...row })),
      group = key();
    const due = invoices.reduce((sum, r) => sum + r.cents, 0);
    const sandbox = await api.get("/api/settings/cardpointe/sandbox").catch(() => null);
    const config = sandbox?.account_enabled
      ? {}
      : await api.get("/api/cardpointe/production/context?scope=collection").catch(() => null);
    const mode = sandbox?.account_enabled ? "sandbox" : config?.enabled ? "production" : "";
    return open({
      title: name,
      mode,
      waiver: true,
      external: !mode || !!config?.allow_external,
      print: (id) => api.post("/api/collections/receipt/" + id, {}),
      initial: { total: due, paid: 0, due, payments: [] },
      async review(input, state) {
        const body = {
          ...input.payment,
          check_number: input.check_number,
          cash_received: input.cash_received,
          invoice_allocations: allocate(invoices, cents(input.payment.amount)),
          payer: input.payer,
          waive_credit_card_fee: input.waive_credit_card_fee,
          request_key: groupKey(group, cents(input.payment.amount) === state.due)
        };
        const q = await api.post(endpoint + "/quote", body);
        if (q.store_credit_cents || q.applied_cents !== cents(body.amount))
          throw new Error("Review the account balance.");
        body.quote_hash = q.quote_hash;
        return {
          body,
          fee: q.fee_cents,
          fee_tax: q.fee_tax_cents,
          charge: q.total_cents,
          applied: q.applied_cents,
          detail: q.allocations.map((r) => "#" + r.increment_id + " " + money(r.cents)).join(" · ")
        };
      },
      async commit(q, channel) {
        const result = channel ? await charge(api, q.body, channel, endpoint) : await api.post(endpoint, q.body);
        if (!result) return null;
        if (
          !result.ok ||
          result.applied_cents !== q.applied ||
          result.total_cents !== q.charge ||
          result.allocations.length !== q.body.invoice_allocations.length ||
          result.allocations.some(
            (paid) =>
              !q.body.invoice_allocations.some(
                (item) => item.entity_id === paid.entity_id && item.cents === paid.cents
              )
          )
        )
          throw Object.assign(new Error("Check the account payment before continuing."), { uncertain: true });
        for (const paid of q.body.invoice_allocations)
          invoices.find((r) => r.entity_id === paid.entity_id).cents -= paid.cents;
        return { id: result.collection_id };
      }
    });
  }

  // A unique request per contribution, with one receipt group for this window.
  const groupKey = (id, last) => "sg_" + id + "_" + (last ? "end" : "add") + "_" + key();

  function proposal(api, pid, due, fields) {
    const group = key();
    return open({
      title: "Proposal #" + pid,
      external: true,
      paper: true,
      initial: { total: due, paid: 0, due, payments: [] },
      async review(input, state) {
        const applied = cents(input.payment.amount);
        return {
          charge: applied,
          applied,
          body: {
            ...fields,
            ...input.payment,
            check_number: input.check_number,
            cash_received: input.cash_received,
            request_id: groupKey(group, applied === state.due),
            split_due: state.due,
            notes: [fields.notes, input.payer].filter(Boolean).join(" · ")
          }
        };
      },
      async commit(q) {
        const result = await api.post("/api/proposal/" + pid + "/payments", q.body);
        if (!result.ok) throw new Error("Check the proposal payment.");
        return { id: result.id };
      }
    });
  }

  function open(options) {
    const { title, mode, external, eid, api } = options;
    let state = options.initial,
      people = 1,
      busy = false,
      reviewed = null,
      uncertain = false;
    if (!Number.isSafeInteger(state.due) || state.due < 0) throw new Error("Review the amount due first.");
    const dialog = document.createElement("dialog");
    dialog.className = "split-dialog";
    dialog.setAttribute("aria-label", "Split payment");
    dialog.innerHTML = `<div class="split-inner">
      <header><div>Split Payment</div><strong data-title></strong></header>
      <div class="split-totals"><div>Total<strong data-total></strong></div><div>Received<strong data-paid></strong></div>
        <div>Remaining<strong data-due></strong></div></div>
      <section data-history aria-label="Received payments"></section>
      <form autocomplete="off">
        <fieldset>
          <div data-methods></div>
          <div class="split-fields">
            <label>Amount to apply<input name="amount" inputmode="decimal" type="number" step=".01" min=".01" required></label>
            <button type="button" class="secondary" data-balance>Use remaining</button>
            <label>Number of shares<input name="people" type="number" value="2" min="2" step="1" inputmode="numeric"></label>
            <button type="button" class="secondary" data-even>Split evenly</button>
          </div>
          <div class="split-fields">
            <label>Cash received<input name="cash" type="number" step=".01" min="0" placeholder="Exact cash" inputmode="decimal"></label>
            <label>Check number<input name="check" type="text" maxlength="40"></label>
            <label>Payer name (optional)<input name="payer" maxlength="100"></label>
            <label class="split-waiver"><input name="waive" type="checkbox"> Waive card fee</label>
          </div>
          <p data-info></p>
        </fieldset>
        <div data-review hidden></div>
        <div class="split-actions"><button type="button" class="secondary" data-back hidden>Edit</button>
          <button type="submit" class="primary" data-go>Review payment</button></div>
      </form>
      <p role="status" aria-live="polite"></p>
      <footer><button type="button" class="secondary" data-close>Save &amp; finish later</button></footer>
    </div>`;
    document.body.append(dialog);
    const find = (s) => dialog.querySelector(s),
      form = find("form"),
      f = form.elements;
    const close = find("[data-close]"),
      go = find("[data-go]"),
      back = find("[data-back]"),
      review = find("[data-review]");
    const status = find("[role=status]");
    find("[data-title]").textContent = title;
    function button(parent, text, action) {
      const el = document.createElement("button");
      el.type = "button";
      el.className = "secondary";
      el.textContent = text;
      el.onclick = action;
      parent.append(el);
      return el;
    }
    function receipt(parent, id) {
      if (!eid) {
        if (options.print)
          button(parent, "Print", async () => {
            try {
              await options.print(id);
              status.textContent = "Payment receipt sent to printer.";
            } catch (error) {
              status.textContent = error.message;
            }
          });
        return;
      }
      const link = document.createElement("a");
      link.href = `/print/${eid}/receipt` + (id ? "?payment=" + id : "");
      link.target = "_blank";
      link.rel = "noopener";
      link.textContent = id ? "Print" : "Print all";
      parent.append(link);
      button(parent, id ? "Email" : "Email all", () => POSCommon.openReceiptEmail(eid, api.post, id));
    }
    if (eid) receipt(find("footer"));
    const choices = [
      ["cash", "Cash"],
      ["check", "Check"]
    ];
    if (mode)
      choices.push([
        mode,
        mode === "clover" ? "Credit · Clover" : mode === "sandbox" ? "Credit · Test" : "Credit · CardPointe"
      ]);
    if (external) choices.push(["external", "Credit · External"]);
    if (eid) choices.push(["house_account", "House Account"]);
    let choice = "cash";
    const buttons = choices.map(([id, label]) =>
      button(find("[data-methods]"), label, () => {
        choice = id;
        status.textContent = "";
        select();
      })
    );
    function select() {
      const house = choice === "house_account";
      buttons.forEach((b, i) => {
        b.hidden = choices[i][0] === "house_account" && !state.house;
        b.setAttribute("aria-pressed", String(choices[i][0] === choice));
      });
      f.cash.parentElement.hidden = choice !== "cash";
      f.check.parentElement.hidden = choice !== "check";
      f.check.required = choice === "check";
      f.cash.disabled = choice !== "cash";
      f.payer.parentElement.hidden = house;
      f.waive.parentElement.hidden =
        !options.waiver || !["production", "sandbox", "external", "clover"].includes(choice);
      f.waive.checked = false;
      f.amount.readOnly = house;
      find("[data-even]").disabled = find("[data-balance]").disabled = house;
      f.people.disabled = house;
      if (house) f.amount.value = (state.due / 100).toFixed(2);
      info();
    }
    function info() {
      const part = cents(f.amount.value);
      let msg =
        choice === "external"
          ? "Records a payment already approved on an external terminal."
          : choice === "house_account"
            ? "Bill the entire remainder to the order’s customer."
            : "";
      if (choice === "cash" && f.cash.value) msg = "Change " + money(Math.max(0, cents(f.cash.value) - part));
      if (people > 1) msg += (msg ? " · " : "") + people + " shares left";
      find("[data-info]").textContent = msg;
    }
    function draw() {
      for (const field of ["total", "paid", "due"]) find("[data-" + field + "]").textContent = money(state[field]);
      const history = find("[data-history]");
      history.replaceChildren();
      for (const p of state.payments) {
        const row = document.createElement("div"),
          label = document.createElement("span");
        const amount = document.createElement("strong");
        amount.textContent = money(p.cents);
        label.textContent = [p.label, p.payer].filter(Boolean).join(" · ");
        row.append(label, amount);
        receipt(row, p.id);
        history.append(row);
      }
      history.hidden = !state.payments.length;
      history.scrollTop = history.scrollHeight;
      form.hidden = !state.due;
      if (!state.due) close.textContent = "Done";
      f.amount.max = (state.due / 100).toFixed(2);
      f.amount.value = (share(state.due, people) / 100).toFixed(2);
      f.cash.value = f.check.value = f.payer.value = "";
      f.people.value = people > 1 ? people : 2;
      select();
    }
    find("[data-even]").onclick = () => {
      const n = Number(f.people.value);
      if (!Number.isSafeInteger(n) || n < 2 || n > state.due) {
        status.textContent = "Allow at least one cent per person.";
        return;
      }
      people = n;
      f.amount.value = (share(state.due, n) / 100).toFixed(2);
      info();
    };
    find("[data-balance]").onclick = () => {
      people = 1;
      f.amount.value = f.amount.max;
      info();
    };
    f.cash.oninput = f.amount.oninput = info;
    function edit() {
      reviewed = null;
      uncertain = false;
      review.hidden = back.hidden = true;
      find("fieldset").disabled = false;
      go.textContent = "Review payment";
    }
    back.onclick = edit;
    form.onsubmit = async (event) => {
      event.preventDefault();
      if (busy || !state.due) return;
      busy = go.disabled = close.disabled = back.disabled = true;
      const channel = ["clover", "production", "sandbox"].includes(choice) ? choice : "";
      const method = channel || choice === "external" ? "credit_card" : choice;
      const part = cents(f.amount.value);
      const label = choices.find((c) => c[0] === choice)[1];
      const change = choice === "cash" && f.cash.value ? cents(f.cash.value) - part : 0;
      try {
        status.textContent = "";
        if (!reviewed) {
          if (!Number.isSafeInteger(part) || part <= 0 || part > state.due)
            throw new Error("Check the amount to apply.");
          if (change < 0) throw new Error("Cash received is less than the amount applied.");
          if (choice === "check" && !f.check.value.trim()) throw new Error("Enter a check number.");
          const input = { payment: { method, amount: (part / 100).toFixed(2) }, payer: f.payer.value.trim() };
          if (choice === "cash") input.cash_received = f.cash.value || input.payment.amount;
          if (choice === "check") input.check_number = f.check.value.trim();
          if (method === "credit_card" && f.waive.checked) input.waive_credit_card_fee = true;
          find("fieldset").disabled = true;
          reviewed = await options.review(input, state);
          const q = reviewed;
          if (choice === "external") q.body.external_card_confirmed = true;
          if (channel === "clover") q.body.expected_total = q.body.expected_payment_total;
          review.textContent = [
            label + (input.check_number ? " #" + input.check_number : "") + " · " + money(q.applied),
            q.detail,
            q.fee ? "Card fee " + money(q.fee) + " · Fee tax " + money(q.fee_tax) : "",
            change ? "Change " + money(change) : "",
            "Remaining after payment " + money(state.due - part)
          ]
            .filter(Boolean)
            .join("\n");
          review.hidden = back.hidden = false;
          go.textContent =
            (channel
              ? "Charge "
              : choice === "external"
                ? "Confirm external approval "
                : choice === "house_account"
                  ? "Bill account "
                  : "Record ") + money(q.charge);
          return;
        }
        status.textContent = channel ? "Waiting for card approval…" : "Recording payment…";
        const result = await options.commit(reviewed, channel);
        if (!result) {
          edit();
          status.textContent = "Cancelled. Previous payments are saved.";
          return;
        }
        if (eid) state = result;
        else
          state = {
            ...state,
            paid: state.paid + reviewed.charge,
            total: state.total + reviewed.charge - part,
            due: state.due - part,
            payments: [
              ...state.payments,
              {
                label: label + (choice === "check" ? " #" + f.check.value : ""),
                payer: f.payer.value,
                cents: reviewed.charge,
                id: result.id
              }
            ]
          };
        people = Math.max(1, people - 1);
        edit();
        choice = "cash";
        draw();
        status.textContent =
          (state.billed ? "Balance billed to house account." : state.due ? "Payment saved." : "Paid in full.") +
          (change ? " Change " + money(change) : "");
      } catch (error) {
        if (
          reviewed &&
          !error.declined &&
          (error.uncertain || error instanceof TypeError || error.status >= 500 || error.status === 200)
        ) {
          uncertain = true;
          back.hidden = true;
          go.textContent = "Retry same payment";
          status.textContent =
            "Outcome unconfirmed. Check this same payment before collecting more. " + error.message;
        } else {
          edit();
          status.textContent = error.message;
        }
      } finally {
        busy = close.disabled = go.disabled = back.disabled = false;
      }
    };
    return new Promise((resolve) => {
      dialog.oncancel = (e) => {
        if (busy) e.preventDefault();
      };
      dialog.onclose = () => {
        dialog.remove();
        resolve({ ...state, uncertain });
      };
      close.onclick = () => dialog.close();
      draw();
      dialog.showModal();
    });
  }
  root.SplitPayments = { order, account, proposal, share, allocate };
})(typeof window === "undefined" ? globalThis : window);
