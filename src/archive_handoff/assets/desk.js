"use strict";
// All paths and report strings are inserted as text, never parsed as markup.
const $ = (id) => document.getElementById(id);
const token = document.querySelector('meta[name="desk-token"]').content;
const labels = {missing:"Missing",changed:"Changed",extra:"Extra",matched:"Matched"};
let latest = null, held = false, clock = null, lastLedger = "", lastHistory = "", announced = "";
function el(tag, className, text) {
  const n = document.createElement(tag);
  if (className) n.className = className;
  if (text !== undefined) n.textContent = text;
  return n;
}
function badge(n, text, tone = "") { n.textContent = text; n.dataset.tone = tone; }
function url(id, kind) { return "/download/" + encodeURIComponent(id) + "/" + kind; }
function getLink(id, kind, label) {
  const a = el("a", "", label); a.href = url(id, kind); a.download = ""; return a;
}
function formatBytes(n) {
  n = Number(n || 0); let i = 0; const units = ["B","KiB","MiB","GiB","TiB"];
  while (n >= 1024 && i < units.length - 1) { n /= 1024; i++; }
  return (i ? n.toLocaleString(undefined,{maximumFractionDigits:1}) : n.toLocaleString()) + " " + units[i];
}
function detail(label, item) {
  const p = el("div"); p.append(el("b","",label + ": "));
  if (!item) p.append("Not present");
  else { p.append(formatBytes(item.size) + " / "); p.append(el("code","",item.sha256)); }
  return p;
}
function findings(report) {
  const filter = $("filter").value, stamp = (report ? report.digest : "-") + filter;
  if (stamp === lastLedger) return; lastLedger = stamp;
  const rows = $("rows"); rows.replaceChildren(); $("rows-note").textContent = "";
  const diffs = report ? report.differences.filter(d => filter === "all" || d.status === filter) : [];
  if (!diffs.length) {
    let msg = !report ? "The path ledger appears after a receiver check." :
      (report.differences.length === 0 ? "Every indexed path matches the sender." : "No paths with this status in the displayed findings.");
    rows.append(el("div","empty",msg));
  }
  for (const d of diffs) {
    const entry = el("details","finding"), summary = el("summary");
    summary.append(el("span","status " + d.status, labels[d.status] || d.status), el("span","path",d.path));
    const body = el("div","detail"); body.append(detail("Sender",d.expected),detail("Receiver",d.actual));
    entry.append(summary,body); rows.append(entry);
  }
  if (report && report.counts.missing + report.counts.changed + report.counts.extra > report.differences.length)
    $("rows-note").textContent = "Showing the first " + report.differences.length + " differences before filtering. The receipt contains every finding.";
}
function paint(s) {
  latest = s; let problem = [];
  for (const key of ["sender","receiver"]) {
    const x = s[key], active = x.id && x.id === s.active;
    $(key+"-name").textContent = x.name;
    const st = x.state;
    const tag = active ? (s.pause_requested ? "Pausing" : "Scanning") :
      ({idle:key==="sender"?"Not indexed":"Not checked", ready:"Ready", preparing:"Unfinished",
        paused:"Paused", running:"Interrupted", complete:"Complete",blocked:"Blocked",unavailable:"Unavailable"})[st] || st;
    badge($(key+"-badge"),tag,active||st==="paused"?"busy":(st==="complete"?"good":((st==="blocked"||st==="unavailable")?"bad":"")));
    const idle = key==="sender"?"Read the source volume and seal a portable manifest.":"Compare the receiver with the sealed sender index.";
    $(key+"-stat").textContent = st==="idle" ? idle : (x.completed||0).toLocaleString()+" of "+(x.total||0).toLocaleString()+" files indexed / "+formatBytes(x.bytes_done)+" read";
    const b=$(key+"-button"); b.disabled=Boolean(held||s.active||(key==="receiver"&&!s.sender.manifest));
    b.textContent = active ? "Reading files…" : (st==="idle" ? (key==="sender"?"Index sender":"Verify receiver") :
      (st==="complete"||st==="blocked"||st==="unavailable" ? (key==="sender"?"Start new index":"Verify again") : "Resume "+key));
    for (const issue of x.issue_list || []) problem.push(key+" / "+issue.path+": "+issue.message);
  }
  const issues=$("issues"); issues.hidden=!problem.length;
  issues.textContent=problem.length ? "Scan blocked. Correct the input outside this desk, then start a new attempt. "+problem.join(" | ") : "";
  const a=$("sender-download"); a.hidden=!s.sender.manifest;
  if (s.sender.manifest) { a.href=url(s.sender.id,"manifest"); a.download=""; } else a.removeAttribute("href");
  $("progress").hidden=!s.active;
  $("progress-text").textContent=s.pause_requested ? "Pause requested. Committing the current file before stopping." : "Reading the volume. Completed files are checkpointed.";
  $("pause").disabled=Boolean(held||s.pause_requested); const continuing=s.receiver.id&&!["complete","unavailable","blocked"].includes(s.receiver.state);
  if(continuing && s.receiver.policy) $("policy").value=s.receiver.policy;
  $("policy").disabled=Boolean(held||s.active||continuing);
  const report=s.receipt, verdict=$("verdict");
  if(report) {
    badge(verdict, report.verdict==="accepted"?"Accepted":"Not accepted",report.verdict==="accepted"?"good":"bad");
    $("ledger-note").textContent = report.verdict==="accepted"
      ? (report.policy==="allow-extra"?"All sender paths match; extra receiver files are permitted.":"The receiver matches the sender under exact-match policy.")
      : "Review the differences before accepting this transfer.";
  } else { badge(verdict,"No receipt"); $("ledger-note").textContent="Verify the receiver to see which paths differ."; }
  for(const k of Object.keys(labels)) $(k+"-count").textContent=report?report.counts[k].toLocaleString():"–";
  findings(report);
  $("sender-pin").textContent=s.sender.digest||"Available after indexing.";
  const stamp=JSON.stringify([s.receiver.id,Boolean(report),s.history]);
  if(stamp!==lastHistory){
    lastHistory=stamp;
    const links=$("evidence-links");links.replaceChildren();
    if(report) links.append(getLink(s.receiver.id,"receipt","Download receipt"),getLink(s.receiver.id,"manifest","Receiver manifest"));
    const h=$("history");h.replaceChildren();
    if(!s.history.length) h.append(el("span","note","No receipts in this workspace."));
    for(const r of s.history){
      const item=el("div","hist-item"), info=el("div"), a=getLink(r.id,"receipt",r.name);
      const t=new Date(r.at); const when=Number.isNaN(t.getTime())?r.at:t.toLocaleString(undefined,{month:"short",day:"numeric",hour:"2-digit",minute:"2-digit"});
      info.append(a,el("small","",when)); const evidence=el("small",""); evidence.append(getLink(r.sender_id,"manifest","Sender")," / ",getLink(r.id,"manifest","Receiver"));info.append(evidence); const verdict=el("span","badge");
      badge(verdict,r.verdict==="accepted"?"Accepted":"Not accepted",r.verdict==="accepted"?"good":"bad");
      item.append(info,verdict);h.append(item);
    }
  }
  const msg = [s.sender.state,s.receiver.state,report&&report.verdict,s.active].join("/");
  if(msg!==announced){announced=msg;$("announce").textContent="Sender "+s.sender.state+". Receiver "+s.receiver.state+"."+(report?" Receipt "+report.verdict+".":"");}
  if(s.error) showError(s.error);
}
function showError(text) { $("error").textContent=text; $("error").hidden=!text; }
async function refresh() {
  clearTimeout(clock);
  try {
    const r=await fetch("/api/state",{cache:"no-store"}),data=await r.json();
    if(!r.ok) throw Error(data.error||"The workspace could not be read.");
    paint(data);
  } catch(e){showError("Desk unavailable: "+e.message);}
  clock=setTimeout(refresh,latest&&latest.active?450:2600);
}
async function act(action){
  if(held)return; held=true;showError("");
  if(latest)paint(latest);
  try{
    const r=await fetch("/api/action",{method:"POST",headers:{"Content-Type":"application/json","X-Desk-Token":token},
      body:JSON.stringify({action:action,policy:$("policy").value})});
    if(!r.ok){const txt=await r.text();let reason=txt;try{reason=JSON.parse(txt).error||txt;}catch{}throw Error(reason);}
  }catch(e){showError(e.message);}finally{held=false;await refresh();}
}
$("sender-button").addEventListener("click",()=>act("sender"));
$("receiver-button").addEventListener("click",()=>act("receiver"));
$("pause").addEventListener("click",()=>act("pause"));
$("filter").addEventListener("change",()=>latest&&findings(latest.receipt));
refresh();

