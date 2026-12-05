"use strict";

function parseFloranextCategories(text, existing) {
  if (typeof text !== 'string' || text.length > 100000) throw new Error('The category snapshot is too large.');
  const lines = text.split(/\r?\n/).filter(line => line.trim() && !line.startsWith('Source:'));
  const records = lines.map(line => {
    const parts = line.split('|');
    if (parts.length !== 5 || !/^\d+$/.test(parts[0]) || (parts[1] && !/^\d+$/.test(parts[1])) || !/^[01]$/.test(parts[2]) || !/^\d+$/.test(parts[3]) || !parts[4].trim() || parts[4].trim().length > 100) throw new Error('The category snapshot has an invalid row.');
    return {source:parts[0], parent:parts[1], enabled:parts[2] === '1', name:parts[4].trim()};
  });
  const roots = records.filter(row => !row.parent);
  if (roots.length !== 1 || new Set(records.map(row => row.source)).size !== records.length) throw new Error('The category snapshot must have one root and unique category IDs.');
  const root = roots[0].source, existingIds = new Set(existing.map(row => row.id));
  const additions = records.filter(row => row.source !== root && !existingIds.has('fn-' + row.source)).map(row => ({
    id:'fn-' + row.source, name:row.name, enabled:row.enabled,
    parent_id:row.parent === root ? '' : 'fn-' + row.parent, parent:''}));
  const available = new Map([...existing, ...additions].map(row => [row.id, row]));
  if (additions.some(row => row.parent_id && !available.has(row.parent_id)) || existing.length + additions.length > 250) throw new Error('Check the category parents and the 250-category limit.');
  for (const row of additions) {
    const visited = new Set([row.id]);
    let parent = row.parent_id;
    while (parent) {
      if (visited.has(parent) || !available.has(parent)) throw new Error('Check the category parents for a loop or missing category.');
      visited.add(parent);
      parent = available.get(parent).parent_id || '';
    }
    row.parent = available.get(row.parent_id)?.name || '';
  }
  return additions;
}

function parseFloranextFrontPage(text) {
  if (typeof text !== 'string' || text.length > 100000) throw new Error('The front-page snapshot is too large.');
  const lines = text.split(/\r?\n/), rows = [], ids = new Set(), skus = new Set();
  for (const line of lines) {
    if (!line.trim()) break;
    if (line.startsWith('Floranext visible source controls')) continue;
    const parts = line.split('|');
    if (parts.length !== 6 || !/^\d+$/.test(parts[0]) || !parts[1].trim() || !['Show','Hide'].includes(parts[2]) || !/^\d{1,6}$/.test(parts[3]) || !/^\d+\.\d{2}$/.test(parts[4]) || !parts[5].trim()) throw new Error('The front-page snapshot has an invalid row.');
    const sku = parts[1].trim(), folded = sku.toLowerCase();
    if (ids.has(parts[0]) || skus.has(folded)) throw new Error('The front-page snapshot has duplicate product IDs or SKUs.');
    ids.add(parts[0]); skus.add(folded);
    rows.push({source_id:parts[0], sku, show:parts[2] === 'Show', position:parts[3], name:parts[5].trim()});
  }
  if (!rows.length) throw new Error('No front-page products were found.');
  return rows;
}

async function bindStorefrontSettings(panel) {
  const endpoint = "/api/admin/storefront";
  const tabs = [["shop", "Shop details"], ["delivery", "Locations & delivery"], ["catalog", "Products"], ["categories", "Categories"],
    ["addons", "Website add-ons"], ["frontpage", "Front page products"],
    ["content", "Pages & policies"], ["orders", "Website orders"], ["publishing", "Publish"]];
  let current = "shop", model, draft, dirty = false, busy = false;
  let search = "", catalogPage = 1, lookupVersion = 0;
  let orderStatus = "new", orderVersion = 0;
  const titles = {
    locations: "Location", areas: "Delivery area", collections: "Category", products: "Product",
    pages: "Page", gallery: "Gallery photo", sizes: "Size", redirects: "Old link", addon_groups: "Add-on group",
  };
  const help = "Save a draft to update the preview. Publish when you are ready to update the live website.";
  panel.innerHTML = `
    <section class="website-editor">
      <div class="bar"><h3>Website</h3><span class="sub" data-live-label></span></div>
      <div class="bar" aria-label="Website settings">${tabs.map(([key,label]) =>
        `<button type="button" class="secondary" data-website-tab="${key}">${label}</button>`).join("")}</div>
      <div data-website-fields></div>
      <div class="bar">
        <button type="button" data-website-save disabled>Save draft</button>
        <a data-website-preview href="${endpoint}/preview/" target="_blank" rel="noopener">Preview saved draft</a>
      </div>
      <p role="status" aria-live="polite"></p>
    </section>`;
  const fields = panel.querySelector("[data-website-fields]");
  const status = panel.querySelector('[role="status"]');
  const save = panel.querySelector("[data-website-save]");

  function updateActions() {
    panel.querySelector("[data-live-label]").textContent = !model ? "" :
      model.live_enabled ? "Storefront live" : "Storefront off";
    save.disabled = busy || !model || !dirty;
    const publish = panel.querySelector("[data-website-publish]");
    if (publish) publish.disabled = busy || dirty;
    const unpublish = panel.querySelector("[data-website-unpublish]");
    if (unpublish) unpublish.disabled = busy || dirty || !model.has_published;
    const activation = panel.querySelector("[data-website-activation]");
    if (activation) activation.disabled = busy || dirty || !model.enabled && (!model.hosting_available || !model.has_published);
    const hint = panel.querySelector("[data-save-hint]");
    if (hint) hint.hidden = !dirty;
  }

  function changed() {
    dirty = true;
    status.textContent = "Unsaved changes";
    updateActions();
  }

  function field(path, label, {area = false, type = "text", list = "", placeholder = "", options} = {}) {
    const data = get(path), attr = `data-website-value="${esc(path)}"`;
    if (type === "checkbox")
      return `<label><input type="checkbox" ${attr} ${data ? "checked" : ""}> ${label}</label>`;
    if (options) return `<label>${label}<select ${attr}>${options.map(([key, text]) =>
      `<option value="${esc(key)}"${key === data ? " selected" : ""}>${esc(text)}</option>`).join("")}</select></label>`;
    if (area) return `<label>${label}<textarea rows="4" ${attr}>${esc(data)}</textarea></label>`;
    return `<label>${label}<input ${attr} type="${type}" value="${esc(data)}"${list ? ` list="${list}"` : ""}${placeholder ? ` placeholder="${esc(placeholder)}"` : ""}${type === "number" ? ' min="0" step="0.01"' : ""}></label>`;
  }

  function get(path) {
    return path.split(".").reduce((object, key) => object?.[key], draft);
  }

  function prepareCategoryIds() {
    for (const row of draft.collections || []) {
      if (!row.id) row.id = crypto.randomUUID();
      if (row.enabled === undefined) row.enabled = true;
    }
    for (const row of draft.collections || []) {
      if (!row.parent_id && row.parent) {
        const matches = draft.collections.filter(c => c.name.toLowerCase() === row.parent.toLowerCase());
        if (matches.length === 1) row.parent_id = matches[0].id;
      }
    }
  }

  function set(path, value) {
    const keys = path.split("."), key = keys.pop();
    const parent = keys.length ? get(keys.join(".")) : draft;
    parent[key] = value;
  }

  function textFields(root, rows) {
    return `<div class="cols">${rows.map(([key, label, options]) => field(`${root}.${key}`, label, options)).join("")}</div>`;
  }

  function searchPreview(root, noun) {
    return `<details><summary>Google and sharing preview</summary>
      <p class="sub">We fill these in from the ${noun}. Change them only if you want different wording in search results or shared links.</p>
      ${textFields(root, [["seo_title", "Search title"], ["seo_description", "Search description", {area:true}]])}
      ${root === "shop" ? "" : field(`${root}.slug`, "Page link ending", {placeholder:"Automatically generated"})}</details>`;
  }

  function photoFields(root) {
    const name = get(`${root}.photo`);
    return `<div class="bar">${name ? `<img class="website-thumb" src="${endpoint}/photos/${encodeURIComponent(name)}" alt="">
      <button type="button" class="secondary" data-clear-web-photo="${root}">Remove photo</button>` : ""}
      <label>${name ? "Replace photo" : "Upload a photo"} <input type="file" accept="image/jpeg,image/png,image/webp"
        data-web-photo="${root}"></label></div>
      ${name ? field(`${root}.photo_alt`, "Describe the photo for visitors who cannot see it") : ""}`;
  }

  function productCard(row, item) {
    const title = row.title || item?.name || row.catalogName || row.sku || "Product";
    const price = item?.price == null ? "Price not set" :
      new Intl.NumberFormat("en-US", {style:"currency", currency:"USD"}).format(item.price / 100);
    const selected = row.category_ids || legacyCategoryIds(row);
    const categories = selected.map(id => draft.collections.find(category => category.id === id)?.name).filter(Boolean);
    const categoryText = categories.join(", ") || row.collection || "No category selected";
    const status = row.listed === false ? "Hidden from website" : "Shown on website";
    const availability = {available:"Available", "sold-out":"Sold out", call:"Call for availability"}[row.availability] || "Call for availability";
    const photo = row.photo ? `<img loading="lazy" class="website-product-card-photo" src="${endpoint}/photos/${encodeURIComponent(row.photo)}" alt="">` :
      '<span class="website-product-card-placeholder">No photo</span>';
    return `<span class="website-product-card">${photo}<span class="website-product-card-info">
      <strong>${esc(title)}</strong><span>${esc(price)}${row.sku ? ` · ${esc(row.sku)}` : ""}</span>
      <span>${esc(status)} · ${esc(availability)}${row.featured ? " · Front page" : ""}</span>
      <span>Categories: ${esc(categoryText)}</span>
      ${row.description ? `<span class="website-product-card-description">${esc(row.description)}</span>` : '<span>No description</span>'}
      ${row.sizes?.length ? `<span>${row.sizes.length} size option${row.sizes.length === 1 ? "" : "s"}</span>` : ""}
    </span></span>`;
  }

  function rowList(path, kind, render, empty) {
    const values = get(path) || [];
    return `${!values.length && empty ? `<p class="sub">${empty}</p>` : ""}${values.map((row, i) => {
      const key = `${path}.${i}`;
      const title = row.title || row.name || row.caption || (kind === "products" ? model.catalog[i]?.name || row.sku : row.old) || `${titles[kind]} ${i + 1}`;
      if (kind === "sizes") return `<div class="bar">${field(`${key}.name`, "Size name")}${field(`${key}.price`, "Price", {type:"number"})}
        <button type="button" class="secondary" data-web-delete="${key}">Remove size</button></div>`;
      return `<details class="website-item${kind === "products" ? " website-product-item" : ""}"${values.length === 1 ? " open" : ""} data-website-item="${esc(key)}">
        <summary>${kind === "products" ? productCard(row, model.catalog[i]) : esc(title)}</summary>
        ${render(key, row, i)}
        <button type="button" class="secondary" data-web-delete="${key}">Remove ${titles[kind].toLowerCase()} from website</button></details>`;
    }).join("")}${kind === "products" ? "" : `<button type="button" class="secondary" data-web-add="${path}">Add ${titles[kind].toLowerCase()}</button>`}`;
  }

  function showShop() {
    return `<h4>Shop details</h4>${textFields("shop", [
      ["name", "Shop name"], ["phone", "Public phone"], ["email", "Public email", {type:"email"}],
      ["headline", "Homepage headline"], ["intro", "Homepage welcome message", {area:true}],
      ["announcement", "Announcement or holiday notice"], ["order_url", "Online ordering link (optional)", {type:"url"}],
    ])}<h5>Website logo</h5><div class="bar">${get("shop.logo") ? `<img class="website-thumb" src="${endpoint}/photos/${encodeURIComponent(get("shop.logo"))}" alt="Current website logo"><button type="button" class="secondary" data-clear-web-logo>Remove logo</button>` : ""}
      <label>${get("shop.logo") ? "Replace logo" : "Upload logo"} <input type="file" accept="image/jpeg,image/png,image/webp" data-web-logo></label></div>
      <h5>Homepage photo</h5>${photoFields("shop")}
      <details><summary>Social links</summary>${textFields("shop", [["instagram", "Instagram", {type:"url"}],
        ["facebook", "Facebook", {type:"url"}], ["pinterest", "Pinterest", {type:"url"}]])}</details>
      ${searchPreview("shop", "shop details")}`;
  }

  function showDelivery() {
    return `<h4>Locations</h4>${rowList("locations", "locations", root =>
      textFields(root, [["name", "Location name"], ["phone", "Phone"], ["address", "Street address"],
        ["city", "City"], ["region", "State"], ["zip", "ZIP code"], ["hours", "Regular hours", {area:true}],
        ["special_hours", "Holiday and special hours", {area:true}], ["directions_url", "Directions link (optional)", {type:"url"}],
        ["description", "What visitors should know", {area:true}]]) + searchPreview(root, "location"),
      "Add each storefront or pickup location with its own hours and contact details.")}
      <h4>Delivery areas</h4>${field("shop.delivery", "Delivery instructions and policy", {area:true})}
      ${rowList("areas", "areas", root => textFields(root, [["name", "Town or neighborhood"], ["region", "State"],
        ["zips", "ZIP codes served"], ["description", "Delivery details for this area", {area:true}]]) + searchPreview(root, "delivery area"),
        "Add the communities you deliver to. Include specific local details for each area.")}`;
  }

  function showCatalog() {
    return `<h4>Products</h4>
      <p class="sub">Linked product names and base prices update when you edit the POS catalog. Website-specific names, photos, descriptions, sizes and other changes still need publishing.</p>
      <form class="bar" data-web-search><label>Find a POS product <input type="search" value="${esc(search)}"></label>
        <button type="submit" class="secondary">Search catalog</button></form><div data-web-results></div>
      <datalist id="website-collection-names">${draft.collections.map(row => `<option value="${esc(row.name)}"></option>`).join("")}</datalist>
      <datalist id="website-addon-groups">${(draft.addon_groups || []).map(row => `<option value="${esc(row.name)}"></option>`).join("")}</datalist>
      ${rowList("products", "products", () => '<div data-product-fields></div>', "Search your catalog to add the products you want to show online.")}`;
  }

  function productFields(root, row, i) {
    const item = model.catalog[i];
    return `<p class="sub">${item ? `${esc(item.name)} · ${esc(item.sku || "")} · ${item.price === null ? "Call for price" :
      esc(new Intl.NumberFormat("en-US", {style:"currency", currency:"USD"}).format(item.price / 100))}`
      : row.catalogName ? esc(row.catalogName) : "This item may have been removed from the POS catalog."}</p>
      ${textFields(root, [["title", "Website name (optional)"], ["subtitle", "Short caption"],
        ["description", "Product description", {area:true}], ["collection", "Primary category", {list:"website-collection-names"}],
        ["additional_collections", "Additional categories (one per line)", {area:true}],
        ["availability", "Availability", {options:[["call","Call for availability"], ["available","Available"], ["sold-out","Sold out"]]}],
        ["order_url", "Product ordering link (optional)", {type:"url"}]])}
      ${categoryChoices(root, row)}
      <div class="bar">${field(`${root}.listed`, "Show on the website", {type:"checkbox"})}
      ${field(`${root}.featured`, "Feature on the homepage", {type:"checkbox"})}</div>
      ${field(`${root}.featured_position`, "Homepage position (optional; lower numbers first)")}
      ${addonChoices(root, row, i)}
      ${photoFields(root)}
      <details><summary>Sizes and prices</summary>${rowList(`${root}.sizes`, "sizes")}</details>${searchPreview(root, "product details")}`;
  }

  // Avoid building every category and add-on checkbox for hundreds of closed cards.
  function expandProduct(item) {
    const slot = item.querySelector(":scope > [data-product-fields]");
    if (!item.open || !slot || slot.childElementCount) return;
    const root = item.dataset.websiteItem;
    slot.innerHTML = productFields(root, get(root), Number(root.split(".")[1]));
  }
  fields.addEventListener("toggle", event => {
    if (event.target.matches(".website-product-item") && fields.contains(event.target)) expandProduct(event.target);
  }, true);

  function categoryChoices(root, row) {
    const selected = row.category_ids || legacyCategoryIds(row);
    return `<details><summary>Choose categories</summary><p class="sub">Select every category this product belongs in.</p>
      ${draft.collections.map(category => `<label><input type="checkbox" data-category-path="${esc(root)}" data-category-id="${esc(category.id)}" ${selected.includes(category.id) ? "checked" : ""}> ${esc(category.parent ? category.parent + " / " : "")}${esc(category.name)}${draft.collections.filter(c => c.name.toLowerCase() === category.name.toLowerCase()).length > 1 ? " · " + esc(category.id.slice(-8)) : ""}${category.enabled === false ? " (hidden)" : ""}</label>`).join("") || "<p>Add categories in Categories first.</p>"}</details>`;
  }

  function legacyCategoryIds(row) {
    const names = [row.collection || "", ...(row.additional_collections || "").split("\n")].map(s => s.trim().toLowerCase()).filter(Boolean);
    return names.flatMap(name => {
      const matches = draft.collections.filter(c => c.name.toLowerCase() === name);
      return matches.length === 1 ? [matches[0].id] : [];
    });
  }

  function showAddons() {
    return `<h4>Website add-ons</h4><p class="sub">Group optional extras to offer with website products.</p>${rowList("addon_groups", "addon_groups", (root, row) =>
        field(`${root}.name`, "Group name") + addonChoices(root, row, -1, true),
        "Create a group once, then assign it to products in Products.")}`;
  }

  function showCategories() {
    return `<h4>Categories and sub-categories</h4><p class="sub">Import a Floranext category snapshot or add categories below. Review and publish when ready.</p>
      <label>Import Floranext category snapshot <input type="file" accept=".txt,text/plain" data-category-import></label>
      <datalist id="website-collection-names">${draft.collections.map(row => `<option value="${esc(row.name)}"></option>`).join("")}</datalist>
      ${rowList("collections", "collections", (root, row) => textFields(root,
        [["name", "Category name"], ["description", "Category description", {area:true}]]) + field(`${root}.enabled`, "Show on website", {type:"checkbox"}) + field(`${root}.parent_id`, "Parent category (optional)", {options:[["", "None"], ...draft.collections.filter(c => c.id !== row.id).map(c => [c.id, `${c.parent ? c.parent + " / " : ""}${c.name}${draft.collections.filter(other => other.name.toLowerCase() === c.name.toLowerCase()).length > 1 ? " · " + c.id.slice(-8) : ""}`])]}) + "<h5>Homepage collection photo (optional)</h5>" + photoFields(root) + searchPreview(root, "category"),
        "Add categories and sub-categories for occasions, seasons, plants, or sympathy flowers. Products without a website category use their POS category.")}`;
  }

  function showFrontPage() {
    return `<h4>Front page products</h4><p class="sub">Select products to display and choose a fixed or random order.</p>
      <label>Import Floranext front-page selections <input type="file" accept=".txt,text/plain" data-frontpage-import></label>
      <p class="sub">Products must first be added to the website. Unmatched products will be reported.</p>
      ${field("shop.featured_order", "Display order", {options:[["manual", "Set order"], ["random", "Random"]]})}
      ${draft.products.map((row, i) => `<div class="panel"><strong>${esc(row.title || model.catalog[i]?.name || row.catalogName || row.sku)}</strong>
        ${field(`products.${i}.featured`, "Show on front page", {type:"checkbox"})}
        ${field(`products.${i}.featured_position`, "Position (lower numbers first)")}</div>`).join("") || "<p>Add products to the website first.</p>"}`;
  }

  function addonChoices(root, row, index, group = false) {
    const selected = (row.addon_skus || "").split("\n").map(s => s.trim()).filter(Boolean);
    const choices = draft.products.map((product, i) => ({product, i, item: model.catalog[i]}))
      .filter(({product, i}) => i !== index && product.sku && product.listed !== false);
    const available = new Set(choices.map(({product}) => product.sku.toLowerCase()));
    const missing = selected.filter(sku => !available.has(sku.toLowerCase()));
    return `<details><summary>Suggested add-ons</summary>
      <p class="sub">Choose products already added to the website. Each extra is charged separately.</p>
      ${group ? "" : field(`${root}.addon_group`, "Reusable group (optional)", {list:"website-addon-groups"}) +
        field(`${root}.addon_label`, "Add-on heading (optional)", {placeholder:"Group name or Add something extra"})}
      ${choices.map(({product, item}) => `<label><input type="checkbox" data-addon-path="${esc(root)}" data-addon-sku="${esc(product.sku)}" ${selected.some(sku => sku.toLowerCase() === product.sku.toLowerCase()) ? "checked" : ""}> ${esc(product.title || item?.name || product.catalogName || product.sku)}</label>`).join("") || "<p>Add another product to the website to offer it as an extra.</p>"}
      ${missing.map(sku => `<label><input type="checkbox" data-addon-path="${esc(root)}" data-addon-sku="${esc(sku)}" checked> ${esc(sku)} (unavailable; uncheck to remove)</label>`).join("")}</details>`;
  }

  function showPages() {
    return `<h4>Pages</h4>${field("shop.about", "About the shop", {area:true})}
      ${rowList("pages", "pages", root => textFields(root, [
        ["title", "Page title"], ["description", "Page text", {area:true}], ["link_url", "Button link (optional)", {type:"url"}],
        ["link_label", "Button label (optional)"],
      ]) + photoFields(root) + '<h5>Photo gallery</h5>' +
        rowList(root + ".gallery", "gallery", key => photoFields(key) + field(key + ".caption", "Caption or staff name"),
          "Add wedding photos or staff portraits. Select a photo to view it full size on the website.") +
        searchPreview(root, "page text"), "Add pages for weddings, your team, or other shop services.")}
      <h4>Policies</h4>${textFields("shop", [["substitutions", "Substitutions", {area:true}],
        ["returns", "Returns and satisfaction guarantee", {area:true}], ["privacy", "Privacy", {area:true}]])}`;
  }

  function showPublish() {
    return `<h4>Publish your website</h4>
      ${field("shop.website_url", "Public website address", {type:"url", placeholder:"https://www.yourflowershop.com"})}
      <p class="sub">Use the address customers will visit. We create page links, search descriptions, and a sitemap automatically.</p>
      <p class="sub" data-save-hint hidden>Save your changes before publishing.</p>
      <div class="bar"><button type="button" data-website-publish>Publish saved draft</button>
        <button type="button" class="secondary" data-website-unpublish>Unpublish</button></div>
      ${model.has_published ? `<p class="sub">Last published ${esc(dateTimeLabel(model.published_at, true))}.</p>` : ""}
      <p class="sub">Assigned design: ${esc(model.design)}</p>
      <h4>Hosted storefront</h4>
      <p class="sub">${model.live_enabled ? "Customers see the website at the shop’s domain. Staff open the POS at /pos." :
        "Leave this off if you already use a storefront. Publish a saved draft and enable the storefront when you’re ready to use this one."}</p>
      ${!model.hosting_available ? '<p class="sub">Hosted storefronts are unavailable on this installation. Contact your hosting provider if you want to use this feature.</p>' : ""}
      <div class="bar"><button type="button" data-website-activation>
        ${model.enabled ? "Turn off hosted storefront" : "Enable hosted storefront"}</button>
        ${model.live_enabled ? '<a href="/" target="_blank" rel="noopener">View live website</a> <a href="/pos">Open POS</a>' : ""}
      </div>
      <details><summary>Keep links from a previous website</summary><p class="sub">Ask your website host for help with old page links. Enter the old path and its new page path.</p>
      ${rowList("redirects", "redirects", root => textFields(root, [["old", "Old page path", {placeholder:"/old-arrangement.html"}],
        ["new", "New page path", {placeholder:"/products/new-arrangement/"}]]))}</details>`;
  }

  function showOrders() {
    return `<h4>Website orders</h4>
      <p class="sub">Review the requested delivery or pickup details before creating a POS draft.</p>
      <div class="bar"><label>Show <select data-website-order-status>
      ${[["new","New"], ["draft","Draft created"], ["closed","Closed"]].map(([key,label]) =>
        `<option value="${key}"${key === orderStatus ? " selected" : ""}>${label}</option>`).join("")}
      </select></label><button type="button" class="secondary" data-refresh-website-orders>Refresh</button></div>
      <div data-website-orders></div><details><summary>Review card-payment stock holds</summary>
      <p class="sub">Unresolved payments keep stock reserved. Reconcile the payment before releasing its hold.</p>
      <button type="button" class="secondary" data-refresh-stock-holds>Refresh holds</button><div data-stock-holds></div></details>`;
  }

  async function loadStockHolds() {
    const target = fields.querySelector("[data-stock-holds]");
    if (!target) return;
    target.textContent = "Loading stock holds…";
    try {
      const data = await jget(`${endpoint}/stock-holds`);
      if (!target.isConnected) return;
      target.innerHTML = data.rows.map(row => `<p>Reference ${esc(row.reference)} · ${esc(row.payment_status)} · ${esc(row.created_at)}
        ${row.can_release ? `<button type="button" class="secondary" data-stock-release="${esc(row.reference)}">Release hold</button>` : "Reconcile payment first"}</p>`).join("") || "<p>No card-payment stock holds.</p>";
      target.querySelectorAll("[data-stock-release]").forEach(button => button.onclick = async () => {
        if (!confirm("Release this stock hold? The items will become available for other orders.")) return;
        button.disabled = true;
        try {
          await jpost(`${endpoint}/stock-holds/${encodeURIComponent(button.dataset.stockRelease)}/release`, {});
          await loadStockHolds();
        } catch (error) { target.textContent = error.message; }
      });
    } catch (error) { if (target.isConnected) target.textContent = error.message; }
  }

  async function loadOrders() {
    const target = fields.querySelector("[data-website-orders]");
    if (!target) return;
    const version = ++orderVersion;
    target.textContent = "Loading website orders…";
    try {
      const data = await jget(`${endpoint}/requests?status=${orderStatus}`);
      if (!target.isConnected || version !== orderVersion) return;
      const currency = new Intl.NumberFormat("en-US", {style:"currency", currency:"USD"});
      target.innerHTML = data.rows.map(row => {
        const details = row.details;
        return `<article class="website-order"><h5>${esc(details.name)} · ${esc(row.request_key.slice(0, 12).toUpperCase())}</h5>
        <p>${esc(details.fulfillment === "delivery" ? "Delivery" : "Pickup")} · ${esc(details.date)} ${esc(details.time || "")}</p>
        <p>${esc(details.email)} · ${esc(details.phone)} · ${esc(details.billing_address)}</p>
        ${details.address ? `<p>Recipient: ${esc(details.recipient)} · ${esc(details.recipient_phone)} · ${esc(details.address)}</p>` : ""}
        <ul>${details.items.map(item => `<li>${item.quantity} × ${esc(item.name)} ${esc(item.variant)} · ${currency.format(item.unit_cents / 100)}</li>`).join("")}</ul>
        <p>Product subtotal ${currency.format(details.subtotal_cents / 100)}</p>
        ${row.stock_held ? `<p>Counted stock is reserved for this request${row.status === "draft" ? " until the POS draft is completed or deleted" : " until it is closed or the POS draft is completed"}.</p>` : ""}
        ${details.message ? `<p>Card message: ${esc(details.message)}</p>` : ""}
        ${details.instructions ? `<p>Instructions: ${esc(details.instructions)}</p>` : ""}
        ${row.status === "new" ? `<div class="bar">
          <button type="button" data-website-review="draft" data-request-key="${esc(row.request_key)}">Create POS draft</button>
          <button type="button" class="secondary" data-website-review="close" data-request-key="${esc(row.request_key)}">Close request</button>
        </div>` : ""}
        ${row.order_id ? `<p><a href="/pos?register-ticket=${encodeURIComponent(row.order_id)}">Open POS draft</a></p>` : ""}</article>`;
      }).join("") || "<p>No website orders in this view.</p>";
    } catch (error) {
      if (target.isConnected) target.textContent = error.message;
    }
  }

  async function reviewRequest(button) {
    if (button.dataset.websiteReview === "close" && !confirm("Close this website order request?")) return;
    button.disabled = true;
    try {
      const reviewed = await jpost(`${endpoint}/requests/${encodeURIComponent(button.dataset.requestKey)}`,
        {action:button.dataset.websiteReview});
      if (reviewed.order_id) {
        orderStatus = "draft";
        draw();
        status.textContent = "POS draft created. Open it to confirm totals and payment.";
      } else {
        await loadOrders();
        status.textContent = "Order request closed.";
      }
    } catch (error) {
      status.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  }

  function draw(focusPath) {
    const openRows = new Set([...fields.querySelectorAll("[data-website-item][open]")].map(el => el.dataset.websiteItem));
    panel.querySelectorAll("[data-website-tab]").forEach(button => button.setAttribute("aria-pressed", String(button.dataset.websiteTab === current)));
    fields.innerHTML = ({shop:showShop, delivery:showDelivery, catalog:showCatalog, categories:showCategories, addons:showAddons, frontpage:showFrontPage, content:showPages,
      orders:showOrders, publishing:showPublish})[current]();
    for (const item of fields.querySelectorAll("[data-website-item]")) {
      if (openRows.has(item.dataset.websiteItem) || item.dataset.websiteItem === focusPath ||
          focusPath?.startsWith?.(item.dataset.websiteItem + ".")) item.open = true;
      if (item.classList.contains("website-product-item")) expandProduct(item);
    }
    if (current === "catalog") lookupCatalog();
    if (current === "orders") { loadOrders(); loadStockHolds(); }
    updateActions();
  }

  async function lookupCatalog() {
    const target = fields.querySelector("[data-web-results]");
    if (!target) return;
    const version = ++lookupVersion;
    target.textContent = "Finding products…";
    try {
      const data = await jget("/api/catalog?" + new URLSearchParams({q:search, page:catalogPage}));
      if (version !== lookupVersion || !target.isConnected) return;
      target.innerHTML = data.rows.map((product, index) => {
        const found = draft.products.some(row => row.sku === (product.sku || "") && row.fn_id === (product.fn_id || ""));
        return `<div class="bar"><span>${esc(product.name || product.sku)}${product.sku ? ` · ${esc(product.sku)}` : ""}</span>
          <button type="button" class="secondary" data-catalog-choice="${index}" ${found || !(product.sku || product.fn_id) ? "disabled" : ""}>${found ? "Added" : "Add"}</button></div>`;
      }).join("") || '<p>No products found.</p>';
      if (data.total > data.pageSize) target.insertAdjacentHTML("beforeend", `<div class="bar">
        <button type="button" class="secondary" data-web-page="${data.page - 1}" ${data.page === 1 ? "disabled" : ""}>Previous</button>
        <button type="button" class="secondary" data-web-page="${data.page + 1}" ${data.page * data.pageSize >= data.total ? "disabled" : ""}>Next</button></div>`);
      target.querySelectorAll("[data-catalog-choice]").forEach(button => {
        button.onclick = () => {
          const product = data.rows[Number(button.dataset.catalogChoice)];
          draft.products.push({sku:product.sku || "", fn_id:product.fn_id || "", catalogName:product.name,
            listed:true, featured:false, availability:"call", sizes:[]});
          model.catalog.push({name:product.name, sku:product.sku || "", price:product.price == null ? null : Math.round(Number(product.price) * 100)});
          changed();
          draw(`products.${draft.products.length - 1}`);
        };
      });
    } catch (error) {
      if (target.isConnected) target.textContent = error.message;
    }
  }

  async function commit(action) {
    if (busy || !model) return;
    busy = true;
    updateActions();
    const snapshot = JSON.stringify(draft);
    try {
      const revision = model.revision;
      const activation = action === "enable" || action === "disable";
      const next = action === "save"
        ? await jpost(endpoint, {revision, draft}, "PUT")
        : await jpost(`${endpoint}/${activation ? "activation" : action}`,
          activation ? {revision, enabled:action === "enable"} : {revision});
      model = next;
      if (JSON.stringify(draft) === snapshot) {
        draft = next.draft;
        dirty = false;
        draw();
      }
      status.textContent = dirty ? "Saved. You have more unsaved changes." :
        ({save:"Draft saved. Preview it before publishing.",
          publish:model.live_enabled ? "Live website updated." : "Website published. Enable the hosted storefront when you’re ready to go live.",
          unpublish:"Website unpublished.",
          enable:"Storefront enabled. Staff can open the POS at /pos.",
          disable:"Storefront turned off. The POS is back at the usual address."})[action];
    } catch (error) {
      status.textContent = error.message;
    } finally {
      busy = false;
      updateActions();
    }
  }

  fields.oninput = event => {
    const categoryPath = event.target.dataset.categoryPath;
    if (categoryPath) {
      const row = get(categoryPath), id = event.target.dataset.categoryId;
      const items = (row.category_ids || legacyCategoryIds(row)).filter(value => value !== id);
      if (event.target.checked) items.push(id);
      row.category_ids = items;
      changed();
      draw(categoryPath);
      return;
    }
    const addonPath = event.target.dataset.addonPath;
    if (addonPath) {
      const row = get(addonPath), sku = event.target.dataset.addonSku;
      const items = (row.addon_skus || "").split("\n").map(s => s.trim()).filter(Boolean)
        .filter(value => value.toLowerCase() !== sku.toLowerCase());
      if (event.target.checked) items.push(sku);
      row.addon_skus = items.join("\n");
      changed();
      return;
    }
    const path = event.target.dataset.websiteValue;
    if (!path) return;
    set(path, event.target.type === "checkbox" ? event.target.checked : event.target.value);
    if (/^products\.\d+\.(collection|additional_collections)$/.test(path)) {
      delete get(path.slice(0, path.lastIndexOf('.'))).category_ids;
    }
    if (path.endsWith('.parent_id')) {
      const row = get(path.slice(0, -10));
      row.parent = draft.collections.find(c => c.id === row.parent_id)?.name || '';
    }
    const productMatch = /^products\.(\d+)\./.exec(path);
    if (productMatch) {
      const index = Number(productMatch[1]);
      const summary = fields.querySelector(`[data-website-item="products.${index}"] > summary`);
      if (summary) summary.innerHTML = productCard(draft.products[index], model.catalog[index]);
    }
    changed();
  };
  fields.onchange = async event => {
    if (event.target.matches('[data-frontpage-import]') && event.target.files[0]) {
      const input = event.target;
      try {
        const rows = parseFloranextFrontPage(await input.files[0].text());
        const missing = [], matched = [];
        for (const [sequence, source] of rows.entries()) {
          const matches = draft.products.filter(item => item.sku?.toLowerCase() === source.sku.toLowerCase());
          if (matches.length !== 1 || (/^\d+$/.test(matches[0].fn_id || '') && matches[0].fn_id !== source.source_id)) missing.push(source.sku);
          else matched.push({item:matches[0], source, sequence});
        }
        for (const {item, source, sequence} of matched) {
          item.featured = source.show;
          item.featured_position = source.position;
          item.featured_sequence = String(sequence + 1);
        }
        if (matched.length) { changed(); draw(); }
        status.textContent = `Matched ${matched.length} front-page products.${missing.length ? ' Add or verify these products: ' + missing.join(', ') + '.' : ''}${matched.length ? ' Save the draft to keep the changes.' : ''}`;
      } catch (error) { status.textContent = error.message || 'Could not read the front-page snapshot.'; }
      finally { input.value = ''; }
      return;
    }
    if (event.target.matches('[data-category-import]') && event.target.files[0]) {
      const input = event.target;
      try {
        const additions = parseFloranextCategories(await input.files[0].text(), draft.collections);
        draft.collections.push(...additions);
        if (additions.length) { changed(); draw(); }
        status.textContent = additions.length ? `Added ${additions.length} categories. Save the draft to keep them.` : 'Those categories are already in this draft.';
      } catch (error) { status.textContent = error.message || 'Could not read the category snapshot.'; }
      finally { input.value = ''; }
      return;
    }
    if (event.target.matches("[data-website-order-status]")) {
      orderStatus = event.target.value;
      loadOrders();
      return;
    }
    if (event.target.hasAttribute("data-web-logo") && event.target.files[0]) {
      const input = event.target; input.disabled = true; status.textContent = "Uploading logo…";
      try {
        const response = await fetch(endpoint + "/photos", {method:"POST", body:input.files[0], headers:staffLocationHeaders()});
        const result = await response.json();
        if (!response.ok || !result.photo) throw new Error(result.error || result.detail || "The logo could not be uploaded.");
        set("shop.logo", result.photo); changed(); draw("shop");
      } catch (error) { status.textContent = error.message; } finally { input.disabled = false; }
      return;
    }
    const path = event.target.dataset.webPhoto;
    if (!path || !event.target.files[0]) return;
    const file = event.target.files[0];
    event.target.disabled = true;
    const target = get(path);
    status.textContent = "Uploading photo…";
    try {
      const response = await fetch(endpoint + "/photos", {method:"POST", body:file, headers:staffLocationHeaders()});
      const result = await response.json();
      if (!response.ok || !result.photo) throw new Error(result.error || result.detail || "The photo could not be uploaded.");
      if (get(path) !== target) return;
      target.photo = result.photo;
      changed();
      draw(path);
    } catch (error) {
      status.textContent = error.message;
    } finally {
      event.target.disabled = false;
    }
  };
  fields.onsubmit = event => {
    if (!event.target.matches("[data-web-search]")) return;
    event.preventDefault();
    search = event.target.querySelector("input").value.trim();
    catalogPage = 1;
    lookupCatalog();
  };
  fields.onclick = event => {
    const button = event.target.closest("button");
    if (!button || button.disabled) return;
    if (button.matches("[data-refresh-website-orders]")) { loadOrders(); return; }
    if (button.matches("[data-refresh-stock-holds]")) { loadStockHolds(); return; }
    if (button.dataset.websiteReview) { reviewRequest(button); return; }
    const {webAdd, webDelete, clearWebPhoto, webPage} = button.dataset;
    if (webPage !== undefined) { catalogPage = Number(webPage); lookupCatalog(); return; }
    if (webAdd) {
      if (!get(webAdd)) set(webAdd, []);
      get(webAdd).push(webAdd === 'collections' ? {id:crypto.randomUUID(), name:'', enabled:true} : {});
      changed(); draw(`${webAdd}.${get(webAdd).length - 1}`);
    } else if (webDelete) {
      const pieces = webDelete.split(".");
      const index = Number(pieces.pop()), key = pieces.join(".");
      get(key).splice(index, 1);
      if (key === "products") model.catalog.splice(index, 1);
      changed(); draw();
    } else if (button.hasAttribute("data-clear-web-logo")) {
      set("shop.logo", ""); changed(); draw("shop");
    } else if (clearWebPhoto) {
      set(`${clearWebPhoto}.photo`, "");
      changed(); draw(clearWebPhoto);
    } else if (button.matches("[data-website-publish]")) {
      commit("publish");
    } else if (button.matches("[data-website-activation]")) {
      if (model.enabled && confirm("Turn off the hosted storefront? Public catalog and checkout will close.")) {
        commit("disable");
      } else if (!model.enabled && confirm("Enable the hosted storefront? The shop’s domain will open the website, and staff will use /pos.")) {
        commit("enable");
      }
    } else if (button.matches("[data-website-unpublish]") && confirm("Unpublish the website? This also turns off the hosted storefront.")) {
      commit("unpublish");
    }
  };

  for (const button of panel.querySelectorAll("[data-website-tab]")) button.onclick = () => {
    if (!model) return;
    current = button.dataset.websiteTab;
    draw();
  };
  save.onclick = () => commit("save");

  try {
    model = await jget(endpoint);
    draft = model.draft;
    prepareCategoryIds();
    draw();
    status.textContent = help;
  } catch (error) {
    status.textContent = error.message;
  }
  updateActions();
}


