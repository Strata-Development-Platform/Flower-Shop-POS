/* Shared catalog in Settings and staff-only recipe editor for proposal items. */
window.ProposalComponents = (() => {
  const endpoint = "/api/proposal-components";
  const format = "flowershop-proposal-components-v1";
  const dollar = cents => "$" + (cents / 100).toFixed(2);
  const field = (label, key, value, max=999999, min=0) =>
    `<label>${label}<input type="number" data-field="${key}" min="${min}" max="${max}" step="0.01" required value="${esc(value)}"></label>`;
  const rateFields = rates => `<div class="pc-rates">
    ${field("Floral ×","floral",rates.floral,100)}${field("Supply ×","supply",rates.supply,100)}
    ${field("Labor %","labor",rates.labor,1000)}</div>`;
  const rateValues = root => Object.fromEntries(["floral","supply","labor"].map(k=>[k,root.querySelector(`[data-field="${k}"]`).value]));
  const title = v => v.label.trim() || "(unlabeled)";
  function modal(heading) {
    const d = document.createElement("dialog");
    d.className = "pc-dialog";
    d.setAttribute("aria-label",heading);
    d.innerHTML = `<div class="pc-top"><h2>${esc(heading)}</h2><button type="button" class="secondary">Close</button></div><div class="pc-body"></div>`;
    d.querySelector("button").onclick = ()=>d.close();
    d.onclose = ()=>d.remove();
    document.body.append(d);
    d.showModal();
    return d;
  }
  function filterBar(hint) {
    return `<div class="pc-filter"><input type="search" placeholder="${hint}" aria-label="${hint}">
      <select aria-label="Component type"><option value="">All types</option><option>Floral</option><option>Supply</option></select></div>
      <div class="sub pc-found" role="status"></div><div class="pc-list"></div>`;
  }
  function bindFilter(root, entries, render, select) {
    const q = root.querySelector('input[type="search"]'), kind = root.querySelector("select");
    const list = root.querySelector(".pc-list"), found = root.querySelector(".pc-found");
    function refresh() {
      const words = q.value.toLowerCase().trim().split(/\s+/);
      const matches = entries.filter(row=>(!kind.value || row.type===kind.value) && words.every(w=>row.search.includes(w)));
      found.textContent = matches.length ? `${matches.length} results` : "No matches";
      let shown=0;
      function next() {
        list.querySelector(".pc-more")?.remove();
        const end = Math.min(matches.length,shown+50);
        for(;shown<end;shown++) {
          const row=matches[shown], button=document.createElement("button");
          button.type="button"; button.className="secondary pc-result";
          button.innerHTML=render(row);
          button.onclick=()=>select(row,button);
          list.append(button);
        }
        if(shown<matches.length) {
          const more=document.createElement("button");
          more.type="button"; more.className="pc-more"; more.textContent="Show more";
          more.onclick=next; list.append(more);
        }
      }
      list.replaceChildren(); list.scrollTop=0; next();
    }
    q.oninput=kind.onchange=refresh;
    q.onkeydown=e=>{if(e.key==="Enter"){e.preventDefault();list.querySelector(".pc-result")?.click();}};
    refresh();
  }
  function editComponent(record, save, kind) {
    const d=modal(record ? "Manage component" : "Add component");
    const root=d.querySelector(".pc-body");
    const c=record || {name:"",type:kind || "Floral",cost_for_all:"0.00",variations:[{label:"Standard",description:"",cost:"0.00"}]};
    root.innerHTML=`<form><div class="pc-basic"><label>Name<input required maxlength="240" name="component" value="${esc(c.name)}"></label>
      <label>Type<select name="kind"><option>Floral</option><option>Supply</option></select></label></div>
      <div class="pc-actions">${field("Cost for all ($)","all",c.cost_for_all)}
        <button type="button" class="secondary pc-apply">Apply to all varieties</button></div>
      <div class="pc-variants"></div>
      <button class="secondary pc-new" type="button">+ Add variety</button>
      <p role="alert" class="err"></p><div class="pc-actions"><button>Save component</button>
        ${record?'<button type="button" class="secondary pc-delete">Remove component</button>':""}</div></form>`;
    const f=root.querySelector("form"), variants=f.querySelector(".pc-variants");
    f.elements.kind.value=c.type;
    function append(v) {
      const el=document.createElement("div");
      el.className="pc-variant";
      el.innerHTML=`<label>Label<input maxlength="240" value="${esc(v.label)}"></label>
        <label>Description<textarea maxlength="4000" rows="1">${esc(v.description)}</textarea></label>
        ${field("Cost ($)","cost",v.cost)}<button type="button" class="secondary">Remove</button>`;
      el.querySelector("button").onclick=()=>{
        if(variants.childElementCount>1) el.remove();
        else f.querySelector(".err").textContent="Keep at least one variety.";
      };
      variants.append(el);
      return el;
    }
    c.variations.forEach(append);
    f.querySelector(".pc-new").onclick=()=>append({label:"",description:"",cost:"0.00"}).querySelector("input").focus();
    f.querySelector(".pc-apply").onclick=()=>{
      const all=f.querySelector('[data-field="all"]');
      if(all.reportValidity() && confirm("Replace every variety cost for this component?"))
        variants.querySelectorAll('[data-field="cost"]').forEach(el=>el.value=all.value);
    };
    let busy=false;
    async function submit(body) {
      if(busy)return;
      busy=true;
      try {await save(body);d.close();}
      catch(e){f.querySelector(".err").textContent=e.message;}
      finally {busy=false;}
    }
    f.onsubmit=e=>{
      e.preventDefault();
      const variations=[...variants.children].map(el=>({
        label:el.querySelector("input").value,description:el.querySelector("textarea").value,
        cost:el.querySelector('[data-field="cost"]').value
      }));
      submit({action:record?"edit":"add",id:c.id,component:{name:f.elements.component.value,type:f.elements.kind.value,
        cost_for_all:f.querySelector('[data-field="all"]').value,variations}});
    };
    if(record) f.querySelector(".pc-delete").onclick=()=>{
      if(confirm(`Remove “${c.name}” from the shared ${c.type} list? Existing recipes keep their saved details.`)) submit({action:"remove",id:c.id});
    };
  }
  async function manage({type="",onChange}={}) {
    const d=modal("Flowers/Supplies");
    const root=d.querySelector(".pc-body");
    async function load() {
      const data=await jget(endpoint);
      const query=root.querySelector('input[type="search"]')?.value || "";
      const category=root.querySelector(".pc-filter select")?.value ?? type;
      root.innerHTML=`<p class="sub">${esc(data.shop)} · ${data.components.length} components · ${data.components.reduce((n,c)=>n+c.variations.length,0)} varieties</p>
        <div class="pc-actions"><button class="pc-add">+ Add component</button></div>
        <p class="pc-message" role="status">Changes here update the shared catalog. Saved recipes keep their details.</p>
        ${filterBar("Search names, varieties and descriptions")}`;
      const msg=root.querySelector(".pc-message");
      const post=body=>jpost(endpoint,{...body,revision:data.revision});
      const save=async body=>{
        await post(body);
        const updated=await load();
        onChange?.(updated);
        root.querySelector(".pc-message").textContent="Catalog saved.";
      };
      const kind=root.querySelector(".pc-filter select");
      kind.value=category;
      root.querySelector('input[type="search"]').value=query;
      root.querySelector(".pc-add").onclick=()=>editComponent(null,save,kind.value);
      if(data.can_administer) bindAdmin(root,data,msg,post,save);
      const entries=data.components.map(c=>({...c,search:[c.name,...c.variations.flatMap(v=>[v.label,v.description])].join(" ").toLowerCase()}));
      bindFilter(root,entries,c=>`<span><strong>${esc(c.name)}</strong> · ${esc(c.type)}
        <small>${esc(c.variations.map(title).join(", "))}</small></span><b>Manage</b>`,c=>editComponent(c,save));
      return data;
    }
    root.textContent="Loading catalog…";
    try {await load();}catch(e){root.textContent=e.message;}
  }
  function bindAdmin(root,data,msg,post,save) {
    root.querySelector(".pc-actions").insertAdjacentHTML("beforeend",`<button class="secondary pc-import">Import Floranext list</button>
      <input hidden type="file" accept=".json,application/json"><button class="secondary pc-export">Export list</button>`);
    msg.insertAdjacentHTML("afterend",`<details><summary>Guideline pricing defaults</summary>
      <form>${rateFields(data.rates)}<p class="sub">Applies to new recipes only. Labor is a percentage of marked-up materials.</p>
      <button>Save defaults</button></form></details>`);
    root.querySelector("form").onsubmit=async e=>{
      e.preventDefault();
      try {await save({action:"rates",rates:rateValues(root)});}catch(err){msg.textContent=err.message;}
    };
    root.querySelector(".pc-export").onclick=()=>{
      const a=document.createElement("a");
      const components=data.components.map(({type,name,cost_for_all,variations})=>({type,name,cost_for_all,variations}));
      a.href=URL.createObjectURL(new Blob([JSON.stringify({format,shop:data.shop,components},null,2)],{type:"application/json"}));
      a.download="Flowers-and-Supplies.json";a.click();setTimeout(()=>URL.revokeObjectURL(a.href),1000);
    };
    const file=root.querySelector('[type="file"]');
    root.querySelector(".pc-import").onclick=()=>file.click();
    file.onchange=async()=>{
      const source=file.files[0];if(!source)return;
      file.value="";
      try {
        if(source.size>8000000)throw Error("Select a JSON file under 8 MB.");
        const pkg=JSON.parse(await source.text());
        const p=await post({action:"preview",package:pkg});
        const info=`From ${p.shop} to ${data.shop}\nAdd ${p.add} components with ${p.variations} varieties. Skip ${p.unchanged} exact matches.\n${p.overlaps.length} repeated names will stay separate. Existing entries and event prices will be preserved.`;
        msg.textContent=info;
        if(p.add && confirm(info+"\n\nImport into this shop?")) await save({action:"import",package:pkg,confirmed:true});
      }catch(e){msg.textContent=e.message;}
    };
  }

  // Calculate in cents and hundredths of a unit, rounding each displayed amount once.
  const hundredths = n=>Math.round(Number(n)*100);
  function guideline(lines,rates) {
    let floral=0,supply=0;
    const costs=lines.map(line=>{
      const cost=Math.round(hundredths(line.qty)*hundredths(line.cost)/100);
      if(line.type==="Floral")floral+=cost;else supply+=cost;
      return cost;
    });
    const flowers=Math.round(floral*hundredths(rates.floral)/100);
    const supplies=Math.round(supply*hundredths(rates.supply)/100);
    const labor=Math.round((flowers+supplies)*hundredths(rates.labor)/10000);
    return {costs,floral,supply,flowers,supplies,labor,total:flowers+supplies+labor};
  }
  function bindRecipe(form,previous,expanded) {
    const root=document.createElement("div");
    root.className="pc-recipe";
    form.querySelector('[role="alert"]').before(root);
    const lines=(previous?.lines||[]).map(x=>({...x}));
    const preset=previous?.rates||{floral:"1",supply:"1",labor:"0"};
    root.innerHTML=`<label>Design notes · staff only<textarea rows="2" maxlength="8000" class="pc-notes">${esc(previous?.notes||"")}</textarea></label>
      <details ${expanded||lines.length?"open":""}><summary>Flowers/Supplies <span class="pc-count"></span></summary>
      <div class="pc-actions"><button type="button" class="secondary pc-manage" disabled>Manage list</button></div>
      <div class="pc-picker">${filterBar("Search flowers, supplies or varieties")}</div>
      <p class="sub pc-status" role="status">Use quantities for one item. Zero costs are shown as entered.</p>
      <div class="pc-lines"></div>
      <details class="pc-breakdown"><summary>Guideline details</summary>${rateFields(preset)}
        <p class="sub">Labor applies to marked-up materials. This guide does not add a separate labor charge.</p><div class="pc-calculation"></div></details>
      <div class="pc-top"><strong class="pc-total"></strong><button type="button" class="secondary pc-use">Use guideline price</button></div></details>`;
    const $=sel=>root.querySelector(sel);
    const price=form.elements.price, notes=$(".pc-notes"), use=$(".pc-use"), box=$(".pc-lines");
    let loaded=false, initialized=false;
    const value=()=>({lines,notes:notes.value,rates:rateValues(root)});
    function refresh() {
      const g=guideline(lines,rateValues(root));
      $(".pc-count").textContent=lines.length?`(${lines.length})`:"";
      box.querySelectorAll("output").forEach((el,i)=>el.textContent=dollar(g.costs[i]));
      $(".pc-calculation").textContent=`Flowers ${dollar(g.floral)} → ${dollar(g.flowers)} · Supplies ${dollar(g.supply)} → ${dollar(g.supplies)} · Labor ${dollar(g.labor)}`;
      $(".pc-total").textContent=`Guideline price ${dollar(g.total)} each`;
      use.disabled=!lines.length || !Number.isSafeInteger(g.total) || [...root.querySelectorAll('input[type="number"]')].some(x=>!x.validity.valid);
    }
    use.onclick=()=>{price.value=(guideline(lines,rateValues(root)).total/100).toFixed(2);price.focus();};
    function draw() {
      box.innerHTML=lines.map((l,i)=>`<div class="pc-line">
        <span><strong>${esc(l.name)}</strong><small>${esc(title(l))} · ${esc(l.type)} ${esc(l.description)}</small></span>
        ${field("Qty","qty",l.qty,9999,0.01)}${field("Unit cost ($)","cost",l.cost)}
        <output></output><button type="button" class="secondary" aria-label="Remove ${esc(l.name)}">×</button></div>`).join("");
      [...box.children].forEach((row,i)=>{
        row.oninput=e=>{lines[i][e.target.dataset.field]=e.target.value;};
        row.querySelector("button").onclick=()=>{lines.splice(i,1);draw();};
      });
      refresh();
    }
    root.oninput=refresh;
    draw();
    const panel=$("details"), status=$(".pc-status");
    async function loadPicker() {
      if(loaded || !panel.open)return;
      loaded=true;
      try {
        const data=await jget(endpoint);
        if(!previous && !initialized) {
          for(const [key,amount] of Object.entries(data.rates)) {
            const input=$(`[data-field="${key}"]`);
            if(input.value===input.defaultValue)input.value=amount;
          }
        }
        initialized=true;
        populate(data);
        $(".pc-manage").disabled=false;
      } catch(e) {
        loaded=false;status.textContent=e.message+" Close and reopen Flowers/Supplies to retry.";
      }
    }
    function populate(data) {
      const entries=data.components.flatMap(c=>c.variations.map((v,i)=>({
        name:c.name,type:c.type,key:c.id+"-"+i,label:v.label,cost:v.cost,description:v.description,
        search:[c.name,v.label,v.description].join(" ").toLowerCase()
      })));
      status.textContent=entries.length ? "Use quantities for one item. Zero costs are shown as entered." :
        "Choose Manage list to add the first flower or supply.";
      bindFilter($(".pc-picker"),entries,v=>`<span><strong>${esc(v.name)}</strong> · ${esc(title(v))}
        <small>${esc(v.type)} ${esc(v.description)}</small></span><b>+ ${dollar(hundredths(v.cost))}</b>`,v=>{
        const {search,...snapshot}=v;
        const same=lines.find(x=>x.key===v.key && x.name===v.name && x.label===v.label && x.description===v.description && x.type===v.type);
        if(same)same.qty=(Number(same.qty)+1).toFixed(2);
        else lines.push({...snapshot,qty:"1"});
        draw();
        status.textContent=`Added ${v.name} · ${title(v)}. Quantities are per item.`;
      });
      refresh();
    }
    $(".pc-manage").onclick=()=>manage({
      type:$(".pc-picker select").value,
      onChange:data=>{
        populate(data);
        status.textContent="Catalog updated. Your current recipe is unchanged.";
      }
    });
    panel.ontoggle=loadPicker;
    loadPicker();
    return ()=>lines.length||notes.value.trim()?value():null;
  }
  return {manage,bindRecipe,guideline};
})();
