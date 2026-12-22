(() => {
  "use strict";
  const $ = (id) => document.getElementById(id);
  const secret = location.hash.slice(1);
  const usd = (n) => (n / 100).toLocaleString("en-US", { style: "currency", currency: "USD" });
  const message = (text) => {
    $("notice").textContent = text;
  };
  const review = $("review"),
    pay = $("payment"),
    amount = $("amount");
  let current,
    order,
    card,
    unmount,
    busy = false;
  const request = async (action, fields = {}) => {
    const res = await fetch("/api/pay-request", {
      method: "POST",
      credentials: "omit",
      cache: "no-store",
      referrerPolicy: "no-referrer",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ action, secret, ...fields })
    });
    if (!res.ok || res.redirected)
      throw new Error("This payment link may have expired or changed. Check with the shop before retrying.");
    return action === "document" ? res.blob() : res.json();
  };
  function line(parent, label, value) {
    const row = document.createElement("div"),
      strong = document.createElement("strong");
    row.className = "pay-line";
    strong.textContent = value;
    row.append(label, strong);
    parent.append(row);
  }
  function hideCard() {
    unmount?.();
    card = null;
    $("card").replaceChildren();
    $("pay").disabled = true;
  }
  function mount() {
    hideCard();
    $("reset-card").hidden = true;
    $("card-note").textContent = "Card entry provided by CardPointe.";
    unmount = POSCardPointeTokenizer.mount(
      $("card"),
      current.site,
      (value) => {
        card = value;
        $("pay").disabled = false;
        $("reset-card").hidden = false;
        $("card-note").textContent = "Card ready. Review the amount before paying.";
      },
      (err) => {
        $("card-note").textContent = err;
      },
      { requireCvv: true, storefront: true }
    );
  }
  $("reset-card").onclick = mount;
  $("edit").onclick = () => {
    if (busy) return;
    hideCard();
    pay.hidden = true;
    review.hidden = false;
    message("");
  };
  $("pdf").onclick = async () => {
    try {
      const url = URL.createObjectURL(await request("document"));
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = "florist-document.pdf";
      anchor.click();
      setTimeout(() => URL.revokeObjectURL(url), 30000);
    } catch (error) {
      message(error.message);
    }
  };
  function showReceipt(data) {
    const parent = $("receipts");
    parent.hidden = false;
    const receipt = document.createElement("article");
    line(receipt, "Payment received", usd(data.total));
    line(receipt, "Applied", usd(data.amount));
    if (data.fee) line(receipt, "Card fee", usd(data.fee));
    if (data.tax) line(receipt, "Fee tax", usd(data.tax));
    const when = document.createElement("small");
    when.textContent = new Date(data.posted).toLocaleString() + " · Reference " + data.reference;
    const print = document.createElement("button");
    print.type = "button";
    print.className = "minor";
    print.textContent = "Print receipt";
    print.onclick = () => window.print();
    receipt.append(when, print);
    parent.append(receipt);
  }
  function select() {
    const selected = Array.from($("invoices").querySelectorAll("input:checked"), (i) => Number(i.value));
    const max = current.invoices.length
      ? Math.min(
          current.due,
          current.invoices.filter((i) => selected.includes(i.entity_id)).reduce((s, i) => s + i.cents, 0)
        )
      : current.due;
    amount.max = amount.value = (max / 100).toFixed(2);
    return current.invoices.length ? selected : null;
  }
  async function load() {
    hideCard();
    review.hidden = pay.hidden = $("reload").hidden = true;
    try {
      current = await request("open");
      $("shop").textContent = current.shop;
      $("phone").textContent = current.phone || "";
      if (current.logo) {
        $("logo").src = current.logo;
        $("logo").hidden = false;
      }
      $("summary").hidden = false;
      $("label").textContent = current.label;
      $("expires").textContent = "Link valid through " + current.expires;
      $("pdf").hidden = !current.document;
      $("receipts").replaceChildren();
      $("receipts").hidden = true;
      current.receipts.forEach(showReceipt);
      $("due").textContent = current.pending
        ? "Payment under review"
        : current.due
          ? usd(current.due) + " requested"
          : "No payment due";
      if (current.pending) {
        $("reload").hidden = false;
        message("Contact the shop before attempting another payment.");
        return;
      }
      message("");
      if (!current.due) return;
      const list = $("invoices");
      list.replaceChildren();
      if (current.invoices.length) list.append("Apply payment to selected invoices, oldest first");
      for (const row of current.invoices) {
        const entry = document.createElement("label"),
          input = document.createElement("input");
        input.type = "checkbox";
        input.checked = true;
        input.value = row.entity_id;
        entry.className = "choice";
        entry.append(input, "Invoice #" + row.reference + " · " + usd(row.cents));
        list.append(entry);
      }
      list.onchange = select;
      amount.readOnly = !current.partial;
      $("amount-label").hidden = !current.partial;
      select();
      review.hidden = false;
    } catch (error) {
      message(error.message);
    }
  }
  review.onsubmit = async (e) => {
    e.preventDefault();
    if (busy) return;
    busy = true;
    const value = Math.round(Number(amount.value) * 100);
    const selected = current.invoices.length
      ? Array.from($("invoices").querySelectorAll("input:checked"), (i) => Number(i.value))
      : null;
    review.inert = true;
    try {
      const q = await request("quote", { amount: value, selected });
      order = {
        amount: value,
        selected,
        review: q.review,
        key: "link_" + crypto.randomUUID().replaceAll("-", "")
      };
      const box = $("charges");
      box.replaceChildren();
      line(box, "Payment", usd(value));
      if (q.fee) line(box, "Card fee", usd(q.fee));
      if (q.tax) line(box, "Tax on fee", usd(q.tax));
      line(box, "Total", usd(q.total));
      $("pay").textContent = "Pay " + usd(q.total);
      $("accept").hidden = $("accept").disabled = !current.accept;
      pay.hidden = false;
      review.hidden = true;
      message("");
      mount();
      box.scrollIntoView({ block: "start" });
    } catch (error) {
      message(error.message);
      $("reload").hidden = false;
    } finally {
      busy = false;
      review.inert = false;
    }
  };
  pay.onsubmit = async (e) => {
    e.preventDefault();
    if (!card || busy) return;
    busy = true;
    pay.inert = true;
    $("pay").disabled = true;
    message("Verifying your payment…");
    const billing = Object.fromEntries(new FormData(pay));
    const { signer, agree } = billing;
    delete billing.signer;
    delete billing.agree;
    billing.postal = billing.postal.replace(/[ -]/g, "");
    try {
      const receipt = await request("pay", { ...order, ...card, signer, agree: agree === "on", billing });
      hideCard();
      pay.hidden = true;
      pay.reset();
      if (receipt.status === "paid") {
        $("due").textContent = "Thank you for your payment";
        $("receipts").replaceChildren();
        showReceipt(receipt);
        message("Your payment was recorded.");
      } else
        message(
          receipt.status === "declined"
            ? "Card declined. Check the balance to try again."
            : "Payment under review. Do not pay again."
        );
    } catch (error) {
      hideCard();
      pay.hidden = true;
      message("Payment outcome unknown. Check the payment status or call the shop before paying again.");
    } finally {
      $("reload").hidden = false;
      pay.inert = false;
      busy = false;
    }
  };
  $("reload").onclick = () => {
    if (!busy) load();
  };
  load();
})();
