/* A shared, local touch keyboard for the register and its same-origin workflows. */
(() => {
  "use strict";
  const docs = new WeakSet();
  let target = null, panel = null, rows = null, caption = null, numberPreview = null;
  let visible = false, shifted = false, numeric = false, symbols = false, buffer = "", writing = false;
  let start = 0, end = 0, delegate = null;
  const editable = element => element && !element.disabled && !element.readOnly && !element.matches?.(":disabled") &&
    (element.tagName === "TEXTAREA" || (element.tagName === "INPUT" && ["text","search","email","tel","url","password","number"].includes(element.type)));
  function label(input) {
    return input.getAttribute("aria-label") || input.labels?.[0]?.textContent?.trim().slice(0,70) || input.placeholder || "Text entry";
  }
  function rememberSelection() {
    if (!target || writing) return;
    try {
      if (typeof target.selectionStart === "number") {start = target.selectionStart;end = target.selectionEnd;}
      else start = end = target.value.length;
    } catch { start = end = target.value.length; }
  }
  function commit() {
    if (target?.isConnected && !target.disabled) target.dispatchEvent(new Event("change",{bubbles:true}));
  }
  function size() {
    if (!visible || !panel) return;
    document.documentElement.style.setProperty("--pos-keyboard-height", Math.ceil(panel.getBoundingClientRect().height)+"px");
  }
  function close() {
    if (delegate) return delegate.close();
    if (!visible) return;
    commit();visible = false;
    if (typeof panel.hidePopover === "function" && panel.matches(":popover-open")) panel.hidePopover();
    panel.hidden = true;
    document.documentElement.style.setProperty("--pos-keyboard-height","0px");
    document.body.classList.remove("register-keyboard-open");
    delete document.body.dataset.keyboardZone;
    document.getElementById("show-keyboard")?.setAttribute("aria-expanded","false");
  }
  function updateCaption() {
    caption.textContent = label(target);
    numberPreview.hidden = !numeric;
    numberPreview.textContent = numeric ? buffer : "";
  }
  function setValue(text, caret) {
    if (!editable(target)) {close();return;}
    writing = true;
    target.value = text;
    try {target.setSelectionRange(caret,caret);} catch {}
    start = end = caret;
    target.dispatchEvent(new Event("input",{bubbles:true}));
    // Many existing POS fields reprice on change; a virtual key must do the same.
    target.dispatchEvent(new Event("change",{bubbles:true}));
    writing = false;
  }
  function press(key) {
    if (delegate) return delegate.press(key);
    if (key === "Hide" || key === "Done") {close();return;}
    if (!editable(target) || !target.isConnected) {close();return;}
    if (key === "Shift") {shifted=!shifted;drawKeys();return;}
    if (key === "123" || key === "ABC") {if(target.type === "number") numeric=!numeric;else {numeric=false;symbols=key === "123";}buffer=target.value;drawKeys();updateCaption();return;}
    if (key === "Next") {
      commit();
      const scope=target.closest("form,dialog") || target.ownerDocument.body;
      const fields=[...scope.querySelectorAll("input,textarea")].filter(el=>editable(el) && el.getClientRects().length);
      const next=fields[(fields.indexOf(target)+1)%fields.length];
      if (next) {next.focus();open(next);} return;
    }
    if (key === "Enter") {
      if (target.tagName === "TEXTAREA") key="\n";
      else {
        const input=target;close();
        if (["register-sku","catalog-search"].includes(input.id)) input.form?.requestSubmit();
        return;
      }
    }
    if (key === "Space") key=" ";
    if (target.type === "number") {
      let next=buffer;
      if(key==="Backspace") next=next.slice(0,-1);
      else if(key==="Clear") next="";
      else if(/^[0-9.]$/.test(key) && !(key==="." && next.includes("."))) next+=key;
      else return;
      buffer=next;
      // Native number inputs cannot hold an unfinished decimal. Keep that typing
      // buffer in the keypad and expose only its valid numeric value to the form.
      const value=next==="."?"":next.endsWith(".")?next.slice(0,-1):next;
      setValue(value,value.length);updateCaption();return;
    }
    rememberSelection();
    const text=target.value;
    let from=start,to=end,addition=key;
    if(key==="Clear"){from=0;to=text.length;addition="";}
    else if(key==="Backspace"){if(from===to && from>0)from--;addition="";}
    else if(key.length>2 && key!=="\n")return;
    if(shifted && addition.length===1)addition=addition.toUpperCase();
    let next=text.slice(0,from)+addition+text.slice(to);
    if(target.maxLength>=0 && next.length>target.maxLength)return;
    setValue(next,from+addition.length);
  }
  function drawKeys() {
    rows.replaceChildren();
    const layout=numeric ? [["7","8","9","Backspace"],["4","5","6","Clear"],["1","2","3","Next"],["ABC","0",".","Done"]] :
      symbols ? [[..."1234567890"],["-","/",";",":","(",")","$","&","@","Backspace"],[".",",","?","!","'",'"',"_","+","#","Clear"],["ABC","Space","Next","Enter"]] :
      [[..."qwertyuiop"],[..."asdfghjkl","Backspace"],["Shift",..."zxcvbnm","Clear"],["123","@","-",".","Space","Next","Enter"]];
    for(const letters of layout){
      const row=document.createElement("div");row.className="pos-key-row";
      for(const key of letters){const button=document.createElement("button");button.type="button";
        button.textContent=key === "Backspace" ? "⌫" : key.length===1 && shifted?key.toUpperCase():key;
        button.dataset.key=key;button.setAttribute("aria-label",key==="Backspace"?"Delete previous character":key);
        if(key==="Space")button.className="pos-key-space";
        if(key==="Shift")button.setAttribute("aria-pressed",String(shifted));
        button.addEventListener("pointerdown",event=>event.preventDefault());
        button.onclick=()=>press(key);row.append(button);
      }rows.append(row);
    }
  }
  function create() {
    if(panel)return;
    panel=document.createElement("section");panel.className="pos-touch-keyboard";panel.id="pos-touch-keyboard";
    panel.setAttribute("popover","manual");panel.setAttribute("role","region");panel.setAttribute("aria-label","On-screen keyboard");panel.hidden=true;
    const bar=document.createElement("div");bar.className="pos-keyboard-bar";
    caption=document.createElement("strong");numberPreview=document.createElement("output");numberPreview.setAttribute("aria-label","Number being entered");
    const hide=document.createElement("button");hide.type="button";hide.textContent="Hide keyboard";
    hide.addEventListener("pointerdown",event=>event.preventDefault());hide.onclick=close;
    bar.append(caption,numberPreview,hide);rows=document.createElement("div");rows.className="pos-keyboard-rows";
    panel.append(bar,rows);document.body.append(panel);
    if(typeof ResizeObserver!=="undefined")new ResizeObserver(size).observe(panel);
    window.addEventListener("resize",size);
  }
  function open(input) {
    if(delegate)return delegate.open(input);
    if(!editable(input))return;
    if(target!==input)commit();
    const changed=target!==input;target=input;
    numeric=input.type==="number" || input.type==="tel" || ["numeric","decimal"].includes(input.dataset.originalInputmode || input.inputMode);
    if(changed){buffer=input.value;shifted=false;symbols=false;}
    input.inputMode="none";rememberSelection();create();updateCaption();drawKeys();
    // A popover outside a modal dialog remains inert. Keep the keyboard in
    // the active modal so its keys and dismiss button can receive input.
    const host=(input.ownerDocument===document?input.closest("dialog[open]"):null) || [...document.querySelectorAll("dialog[open]")].at(-1) || document.body;
    if(panel.parentElement!==host){
      if(typeof panel.hidePopover==="function" && panel.matches(":popover-open"))panel.hidePopover();
      host.append(panel);
    }
    panel.hidden=false;
    if(typeof panel.showPopover==="function"){
      if(!panel.matches(":popover-open"))panel.showPopover();
    }
    visible=true;document.body.classList.add("register-keyboard-open");
    const zone=input.ownerDocument!==document?"workflow":input.closest(".contact-grid")?"contacts":input.closest(".fulfillment-panel")?"fulfillment":input.closest(".receipt")?"receipt":"manual";
    document.body.dataset.keyboardZone=zone;
    document.getElementById("show-keyboard")?.setAttribute("aria-expanded","true");
    size();
    requestAnimationFrame(()=>{if(input.isConnected && visible)input.scrollIntoView({block:"nearest",inline:"nearest"});});
  }
  function enable(doc=document, {within=null}={}) {
    // An embedded wire-out or payment page shares the register's single keyboard.
    try {if(window.parent!==window && doc.body.classList.contains("register-workflow") && window.parent.POSTouchKeyboard){delegate=window.parent.POSTouchKeyboard;delegate.enable(doc);return;}}catch{}
    if(docs.has(doc))return;docs.add(doc);
    doc.addEventListener("pointerdown",event=>{
      const input=event.target.closest?.("input,textarea");
      if(!editable(input) || within && !input.closest(within))return;
      if(!input.dataset.originalInputmode)input.dataset.originalInputmode=input.inputMode || (input.type==="number"?"decimal":"text");
      input.inputMode="none";
      // Let the browser place the caret at the tapped position first.
      setTimeout(()=>{if(input.isConnected && !input.disabled)open(input);},0);
    },true);
    doc.addEventListener("focusin",event=>{if(visible && editable(event.target) && (!within || event.target.closest(within)))open(event.target);});
    doc.addEventListener("selectionchange",()=>{if(doc.activeElement===target)rememberSelection();});
    doc.addEventListener("input",event=>{if(event.target===target && !writing){buffer=target.value;rememberSelection();if(visible)updateCaption();}});
    doc.addEventListener("keydown",event=>{if(event.key==="Escape" && visible){event.preventDefault();event.stopPropagation();close();}},true);
    doc.addEventListener("close",()=>{if(visible)close();},true);
  }
  window.POSTouchKeyboard={enable,open,close,press,toggle(){if(delegate)return delegate.toggle();if(visible)close();else{const doc=document;const input=editable(doc.activeElement)?doc.activeElement:editable(target) && target.isConnected?target:doc.getElementById("manual-name");if(input){input.focus();open(input);}}}};
  if(document.body.classList.contains("retail-register"))enable();
})();
