const test = require("node:test");
const assert = require("node:assert/strict");
const {chromium} = require("playwright");

test("day entry keeps the selected worker and date and only closes after a confirmed save", async t => {
  const browser = await chromium.launch({executablePath:process.env.POS_TEST_CHROMIUM});
  t.after(() => browser.close());
  const page = await browser.newPage();
  await page.setContent("<main></main>");
  await page.addScriptTag({content:`
    const esc = s => String(s ?? "");
    const appTimeZone = () => "America/New_York";
    const localTimestamp = ms => new Date(ms).toISOString();
    const toast = msg => document.querySelector("main").textContent = msg;
    let fail = true, payload;
    async function jpost(url, body) {
      if (url !== "/api/timeclock/manual") throw Error("Wrong endpoint");
      if (fail) throw Error("This entry overlaps recorded time.");
      payload = body;
      return {card:73};
    }
  `});
  await page.addScriptTag({path:"app/static/timeclock.js"});
  await page.evaluate(() => timeEntry({day:"2026-11-03", management:true, location:2,
    locations:[{id:2,name:"Shop",display_zone:"America/New_York"}],
    workerOptions:timeOptions([{worker:3,name:"Ann"},{worker:7,name:"Sam"}],7,"worker"),
    onSave:values => { document.body.dataset.savedDay = values.started_day; }}));
  assert.equal(await page.locator("[name=worker]").inputValue(),"7");
  assert.equal(await page.locator("[name=started_day]").inputValue(),"2026-11-03");
  await page.locator("[name=started]").fill("09:00");
  await page.locator("[name=ended]").fill("17:00");
  await page.locator("[name=reason]").fill("Missing shift from paper timesheet");
  await page.getByRole("button",{name:"Save shift"}).click();
  await page.getByText("This entry overlaps recorded time.").waitFor();
  await page.evaluate(()=>{fail=false;});
  await page.getByRole("button",{name:"Save shift"}).click();
  await page.getByText("Shift saved.",{exact:true}).waitFor();
  assert.deepEqual(await page.evaluate(()=>[payload.worker,payload.location,payload.started,payload.ended,
    document.body.dataset.savedDay,!!document.querySelector("dialog[open]")]),
    [7,2,"2026-11-03T09:00:00","2026-11-03T17:00:00","2026-11-03",false]);
});
