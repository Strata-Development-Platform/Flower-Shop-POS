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
