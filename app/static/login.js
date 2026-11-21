/* Progressive enhancement: ordinary form sign-in also works without JavaScript. */
"use strict";
(() => {
  const button = document.getElementById("toggle-password");
  const password = document.getElementById("login-password");
  if (button && password) {
    button.hidden = false;
    button.addEventListener("click", () => {
      const visible = password.type === "password";
      password.type = visible ? "text" : "password";
      button.setAttribute("aria-pressed", String(visible));
      button.setAttribute("aria-label", visible ? "Hide password" : "Show password");
    });
    window.addEventListener("pageshow", () => {
      password.type = "password";
      button.setAttribute("aria-pressed", "false");
      button.setAttribute("aria-label", "Show password");
    });
  }
  const allowed = new Set(["workshop","spring","summer","autumn","winter","valentines","mothers-day","thanksgiving","christmas"]);
  // Refresh only the appearance so a midnight change never clears entered credentials.
  async function refreshTheme() {
    if (document.body.dataset.themePreview === "true" || document.visibilityState === "hidden") return;
    try {
      const response = await fetch("/api/login-theme", {credentials:"same-origin",cache:"no-store"});
      if (!response.ok) return;
      const theme = await response.json();
      if (allowed.has(theme.theme)) document.body.dataset.loginTheme = theme.theme;
    } catch { /* A background update must never interrupt sign-in. */ }
  }
  setInterval(refreshTheme, 5 * 60 * 1000);
  document.addEventListener("visibilitychange", refreshTheme);
})();
