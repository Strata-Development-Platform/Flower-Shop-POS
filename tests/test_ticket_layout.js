const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');
const source = readFileSync('app/static/order-ticket.js', 'utf8');
const functions = source.slice(source.indexOf('function overflows'), source.indexOf('function fitTicket()'));

function fixture(contentHeight, {minimum = 8, fontSize = 20} = {}) {
  let size = fontSize;
  const content = {dataset: {}, classList: {contains: () => false}, style: {removeProperty(key) {delete this[key];}},
    getBoundingClientRect: () => ({height: contentHeight * size / fontSize * Number(content.dataset.autoFit || 1)}),
    get scrollHeight() {return contentHeight * size / fontSize;}, scrollWidth: 180};
  const panel = {clientHeight: 200, clientWidth: 200, dataset: {minSize: minimum},
    classList: {remove(){}, add(){}},
    querySelector: selector => selector.includes('.card-content') ||
      selector.includes('[data-auto-fit]') && content.dataset.autoFit ? content : null,
    style: {removeProperty() {size = fontSize;}, set fontSize(value) {size = parseFloat(value);}}};
  const context = vm.createContext({getComputedStyle: () => ({paddingTop: '10px', paddingBottom: '10px',
    paddingLeft: '10px', paddingRight: '10px', fontSize: `${fontSize * 96 / 72}px`})});
  vm.runInContext(functions, context);
  return {context, panel, content};
}

test('centered content is checked against both padded edges even without scroll overflow', () => {
  const {context, panel} = fixture(190);
  // A vertically translated child can clip above the panel while scrollHeight reports no overflow.
  panel.scrollHeight = panel.clientHeight;
  assert.equal(context.overflows(panel), true);
});

test('long card shrinks until it fits and the font resets on each fit', () => {
  const {context, panel} = fixture(300);
  assert.equal(context.fitPanel(panel), true);
  assert.equal(context.overflows(panel), false);
  assert.equal(context.fitPanel(panel), true);
});

test('oversized content scales inside the original panel without accumulating shrinkage', () => {
  const {context, panel, content} = fixture(1000);
  assert.equal(context.fitPanel(panel), false);
  assert.equal(context.fitTicketPanel(panel), true);
  const scale = Number(content.dataset.autoFit);
  assert.ok(scale > .44 && scale < .45);
  assert.equal(context.overflows(panel), false);
  assert.equal(context.fitTicketPanel(panel), true);
  assert.equal(Number(content.dataset.autoFit), scale);
  panel.clientHeight = 1100;
  assert.equal(context.fitTicketPanel(panel), true);
  assert.equal(content.dataset.autoFit, undefined);
  assert.equal(content.style.transform, undefined);
  assert.equal(content.style.width, undefined);
});

test('a panel without a measurable print area cannot be marked ready', () => {
  const {context, panel} = fixture(1000);
  panel.clientHeight = 0;
  assert.equal(context.fitTicketPanel(panel), false);
});

test('a crowded shop copy releases unused space before reducing the font', () => {
  const {context, panel} = fixture(100);
  panel.querySelector = () => null;
  panel.scrollWidth = 200;
  panel.scrollHeight = 230;
  panel.classList.add = name => { if (name === 'compact-ticket') panel.scrollHeight = 185; };
  assert.equal(context.fitTicketPanel(panel), true);
  assert.equal(parseFloat(context.getComputedStyle(panel).fontSize), 20 * 96 / 72);
});

test('shop copy and driver slip still use their scroll dimensions', () => {
  const {context, panel} = fixture(100);
  panel.querySelector = () => null;
  panel.scrollWidth = 200;
  panel.scrollHeight = 202;
  assert.equal(context.overflows(panel), true);
  panel.scrollHeight = 200;
  assert.equal(context.overflows(panel), false);
});

test('card previews follow independent choices and the regular 18 pt script preset', () => {
  const app = readFileSync('app/static/app.js', 'utf8');
  const fields = {
    ticket_ack_font: {value: 'times'}, ticket_ack_size: {value: '14', validity: {valid: true}},
    ticket_message_font: {value: 'arial'}, ticket_message_size: {value: '20', validity: {valid: true}},
    ticket_message_weight: {value: 'bold'},
  };
  const samples = {ack: {style: {}}, message: {style: {}}};
  const preset = {};
  const editor = {
    querySelector: selector => selector === '[data-script-preset]' ? preset : fields[selector.split('"')[1]],
    querySelectorAll: () => Object.keys(samples).map(ticketCard => ({
      dataset: {ticketCard}, querySelector: () => samples[ticketCard],
    })),
    addEventListener(name, listener) { this[name] = listener; },
  };
  const preview = vm.runInNewContext('(' + app.slice(app.indexOf('function bindTicketCards('),
    app.indexOf('function zipPriceEditor(')) + ')', {$: () => editor});
  const fonts = {families: {times: 'Times New Roman', arial: 'Arial', great_vibes: 'Great Vibes'}};
  preview({ticket_ack_font: fonts, ticket_message_font: fonts});
  assert.deepEqual(samples.ack.style, {fontFamily: 'Times New Roman', fontSize: '14pt', fontWeight: 'bold'});
  assert.deepEqual(samples.message.style, {fontFamily: 'Arial', fontSize: '20pt', fontWeight: 'bold'});
  preset.onclick();
  const script = {fontFamily: 'Great Vibes', fontSize: '18pt', fontWeight: 'normal'};
  assert.deepEqual(samples.ack.style, script);
  assert.deepEqual(samples.message.style, script);
  fields.ticket_message_font.value = 'arial';
  fields.ticket_message_size.value = '16';
  editor.input();
  assert.deepEqual(samples.ack.style, script);
  assert.deepEqual(samples.message.style, {fontFamily: 'Arial', fontSize: '16pt', fontWeight: 'normal'});
});
