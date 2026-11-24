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
});
