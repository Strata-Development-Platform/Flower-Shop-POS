const {test} = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const {chromium} = require("playwright");

const editor = fs.readFileSync("app/static/storefront-editor.js", "utf8");
test("profile import is scoped to a site, keeps products and redirects, and cannot turn on messages", async () => {
  const ctx = {JSON, Blob, atob};
  vm.runInNewContext(editor, ctx);
  const origin = "https://garden.test";
  const draft = {shop:{website_url:origin}, products:[{price:21}], locations:[{slug:"garden",zip:"12345",address:"Main"}],
    areas:[{slug:"town"}],pages:[],redirects:[{old:"/old",new:"/"}]};
  const pack = {format:"local-florist-v1", origin, shop:{local_intro:"Welcome",review_email:true,campaign_tracking:true},
    locations:[{slug:"garden",zip:"12345",address:"Main",pictures:[{alt:"Door",webp:"YQ=="},{alt:"Shop",webp:"Yg=="}]}],
    areas:[{slug:"town",description:"Town flowers"}], products:[],redirects:[],pages:[{slug:"guide",title:"Guide"}]};
  const upload = blob => blob.text();
  const next = await ctx.localStorefrontDraft(draft,pack,upload);
  assert.deepEqual(next.products, draft.products);
  assert.deepEqual(next.redirects, draft.redirects);
  assert.equal(next.shop.review_email,undefined);
  assert.equal(next.shop.campaign_tracking,true);
  assert.equal(next.locations[0].photo,"a");
  assert.equal(next.locations[0].gallery[0].photo,"b");
  const again = await ctx.localStorefrontDraft(next,pack,upload);
  assert.equal(again.locations[0].gallery.length,1);
  assert.equal(again.pages.length,1);
  assert.equal(draft.locations[0].photo,undefined);
  await assert.rejects(ctx.localStorefrontDraft(draft,{...pack,origin:"https://other.test"},upload));
  await assert.rejects(ctx.localStorefrontDraft(draft,{...pack,locations:[{slug:"garden",address:"Other"}]},upload));
});

test("Marketing creates separate audiences, shows net sales and renders pasted queries as text",async()=>{
  const browser = await chromium.launch({headless:true, executablePath:process.env.POS_TEST_CHROMIUM,args:["--no-sandbox"]});
  try {
    const page=await browser.newPage();
    page.setDefaultTimeout(4000);
    await page.setContent('<div id="editor"></div>');
    await page.addScriptTag({content:editor});
    await page.evaluate(async()=>{
      window.esc = v=>String(v??"").replaceAll("&","&amp;").replaceAll("<","&lt;").replaceAll(">","&gt;").replaceAll('"',"&quot;");
      window.jget=async url=>url.endsWith("/marketing") ?
        {sales:[{label:"google / cpc",accepted:2,completed:1,net_cents:7500}],history:[]} :
        {draft:{shop:{website_url:"https://garden.test"},locations:[{name:"Green",slug:"green",delivery_slug:"town"}],
          areas:[{slug:"town",kind:"town",name:"Town"}],products:[],collections:[],pages:[]},catalog:[]};
      await bindStorefrontSettings(document.querySelector("#editor"));
    });
    await page.locator('[data-website-tab="marketing"]').click();
    await page.getByText("$75.00",{exact:true}).waitFor();
    const url = page.locator("[data-market-url]");
    assert.match(await url.inputValue(),/delivery\/town\/.*town-local$/);
    await page.locator("[data-market-channel]").selectOption("delivery");
    assert.match(await url.inputValue(),/town-delivery$/);
    await page.locator("[data-market-channel]").selectOption("maps");
    assert.match(await url.inputValue(),/locations\/green\/.*town-maps$/);
    await page.locator("[data-query-import]").fill("Town flowers <img>\t12\t42\t28%\t3\nOther\t99\t100\t99%\t1");
    assert.equal(await page.locator("[data-query-result] tbody tr").count(),1);
    assert.equal(await page.locator("[data-query-result] img").count(),0);
    await page.locator('[data-website-tab="delivery"]').click();
    assert.equal(await page.locator('[data-website-value="locations.0.weekly_hours"]').count(),1);
  } finally {await browser.close();}
});

test("tracking stays on the storefront tab and never keeps click IDs or full referrers",async()=>{
  const source=fs.readFileSync("app/static/storefront-cart.js","utf8");
  const browser=await chromium.launch({headless:true,executablePath:process.env.POS_TEST_CHROMIUM,args:["--no-sandbox"]});
  try {
    const page=await browser.newPage();
    await page.route("**/*",r=>r.fulfill({contentType:"text/html",body:'<body data-campaign-tracking="on"></body>'}));
    await page.goto("https://garden.test/?gclid=secret&utm_campaign=town-local");
    await page.addScriptTag({content:source});
    await page.goto("https://garden.test/catalog/");
    await page.addScriptTag({content:source});
    const value=await page.evaluate(()=>sessionStorage.getItem("flower-shop-source"));
    assert.match(value,/town-local/);
    assert.ok(!value.includes("secret"));
    await page.evaluate(()=>{delete document.body.dataset.campaignTracking;sessionStorage.clear()});
    await page.addScriptTag({content:source});
    assert.equal(await page.evaluate(()=>sessionStorage.getItem("flower-shop-source")),null);
  } finally {await browser.close();}
});
