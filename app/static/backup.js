"use strict";

async function bindBackupSettings(panel) {
  const endpoint = "/api/admin/backup";
  const categoryFields = (categories, checked) => categories.map(category => `
    <label class="backup-choice">
      <input type="checkbox" name="category" value="${esc(category.id)}" ${checked ? "checked" : ""}>
      <span><strong>${esc(category.label)}</strong><small>${esc(category.description)}</small></span>
    </label>`).join("");

  let categories;
  try {
    ({categories} = await jget(endpoint));
  } catch (error) {
    panel.querySelector("[role=status]").textContent = error.message;
    return;
  }
  panel.innerHTML = `
    <section><h3>Download a backup</h3>
      <p>Choose what to include. Backup ZIPs may contain private customer, financial, and staff information.</p>
      <form method="get" action="${endpoint}/download">
        <fieldset><legend>Backup categories</legend>${categoryFields(categories, true)}</fieldset>
        <div class="bar"><button type="submit">Download backup ZIP</button></div>
      </form>
    </section>
    <section><h3>Restore from a backup</h3>
      <p>Choose a POS backup ZIP to see which categories it contains. Restoring replaces the selected categories with the data in the ZIP.</p>
      <form data-restore>
        <div class="bar">
          <label>Backup ZIP <input type="file" accept=".zip,application/zip" required></label>
          <button type="button" data-review>Preview backup</button>
        </div>
        <div data-preview hidden>
          <p data-created></p>
          <fieldset><legend>Categories to replace</legend><div data-categories></div></fieldset>
          <div class="bar"><label><input name="confirm" type="checkbox" required> Replace the selected categories</label></div>
          <div class="bar"><button type="submit">Restore selected categories</button></div>
        </div>
        <p role="status" aria-live="polite"></p>
        <a data-sign-in href="/login" hidden>Sign in</a>
      </form>
    </section>`;

  const download = panel.querySelector("form");
  download.onsubmit = event => {
    if (!new FormData(download).has("category")) {
      event.preventDefault();
      toast("Choose at least one backup category.", false);
    }
  };
  const form = panel.querySelector("[data-restore]");
  const file = form.querySelector("input[type=file]");
  const review = form.querySelector("[data-review]");
  const preview = form.querySelector("[data-preview]");
  const status = form.querySelector("[role=status]");
  const submit = form.querySelector("button[type=submit]");
  let digest;

  async function upload(path, headers = {}) {
    const response = await fetch(endpoint + path, {
      method: "POST",
      headers: {"Content-Type": "application/zip", ...staffLocationHeaders(), ...headers},
      body: file.files[0],
    });
    if (response.redirected) throw new Error("Sign in again to continue.");
    const result = await response.json().catch(() => null);
    if (!response.ok || !result) {
      throw new Error(result?.error || result?.detail || "The POS could not read this backup.");
    }
    return result;
  }

  file.onchange = () => {
    digest = null;
    preview.hidden = true;
    form.elements.confirm.checked = false;
    status.textContent = "";
  };

  review.onclick = async () => {
    if (!file.reportValidity()) return;
    digest = null;
    preview.hidden = true;
    form.elements.confirm.checked = false;
    status.textContent = "Reading backup…";
    file.disabled = review.disabled = true;
    try {
      const result = await upload("/preview");
      digest = result.digest;
      const created = dateTimeLabel(result.created_at, true);
      form.querySelector("[data-created]").textContent = `Backup created ${created}.`;
      form.querySelector("[data-categories]").innerHTML = categoryFields(result.categories, false);
      preview.hidden = false;
      status.textContent = "Choose the categories to restore.";
    } catch (error) {
      status.textContent = error.message;
    } finally {
      file.disabled = review.disabled = false;
    }
  };

  form.onsubmit = async event => {
    event.preventDefault();
    const selection = new FormData(form).getAll("category");
    if (!digest || !selection.length) {
      status.textContent = "Preview a backup and choose at least one category.";
      return;
    }
    if (!form.elements.confirm.checked) return;
    const query = new URLSearchParams();
    for (const category of selection) query.append("category", category);
    file.disabled = review.disabled = submit.disabled = true;
    status.textContent = "Restoring the selected categories…";
    try {
      const result = await upload(`/restore?${query}`, {"X-POS-Backup-Digest": digest, "X-POS-Restore": "replace"});
      form.reset();
      file.onchange();
      status.textContent = "Restore complete.";
      const count = result.email_needs_review;
      if (count) {
        status.textContent += ` ${count} ${count === 1 ? "email needs" : "emails need"} review. Verify prior delivery before sending again.`;
      }
      if (result.sign_in) {
        status.textContent += " Sign in again to continue.";
        form.querySelector("[data-sign-in]").hidden = false;
      }
    } catch (error) {
      status.textContent = error.message;
    } finally {
      file.disabled = review.disabled = submit.disabled = false;
    }
  };
}
