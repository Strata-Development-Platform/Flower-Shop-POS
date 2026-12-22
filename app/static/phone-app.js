/* Installation and per-device notification permission. No permission prompt on page load. */
"use strict";

const phoneApp = (() => {
  let installPrompt, registration, serverKey;
  const node = id => document.getElementById(id);
  const standalone = () => window.matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
  const apple = () => /iPhone|iPad|iPod/.test(navigator.userAgent) || navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1;
  const mobile = () => apple() || navigator.userAgentData?.mobile === true || /Android|iPhone|iPad|iPod|Mobile|IEMobile|Opera Mini/i.test(navigator.userAgent);
  const status = message => { node("phone-notification-status").textContent = message; };
  const installed = () => { node("install-pos").hidden = Boolean(standalone()); };

  window.addEventListener("beforeinstallprompt", event => {
    event.preventDefault();
    installPrompt = event;
    installed();
  });
  window.addEventListener("appinstalled", () => { installPrompt = null; node("install-pos").hidden = true; });

  async function install() {
    if (installPrompt) {
      const prompt = installPrompt;
      installPrompt = null;
      await prompt.prompt();
      await prompt.userChoice;
      installed();
      return;
    }
    node("phone-install-instructions").textContent = apple()
      ? "On iPhone or iPad, open this POS in Safari. Tap Share, choose Add to Home Screen, then tap Add. Open the new icon, sign in, and enable notifications."
      : "Open your browser’s menu and choose Install app or Add to Home Screen. If that option is unavailable, use a browser that supports installation, such as Chrome on Android.";
    node("phone-install-dialog").showModal();
  }

  function applicationKey(value) {
    const raw = atob(value.replace(/-/g, "+").replace(/_/g, "/") + "=".repeat((4 - value.length % 4) % 4));
    return Uint8Array.from(raw, char => char.charCodeAt(0));
  }

  function enabled(value) {
    node("phone-enable-notifications").hidden = value;
    node("phone-disable-notifications").hidden = !value;
    node("phone-test-notification").hidden = !value;
  }

  async function saveSubscription() {
    let subscription = await registration.pushManager.getSubscription();
    const key = applicationKey(serverKey);
    if (subscription?.options?.applicationServerKey &&
        String(new Uint8Array(subscription.options.applicationServerKey)) !== String(key)) {
      await subscription.unsubscribe();
      subscription = null;
    }
    subscription ||= await registration.pushManager.subscribe({userVisibleOnly: true, applicationServerKey: key});
    await jpost("/api/phone-notifications", {subscription: subscription.toJSON()});
    enabled(true);
    node("phone-test-notification").disabled = false;
    status("Notifications enabled for this signed-in device. Phone sound, Focus and notification settings control the alert.");
  }

  async function enable() {
    const button = node("phone-enable-notifications");
    button.disabled = true;
    try {
      // Call directly from the tap so iOS preserves user activation.
      const permission = await Notification.requestPermission();
      if (permission !== "granted") {
        status(permission === "denied" ? "Notifications are blocked. Allow them in your browser or phone settings, then try again."
          : "Notifications were not enabled. Tap Enable notifications when you are ready.");
        return;
      }
      await saveSubscription();
    } catch {
      status("Could not enable notifications. Check your connection and phone permissions, then retry.");
    } finally {
      button.disabled = false;
    }
  }

  async function start() {
    node("phone-notifications").hidden = true;
    const notification = new URLSearchParams(window.location.search);
    if (notification.get("notification") === "fsn" && mayOpen("fsn-orders")) show("fsn-orders");
    if (notification.get("notification") === "web-orders" && node("live-demo-notice") && mayOpen("web-orders")) show("web-orders");
    if (notification.get("notification") === "order" && mayOpen("orders") && /^\d+$/.test(notification.get("order_id") || "")) {
      void openOrder(Number(notification.get("order_id")));
    }
    installed();
    node("install-pos").onclick = install;
    node("phone-install-close").onclick = () => node("phone-install-dialog").close();
    if (window.isSecureContext && "serviceWorker" in navigator) {
      try {
        registration = await navigator.serviceWorker.register("/pos-sw.js", {scope: "/", updateViaCache: "none"});
      } catch { /* Home Screen instructions remain available. */ }
    }
    if (!mobile() || !permissions("sell")) return;
    node("phone-notifications").hidden = false;
    enabled(false);
    if (apple() && !standalone()) {
      status("Add the POS to your Home Screen, then open that icon to enable iPhone or iPad notifications (iOS 16.4 or later).");
      node("phone-enable-notifications").disabled = true;
      return;
    }
    if (!window.isSecureContext || !("serviceWorker" in navigator) || !("PushManager" in window) || !("Notification" in window)) {
      status("Phone notifications require HTTPS and a browser with Web Push support.");
      node("phone-enable-notifications").disabled = true;
      return;
    }
    node("phone-enable-notifications").disabled = true;
    try {
      if (!registration) throw new Error("Service worker unavailable");
      registration = await navigator.serviceWorker.ready;
      const settings = await jget("/api/phone-notifications");
      serverKey = settings.public_key;
      const subscription = await registration.pushManager.getSubscription();
      enabled(Boolean(subscription) && settings.subscribed);
      node("phone-test-notification").disabled = Notification.permission !== "granted";
      status(settings.subscribed && subscription && Notification.permission === "granted"
        ? "Notifications enabled for this signed-in device."
        : Notification.permission === "denied" ? "Notifications are blocked. Allow them in browser or phone settings, then retry."
          : "Enable notifications to hear about new orders while the POS is in the background. Sign-out or session expiry stops alerts.");
      // Rebind an existing opt-in after a fresh login, without prompting for permission.
      if (subscription && Notification.permission === "granted" && !settings.subscribed) await saveSubscription();
      node("phone-enable-notifications").onclick = enable;
      node("phone-disable-notifications").onclick = async () => {
        try {
          await jpost("/api/phone-notifications", {}, "DELETE");
          const current = await registration.pushManager.getSubscription();
          if (current) await current.unsubscribe();
          enabled(false);
          status("Notifications disabled for this device.");
        } catch { status("Could not disable notifications. Check your connection and retry."); }
      };
      node("phone-test-notification").onclick = async event => {
        const button = event.currentTarget;
        button.disabled = true;
        try {
          await jpost("/api/phone-notifications/test", {});
          status("Test notification queued. If it does not arrive, check phone notification permissions, Focus and your connection.");
        } catch (error) { status(error.message); }
        finally { button.disabled = false; }
      };
    } catch {
      status("Notification setup could not connect. Reload the POS to try again.");
    } finally {
      node("phone-enable-notifications").disabled = !serverKey;
    }
  }
  return {start};
})();
