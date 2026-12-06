const {test} = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const vm = require('node:vm');
const {chromium} = require('playwright');

test('POS product management edits the same hidden website product', async () => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.POS_TEST_CHROMIUM, args:['--no-sandbox']});
  try {
    const page = await browser.newPage();
    await page.setContent('<div id="editor"></div>');
    await page.evaluate(() => {
      window.esc = value => String(value ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
      window.product = {id:17,sku:'VASE',fn_id:'pos-vase',name:'Vase',price:55,cost:10,category:'Flowers',stock_status:'in-stock',stock_quantity:2};
      window.state = {revision:0, draft:{shop:{}, products:[], collections:[{id:'roses',name:'Roses',enabled:true}],addon_groups:[]},catalog:[]};
      window.jget = async () => structuredClone(window.state);
      window.jpost = async (url, body) => {
        if (url === '/api/admin/storefront') {
          window.state.draft = structuredClone(body.draft);
          window.state.revision++;
          window.state.catalog = window.state.draft.products.map(() => ({...window.product,raw_price:window.product.price,price:window.product.price*100}));
          return structuredClone(window.state);
        }
        if (url === '/api/catalog/products/17') {
          window.product = {...window.product,...body,price:Number(body.price),cost:Number(body.cost),stock_quantity:Number(body.stock_quantity)};
          window.state.draft.products[0].sku = body.sku;
          window.state.catalog[0] = {...window.product,raw_price:window.product.price,price:window.product.price*100};
          window.state.revision++;
          return {ok:true};
        }
        throw Error('Unexpected request: '+url);
      };
    });
    await page.addScriptTag({path:path.resolve('app/static/storefront-editor.js')});
    await page.evaluate(async () => { window.editor = await bindStorefrontSettings(document.querySelector('#editor'), window.product); });
    assert.equal(await page.locator('[data-website-value="products.0.listed"]').isChecked(), false);
    await page.locator('[data-website-value="products.0.description"]').fill('Fresh flowers');
    await page.locator('summary', {hasText:'Choose categories'}).click();
    await page.locator('[data-category-id="roses"]').check();
    await page.locator('[data-website-save]').click();
    await page.waitForFunction(() => window.state.revision === 1);
    assert.equal(await page.evaluate(() => window.state.draft.products[0].description), 'Fresh flowers');
    assert.deepEqual(await page.evaluate(() => window.state.draft.products[0].category_ids), ['roses']);
    await page.locator('summary', {hasText:'POS name, price and inventory'}).click();
    await page.locator('[data-pos-price]').fill('72.50');
    await page.locator('[data-pos-quantity]').fill('-1');
    assert.equal(await page.evaluate(() => window.editor.hasUnsaved()), true);
    await page.locator('[data-save-pos-product]').click();
    await page.waitForFunction(() => window.product.price === 72.5);
    assert.equal(await page.evaluate(() => window.product.stock_quantity), -1);
    assert.equal(await page.evaluate(() => window.state.draft.products[0].description), 'Fresh flowers');
    assert.equal(await page.evaluate(() => window.editor.hasUnsaved()), false);
  } finally { await browser.close(); }
});

test('order size choices keep the shared product identity', () => {
  const source = fs.readFileSync('app/static/workspaces.js', 'utf8');
  const helper = source.slice(source.indexOf('function catalogProductChoices('), source.indexOf('function bindOrderProductSearch('));
  const choices = vm.runInNewContext(`${helper}; catalogProductChoices`)({name:'Vase', sku:'VASE', fn_id:'pos-vase',
    price:55, details:{sizes:[{name:'Deluxe',price:'75.00'},{name:'Premium',price:'90.00'}]}});
  assert.equal(choices.length, 3);
  assert.equal(choices[1].name, 'Vase · Deluxe');
  assert.equal(choices[1].price, '75.00');
  assert.equal(choices[1].sku, 'VASE');
  assert.equal(choices[1].fn_id, 'pos-vase');
});
