"use strict";

const terminalPrint = (() => {
  const root = "/api/terminal-print";
  const profiles = "/api/settings/terminal-printers";
  const labels = {
    receipt: "Receipt", ticket: "Legal order ticket", invoice: "Invoice",
    workorder: "Work order", statement: "Account statement", report: "Report",
    proposal: "Proposal"
  };
  let current = {mode: "standard"};
  let pendingStatus;
  let dispatching = false;
  let ticketPrintChannel;
  const printerOptions = new WeakMap();
  const delay = ms => new Promise(resolve => setTimeout(resolve, ms));

  function showPrintedTicket(eid) {
    if (!/^-?\d+$/.test(eid)) return;
    for (const badge of document.querySelectorAll(`[data-ticket-printed="${eid}"]`)) {
      badge.textContent = "Ticket printed";
      badge.dataset.tone = "good";
    }
  }

  async function refresh() {
    if (!pendingStatus) {
      pendingStatus = jget(root + "/status").then(value => { current = value; })
        .catch(() => {}).finally(() => { pendingStatus = undefined; });
    }
    await pendingStatus;
    return current;
  }

  async function submit(details) {
    const job = await jpost(root + "/jobs", {key: crypto.randomUUID(), ...details});
    if (!job.id || !["queued", "claimed"].includes(job.state)) return job;
    for (let attempt = 0; attempt < 34; attempt++) {
      await delay(1500);
      const result = await jget(root + "/jobs/" + job.id);
      if (!["queued", "claimed"].includes(result.state)) return result;
    }
    return {state: "uncertain"};
  }

  function notice(result, openBrowser, feedback) {
    const sent = result.state === "sent";
    const unclear = result.state === "uncertain";
    const message = sent ? "Sent to the Windows print queue." : result.reason ||
      (unclear ? "The POS could not confirm printing. Check the printer before trying again."
      : result.state === "standard" ? "No direct printer is assigned to this document."
      : "The printer did not accept the job.");
    if (feedback?.isConnected) {
      feedback.textContent = message;
      feedback.classList.toggle("err", !sent);
    }
    if (sent) {
      if (!feedback?.isConnected) toast(message);
      return;
    }
    if (!openBrowser) {
      toast(message, false);
      return;
    }
    const dialog = document.createElement("dialog");
    dialog.innerHTML = '<h2>Printing</h2><p data-print-message></p><div class="bar"><button type="button">Open browser print</button><button type="button" class="secondary" data-close>Close</button></div>';
    dialog.querySelector("[data-print-message]").textContent = message;
    dialog.querySelector("button").onclick = () => { openBrowser(); dialog.close(); };
    dialog.querySelector("[data-close]").onclick = () => dialog.close();
    dialog.onclose = () => dialog.remove();
    document.body.append(dialog);
    dialog.showModal();
  }

  async function dispatch(details, openBrowser, feedback) {
    if (dispatching) return;
    dispatching = true;
    if (feedback?.isConnected) {
      feedback.textContent = "Sending to printer…";
      feedback.classList.remove("err");
    }
    try {
      let result;
      try { result = await submit(details); }
      catch (_) { result = {state: "uncertain"}; }
      const eid = /^\/print\/(-?\d+)\/ticket\?/.exec(details.path)?.[1];
      if (result.state === "sent" && eid) {
        showPrintedTicket(eid);
        ticketPrintChannel?.postMessage(eid);
      }
      notice(result, openBrowser, feedback);
    } finally { dispatching = false; }
  }

  function classify(url) {
    if (url.origin !== location.origin || url.searchParams.get("format") === "original") return null;
    const path = url.pathname;
    if (/^\/print\/-?\d+\/ticket$/.test(path) && url.searchParams.get("format") !== "current") return null;
    if (path === "/api/timeclock/print") return "report";
    if (path === "/print/ticket-test") return "ticket";
    if (/^\/print\/(proposal|proposal-template)\//.test(path)) return "proposal";
    if (path.startsWith("/print/accounts/") && path.endsWith("/receivables")) return "statement";
    if (path.startsWith("/print/imported-payments/")) return "receipt";
    return /^\/print\/-?\d+\/(receipt|ticket|invoice|workorder)$/.exec(path)?.[1] || null;
  }

  function addOptions(anchor, url, kind) {
    if (printerOptions.has(anchor)) return;
    const target = document.getElementById(anchor.dataset.printOptionsTarget || "");
    const button = document.createElement("button");
    button.type = "button";
    button.className = "mini secondary terminal-print-options";
    button.textContent = target ? "Choose ticket printer" : "Print options";
    button.setAttribute("aria-label", "Print options for " + labels[kind].toLowerCase());
    button.onclick = () => {
      const dialog = document.createElement("dialog");
      dialog.innerHTML = '<form><h2>Print options</h2><div class="bar"><label>Printer <select name="printer"></select></label><label>Copies <input name="copies" type="number" value="1" min="1" max="5" required></label></div><div class="bar"><button type="submit">Print</button><button type="button" data-browser class="secondary">Open browser print</button><button type="button" data-close class="secondary">Close</button></div></form>';
      const form = dialog.querySelector("form"), select = form.elements.printer;
      for (const name of current.installed || []) select.add(new Option(name, name));
      select.value = current.printers[kind] || "";
      form.querySelector('[type="submit"]').disabled = !select.options.length;
      const browserPrint = () => window.open(url.href, "_blank", "noopener,noreferrer");
      form.onsubmit = event => {
        event.preventDefault();
        const options = {path: url.pathname + url.search, printer: select.value, copies: Number(form.elements.copies.value)};
        dialog.close();
        dispatch(options, browserPrint, document.getElementById(anchor.dataset.printFeedback || ""));
      };
      dialog.querySelector("[data-browser]").onclick = () => { browserPrint(); dialog.close(); };
      dialog.querySelector("[data-close]").onclick = () => dialog.close();
      dialog.onclose = () => dialog.remove();
      document.body.append(dialog);
      dialog.showModal();
    };
    if (target) {
      target.append(button);
      target.hidden = false;
    } else anchor.after(button);
    printerOptions.set(anchor, button);
  }

  function updateOptions() {
    for (const anchor of document.querySelectorAll("#view a[href^='/print/']:not([data-browser-print]),#view a[href^='/api/timeclock/print?']")) {
      const url = new URL(anchor.href, location.href), kind = classify(url);
      if (kind && current.mode === "configured" && current.printers?.[kind]) addOptions(anchor, url, kind);
      else if (printerOptions.has(anchor)) {
        printerOptions.get(anchor).remove();
        printerOptions.delete(anchor);
        const target = document.getElementById(anchor.dataset.printOptionsTarget || "");
        if (target) target.hidden = true;
      }
    }
  }

  function start() {
    if (typeof BroadcastChannel === "function") {
      ticketPrintChannel = new BroadcastChannel("pos-ticket-printed");
      ticketPrintChannel.onmessage = event => showPrintedTicket(event.data);
    }
    const view = document.querySelector("#view");
    let scheduled = false;
    if (view) new MutationObserver(() => {
      if (!scheduled) {
        scheduled = true;
        requestAnimationFrame(() => { scheduled = false; updateOptions(); });
      }
    }).observe(view, {subtree: true, childList: true});
    const reload = () => refresh().then(updateOptions);
    reload();
    setInterval(() => { if (!document.hidden) reload(); }, 15000);
    window.addEventListener("focus", reload);
    document.addEventListener("click", event => {
      if (event.defaultPrevented || event.button !== 0 || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return;
      const anchor = event.target.closest("a[href^='/print/'],a[href^='/api/timeclock/print?']");
      if (!anchor || anchor.hasAttribute("data-browser-print")) return;
      const url = new URL(anchor.href, location.href), kind = classify(url);
      if (kind && current.mode === "configured" && current.printers?.[kind]) {
        event.preventDefault();
        dispatch({path: url.pathname + url.search}, () => window.open(url.href, "_blank", "noopener,noreferrer"),
          document.getElementById(anchor.dataset.printFeedback || ""));
      }
    });
  }

  async function report(target, title) {
    if (!target) return;
    const configured = current.mode === "configured" && current.printers?.report;
    const preview = configured ? null : window.open("", "_blank");
    const content = document.createElement("main");
    content.className = "print-sheet report-sheet";
    const header = document.createElement("header");
    header.className = "masthead";
    let shop = JSON.parse(target.dataset.printShop || "{}");
    if (!shop.name) {
      try {
        const rows = await jget("/api/settings?view=location");
        const values = Object.fromEntries(rows.map(row => [row.key, row.value]));
        shop = {name: values.shop_name, address: [values.shop_addr1, values.shop_addr2].filter(Boolean).join(" · ")};
      } catch (_) { /* The report remains printable if shop settings are unavailable. */ }
    }
    const imprint = document.createElement("div");
    imprint.className = "imprint";
    for (const text of [shop.name || "Flower Shop POS", shop.address, shop.phone].filter(Boolean)) {
      const line = document.createElement("div"); line.textContent = text; imprint.append(line);
    }
    const heading = document.createElement("h1");
    heading.textContent = title;
    header.append(imprint, heading);
    const context = document.createElement("p");
    context.className = "ledger-explanation";
    context.textContent = target.dataset.printContext || "Displayed report page";
    const copy = target.cloneNode(true);
    copy.querySelectorAll("[data-finance-order],[data-finance-account],[data-invoice-date],[data-today-order]").forEach(button => button.replaceWith(document.createTextNode(button.textContent)));
    copy.querySelectorAll(".today-delivery-actions").forEach(element => element.remove());
    copy.querySelectorAll("button,input,select,form,nav,script,iframe,dialog,[hidden]").forEach(element => element.remove());
    content.append(header, context, copy);
    const openBrowser = async () => {
      const page = preview && !preview.closed ? preview : window.open("", "_blank");
      if (!page) { toast("Allow pop-ups to open the report print preview.", false); return; }
      try {
        const response = await fetch("/static/order-print.css");
        if (!response.ok) throw new Error("Report print styles could not be loaded.");
        const css = await response.text();
        page.document.open();
        page.document.write('<!doctype html><html><head><meta charset="utf-8"><title>POS report</title><style>' + css +
          '</style></head><body><div class="print-toolbar"><button onclick="window.print()">Print / Save as PDF</button></div>' + content.outerHTML + '</body></html>');
        page.document.close();
        page.opener = null;
      } catch (error) { page.close(); toast(error.message, false); }
    };
    if (!configured) return openBrowser();
    return dispatch({report: content.outerHTML}, openBrowser);
  }

  function hasReceipt() {
    return current.mode === "configured" && Boolean(current.printers?.receipt);
  }

  async function receipt(details) {
    let result;
    try { result = await submit(details); }
    catch (error) { throw new Error(error.message + " Check the printer before submitting the receipt again."); }
    if (result.state === "standard") return null;
    if (result.state === "sent") return "Receipt sent to the Windows print queue.";
    throw new Error(result.reason || (result.state === "failed" ? "The printer did not accept the receipt. Try again from the order."
      : "The receipt status could not be confirmed. Check the printer before sending a copy."));
  }

  const orderReceipt = (eid, initial) => receipt({path: "/print/" + eid + "/receipt", initial});
  const collectionReceipt = id => receipt({collection: id});

  function editor() {
    return `<section id="terminal-printer-settings"><h3>This computer</h3>
      <p class="sub">Pair a Windows computer once. Everyone using this POS browser shares its printer settings. Assigned document printers belong to this terminal. ESC/POS connection, cutter and drawer values use register overrides, then location settings, then shop defaults. Choose Standard printing to clear direct routing without deleting the terminal profile.</p>
      <form class="bar" data-terminal-name hidden>
        <label>Terminal <select name="terminal"></select></label>
        <label>Terminal name <input name="terminal_name" maxlength="100" required></label>
        <button type="submit">Add terminal</button></form>
      <div data-terminal-controls hidden>
        <p data-terminal-connection class="sub"></p>
        <small data-connector-id></small>
        <div class="bar">
          <button type="button" data-terminal-pair>Pair this computer</button>
          <button type="button" class="secondary" data-terminal-disconnect>Disconnect</button>
          <button type="button" class="danger" data-terminal-remove>Remove terminal</button>
        </div>
        <div data-terminal-instructions hidden>
          <p>Open Flower Shop POS Print Connector on this computer. Enter the POS address and paste this code within 10 minutes.</p>
          <label>Pairing code <input name="pair_code" readonly></label>
          <button type="button" class="secondary" data-copy-pair>Copy code</button>
        </div>
        <form data-terminal-assignments>
          <div class="bar">
            <label>Print mode <select name="mode"><option value="standard">Standard printing</option><option value="configured">Send to assigned printers</option></select></label>
            <label><input type="checkbox" name="escpos"> Receipt printer uses ESC/POS, with the saved cutter and drawer settings</label>
          </div>
          <div data-assignment-rows></div>
          <div class="bar"><button type="submit">Save print settings</button>
            <button type="button" class="secondary" data-terminal-standard>Use standard printing</button>
            <button type="button" class="secondary" data-terminal-refresh>Refresh printers</button></div>
        </form>
      </div>
      <p class="sub" role="status">Loading terminals…</p>
    </section>`;
  }

  async function bind(panel) {
    const nameForm = panel.querySelector("[data-terminal-name]");
    const assignments = panel.querySelector("[data-terminal-assignments]");
    const controls = panel.querySelector("[data-terminal-controls]");
    const instructions = panel.querySelector("[data-terminal-instructions]");
    const status = panel.querySelector('[role="status"]');
    const selector = nameForm.elements.terminal;
    let saved, selected = "", revision = 0, dirty = false;
    const connection = panel.querySelector("[data-terminal-connection]");
    const code = panel.querySelector('[name="pair_code"]');
    const path = () => root + "/setup/" + encodeURIComponent(selected);
    const submitButton = assignments.querySelector('[type="submit"]');

    function show(value, reassign) {
      connection.textContent = value.this_browser ? (value.online ? "Connected to this browser. Printer list is up to date."
        : "This browser is paired. Open the Windows connector to reconnect.")
        : value.paired ? "Paired to a different browser. Pair this computer to move the connection."
        : "Ready to pair a Windows connector.";
      panel.querySelector("[data-connector-id]").textContent = "Connector ID: " + value.terminal_id;
      panel.querySelector("[data-terminal-disconnect]").disabled = !value.paired;
      submitButton.disabled = !value.online && !value.paired;
      if (value.this_browser) {
        code.value = "";
        instructions.hidden = true;
      }
      if (!reassign) return;
      assignments.elements.mode.value = value.mode;
      assignments.elements.escpos.checked = Boolean(value.printers.receipt_raw);
      panel.querySelector("[data-assignment-rows]").innerHTML = Object.entries(labels).map(([kind, label]) => {
        const assigned = value.printers[kind] || "";
        const names = [...new Set([...value.installed, ...(assigned ? [assigned] : [])])];
        return `<div class="bar"><label>${esc(label)} <select name="${kind}"><option value="">Use standard printing</option>
          ${names.map(name => `<option value="${esc(name)}" ${name === assigned ? "selected" : ""}>${esc(name)}${value.online && !value.installed.includes(name) ? " (unavailable)" : ""}</option>`).join("")}
          </select></label><button type="button" class="secondary" data-test-print="${kind}" ${!value.this_browser || !value.online || value.mode !== "configured" || !value.installed.includes(assigned) ? "disabled" : ""}>Print test</button></div>`;
      }).join("");
    }

    async function refreshEditor(force = false) {
      if (!selected || !panel.isConnected) return;
      const ticket = ++revision;
      const next = await jget(path());
      if (ticket !== revision || !panel.isConnected) return;
      const changed = JSON.stringify(next) !== JSON.stringify(saved);
      saved = next;
      show(next, force || (!dirty && changed));
    }

    async function select(id) {
      selected = id;
      revision++;
      saved = undefined;
      dirty = false;
      instructions.hidden = true;
      code.value = "";
      controls.hidden = !id;
      selector.value = id;
      nameForm.elements.terminal_name.value = selector.selectedOptions[0]?.dataset.name || "";
      nameForm.querySelector('[type="submit"]').textContent = id ? "Save name" : "Add terminal";
      if (id) await refreshEditor(true);
    }

    async function load(id) {
      const [rows, browser] = await Promise.all([jget(profiles), refresh()]);
      if (!panel.isConnected) return;
      selector.replaceChildren(new Option("Add a terminal", ""));
      for (const item of rows) {
        const option = new Option(item.name, item.terminal_id);
        option.dataset.name = item.name;
        selector.add(option);
      }
      nameForm.hidden = false;
      await select(id || browser.terminal_id || "");
    }

    function action(fn) {
      return async event => {
        event.preventDefault();
        const button = event.submitter || event.currentTarget;
        if (button.disabled) return;
        button.disabled = true;
        try { await fn(event); }
        catch (error) { status.textContent = error.message; }
        finally {
          button.disabled = false;
          if (saved) show(saved, false);
        }
      };
    }

    nameForm.onsubmit = action(async () => {
      const row = await jpost(selected ? profiles + "/" + selected : profiles, {name: nameForm.elements.terminal_name.value}, selected ? "PUT" : "POST");
      await load(row.terminal_id);
      status.textContent = "Terminal saved.";
    });
    selector.onchange = () => select(selector.value).catch(error => { status.textContent = error.message; });
    panel.querySelector("[data-terminal-pair]").onclick = action(async () => {
      const result = await jpost(path(), {action: "pair"});
      code.value = result.code;
      instructions.hidden = false;
      code.select();
      status.textContent = "Enter this code in the Windows connector.";
    });
    panel.querySelector("[data-copy-pair]").onclick = action(async () => {
      await navigator.clipboard.writeText(code.value);
      status.textContent = "Pairing code copied.";
    });
    panel.querySelector("[data-terminal-disconnect]").onclick = action(async () => {
      if (!confirm("Disconnect this computer’s print connector?")) return;
      await jpost(path(), {action: "disconnect"});
      await refreshEditor(true);
      await refresh();
      updateOptions();
      status.textContent = "Connector disconnected.";
    });
    panel.querySelector("[data-terminal-remove]").onclick = action(async () => {
      const name = selector.selectedOptions[0]?.dataset.name;
      if (!selected || !confirm(`Remove "${name}" from this POS? This revokes its connector pairing and removes its printer assignments.`)) return;
      await jpost(path(), {action: "remove"});
      await load();
      updateOptions();
      status.textContent = "Terminal removed.";
    });
    panel.querySelector("[data-terminal-refresh]").onclick = action(async () => {
      await refreshEditor();
      status.textContent = saved?.online ? "Printer list refreshed." : "The print connector is offline.";
    });
    assignments.onchange = () => { dirty = true; };
    assignments.onsubmit = action(async () => {
      const printers = Object.fromEntries(Object.keys(labels).map(kind => [kind, assignments.elements[kind].value]).filter(([, name]) => name));
      if (assignments.elements.escpos.checked && printers.receipt) printers.receipt_raw = printers.receipt;
      await jpost(profiles + "/" + selected, {mode: assignments.elements.mode.value, printers}, "PUT");
      dirty = false;
      await refreshEditor(true);
      await refresh();
      updateOptions();
      status.textContent = "Print settings saved.";
    });
    panel.querySelector("[data-terminal-standard]").onclick = action(async () => {
      await jpost(profiles + "/" + selected, {mode: "standard"}, "PUT");
      dirty = false;
      await refreshEditor(true);
      await refresh();
      updateOptions();
      status.textContent = "Standard printing selected. Your printer assignments are saved.";
    });
    panel.querySelector("[data-assignment-rows]").onclick = event => {
      const button = event.target.closest("[data-test-print]");
      if (button) dispatch({test: button.dataset.testPrint});
    };
    try {
      await load();
      status.textContent = "";
    } catch (error) { status.textContent = error.message; }
    async function poll() {
      await delay(3000);
      if (!panel.isConnected) return;
      if (!panel.closest("[data-settings-panel]").hidden) {
        try { await refreshEditor(); } catch (_) {}
      }
      poll();
    }
    poll();
  }

  return {start, refresh, editor, bind, report, hasReceipt, orderReceipt, collectionReceipt};
})();
