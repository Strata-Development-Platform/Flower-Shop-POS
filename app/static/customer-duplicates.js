/* Administrative duplicate suggestions and explicit, balance-checked merges. */
'use strict';
let duplicateScanRevision = 0, duplicateReviewRevision = 0;

function duplicateProfileLabel(profile) {
  return `${profile.name || 'Unnamed customer'} (#${profile.customer_id})`;
}

function duplicateSummaryMarkup(summary) {
  return `<dl class="duplicate-totals"><div><dt>Known amount due</dt><dd>${money(summary.open_balance_cents / 100)}</dd></div>
    <div><dt>Store credit</dt><dd>${money(summary.store_credit_cents / 100)}</dd></div>
    <div><dt>Orders / payments</dt><dd>${summary.order_count} / ${summary.payment_count}</dd></div>
    <div><dt>Event proposals</dt><dd>${summary.proposal_count}</dd></div>
    <div><dt>Unverified invoices</dt><dd>${summary.unverified_invoices}</dd></div>
    <div><dt>Current / archived review flags</dt><dd>${summary.current_review_count || 0} / ${summary.archive_review_count || 0}</dd></div></dl>`;
}

function duplicateOriginalsMarkup(profiles) {
  return profiles.map(profile => `<details class="panel"><summary>${esc(duplicateProfileLabel(profile))}</summary>
    <dl class="duplicate-original">${Object.entries(profile).filter(([,value]) => value !== null && value !== '').map(([key,value]) =>
      `<div><dt>${esc(key.replaceAll('_',' '))}</dt><dd>${esc(value)}</dd></div>`).join('')}</dl></details>`).join('');
}

async function renderCustomerDuplicates() {
  ++duplicateReviewRevision;
  const revision = ++duplicateScanRevision;
  $('#view').innerHTML = `${pageHeading('Merge duplicate customers', 'Administration · All locations')}
    <p>Review suggested matches by name, phone and billing address. Choose the account and contact details to keep, then review and confirm the selected merges. Orders, payments and original contact records are retained.</p>
    <section class="panel"><form id="duplicate-scan" class="bar"><label>Filter accounts<input name="q" type="search" maxlength="254" placeholder="Name, phone or address"></label><label>Pairs per page<select name="page_size"><option value="25">25</option><option value="50" selected>50</option><option value="100">100</option><option value="250">250</option><option value="all">All</option></select></label><button>Find duplicates</button></form><div id="duplicate-selection" class="bar"></div>
    <p class="sub">A shared name, household address or business phone can belong to different people. Suggestions always need an administrator’s review.</p><div id="duplicate-candidates" aria-live="polite"></div></section>
    <details class="panel"><summary>Choose two accounts manually</summary><div class="duplicate-columns">
      <div><label>First account<input id="merge-first-search" type="search"></label><div id="merge-first-results"></div><p id="merge-first-picked"></p></div>
      <div><label>Other account<input id="merge-second-search" type="search"></label><div id="merge-second-results"></div><p id="merge-second-picked"></p></div></div>
      <button id="merge-manual-review" type="button" disabled>Review accounts</button></details>
    <section id="duplicate-review" class="panel" hidden aria-live="polite"></section>
    <details class="panel"><summary>Recent merges and original contact records</summary><div id="duplicate-history"></div></details>`;
  let first, second;
  const reviewButton = $('#merge-manual-review');
  const updateManual = () => {reviewButton.disabled = !first || !second || first.customer_id === second.customer_id;};
  for (const role of ['first','second']) bindAccountLookup($('#merge-'+role+'-search'),$('#merge-'+role+'-results'), profile => {
    if (role === 'first') first = profile; else second = profile;
    $('#merge-'+role+'-picked').textContent = duplicateProfileLabel(profile);updateManual();
  });
  reviewButton.onclick = () => openCustomerMerge(first.customer_id,second.customer_id);
  const form = $('#duplicate-scan'), selected = new Map();
  let filter = '', visible = [];
  const pairKey = row => [row.primary.customer_id,row.duplicate.customer_id].sort((a,b)=>a-b).join(':');
  function selectionBar() {
    const bar = $('#duplicate-selection');
    bar.innerHTML = `<span>${selected.size} pairs selected</span><button id="duplicate-select-all" type="button">Select all matching pairs</button>
      <button id="duplicate-clear" type="button" ${selected.size?'':'disabled'}>Clear selection</button>
      <button id="duplicate-review-selected" type="button" ${selected.size?'':'disabled'}>Review selected merges</button>`;
    $('#duplicate-clear').onclick=()=>{selected.clear();syncSelection();};
    $('#duplicate-review-selected').onclick=()=>openCustomerBatchMerge(duplicateMergeGroups([...selected.values()]));
    $('#duplicate-select-all').onclick=async()=>{
      const button=$('#duplicate-select-all'), revision=duplicateScanRevision;
      button.disabled=true;
      try {
        const data=await jget('/api/admin/customer-duplicates?'+new URLSearchParams({q:filter,page_size:'all'}));
        if(!bar.isConnected || revision!==duplicateScanRevision)return;
        for(const row of data.rows)selected.set(pairKey(row),row);
        syncSelection();
      } catch(error){if(bar.isConnected && revision===duplicateScanRevision){toast(error.message);button.disabled=false;}}
    };
  }
  function syncSelection() {
    for(const box of $('#duplicate-candidates').querySelectorAll('[data-duplicate-select]'))box.checked=selected.has(box.dataset.duplicateSelect);
    const all=$('#duplicate-page-all');
    if(all){const count=visible.filter(row=>selected.has(pairKey(row))).length;all.checked=!!visible.length && count===visible.length;all.indeterminate=count>0 && count<visible.length;}
    selectionBar();
  }
  form.onsubmit = event => {event.preventDefault();if(filter!==form.elements.q.value.trim())selected.clear();void load(1);};
  form.elements.page_size.onchange=()=>load(1);

  async function load(page) {
    const current = ++duplicateScanRevision, target = $('#duplicate-candidates');
    target.textContent = 'Finding possible duplicate accounts…';
    if(filter!==form.elements.q.value.trim())selected.clear();
    filter=form.elements.q.value.trim();
    try {
      const data = await jget('/api/admin/customer-duplicates?'+new URLSearchParams({q:filter,page,page_size:form.elements.page_size.value}));
      if (!target.isConnected || current !== duplicateScanRevision) return;
      visible=data.rows;page=data.page;
      target.innerHTML = `<p>${data.total} possible duplicate pairs. Already linked accounts are excluded.</p>
        <div class="table-scroll"><table class="grid"><thead><tr><th><input id="duplicate-page-all" type="checkbox" aria-label="Select all pairs on this page"></th><th>Account</th><th>Possible duplicate</th><th>Why it matched</th><th>Review</th></tr></thead><tbody>${data.rows.map(row =>
          `<tr><td><input type="checkbox" data-duplicate-select="${pairKey(row)}" aria-label="Select ${esc(duplicateProfileLabel(row.primary))} and ${esc(duplicateProfileLabel(row.duplicate))}"></td><td>${esc(duplicateProfileLabel(row.primary))}<div class="sub">${esc(row.primary.phone || row.primary.email)}</div></td>
          <td>${esc(duplicateProfileLabel(row.duplicate))}<div class="sub">${esc(row.duplicate.phone || row.duplicate.email)}</div></td>
          <td>${esc(row.confidence)}<div class="sub">${esc(row.reasons.join(' · '))}</div></td>
          <td><button type="button" data-review-primary="${row.primary.customer_id}" data-review-duplicate="${row.duplicate.customer_id}">Review merge</button></td></tr>`).join('') || '<tr><td colspan="5">No matching accounts found. You can also choose two accounts manually.</td></tr>'}</tbody></table></div>
          <div class="bar"><button data-duplicate-page="${page-1}" ${page<=1?'disabled':''}>Previous</button><span>Page ${page} of ${Math.max(1,Math.ceil(data.total/data.page_size))}</span><button data-duplicate-page="${page+1}" ${page*data.page_size>=data.total?'disabled':''}>Next</button></div>`;
      for(const box of target.querySelectorAll('[data-duplicate-select]'))box.onchange=()=>{
        const row=visible.find(row=>pairKey(row)===box.dataset.duplicateSelect);
        if(box.checked)selected.set(pairKey(row),row);else selected.delete(pairKey(row));syncSelection();
      };
      $('#duplicate-page-all').onchange=event=>{for(const row of visible){if(event.target.checked)selected.set(pairKey(row),row);else selected.delete(pairKey(row));}syncSelection();};
      syncSelection();
      for (const button of target.querySelectorAll('[data-review-primary]')) button.onclick = () => openCustomerMerge(Number(button.dataset.reviewPrimary),Number(button.dataset.reviewDuplicate));
      for (const button of target.querySelectorAll('[data-duplicate-page]')) button.onclick = () => load(Number(button.dataset.duplicatePage));
    } catch (error) {if(target.isConnected && current===duplicateScanRevision)target.textContent=error.message;}
  }
  const history = $('#duplicate-history');
  history.closest('details').addEventListener('toggle',async event => {
    if(!event.target.open) return;
    history.textContent='Loading merge records…';
    try {
      const data=await jget('/api/admin/customer-merge-history');
      if(!history.isConnected)return;
      history.innerHTML=data.rows.map(row=>`<details><summary>${esc(row.created_at)} · #${row.duplicate_customer_id} → #${row.primary_customer_id} · ${esc(row.actor)}</summary>
        ${duplicateSummaryMarkup(row.snapshot.combined)}<h3>Original profiles before this merge</h3>${duplicateOriginalsMarkup(row.snapshot.profiles)}</details>`).join('') || '<p>No reviewed merges recorded.</p>';
    } catch(error){if(history.isConnected)history.textContent=error.message;}
  });
  if(revision===duplicateScanRevision) await load(1);
}

async function openCustomerMerge(primary, duplicate, choices = {}, focusField = '') {
  const target = $('#duplicate-review'), revision = ++duplicateReviewRevision;
  if(!target)return;
  target.hidden=false;target.textContent='Preparing account and balance comparison…';
  const body={primary_id:primary,duplicate_id:duplicate,choices};
  try {
    const review=await jpost('/api/admin/customer-duplicates/preview',body);
    if(!target.isConnected || revision!==duplicateReviewRevision)return;
    const profiles=new Map(review.profiles.map(profile=>[profile.customer_id,profile]));
    const source=profiles.get(primary), other=profiles.get(duplicate);
    target.innerHTML=`<h2 tabindex="-1">Review customer merge</h2>
      <label>Keep this account as the main account<select id="merge-primary">${[source,other].map(profile=>`<option value="${profile.customer_id}" ${profile.customer_id===primary?'selected':''}>${esc(duplicateProfileLabel(profile))}</option>`).join('')}</select></label>
      <div class="duplicate-columns"><div><h3>${esc(duplicateProfileLabel(source))}</h3>${duplicateSummaryMarkup(review.before[0])}</div>
      <div><h3>${esc(duplicateProfileLabel(other))}</h3>${duplicateSummaryMarkup(review.before[1])}</div></div>
      <h3>Choose contact details for the main account</h3><p class="sub">Missing values are filled from the other profiles by default. Original profiles, alternate contact details and addresses remain available in the merged account and merge history.</p>
      <div class="table-scroll"><table class="grid"><thead><tr><th>Contact detail</th><th>Use saved value from</th></tr></thead><tbody>${review.fields.map(field=>
        `<tr><th>${esc(field.label)}${field.conflict?'<div class="finance-note">Different saved values</div>':''}</th><td><select data-merge-field="${field.key}" aria-label="${esc(field.label)} source">${field.values.map(value=>
          `<option value="${value.customer_id}" ${value.customer_id===field.source_id?'selected':''}>#${value.customer_id}: ${esc(value.value || 'Not recorded')}</option>`).join('')}</select></td></tr>`).join('')}</tbody></table></div>
      <h3>Combined account after merging</h3>${duplicateSummaryMarkup(review.combined)}
      <p>${review.blockers.length?'Merge needs review.':'Balance and store-credit totals match the two source accounts.'}</p>
      ${review.blockers.map(message=>`<p class="finance-note" role="alert">${esc(message)}</p>`).join('')}
      ${review.additional_order_ids.length?`<p>Orders requiring review: ${review.additional_order_ids.map(id=>`<button type="button" data-merge-order="${id}">Order ${id}</button>`).join(' ')}</p>`:''}
      <details><summary>All original profiles and saved details</summary>${duplicateOriginalsMarkup(review.profiles)}</details>
      <div class="bar"><button id="merge-confirm" type="button" ${review.blockers.length?'disabled':''}>Confirm merge</button><button id="merge-refresh" type="button" class="secondary">Review again</button>
      <button id="merge-cancel" type="button" class="secondary">Cancel</button></div><p id="merge-status" role="status"></p>`;
    const fieldChoices=()=>Object.fromEntries([...target.querySelectorAll('[data-merge-field]')].map(select=>[select.dataset.mergeField,Number(select.value)]));
    for(const select of target.querySelectorAll('[data-merge-field]'))select.onchange=()=>openCustomerMerge(primary,duplicate,fieldChoices(),select.dataset.mergeField);
    $('#merge-primary').onchange=event=>openCustomerMerge(Number(event.target.value),Number(event.target.value)===primary?duplicate:primary);
    $('#merge-refresh').onclick=()=>openCustomerMerge(primary,duplicate,fieldChoices());
    $('#merge-cancel').onclick=()=>{++duplicateReviewRevision;target.hidden=true;target.replaceChildren();};
    for(const button of target.querySelectorAll('[data-merge-order]'))button.onclick=()=>openOrder(Number(button.dataset.mergeOrder));
    const button=$('#merge-confirm'), status=$('#merge-status');
    let pending, saving=false;
    button.onclick=async()=>{
      if(saving || review.blockers.length)return;
      if(!pending){
        if(!confirm(`Merge ${duplicateProfileLabel(other)} into ${duplicateProfileLabel(source)}? The combined known amount due is ${money(review.combined.open_balance_cents/100)} and store credit is ${money(review.combined.store_credit_cents/100)}. All original records will be retained.`))return;
        pending={...body,choices:review.choices,digest:review.digest,confirmed:true,request_key:uniquePaymentKey()};
      }
      saving=true;for(const input of target.querySelectorAll('button,select'))input.disabled=true;
      status.textContent='Merging reviewed accounts…';
      try {
        const result=await jpost('/api/admin/customer-duplicates/merge',pending);
        if(!target.isConnected)return;
        toast('Customer accounts merged · balance '+money(result.combined.open_balance_cents/100));
        await renderCustomerDetail(result.account_key,1,()=>show('customer-duplicates'));
      } catch(error){
        if(!target.isConnected)return;
        status.textContent=error.message;
        $('#merge-refresh').disabled=false;$('#merge-cancel').disabled=false;
        if(error instanceof TypeError){button.disabled=false;button.textContent='Retry same merge';}
      } finally {saving=false;}
    };
    if(focusField) target.querySelector(`[data-merge-field="${focusField}"]`)?.focus();
    else {target.querySelector('h2').focus();target.scrollIntoView({block:'start',behavior:'smooth'});}
  } catch(error){if(target.isConnected && revision===duplicateReviewRevision)target.textContent=error.message;}
}

// Connected selected pairs form one account group; disconnected groups stay separate.
function duplicateMergeGroups(rows) {
  const parent=new Map();
  const root=id=>{if(!parent.has(id))parent.set(id,id);let result=id;while(parent.get(result)!==result)result=parent.get(result);return result;};
  for(const row of rows){const a=root(row.primary.customer_id),b=root(row.duplicate.customer_id);parent.set(Math.max(a,b),Math.min(a,b));}
  const groups=new Map();
  for(const id of parent.keys()){const key=root(id);if(!groups.has(key))groups.set(key,[]);groups.get(key).push(id);}
  return [...groups.values()].map(ids=>{ids.sort((a,b)=>a-b);return {primary_id:ids[0],duplicate_ids:ids.slice(1),choices:{}};});
}

async function openCustomerBatchMerge(groups, focusField='') {
  const target=$('#duplicate-review'), revision=++duplicateReviewRevision;
  if(!target)return;
  target.hidden=false;target.textContent='Checking selected accounts and balances…';
  try {
    const review=await jpost('/api/admin/customer-duplicates/batch-preview',{groups});
    if(!target.isConnected || revision!==duplicateReviewRevision)return;
    const reviewed=review.groups.map(group=>({primary_id:group.primary_id,duplicate_ids:group.duplicate_ids,choices:group.choices}));
    target.innerHTML=`<h2 tabindex="-1">Review ${review.merge_count} selected merges in ${review.groups.length} groups</h2>
      <p>Each group keeps its own main account. Check the accounts and contact choices before confirming. All original records are retained.</p>
      ${review.groups.map((group,index)=>{
        const roots=[group.primary_id,...group.duplicate_ids], profiles=new Map(group.profiles.map(profile=>[profile.customer_id,profile]));
        return `<section class="panel"><h3>Group ${index+1}</h3><label>Keep this main account<select data-batch-primary="${index}">${roots.map(id=>`<option value="${id}" ${id===group.primary_id?'selected':''}>${esc(duplicateProfileLabel(profiles.get(id)))}</option>`).join('')}</select></label>
          <details><summary>${roots.length} accounts being combined</summary>${roots.map((id,i)=>`<h4>${esc(duplicateProfileLabel(profiles.get(id)))}</h4>${duplicateSummaryMarkup(group.before[i])}`).join('')}</details>
          <details><summary>Choose contact details${group.fields.some(field=>field.conflict)?' · Different saved values':''}</summary><div class="table-scroll"><table class="grid"><thead><tr><th>Contact detail</th><th>Keep saved value from</th></tr></thead><tbody>${group.fields.map(field=>`<tr><th>${esc(field.label)}${field.conflict?' · Different saved values':''}</th><td><select data-batch-field="${index}:${field.key}" aria-label="Group ${index+1} ${esc(field.label)} source">${field.values.map(value=>`<option value="${value.customer_id}" ${value.customer_id===field.source_id?'selected':''}>#${value.customer_id}: ${esc(value.value || 'Not recorded')}</option>`).join('')}</select></td></tr>`).join('')}</tbody></table></div></details>
          <h4>Combined account</h4>${duplicateSummaryMarkup(group.combined)}
          ${group.blockers.map(message=>`<p role="alert" class="finance-note">${esc(message)}</p>`).join('')}
          <details><summary>All original profiles and saved details</summary>${duplicateOriginalsMarkup(group.profiles)}</details></section>`;
      }).join('')}
      <p>${review.blocked?'Resolve the indicated groups before merging.':'Balance, store credit and record counts match for every group.'}</p>
      <div class="bar"><button id="batch-merge-confirm" type="button" ${review.blocked?'disabled':''}>Confirm all selected merges</button>
      <button id="batch-merge-refresh" type="button">Review again</button><button id="batch-merge-cancel" type="button" class="secondary">Cancel</button></div><p id="batch-merge-status" role="status"></p>`;
    const choices=()=>{
      for(const select of target.querySelectorAll('[data-batch-field]')){const [i,field]=select.dataset.batchField.split(':');reviewed[Number(i)].choices[field]=Number(select.value);}
      return reviewed;
    };
    for(const select of target.querySelectorAll('[data-batch-field]'))select.onchange=()=>openCustomerBatchMerge(choices(),select.dataset.batchField);
    for(const select of target.querySelectorAll('[data-batch-primary]'))select.onchange=()=>{
      const next=choices(),group=next[Number(select.dataset.batchPrimary)],ids=[group.primary_id,...group.duplicate_ids];
      group.primary_id=Number(select.value);group.duplicate_ids=ids.filter(id=>id!==group.primary_id);group.choices={};
      return openCustomerBatchMerge(next);
    };
    $('#batch-merge-refresh').onclick=()=>openCustomerBatchMerge(choices());
    $('#batch-merge-cancel').onclick=()=>{++duplicateReviewRevision;target.hidden=true;target.replaceChildren();};
    const button=$('#batch-merge-confirm'),status=$('#batch-merge-status');
    let pending,saving=false;
    button.onclick=async()=>{
      if(saving || review.blocked)return;
      if(!pending){
        if(!confirm(`Confirm ${review.merge_count} merges across ${review.groups.length} separate account groups? The displayed balances and all original history will be preserved.`))return;
        pending={groups:reviewed,digest:review.digest,confirmed:true,request_key:uniquePaymentKey()};
      }
      saving=true;for(const control of target.querySelectorAll('button,select'))control.disabled=true;
      status.textContent='Merging selected accounts…';
      try {
        const result=await jpost('/api/admin/customer-duplicates/batch-merge',pending);
        if(!target.isConnected)return;
        toast(`${result.merge_count} duplicate accounts merged`);await renderCustomerDuplicates();
      } catch(error){
        if(!target.isConnected)return;
        status.textContent=error.message;$('#batch-merge-refresh').disabled=false;$('#batch-merge-cancel').disabled=false;
        if(error instanceof TypeError){button.disabled=false;button.textContent='Retry same merges';}
      } finally {saving=false;}
    };
    if(focusField)target.querySelector(`[data-batch-field="${focusField}"]`)?.focus();
    else {target.querySelector('h2').focus();target.scrollIntoView({block:'start',behavior:'smooth'});}
  } catch(error){if(target.isConnected && revision===duplicateReviewRevision)target.textContent=error.message;}
}
