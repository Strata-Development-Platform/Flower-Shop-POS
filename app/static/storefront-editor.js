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

function readWebsiteTable(text, keys) {
  const lines = text.replace(/^\uFEFF/, "").split(/\r?\n/).filter(line => line.trim());
  if (lines.shift()?.trim().toLowerCase() !== keys.join("\t") || !lines.length)
    throw new Error("Use a tab-separated file with a header row of " + keys.join(", ") + " and at least one data row.");
  return lines.map((line, i) => {
    const cells = line.split("\t").map(value => value.trim());
    if (cells.length !== keys.length || cells.some(value => !value)) throw new Error("Check row " + (i + 2));
    return Object.fromEntries(keys.map((key, index) => [key, cells[index]]));
  });
}

function mergeWebsiteAreas(text, areas, redirects) {
  const rows = readWebsiteTable(text, ["kind","name","region","slug","old"]);
  const additions = [], links = [];
  const known = new Map(areas.map(row => [row.slug, row]));
  const existing = new Map(redirects.map(row => [row.old, row.new]));
  for (const {kind,name,region,slug,old} of rows) {
    if (!["town","facility","zip"].includes(kind) || !/^[a-z0-9]+(-[a-z0-9]+)*$/.test(slug) ||
        !/^\/[a-zA-Z0-9_-]+([./][a-zA-Z0-9_-]+)*\/?$/.test(old)) throw new Error("Check delivery row " + name);
    const target = "/delivery/" + slug + "/";
    if (known.has(slug) && (known.get(slug).name !== name || known.get(slug).region !== region ||
        (known.get(slug).kind || "town") !== kind)) throw new Error("Conflicting delivery page " + slug);
    if (existing.has(old) && existing.get(old) !== target) throw new Error("Conflicting destination for " + old);
    if (!known.has(slug)) {
      const area = {kind,name,region,slug,zips:kind === "zip" ? name : ""};
      known.set(slug, area);
      additions.push(area);
    }
    if (!existing.has(old)) { existing.set(old, target); links.push({old,new:target}); }
  }
  if (areas.length + additions.length > 250 || redirects.length + links.length > 3000) throw new Error("Too many delivery pages or old links.");
  return {additions,links};
}

// Import editorial content only. Keep private configuration, products and redirects out of the file.
async function localStorefrontDraft(draft, pack, upload) {
  if (!draft.shop.website_url || pack?.format !== "local-florist-v1" || pack.origin !== draft.shop.website_url)
    throw new Error("Choose a local profile for this exact website address.");
  const next = JSON.parse(JSON.stringify(draft)), pictures = [];
  function copy(row, input, allowed) {
    for (const key of allowed.split(" ")) {
      if (!Object.hasOwn(input, key)) continue;
      if (typeof input[key] !== "string") throw new Error("Expected plain text in the local profile.");
      row[key] = input[key];
    }
  }
  copy(next.shop, pack.shop, "local_intro local_links headline intro bloom_heading bloom_button seo_title seo_description");
  if (pack.shop.campaign_tracking === true) next.shop.campaign_tracking = true;
  for (const section of ["locations", "areas", "pages"]) {
    const rows = pack[section] || [];
    if (!Array.isArray(rows) || rows.length > 100 || new Set(rows.map(x => x.slug)).size !== rows.length)
      throw new Error("Check the local profile entries.");
    for (const input of rows) {
      if (!/^[a-z0-9]+(-[a-z0-9]+)*$/.test(input.slug || "")) throw new Error("Check the page link endings.");
      let row = next[section].find(x => x.slug === input.slug);
      if (section === "pages" && !row) {
        row = {slug:input.slug, gallery:[], link_url:"", link_label:"", photo:"", photo_alt:"", seo_title:"", seo_description:""};
        next.pages.push(row);
      }
      if (!row || (section === "locations" && (row.zip !== input.zip || row.address !== input.address)))
        throw new Error("Check the website entry for " + input.slug + " before importing.");
      copy(row, input, "description seo_title seo_description");
      if (section === "locations") {
        copy(row, input, "weekly_hours delivery_slug");
        if (input.pictures?.length) {
          if (input.pictures.length > 6) throw new Error("Use up to six photos per shop.");
          pictures.push([row, input.pictures]);
        }
      } else if (section === "areas") {
        copy(row, input, "collection_id zips questions local_links");
      } else {
        if (row.title && row.title !== input.title) throw new Error("Another page uses " + input.slug);
        copy(row, input, "title local_links");
        if (Object.hasOwn(input, "description")) delete row.description_html;
      }
    }
  }
  for (const [place, photos] of pictures) {
    const result = [];
    for (const photo of photos) {
      if (!photo.alt || typeof photo.alt !== "string" || typeof photo.webp !== "string")
        throw new Error("Check shop photos and descriptions.");
      const blob = new Blob([Uint8Array.from(atob(photo.webp), c => c.charCodeAt(0))], {type:"image/webp"});
      result.push({photo:await upload(blob), photo_alt:photo.alt});
    }
    Object.assign(place, result[0]);
    const known = new Set((place.gallery || []).map(row => row.photo));
    place.gallery = [...(place.gallery || []), ...result.slice(1).filter(row => !known.has(row.photo))];
  }
  return next;
}

async function bindStorefrontSettings(panel, focusProduct = null) {
  const endpoint = "/api/admin/storefront";
  const tabs = [["shop", "Shop details"], ["banners", "Seasonal banners"], ["delivery", "Locations & delivery"], ["catalog", "Products"], ["categories", "Categories"],
    ["addons", "Website add-ons"], ["frontpage", "Front page products"],
    ["content", "Pages & policies"], ["inbox", "Inquiries"], ["orders", "Website orders"], ["marketing", "Marketing"], ["publishing", "Publish"]];
  let current = focusProduct ? "catalog" : "shop", model, draft, dirty = false, busy = false;
  let bannerKey;
  const posEdits = new Map();
  let search = "", catalogPage = 1, lookupVersion = 0, addonSearch = "";
  let orderStatus = "new", orderVersion = 0;
  const titles = {
    locations: "Location", areas: "Delivery area", collections: "Category", products: "Product",
    pages: "Page", gallery: "Gallery photo", sizes: "Size", redirects: "Old link", addon_groups: "Suggested extras group",
  };
  const help = "Save a draft to update the preview. Publish when you are ready to update the live website.";
  panel.innerHTML = `
    <section class="website-editor">
      <div class="bar"><h3>${focusProduct ? "Product details" : "Website"}</h3><span class="sub" data-live-label></span></div>
      <div class="bar" aria-label="Website settings" ${focusProduct ? "hidden" : ""}>${tabs.map(([key,label]) =>
        `<button type="button" class="secondary" data-website-tab="${key}"${key === "banners" ? " hidden" : ""}>${label}</button>`).join("")}</div>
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
    const check = panel.querySelector("[data-check-site]");
    if (check) check.disabled = busy || dirty;
    const publish = panel.querySelector("[data-website-publish]");
    if (publish) publish.disabled = busy || dirty;
    const address = panel.querySelector("[data-website-address]");
    if (address) address.disabled = busy || dirty;
    const unpublish = panel.querySelector("[data-website-unpublish]");
    if (unpublish) unpublish.disabled = busy || dirty || !model.has_published;
    const activation = panel.querySelector("[data-website-activation]");
    if (activation) activation.disabled = busy || dirty || !model.enabled && (!model.hosting_available || !model.has_published);
    const hint = panel.querySelector("[data-save-hint]");
    if (hint) hint.hidden = !dirty;
  }

  function changed() {
    dirty = true;
    review = null;
    fields.querySelector("[data-check-result]")?.replaceChildren();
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
      <p class="sub">Leave either field blank to generate it from the ${noun} and public shop details. Save and check the draft under Publish to see the wording. Clear a custom field to return it to automatic updates.</p>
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
    const stock = !item ? "POS product unavailable" : item.disabled ? "Disabled in POS" : item.stock_status === "out-of-stock" ? "Out of stock" :
      item.stock_quantity == null || item.stock_quantity === -1 ? "Unlimited" : `${item.stock_quantity} on hand`;
    const selected = row.category_ids || legacyCategoryIds(row);
    const categories = selected.map(id => draft.collections.find(category => category.id === id)?.name).filter(Boolean);
    const categoryText = categories.join(", ") || row.collection || "No category selected";
    const status = row.listed === false ? "Hidden from website" : "Shown on website";
    const availability = {available:"Available", "sold-out":"Sold out", call:"Confirm availability", "call-only":"Call only"}[row.availability] || "Call for availability";
    const photo = row.photo ? `<img loading="lazy" class="website-product-card-photo" src="${endpoint}/photos/${encodeURIComponent(row.photo)}" alt="">` :
      '<span class="website-product-card-placeholder">No photo</span>';
    return `<span class="website-product-card">${photo}<span class="website-product-card-info">
      <strong>${esc(title)}</strong><span>${esc(price)}${row.sku ? ` · ${esc(row.sku)}` : ""}</span>
      <span>${esc(status)} · ${esc(availability)}${row.featured ? " · Front page" : ""}${row.checkout_addon === true ? " · Checkout add-on" : ""}</span>
      <span>POS inventory: ${esc(stock)}</span>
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
        ${field(`${key}.pictured`, "Pictured size", {type:"checkbox"})}
        <button type="button" class="secondary" data-web-delete="${key}">Remove size</button></div>`;
      return `<details class="website-item${kind === "products" ? " website-product-item" : ""}"${values.length === 1 ? " open" : ""} data-website-item="${esc(key)}">
        <summary>${kind === "products" ? productCard(row, model.catalog[i]) : esc(title)}</summary>
        ${render(key, row, i)}
        <button type="button" class="secondary" data-web-delete="${key}">Remove ${titles[kind].toLowerCase()} from website</button></details>`;
    }).join("")}${kind === "products" ? "" : `<button type="button" class="secondary" data-web-add="${path}">Add ${titles[kind].toLowerCase()}</button>`}`;
  }

  let closedInbox = false, inboxOffset = 0;

  function showInbox() {
    return `<h4>Website inquiries</h4>
      <p>Contact messages and event requests stay here even if an email notice fails.</p>
      <div class="bar"><button type="button" data-inbox-toggle>Show ${closedInbox ? "open" : "closed"} inquiries</button>
      <button type="button" data-inbox-refresh>Refresh</button></div>
      <h5>${closedInbox ? "Closed" : "Open"} inquiries</h5><div data-inbox></div>`;
  }

  async function loadInbox() {
    const target = fields.querySelector("[data-inbox]");
    target.textContent = "Loading inquiries…";
    try {
      const data = await jget(`${endpoint}/inquiries?closed=${closedInbox}&offset=${inboxOffset}`);
      if (!target.isConnected) return;
      target.innerHTML = (data.rows.map(row => {
        const d = row.details;
        return `<article class="website-item"><h5>${row.kind === "newsletter" ? "Newsletter signup" : row.kind === "consultation" ? "Event consultation" : "Contact"} · ${esc(d.name)}</h5>
          <p>${esc(row.created)} · ${esc(row.id.slice(0,12).toUpperCase())} · Email notice ${esc(row.notice)}</p>
          <p><a href="mailto:${encodeURIComponent(d.email)}">${esc(d.email)}</a> ${esc(d.phone)}</p>
          ${row.kind === "consultation" ? `<p>Event date ${esc(d.date || "undecided")} · Location ${esc(d.location || "undecided")} · Guests ${esc(d.guests || "undecided")}</p>` : ""}
          <p>${esc(d.message).replaceAll("\n","<br>")}</p>
          <button type="button" data-inquiry="${esc(row.id)}">${closedInbox ? "Reopen" : "Mark handled"}</button></article>`;
      }).join("") || "<p>No inquiries in this view.</p>") +
        `<div class="bar">${inboxOffset ? '<button type="button" data-inbox-page="-50">Previous</button>' : ""}
        ${data.more ? '<button type="button" data-inbox-page="50">Next</button>' : ""}</div>`;
    } catch (error) { target.textContent = error.message; }
  }

  function galleryEditor(root) {
    const product = root.startsWith("products.");
    return `<h5>${product ? "Additional product photos" : "Photo gallery"}</h5><label>Add several photos in order
      <input type="file" multiple accept="image/jpeg,image/png,image/webp" data-gallery-upload="${root}"></label>` +
      rowList(root + ".gallery", "gallery", key => photoFields(key) + field(key + ".caption", product ? "Caption" : "Caption or staff name"),
        product ? "These photos appear below the product details. The main photo stays on the catalog card."
                : "Add wedding photos or staff portraits. Visitors can open each full image.");
  }

  async function uploadGallery(input) {
    const root = input.dataset.galleryUpload, page = get(root), files = Array.from(input.files);
    if (!files.length || busy) return;
    if ((page.gallery || []).length + files.length > 120) {
      status.textContent = "Choose up to 120 photos per gallery.";
      input.value = "";
      return;
    }
    busy = true;
    updateActions();
    let added = 0;
    try {
      for (const file of files) {
        status.textContent = `Uploading photo ${added + 1} of ${files.length}…`;
        const result = await fetch(endpoint + "/photos", {method:"POST", body:file, headers:staffLocationHeaders()});
        const data = await result.json();
        if (!result.ok || !data.photo) throw new Error(data.error || "Upload failed.");
        if (get(root) !== page) throw new Error("The page changed during upload.");
        (page.gallery ||= []).push({photo:data.photo, caption:"", photo_alt:""});
        added++;
        changed();
      }
      status.textContent = `Added ${added} photos. Add descriptions and save the draft.`;
    } catch (error) {
      status.textContent = `Added ${added} photos. Save the draft to keep them. ${error.message}`;
    } finally {
      busy = false;
      draw(root);
    }
  }

  async function importTable(input) {
    const history = input.hasAttribute("data-import-history");
    try {
      const keys = history ? ["reference","email","ordered","summary"] : ["old","new"];
      const rows = readWebsiteTable(await input.files[0].text(), keys);
      if (history) {
        if (!confirm(`Import ${rows.length} reviewed customer summaries? This updates order history immediately. Anyone who verifies each email can see its summaries when history is enabled.`)) return;
        const result = await jpost(endpoint + "/history", {rows});
        status.textContent = `Imported ${result.added} summaries. Identical rows were skipped.`;
      } else {
        const merged = new Map((draft.redirects || []).map(row => [row.old, row.new]));
        for (const row of rows) {
          if (merged.has(row.old) && merged.get(row.old) !== row.new) throw new Error("Conflicting destination for " + row.old);
          merged.set(row.old, row.new);
        }
        if (merged.size > 3000) throw new Error("Use up to 3,000 redirects.");
        draft.redirects = Array.from(merged, ([old, target]) => ({old, new:target}));
        changed();
        draw();
        status.textContent = `Reviewed ${rows.length} links. Save the draft and check the destinations before publishing.`;
      }
    } catch (error) { status.textContent = error.message; }
    finally { input.value = ""; }
  }

  function heritageFields() {
    if (model.design !== "Virginia Heritage") return "";
    const select = (key, label, options) => field("shop." + key, label, {options});
    const destinations = [["catalog","Shop flowers"],["weddings","Weddings"],["about","About"],
      ["contact","Contact & hours"],["delivery","Delivery areas"],
      ...draft.collections.filter(c => c.enabled !== false).map(c => ["group:" + c.id, "Collection / " + c.name]),
      ...draft.pages.filter(p => p.slug).map(p => ["page:" + p.slug, "Page / " + p.title])];
    const blocks = [["intro","Welcome message"],["collections","Collections"],["selection","Featured arrangements"],
      ["story","Our story"],["visit","Visit us"]];
    return `<h5>Virginia Heritage</h5>
      ${select("heritage_layout","Homepage and navigation", [["","Classic"],["bloom","Bloom · full-width flowers"]])}
      <details><summary>Edit Bloom layout</summary>
      <p>Save the draft and preview Bloom before publishing. The logo, welcome message, shop details and catalog come from your website settings.</p>
      ${field("shop.bloom_heading","Banner headline",{placeholder:"Let Love Bloom"})}
      ${field("shop.bloom_button","Button text",{placeholder:"Shop Flowers"})}
      ${select("bloom_target","Button destination",[...destinations,
        ...draft.products.flatMap((p,i) => p.listed && p.slug ?
          [["product:" + p.slug, "Product / " + (p.title || model.catalog[i]?.name || p.sku)]] : [])])}
      ${select("bloom_image","Banner photograph",[["","Garden roses by the window"],["shop","Uploaded homepage photo"]])}
      ${select("bloom_focus","Mobile photo focus",[["","Right"],["center","Center"],["left","Left"]])}
      ${select("bloom_palette","Colors",[["","Evergreen and gold"],["blue","Midnight blue and champagne"],["wine","Burgundy and blush"]])}
      <h5>Main menu, from left to right</h5>
      <p>Choose a destination in each position. Leave the label blank to use its name. Save new pages before linking them. Hidden or missing destinations drop out. All collections remain accessible below the banner.</p>
      ${["Signature Collection","All Occasion Bouquets","Sympathy & Funeral","Plants","Weddings","About","Unused","Unused"].map((name,i) =>
        select("bloom_link_"+(i+1),"Position "+(i+1),[["","Automatic / "+name],["off","Hide"],...destinations]) +
        field("shop.bloom_label_"+(i+1),"Optional label "+(i+1))).join("")}
      <h5>Website footer</h5>
      <p>Addresses and hours come from Locations &amp; delivery. Each store map follows its saved street address. Update social links in the website settings.</p>
      ${field("shop.footer_brand_title","Contact heading",{placeholder:"Shop name"})}
      ${select("footer_social","Social links",[["","Show configured profiles"],["off","Hide"]])}
      ${select("footer_credit","Flower Shop POS credit",[["","Show"],["off","Hide"]])}
      <details><summary>Customize resource links</summary>
      <p>Choose links in display order. Automatic links follow the pages and services available. Select Hide to remove a link.</p>
      ${Array.from({length:10},(_,i) => select("footer_link_"+(i+1),"Resource "+(i+1),
        [["","Automatic"],["off","Hide"],["cart","Shopping Cart"],["sitemap","Sitemap"],["search","Search"],
         ["history","Customer orders"],...destinations]) +
         field("shop.footer_label_"+(i+1),"Optional resource label "+(i+1))).join("")}
      </details>
      ${field("shop.footer_hours_title","Hours heading",{placeholder:"Store Hours"})}
      ${field("shop.footer_links_title","Links heading",{placeholder:"Resources"})}
      ${field("shop.footer_news_title","Signup heading",{placeholder:"Newsletter"})}
      ${select("newsletter_mode","Newsletter signup",[["","Collect requests in Website → Inquiries"],["off","Hide signup"]])}
      <p>Confirm each address before adding it to your mailing list. The POS does not send marketing emails automatically.</p>
      ${field("shop.newsletter_text","Signup invitation",{placeholder:"Get seasonal updates and special offers by email."})}
      ${field("shop.footer_payments","Accepted payment methods, separated by commas",{placeholder:"Enter only methods you accept"})}
      <button type="button" class="secondary" data-add-payment-logos>Add Visa, Mastercard, Amex, Discover, Google Pay and Apple Pay</button>
      <p>List only the methods you accept. Checkout shows the card logos from this list. Other methods appear only in the footer. A blank list shows a contact link in the footer and Visa, Mastercard, Amex and Discover at checkout. These labels do not change your payment processor settings.</p>
      <h5>Homepage collection photos</h5>
      <p>Choose up to four collections. Set their cover photos under Categories.</p>
      ${[1,2,3,4].map(n => select("bloom_tile_"+n,"Collection "+n,[["","Automatic"],["off","Hide"],
        ...draft.collections.filter(c => c.enabled !== false).map(c => [c.id,c.name])])).join("")}
      <h5>Below the banner</h5><p>Choose sections in display order. Repeated sections appear once.</p>
      ${blocks.map(([,name],i) => select("bloom_section_"+(i+1),"Section "+(i+1),[["","Default / "+name],["off","Hide"],...blocks])).join("")}
      ${blocks.slice(1).map(([key,name]) => field("shop.bloom_"+key+"_title",name+" heading",{placeholder:name})).join("")}
      </details>`;
  }

  function showMarketing() {
    const towns = draft.areas.filter(a => a.kind === "town" && a.slug);
    const choices = towns.map(a => `<option value="${esc(a.slug)}">${esc(a.name)}</option>`).join("");
    const stores = [["","No review link"], ...(model.review_stores || []).map(r => [String(r.id),r.name])];
    return `<div class="website-marketing">
      <h4>Local search and orders</h4>
      <p>Set up local shopping under Shop details. Match each location to a delivery town under Locations &amp; delivery.</p>
      <section><h5>Campaign links</h5>
      ${field("shop.campaign_tracking","Remember campaign labels in this browser tab for 30 minutes", {type:"checkbox"})}
      <p class="sub">Only recognized campaign names and sources are recorded with online quotes. No advertising scripts or visitor IDs. Save and publish to activate.</p>
      <div class="cols"><label>Delivery town<select data-market-town>${choices}</select></label>
      <label>Audience<select data-market-channel>
        <option value="local">Google Ads · Nearby shoppers</option>
        <option value="delivery">Google Ads · Out-of-town senders</option>
        <option value="brand">Google Ads · Shop name</option>
        <option value="maps">Google Business Profile</option>
        <option value="partner">Local partner</option>
      </select></label></div>
      <label>Destination link<input readonly data-market-url></label><p class="sub" data-market-tip></p></section>
      <section><h5>Review invitations</h5>
      <p>Choose the POS location that sells each order. Paste the review link from the verified Google Business Profile. Leave unmapped shops blank. A request goes to the consenting buyer after pickup or delivery, at most once per contact in 30 days. Funeral and sympathy orders are excluded.</p>
      ${draft.locations.map((place,i) => `<h6>${esc(place.name)}</h6>` + textFields("locations."+i, [
        ["review_store","Selling location",{options:stores}],["review_url","Google review link",{type:"url",placeholder:"https://g.page/r/…/review"}]])).join("")}
      ${field("shop.review_delay", "Hours after fulfillment (1–168)",{placeholder:"24"})}
      ${field("shop.review_qr","Add a Google review QR code to POS sales receipts",{type:"checkbox"})}
      ${field("shop.review_email","Allow a buyer to request one email using the shop mail relay",{type:"checkbox"})}
      ${field("shop.review_sms","Allow a buyer to request one text message using Twilio",{type:"checkbox"})}
      <p data-provider-status class="sub"></p>
      <p class="sub">Publishing enables the selected options. Ensure consent and provider settings are in place first. A claimed or unconfirmed message will never be retried automatically.</p></section>
      <section><h5>Marketing report</h5><div data-market-report role="status">Loading orders…</div></section>
      <section><h5>Search visibility</h5>
      <p><a href="https://search.google.com/search-console/" target="_blank" rel="noopener">Search Console</a> ·
      <a href="https://ads.google.com/" target="_blank" rel="noopener">Google Ads</a> ·
      <a href="https://analytics.google.com/" target="_blank" rel="noopener">Analytics</a></p>
      <p>Paste the first five columns from a Search Console Queries spreadsheet, including query, clicks, impressions, CTR and position. This comparison stays in this tab.</p>
      <textarea data-query-import rows="3" aria-label="Search Console query rows"></textarea><div data-query-result></div>
      </section></div>`;
  }

  function marketingLink() {
    const town = fields.querySelector("[data-market-town]").value;
    const kind = fields.querySelector("[data-market-channel]").value;
    const place = draft.locations.find(p => town && p.delivery_slug === town);
    const [source, medium, tip] = {
      local:["google","cpc","Target people in or regularly in your delivery area. Use local florist and flower delivery searches."],
      delivery:["google","cpc","Reach senders outside the area. Include the town and state in each keyword."],
      brand:["google","cpc","Use your real business name and send shoppers to the homepage."],
      maps:["google","maps","Use the matching shop page on the verified Business Profile."],
      partner:["partner","referral","Share with a local venue or community partner."]
    }[kind];
    const base = draft.shop.website_url, url = fields.querySelector("[data-market-url]");
    const valid = base && (kind === "brand" || (town && (kind !== "maps" || place?.slug)));
    const path = kind === "brand" ? "/" : kind === "maps" ? "/locations/"+place?.slug+"/" : "/delivery/"+town+"/";
    url.value = valid ? base + path + "?" + new URLSearchParams({utm_source:source,utm_medium:medium,
      utm_campaign:kind === "brand" ? "brand" : town+"-"+kind}) : "";
    fields.querySelector("[data-market-tip]").textContent = valid ? tip : "Save the website address, delivery town and matching shop first.";
  }

  function searchVisibility(text) {
    const terms = draft.areas.filter(a => a.kind === "town").map(a => a.name.toLowerCase()).filter(Boolean);
    const rows = text.slice(0,200000).split(/\r?\n/).map(s => s.split("\t")).filter(r =>
      r.length >= 5 && /^\d/.test(r[1]) && terms.some(t => r[0].toLowerCase().includes(t)));
    fields.querySelector("[data-query-result]").innerHTML = rows.length ?
      `<p>${rows.length} queries mention a delivery town. Showing up to 50 in export order.</p>
       <table><thead><tr><th>Query</th><th>Clicks</th><th>Impressions</th><th>CTR</th><th>Position</th></tr></thead>
       <tbody>${rows.slice(0,50).map(r => "<tr>"+r.slice(0,5).map(x=>"<td>"+esc(x)+"</td>").join("")+"</tr>").join("")}</tbody></table>` :
       "<p>No matching town queries. Paste tab-separated rows from a spreadsheet.</p>";
  }

  async function loadMarketing() {
    const report = fields.querySelector("[data-market-report]");
    marketingLink();
    fields.querySelectorAll("[data-market-town],[data-market-channel]").forEach(el => el.onchange = marketingLink);
    fields.querySelector("[data-market-url]").onclick = event => event.target.select();
    fields.querySelector("[data-query-import]").oninput = event => searchVisibility(event.target.value);
    try {
      const data = await jget(endpoint + "/marketing");
      if (!report.isConnected) return;
      fields.querySelector("[data-provider-status]").textContent = data.sms_ready ?
        "Twilio settings present. Delivery has not been tested here." : "Twilio is not configured. Leave text messages off.";
      report.innerHTML = `<p>Last 30 days of accepted online card orders by quote date. Sales include taxes and fees less recorded refunds on completed orders. Canceled, reversed and sandbox orders are excluded.</p>
        <table><thead><tr><th>Source / medium / campaign</th><th>Accepted</th><th>Completed</th><th>Sales</th></tr></thead><tbody>
        ${data.sales.map(r => `<tr><td>${esc(r.label)}</td><td>${r.accepted}</td><td>${r.completed}</td><td>$${(r.net_cents/100).toFixed(2)}</td></tr>`).join("") ||
          '<tr><td colspan="4">No accepted online orders in this period.</td></tr>'}</tbody></table>
        <h5>Recent review invitations</h5><p class="sub">Latest 100. Submitted means the mail or text provider accepted the message.</p>
        <table><thead><tr><th>Order</th><th>Channel</th><th>Status</th><th>Scheduled or updated</th></tr></thead><tbody>
        ${data.history.map(r => `<tr><td>${esc(r.reference)}</td><td>${esc(r.channel)}</td><td>${esc(r.state)}</td><td>${new Date((r.state === "scheduled" ? r.due : r.updated)*1000).toLocaleString()}</td></tr>`).join("") ||
          '<tr><td colspan="4">No review invitations yet.</td></tr>'}</tbody></table>`;
    } catch (error) { report.textContent = error.message; }
  }


  function localFields() {
    return `<details><summary>Local shopping and delivery</summary>
       <label>Import a local profile (.json) <input type="file" accept=".json" data-local-import></label>
       <p class="sub">Applies matching shop copy, location photos, delivery information, guides and optional first-party campaign tracking in the editor. Review before saving. Products and checkout options stay unchanged.</p>
       <p>Connect each location to its delivery town in Locations &amp; delivery. Add a headline below to show the shop photos and ordering links.</p>
       ${field("shop.local_intro","Local shopping headline")}
       ${field("shop.local_links","Local guides, one label | /website-path/ per line",{area:true})}
       </details>`;
  }

  function showBanners() {
    const {slots, active, day, zone} = model.banners;
    const scheduledDay = new Date(day + "T12:00:00").toLocaleDateString("en-US", {dateStyle:"long"});
    const scheduled = slots.find(slot => slot.key === active);
    const slot = slots.find(item => item.key === bannerKey) || scheduled;
    bannerKey = slot.key;
    const root = "shop.banners." + slot.key;
    const overrides = draft.shop.banners ||= {};
    const row = overrides[slot.key] ||= {};
    const photo = row.photo ? endpoint + "/photos/" + encodeURIComponent(row.photo)
                            : endpoint + "/preview/assets/theme/" + slot.image;
    function choices(holiday) {
      return slots.filter(item => !!item.holiday === holiday).map(item =>
        `<option value="${esc(item.key)}"${item === slot ? " selected" : ""}>${esc(item.label)}${overrides[item.key]?.skip ? " (skipped)" : ""}</option>`).join("");
    }
    return `<h4>Seasonal banners</h4>
      <p><strong>${esc(scheduled.label)}</strong> is scheduled in the saved draft for ${esc(scheduledDay)}.</p>
      <p class="sub">The homepage changes automatically at local midnight. Holidays take precedence over seasons.
        When dates overlap, the nearest holiday wins. Store hours and checkout dates are separate.
        The shop uses ${esc(zone)} for scheduling.</p>
      <div class="website-banner">
        <div>
          <label>Choose a season or holiday
            <select data-banner-picker>
              <optgroup label="Seasons">${choices(false)}</optgroup>
              <optgroup label="Holidays">${choices(true)}</optgroup>
            </select>
          </label>
          <p><strong>${esc(slot.label)}</strong> · ${esc(slot.period)}</p>
          <img data-banner-sample class="${row.photo ? "focus-" + esc(row.focus || "center") : "original"}" src="${esc(photo)}" alt="${esc(slot.label)} banner">
          <p class="sub">${row.photo ? "Your uploaded photo · Approximate crop" : "Original theme photo · Full image"}</p>
        </div>
        <div>
          <label>Replace ${esc(slot.label)} photo
            <input type="file" accept="image/jpeg,image/png,image/webp" data-web-photo="${esc(root)}">
          </label>
          <p class="sub">Choose a wide photo with the flowers near the center or right. Keep important details away from the edges.</p>
          ${row.photo ? `${field(root + ".photo_alt", "Describe the photo for visitors who cannot see it")}
            ${field(root + ".focus", "Keep this part in view", {options:[["center","Center"],["top","Top"],["bottom","Bottom"],["left","Left"],["right","Right"]]})}
            <button type="button" class="secondary" data-restore-banner>Restore original photo</button>` : ""}
          ${slot.holiday ? field(root + ".skip", "Skip this holiday when rotating banners", {type:"checkbox"}) : ""}
          <p>Save the draft, check the full banner, then publish when ready. Selecting a banner here only changes what you edit.</p>
          <a data-banner-preview href="${endpoint}/preview/?banner=${encodeURIComponent(slot.key)}" target="_blank" rel="noopener">Preview saved ${esc(slot.label)} banner</a>
        </div>
      </div>`;
  }

  function showShop() {
    return `<h4>Shop details</h4>${heritageFields()}${textFields("shop", [
      ["name", "Shop name"], ["phone", "Public phone"], ["email", "Public email", {type:"email"}],
      ["headline", "Homepage headline"], ["intro", "Homepage welcome message", {area:true}],
      ["announcement", "Announcement or holiday notice"], ["order_url", "Online ordering link (optional)", {type:"url"}],
    ])}<h5>Website logo</h5><div class="bar">${get("shop.logo") ? `<img class="website-thumb" src="${endpoint}/photos/${encodeURIComponent(get("shop.logo"))}" alt="Current website logo"><button type="button" class="secondary" data-clear-web-logo>Remove logo</button>` : ""}
      <label>${get("shop.logo") ? "Replace logo" : "Upload logo"} <input type="file" accept="image/jpeg,image/png,image/webp" data-web-logo></label></div>
      ${model.banners ? '<p>Use the <strong>Seasonal banners</strong> tab for homepage photos. The standard photo remains available for sharing.</p>' : ""}
      <h5>${model.banners ? "Standard website photo" : "Homepage photo"}</h5>${photoFields("shop")}
      <h5>Customer services</h5>
      ${localFields()}
      ${field("shop.hide_sold_out", "Hide sold-out items on the website", {type:"checkbox"})}
      <p class="sub">Hide unavailable items from listings, suggestions and the sitemap. Their links temporarily lead to the catalog. POS stock and holds still apply.</p>
      ${field("shop.contact_form", "Accept messages on Contact & hours", {type:"checkbox"})}
      ${field("shop.consultations", "Accept wedding and event consultations", {type:"checkbox"})}
      ${field("shop.inquiry_notices", "Email new inquiry notices to the public shop email using the POS relay", {type:"checkbox"})}
      <p>Read and manage messages in Inquiries. Notices contain no customer details.</p>
      ${field("shop.portfolio_url", "External wedding gallery (optional HTTPS link)", {type:"url"})}
      ${field("shop.order_history", "Allow customers to view order summaries with an emailed code", {type:"checkbox"})}
      <p>Order history requires SMTP. Customers can see website requests, completed online card checkouts and reviewed older summaries for their verified email.</p>
      <details><summary>Manage older order summaries</summary>
      <p>Import a tab-separated file with columns reference, email, ordered and summary. Use YYYY-MM-DD and customer-safe descriptions. Leave out recipients, payment details and private notes.</p>
      <label>Import reviewed history <input type="file" accept=".tsv,.txt" data-import-history></label>
      <label>Previously imported reference to withdraw <input data-withdraw-ref></label>
      <button type="button" data-withdraw>Withdraw summary</button></details>
      <details><summary>Social links</summary>${textFields("shop", [["instagram", "Instagram", {type:"url"}],
        ["facebook", "Facebook", {type:"url"}], ["pinterest", "Pinterest", {type:"url"}]])}</details>
      ${searchPreview("shop", "shop details")}`;
  }

  function showDelivery() {
    return `<h4>Locations</h4>${rowList("locations", "locations", root =>
      textFields(root, [["name", "Location name"], ["phone", "Phone"], ["address", "Street address"],
        ["city", "City"], ["region", "State"], ["zip", "ZIP code"], ["hours", "Regular hours", {area:true}],
        ["special_hours", "Holiday and special hours", {area:true}], ["directions_url", "Directions link (optional)", {type:"url"}],
        ["map_mode", "Interactive Google map", {options:[["","Store and matching delivery town"],["store","Store page only"],["off","Hide map"]]}],
        ["map_query", "Map pin override", {placeholder:"Optional address or latitude, longitude. Defaults to the store address."}],
        ["map_zoom", "Map zoom", {options:[["","Street (default)"],["12","Town"],["14","Neighborhood"],["16","Street"],["18","Building"]]}],
        ["description", "What visitors should know", {area:true}],
        ["delivery_slug","Link to a delivery town",{options:[["","No link"],...draft.areas.filter(a => (!a.kind || a.kind === "town") && a.slug).map(a => [a.slug, a.name])]}],
        ["profile_url","Public business profile URL",{type:"url"}],
        ["weekly_hours","Search hours to match regular hours, one per line (Mo 09:00-17:00). Leave blank for call-ahead.",{area:true}]])
      + photoFields(root) + galleryEditor(root) + searchPreview(root, "location"),
      "Add each storefront or pickup location with its own hours and contact details.")}
      <h4>Delivery areas</h4>${richField("shop.delivery", "Delivery instructions and policy")}
      <label>Import delivery pages and old links from a tab-separated file with columns kind, name, region, slug and old
        <input type="file" accept=".tsv,.txt" data-import-areas></label>
      ${rowList("areas", "areas", root => textFields(root, [["name", "Town, facility or ZIP code"], ["region", "State"],
        ["kind", "Directory section", {options:[["town","Towns and communities"],["facility","Facilities and venues"],["zip","ZIP codes"]]}],
        ["collection_id", "Arrangements to feature here", {options:[["","Homepage selections"], ...draft.collections.map(c => [c.id, c.name])]}],
        ["zips", "ZIP codes served"], ["description", "Delivery details for this area", {area:true}],
        ["questions","Local questions, one question | answer per line",{area:true}],
        ["local_links","Related links, one label | /website-path/ per line",{area:true}]]) + searchPreview(root, "delivery area"),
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

  function showFocusedProduct() {
    const i = model.catalog.findIndex(item => item?.id === focusProduct.id);
    if (i < 0) return '<p>This product is no longer linked. Reload the catalog.</p>';
    const root = `products.${i}`, row = draft.products[i];
    return `<p class="sub">Manage the POS product and its website details together. Website details are saved as a draft until published.</p>
      <datalist id="website-collection-names">${draft.collections.map(c => `<option value="${esc(c.name)}"></option>`).join("")}</datalist>
      <datalist id="website-addon-groups">${(draft.addon_groups || []).map(g => `<option value="${esc(g.name)}"></option>`).join("")}</datalist>
      <details class="website-item website-product-item" open data-website-item="${root}">
      <summary>${productCard(row, model.catalog[i])}</summary><div data-product-fields></div></details>`;
  }

  function productFields(root, row, i) {
    const item = model.catalog[i];
    const values = posEdits.get(item?.id) || {};
    const shared = item?.id ? `<details><summary>POS name, price, recipe and inventory</summary>
      <p class="sub">These changes apply immediately to the POS and the published website. Save website draft changes first.</p>
      <label>Product name <input data-pos-name value="${esc(values.name ?? item.name ?? "")}"></label>
      <label>SKU <input data-pos-sku value="${esc(values.sku ?? item.sku ?? "")}"></label>
      <label>POS category <input data-pos-category value="${esc(values.category ?? item.category ?? "")}"></label>
      <label>Staff recipe <textarea data-pos-recipe maxlength="12000" rows="5">${esc(values.recipe ?? item.recipe ?? "")}</textarea></label>
      <p class="sub">Internal arrangement instructions for web-order review, shop tickets and work orders. Keep sales copy in Product description below. Recipes are not shown on the customer website or invoice.</p>
      <label>Price <input data-pos-price type="number" min="0" step="0.01" value="${esc(values.price ?? item.raw_price ?? "")}"></label>
      <label>Cost <input data-pos-cost type="number" min="0" step="0.01" value="${esc(values.cost ?? item.cost ?? "")}"></label>
      <label>Stock status <select data-pos-status>${[["untracked","Untracked"],["in-stock","In stock"],["out-of-stock","Out of stock"]].map(([value,label]) =>
        `<option value="${value}"${value === (values.status ?? item.stock_status) ? " selected" : ""}>${label}</option>`).join("")}</select></label>
      <label>On hand (-1 for unlimited) <input data-pos-quantity type="number" min="-1" step="1" value="${esc(values.quantity ?? item.stock_quantity ?? -1)}"></label>
      <button type="button" data-save-pos-product="${i}">Save POS product</button></details>` :
      '<p class="sub">Save the website draft to manage this POS product here.</p>';
    return `<p class="sub">${item ? `${esc(item.name)} · ${esc(item.sku || "")} · ${item.price === null ? "Call for price" :
      esc(new Intl.NumberFormat("en-US", {style:"currency", currency:"USD"}).format(item.price / 100))}`
      : row.catalogName ? esc(row.catalogName) : "This item may have been removed from the POS catalog."}</p>
      ${shared}
      ${textFields(root, [["title", "Website name (optional)"], ["subtitle", "Short caption"],
        ["description", "Product description", {area:true}], ["collection", "Primary category", {list:"website-collection-names"}],
        ["additional_collections", "Additional categories (one per line)", {area:true}],
        ["availability", "Availability", {options:[["call","Online orders · Confirm availability"], ["call-only","Call only · No online orders"], ["available","Available"], ["sold-out","Sold out"]]}],
        ["order_url", "Product ordering link (optional)", {type:"url"}]])}
      ${categoryChoices(root, row)}
      <div class="bar">${field(`${root}.listed`, "Show on the website", {type:"checkbox"})}
      ${field(`${root}.featured`, "Feature on the homepage", {type:"checkbox"})}
      ${checkoutAddonField(root)}</div>
      <p class="sub">Checkout add-ons use the same selection as Website add-ons. They appear when shown on the website, priced, in stock and using this website's checkout. Save the draft and publish to update checkout.</p>
      ${field(`${root}.featured_position`, "Homepage position (optional; lower numbers first)")}
      ${addonChoices(root, row, i)}
      ${photoFields(root)}
      ${galleryEditor(root)}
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

  function checkoutAddonField(root, label = "Offer as a checkout add-on") {
    return `<label><input type="checkbox" data-website-value="${esc(root)}.checkout_addon" ${get(root)?.checkout_addon === true ? "checked" : ""}> ${esc(label)}</label>`;
  }

  function showAddons() {
    return `<h4>Checkout add-ons</h4>
      <p class="sub">Check each product to offer it during checkout. These are the same checkboxes available in each product's details.</p>
      <p class="sub">Selected products appear when shown on the website, with a base or size price, in stock and using this website's checkout. Unavailable products keep their selection and appear again when eligible.</p>
      <p class="sub">Choose Save draft, then open Publish and publish the saved draft to update the live checkout.</p>
      <label>Find a checkout add-on by name or SKU <input type="search" data-checkout-addon-search value="${esc(addonSearch)}"></label>
      <p class="sub" data-checkout-addon-count aria-live="polite"></p>
      <div data-checkout-addon-results role="group" aria-label="Checkout add-on products"></div>
      <h4>Product-page suggested extras</h4>
      <p class="sub">Create reusable groups, then assign a group in a product's suggested extras settings to show it on that product's page. Checkout selections are managed with the checkboxes above.</p>
      ${rowList("addon_groups", "addon_groups", (root, row) =>
        field(`${root}.name`, "Group name") + addonChoices(root, row, -1, true),
        "Add a group to suggest the same extras on several product pages.")}`;
  }

  function updateCheckoutAddonCount() {
    const count = fields.querySelector("[data-checkout-addon-count]");
    if (!count) return;
    const selected = draft.products.filter(row => row.checkout_addon === true).length;
    const shown = fields.querySelectorAll("[data-checkout-addon-results] input[type=checkbox]").length;
    count.textContent = `${selected} selected for checkout · ${shown} of ${draft.products.length} products shown`;
  }

  function renderCheckoutAddons() {
    const target = fields.querySelector("[data-checkout-addon-results]");
    if (!target) return;
    const query = addonSearch.trim().toLowerCase();
    const currency = new Intl.NumberFormat("en-US", {style:"currency", currency:"USD"});
    const matches = draft.products.map((row, i) => ({row, i, item:model.catalog[i]})).filter(({row, item}) =>
      [row.title, item?.name, row.catalogName, row.sku].some(value => String(value || "").toLowerCase().includes(query)));
    target.innerHTML = matches.map(({row, i, item}) => {
      const title = row.title || item?.name || row.catalogName || row.sku || "Product";
      const notes = [item?.price == null ? row.sizes?.length ? "Uses size prices" : "Price not set" : currency.format(item.price / 100)];
      if (!item) notes.push("POS product unavailable");
      if (item?.disabled) notes.push("Disabled in POS");
      if (row.listed === false) notes.push("Hidden from website");
      if (item?.stock_status === "out-of-stock" || item?.stock_quantity === 0) notes.push("Out of stock");
      else if (row.availability === "call-only") notes.push("Call only");
      else if (row.availability === "sold-out") notes.push("Sold out");
      if (row.order_url) notes.push("Uses an external ordering link");
      return `<div class="bar">${checkoutAddonField(`products.${i}`, `${title}${row.sku ? ` · ${row.sku}` : ""}`)}
        <span class="sub">${esc(notes.join(" · "))}</span></div>`;
    }).join("") || (draft.products.length ? '<p>No products match this search.</p>' : '<p>Add products in Products or manage a product from the POS catalog first.</p>');
    updateCheckoutAddonCount();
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
    return `<details><summary>${group ? "Products in this suggested extras group" : "Suggested extras on this product page"}</summary>
      <p class="sub">Choose products already added to the website to suggest on product pages. Each extra is charged separately.</p>
      ${group ? "" : field(`${root}.addon_group`, "Suggested extras group (optional)", {list:"website-addon-groups"}) +
        field(`${root}.addon_label`, "Suggested extras heading (optional)", {placeholder:"Group name or Add something extra"})}
      ${choices.map(({product, item}) => `<label><input type="checkbox" data-addon-path="${esc(root)}" data-addon-sku="${esc(product.sku)}" ${selected.some(sku => sku.toLowerCase() === product.sku.toLowerCase()) ? "checked" : ""}> ${esc(product.title || item?.name || product.catalogName || product.sku)}</label>`).join("") || "<p>Add another product to the website to offer it as an extra.</p>"}
      ${missing.map(sku => `<label><input type="checkbox" data-addon-path="${esc(root)}" data-addon-sku="${esc(sku)}" checked> ${esc(sku)} (unavailable; uncheck to remove)</label>`).join("")}</details>`;
  }

  function pageLink(value) {
    if (!value || /[\s\\\x00-\x1f]/.test(value) || value.startsWith("//")) return "";
    if (/^(\/|#)/.test(value)) return value;
    try {
      const url = new URL(value);
      if (url.protocol === "https:" && !url.username && !url.password) return value;
      if (["mailto:", "tel:"].includes(url.protocol) && url.pathname && !/%0[ad]/i.test(value)) return value;
    } catch {}
    return "";
  }

  // Rebuild a small, inert subset before inserting pasted or saved content into the POS.
  // The server independently validates every save and public render.
  function pageMarkup(html) {
    const template = document.createElement("template");
    template.innerHTML = html;
    const allowed = new Set("p div h2 h3 blockquote ul ol li br strong em u s a b i strike span".split(" "));
    function serialize(node, depth) {
      if (node.nodeType === 3) return esc(node.data);
      if (depth > 48 || node.nodeType !== 1) return "";
      const tag = node.localName;
      if (["script","style","template","svg","math","iframe","object"].includes(tag)) return "";
      const body = Array.from(node.childNodes, n => serialize(n, depth+1)).join("");
      if (!allowed.has(tag)) return body;
      if (tag === "br") return "<br>";
      const href = tag === "a" && pageLink(node.getAttribute("href"));
      const align = node.style.textAlign || node.getAttribute("align") || node.className.toString().replace(/^align-/,"");
      const attr = href ? ' href="' + esc(href) + '"' :
        ["left","center","right"].includes(align) ? ' class="align-' + align + '"' : "";
      return "<" + tag + attr + ">" + body + "</" + tag + ">";
    }
    return Array.from(template.content.childNodes, n => serialize(n,0)).join("");
  }

  function richField(path, label) {
    const saved = get(path + "_html");
    const content = saved ? pageMarkup(saved) : (get(path) || "").split(/\n\s*\n/).map(
      line => "<p>" + (esc(line).replaceAll("\n","<br>") || "<br>") + "</p>").join("");
    const tools = [["formatBlock","Paragraph","p"],["formatBlock","Heading","h2"],["formatBlock","Subheading","h3"],
      ["bold","Bold"],["italic","Italic"],["underline","Underline"],["insertUnorderedList","Bullets"],
      ["insertOrderedList","Numbering"],["formatBlock","Quote","blockquote"],["justifyLeft","Left"],
      ["justifyCenter","Center"],["justifyRight","Right"],["createLink","Link"],["unlink","Unlink"],
      ["removeFormat","Clear styling"],["undo","Undo"],["redo","Redo"]];
    return `<section class="web-copy"><h5>${label}</h5>
      <div role="group" aria-label="${label} formatting">${tools.map(([cmd,name,value]) =>
        `<button type="button" class="secondary" data-copy-command="${cmd}" data-copy-value="${value || ""}">${name}</button>`).join("")}</div>
      <div class="web-prose" data-copy-path="${esc(path)}" contenteditable="true" role="textbox"
        aria-multiline="true" aria-label="${label}" spellcheck="true">${content}</div></section>`;
  }

  function readCopy(box) {
    const path = box.dataset.copyPath;
    set(path, box.innerText.trim());
    set(path + "_html", box.innerText.trim() ? pageMarkup(box.innerHTML) : "");
    changed();
  }

  const ranges = new WeakMap();
  function rememberSelection(event) {
    const box = event.target.closest("[data-copy-path]");
    const selection = window.getSelection();
    if (box && selection.rangeCount && box.contains(selection.anchorNode) && box.contains(selection.focusNode))
      ranges.set(box, selection.getRangeAt(0).cloneRange());
  }
  for (const event of ["keyup","mouseup","focusout"]) fields.addEventListener(event, rememberSelection);
  fields.addEventListener("mousedown", event => {
    if (event.target.closest("[data-copy-command]")) event.preventDefault();
  });
  fields.addEventListener("drop", event => {
    if (event.target.closest("[data-copy-path]")) event.preventDefault();
  });
  fields.addEventListener("paste", event => {
    const box = event.target.closest("[data-copy-path]");
    if (!box) return;
    event.preventDefault();
    const html = event.clipboardData.getData("text/html");
    if (html) document.execCommand("insertHTML", false, pageMarkup(html));
    else document.execCommand("insertText", false, event.clipboardData.getData("text/plain"));
    readCopy(box);
  });

  function formatCopy(button) {
    const box = button.closest(".web-copy").querySelector("[data-copy-path]");
    const cmd = button.dataset.copyCommand;
    box.focus();
    const selection = window.getSelection(), saved = ranges.get(box);
    if (saved && box.contains(saved.commonAncestorContainer)) {
      selection.removeAllRanges();
      selection.addRange(saved);
    }
    if (!selection.rangeCount || !box.contains(selection.getRangeAt(0).commonAncestorContainer)) return;
    let value = button.dataset.copyValue;
    if (cmd === "createLink") {
      if (selection.isCollapsed) { status.textContent = "Select the words to link first."; return; }
      value = window.prompt("Enter an HTTPS address, /page/ path, mailto: address or tel: number.");
      if (value === null) return;
      value = pageLink(value.trim());
      if (!value) { status.textContent = "Enter a valid link."; return; }
    }
    document.execCommand("styleWithCSS", false, false);
    document.execCommand(cmd, false, value);
    readCopy(box);
    rememberSelection({target:box});
  }

  function showPages() {
    return `<h4>Pages</h4>${richField("shop.about", "About the shop")}
      ${galleryEditor("shop")}<h5>Custom pages</h5>
      ${rowList("pages", "pages", root => textFields(root, [
        ["title", "Page title"], ["link_url", "Button link (optional)", {type:"url"}],
        ["link_label", "Button label (optional)"],
        ["local_links", "Related links, one label | /website-path/ per line", {area:true}],
      ]) + richField(root + ".description", "Page text") + field(root + ".consultation_link", "Show a consultation button when consultations are enabled", {type:"checkbox"}) +
        photoFields(root) + galleryEditor(root) +
        searchPreview(root, "page text"), "Add pages for weddings, your team, or other shop services.")}
      <h4>Policies</h4>${richField("shop.substitutions","Substitutions")}
      ${richField("shop.returns","Returns and satisfaction guarantee")}${richField("shop.privacy","Privacy")}`;
  }

  let review = null, reviewPage = 0, reviewQuery = "", reviewAll = false;
  const sections = {shop:"shop", products:"catalog", collections:"categories", pages:"content", areas:"delivery", locations:"delivery"};

  function reviewList(rows) {
    return rows.length ? "<ul>" + rows.map(value => "<li>" + esc(value) + "</li>").join("") + "</ul>" : "";
  }

  function showReview() {
    const target = fields.querySelector("[data-check-result]");
    if (!target || !review || dirty) return;
    target.innerHTML = `<p>Saved draft · ${review.pages} pages · ${review.links} old links. This checks local destinations only.</p>
      ${review.issues.length ? "<strong>Fix before publishing</strong>" + reviewList(review.issues) : ""}
      ${reviewList(review.general)}
      <h4>Search and sharing review</h4>
      <p class="sub">Compare changes and suggestions, or search all editable previews. Search engines may use different wording.</p>
      <div class="bar">
        <label>Find a page <input type="search" data-review-query value="${esc(reviewQuery)}" placeholder="Name, link or search text"></label>
        <label><input type="checkbox" data-review-all ${reviewAll ? "checked" : ""}> Include unchanged pages</label>
      </div>
      <div data-review-results></div>`;
    showReviewResults();
  }

  function showReviewResults() {
    const target = fields.querySelector("[data-review-results]");
    if (!target || !review || dirty) return;
    const snippet = (label, value, automatic) => value ? `<div><strong>${label}</strong>
      <p>${esc(value.title)}<br>${esc(value.description)}</p>
      ${automatic ? `<p class="sub">Title · ${automatic.title ? "Automatic" : "Custom"} &nbsp; Description · ${automatic.description ? "Automatic" : "Custom"}</p>` : ""}</div>` : "";
    const start = reviewPage * 12;
    const query = reviewQuery.trim().toLowerCase();
    const rows = review.review.filter(row => query
      ? [row.name, row.path, row.snippet?.title, row.snippet?.description, row.published?.title, row.published?.description]
          .some(value => value?.toLowerCase().includes(query))
      : reviewAll || row.status !== "Unchanged");
    const buttons = `<div class="bar">
      <button type="button" class="secondary" data-review-page="-1" ${start ? "" : "disabled"}>Previous</button>
      <span>${start+1}–${Math.min(start+12, rows.length)} of ${rows.length}</span>
      <button type="button" class="secondary" data-review-page="1" ${start+12 < rows.length ? "" : "disabled"}>Next</button>
    </div>`;
    target.innerHTML = `${rows.length > 12 ? buttons : ""}
      ${rows.slice(start, start+12).map(row => `<article class="website-item">
        <h5>${esc(row.name)} · ${esc(row.status)}</h5><p class="sub">${esc(row.path)}</p>
        <div class="cols">${snippet("Published", row.published)}${snippet("Saved draft", row.snippet, row.automatic)}</div>
        ${row.messages.length ? "<strong>Review</strong>" + reviewList(row.messages) : ""}
        ${row.suggestions.length ? "<strong>Suggestions</strong>" + reviewList(row.suggestions) : ""}
        ${row.snippet ? `<div class="bar">
          ${row.section === "shop" || Number.isInteger(row.index) ? `<button type="button" data-review-edit="${review.review.indexOf(row)}">Edit this page</button>` : ""}
          <a target="_blank" rel="noopener" href="${endpoint}/preview${esc(row.path)}">Preview saved page</a>
        </div>` : ""}
      </article>`).join("") || (query ? "<p>No matching pages.</p>" : "<p>No page changes or suggestions.</p>")}
      ${rows.length > 12 ? buttons : ""}`;
  }

  async function checkDraft(publishing) {
    const target = fields.querySelector("[data-check-result]");
    if (dirty || busy || !target) return;
    busy = true;
    updateActions();
    target.textContent = "Checking the saved draft…";
    let proceed = false;
    try {
      const result = await jget(endpoint + "/check");
      if (!target.isConnected || dirty) return;
      if (result.revision !== model.revision) throw new Error("The saved draft changed. Reload Website settings to review it.");
      review = result;
      reviewPage = 0;
      reviewQuery = "";
      reviewAll = false;
      showReview();
      if (publishing && !result.issues.length) {
        const changed = result.review.filter(row => ["New","Changed","Removed"].includes(row.status)).length;
        const flagged = result.review.filter(row => row.messages.length || row.suggestions.length).length;
        proceed = confirm(`Publish the saved draft?\n\nNew, changed or removed search previews: ${changed}\nPages with optional advice: ${flagged}\nOther reminders: ${result.general.length}\n\nChoose Cancel to review the details.`);
      }
    } catch (error) {
      target.textContent = error.message;
    } finally {
      busy = false;
      updateActions();
    }
    if (proceed && !dirty) await commit("publish");
  }

  function showPublish() {
    return `<h4>Publish your website</h4>
      ${field("shop.website_url", "Public website address", {type:"url", placeholder:"https://www.yourflowershop.com"})}
      <p class="sub">Use the address customers will visit. We create page links, search previews and a sitemap automatically.</p>
      <p class="sub">${model.indexnow_configured
        ? "IndexNow configured. Publishing to the verified live site sends changed public links to participating search engines."
        : "IndexNow is off. Your host can enable automatic notifications for changes to public pages."}</p>
      ${model.verified_origin ? `<p class="sub">Verified hosting address: ${esc(model.verified_origin)}</p>` : ""}
      ${model.has_published && model.address_target && model.address_target !== model.published_origin
        ? `<p>Published address: ${esc(model.published_origin)}</p>
           <button type="button" class="secondary" data-website-address>Update only the website address to ${esc(model.address_target)}</button>`
        : ""}
      <button type="button" data-check-site>Check saved draft and old links</button><div data-check-result role="status"></div>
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
      <label>Import reviewed links from a tab-separated file with columns old and new
        <input type="file" accept=".tsv,.txt" data-import-links></label>
      ${rowList("redirects", "redirects", root => textFields(root, [["old", "Old page path", {placeholder:"/old-arrangement.html"}],
        ["new", "New page path", {placeholder:"/products/new-arrangement/"}]]))}</details>`;
  }

  function showOrders() {
    return `<h4>Website orders</h4>
      <p class="sub">Accept or reject paid orders and unpaid requests in Web Orders.</p>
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
        ${row.stock_held ? `<p>Counted stock is reserved for this request${row.status === "draft" ? " until the POS draft is completed or deleted" : " until it is accepted or rejected"}.</p>` : ""}
        ${details.message ? `<p>Card message: ${esc(details.message)}</p>` : ""}
        ${details.instructions ? `<p>Instructions: ${esc(details.instructions)}</p>` : ""}
        ${row.status === "new" ? `<div class="bar">
          <button type="button" data-tab="web-orders">Review in Web Orders</button>
        </div>` : ""}
        ${row.order_id ? `<p><a href="/pos?register-ticket=${encodeURIComponent(row.order_id)}">Open POS order</a></p>` : ""}</article>`;
      }).join("") || "<p>No website orders in this view.</p>";
    } catch (error) {
      if (target.isConnected) target.textContent = error.message;
    }
  }

  function draw(focusPath) {
    panel.querySelector('[data-website-tab="banners"]').hidden = !model.banners;
    if (current === "banners" && !model.banners) current = "shop";
    const openRows = new Set([...fields.querySelectorAll("[data-website-item][open]")].map(el => el.dataset.websiteItem));
    panel.querySelectorAll("[data-website-tab]").forEach(button => button.setAttribute("aria-pressed", String(button.dataset.websiteTab === current)));
    fields.innerHTML = focusProduct ? showFocusedProduct() : ({shop:showShop, banners:showBanners, delivery:showDelivery, catalog:showCatalog, categories:showCategories, addons:showAddons, frontpage:showFrontPage, content:showPages,
      marketing:showMarketing, inbox:showInbox, orders:showOrders, publishing:showPublish})[current]();
    for (const item of fields.querySelectorAll("[data-website-item]")) {
      if (openRows.has(item.dataset.websiteItem) || item.dataset.websiteItem === focusPath ||
          focusPath?.startsWith?.(item.dataset.websiteItem + ".")) item.open = true;
      if (item.classList.contains("website-product-item")) expandProduct(item);
    }
    if (current === "publishing") showReview();
    if (current === "marketing") loadMarketing();
    if (current === "inbox") loadInbox();
    if (current === "catalog") lookupCatalog();
    if (current === "addons") renderCheckoutAddons();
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
            listed:true, featured:false, checkout_addon:false, availability:"call", sizes:[]});
          model.catalog.push({name:product.name, sku:product.sku || "", price:product.price == null ? null : Math.round(Number(product.price) * 100), stock_status:product.stock_status, stock_quantity:product.stock_quantity});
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
      const payload = {revision};
      if (activation) payload.enabled = action === "enable";
      if (action === "address") payload.target = model.address_target;
      const next = action === "save"
        ? await jpost(endpoint, {revision, draft}, "PUT")
        : await jpost(`${endpoint}/${activation ? "activation" : action}`,
          payload);
      review = null;
      model = next;
      if (JSON.stringify(draft) === snapshot) {
        draft = next.draft;
        dirty = false;
        draw();
      }
      status.textContent = dirty ? "Saved. You have more unsaved changes." :
        ({save:"Draft saved. Preview it before publishing.",
          publish:model.live_enabled ? "Live website updated." : "Website published. Enable the hosted storefront when you’re ready to go live.",
          address:"Website address updated for the published site and draft.",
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
    if (event.target.matches("[data-review-query],[data-review-all]")) {
      reviewQuery = fields.querySelector("[data-review-query]").value;
      reviewAll = fields.querySelector("[data-review-all]").checked;
      reviewPage = 0;
      showReviewResults();
      return;
    }
    if (event.target.matches("[data-banner-picker]")) {
      bannerKey = event.target.value;
      draw();
      fields.querySelector("[data-banner-picker]").focus();
      return;
    }
    if (event.target.matches("[data-checkout-addon-search]")) {
      addonSearch = event.target.value;
      renderCheckoutAddons();
      return;
    }
    const box = event.target.closest("[data-copy-path]");
    if (box) { readCopy(box); return; }
    const posField = ["name", "sku", "category", "recipe", "price", "cost", "status", "quantity"].find(key => event.target.hasAttribute(`data-pos-${key}`));
    if (posField) {
      const root = event.target.closest("[data-website-item]")?.dataset.websiteItem;
      const item = model.catalog[Number(root?.split(".")[1])];
      if (item?.id) posEdits.set(item.id, {...posEdits.get(item.id), [posField]:event.target.value});
      status.textContent = "Unsaved POS product changes";
      return;
    }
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
    if (path.startsWith("shop.banners.") && path.endsWith(".focus")) {
      fields.querySelector("[data-banner-sample]").className = "focus-" + event.target.value;
    }
    if (path.endsWith(".pictured") && event.target.checked) {
      const list = path.split(".").slice(0, 3).join(".");
      for (const box of fields.querySelectorAll('input[data-website-value$=".pictured"]')) {
        if (box !== event.target && box.dataset.websiteValue.startsWith(list + ".")) {
          set(box.dataset.websiteValue, false);
          box.checked = false;
        }
      }
    }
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
    if (path.endsWith(".checkout_addon")) updateCheckoutAddonCount();
    changed();
  };
  fields.onchange = async event => {
    if (event.target.matches("[data-local-import]") && event.target.files.length) {
      if (busy) return;
      const file = event.target.files[0], before = JSON.stringify(draft);
      busy = true;
      updateActions();
      try {
        if (file.size > 8 * 1024 * 1024) throw new Error("Use a local profile under 8 MB.");
        const updated = await localStorefrontDraft(draft, JSON.parse(await file.text()), async blob => {
          const response = await fetch(endpoint + "/photos", {method:"POST", body:blob, headers:staffLocationHeaders()});
          const result = await response.json();
          if (!response.ok || !result.photo) throw new Error(result.error || "Check your shop photos.");
          return result.photo;
        });
        if (JSON.stringify(draft) !== before) throw new Error("The draft changed during import. Try again.");
        draft = updated;
        changed();
        draw();
        status.textContent = "Local profile loaded. Review the locations and guides, then save and preview.";
      } catch (error) { status.textContent = error.message; }
      finally { busy = false; event.target.value = ""; updateActions(); }
      return;
    }
    if (event.target.matches("[data-import-areas]") && event.target.files.length) {
      try {
        const {additions,links} = mergeWebsiteAreas(await event.target.files[0].text(), draft.areas, draft.redirects);
        draft.areas.push(...additions);
        draft.redirects.push(...links);
        changed();
        draw();
        status.textContent = `Added ${additions.length} delivery pages and ${links.length} links. Review coverage and descriptions before publishing.`;
      } catch (error) { status.textContent = error.message; }
      finally { event.target.value = ""; }
      return;
    }
    if (event.target.matches("[data-gallery-upload]")) return uploadGallery(event.target);
    if (event.target.matches("[data-import-links],[data-import-history]") && event.target.files.length) return importTable(event.target);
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
    const bannerUpload = path.startsWith("shop.banners.");
    if (bannerUpload) {
      if (busy) { event.target.disabled = false; return; }
      busy = true;
      updateActions();
    }
    status.textContent = "Uploading photo…";
    try {
      const response = await fetch(endpoint + "/photos", {method:"POST", body:file, headers:staffLocationHeaders()});
      const result = await response.json();
      if (!response.ok || !result.photo) throw new Error(result.error || result.detail || "The photo could not be uploaded.");
      if (get(path) !== target) return;
      if (bannerUpload) Object.assign(target, {photo_alt:"", focus:"center"});
      target.photo = result.photo;
      changed();
      draw(path);
    } catch (error) {
      status.textContent = error.message;
    } finally {
      event.target.disabled = false;
      if (bannerUpload) { busy = false; updateActions(); }
    }
  };
  fields.onsubmit = event => {
    if (!event.target.matches("[data-web-search]")) return;
    event.preventDefault();
    search = event.target.querySelector("input").value.trim();
    catalogPage = 1;
    lookupCatalog();
  };
  fields.onclick = async event => {
    const button = event.target.closest("button");
    if (!button || button.disabled) return;
    if (button.hasAttribute("data-add-payment-logos")) {
      const input = fields.querySelector('[data-website-value="shop.footer_payments"]');
      const methods = input.value.split(",").map(value => value.trim()).filter(Boolean);
      const key = value => value.toLowerCase().replace(/[ -]/g, "").replace(/^amex$/, "americanexpress").replace(/^gpay$/, "googlepay");
      for (const name of ["Visa", "Mastercard", "American Express", "Discover", "Google Pay", "Apple Pay"]) {
        if (!methods.some(existing => key(existing) === key(name))) methods.push(name);
      }
      input.value = methods.join(", ");
      input.dispatchEvent(new Event("input", {bubbles:true}));
      input.focus();
      return;
    }
    if (button.dataset.copyCommand) { formatCopy(button); return; }
    if (button.hasAttribute("data-save-pos-product")) {
      if (busy) return;
      if (dirty) { status.textContent = "Save the website draft before editing the POS product."; return; }
      const index = Number(button.dataset.savePosProduct), item = model.catalog[index];
      const container = button.closest("details");
      if (!item?.id || !container) return;
      const expected = {fn_id:item.fn_id, sku:item.sku, name:item.name, price:item.raw_price,
        cost:item.cost, category:item.category, recipe:item.recipe ?? "", stock_status:item.stock_status, stock_quantity:item.stock_quantity};
      const body = {...expected, original_sku:item.sku, original_fn_id:item.fn_id, expected_product:expected,
        name:container.querySelector("[data-pos-name]").value,
        sku:container.querySelector("[data-pos-sku]").value,
        category:container.querySelector("[data-pos-category]").value,
        recipe:container.querySelector("[data-pos-recipe]").value,
        price:container.querySelector("[data-pos-price]").value,
        cost:container.querySelector("[data-pos-cost]").value,
        stock_status:container.querySelector("[data-pos-status]").value,
        stock_quantity:container.querySelector("[data-pos-quantity]").value};
      busy = true; fields.inert = true; updateActions();
      let saved = false;
      try {
        await jpost(`/api/catalog/products/${item.id}`, body, "PUT");
        saved = true;
        posEdits.delete(item.id);
        model = await jget(endpoint);
        draft = model.draft;
        prepareCategoryIds();
        draw(`products.${index}`);
        status.textContent = "POS product saved. Price and inventory are shared with the website.";
      } catch (error) {
        status.textContent = saved ? "POS product saved, but the website editor could not refresh. Reload before making more changes." : error.message;
        if (saved) { model = null; fields.inert = true; }
      } finally {
        busy = false;
        if (model) fields.inert = false;
        updateActions();
      }
      return;
    }
    if (button.matches("[data-check-site]")) return checkDraft(false);
    if (button.hasAttribute("data-review-page") && review && !dirty) {
      reviewPage += Number(button.dataset.reviewPage);
      showReviewResults();
      fields.querySelector("[data-check-result]").scrollIntoView({block:"start"});
      return;
    }
    if (button.hasAttribute("data-review-edit") && review && !dirty) {
      const row = review.review[Number(button.dataset.reviewEdit)];
      current = sections[row.section];
      const root = row.section === "shop" ? "shop" : `${row.section}.${row.index}`;
      draw(root);
      const item = fields.querySelector(`[data-website-item="${root}"]`);
      const control = (item || fields).querySelector(`[data-website-value="${root}.seo_title"]`);
      const details = control?.closest("details");
      if (details) details.open = true;
      control?.focus({preventScroll:true});
      (item || control || fields).scrollIntoView({block:"start"});
      return;
    }
    if (button.matches("[data-withdraw]")) {
      const reference = fields.querySelector("[data-withdraw-ref]").value.trim();
      if (!reference || !confirm("Withdraw this imported summary from customer history? " + reference)) return;
      try {
        await jpost(endpoint + "/history/withdraw", {reference});
        status.textContent = "Summary withdrawn.";
      } catch (error) { status.textContent = error.message; }
      return;
    }
    if (button.matches("[data-inbox-toggle],[data-inbox-refresh],[data-inbox-page],[data-inquiry]")) {
      if (button.hasAttribute("data-inbox-toggle")) { closedInbox = !closedInbox; inboxOffset = 0; }
      if (button.dataset.inboxPage) inboxOffset = Math.max(0, inboxOffset + Number(button.dataset.inboxPage));
      if (button.dataset.inquiry) {
        try { await jpost(endpoint + "/inquiries/" + button.dataset.inquiry, {closed:!closedInbox}); }
        catch (error) { status.textContent = error.message; return; }
      }
      if (current === "inbox") draw();
      return;
    }
    if (button.matches("[data-refresh-website-orders]")) { loadOrders(); return; }
    if (button.matches("[data-refresh-stock-holds]")) { loadStockHolds(); return; }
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
    } else if (button.hasAttribute("data-restore-banner")) {
      const banners = draft.shop.banners;
      banners[bannerKey] = {skip:!!banners[bannerKey].skip};
      changed(); draw();
    } else if (button.hasAttribute("data-clear-web-logo")) {
      set("shop.logo", ""); changed(); draw("shop");
    } else if (clearWebPhoto) {
      set(`${clearWebPhoto}.photo`, "");
      changed(); draw(clearWebPhoto);
    } else if (button.matches("[data-website-address]")) {
      if (confirm(`Use ${model.address_target} for the published site and saved draft? Other draft changes will stay unpublished.`)) {
        commit("address");
      }
    } else if (button.matches("[data-website-publish]")) {
      await checkDraft(true);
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
    if (focusProduct && !model.catalog.some(item => item?.id === focusProduct.id)) {
      if (draft.products.some(row => row.sku === focusProduct.sku || (focusProduct.fn_id && row.fn_id === focusProduct.fn_id)))
        throw new Error("This product has an ambiguous website link. Resolve it in website settings before editing.");
      draft.products.push({sku:focusProduct.sku || "", fn_id:focusProduct.fn_id || "", listed:false,
        featured:false, checkout_addon:false, availability:"call", sizes:[]});
      model.catalog.push({...focusProduct, raw_price:focusProduct.price,
        price:focusProduct.price == null ? null : Math.round(Number(focusProduct.price) * 100)});
      changed();
    }
    draw();
    status.textContent = dirty ? "Save this hidden product draft to start managing its website details." : help;
  } catch (error) {
    status.textContent = error.message;
  }
  updateActions();
  return {hasUnsaved: () => dirty || posEdits.size > 0, isBusy: () => busy};
}



