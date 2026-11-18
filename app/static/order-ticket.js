"use strict";

const printButton = document.getElementById("print-ticket");
const warning = document.getElementById("ticket-warning");
const panels = [...document.querySelectorAll("[data-fit]")];
const shopCopy = document.querySelector(".store");
const shopMessage = document.querySelector("[data-shop-message]");
const shopReference = document.querySelector("[data-shop-message-reference]");

function overflows(panel) {
  const content = panel.querySelector(":scope > .card-content");
  if (content) {
    const style = getComputedStyle(panel), box = content.getBoundingClientRect();
    const height = panel.clientHeight - parseFloat(style.paddingTop) - parseFloat(style.paddingBottom);
    const width = panel.clientWidth - parseFloat(style.paddingLeft) - parseFloat(style.paddingRight);
    // Centered overflow extends above and left of the panel, which scrollHeight misses.
    return box.height > height + 1 || content.scrollHeight > height + 1 || content.scrollWidth > width + 1;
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

function fitTicket() {
  document.body.classList.remove("ticket-overflow");
  if (shopMessage && shopReference) {
    shopCopy.style.removeProperty("font-size");
    shopMessage.hidden = false;
    shopReference.hidden = true;
    if (overflows(shopCopy)) {
      shopMessage.hidden = true;
      shopReference.hidden = false;
    }
  }
  const crowded = panels.filter(panel => !fitPanel(panel)).map(panel => panel.dataset.fit);
  warning.hidden = !crowded.length;
  warning.textContent = crowded.length ? "These panels need more space: " + crowded.join(", ") +
    ". Review the text or the ticket font settings before printing." : "";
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
