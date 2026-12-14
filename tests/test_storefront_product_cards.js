const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync('app/static/storefront-editor.js', 'utf8');
const cardSource = source.slice(source.indexOf('  function productCard('), source.indexOf('  function rowList('));
const render = vm.runInNewContext(`(function(row, item) {
  const endpoint = '/api/admin/storefront';
  const draft = {collections:[{id:'flowers', name:'Flowers'}]};
  const esc = value => String(value ?? '').replaceAll('&','&amp;').replaceAll('<','&lt;').replaceAll('>','&gt;').replaceAll('"','&quot;');
  const legacyCategoryIds = () => [];
  ${cardSource}
  return productCard(row, item);
})`);

test('product card shows photo, base price, categories, status and escaped description', () => {
  const html = render({sku:'SKU1', photo:'photo.webp', category_ids:['flowers'], listed:true,
    availability:'available', featured:true, checkout_addon:true, description:'Fresh <roses>', sizes:[{name:'Deluxe'}]},
    {name:'Bouquet', price:1250});
  assert.match(html, /photos\/photo.webp/);
  assert.match(html, /\$12\.50/);
  assert.match(html, /Flowers/);
  assert.match(html, /Shown on website · Available · Front page · Checkout add-on/);
  assert.match(html, /Fresh &lt;roses&gt;/);
  assert.match(html, /1 size option/);
});

test('product card identifies missing details and hidden products', () => {
  const html = render({sku:'SKU2', listed:false}, null);
  assert.match(html, /No photo/);
  assert.match(html, /Price not set/);
  assert.match(html, /Hidden from website/);
  assert.match(html, /No category selected/);
  assert.match(html, /No description/);
});

test('checkout add-on card label requires the explicit boolean selection', () => {
  for (const value of [false, undefined, 'true', 'false', 1]) {
    const html = render({sku:'GIFT',checkout_addon:value,collection:'Website Add-ons',addon_group:'Extras',addon_skus:'CARD'}, null);
    assert.doesNotMatch(html, /Checkout add-on/);
  }
});
