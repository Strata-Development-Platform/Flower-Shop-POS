const {test} = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');

const source = fs.readFileSync('app/static/storefront-editor.js', 'utf8');
const parse = vm.runInNewContext(source + '\nparseFloranextCategories;');
const parseFrontPage = vm.runInNewContext(source + '\nparseFloranextFrontPage;');

test('imports duplicate names using source IDs and keeps inactive categories hidden', () => {
  const text = 'Source: example\n2||1|5|Categories\n10|2|1|2|Flowers\n11|2|0|3|Flowers\n12|11|1|1|Roses\n';
  const rows = parse(text, []);
  assert.equal(rows.length, 3);
  assert.equal(rows[0].id, 'fn-10');
  assert.equal(rows[1].id, 'fn-11');
  assert.equal(rows[1].enabled, false);
  assert.equal(rows[2].parent_id, 'fn-11');
  assert.equal(rows[2].parent, 'Flowers');
  assert.equal(parse(text, rows).length, 0);
});

test('rejects duplicate IDs, missing parents, and cycles', () => {
  assert.throws(() => parse('2||1|0|Root\n3|2|1|0|One\n3|2|1|0|Two', []));
  assert.throws(() => parse('2||1|0|Root\n3|9|1|0|One', []));
  assert.throws(() => parse('2||1|0|Root\n3|4|1|0|One\n4|3|1|0|Two', []));
});

test('reads front-page show, hide, and position without mixing in add-ons', () => {
  const text = 'Floranext visible source controls example\n10|SKU-1|Show|0|10.00|First\n11|SKU-2|Hide|5|20.00|Second\n\nWebsite add-on groups: example\n';
  const rows = parseFrontPage(text);
  assert.equal(rows.length, 2);
  assert.equal(rows[0].sku, 'SKU-1');
  assert.equal(rows[0].show, true);
  assert.equal(rows[1].show, false);
  assert.equal(rows[1].position, '5');
  assert.throws(() => parseFrontPage('10|SKU-1|Show|0|10.00|First\n11|SKU-1|Show|0|10.00|Second'));
});

const mergeAreas = vm.runInNewContext(source + '\nmergeWebsiteAreas;');
test('delivery imports retain edited pages and reject conflicting old links', () => {
  const text = 'kind\tname\tregion\tslug\told\r\nzip\t23181\tVA\t23181\t/flower-delivery-23181\r\n';
  const result = mergeAreas(text, [], []);
  assert.equal(result.additions[0].zips, '23181');
  assert.equal(result.links[0].new, '/delivery/23181/');
  result.additions[0].description = 'Keep this';
  const again = mergeAreas(text, result.additions, result.links);
  assert.equal(again.additions.length + again.links.length, 0);
  assert.throws(() => mergeAreas(text, [], [{old:'/flower-delivery-23181',new:'/catalog/'}]));
  assert.throws(() => mergeAreas(text.replace('/flower-', '//external/flower-'), [], []));
});

test('reviewed tables require the expected columns and preserve reference text', () => {
  const read = vm.runInNewContext(source + '\nreadWebsiteTable;');
  const keys = ['reference','email','ordered','summary'];
  assert.equal(read('\uFEFFreference\temail\tordered\tsummary\n00042\ta@example.test\t2024-01-01\tFlowers',keys)[0].reference, '00042');
  assert.throws(() => read('old\tnew\n/a\t', ['old','new']));
  assert.throws(() => read('email\treference\nx\ty', keys));
});
