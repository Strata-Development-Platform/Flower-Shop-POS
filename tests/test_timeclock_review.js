const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');
const source = readFileSync('app/static/timeclock.js', 'utf8');

test('compact timesheet keeps zero hours and both period totals, and restricts edits', () => {
  const context = vm.createContext({esc:String, dateLabel:String});
  vm.runInContext(source, context);
  vm.runInContext(readFileSync('app/static/timeclock-admin.js','utf8'), context);
  const data = {
    can_manage:true, today:'2026-11-08', from:'2026-11-02', through:'2026-11-08', zone:'UTC',
    current_week:'2026-11-02',previous_week:'2026-10-26',next_week:null,
    cards:[{id:1,corrected:true,issues:[]}], corrections:[],
    week_grid:{
      days:[{date:'2026-11-02',label:'Mon'},{date:'2026-11-03',label:'Tue'}],
      rows:[{worker:1,name:'Alex',paid:3601,cells:[{paid:3601,shifts:[{id:1}]},{paid:0,shifts:[]}]},
            {worker:2,name:'Lee',paid:0,cells:[{paid:0,shifts:[]},{paid:0,shifts:[]}]}]
    },
    week_totals:[1,2].map(worker=>({worker,pay_periods:[
      {start_day:'2026-10-27',end_day:'2026-11-02',paid:worker===1?32401:0,locked:true},
      {start_day:'2026-11-03',end_day:'2026-11-09',paid:0,locked:false}
    ]}))
  };
  const output = context.weeklySheet(data);
  assert.match(output, /data-time-week="2026-10-26"\s+aria-label="Previous week"[^>]*>←/);
  assert.match(output, /aria-label="Next week"[^>]*disabled>→/);
  assert.match(output, /disabled>This week/);
  assert.match(output, /1:00:01\*/);
  assert.match(output, /2026-10-27 – 2026-11-02<\/small>9:00:01/);
  assert.match(output, /2026-11-03 – 2026-11-09<\/small>0:00/);
  assert.match(output, /Lee/);
  assert.doesNotMatch(output, /data-time-edit|data-time-day="2026-11-02"/);
  assert.match(output, /data-time-day="2026-11-03"/);
  assert.doesNotMatch(context.weeklySheet({...data,can_manage:false}), /data-time-edit|data-time-day/);
  assert.match(context.weeklySheet({...data,week_grid:{rows:[],days:[]},week_totals:[]}), /No employees/);
});

test('location buttons distinguish mobile, off-site and terminal days including locked and overnight shifts', () => {
  const context = vm.createContext({esc:String, dateLabel:String});
  vm.runInContext(source, context);
  vm.runInContext(readFileSync('app/static/timeclock-admin.js','utf8'), context);
  const data = {can_manage:true,from:'2026-11-02',through:'2026-11-08',today:'2026-11-08',
    cards:[{id:1,locked:true,issues:[],punch_locations:{in:{source:'shop'},out:{off_site_meters:800}}},
           {id:2,issues:[],punch_locations:{}},{id:3,issues:[],punch_locations:{in:{source:'sample'}}}],
    corrections:[],week_totals:[{worker:1,pay_periods:[]}],
    week_grid:{days:[2,3,4].map(d=>({date:'2026-11-0'+d,label:'Day '+d})),rows:[{
      worker:1,name:'Taylor',paid:7200,cells:[
        {paid:1800,shifts:[{id:1,continues:true}]},
        {paid:3600,shifts:[{id:1,continued:true},{id:3}]},
        {paid:1800,shifts:[{id:2}]}]}]}};
  const html = context.weeklySheet(data);
  assert.match(html,/data-clock-locations="1"[^>]*aria-label="Mobile · View address and GPS for Taylor Day 2"/);
  assert.match(html,/data-clock-locations="1,3"[^>]*aria-label="Off-site · View address and GPS for Taylor Day 3"/);
  assert.doesNotMatch(html,/data-time-edit="1"|data-clock-locations="2"/);
  assert.doesNotMatch(context.weeklySheet({...data,can_manage:false}),/data-clock-locations/);
});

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
