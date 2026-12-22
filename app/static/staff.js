/* Staff workspaces. Every action also has a server-side permission check. */
"use strict";

let activeStaff = null;
const permissions = name => Boolean(activeStaff?.permissions.includes(name));
const staffRoles = {
  manager: "Location manager", sales: "Sales / counter", designer: "Designer",
  dispatcher: "Dispatcher", driver: "Delivery driver", bookkeeper: "Bookkeeper",
  events: "Event proposals", account_history: "Company customer history",
  collect: "Collect house-account payments", balance_review: "Verify receivable balances",
  approve_refunds: "Approve and issue refunds (including cards)",
  refund_collection: "Record house-account refunds only", write_off: "Post invoice write-offs",
  payroll_view: "View payroll and wages", payroll_prepare: "Prepare payroll", payroll_approve: "Approve payroll",
  payroll_export: "Download payroll files", payroll_reconcile: "Record provider results",
  timeclock_only: "Timeclock Only", time_self: "Use Timeclock", time_approve: "Review branch timecards",
};
const tabPermissions = {
  "web-orders": "sell", "fsn-orders": "sell", "fsn-florists": "sell", "fsn-history": "sell", "wire-ledger": "companyReports",
  today: "orders", orders: "orders", "cod-orders":"sell", standing: "standing", customers: "account_history",
  catalog: "catalog", new: "sell", drafts: "sell", deliveries: "dispatch", pipeline: "events",
  proposals: "events", "event-calendar": "events", ledger: "reports", reports: "reports",
  "ledger-tax": "reports", "ledger-house": "reports", "ledger-house-invoices": "reports", "ledger-aging": "reports", "ledger-receivables": "companyReports",
  "ledger-review": "companyReports", "late-fees": "companyReports", "ledger-gifts": "admin", billing: "admin",
  "event-galleries": "admin", search: "orders", settings: "admin", "wire-services": "admin",
  "customer-duplicates": "admin", "staff-admin": "admin", "delivery-log-admin": "admin",
  "store-locations": "admin", "branch-settings": "branch_settings", production: "production", "driver-stops": "drive", "delivery-history": "any",
  collections: "accountActions", "branch-closeout": "reports", "timeclock-dashboard": "time_approve",
  "timeclock-mine": "time_self", payroll: "payroll_view", profile: "any",
};

// Navigation can omit a redundant entry without denying its contextual action.
function mayNavigate(tab) {
  return mayOpen(tab) && !(tab === "collections" && mayOpen("ledger-receivables"));
}

function mayOpen(tab) {
  if (!activeStaff) return false;
  const permission = tabPermissions[tab];
  if (permission === "admin") return activeStaff.admin;
  if (permission === "companyReports") return activeStaff.company_reports;
  if (permission === "any") return true;
  if (permission === "accountActions") return activeStaff.location != null && ["collect","refund_collection","write_off"].some(permissions);
  if (permission === "catalog") return ["sell", "production", "events"].some(permissions);
  if (activeStaff.location == null && ["new","drafts","cod-orders","collections","branch-settings"].includes(tab)) return false;
  return permissions(permission);
}

function staffLocationHeaders() {
  return activeStaff ? {"X-POS-Location": activeStaff.location ?? "all", "X-POS-Register": activeStaff.register ?? "none"} : {};
}

function bindDisplaySettings(saved) {
  const settings = $("#display-settings");
  const form = $("#display-form");
  const {text_size: size, bold} = form.elements;
  const reset = $("#display-reset"), status = $("#display-status"), save = form.querySelector('[type="submit"]');
  const defaults = {text_size: 100, bold: true};
  let preferences = saved ?? defaults;

  function apply({text_size, bold: weight}) {
    document.documentElement.dataset.textSize = text_size;
    document.documentElement.toggleAttribute("data-bold-text", weight);
  }

  function show(values) {
    size.value = values.text_size;
    bold.checked = values.bold;
    apply(values);
    status.hidden = true;
  }

  function values() {
    return {text_size: Number(size.value), bold: bold.checked};
  }

  show(preferences);
  settings.hidden = false;
  form.onchange = () => show(values());
  reset.onclick = () => show(defaults);
  settings.addEventListener("toggle", () => {
    if (!settings.open && !save.disabled) show(preferences);
  });
  document.addEventListener("pointerdown", event => {
    if (settings.open && !settings.contains(event.target)) settings.open = false;
  });
  settings.addEventListener("keydown", event => {
    if (settings.open && event.key === "Escape") {
      settings.open = false;
      settings.querySelector("summary").focus();
    }
  });
  form.onsubmit = async event => {
    event.preventDefault();
    const selected = values();
    size.disabled = bold.disabled = save.disabled = reset.disabled = true;
    status.hidden = true;
    try {
      const result = await jpost("/api/staff/display", selected);
      preferences = result.display;
      show(preferences);
      status.textContent = "Display preferences saved.";
    } catch (error) {
      status.textContent = error.message;
    } finally {
      size.disabled = bold.disabled = save.disabled = reset.disabled = false;
      if (!settings.open) show(preferences);
      else status.hidden = false;
    }
  };
}

async function readStaffSession() {
  try {
    return await jget("/api/staff/session");
  } catch (error) {
    // Retry this read once on a transient server failure. Never retry a login,
    // a permission failure, or any operation that modifies shop data.
    if (![500, 502, 503, 504].includes(error.status)) throw error;
    await new Promise(resolve => setTimeout(resolve, 350));
    return jget("/api/staff/session");
  }
}

async function startStaffWorkspace() {
  activeStaff = await readStaffSession();
  bindDisplaySettings(activeStaff.display);
  if (globalThis.POSPaymentRequests) await POSPaymentRequests.start();
  const select = $("#active-location");
  const options = activeStaff.locations.map(location => new Option(location.name, String(location.id)));
  if (activeStaff.company_reports && (options.length > 1 || activeStaff.location == null)) options.push(new Option("All locations", ""));
  if (!options.length) options.push(new Option("No assigned locations", ""));
  select.replaceChildren(...options);
  select.value = activeStaff.location ?? "";
  select.disabled = options.length < 2;
  select.onchange = async () => {
    if (state.tab === "new" && (formItems.length || Object.values(intakeAddressValues("f-address")).some(Boolean)
        || Object.values(intakeAddressValues("f-sender-address")).some(Boolean) || cust) &&
        !window.confirm("Switch location and discard this unsaved order?")) {
      select.value = activeStaff.location ?? "";
      return;
    }
    try {
      await jpost("/api/staff/location", {location_id: select.value ? Number(select.value) : null});
      window.location.reload();
    } catch (error) {
      select.value = activeStaff.location ?? "";
      toast(error.message, false);
    }
  };
  const register = $("#active-register");
  const registers = activeStaff.registers || [];
  register.replaceChildren(...registers.map(item => new Option(item.name, String(item.id))));
  register.value = activeStaff.register ?? "";
  register.disabled = registers.length < 2;
  register.parentElement.hidden = !permissions("sell") || registers.length < 2;
  register.onchange = async () => {
    try {
      await jpost("/api/staff/register", {register_id: Number(register.value)});
      activeStaff.register = Number(register.value);
      if (state.tab === "new") {
        const controls = await jget("/api/settings?view=location");
        shopSettings = Object.fromEntries(controls.map(row => [row.key, row.value]));
      } else {
        await show(state.tab);
      }
    } catch (error) {
      register.value = activeStaff.register ?? "";
      toast(error.message, false);
    }
  };
  $("#current-staff").textContent = activeStaff.name;
  if (typeof bindTimeclockTerminal === "function") bindTimeclockTerminal();
  for (const button of $$("[data-tab]")) button.hidden = !mayNavigate(button.dataset.tab);
  for (const provider of $$("[data-wire-provider]")) provider.hidden = true;
  $("#retail-register-link").hidden = !permissions("sell") || activeStaff.location == null;
  if ($("#quick-ticket-entry")) $("#quick-ticket-entry").hidden = !permissions("sell") || activeStaff.location == null;
  $("#driver-delivery-log").hidden = !permissions("drive");
  for (const group of $$("#tabs > .nav-group:not(#nav-admin)")) {
    group.hidden = !group.querySelector("[data-tab]:not([hidden])");
  }
  syncSettingsNavigation();
  bindAdminNavigation();
  matchMedia("(max-width: 760px)").addEventListener("change", event => {
    if (!event.matches) setMenu(false);
  });
  $("#global-search").hidden = !mayOpen("search");
  $("#q").placeholder = activeStaff.admin ? "Customer, order or card last 4" : "Search customers & orders";
  $("#shop-brand-home").dataset.tab = mayOpen("today") ? "today" : (Object.keys(tabPermissions).find(mayOpen) || "profile");
  $("#shop-brand-home").hidden = false;
  loadWorkspaceBrand();
  if (typeof startRetailEmbeddedWorkflow === "function" && await startRetailEmbeddedWorkflow()) return;
  const tab = location.hash.slice(1);
  await show(WORKSPACES[tab] && mayOpen(tab) ? tab : $("#shop-brand-home").dataset.tab);
}

let employeeContext = {worker:null};
let employeeNavigation = 0;
function employeeProfileTabs(worker, section) {
  if(!activeStaff?.admin || !worker)return "";
  return `<nav class="bar employee-profile-tabs" aria-label="Employee profile sections">${[["identity","Identity & access"],["time","Time & pay"],["payroll","Payroll setup"]].map(([id,label])=>`<button type="button" data-employee-section="${id}" data-employee-id="${Number(worker)}" aria-current="${id===section?"page":"false"}">${label}</button>`).join("")}</nav>`;
}
function bindEmployeeProfileTabs(root) {
  for(const button of root.querySelectorAll("[data-employee-section]"))button.onclick=async()=>{
    const navigation=++employeeNavigation, worker=Number(button.dataset.employeeId);
    employeeContext={worker};
    const section=button.dataset.employeeSection;
    if(section==="identity")return show("staff-admin");
    selectedTimeWorker=employeeContext.worker;
    if(section==="time") {timeDashboardSection="workers";return show("timeclock-dashboard");}
    try {
      const settings=await timeRead("settings");
      if(navigation!==employeeNavigation || employeeContext.worker!==worker || button.isConnected===false)return;
      const person=settings.profiles.find(p=>p.worker===worker);
      if(!person){toast("Set up this employee’s Time & pay profile before payroll settings.",false);timeDashboardSection="workers";return show("timeclock-dashboard");}
      payrollQuery={schedule:person.schedule};payrollView="process";return show("payroll");
    }catch(error){toast(error.message,false);}
  };
}

async function renderStaffAdmin() {
  const result = await jget("/api/admin/staff");
  if (state.tab !== "staff-admin") return;
  const {rows, locations, roles, extra_permissions: extras} = result;
  $("#view").innerHTML = `${pageHeading("Staff & locations")}
    <section class="panel"><h2>Staff accounts</h2>
      <label>Account <select id="staff-pick"><option value="">New staff account</option>${rows.map(row =>
        `<option value="${row.id}">${esc(row.name)}${row.active ? "" : " (disabled)"}${row.must_change_password ? " (password change required)" : ""}</option>`).join("")}</select></label>
      <form id="staff-form">
        <div class="bar"><label>Name <input name="name" required maxlength="100"></label>
          <label>Username <input name="username" required maxlength="100"></label>
          <label>Login email (optional) <input name="email" type="email" maxlength="254"></label>
          <label>Password (6 or more characters) <input name="password" type="password" minlength="6" maxlength="256" autocomplete="new-password"></label></div>
        <label id="staff-change-option"><input type="checkbox" name="must_change_password">
          Require password change at next sign-in</label>
        <p class="sub">Leave unchecked to keep the assigned password. To remove an existing prompt, leave the password blank, uncheck the box and save. Changing this setting signs the employee out.</p>
        <div class="bar"><label>Company access <select name="company_role"><option value="">Branch roles only</option>
          <option value="bookkeeper">Company bookkeeper</option>${activeStaff.owner ? '<option value="admin">Administrator</option>' : ""}</select></label>
          <label><input type="checkbox" name="active" checked> Active</label></div>
        <div id="staff-grants"></div><button type="submit">Save account</button>
      </form>
    </section><section class="panel"><h2>Locations</h2>
      <button type="button" data-tab="store-locations">Manage store locations and contacts</button>
    </section>`;
  const pick = $("#staff-pick"), form = $("#staff-form");
  const showGrants = () => {
    const row = rows.find(item => String(item.id) === pick.value);
    form.reset();
    for (const name of ["name", "username", "email", "company_role"]) form.elements[name].value = row?.[name] || "";
    form.elements.active.checked = row ? Boolean(row.active) : true;
    const password = form.elements.password;
    password.required = !row;
    password.placeholder = row ? "Leave blank to keep current password" : "";
    const change = form.elements.must_change_password;
    const saved = Boolean(row?.must_change_password);
    change.checked = saved;
    let chosen = false;
    change.onchange = () => { chosen = true; };
    password.oninput = () => {
      if (!chosen) change.checked = password.value ? false : saved;
    };
    const editable = row?.company_role !== "owner" && (row?.company_role !== "admin" || activeStaff.owner);
    for (const field of form.elements) field.disabled = !editable;
    $("#staff-grants").innerHTML = locations.filter(loc => loc.active).map(loc => `<fieldset><legend>${esc(loc.name)}</legend>
      <div class="bar">${[...roles, ...extras.filter(role => !role.startsWith("payroll_"))].map(role => `<label><input type="checkbox" data-role="${esc(role)}" data-location="${loc.id}"
      ${row?.grants.some(g => g.location_id === loc.id && g.grant_name === role) ? "checked" : ""} ${editable ? "" : "disabled"}>
      ${esc(staffRoles[role] || role)}</label>`).join("")}</div>
      <details><summary>Payroll access</summary><div class="bar">${extras.filter(role => role.startsWith("payroll_")).map(role => `
        <label><input type="checkbox" data-role="${esc(role)}" data-location="${loc.id}"
        ${row?.grants.some(g => g.location_id === loc.id && g.grant_name === role) ? "checked" : ""}
        ${editable && activeStaff.owner ? "" : "disabled"}> ${esc(staffRoles[role])}</label>`).join("")}</div></details>
      </fieldset>`).join("");
  };
  const profileSections=document.createElement("div");
  pick.parentElement.after(profileSections);
  const selectEmployee=()=>{employeeContext={worker:pick.value?Number(pick.value):null};showGrants();profileSections.innerHTML=employeeProfileTabs(employeeContext.worker,"identity");bindEmployeeProfileTabs(profileSections);};
  if(rows.some(row=>row.id===employeeContext.worker))pick.value=String(employeeContext.worker);
  pick.onchange = selectEmployee;
  selectEmployee();
  form.onsubmit = async event => {
    event.preventDefault();
    try {
      const values = Object.fromEntries(new FormData(form));
      const grants = [...form.querySelectorAll("[data-role]:checked")].map(input =>
        ({location_id: Number(input.dataset.location), grant_name: input.dataset.role}));
      const row = rows.find(item => String(item.id) === pick.value);
      const required = form.elements.must_change_password.checked;
      delete values.must_change_password;
      if (values.password) values.must_change_password = required;
      else if (required !== Boolean(row?.must_change_password)) values.current_password_requires_change = required;
      await jpost("/api/admin/staff", {...values, id: pick.value ? Number(pick.value) : null,
        active: form.elements.active.checked, company_role: values.company_role || null, grants});
      toast("Staff account saved");
      await renderStaffAdmin();
    } catch (error) { toast(error.message, false); }
  };
}

const storeContactLabels = {
  shop_addr1:"Street address", shop_addr2:"City, state and ZIP", shop_phone:"Phone",
  shop_email:"Email", shop_website:"Website", hours:"Business hours"
};

const storeAvailability = {
  online: "POS and storefront checkout",
  pos: "POS only",
  inactive: "Inactive everywhere"
};

function storeMode(row) {
  if (!row.active) return "inactive";
  return row.storefront_selectable === false ? "pos" : "online";
}

async function renderStoreDirectory() {
  const directory = await jget("/api/admin/locations");
  if (state.tab !== "store-locations") return;
  const root = $("#view");
  root.innerHTML = `${pageHeading("Store locations")}
    <p>Manage every store without switching registers. Delivery routes start at the address of the store fulfilling the ticket.</p>
    <button type="button" data-store-edit="">Add store</button>
    <div class="store-directory">${directory.rows.map(row=>{
      const info={...row.defaults,...row.contacts};
      return `<section class="panel">
        <div class="sub">${esc(row.code)} · ${storeAvailability[storeMode(row)]}</div>
        <h2>${esc(row.name)}</h2>
        ${info.shop_addr1 && info.shop_addr2 ? "" : '<p class="notice">Delivery starting address incomplete</p>'}
        <dl>${Object.entries(storeContactLabels).map(([key,label])=>
          `<dt>${label}</dt><dd>${esc(info[key] || "—")}</dd>`).join("")}</dl>
        <button type="button" data-store-edit="${row.id}">Edit store</button>
      </section>`;
    }).join("")}</div>`;
  for (const button of root.querySelectorAll("[data-store-edit]")) {
    button.onclick=()=>editStore(directory.rows.find(r=>r.id===Number(button.dataset.storeEdit)) ||
      {id:null,name:"",code:"",active:true,contacts:{},defaults:directory.defaults});
  }
}

function editStore(row) {
  const dialog=document.createElement("dialog");
  dialog.className="store-editor";
  const info={...row.defaults,...row.contacts};
  dialog.innerHTML=`<form>
    <h2>${row.id?"Edit store":"Add store"}</h2>
    <div class="store-fields">
      <label>Store name<input name="name" required maxlength="100" value="${esc(row.name)}"></label>
      <label>Store code<input name="code" required maxlength="12" pattern="[A-Za-z0-9\\-]+" value="${esc(row.code)}"></label>
    </div>
    <label>Store availability
      <select name="availability" aria-describedby="store-availability-help">
        ${Object.entries(storeAvailability).filter(([key])=>row.id!==1 || key!=="inactive")
          .map(([key,label])=>`<option value="${key}" ${key===storeMode(row)?"selected":""}>${label}</option>`).join("")}
      </select>
    </label>
    <p class="sub" id="store-availability-help">Choose POS only to keep this store available to authorized staff and hide it at website checkout.</p>
    <h3>Delivery address and contact information</h3>
    <div class="store-fields">${Object.entries(storeContactLabels).map(([key,label])=>{
      const custom=Object.hasOwn(row.contacts,key);
      const type={shop_phone:"tel",shop_email:"email",shop_website:"url"}[key]||"text";
      return `<div><label>${label}${key==="hours"?
        `<textarea name="hours" maxlength="500" rows="3">${esc(info[key])}</textarea>`:
        `<input name="${key}" inputmode="${type}" maxlength="500" value="${esc(info[key])}">`}</label>
        ${custom?`<label class="sub"><input type="checkbox" data-reset="${key}"> Use default (${esc(row.defaults[key]||"blank")})</label>`:
          row.defaults[key]?'<small>Using the shared default</small>':""}</div>`;
    }).join("")}</div>
    <p role="alert" class="err"></p>
    <div class="bar"><button type="submit">Save store</button>
      <button type="button" class="secondary" data-cancel>Cancel</button></div>
  </form>`;
  document.body.append(dialog);
  dialog.onclose=()=>dialog.remove();
  const form=dialog.querySelector("form"), fields=form.elements;
  form.querySelector("[data-cancel]").onclick=()=>dialog.close();
  for(const reset of form.querySelectorAll("[data-reset]")){
    reset.onchange=()=>{fields.namedItem(reset.dataset.reset).disabled=reset.checked;};
  }
  form.onsubmit=async event=>{
    event.preventDefault();
    const contacts={};
    for(const key of Object.keys(storeContactLabels)){
      const input=fields.namedItem(key);
      if(input.disabled) contacts[key]=null;
      else if(input.value!==info[key]) contacts[key]=input.value;
    }
    const save=form.querySelector('[type="submit"]');
    save.disabled=true;
    try {
      const mode=fields.availability.value;
      await jpost("/api/admin/locations",{id:row.id,name:fields.namedItem("name").value,
        code:fields.code.value,active:mode!=="inactive",storefront_selectable:mode==="online",contacts});
      // Reload the store selector, branding and register permissions on this same settings tab.
      window.location.reload();
    } catch(error) {
      form.querySelector('[role="alert"]').textContent=error.message;
      save.disabled=false;
    }
  };
  dialog.showModal();
}

async function renderBranchSettings() {
  const settings = await jget("/api/location/settings");
  if (state.tab !== "branch-settings") return;
  $("#view").innerHTML = `${pageHeading("Location settings")}${activeStaff.admin ?
    '<p><button type="button" data-tab="store-locations">Manage addresses and contacts for all stores</button></p>' : ""}<form id="branch-settings" class="panel">
    ${Object.entries(settings).map(([key, field]) => {
      const zipList = key === "delivery_zip_prices";
      const choices = key === "delivery_mileage_basis" ? settingChoices[key] :
        ["delivery_zip_enabled", "delivery_distance_enabled"].includes(key) ? [["0","Off"],["1","On"]] : null;
      const control = choices ? `<select name="${esc(key)}">${settingOptions(choices, field.value)}</select>`
        : key === "hours" ? `<textarea name="hours" maxlength="500">${esc(field.value)}</textarea>`
        : `<input name="${esc(key)}" value="${esc(field.value)}" maxlength="500">`;
      return `<div class="setting-scope">${zipList ? zipPriceEditor(field.value, true) :
        `<div class="bar"><label>${esc(field.label)} ${control}</label></div>`}
        <p class="sub">Effective source: ${field.source === "location" ? "Location override" : "Inherited default"} ·
        ${zipList ? "A location list replaces the entire default ZIP list." : "Default: " + esc(field.inherited_value || "Empty / not configured")}</p>
        ${field.source === "location" ? `<label><input type="checkbox" data-inherit-setting="${esc(key)}"> Use inherited default after saving</label>` : ""}</div>`;
    }).join("")}
    <button type="submit">Save location settings</button></form><div id="register-settings"></div>`;
  if (activeStaff.admin) await renderRegisterSettings($("#register-settings"));
  if (state.tab !== "branch-settings") return;
  bindZipPrices($("#branch-settings"));
  for (const toggle of $("#branch-settings").querySelectorAll("[data-inherit-setting]")) toggle.onchange = () => {
    const control = $("#branch-settings").elements[toggle.dataset.inheritSetting];
    (control.closest("[data-zip-editor]") || control).disabled = toggle.checked;
  };
  $("#branch-settings").onsubmit = async event => {
    event.preventDefault();
    try {
      const values = Object.fromEntries(new FormData(event.currentTarget));
      const inherit = [...event.currentTarget.querySelectorAll("[data-inherit-setting]:checked")].map(input => input.dataset.inheritSetting);
      await jpost("/api/location/settings", {...Object.fromEntries(Object.entries(values).filter(([key,value]) => value !== settings[key].value)), _inherit:inherit});
      if (inherit.includes("display_time_zone") || values.display_time_zone !== settings.display_time_zone.value) activeStaff = await jget("/api/staff/session");
      toast("Location settings saved");
      await renderBranchSettings();
    } catch (error) { toast(error.message, false); }
  };
}

async function renderRegisterSettings(panel) {
  const {rows, inherited = {}} = await jget("/api/admin/registers");
  if (!panel.isConnected) return;
  const fields = {receipt_mode:"Connection", receipt_address:"LAN printer address", receipt_queue:"CUPS queue",
    receipt_width:"Paper width", receipt_drawer:"Drawer connector", receipt_cut:"Cut paper"};
  panel.innerHTML = `<section class="panel"><h2>Registers</h2><label>Register <select><option value="">New register</option>
    ${rows.map(row => `<option value="${row.id}">${esc(row.name)}${row.active ? "" : " (inactive)"}</option>`).join("")}</select></label>
    <form><label>Register name <input name="name" maxlength="100" required></label>
    <label><input name="active" type="checkbox" checked> Active</label>
    ${Object.entries(fields).map(([key,label]) => `<label>${label} <input name="${key}" maxlength="200" placeholder="Use location setting"></label>`).join("")}
    <p class="sub">Blank fields inherit the location value. Saving a blank field removes its register override.</p>
    <p class="sub" data-register-scope></p><button type="button" class="secondary" data-reset-register>Use location defaults for all printer fields</button>
    <button>Save register</button></form></section>`;
  const pick = panel.querySelector("select"), form = panel.querySelector("form");
  pick.onchange = () => {
    const row = rows.find(item => String(item.id) === pick.value);
    form.elements.name.value = row?.name || "";
    form.elements.active.checked = row ? Boolean(row.active) : true;
    for (const key of Object.keys(fields)) form.elements[key].value = row?.settings[key] ?? "";
    panel.querySelector("[data-register-scope]").textContent=Object.entries(fields).map(([key,label])=>`${label}: ${row?.settings[key] || inherited[key] || "Not configured"} (${row?.settings[key] ? "register override" : "location default"})`).join(" · ");
  };
  panel.querySelector("[data-reset-register]").onclick=()=>{for(const key of Object.keys(fields))form.elements[key].value="";panel.querySelector("[data-register-scope]").textContent="Will use location defaults after saving.";};
  pick.onchange();
  form.onsubmit = async event => {
    event.preventDefault();
    try {
      const settings = Object.fromEntries(Object.keys(fields).map(key => [key,form.elements[key].value.trim()]).filter(([,value]) => value));
      await jpost("/api/admin/registers", {id:pick.value ? Number(pick.value) : null,
        name:form.elements.name.value,active:form.elements.active.checked,settings});
      window.location.reload();
    } catch (error) { toast(error.message, false); }
  };
}

function renderStaffProfile() {
  $("#view").innerHTML = `${pageHeading(activeStaff.name)}
    <form id="staff-login-email" class="panel">
      <h2>Login email</h2>
      <label>Email address (optional) <input name="email" type="email" maxlength="254" autocomplete="email" value="${esc(activeStaff.email)}"></label>
      <label>Current password <input type="password" name="current_password" autocomplete="current-password" required></label>
      <button>Save login email</button>
    </form>
    <form id="staff-password" class="panel">
    <h2>Change password</h2><label>Current password <input type="password" name="current_password" autocomplete="current-password" required></label>
    <label>New password (6 or more characters) <input type="password" name="password" autocomplete="new-password" minlength="6" maxlength="256" required></label>
    <button>Change password</button></form>`;
  $("#staff-login-email").onsubmit = async event => {
    event.preventDefault();
    const form = event.currentTarget, submit = form.querySelector("button");
    const data = Object.fromEntries(new FormData(form));
    form.elements.current_password.value = "";
    submit.disabled = true;
    try {
      const {email} = await jpost("/api/staff/login-email", data);
      activeStaff.email = email;
      form.elements.email.value = email ?? "";
      toast("Login email saved");
    } catch (error) { toast(error.message, false); }
    finally { submit.disabled = false; }
  };
  $("#staff-password").onsubmit = async event => {
    event.preventDefault();
    const form = event.currentTarget;
    try {
      await jpost("/api/staff/password", Object.fromEntries(new FormData(form)));
      form.reset();
      toast("Password updated");
    } catch (error) { toast(error.message, false); }
  };
}

async function renderProduction() {
  const {rows} = await jget("/api/production");
  if (state.tab !== "production") return;
  $("#view").innerHTML = `${pageHeading("Production queue")}${rows.map(row => `<section class="panel">
    <h2>Order ${esc(row.increment_id)} · ${esc(row.shipping_name || "Order")}</h2>
    <p>${esc(dateLabel(row.delivery_date, "short"))} ${statusBadge(row.detail_status)} ${ticketPrintBadge(row)}</p>
    <ul>${row.items.map(item => `<li>${esc(item.qty)} × ${esc(item.name)} ${esc(item.variant || "")}</li>`).join("")}</ul>
    <p>${esc(row.card_message || "")}</p>
    <label>Design notes <textarea data-design-notes="${row.entity_id}" maxlength="4000">${esc(row.design_notes || "")}</textarea></label>
    <button data-save-design="${row.entity_id}">Save design notes</button>
    <a href="/print/${row.entity_id}/ticket?format=current" target="_blank" rel="noopener">Work ticket</a>
    <button data-ready="${row.entity_id}">Mark ready</button></section>`).join("") || "<p>No orders in production.</p>"}`;
  for (const button of $$("[data-save-design]")) button.onclick = async () => {
    const id = button.dataset.saveDesign;
    try { await jpost(`/api/order/${id}/design-notes`, {notes:$(`[data-design-notes="${id}"]`).value}); toast("Design notes saved"); }
    catch (error) { toast(error.message, false); }
  };
  for (const button of $$("[data-ready]")) button.onclick = async () => {
    try { await jpost(`/api/production/${button.dataset.ready}/ready`, {}); await renderProduction(); }
    catch (error) { toast(error.message, false); }
  };
}

async function renderDriverStops() {
  const {rows} = await jget("/api/driver/stops");
  if (state.tab !== "driver-stops") return;
  $("#view").innerHTML = `${pageHeading("My delivery stops", "", '<a class="btn primary" href="/delivery-log">Open shared Delivery Log</a>')}${rows.map(row => `<section class="panel" data-driver-stop="${row.entity_id}">
    <h2 class="contact-lines">${esc(row.recipient_name || row.shipping_name || row.increment_id)}</h2>
    <p>${esc(dateLabel(row.delivery_date, "short"))} · ${statusBadge({delivered:"Delivered", attempted:"Attempted", assigned:"Assigned"}[row.outcome] || row.outcome)}</p>
    <address class="contact-lines">${esc(row.display_address || row.shipping_addr_raw || "Address needed")}</address>${row.phone ? `<p><a href="tel:${esc(row.phone.replace(/[^+0-9]/g, ""))}">${esc(row.phone)}</a></p>` : ""}
    <p>${esc(row.delivery_instructions || "")}</p><button type="button" data-directions>Directions</button>
    ${row.outcome === "delivered" ? `<p>${esc(row.note || "")}</p>
      ${row.actual_miles != null ? `<p>${esc(row.actual_miles)} mi reported</p>` : ""}` : `<label>Delivery note <textarea maxlength="500"></textarea></label>
      <label>Actual miles for this delivery (optional) <input data-actual-miles type="number" inputmode="decimal" min="0" step="0.01"></label>
      <button data-outcome="attempted">Mark attempted</button><button data-outcome="delivered">Mark delivered</button>`}
    </section>`).join("") || "<p>No assigned stops.</p>"}`;
  for (const panel of $$("[data-driver-stop]")) {
    const row = rows.find(stop => String(stop.entity_id) === panel.dataset.driverStop);
    panel.querySelector("[data-directions]").onclick = () => openDeliveryDirections(row.directions_origin, row.shipping_addr_raw);
    for (const button of panel.querySelectorAll("[data-outcome]")) button.onclick = async () => {
      try {
        const outcome = button.dataset.outcome;
        const miles = panel.querySelector("[data-actual-miles]");
        if (outcome === "delivered" && !miles.reportValidity()) return;
        await jpost(`/api/driver/stops/${row.entity_id}`, {outcome, note:panel.querySelector("textarea").value,
          actual_miles: outcome === "delivered" ? miles.value : null});
        await renderDriverStops();
      } catch (error) { toast(error.message, false); }
    };
  }
}

function bindFulfillmentTransfer(panel, row, onSaved) {
  if (activeStaff.locations.length < 2) return;
  const source_location_id = row.fulfillment_location_id;
  const source = activeStaff.locations.find(location => location.id === source_location_id);
  if (!source) return;
  panel.insertAdjacentHTML("beforeend", `<strong>Origin store · ${esc(source.name)}</strong>`);
  const choices = activeStaff.locations.filter(location => location.id !== source_location_id && location.can_transfer);
  if (!source.can_transfer || !choices.length) return;
  panel.insertAdjacentHTML("beforeend", `<details><summary>Change origin store</summary>
    <p>Moves fulfillment and delivery routing. The sale and invoice stay with the original selling store.</p>
    <form class="bar" data-transfer><label>New origin store <select required><option value="">Choose store</option>${choices.map(location =>
      `<option value="${location.id}">${esc(location.name)}</option>`).join("")}</select></label>
    <label>Reason <input required maxlength="500"></label><button>Review change</button></form></details>`);
  panel.querySelector("[data-transfer]").onsubmit = async event => {
    event.preventDefault();
    const form = event.currentTarget;
    const location_id = Number(form.querySelector("select").value), reason = form.querySelector("input").value;
    try {
      const quote = await jpost(`/api/fulfillment/${row.entity_id}/quote`, {location_id,source_location_id});
      const detail = [quote.warning, quote.charge == null ? "" : `New delivery estimate ${money(quote.charge)}${quote.price_zip ? " for ZIP " + quote.price_zip : ""}.`].filter(Boolean).join(" ");
      if (!window.confirm(`Change origin from ${source.name} to ${choices.find(loc => loc.id === location_id).name}? ${detail} The posted invoice amount stays as billed.`)) return;
      await jpost(`/api/fulfillment/${row.entity_id}/transfer`, {location_id,source_location_id,reason,token:quote.token,confirmed:true});
      toast("Origin store changed");
      await onSaved();
    } catch (error) { toast(error.message, false); }
  };
}

async function bindDriverAssignment(panel, row) {
  if (!activeStaff.location || !permissions("dispatch")) return;
  const instructions = document.createElement("form");
  instructions.className = "bar";
  instructions.innerHTML = `<label>Delivery instructions <input maxlength="1000" value="${esc(row.delivery_instructions || "")}"></label><button>Save instructions</button>`;
  panel.append(instructions);
  instructions.onsubmit = async event => {
    event.preventDefault();
    try {
      await jpost(`/api/dispatch/${row.entity_id}/instructions`, {instructions:instructions.querySelector("input").value});
      await renderDeliveries();
    } catch (error) { toast(error.message, false); }
  };
  try {
    const {rows} = await jget("/api/dispatch/drivers");
    if (!panel.isConnected || panel.dataset.orderId !== String(row.entity_id) || !rows.length) return;
    const form = document.createElement("form");
    form.className = "bar";
    form.innerHTML = `<label>Driver <select required><option value="">Choose driver</option>${rows.map(driver =>
      `<option value="${driver.id}" ${driver.id === row.driver_id ? "selected" : ""}>${esc(driver.name)}</option>`).join("")}</select></label>
      <button>Assign stop</button>`;
    panel.append(form);
    form.onsubmit = async event => {
      event.preventDefault();
      try { await jpost(`/api/dispatch/${row.entity_id}/driver`, {driver_id:Number(form.querySelector("select").value)}); toast("Driver assigned"); }
      catch (error) { toast(error.message, false); }
    };
  } catch (error) { toast(error.message, false); }
}

function uniquePaymentKey() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), value => value.toString(16).padStart(2, "0")).join("");
}

let pendingCollection = null;

function collectionInvoiceDetailsMarkup(invoice) {
  const cost = value => value == null ? "Not recorded" : money(value);
  const totals = invoice.totals || {};
  const charges = [["Items subtotal", "subtotal"], ["Discount", "discount"], ["Delivery", "delivery_charge"],
    ["Wire-out fee", "wire_out_fee"], ["Original card fee", "cc_fee"], ["Tip", "tips"], ["Tax", "tax"],
    ["Invoice total", "invoice_total"], ["Account payments collected", "collected"],
    ["Written off", "written_off"], ["Amount due", "open_balance"]];
  return `<h4>Recipient</h4><p class="contact-lines">${esc(invoice.recipient || "Recipient not recorded")}</p>
    <h4>Items ordered</h4>${invoice.items?.length ? `<div class="table-scroll" tabindex="0" role="region" aria-label="Invoice items">
      <table class="grid"><thead><tr><th>Item</th><th class="num">Quantity</th><th class="num">Unit price</th>
      <th class="num">Discount</th><th class="num">Tax</th><th class="num">Line total</th></tr></thead><tbody>
      ${invoice.items.map(item => `<tr><td>${esc(item.name || "Item not recorded")}${item.variant ? `<br>${esc(item.variant)}` : ""}</td>
        <td class="num">${esc(item.qty ?? "Not recorded")}</td><td class="num">${cost(item.price)}</td>
        <td class="num">${cost(item.discount)}</td><td class="num">${cost(item.tax)}</td><td class="num">${cost(item.row_total)}</td></tr>`).join("")}
      </tbody></table></div>` : '<p class="sub">Item details were not recorded for this invoice.</p>'}
    <dl class="collection-invoice-costs">${charges.filter(([, key]) => totals[key] || ["tax", "invoice_total", "open_balance"].includes(key))
      .map(([label, key]) => `<div><dt>${label}</dt><dd>${cost(totals[key])}</dd></div>`).join("")}</dl>`;
}

function bindCollectionInvoiceDetails(container, customerId) {
  for (const disclosure of container.querySelectorAll("[data-account-invoice]")) {
    const content = disclosure.querySelector("[data-invoice-details]");
    let loaded = false, loading = false;
    const load = async () => {
      if (!disclosure.open || loaded || loading) return;
      loading = true;
      content.textContent = "Loading invoice details…";
      try {
        const invoice = await jget(`/api/collections/accounts/${encodeURIComponent(customerId)}/invoices/${disclosure.dataset.accountInvoice}`);
        if (!disclosure.isConnected) return;
        content.innerHTML = collectionInvoiceDetailsMarkup(invoice);
        loaded = true;
      } catch (error) {
        if (!disclosure.isConnected) return;
        content.innerHTML = `<p class="err" role="alert">${esc(error.message)}</p><button type="button" class="secondary">Retry invoice details</button>`;
        content.querySelector("button").onclick = load;
      } finally { loading = false; }
    };
    disclosure.ontoggle = load;
  }
}

function bindCollectionCardTotal(form, total, endpoint, balance, hasOtherCharges) {
  let revision = 0;
  const update = async () => {
    const current = ++revision;
    total.hidden = form.elements.method.value !== "credit_card";
    total.replaceChildren();
    if (total.hidden) return;
    total.textContent = "Calculating total due for credit-card payment…";
    try {
      const quote = await jpost(endpoint + "/quote", {method: "credit_card", amount: balance.toFixed(2)});
      if (!form.isConnected || current !== revision) return;
      const label = hasOtherCharges ? "Credit-card total for payable invoices" : "Total due for credit-card payment";
      total.innerHTML = `<p>${label} <strong>${money(quote.total_cents / 100)}</strong></p>
        <p class="sub">Invoice balance ${money(quote.cents / 100)} + card fee ${money(quote.fee_cents / 100)}${quote.fee_tax_cents
          ? ` + tax on fee ${money(quote.fee_tax_cents / 100)}` : ""}.</p>
        <p class="sub">For a partial payment, enter the amount to apply to invoices before fees. Review payment shows the exact total to charge.</p>`;
    } catch (error) {
      if (!form.isConnected || current !== revision) return;
      total.textContent = `Credit-card total unavailable: ${error.message}`;
    }
  };
  form.elements.method.addEventListener("change", update);
  void update();
}

function openAccountCollection(key, goBack, backLabel) {
  if (!mayOpen("collections")) return;
  pendingCollection = {account: key.startsWith("customer:") ? Number(key.slice("customer:".length)) : key, goBack, backLabel};
  return show("collections");
}

// Each manually allocated amount is transmitted in integer cents. Blank rows
// are not selected; the server verifies the total and each current balance.
function collectionAllocationPayload(form) {
  if (form.elements.allocation_mode?.value !== "manual") return null;
  return Array.from(form.querySelectorAll("[data-allocate-invoice]"))
    .filter(input => input.value.trim() !== "" && Number(input.value) !== 0)
    .map(input => ({entity_id: Number(input.dataset.allocateInvoice), cents: Math.round(Number(input.value) * 100)}));
}

async function renderCollection() {
  const shortcut = pendingCollection;
  const inRegister = typeof retailWorkflowMode !== "undefined" && retailWorkflowMode === "house-payment";
  let accountPicker = null;
  pendingCollection = null;
  const types = await jget("/api/payment-types");
  if (state.tab !== "collections") return;
  const options = paymentOptions(types);
  const returnAction = shortcut?.goBack ? actionButton(esc(shortcut.backLabel), 'id="collection-back"') : "";
  $("#view").innerHTML = `${pageHeading(shortcut || inRegister ? "Apply account payment" : "House accounts due", "", returnAction)}
    ${inRegister ? '<div class="retail-account-layout"><aside id="retail-account-picker"></aside><div class="retail-account-workspace"><button type="button" id="retail-back-accounts" class="secondary">Accounts</button>' : ""}
    ${!inRegister && !shortcut ? '<section class="panel" id="collection-account-picker"></section>' : ""}
    <div id="collection-result" class="panel payment-result" aria-live="polite" tabindex="-1" hidden></div>
    <section class="panel" id="collection-invoices" aria-live="polite" hidden></section>
    <details class="panel">
      <summary>${shortcut ? "Find a different customer account" : "Find any customer account, including zero balances"}</summary>
      <label for="collection-customer">Name, company, email or phone</label>
      <input id="collection-customer" type="search" maxlength="120" autocomplete="off">
      <div id="collection-customers" class="bar" aria-live="polite"></div>
    </details>
    <details class="panel">
      <summary>Find an invoice by number</summary>
      <form id="collection-lookup" class="bar"><label>Invoice number <input name="invoice" maxlength="100" required></label><button>Find invoice</button></form>
    </details>
    <div id="collection-details"></div>${inRegister ? "</div></div>" : ""}`;
  const account = $("#collection-invoices"), details = $("#collection-details");
  const receipt = $("#collection-result");
  if (shortcut?.goBack) $("#collection-back").onclick = () => {
    if (!paymentInProgress) shortcut.goBack();
  };
  let selectedCustomer = null;
  let accountRevision = 0;
  let invoiceRevision = 0, paymentInProgress = false;

  async function loadAccount(customerId) {
    const revision = ++accountRevision;
    if (account.hidden) {
      account.hidden = false;
      account.textContent = "Loading open invoices…";
    }
    try {
      const {name, rows, open_balance, payable_balance, late_fees, store_credit_balance} = await jget(`/api/collections/accounts/${encodeURIComponent(customerId)}`);
      if (!account.isConnected || revision !== accountRevision) return;
      const canAdjust = permissions("refund_collection") || permissions("write_off");
      account.innerHTML = `<div class="panel-heading"><h2>${esc(name || "Customer account")}</h2>
        <p class="collection-balance">Account balance <strong>${money(open_balance)}</strong></p></div>
        ${store_credit_balance ? `<p><strong>Store credit available ${money(store_credit_balance)}</strong></p>` : ""}
        ${late_fees ? `<p class="sub">Includes ${money(late_fees)} in late fees. ${money(payable_balance)} can be applied to verified invoices here.</p>` : ""}
        ${payable_balance > 0 && permissions("collect") ? `<div class="collection-entry">
          <form id="account-payment" class="bar">
            <label>Payment type <select name="method">${options}${store_credit_balance > 0 ? '<option value="store_credit">Store credit</option>' : ""}</select></label>${checkNumberField("account-check-number")}
            <label>Payment amount (before fees) <input name="amount" type="number" inputmode="decimal" min=".01" step=".01" required></label>
            <label>Apply payment to <select name="allocation_mode"><option value="oldest">Oldest invoices first</option><option value="manual">Specific invoices</option></select></label>
            <div data-manual-allocation hidden><p>Enter the amount to apply to each invoice. Leave other invoices blank.</p>
              ${rows.map(row => `<label>Invoice ${esc(row.increment_id)} — ${money(row.open_balance)} due
                <input data-allocate-invoice="${row.entity_id}" type="number" inputmode="decimal" min="0" max="${row.open_balance.toFixed(2)}" step=".01" disabled></label>`).join("")}
              <button type="button" class="secondary" data-use-allocations>Use allocated total as payment amount</button>
            </div>
            ${cashTenderFields("account-cash")}
            <button type="button" data-pay-full class="secondary">Use full invoice balance</button><button type="submit">Review payment</button>
            <button type="button" class="secondary" data-account-split>Split Payment</button>
          </form><div id="account-card-total" class="collection-card-total" role="status" hidden></div>
          <div id="account-payment-review" aria-live="polite"></div></div>` : ""}
        <h3>Open invoices</h3>
        ${rows.length
        ? `<div class="collection-invoice-list">${rows.map(row => `<details class="collection-invoice" data-account-invoice="${row.entity_id}">
            <summary><span class="collection-invoice-summary"><span><strong>Invoice ${esc(row.increment_id)}</strong>
              <span class="sub">Ordered ${esc(dateLabel(row.business_date, "short"))} · Due ${esc(dateLabel(row.house_account_due_date, "short"))}</span></span>
              <strong>${money(row.open_balance)} due</strong></span></summary>
            <div data-invoice-details></div>
            ${canAdjust ? `<button type="button" class="mini" data-invoice="${row.entity_id}" aria-label="Review invoice ${esc(row.increment_id)}">Review invoice</button>` : ""}
          </details>`).join("")}</div>`
        : '<p class="sub">This account has no confirmed open invoices.</p>'}`;
      for (const button of account.querySelectorAll("[data-invoice]")) {
        button.onclick = () => loadInvoice(`/api/collections/${button.dataset.invoice}`, () => {
          if (selectedCustomer === customerId) loadAccount(customerId);
        });
      }
      const form = account.querySelector("#account-payment");
      bindCollectionInvoiceDetails(account, customerId);
      if (form) {
        bindCheckNumber(form.elements.method, form.elements.check_number);
        bindCashTender(form.elements.method, form.elements.cash_received, () => form.elements.amount.value, form.elements.amount);
        form.querySelector("[data-account-split]").onclick=async()=>{
          if(paymentInProgress)return;
          const selected=collectionAllocationPayload(form) || rows.map(row=>({
            entity_id:row.entity_id,cents:Math.round(row.open_balance*100)}));
          if(!selected.length || selected.some(row=>!(row.cents>0)))return toast("Choose invoices to pay.",false);
          paymentInProgress=true;
          try{
            await SplitPayments.account({get:jget,post:jpost},customerId,selected,name);
          }catch(error){toast(error.message,false);}
          finally{paymentInProgress=false;await loadAccount(customerId);}
        };
        bindAccountPayment(form, account.querySelector("#account-payment-review"), customerId, payable_balance);
        bindCollectionCardTotal(form, account.querySelector("#account-card-total"),
          `/api/collections/accounts/${encodeURIComponent(customerId)}`, payable_balance, open_balance > payable_balance);
      }
    } catch (error) {
      if (account.isConnected && revision === accountRevision) account.textContent = error.message;
    }
  }

  function showPayment(result) {
    if (result.cash_change_cents != null) toast("Payment recorded" + cashChangeText(result));
    accountPicker?.refresh();
    void offerPaidInvoiceCopies(result, receipt);
    receipt.innerHTML = `<p><strong>Payment recorded.</strong>${result.cents == null ? "" :
      ` ${money((result.applied_cents ?? result.cents) / 100)} applied · ${money(result.balance_cents / 100)} total due`}</p>
      ${result.store_credit_cents ? `<p><strong>Store credit issued ${money(result.store_credit_cents / 100)}</strong></p>` : ""}
      ${cashTenderSummary(result)}<button type="button" class="secondary">Print payment receipt</button>`;
    receipt.hidden = false;
    receipt.focus();
    const print = receipt.querySelector("button");
    print.onclick = async () => {
      print.disabled = true;
      try {
        const message = terminalPrint.hasReceipt() ? await terminalPrint.collectionReceipt(result.collection_id) : null;
        if (!message) await jpost(`/api/collections/receipt/${result.collection_id}`, {});
        toast(message || "Receipt sent");
      }
      catch (error) { toast(error.message, false); print.disabled = false; }
    };
  }

  function bindAccountPayment(form, review, customerId, balance) {
    const endpoint = `/api/collections/accounts/${encodeURIComponent(customerId)}`;
    const submit = form.querySelector('[type="submit"]');
    if(window.POSCardPointeProduction){
      const recover=document.createElement("button");
      recover.type="button";recover.className="secondary";recover.textContent="Recover previous card payment";
      form.append(recover);
      if(POSCardPointeProduction.recoveryNotice){
        const notice=document.createElement("p");notice.className="notice";notice.hidden=true;notice.setAttribute("role","status");
        form.append(notice);
        POSCardPointeProduction.recoveryNotice({get:jget},"collection",customerId).then(message=>{
          if(notice.isConnected && message){notice.textContent=message;notice.hidden=false;}
        }).catch(()=>{});
      }
      recover.onclick=async()=>{
        if(paymentInProgress)return;
        paymentInProgress=true;recover.disabled=true;review.textContent="Checking previous card payment…";
        try{
          const payment=await POSCardPointeProduction.restoreCollection({get:jget,post:jpost},customerId);
          if(payment.cancelled){review.textContent="Recovery cancelled.";return;}
          if(!payment.result?.ok)throw new Error("The saved payment could not be completed. Ask an administrator to review it.");
          showPayment(payment.result);loadAccount(customerId);
        }catch(error){if(review.isConnected)review.textContent=error.message;}
        finally{paymentInProgress=false;recover.disabled=false;}
      };
    }
    let revision = 0, pendingPayment;
    const invalidate = () => { ++revision; review.replaceChildren(); };
    const manual = form.querySelector("[data-manual-allocation]");
    const syncAllocationMode = () => {
      const active = form.elements.allocation_mode.value === "manual";
      manual.hidden = !active;
      for (const input of manual.querySelectorAll("[data-allocate-invoice]")) input.disabled = !active;
      form.querySelector("[data-pay-full]").hidden = active;
    };
    form.oninput = invalidate;
    form.onchange = invalidate;
    form.elements.allocation_mode.addEventListener("change", syncAllocationMode);
    syncAllocationMode();
    form.querySelector("[data-use-allocations]").onclick = () => {
      form.elements.amount.value = (collectionAllocationPayload(form).reduce((sum, row) => sum + row.cents, 0) / 100).toFixed(2);
      form.elements.cash_received.refreshCash();
      invalidate();
    };
    form.querySelector("[data-pay-full]").onclick = () => {
      form.elements.amount.value = balance.toFixed(2);
      form.elements.cash_received.refreshCash();
      invalidate();
    };
    form.onsubmit = async event => {
      event.preventDefault();
      const current = ++revision;
      const payment = Object.fromEntries(new FormData(form));
      const allocations = collectionAllocationPayload(form);
      delete payment.allocation_mode;
      if (allocations !== null) payment.invoice_allocations = allocations;
      submit.disabled = true;
      review.textContent = "Calculating payment…";
      try {
        const quote = await jpost(endpoint + "/quote", payment);
        if (!review.isConnected || current !== revision) return;
        Object.assign(payment, cashPaymentData(payment.method, form.elements.cash_received, quote.total_cents / 100));
        review.innerHTML = `<h3 tabindex="-1">Review payment for ${esc(quote.name)}</h3>
          ${quote.check_number ? `<p>Check # <strong>${esc(quote.check_number)}</strong></p>` : ""}
          ${quote.store_credit_cents ? `<p class="finance-note" role="alert">Overpayment ${money(quote.store_credit_cents / 100)}. Confirmation is required to keep this as store credit.</p>` : ""}
          <dl><dt>Applied to invoices</dt><dd>${money((quote.applied_cents ?? quote.cents) / 100)}</dd>
          ${quote.fee_cents ? `<dt>Credit-card fee</dt><dd>${money(quote.fee_cents / 100)}</dd>` : ""}
          ${quote.fee_tax_cents ? `<dt>Tax on card fee</dt><dd>${money(quote.fee_tax_cents / 100)}</dd>` : ""}
          <dt>Total to collect</dt><dd><strong>${money(quote.total_cents / 100)}</strong></dd>
          ${payment.method === "cash" ? `<dt>Cash received</dt><dd>${money(payment.cash_received)}</dd><dt>Change expected</dt><dd>${money(Number(payment.cash_received) - quote.total_cents / 100)}</dd>` : ""}
          <dt>Due after payment</dt><dd>${money(quote.balance_cents / 100)}</dd></dl>
          <p>${quote.manual_allocation ? "Applies to selected invoices" : "Applies oldest first"}: ${quote.allocations.map(row =>
            `${esc(row.increment_id)} (${money(row.cents / 100)})`).join(", ")}.</p>
          ${payment.method === "credit_card" && types.credit_mode === "offline"
            ? '<p class="sub">Process the total on the card terminal before recording the payment.</p>' : ""}
          <button type="button">Record payment</button><p data-payment-error role="alert"></p>`;
        review.querySelector("h3").focus();
        const button = review.querySelector("button");
        const fingerprint = JSON.stringify([payment, quote.quote_hash]);
        if (pendingPayment?.fingerprint !== fingerprint) pendingPayment = {fingerprint, key: uniquePaymentKey()};
        const request_key = pendingPayment.key;
        if (payment.method === "credit_card" && !quote.store_credit_cents && activeStaff.admin && window.POSCardPointeSandbox) {
          jget("/api/settings/cardpointe/sandbox").then(config => {
            if (!config.submit_enabled || config.ledger_enabled || !review.isConnected || current !== revision) return;
            const test = document.createElement("button");
            test.type = "button"; test.textContent = "Test account payment (UAT)";
            button.after(test);
            test.onclick = async () => {
              if (paymentInProgress || current !== revision) return;
              paymentInProgress = true; test.disabled = true; button.disabled = true;
              for (const input of form.elements) input.disabled = true;
              try {
                await POSCardPointeSandbox.checkout({...payment,quote_hash:quote.quote_hash}, {get:jget,post:jpost},
                  {preflight:endpoint+"/cardpointe/preflight",submit:endpoint+"/cardpointe/uat-submit",terminal:endpoint+"/cardpointe/uat-terminal"});
                if (review.isConnected) review.querySelector("[data-payment-error]").textContent = "Sandbox session closed. No account payment recorded.";
              } catch (error) {
                if (review.isConnected) review.querySelector("[data-payment-error]").textContent = error.message;
              } finally {
                paymentInProgress = false; test.disabled = false; button.disabled = false;
                for (const input of form.elements) input.disabled = false;
                syncAllocationMode();
                form.elements.cash_received.refreshCash();
              }
            };
          }).catch(()=>{});
        }
        button.onclick = async () => {
          if (paymentInProgress) return;
          const creditApproval = storeCreditConfirmation(quote.store_credit_cents, quote.name);
          if (creditApproval === null) return;
          paymentInProgress = true;
          for (const input of form.elements) input.disabled = true;
          button.disabled = true;
          try {
            const body={...payment,...creditApproval,request_key,quote_hash:quote.quote_hash};
            let result;
            if(payment.method==='credit_card' && window.POSCardPointeSandbox){
              const config=await jget('/api/settings/cardpointe/sandbox').catch(()=>null);
              if(config?.account_enabled){
                const test=await POSCardPointeSandbox.checkout(body,{get:jget,post:jpost},{
                  preflight:endpoint+'/cardpointe/preflight',submit:endpoint+'/cardpointe/uat-submit'});
                if(test?.collection_saved && test.collection?.ok){showPayment(test.collection);loadAccount(customerId);}
                else if(review.isConnected) {review.querySelector('[data-payment-error]').textContent='Sandbox payment cancelled or not saved.';button.disabled=false;}
                return;
              }
            }
            if(payment.method==="credit_card"&&window.POSCardPointeProduction){
              const integrated=await POSCardPointeProduction.checkout(body,{get:jget,post:jpost},{
                preflight:endpoint+"/cardpointe/production/preflight",submit:endpoint+"/cardpointe/production/submit"});
              if(integrated.cancelled){button.disabled=false;return;}
              result=integrated.offline||integrated.external?await jpost(endpoint,integrated.external?{...body,external_card_confirmed:true}:body):integrated.result;
            }else result=await jpost(endpoint,body);
            if (!review.isConnected) return;
            showPayment(result);
            loadAccount(customerId);
          } catch (error) {
            if(error.declined || error.notSent){pendingPayment=null;review.textContent=error.message;return;}
            if (!review.isConnected) return;
            review.querySelector("[data-payment-error]").textContent = error instanceof TypeError
              ? "Payment confirmation was unavailable. Retry Record payment to check the same transaction." : error.message;
            button.disabled = false;
          } finally {
            paymentInProgress = false;
            for (const input of form.elements) input.disabled = false;
            syncAllocationMode();
            form.elements.cash_received.refreshCash();
          }
        };
      } catch (error) {
        if (review.isConnected && current === revision) review.textContent = error.message;
      } finally { submit.disabled = false; }
    };
  }

  async function loadInvoice(url, refreshAccount) {
    const revision = ++invoiceRevision;
    details.replaceChildren();
    try {
      const invoice = await jget(url);
      if (!details.isConnected || revision !== invoiceRevision) return;
      const panel = document.createElement("div");
      details.append(panel);
      panel.innerHTML = `<section class="panel"><h2>Invoice ${esc(invoice.increment_id)}</h2>
        <p>${esc(invoice.name)} · ${invoice.open_balance == null ? esc(invoice.review_reason) : money(invoice.open_balance) + " due"}</p>
        ${invoice.open_balance > 0 && permissions("collect") && !invoice.customer_id ? `<form id="collection-payment" class="bar"><label>Amount <input name="amount" type="number" min=".01" step=".01" required></label>
          <label>Payment type <select name="method">${options}</select></label>${checkNumberField("invoice-check-number")}
          ${cashTenderFields("invoice-cash")}<button>Record payment</button></form>` : ""}</section>`;
      if (permissions("refund_collection") || permissions("write_off")) {
        bindAccountAdjustment(panel, invoice, refreshAccount).catch(error => {
          if (panel.isConnected) toast(error.message, false);
        });
      }
      if (invoice.customer_id && permissions("collect") && selectedCustomer !== invoice.customer_id) {
        selectedCustomer = invoice.customer_id;
        receipt.hidden = true;
        account.textContent = "Loading open invoices…";
        const customerId = selectedCustomer;
        loadAccount(customerId);
      }
      const form = panel.querySelector("#collection-payment");
      if (!form) return;
      bindCheckNumber(form.elements.method, form.elements.check_number);
      bindCashTender(form.elements.method, form.elements.cash_received, () => form.elements.amount.value, form.elements.amount);
      const request_key = uniquePaymentKey();
      form.onsubmit = async action => {
        action.preventDefault();
        const button = form.querySelector("button");
        button.disabled = true;
        try {
          const payment = Object.fromEntries(new FormData(form));
          const creditApproval = storeCreditConfirmation(Math.max(Math.round(Number(payment.amount) * 100) - Math.round(invoice.open_balance * 100), 0), invoice.name);
          if (creditApproval === null) { button.disabled = false; return; }
          const result = await jpost(`/api/collections/${invoice.entity_id}`, {...payment, ...creditApproval, request_key});
          if (!panel.isConnected) return;
          form.replaceWith(document.createTextNode("Payment recorded. "));
          showPayment(result);
          refreshAccount?.();
        } catch (error) { button.disabled = false; toast(error.message, false); }
      };
    } catch (error) {
      if (details.isConnected && revision === invoiceRevision) toast(error.message, false);
    }
  }

  bindAccountLookup($("#collection-customer"), $("#collection-customers"), profile => {
    if (paymentInProgress) return;
    selectedCustomer = profile.customer_id;
    ++invoiceRevision;
    details.replaceChildren();
    receipt.hidden = true;
    account.textContent = "Loading open invoices…";
    loadAccount(selectedCustomer);
  }, null, true, async q => (await jget("/api/collections/accounts?" + new URLSearchParams({q}))).rows);

  $("#collection-lookup").onsubmit = event => {
    event.preventDefault();
    if (paymentInProgress) return;
    const reference = new FormData(event.currentTarget).get("invoice").trim();
    loadInvoice("/api/collections/lookup?" + new URLSearchParams({reference}), () => {
      if (selectedCustomer != null) loadAccount(selectedCustomer);
    });
  };
  if (inRegister) {
    document.body.dataset.accountView = shortcut ? "detail" : "list";
    $("#retail-back-accounts").onclick=()=>{window.POSTouchKeyboard?.close();document.body.dataset.accountView="list";};
    accountPicker=createRetailAccountPicker($("#retail-account-picker"), customerId=>{
      if(paymentInProgress)return false;
      selectedCustomer=customerId;++invoiceRevision;details.replaceChildren();receipt.hidden=true;
      account.textContent="Loading open invoices…";loadAccount(customerId);
      return true;
    });
  }
  if (!inRegister && !shortcut) accountPicker=createRetailAccountPicker($("#collection-account-picker"), customerId=>{
    if(paymentInProgress)return false;
    selectedCustomer=customerId;++invoiceRevision;details.replaceChildren();receipt.hidden=true;
    account.textContent="Loading open invoices…";loadAccount(customerId);
    return true;
  }, {endpoint:"/api/collections/open-accounts"});
  if (shortcut) {
    selectedCustomer = shortcut.account;
    await loadAccount(selectedCustomer);
    if (account.isConnected && selectedCustomer === shortcut.account) account.querySelector('[name="amount"]')?.focus();
  }
}

async function bindAccountAdjustment(panel, invoice, refreshAccount) {
  const choices = await jget(`/api/collections/${invoice.entity_id}/adjustments`);
  if (!panel.isConnected || (!choices.refundable.length && !(choices.can_write_off && invoice.open_balance > 0))) return;
  const form = document.createElement("form");
  form.className = "panel";
  form.innerHTML = `<h3>Record an adjustment</h3><label>Type <select name="adjustment" required>
    ${choices.refundable.map(row => `<option value="${row.id}">Refund ${esc(row.method_label || row.method)} payment · ${money(row.remaining_cents/100)} available · ${esc(dateTimeLabel(row.collected_at, true, row.location_id))}</option>`).join("")}
    ${choices.can_write_off && invoice.open_balance > 0 ? '<option value="write_off">Write off invoice balance</option>' : ""}</select></label>
    <label>Amount <input name="amount" type="number" min=".01" step=".01" required></label>
    <label>Reason <input name="reason" maxlength="500" required></label><button>Record adjustment</button>`;
  panel.append(form);
  const request_key = uniquePaymentKey();
  form.onsubmit = async event => {
    event.preventDefault();
    const {adjustment,amount,reason} = Object.fromEntries(new FormData(form));
    const kind = adjustment === "write_off" ? "write_off" : "refund";
    const button = form.querySelector("button");
    button.disabled = true;
    try {
      let expected_refund_cents;
      if (kind === "refund") {
        const row = choices.refundable.find(item => String(item.id) === adjustment);
        const cents = Math.round(Number(amount) * 100);
        if (!row || cents > row.remaining_cents) { toast("Refund exceeds the remaining collection.", false); return; }
        const refundedAfter = row.cents - row.remaining_cents + cents;
        const fee = Math.floor(refundedAfter * row.fee_cents / row.cents) - row.refunded_fee_cents;
        const tax = Math.floor(refundedAfter * row.fee_tax_cents / row.cents) - row.refunded_tax_cents;
        expected_refund_cents = cents + fee + tax;
        if (!window.confirm(`Confirm ${money(expected_refund_cents / 100)} has already been refunded to the customer. This records the refund in the POS.`)) return;
      }
      await jpost(`/api/collections/${invoice.entity_id}/adjustments`, {kind,amount,reason,request_key,
        expected_refund_cents, collection_id:kind === "refund" ? Number(adjustment) : null});
      panel.replaceChildren(document.createTextNode("Adjustment recorded. Select the invoice again to see its current balance."));
      refreshAccount?.();
    } catch (error) { toast(error.message, false); }
    finally { button.disabled = false; }
  };
}

async function renderBranchCloseout() {
  const today = businessDay();
  $("#view").innerHTML = `${pageHeading("Collections by location")}<p class="finance-note">Payment date and collecting location/register. Includes receipts against older invoices; sale-date totals are shown in Reports.</p>
    <form id="closeout-filter" class="bar"><label>From <input name="from" type="date" value="${today}"></label>
    <label>Through <input name="to" type="date" value="${today}"></label><button>Show collections</button></form>
    <div id="closeout-data"></div>`;
  const form = $("#closeout-filter"), results = $("#closeout-data");
  const load = async () => {
    try {
      const data = await jget("/api/collections?" + new URLSearchParams(new FormData(form)));
      if (!results.isConnected) return;
      results.innerHTML = `<h2>${money(data.total_amount)} collected</h2>` + financeTable(data.rows.map(row => ({...row, amount:row.cents/100,
        fee:row.fee_cents/100, fee_tax:row.fee_tax_cents/100, tender:(row.cents + row.fee_cents + row.fee_tax_cents)/100,
        branch:activeStaff.locations.find(loc => loc.id === row.location_id)?.name || row.location_id})),
        [["increment_id","Order"],["branch","Collecting location"],["activity","Activity"],["method_label","Payment type"],["check_number","Check #"],["amount","Applied amount","money"],
          ["fee","Card fee","money"],["fee_tax","Tax on fee","money"],["tender","Collected","money"],["collected_at","Recorded at","timestamp"]]);
    } catch (error) { toast(error.message, false); }
  };
  form.onsubmit = event => { event.preventDefault(); load(); };
  await load();
}

async function renderDeliveryLogAdmin() {
  $("#view").innerHTML = `
    ${pageHeading("Driver access & locations", "", '<a class="btn secondary" href="/delivery-log" target="_blank" rel="noopener">Open driver screen</a>')}
    <section class="panel"><h2>Driver access</h2>
      <p class="sub">Assign a unique code to each driver. Replacing or revoking a code signs the driver out.</p>
      <form id="delivery-code-form" class="bar">
        <label>Driver <select name="driver" required><option value="">Choose a driver</option></select></label>
        <label>New code <input name="code" type="password" required minlength="4" maxlength="32"
          pattern="[A-Za-z0-9]{4,32}" autocomplete="new-password" placeholder="4–32 letters or numbers"></label>
        <button type="submit">Save code</button><button type="button" id="delivery-code-revoke" class="secondary">Revoke code</button>
      </form>
    </section>
    <section class="panel"><div class="panel-heading"><h2>Driver locations</h2><button id="delivery-log-refresh" class="secondary">Refresh</button></div>
      <p class="sub">Locations refresh every 15 seconds while this screen is open.</p>
      <div id="delivery-locations"><p class="loading">Loading drivers…</p></div>
    </section>
    `;
  const form = $("#delivery-code-form"), picker = form.elements.driver, locations = $("#delivery-locations");
  const revoke = $("#delivery-code-revoke");
  let loading = false, drivers = [];
  const driverOption = () => drivers.find(driver => String(driver.id) === picker.value);
  const updateRevoke = () => { revoke.disabled = !driverOption()?.has_code; };
  picker.onchange = updateRevoke;
  updateRevoke();
  const load = async () => {
    if (loading || !form.isConnected) return;
    loading = true;
    try {
      const data = await jget("/api/admin/delivery-log");
      if (!form.isConnected) return;
      drivers = data.drivers;
      const chosen = picker.value;
      picker.replaceChildren(new Option("Choose a driver", ""), ...drivers.map(driver =>
        new Option(driver.name + (driver.has_code ? " · Code set" : ""), String(driver.id))));
      picker.value = drivers.some(driver => String(driver.id) === chosen) ? chosen : "";
      updateRevoke();
      locations.innerHTML = drivers.length ? `<div class="table-scroll"><table class="grid">
        <thead><tr><th>Driver</th><th>Location status</th><th>Last update</th><th>Map</th></tr></thead>
        <tbody>${drivers.map(driver => {
          const map = driver.latitude == null ? "" : "https://www.google.com/maps/search/?api=1&query=" +
            encodeURIComponent(driver.latitude + "," + driver.longitude);
          return `<tr><td>${esc(driver.name)}</td><td>${driver.sharing ? "Sharing now" : map ? "Last known location" : "No location shared"}</td>
            <td>${driver.recorded_at ? esc(dateTimeLabel(driver.recorded_at, true)) : "—"}
              ${driver.accuracy != null ? `<div class="sub">Accuracy ±${Math.round(driver.accuracy)} m</div>` : ""}</td>
            <td>${map ? `<a href="${esc(map)}" target="_blank" rel="noopener noreferrer">Open in Google Maps</a>` : "—"}</td></tr>`;
        }).join("")}</tbody></table></div>` : '<p class="empty-state">Give a staff member the Delivery driver role to get started.</p>';
    } catch (error) {
      if (locations.isConnected) locations.textContent = error.message;
    } finally { loading = false; }
  };
  const changeCode = async code => {
    const driver = driverOption();
    if (!driver) return;
    const save = form.querySelector('[type="submit"]');
    save.disabled = revoke.disabled = true;
    try {
      await jpost("/api/admin/delivery-log/codes/" + driver.id, {code}, "PUT");
      form.elements.code.value = "";
      toast(code === null ? "Delivery code revoked." : "Delivery code saved.");
      await load();
    } catch (error) { toast(error.message, false); }
    finally { save.disabled = false; updateRevoke(); }
  };
  form.onsubmit = event => { event.preventDefault(); changeCode(form.elements.code.value.trim()); };
  revoke.onclick = () => {
    if (driverOption()?.has_code && confirm("Revoke the driver’s delivery code?")) changeCode(null);
  };
  $("#delivery-log-refresh").onclick = load;
  const timer = setInterval(() => {
    if (!form.isConnected) clearInterval(timer);
    else if (!document.hidden) load();
  }, 15000);
  await load();
}


async function offerPaidInvoiceCopies(result, anchor = null) {
  if (!result.collection_id) return;
  let options;
  const endpoint = `/api/collections/receipt/${result.collection_id}/paid-invoices`;
  try {options = await jget(endpoint);}
  catch (error) {toast("Payment recorded. Could not check paid invoice copies: " + error.message, false);return;}
  if (anchor && !anchor.isConnected || !options.invoice_ids.length) return;
  const references = options.invoices.map(invoice => "#" + invoice.invoice_reference).join(", ");
  if (!confirm(`Payment recorded. Would you like to email ${options.invoice_ids.length === 1 ? "a paid invoice copy" : "paid invoice copies"} (${references}) to ${options.name}?`)) return;
  const holder = document.createElement('div');
  holder.innerHTML = statementEmailDialog();
  const dialog = holder.firstElementChild;
  document.body.append(dialog);
  dialog.addEventListener('close', () => dialog.remove());
  const review = bindStatementReview(dialog, null, endpoint);
  await review('Paid invoice copies for ' + options.name, {document:'paid_invoices', account_key:options.account_key, invoice_ids:options.invoice_ids});
}
