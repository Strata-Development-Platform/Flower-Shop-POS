"use strict";

const printButton = document.getElementById("print-ticket");
const warning = document.getElementById("ticket-warning");
const panels = [...document.querySelectorAll("[data-fit]")];

function overflows(panel) {
  const content = panel.querySelector(":scope > .card-content, :scope > .scaled-details");
  if (content) {
    const style = getComputedStyle(panel), box = content.getBoundingClientRect();
    const height = panel.clientHeight - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom);
    const width = panel.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    // Centered overflow extends above and left of the panel, which scrollHeight misses.
    const scale = Number(content.dataset?.autoFit || 1);
    return box.height > height + 1 || content.scrollHeight * scale > height + 1 || content.scrollWidth * scale > width + 1;
  }
  return panel.scrollHeight > panel.clientHeight + 1 || panel.scrollWidth > panel.clientWidth + 1;
}

function fitPanel(panel) {
  panel.style.removeProperty("font-size");
  const start = parseFloat(getComputedStyle(panel).fontSize) * 72 / 96;
  const floor = Math.min(start, Number(panel.dataset.minSize));
  let size = start;
  while (overflows(panel) && size > floor + .01) {
    size = Math.max(floor, size - .5);
    panel.style.fontSize = size.toFixed(2) + "pt";
  }
  return !overflows(panel);
}

// Very long notes, item tables or cards may still exceed the panel at the
// ordinary font floor. Reflow into a wider inner box before scaling that box.
function scaleContents(panel) {
  const style = getComputedStyle(panel);
  const width = panel.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight) - 2;
  const height = panel.clientHeight - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom) - 2;
  if (width <= 0 || height <= 0) return false;
  let content = panel.querySelector(":scope > .card-content");
  if (!content) {
    content = document.createElement("div");
    content.className = "scaled-details";
    content.append(...panel.childNodes);
    panel.append(content);
  }
  function capacity(scale) {
    // scrollWidth is an integer. Round down so fractional widths never reject a valid fit.
    content.style.width = Math.floor(width / scale) + "px";
    return Math.min(width / content.scrollWidth, height / content.scrollHeight);
  }
  let low = 0, high = 1;
  for (let step = 0; step < 10; step++) {
    const mid = (low + high) / 2;
    if (capacity(mid) >= mid) low = mid;
    else high = mid;
  }
  const best = low || high;
  const scale = Math.min(best, capacity(best));
  content.style.transform = `translate(-50%, -50%) scale(${scale})`;
  content.dataset.autoFit = String(scale);
  return !overflows(panel);
}

function restoreItemTable(pair) {
  const [left, right] = pair.children;
  left.tBodies[0].append(...right.tBodies[0].rows);
  pair.replaceWith(left);
}

// Long lists of short items can use the width of the shop copy instead of
// shrinking every label. Keep one table if wrapped descriptions need more room.
function splitItemTable(panel) {
  const table = panel.querySelector(".shop-content > table");
  const rows = table?.tBodies[0]?.rows;
  if (!rows || rows.length < 12) return false;
  const height = table.offsetHeight;
  const pair = document.createElement("div");
  pair.className = "ticket-item-columns";
  const right = table.cloneNode(false);
  right.append(table.tHead.cloneNode(true));
  right.createTBody().append(...Array.from(rows).slice(Math.ceil(rows.length / 2)));
  table.replaceWith(pair);
  pair.append(table, right);
  if (pair.offsetHeight < height && pair.scrollWidth <= panel.clientWidth) return true;
  restoreItemTable(pair);
  return false;
}

function fitTicketPanel(panel) {
  // Each load, print and preview starts from the shop's original settings.
  if (!panel.clientWidth || !panel.clientHeight) return false;
  const previous = panel.querySelector(":scope > [data-auto-fit]");
  if (previous) {
    if (previous.classList.contains("scaled-details")) previous.replaceWith(...previous.childNodes);
    else {
      previous.style.removeProperty("width");
      previous.style.removeProperty("transform");
      delete previous.dataset.autoFit;
    }
  }
  const pair = panel.querySelector(".ticket-item-columns");
  if (pair) restoreItemTable(pair);
  panel.classList.remove("compact-ticket");
  panel.style.removeProperty("font-size");
  if (!overflows(panel)) return true;
  panel.classList.add("compact-ticket");
  if (fitPanel(panel)) return true;
  if (splitItemTable(panel) && fitPanel(panel)) return true;
  return scaleContents(panel);
}

function fitTicket() {
  document.body.classList.remove("ticket-overflow");
  const crowded = panels.filter(panel => !fitTicketPanel(panel)).map(panel => panel.dataset.fit);
  const small = panels.filter(panel => {
    const scale = panel.querySelector(":scope > [data-auto-fit]")?.dataset.autoFit;
    return scale && Number(scale) * parseFloat(getComputedStyle(panel).fontSize) * 72 / 96 < 8;
  }).map(panel => panel.dataset.fit);
  warning.hidden = !crowded.length && !small.length;
  warning.textContent = crowded.length ? "Could not measure " + crowded.join(", ") + ". Reload the ticket before printing."
    : small.length ? "Check the small print on the " + small.join(", ") + ". All text fits on one sheet." : "";
  document.body.classList.toggle("ticket-overflow", crowded.length > 0);
  printButton.disabled = Boolean(crowded.length);
}

printButton.onclick = () => {
  fitTicket();
  if (!printButton.disabled) window.print();
};
window.addEventListener("load", async () => {
  if (document.fonts) await document.fonts.ready;
  fitTicket();
});
window.addEventListener("beforeprint", fitTicket);
window.addEventListener("afterprint", fitTicket);

const restoreConfirmation = document.getElementById("restore-ticket-print-confirmation");
if (restoreConfirmation) {
  const preference = "pos-skip-ticket-print-confirmation";
  const dialog = document.getElementById("ticket-print-confirmation");
  const status = document.getElementById("ticket-print-status");
  const retry = document.getElementById("retry-ticket-print-record");
  const skip = document.getElementById("skip-ticket-print-confirmation");
  const confirmPrinted = document.getElementById("confirm-ticket-printed");
  const leaveUnprinted = document.getElementById("leave-ticket-unprinted");
  let saving = false, printed = !dialog;

  function skipConfirmation() {
    try { return localStorage.getItem(preference) === "1"; }
    catch { return false; }
  }

  function updatePreference(useDefault) {
    try {
      if (useDefault) localStorage.removeItem(preference);
      else localStorage.setItem(preference, "1");
    } catch {
      status.textContent = "This browser could not save the print preference.";
    }
    restoreConfirmation.hidden = !skipConfirmation();
  }

  async function recordPrinted() {
    if (printed || saving) return;
    saving = true;
    retry.hidden = true;
    confirmPrinted.disabled = leaveUnprinted.disabled = true;
    const eid = dialog.dataset.order;
    const result = dialog.open ? document.getElementById("ticket-print-confirmation-status") : status;
    result.textContent = "Saving print status…";
    try {
      const response = await fetch(`/api/order/${eid}/ticket-printed`, {method: "POST",
        headers: {"Content-Type": "application/json"}, body: JSON.stringify({printed: true})});
      if (!response.ok || response.redirected || !(await response.json()).ticket_is_printed) {
        throw new Error("Could not save print status.");
      }
      printed = true;
      if (dialog.open) dialog.close();
      status.textContent = "Ticket marked printed.";
      if (typeof BroadcastChannel === "function") {
        const channel = new BroadcastChannel("pos-ticket-printed");
        channel.postMessage(eid);
        channel.close();
      }
    } catch {
      result.textContent = "Could not save the print status. Sign in again or retry.";
      retry.hidden = dialog.open;
    } finally {
      saving = false;
      confirmPrinted.disabled = leaveUnprinted.disabled = false;
    }
  }

  restoreConfirmation.hidden = !skipConfirmation();
  restoreConfirmation.onclick = () => updatePreference(true);
  if (dialog) {
    window.addEventListener("afterprint", () => {
      restoreConfirmation.hidden = !skipConfirmation();
      if (printed || saving || dialog.open) return;
      if (skipConfirmation()) return recordPrinted();
      else {
        skip.checked = false;
        document.getElementById("ticket-print-confirmation-status").textContent = "";
        dialog.showModal();
      }
    });
    confirmPrinted.onclick = () => {
      if (skip.checked) updatePreference(false);
      return recordPrinted();
    };
    leaveUnprinted.onclick = () => {
      if (skip.checked) updatePreference(false);
      dialog.close();
    };
    dialog.addEventListener("cancel", event => { if (saving) event.preventDefault(); });
    retry.onclick = recordPrinted;
  }
}
