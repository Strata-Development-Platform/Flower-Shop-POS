const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');
const source = readFileSync('app/static/timeclock.js', 'utf8');

test('week navigation retains worker scope while clearing stale pay-period and date filters', () => {
  const context = vm.createContext({});
  vm.runInContext(source, context);
  const previous = {location:'2',worker:'7',schedule:'3',relationship:'employee',
    period:'99',from:'2026-11-05',through:'2026-11-18',review:'approved'};
  const next = context.timeReviewWeek(previous,'2026-11-02');
  assert.deepEqual(JSON.parse(JSON.stringify(next)), {
    location:'2',worker:'7',schedule:'3',relationship:'employee',week:'2026-11-02'});
  assert.equal(previous.period,'99');
  assert.equal(previous.from,'2026-11-05');
});

test('a late weekly response cannot replace a more recently requested historical week', async () => {
  const requests = [];
  const root = {innerHTML:'',querySelectorAll:()=>[]};
  const context = vm.createContext({
    state:{tab:'timeclock-dashboard'},URLSearchParams,clearTimeout(){},
    jget:()=>new Promise(resolve=>requests.push(resolve)),
    $:()=>root,
  });
  vm.runInContext(source, context);
  const first = context.renderTimeclockDashboard();
  const second = context.renderTimeclockDashboard();
  assert.equal(requests.length,2);
  // Change workspaces before the second response; neither response may render.
  context.state.tab='timeclock-mine';
  requests[1]({});
  await second;
  context.state.tab='timeclock-dashboard';
  requests[0]({});
  await first;
  assert.equal(root.innerHTML,'');
});
