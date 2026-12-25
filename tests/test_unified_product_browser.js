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
      window.product = {id:17,sku:'VASE',fn_id:'pos-vase',name:'Vase',price:55,cost:10,category:'Flowers',stock_status:'in-stock',stock_quantity:2,recipe:'Glass vase\n8 lilies'};
      window.savedRequests = [];
      window.state = {revision:0, draft:{checkout_addons_version:1,shop:{}, products:[], collections:[{id:'roses',name:'Roses',enabled:true}],addon_groups:[]},catalog:[]};
      window.jget = async () => structuredClone(window.state);
      window.jpost = async (url, body) => {
        window.savedRequests.push({url,body:structuredClone(body)});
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
    assert.equal(await page.getByRole('checkbox', {name:'Offer as a checkout add-on',exact:true}).isChecked(), false);
    await page.locator('[data-website-value="products.0.description"]').fill('Fresh flowers');
    await page.locator('summary', {hasText:'Choose categories'}).click();
    await page.locator('[data-category-id="roses"]').check();
    await page.locator('[data-website-save]').click();
    await page.waitForFunction(() => window.state.revision === 1);
    assert.equal(await page.evaluate(() => window.state.draft.products[0].description), 'Fresh flowers');
    assert.deepEqual(await page.evaluate(() => window.state.draft.products[0].category_ids), ['roses']);
    assert.equal(await page.evaluate(() => window.state.draft.products[0].checkout_addon), false);
    await page.locator('summary', {hasText:'POS name, price, recipe and inventory'}).click();
    assert.equal(await page.locator('[data-pos-recipe]').inputValue(), 'Glass vase\n8 lilies');
    await page.locator('[data-pos-price]').fill('72.50');
    await page.locator('[data-pos-quantity]').fill('-1');
    await page.locator('[data-pos-recipe]').fill('Glass vase\n12 red roses\n4 stems <greens>');
    assert.equal(await page.evaluate(() => window.editor.hasUnsaved()), true);
    await page.locator('[data-save-pos-product]').click();
    await page.waitForFunction(() => window.product.price === 72.5);
    assert.equal(await page.evaluate(() => window.product.stock_quantity), -1);
    assert.equal(await page.evaluate(() => window.product.recipe), 'Glass vase\n12 red roses\n4 stems <greens>');
    assert.equal(await page.evaluate(() => window.savedRequests.find(row => row.url === '/api/catalog/products/17').body.expected_product.recipe), 'Glass vase\n8 lilies');
    assert.equal(await page.evaluate(() => window.state.draft.products[0].description), 'Fresh flowers');
    assert.equal(await page.evaluate(() => Object.hasOwn(window.state.draft.products[0], 'recipe')), false);
    assert.equal(await page.evaluate(() => window.editor.hasUnsaved()), false);

    await page.getByRole('checkbox', {name:'Offer as a checkout add-on',exact:true}).check();
    assert.match(await page.locator('.website-product-item > summary').textContent(), /Checkout add-on/);
    await page.locator('[data-website-save]').click();
    await page.waitForFunction(() => window.state.revision === 3);
    assert.equal(await page.evaluate(() => window.state.draft.products[0].checkout_addon), true);
    await page.evaluate(async () => { window.editor = await bindStorefrontSettings(document.querySelector('#editor'), window.product); });
    assert.equal(await page.getByRole('checkbox', {name:'Offer as a checkout add-on',exact:true}).isChecked(), true);
    assert.equal(await page.locator('[data-pos-recipe]').inputValue(), 'Glass vase\n12 red roses\n4 stems <greens>');
    assert.equal(await page.evaluate(() => window.savedRequests.filter(row => row.url === '/api/admin/storefront').some(row => JSON.stringify(row.body.draft).includes('12 red roses'))), false);
    await page.getByRole('checkbox', {name:'Offer as a checkout add-on',exact:true}).uncheck();
    await page.locator('[data-website-save]').click();
    await page.waitForFunction(() => window.state.revision === 4);
    assert.equal(await page.evaluate(() => window.state.draft.products[0].checkout_addon), false);
    assert.equal(await page.evaluate(() => window.state.draft.checkout_addons_version), 1);
    await page.evaluate(async () => { window.editor = await bindStorefrontSettings(document.querySelector('#editor'), window.product); });
    assert.equal(await page.getByRole('checkbox', {name:'Offer as a checkout add-on',exact:true}).isChecked(), false);
    assert.equal(await page.evaluate(() => window.editor.hasUnsaved()), false);
    await page.evaluate(async () => {
      window.state.draft.products[0].sizes = [{name:'Small',price:'35'}, {name:'Large',price:'70'}];
      window.editor = await bindStorefrontSettings(document.querySelector('#editor'), window.product);
    });
    await page.getByText('Sizes and prices', {exact:true}).click();
    const pictured = page.getByRole('checkbox', {name:'Pictured size'});
    await pictured.nth(0).check();
    await pictured.nth(1).check();
    assert.equal(await pictured.nth(0).isChecked(), false);
    await page.locator('[data-website-save]').click();
    await page.waitForFunction(() => window.state.revision === 5);
    assert.deepEqual(await page.evaluate(() => window.state.draft.products[0].sizes.map(s => s.pictured)), [false,true]);
  } finally { await browser.close(); }
});

test('website add-on checkboxes share saved product flags without inferring from names, categories or groups', async () => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.POS_TEST_CHROMIUM, args:['--no-sandbox']});
  try {
    const page = await browser.newPage();
    await page.setContent('<div id="editor"></div>');
    await page.addStyleTag({path:path.resolve('app/static/app.css')});
    await page.evaluate(() => {
      window.esc = value => String(value ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
      const products = [
        {sku:'GIFT-1',fn_id:'gift-1',title:'Same gift',listed:true,checkout_addon:true,availability:'available',sizes:[]},
        {sku:'GIFT-2',fn_id:'gift-2',title:'Same gift',listed:true,checkout_addon:false,availability:'available',sizes:[{name:'Deluxe',price:'14.00'}],category_ids:['extras'],description:'0012'},
        {sku:'CARD',fn_id:'card',title:'Card <special>',listed:false,checkout_addon:true,availability:'sold-out',sizes:[]},
        ...Array.from({length:490}, (_,i) => ({sku:`EXTRA-${i}`,fn_id:`extra-${i}`,title:`Extra ${i}`,listed:true,checkout_addon:false,availability:'available',sizes:[]})),
      ];
      window.state = {revision:0,draft:{checkout_addons_version:1,shop:{},products,
        collections:[{id:'extras',name:'Website Add-ons',enabled:true}],addon_groups:[{name:'Product-page extras',addon_skus:'GIFT-2'}]},
        catalog:products.map((row,i) => ({id:i+1,sku:row.sku,fn_id:row.fn_id,name:row.title,price:1250,raw_price:12.5,stock_status:'in-stock',stock_quantity:10}))};
      window.originalProducts = structuredClone(products);
      window.catalogChoice = {id:500,sku:'NEW',fn_id:'new',name:'New accent',price:7.5,stock_status:'in-stock',stock_quantity:3};
      window.jget = async url => url.startsWith('/api/catalog?') ? {rows:[window.catalogChoice],page:1,total:1,pageSize:50} : structuredClone(window.state);
      window.jpost = async (url, body) => {
        if (url !== '/api/admin/storefront') throw Error('Unexpected request: '+url);
        window.state.draft = structuredClone(body.draft);
        window.state.catalog = window.state.draft.products.map(row => window.state.catalog.find(item => item.fn_id === row.fn_id) ||
          {...window.catalogChoice,raw_price:window.catalogChoice.price,price:window.catalogChoice.price*100});
        window.state.revision++;
        return structuredClone(window.state);
      };
    });
    await page.addScriptTag({path:path.resolve('app/static/storefront-editor.js')});
    await page.evaluate(async () => { window.editor = await bindStorefrontSettings(document.querySelector('#editor')); });
    await page.locator('[data-website-tab="addons"]').click();
    const results = page.locator('[data-checkout-addon-results]');
    assert.equal(await results.getByRole('checkbox').count(), 493);
    assert.equal(await results.evaluate(element => element.scrollHeight > element.clientHeight), true);
    assert.equal(await results.evaluate(element => getComputedStyle(element).overflowY), 'auto');
    assert.equal(await results.getByRole('checkbox', {name:'Same gift · GIFT-1',exact:true}).isChecked(), true);
    assert.equal(await results.getByRole('checkbox', {name:'Same gift · GIFT-2',exact:true}).isChecked(), false);
    assert.equal(await results.getByRole('checkbox', {name:'Card <special> · CARD',exact:true}).isChecked(), true);
    assert.match(await results.textContent(), /Hidden from website · Sold out/);
    assert.equal(await results.locator('img, [data-product-fields], [data-addon-path]').count(), 0);
    assert.equal(await page.locator('[data-checkout-addon-count]').textContent(), '2 selected for checkout · 493 of 493 products shown');
    assert.equal(await page.evaluate(() => window.editor.hasUnsaved()), false);

    const search = page.getByRole('searchbox', {name:'Find a checkout add-on by name or SKU'});
    await search.fill('SAME GIFT');
    assert.equal(await results.getByRole('checkbox').count(), 2);
    assert.equal(await page.evaluate(() => window.editor.hasUnsaved()), false);
    await results.getByRole('checkbox', {name:'Same gift · GIFT-1',exact:true}).uncheck();
    await results.getByRole('checkbox', {name:'Same gift · GIFT-2',exact:true}).check();
    assert.equal(await page.locator('[data-checkout-addon-count]').textContent(), '2 selected for checkout · 2 of 493 products shown');
    assert.equal(await page.evaluate(() => window.editor.hasUnsaved()), true);
    assert.deepEqual(await page.evaluate(() => window.state.draft.products.slice(0,2).map(row => row.checkout_addon)), [true,false]);
    await page.locator('[data-website-save]').click();
    await page.waitForFunction(() => window.state.revision === 1);
    assert.deepEqual(await page.evaluate(() => window.state.draft.products.slice(0,2).map(row => row.checkout_addon)), [false,true]);
    assert.deepEqual(await page.evaluate(() => window.state.draft.products.map(({checkout_addon,...row}) => row)),
      await page.evaluate(() => window.originalProducts.map(({checkout_addon,...row}) => row)));
    assert.equal(await page.evaluate(() => window.state.draft.checkout_addons_version), 1);
    assert.equal(await page.evaluate(() => window.editor.hasUnsaved()), false);

    await search.fill('gift-1');
    assert.equal(await results.getByRole('checkbox').count(), 1);
    assert.equal(await results.getByRole('checkbox', {name:'Same gift · GIFT-1',exact:true}).isChecked(), false);
    await page.getByText('Products in this suggested extras group', {exact:true}).click();
    await page.locator('[data-addon-path="addon_groups.0"][data-addon-sku="GIFT-1"]').check();
    assert.equal(await results.getByRole('checkbox', {name:'Same gift · GIFT-1',exact:true}).isChecked(), false);
    await page.locator('[data-website-save]').click();
    await page.waitForFunction(() => window.state.revision === 2);
    assert.equal(await page.evaluate(() => window.state.draft.products[0].checkout_addon), false);
    assert.equal(await page.evaluate(() => window.state.draft.addon_groups[0].addon_skus), 'GIFT-2\nGIFT-1');

    await page.locator('[data-website-tab="catalog"]').click();
    assert.equal(await page.locator('[data-product-fields] > *').count(), 0);
    await page.locator('[data-website-item="products.1"] > summary').click();
    assert.equal(await page.getByRole('checkbox', {name:'Offer as a checkout add-on',exact:true}).isChecked(), true);
    await page.getByRole('checkbox', {name:'Offer as a checkout add-on',exact:true}).uncheck();
    assert.doesNotMatch(await page.locator('[data-website-item="products.1"] > summary').textContent(), /Checkout add-on/);
    await page.locator('[data-website-save]').click();
    await page.waitForFunction(() => window.state.revision === 3);
    assert.equal(await page.evaluate(() => window.state.draft.products[1].checkout_addon), false);
    await page.locator('[data-website-tab="addons"]').click();
    await search.fill('gift-2');
    assert.equal(await results.getByRole('checkbox', {name:'Same gift · GIFT-2',exact:true}).isChecked(), false);
    await results.getByRole('checkbox', {name:'Same gift · GIFT-2',exact:true}).check();
    await page.locator('[data-website-save]').click();
    await page.waitForFunction(() => window.state.revision === 4);
    await page.locator('[data-website-tab="catalog"]').click();
    await page.locator('[data-website-item="products.1"] > summary').click();
    assert.equal(await page.getByRole('checkbox', {name:'Offer as a checkout add-on',exact:true}).isChecked(), true);

    await page.locator('[data-catalog-choice="0"]').click();
    assert.equal(await page.locator('[data-website-value="products.493.checkout_addon"]').isChecked(), false);
    await page.locator('[data-website-save]').click();
    await page.waitForFunction(() => window.state.revision === 5);
    assert.equal(await page.evaluate(() => window.state.draft.products[493].checkout_addon), false);

    await page.evaluate(async () => {
      window.state.draft.products[1].checkout_addon = 'true';
      window.editor = await bindStorefrontSettings(document.querySelector('#editor'), window.state.catalog[1]);
    });
    assert.equal(await page.getByRole('checkbox', {name:'Offer as a checkout add-on',exact:true}).isChecked(), false);
    assert.doesNotMatch(await page.locator('.website-product-item > summary').textContent(), /Checkout add-on/);
    await page.evaluate(async () => { window.editor = await bindStorefrontSettings(document.querySelector('#editor')); });
    await page.locator('[data-website-tab="addons"]').click();
    assert.equal(await results.getByRole('checkbox', {name:'Same gift · GIFT-2',exact:true}).isChecked(), false);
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

test('published address correction is separate from draft publication', async () => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.POS_TEST_CHROMIUM, args:['--no-sandbox']});
  try {
    const page = await browser.newPage();
    await page.setContent('<div id="editor"></div>');
    await page.evaluate(() => {
      window.esc = value => String(value ?? '');
      window.dateTimeLabel = () => "Dec 15";
      const model = {
        revision:8, has_published:true, live_enabled:true, enabled:true, hosting_available:true,
        published_origin:'https://old.example.test', address_target:'https://new.example.test',
        draft:{shop:{website_url:'https://old.example.test'},products:[],collections:[],redirects:[],addon_groups:[]},
        catalog:[]
      };
      window.jget = async () => structuredClone(model);
      window.requests = [];
      window.jpost = async (url, body) => {
        window.requests.push({url, body});
        model.published_origin = model.draft.shop.website_url = body.target;
        model.revision++;
        return structuredClone(model);
      };
    });
    await page.addScriptTag({path:path.resolve('app/static/storefront-editor.js')});
    await page.evaluate(async () => { await bindStorefrontSettings(document.querySelector('#editor')); });
    await page.locator('[data-website-tab="publishing"]').click();
    const address = page.locator('[data-website-address]');
    await address.waitFor({timeout:3000});
    page.once('dialog', dialog => dialog.dismiss());
    await address.click();
    assert.deepEqual(await page.evaluate(() => window.requests), []);
    page.once('dialog', dialog => dialog.accept());
    await address.click();
    await address.waitFor({state:'hidden', timeout:3000});
    assert.deepEqual(await page.evaluate(() => window.requests), [
      {url:'/api/admin/storefront/address', body:{revision:8, target:'https://new.example.test'}}
    ]);
    assert.equal(await page.locator('[data-website-value="shop.website_url"]').inputValue(), 'https://new.example.test');
  } finally {
    await browser.close();
  }
});

test('website review opens the right editor, rejects stale checks and keeps advice optional', async t => {
  const browser = await chromium.launch({executablePath:process.env.POS_TEST_CHROMIUM, args:['--no-sandbox']});
  t.after(() => browser.close());
  const page = await browser.newPage();
  page.setDefaultTimeout(5000);
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.setContent('<div id="editor"></div>');
  await page.evaluate(() => {
    window.esc = value => String(value ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
    window.dateTimeLabel = () => 'Today';
    window.publishes = 0;
    window.checkRevision = 4;
    const state = {revision:4, draft:{shop:{}, products:[], collections:[], locations:[], pages:[], redirects:[],
      areas:Array.from({length:13}, (_, i) => ({name:'Town '+i}))}, catalog:[]};
    const review = state.draft.areas.map(({name}, index) => ({name, index, path:'/delivery/town-'+index+'/',
      section:'areas', status:'Changed', messages:['Add local details'], suggestions:[],
      published:{title:'Old', description:'Before'}, snippet:{title:'<b>New</b>', description:'After'}}));
    window.jget = async url => url.endsWith('/check')
      ? {revision:window.checkRevision, review, general:[], issues:[], pages:20, links:0}
      : structuredClone(state);
    window.jpost = async (url, body) => {
      if (!url.endsWith('/publish') || body.revision !== 4) throw Error('Unexpected write');
      window.publishes++;
      return {...state, revision:5};
    };
  });
  await page.addScriptTag({path:path.resolve('app/static/storefront-editor.js')});
  await page.evaluate(async () => { await bindStorefrontSettings(document.querySelector('#editor')); });
  const publish = page.locator('[data-website-tab="publishing"]');
  await publish.click();
  await page.locator('[data-check-site]').click();
  await page.locator('[data-review-page="1"]').first().click();
  assert.equal(await page.locator('[data-check-result] b').count(), 0);
  assert.match(await page.locator('[data-check-result]').textContent(), /<b>New<\/b>/);
  await page.locator('[data-review-edit="12"]').click();
  assert.ok(await page.locator('[data-website-value="areas.12.seo_title"]').isVisible());
  await publish.click();
  await page.evaluate(() => window.checkRevision++);
  await page.locator('[data-website-publish]').click();
  assert.match(await page.locator('[data-check-result]').textContent(), /Reload/);
  assert.equal(await page.evaluate(() => window.publishes), 0);
  await page.evaluate(() => window.checkRevision--);
  page.once('dialog', d => d.dismiss());
  await page.locator('[data-website-publish]').click();
  assert.equal(await page.evaluate(() => window.publishes), 0);
  page.once('dialog', d => d.accept());
  await page.locator('[data-website-publish]').click();
  await page.waitForFunction(() => window.publishes === 1);
  assert.deepEqual(errors, []);
});

test('only participating themes offer banner uploads, saved previews and restore', async () => {
  const browser = await chromium.launch({headless:true, executablePath:process.env.POS_TEST_CHROMIUM, args:['--no-sandbox']});
  try {
    const page = await browser.newPage({viewport:{width:390,height:840}});
    page.setDefaultTimeout(5000);
    await page.setContent('<main id="editor"></main>');
    await page.addStyleTag({path:path.resolve('app/static/app.css')});
    await page.addScriptTag({path:path.resolve('app/static/storefront-editor.js')});
    await page.evaluate(async () => {
      window.esc = v => String(v ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('"','&quot;');
      window.state = {revision:0,draft:{shop:{},products:[],collections:[],locations:[],pages:[],areas:[]},catalog:[]};
      window.jget = async () => structuredClone(state);
      window.jpost = async (url, body) => {
        if (url !== '/api/admin/storefront') throw Error('Unexpected publish');
        state.draft = structuredClone(body.draft);
        state.revision++;
        return structuredClone(state);
      };
      window.staffLocationHeaders = () => ({});
      window.fetch = async (url, options) => {
        if (url !== '/api/admin/storefront/photos' || options.method !== 'POST') throw Error('Unexpected URL');
        return new Response(JSON.stringify({photo:'b'.repeat(32)+'.jpg'}));
      };
      await bindStorefrontSettings(document.querySelector('#editor'));
    });
    const tab = page.locator('[data-website-tab="banners"]');
    assert.equal(await tab.isVisible(), false);
    await page.evaluate(async () => {
      state.banners = {day:'2027-01-01', zone:'America/New_York', active:'winter', slots:[
        {label:'Winter', key:'winter', image:'cold.jpg', period:'Dec – Feb'},
        {label:'Holiday', key:'holiday', image:'holiday.jpg', period:'Mar 08 – Mar 14', holiday:true}]};
      window.editor = await bindStorefrontSettings(document.querySelector('#editor'));
    });
    await tab.click();
    const picker = page.locator('[data-banner-picker]');
    assert.equal(await picker.inputValue(),'winter');
    await picker.selectOption('holiday');
    assert.equal(await page.evaluate(() => editor.hasUnsaved()), false);
    assert.equal(await page.locator('[data-banner-preview]').getAttribute('href'), '/api/admin/storefront/preview/?banner=holiday');
    await page.locator('[data-web-photo="shop.banners.holiday"]').setInputFiles({
      name:'roses.jpg',mimeType:'image/jpeg',buffer:Buffer.from('image')});
    await page.getByLabel('Describe the photo').fill('Red & white roses');
    await page.getByLabel('Keep this part in view').selectOption('top');
    assert.equal(await page.locator('[data-banner-sample]').getAttribute('class'),'focus-top');
    await page.getByLabel('Skip this holiday').check();
    await page.locator('[data-website-save]').click();
    await page.waitForFunction(() => state.revision === 1);
    const {winter, holiday} = await page.evaluate(() => state.draft.shop.banners);
    assert.equal(winter.photo,undefined);
    assert.equal(holiday.photo,'b'.repeat(32)+'.jpg');
    assert.equal(holiday.photo_alt,'Red & white roses');
    assert.equal(holiday.skip,true);
    assert.equal(holiday.focus,'top');
    await page.getByText('Restore original photo').click();
    assert.match(await page.locator('[data-banner-sample]').getAttribute('src'),/theme\/holiday.jpg$/);
    assert.equal(await page.locator('[data-banner-sample]').evaluate(el => getComputedStyle(el).objectFit),'contain');
    assert.ok(await page.getByLabel('Skip this holiday').isChecked());
    assert.ok(await page.evaluate(() => editor.hasUnsaved()));
  } finally {
    await browser.close();
  }
});
