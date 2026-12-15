/* Card details stay in CardPointe's hosted fields. No persistent browser storage. */
(function (root) {
  "use strict";
  function storefrontStyle(container) {
    // Only pass a hex color to CardPointe, never arbitrary theme CSS.
    const color = root.getComputedStyle(container).getPropertyValue("--accent").trim();
    const accent = /^#(?:[0-9a-f]{3}|[0-9a-f]{6})$/i.test(color) ? color : "#36543f";
    return "body{margin:0;padding:2px;font:14px/20px Arial,sans-serif;color:#24372d;}" +
      "label{font-weight:600;}" +
      "input,select{box-sizing:border-box;width:100%;height:42px;margin:4px 0 10px;padding:0 12px;" +
      "font-size:16px;color:#24372d;background-color:#ffffff;border:1px solid #b5beb6;border-radius:6px;}" +
      // The hosted year selector has a 30px left margin.
      "select{width:43%;width:calc(50% - 15px);}" +
      "input:focus,select:focus{outline:2px solid " + accent + ";outline-offset:0;}" +
      ".error{border-color:#ac2828;color:#ac2828;}";
  }

  function mount(container, site, onToken, onError, options = {}) {
    if (!/^[a-zA-Z0-9-]{1,63}$/.test(site)) throw new Error("Invalid tokenizer site");
    if (typeof onToken !== "function" || typeof onError !== "function") throw new Error("Missing callbacks");
    if (!options || typeof options !== "object" || Array.isArray(options) ||
        Object.entries(options).some(([key, value]) => !["uatCvv", "requireCvv", "storefront"].includes(key) ||
          typeof value !== "boolean")) throw new Error("Invalid tokenizer options");
    if (options.uatCvv && !site.toLowerCase().endsWith("-uat")) throw new Error("CVV testing requires a UAT site");
    const requireCvv = Boolean(options.requireCvv || options.uatCvv);
    const origin = "https://" + site + ".cardconnect.com";
    const url = new URL("/itoke/ajax-tokenizer.html", origin);
    url.searchParams.set("useexpiry", "true");
    url.searchParams.set("enhancedresponse", "true");
    // Fiserv collects CVV inside its iframe and associates it with the token.
    // The POS receives only the token and expiration, never the security code.
    if (requireCvv) url.searchParams.set("usecvv", "true");
    if (options.storefront) {
      url.searchParams.set("formatinput", "true");
      url.searchParams.set("css", storefrontStyle(container));
    }
    const frame = document.createElement("iframe");
    frame.title = "Secure CardPointe card entry";
    frame.src = url.href;
    frame.style.width = "100%";
    if (options.storefront) frame.style.height = requireCvv ? "234px" : "158px";
    else frame.style.minHeight = "180px";
    let active = true;
    function destroy() {
      active = false;
      root.removeEventListener("message", receive);
      frame.remove();
    }
    function receive(event) {
      if (!active || event.origin !== origin || event.source !== frame.contentWindow ||
          typeof event.data !== "string" || event.data.length > 4096) return;
      let data;
      try { data = JSON.parse(event.data); } catch (_) { return; }
      if (!data || typeof data !== "object" || Array.isArray(data)) return;
      const hostedExpiry = typeof data.expiry === "string" && /^(20[0-9]{2})(0?[1-9]|1[0-2])$/.exec(data.expiry);
      const expiry = hostedExpiry ? hostedExpiry[2].padStart(2, "0") + hostedExpiry[1].slice(2) : data.expiry;
      if (data.errorMessage || !/^9[0-9]{15}$/.test(data.message || "") ||
          typeof data.message !== "string" ||
          typeof expiry !== "string" || !/^(0[1-9]|1[0-2])[0-9]{2}$/.test(expiry)) {
        onError("Card details are incomplete or could not be tokenized.");
        return;
      }
      const result = {token: data.message, expiry};
      destroy();
      onToken(result);
    }
    root.addEventListener("message", receive);
    container.appendChild(frame);
    return destroy;
  }
  root.POSCardPointeTokenizer = Object.freeze({mount});
})(window);
