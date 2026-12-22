"use strict";

// A visit to /timeclock inside an older installed POS can look like an installed
// Timeclock. Offer an explicit way to leave that window, even without a menu.
(() => {
  if (location.protocol !== "https:" || !/Android/i.test(navigator.userAgent)) return;
  const appWindow = ["standalone", "fullscreen", "minimal-ui"].some(mode =>
    matchMedia("(display-mode: " + mode + ")").matches) || /; wv\)/.test(navigator.userAgent);

  function controls() {
    const box = document.createElement("div");
    box.className = "timeclock-chrome";
    box.innerHTML = `
      <a class="btn" rel="noreferrer">Open in Chrome</a>
      <p>In Chrome, tap <strong>Install Timeclock App</strong>. If you don’t see it, tap <strong>⋮</strong>
        and choose <strong>Install and create shortcut</strong> or <strong>Add to Home screen</strong>.</p>
      <div class="timeclock-copy">
        <span role="status">Still in the app? Copy this link and paste it into a new Chrome tab.</span>
        <strong></strong>
        <button type="button" class="secondary">Copy Timeclock link</button>
      </div>`;
    // Construct the destination from the shop origin only. Never forward POS
    // query strings, staff details or the current screen's fragment.
    const url = new URL("/timeclock", location.origin);
    const link = box.querySelector("a");
    link.href = "intent://" + url.host + "/timeclock?install=1#Intent;scheme=https;package=com.android.chrome;" +
      "S.browser_fallback_url=" + encodeURIComponent(url.href + "#installation") + ";end";
    const address = box.querySelector(".timeclock-copy strong");
    address.textContent = url.href;
    const status = box.querySelector("[role=status]");
    box.querySelector("button").onclick = async () => {
      try {
        await navigator.clipboard.writeText(url.href);
        status.textContent = "Link copied. Open Chrome from your home screen and paste it in a new tab.";
      } catch {
        status.textContent = "Touch and hold the link below to copy it, then paste it in Chrome.";
        window.getSelection()?.selectAllChildren(address);
      }
    };
    return box;
  }

  window.timeclockChrome = {appWindow, controls};
})();
