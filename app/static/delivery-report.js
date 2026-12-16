/* Standalone report administration. Read access remains available to signed-in staff. */
"use strict";

async function deleteDeliveryReport(button) {
  if (!confirm("Delete this delivery report from history? Its proof will no longer be available in delivery reports. The order, ticket, and completed-delivery status will be kept.")) return;
  const status = document.getElementById("delete-report-result");
  button.disabled = true;
  status.textContent = "Deleting delivery report…";
  try {
    const response = await fetch("/api/admin/delivery-history/" + encodeURIComponent(button.dataset.source) + "/" + encodeURIComponent(button.dataset.recordId), {
      method:"DELETE", headers:{"Content-Type":"application/json"}, body:JSON.stringify({confirmed:true})
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || "The delivery report could not be deleted.");
    const main = document.querySelector("main");
    const navigation = main.querySelector(".report-navigation");
    const heading = document.createElement("h1");
    heading.textContent = "Delivery report deleted";
    const message = document.createElement("p");
    message.textContent = "The order, ticket, and completed-delivery status have been kept.";
    const back = document.createElement("a");
    back.href = "/#delivery-history";
    back.textContent = "Back to Delivery Log";
    main.replaceChildren(heading, message, ...(navigation ? [navigation] : []), back);
    try { window.opener?.postMessage({type:"delivery-report-deleted"}, location.origin); } catch (_) { /* The report is already deleted. */ }
  } catch (error) {
    status.textContent = error.message;
    button.disabled = false;
  }
}

const deleteReportButton = document.querySelector("[data-delete-delivery-report]");
if (deleteReportButton) deleteReportButton.onclick = () => deleteDeliveryReport(deleteReportButton);

const emailReportButton = document.querySelector("[data-email-report]");
if (emailReportButton) {
  let approved, finished = false;
  const status = document.getElementById("report-email-status");
  async function post(action, body) {
    const response = await fetch(location.pathname + "/email/" + action, {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(body)
    });
    const result = await response.json();
    if (!response.ok) {
      if (response.status === 409 || response.status === 400) approved = null;
      throw new Error(result.error || "The delivery report email is unavailable.");
    }
    return result;
  }
  emailReportButton.onclick = async () => {
    emailReportButton.disabled = true;
    try {
      if (!approved) {
        status.textContent = "Checking customer email…";
        const preview = await post("preview", {});
        if (!confirm("Email this delivery report PDF to " + preview.rows[0].email + "?")) {
          status.textContent = "";
          return;
        }
        approved = {digest: preview.digest, request_key: Array.from(crypto.getRandomValues(new Uint8Array(16)), byte => byte.toString(16).padStart(2, "0")).join("")};
      }
      status.textContent = "Sending delivery report…";
      const result = await post("send", approved);
      if (result.sent?.length) status.textContent = "Delivery report accepted by the email server.";
      else if (result.queued?.length || result.not_attempted?.length) status.textContent = "Delivery report queued.";
      else status.textContent = result.issue || "Delivery could not be confirmed. Check the email queue.";
      finished = Boolean(result.sent?.length || result.queued?.length || result.uncertain?.length);
      if (result.failed?.length) approved = null;
    } catch (error) {
      status.textContent = error.message;
    } finally {
      emailReportButton.disabled = finished;
    }
  };
}
