const assert = require('node:assert/strict');
const {readFileSync} = require('node:fs');
const vm = require('node:vm');
const test = require('node:test');

function reportContext(confirm, fetch) {
  const status={textContent:''}, main={querySelector:()=>null,replaceChildren(...items){this.items=items;}};
  const context=vm.createContext({confirm,fetch,encodeURIComponent,
    document:{querySelector:()=>null,getElementById:()=>status,createElement:()=>({})},
    window:{opener:null},location:{origin:'https://pos.example.test'}});
  vm.runInContext(readFileSync('app/static/delivery-report.js','utf8'),context);
  context.document.querySelector=()=>main;
  return {context,status,main,button:{dataset:{source:'paper',recordId:'2'},disabled:false}};
}

test('canceling report deletion sends no request', async () => {
  const {context,button}=reportContext(()=>false,()=>{throw Error('Unexpected deletion');});
  await context.deleteDeliveryReport(button);
  assert.equal(button.disabled,false);
});

test('confirmed report deletion uses the admin API and preserves history navigation', async () => {
  let sent;
  const {context,button,main}=reportContext(()=>true,async (url,options)=>{
    sent={url,options};return {ok:true,json:async()=>({ok:true})};
  });
  await context.deleteDeliveryReport(button);
  assert.equal(sent.url,'/api/admin/delivery-history/paper/2');
  assert.equal(sent.options.method,'DELETE');
  assert.equal(JSON.parse(sent.options.body).confirmed,true);
  assert.equal(main.items[0].textContent,'Delivery report deleted');
  assert.match(main.items[1].textContent,/completed-delivery status/);
});

test('rejected deletion keeps the report visible and allows retry', async () => {
  const {context,button,status,main}=reportContext(()=>true,async()=>({ok:false,json:async()=>({error:'Administrator access required.'})}));
  await context.deleteDeliveryReport(button);
  assert.equal(status.textContent,'Administrator access required.');
  assert.equal(button.disabled,false);
  assert.equal(main.items,undefined);
});

test('history day arrows cross daylight-saving boundaries without shifting the date', () => {
  const context=vm.createContext({window:{addEventListener(){}},Date});
  vm.runInContext(readFileSync('app/static/delivery-history.js','utf8'),context);
  assert.equal(context.deliveryHistoryDay('2026-11-01',-1),'2026-10-31');
  assert.equal(context.deliveryHistoryDay('2026-03-08',1),'2026-03-09');
  assert.equal(context.deliveryHistoryDay('2026-12-31',1),'2027-01-01');
});
