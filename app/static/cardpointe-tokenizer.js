/* Internal adapter only. Not attached to checkout until the server-side
   integration and Fiserv UAT are complete. No persistent browser storage. */
(function (root) {
  "use strict";
  function mount(container, site, onToken, onError, options = {}) {
    if (!/^[a-zA-Z0-9-]{1,63}$/.test(site)) throw new Error("Invalid tokenizer site");
    if (typeof onToken !== "function" || typeof onError !== "function") throw new Error("Missing callbacks");
    if (!options || typeof options !== "object" || Array.isArray(options) ||
        Object.keys(options).some(key => key !== "uatCvv") ||
        (options.uatCvv !== undefined && typeof options.uatCvv !== "boolean")) throw new Error("Invalid tokenizer options");
    if (options.uatCvv && !site.toLowerCase().endsWith("-uat")) throw new Error("CVV testing requires a UAT site");
    const origin = "https://" + site + ".cardconnect.com";
    const url = new URL("/itoke/ajax-tokenizer.html", origin);
    url.searchParams.set("useexpiry", "true");
    url.searchParams.set("enhancedresponse", "true");
    // UAT only: Fiserv collects CVV inside its iframe and associates it with the token.
    if (options.uatCvv) url.searchParams.set("usecvv", "true");
    const frame = document.createElement("iframe");
    frame.title = "Secure CardPointe card entry";
    frame.src = url.href;
    frame.style.width = "100%";
    frame.style.minHeight = "180px";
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
