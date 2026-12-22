"use strict";

// Maps URLs allow three intermediate stops on mobile browsers and nine elsewhere.
// Dispatch previews chain sections. Driver links let Maps locate the phone on every tap.
function routeMapLinks(start, stops, limit, fromCurrentLocation = false) {
  const links = [];
  for (let first=0; first<stops.length;) {
    let origin = fromCurrentLocation ? null : (first ? stops[first-1] : start);
    let end = Math.min(first+limit, stops.length), href, currentLocation=fromCurrentLocation;
    while (end>first) {
      const params = new URLSearchParams({api:"1", travelmode:"driving"});
      if (origin) params.set("origin", origin);
      if (end-first>1) params.set("waypoints", stops.slice(first,end-1).join("|"));
      params.set("destination", stops[end-1]);
      href = "https://www.google.com/maps/dir/?"+params;
      if (href.length<=2048) break;
      // Two unusually long addresses may not fit together. Navigate from
      // the device at the previous stop rather than dropping a destination.
      if (end===first+1 && origin) {
        origin=null;
        currentLocation=true;
        continue;
      }
      end--;
    }
    if (end===first) throw Error("An address is too long for Google Maps. Check stop "+(first+1)+".");
    links.push({href, first:first+1, last:end, currentLocation});
    first = end;
  }
  return links;
}

async function openRouteMap(load, name, {fromCurrentLocation = false} = {}) {
  // Reserve a tab during the click, before the road lookup. Keep usable links
  // in the POS if popups are blocked or the driver needs the next section.
  const tab = window.open("about:blank","_blank");
  try {
    if (tab) {
      tab.opener = null;
      tab.document.body.textContent = "Planning your route…";
    }
    const plan = await load();
    const mobile = navigator.userAgentData?.mobile || /Android|iPhone|iPad|iPod/i.test(navigator.userAgent)
      || (navigator.platform==="MacIntel" && navigator.maxTouchPoints>1);
    const dialog = document.createElement("dialog");
    dialog.dataset.routeMap="";
    const add = (parent,tag,text) => {
      const el=document.createElement(tag);
      el.textContent=text;
      parent.append(el);
      return el;
    };
    add(dialog,"h2",name+" · Google Maps");
    add(dialog,"p",plan.note+" The saved list stays unchanged.");
    const directions = (parent, stops) => {
      const linksFor = limit => routeMapLinks(plan.origin, stops, limit, fromCurrentLocation);
      const links=linksFor(mobile?4:10);
      const link=(label,href)=>{
        const a=add(add(parent,"p",""),"a",label);
        a.href=href;
        a.target="_blank";
        a.rel="noopener noreferrer";
      };
      if (links.length>1) {
        add(parent,"p",fromCurrentLocation
          ? "Open each section in order. Google Maps uses your current location for each section."
          : "Open each section in order. Each starts where the previous section ends.");
        if (mobile) {
          const app=linksFor(10);
          if (app.length===1) link("All stops in the Google Maps app",app[0].href);
        }
      }
      for (const [i,part] of links.entries()) {
        const label=links.length===1 ? "Open route in Google Maps" :
          "Section "+(i+1)+" · "+(part.first===part.last?"Stop "+part.first:"Stops "+part.first+"–"+part.last);
        link(label+(part.currentLocation?" · from current location":""),part.href);
      }
      const list=add(parent,"ol","");
      for (const address of stops) add(list,"li",address);
      return links[0].href;
    };
    const first=directions(dialog,plan.stops);
    if (plan.saved.some((address,i)=>address!==plan.stops[i])) {
      const details=add(dialog,"details","");
      add(details,"summary","Map in saved list order instead");
      directions(details,plan.saved);
    }
    const close=add(dialog,"button","Close");
    close.type="button";
    close.onclick=()=>dialog.close();
    dialog.onclose=()=>dialog.remove();
    document.body.append(dialog);
    dialog.showModal();
    if (tab && !tab.closed) tab.location.replace(first);
  } catch (error) {
    if (tab && !tab.closed) tab.close();
    throw error;
  }
}
