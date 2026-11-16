"use strict";

const printButton = document.getElementById("print-ticket");
const warning = document.getElementById("ticket-warning");
const panels = [...document.querySelectorAll("[data-fit]")];
const shopCopy = document.querySelector(".store");
const shopMessage = document.querySelector("[data-shop-message]");
const shopReference = document.querySelector("[data-shop-message-reference]");

function overflows(panel) {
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
window.addEventListener("load", fitTicket);
window.addEventListener("beforeprint", fitTicket);
window.addEventListener("afterprint", fitTicket);
