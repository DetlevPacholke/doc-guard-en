"use strict";
const $ = s => document.querySelector(s);
const headers = { "X-Token": $("meta[name=token]").content };
const drop = $("#drop"), msg = $("#msg"), body = $("#list tbody");
let timer = null;

function fail(text) { msg.textContent = text; msg.hidden = !text; }

async function call(url, opt = {}) {
  let r;
  try { r = await fetch(url, { ...opt, headers }); }
  catch { throw new Error("doc-guard does not respond. Is the program still running?"); }
  if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail || "Error " + r.status);
  return r.json();
}

async function send(files) {
  const errors = [], ok = [...files].filter(f => /\.(pdf|docx|jpe?g|png|webp|tiff?|gif|bmp)$/i.test(f.name) && !f.name.startsWith("~$"));
  const skipped = files.length - ok.length;
  if (skipped) errors.push(skipped + " file(s) skipped: only PDF, DOCX and images (JPG, PNG, WEBP, TIFF, GIF, BMP) are scanned.");
  fail(errors.join(" "));
  for (const f of ok) {
    const form = new FormData();
    form.append("file", f, f.name);
    try { await call("/api/jobs", { method: "POST", body: form }); }
    catch (e) { errors.push(f.name + ": " + e.message); fail(errors.join(" ")); }
    refresh();
  }
}

function cell(tr, ...nodes) { const td = tr.insertCell(); td.append(...nodes); return td; }

function link(text, href) {
  const a = document.createElement("a");
  a.textContent = text; a.href = href; a.target = "_blank"; a.rel = "noopener";
  return a;
}

async function refresh() {
  clearTimeout(timer);
  let jobs;
  try { jobs = await call("/api/jobs"); } catch (e) { fail(e.message); return; }
  body.replaceChildren();
  for (const j of jobs) {
    const tr = body.insertRow(), done = j.state === "done", busy = j.state === "waiting" || j.state === "running";
    cell(tr, j.name);
    const b = document.createElement("span");
    b.className = "b " + (j.status || "");
    b.textContent = j.state === "waiting" ? "Waiting" : j.state === "running" ? "Scanning …" : j.label;
    cell(tr, b);
    cell(tr, done ? String(j.count) : j.error || "");
    const act = cell(tr);
    if (done) act.append(link("Open report", "/report/" + j.id), " · ", link("JSON", "/report/" + j.id + "/json"));
    if (!busy) {
      const d = document.createElement("button");
      d.type = "button"; d.className = "plain"; d.textContent = "Delete";
      d.setAttribute("aria-label", "Delete report for " + j.name);
      d.onclick = async () => {
        if (!confirm("Permanently delete the report for “" + j.name + "”?")) return;
        try { await call("/api/jobs/" + j.id, { method: "DELETE" }); } catch (e) { fail(e.message); }
        refresh();
      };
      act.append(d);
    }
  }
  $("#list").hidden = !jobs.length; $("#empty").hidden = !!jobs.length;
  if (jobs.some(j => j.state === "waiting" || j.state === "running")) timer = setTimeout(refresh, 700);
}

for (const [btn, inp] of [["#pick", "#files"], ["#pickdir", "#dir"]]) {
  $(btn).onclick = () => $(inp).click();
  $(inp).onchange = e => { send([...e.target.files]); e.target.value = ""; };
}
addEventListener("dragover", e => { e.preventDefault(); drop.classList.add("over"); });
addEventListener("dragleave", e => { if (!e.relatedTarget) drop.classList.remove("over"); });
addEventListener("drop", e => { e.preventDefault(); drop.classList.remove("over"); send([...e.dataTransfer.files]); });
refresh();
