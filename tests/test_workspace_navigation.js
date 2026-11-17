const assert = require("node:assert/strict");
const {readFileSync} = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const source = readFileSync(path.join(__dirname, "../app/static/app.js"), "utf8");

function loadApp() {
  const view = {innerHTML: "", focus() {}};
  const control = {addEventListener() {}};
  const context = vm.createContext({
    document: {
      addEventListener() {},
      querySelector: selector => selector === "#view" ? view : control,
    },
    startStaffWorkspace: async () => {},
    terminalPrint: {start() {}},
    businessDay: () => "2026-11-17",
    mayOpen: () => true,
    setWorkspace() {},
    setMenu() {},
  });
  vm.runInContext(source, context, {filename: "app.js"});
  context.renderToday = () => { view.innerHTML = "Today dashboard"; };
  context.renderNewOrder = () => { view.innerHTML = "Take Order"; };
  return {context, view};
}

test("a missing delivery history script only affects Delivery Log", async () => {
  const {context, view} = loadApp();

  await context.show("today");
  assert.equal(view.innerHTML, "Today dashboard");

  await context.show("delivery-history");
  assert.match(view.innerHTML, /role="alert".*Delivery Log could not load/);
  assert.match(view.innerHTML, /data-tab="delivery-history">Retry/);

  await context.show("new");
  assert.equal(view.innerHTML, "Take Order");

  context.renderDeliveryHistory = async () => { view.innerHTML = "Delivery Log"; };
  await context.show("delivery-history");
  assert.equal(view.innerHTML, "Delivery Log");
});

test("workspace navigation handles synchronous and asynchronous renderer errors", async () => {
  const {context, view} = loadApp();

  context.renderOrders = () => { throw new Error("Orders unavailable"); };
  await context.show("orders");
  assert.match(view.innerHTML, /role="alert".*Orders unavailable/);

  context.renderOrders = async () => { throw new Error("Orders request failed"); };
  await context.show("orders");
  assert.match(view.innerHTML, /role="alert".*Orders request failed/);

  await context.show("today");
  assert.equal(view.innerHTML, "Today dashboard");
});
