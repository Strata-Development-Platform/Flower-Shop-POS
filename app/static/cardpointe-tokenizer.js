/* Internal adapter only. Not attached to checkout until the server-side
   integration and Fiserv UAT are complete. No persistent browser storage. */
(function (root) {
  "use strict";
  function mount(container, site, onToken, onError) {
    if (!/^[a-zA-Z0-9-]{1,63}$/.test(site)) throw new Error("Invalid tokenizer site");
    if (typeof onToken !== "function" || typeof onError !== "function") throw new Error("Missing callbacks");
    const origin = "https://" + site + ".cardconnect.com";
    const url = new URL("/itoke/ajax-tokenizer.html", origin);
    url.searchParams.set("useexpiry", "true");
    url.searchParams.set("enhancedresponse", "true");
    // CVV transport deliberately deferred until merchant requirements are verified.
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
      if (data.errorMessage || !/^9[0-9]{15}$/.test(data.message || "") ||
          typeof data.message !== "string" ||
          typeof data.expiry !== "string" || !/^(0[1-9]|1[0-2])[0-9]{2}$/.test(data.expiry)) {
        onError("Card details are incomplete or could not be tokenized.");
        return;
      }
      const result = {token: data.message, expiry: data.expiry};
      destroy();
      onToken(result);
    }
    root.addEventListener("message", receive);
    container.appendChild(frame);
    return destroy;
  }
  root.POSCardPointeTokenizer = Object.freeze({mount});
})(window);
