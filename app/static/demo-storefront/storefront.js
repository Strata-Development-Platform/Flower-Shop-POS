"use strict";

(() => {
  const $ = selector => document.querySelector(selector);
  // The five design sheets are WebP sprites. Only the photography is shown.
  // All copy, navigation, products, controls and prices are live HTML.
  const themes = [
    {id:"garden-light", name:"Garden Light", photos:{
      garden:"519 112 927 503", roses:"37 738 321 276", bouquet:"394 737 313 277",
      plant:"741 737 309 277", sympathy:"1087 737 324 277",
    }},
    {id:"petal-pop", name:"Petal Pop", photos:{
      pop:"660 109 557 465", birthday:"31 706 332 298", thanks:"381 706 330 298",
      love:"729 706 330 298", just:"1078 706 338 298", roses:"729 706 330 298", bouquet:"688 114 520 406",
    }},
    {id:"velvet", name:"Velvet", photos:{
      left:"1 121 450 480", right:"1001 121 445 480", roses:"29 635 678 365", centerpiece:"739 635 680 365",
    }},
    {id:"flower-counter", name:"The Flower Counter", photos:{
      tulips:"14 327 602 510", roses:"633 326 378 311", bouquet:"1029 326 403 311",
      plant:"633 703 378 311", sympathy:"1029 703 403 311",
    }},
    {id:"main-street", name:"Main Street", photos:{
      store:"1 130 824 546", sketch:"1055 146 177 190", bouquet:"29 730 442 267",
      sympathy:"503 730 441 267", centerpiece:"975 730 445 267",
    }},
  ];
  function paint(node, theme) {
    const key = node.dataset.photo;
    const sheet = theme.photos[key] ? theme : themes.find(t => t.photos[key]);
    if (!sheet) return;
    node.setAttribute("viewBox", sheet.photos[key]);
    node.querySelector("image").setAttribute("href", "/static/demo-storefront/" + sheet.id + ".webp");
  }
  let index = 0;
  const params = new URLSearchParams(location.search);
  let selected = params.get("theme");
  try { selected ||= sessionStorage.getItem("bellflower-theme"); } catch { /* Use the initial theme. */ }
  function switchTheme(next) {
    index = (next + themes.length) % themes.length;
    const theme = themes[index];
    document.body.dataset.theme = theme.id;
    $("#number").textContent = `Theme ${index + 1} of ${themes.length}`;
    $("#theme").textContent = theme.name;
    document.querySelectorAll("[data-home]").forEach(home => { home.hidden = home.dataset.home !== theme.id; });
    document.querySelectorAll("[data-photo]").forEach(node => {
      if (!node.closest("[data-home][hidden]")) paint(node, theme);
    });
    try { sessionStorage.setItem("bellflower-theme", theme.id); } catch { /* Storage is optional. */ }
    if (params.has("theme")) {
      const url = new URL(location.href);
      url.searchParams.set("theme", theme.id);
      history.replaceState(null, "", url);
    }
  }
  switchTheme(Math.max(0, themes.findIndex(t => t.id === selected)));
  for (const button of document.querySelectorAll("[data-step]")) {
    button.addEventListener("click", () => switchTheme(index + Number(button.dataset.step)));
  }

  const search = $("#search");
  if (search) {
    const filter = () => {
      const words = search.value.trim().toLowerCase().split(/\s+/);
      for (const tile of document.querySelectorAll("#products .tile")) {
        const text = tile.textContent.toLowerCase();
        tile.hidden = !words.every(word => text.includes(word));
      }
      $("#no-match").hidden = !!$("#products .tile:not([hidden])");
    };
    search.value = params.get("q") || "";
    search.addEventListener("input", filter);
    filter();
    if (location.hash === "#search") search.focus();
  }

  const product = $("[data-storefront-add]");
  if (product && params.has("occasion")) {
    product.addEventListener("submit", () => {
      try { sessionStorage.setItem("bellflower-occasion", params.get("occasion")); } catch {}
    });
  }

  // The standard storefront cart handles product options, add-ons and item counts.
  // This checkout can only create an unpaid request in the sample Web Orders inbox.
  const form = $("#checkout");
  if (!form) return;
  const money = new Intl.NumberFormat("en-US", {style:"currency", currency:"USD"});
  const dollars = cents => money.format(cents / 100);
  const status = $("#status"), submit = form.querySelector("button[type=submit]");
  const fields = form.elements;
  let cart, total, revision = 0, sending = false;
  try {
    cart = JSON.parse(sessionStorage.getItem("flower-shop-cart") || "[]");
    if (!Array.isArray(cart)) cart = [];
    fields.occasion.value = sessionStorage.getItem("bellflower-occasion") || "";
  } catch { cart = []; }

  function payload() {
    return {...Object.fromEntries(new FormData(form)), items:cart.map(
      ({product, size, variant, quantity, unit_cents}) => ({product, size, variant, quantity, unit_cents}))};
  }
  async function send(action, data) {
    const response = await fetch("/checkout/demo/" + action, {
      method:"POST", credentials:"omit", headers:{"Content-Type":"application/json"}, body:JSON.stringify(data),
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "Please review your cart.");
    return result;
  }

  function drawCart() {
    const lines = $("#lines");
    lines.replaceChildren();
    $("#empty").hidden = cart.length > 0;
    $(".order").hidden = !cart.length;
    const count = cart.reduce((n, line) => n + line.quantity, 0);
    const badge = $("[data-bloom-count]");
    badge.hidden = !count;
    badge.textContent = count;
    badge.parentElement.setAttribute("aria-label", "Shopping cart, " + count + (count === 1 ? " item" : " items"));
    cart.forEach((line, i) => {
      const row = document.createElement("div");
      row.className = "line";
      const label = document.createElement("span");
      label.textContent = `${line.quantity} × ${line.name} · ${dollars(line.quantity * line.unit_cents)}`;
      const remove = document.createElement("button");
      remove.type = "button";
      remove.textContent = "Remove";
      remove.setAttribute("aria-label", "Remove " + line.name);
      remove.onclick = () => {
        if (sending) return;
        cart.splice(i, 1);
        sessionStorage.setItem("flower-shop-cart", JSON.stringify(cart));
        drawCart();
      };
      const art = document.getElementById("photo-" + line.product);
      if (art) {
        const image = art.content.firstElementChild.cloneNode(true);
        paint(image, themes[index]);
        row.append(image);
      }
      row.append(label, remove);
      lines.append(row);
    });
    estimate();
  }

  async function estimate() {
    const id = ++revision;
    const delivery = fields.fulfillment.value === "delivery";
    $("#recipient").hidden = !delivery;
    $("#pickup").hidden = delivery;
    fields.time.disabled = delivery;
    submit.disabled = true;
    total = null;
    const totals = document.querySelectorAll("[data-total]");
    totals.forEach(node => { node.textContent = "—"; });
    if (!cart.length) return;
    if (!form.checkValidity()) { status.textContent = "Choose a valid date and time."; return; }
    status.textContent = "Updating total…";
    try {
      const quote = await send("estimate", payload());
      if (id !== revision) return;
      totals.forEach(node => { node.textContent = dollars(quote[node.dataset.total]); });
      total = quote.amount_cents;
      status.textContent = "";
      submit.disabled = false;
    } catch (error) {
      if (id === revision) status.textContent = error.message;
    }
  }
  form.addEventListener("change", estimate);
  form.onsubmit = async event => {
    event.preventDefault();
    if (sending || total === null || !cart.length || !form.reportValidity()) return;
    const data = payload();
    sending = true;
    submit.disabled = true;
    form.querySelector("fieldset").disabled = true;
    status.textContent = "Sending to the demo POS…";
    try {
      const key = sessionStorage.getItem("bellflower-request") || crypto.randomUUID().replaceAll("-", "");
      sessionStorage.setItem("bellflower-request", key);
      const result = await send("order", {...data, amount_cents:total, request_key:key});
      if (!result.reference) throw new Error("Check Web Orders before retrying.");
      for (const key of ["flower-shop-cart", "bellflower-request", "bellflower-occasion"]) sessionStorage.removeItem(key);
      $(".order").hidden = true;
      $("[data-bloom-count]").hidden = true;
      $("[data-bloom-count]").parentElement.setAttribute("aria-label", "Shopping cart, 0 items");
      $("#checkout-title").textContent = "Thank you!";
      $("#complete p").textContent = `Demo order ${result.reference} is waiting for shop review. Total ${dollars(result.amount_cents)}. No payment was taken.`;
      $("#complete").hidden = false;
      $("#complete").focus();
    } catch (error) {
      status.textContent = error.message;
      sending = false;
      form.querySelector("fieldset").disabled = false;
      submit.disabled = false;
    }
  };
  drawCart();
})();
