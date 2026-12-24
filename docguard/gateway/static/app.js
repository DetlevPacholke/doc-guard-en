"use strict";
const $ = s => document.querySelector(s);
const view = $("#view"), msg = $("#msg");
let me = {}, timer = null, tab = "open", page = 0, turn = 0, filter = {}, logText = "";
const chosen = new Set();
const ROLES = { reader: "Reader", reviewer: "Reviewer", admin: "Administrator" };
const STATES = { waiting: "Waiting", running: "Scanning …", quarantine: "Quarantine", released: "Released", rejected: "Rejected" };
const TABS = [["open", "To decide"], ["scanning", "Scanning"], ["released", "Released"], ["rejected", "Rejected"], ["all", "All"]];

function say(text) { msg.textContent = text; msg.hidden = !text; if (text) msg.scrollIntoView({ block: "nearest" }); }
const when = t => t ? new Date(t).toLocaleString("en-GB", { dateStyle: "short", timeStyle: "short" }) : "–";

function el(tag, text, props = {}) { const e = document.createElement(tag); e.textContent = text; Object.assign(e, props); return e; }
function row(body, ...cells) { const tr = body.insertRow(); for (const c of cells) tr.insertCell().append(c); return tr; }

async function call(url, method = "GET", data) {
  const opt = { method, headers: { "X-CSRF": me.csrf || "" } };
  if (data instanceof FormData) opt.body = data;
  else if (data) { opt.body = JSON.stringify(data); opt.headers["Content-Type"] = "application/json"; }
  let r;
  try { r = await fetch(url, opt); } catch { throw new Error("The gateway does not respond. Is the program still running?"); }
  const out = await r.json().catch(() => ({}));
  if (r.status === 401 && me.name) { location.reload(); }
  if (!r.ok) throw new Error(typeof out.detail === "string" ? out.detail : "Please check your input (error " + r.status + ").");
  return out;
}

// prevents double clicks and shows errors
async function act(button, fn) {
  say(""); if (button) button.disabled = true;
  try { await fn(); } catch (e) { say(e.message); } finally { if (button) button.disabled = false; }
}
function onSubmit(form, fn) {
  form.addEventListener("submit", e => { e.preventDefault(); act(form.querySelector("button"), () => fn(Object.fromEntries(new FormData(form)))); });
}
function show(id, target = view) { target.replaceChildren($("#t-" + id).content.cloneNode(true)); rights(); }
function rights() {
  const may = { admin: me.role === "admin", reviewer: me.role === "admin" || me.role === "reviewer", own: !me.portal };
  for (const [name, on] of Object.entries(may)) for (const e of document.querySelectorAll("." + name)) e.hidden = !on;
}
const split = (text, by) => text.split(by).map(x => x.trim()).filter(Boolean);
const size = n => n < 1048576 ? Math.ceil(n / 1024) + " KB" : n < 1073741824 ? (n / 1048576).toFixed(1) + " MB" : (n / 1073741824).toFixed(1) + " GB";
function button(text, cls, fn) { const b = el("button", text, { type: "button", className: cls }); b.onclick = () => act(b, fn); return b; }
function opened(n) { document.title = (n ? "(" + n + ") " : "") + "Gateway"; }

const pages = {
  setup() { show("setup"); onSubmit(view.querySelector("form"), async d => { await call("api/setup", "POST", d); await start(); }); },
  login() { show("login"); onSubmit(view.querySelector("form"), async d => { await call("api/login", "POST", d); await start(); }); },
  password() { show("password"); onSubmit(view.querySelector("form"), async d => { await call("api/password", "POST", d); location.hash = ""; location.reload(); }); },

  async overview() {
    const mine = turn, d = await call("api/overview");
    if (mine !== turn) return;
    show("overview");
    const z = d.states, open = z.quarantine || 0;
    opened(open);
    for (const [name, value, note, view] of [["To decide", open, d.oldest ? "oldest from " + when(d.oldest) : "nothing open", "open"], ["Scanning", (z.waiting || 0) + (z.running || 0), "", "scanning"],
      ["Released", z.released || 0, "", "released"], ["Rejected", z.rejected || 0, "", "rejected"]]) {
      const a = el("a", "", { href: "#documents", className: "kpi" });
      a.append(el("span", name), el("strong", value.toLocaleString("en-GB")), el("span", note, { className: "mut" }));
      a.onclick = () => { tab = view; page = 0; filter = {}; };
      $("#kpis").append(a);
    }
    chart(d.days);
    const top = Math.max(1, ...d.marks.map(m => m.count));
    for (const m of d.marks) {
      const line = el("div", "", { className: "mark" }), bar = el("i", "");
      bar.style.width = m.count / top * 100 + "%";
      const track = el("div", "", { className: "track" }); track.append(bar);
      line.append(el("span", m.name), el("span", m.count), track);
      $("#marks").append(line);
    }
    if (!d.marks.length) $("#marks").append(el("p", "No findings.", { className: "mut" }));
    for (const x of d.areas) row($("#areas"), x.area, x.count, x.open);
  },

  async documents() {
    show("documents");
    chosen.clear();
    for (const [id, text] of TABS) {
      const b = el("button", text, { type: "button", className: "plain small" });
      b.dataset.tab = id; b.dataset.text = text;
      b.onclick = () => { tab = id; page = 0; chosen.clear(); list(); };
      $("#tabs").append(b);
    }
    // Users restricted to areas pick from a list. Everyone else may type new areas.
    const area = el(me.restricted ? "select" : "input", "", { id: "area" });
    if (me.restricted) for (const a of me.areas) area.append(new Option(a));
    else { area.value = "General"; area.maxLength = 60; area.setAttribute("list", "arealist"); const l = el("datalist", "", { id: "arealist" }); for (const a of me.areas) l.append(new Option(a)); $("#areabox").append(l); }
    $("#areabox").prepend(area);
    $("#files").accept = me.types.join(",");
    $("#limits").textContent = "Allowed: " + me.types.map(t => t.slice(1).toUpperCase()).join(", ") + " up to " + me.maxMb + " MB.";
    $("#pick").onclick = () => $("#files").click();
    $("#files").onchange = e => { send([...e.target.files]); e.target.value = ""; };
    const f = $("#filter");
    for (const a of me.areas) f.area.append(new Option(a));
    for (const [k, v] of Object.entries(filter)) f[k].value = v;
    onSubmit(f, async x => { filter = x; page = 0; chosen.clear(); await list(); });
    f.onchange = e => { if (e.target.name !== "search") f.requestSubmit(); };
    $("#all").onchange = e => { for (const c of document.querySelectorAll("#list tbody input")) { c.checked = e.target.checked; c.onchange(); } };
    const many = (text, action, cls) => button(text, cls, async () => {
      if (action === "delete" && !confirm("Permanently delete " + chosen.size + " document(s) including the reports?")) return;
      const r = await call("api/bulk", "POST", { ids: [...chosen], action: action, reason: $("#bulkreason").value });
      chosen.clear(); $("#bulkreason").value = "";
      await list();
      if (r.errors.length) say(r.done + " done, " + r.errors.length + " not: " + [...new Set(r.errors.map(x => x.reason))].join(" "));
    });
    $("#bulkbuttons").append(many("Reject", "reject", "warn"), many("Scan again", "recheck", "plain"));
    if (me.role === "admin") $("#bulkbuttons").append(many("Delete", "delete", "warn"));
    await list();
  },

  async document(id) {
    const mine = turn, d = await call("api/documents/" + id);
    if (mine !== turn) return;
    show("document");
    $("#name").textContent = d.name;
    $("#meta").textContent = [STATES[d.state] + (d.result ? ", scan: " + d.result : ""), "Area " + d.area, "submitted " + when(d.received) + " by " + d.source,
      d.decided_by ? "decided by " + d.decided_by : ""].filter(Boolean).join(" · ");
    $("#text").textContent = d.text || "(no readable text)";
    if (me.role === "reader") { $("#meta").textContent = "Area " + d.area + " · submitted " + when(d.received); return; }
    $("#full").href = "report/" + id; $("#orig").href = "api/documents/" + id + "/original";
    $("#full").hidden = !d.result;
    if (d.note) { $("#why").textContent = d.note; $("#why").hidden = false; }
    if (d.duplicates.length) {
      $("#twins").append("The same file has been submitted before: ");
      d.duplicates.forEach((t, i) => $("#twins").append(i ? ", " : "", el("a", t.name, { href: "#document/" + t.id }), " (" + STATES[t.state] + ")"));
      $("#twins").hidden = false;
    }
    const busy = d.state === "waiting" || d.state === "running";
    if (d.result) $("#report").src = "report/" + id; else $("#report").hidden = true;
    for (const h of d.history) row($("#history"), when(h.time), h.who, h.action, h.detail);
    const add = (text, action, cls, need = true) => {
      const b = el("button", text, { type: "button", className: cls });
      b.onclick = () => act(b, async () => {
        const r = await call("api/documents/" + id + "/" + action, "POST", { reason: need ? $("#reason").value : "" });
        if (action === "recheck" || (action === "release" && r.state !== "released")) route(); else location.hash = "#documents";
      });
      $("#buttons").append(b);
    };
    $("#hint").textContent = {
      quarantine: "Read the report and the text below. If you release it, the AI receives only the visible text, not the file.",
      released: "Withdrawing blocks the text immediately. Texts that have already been fetched cannot be recalled.",
      rejected: "The document stays blocked. You can still release it later."
    }[d.state] || "The scan is still running.";
    if (busy) { $("#reason").hidden = true; view.querySelector("label[for=reason]").hidden = true; timer = setTimeout(route, 1500); }
    if (d.first_by) $("#hint").textContent = "First approval by " + d.first_by + ": “" + d.first_reason + "”. A second person has to approve.";
    if (d.text && (d.state === "quarantine" || d.state === "rejected")) add(!d.fourEyes ? "Release text" : d.first_by ? "Give second approval" : "Give first approval", "release", "");
    if (d.state === "quarantine") {
      add("Reject", "reject", "warn");
      if (!d.text) $("#hint").textContent = "There is no readable text to release. Request a readable version or reject the document.";
    }
    if (d.state === "released") add("Withdraw release", "withdraw", "warn");
    if (!busy) add("Scan again", "recheck", "plain", false);
    if (me.role === "admin") {
      const b = el("button", "Delete", { type: "button", className: "warn" });
      b.onclick = () => confirm("Permanently delete “" + d.name + "” including its report?") && act(b, async () => { await call("api/documents/" + id, "DELETE"); location.hash = "#documents"; });
      $("#buttons").append(b);
    }
  },

  async text_check() {
    show("text_check");
    onSubmit($("#f-text"), async x => {
      const d = await call("api/text_check", "POST", x), out = $("#found");
      out.replaceChildren();
      const all = [...d.hits.map(t => ["Instruction", t.rule, t.snippet]), ...d.invisible.map(t => ["Invisible", t.rule, t.snippet]), ...d.terms.map(t => ["Custom term", t, ""])];
      out.append(el("p", all.length ? all.length + " match(es). A match is a suspicion, not proof." : "Nothing found. This is no guarantee.", { className: all.length ? "bad" : "good" }));
      if (!all.length) return;
      const t = el("table", ""), body = t.createTBody();
      for (const c of all) row(body, ...c);
      out.append(t);
    });
  },

  async admin(part) {
    if (!PARTS[part]) part = "users";
    const mine = turn, d = await call(part === "system" ? "api/system" : "api/admin");
    if (mine !== turn) return;
    show("admin");
    for (const [id, [text]] of Object.entries(PARTS)) {
      const a = el("a", text, { href: "#admin/" + id });
      if (id === part) a.setAttribute("aria-current", "page");
      $("#sub").append(a);
    }
    show(part, $("#part"));
    PARTS[part][1](d);
  },

  async audit_log() {
    const mine = turn, url = "api/audit_log?search=" + encodeURIComponent(logText);
    let d = await call(url);
    if (mine !== turn) return;
    show("audit_log");
    $("#intact").textContent = d.intact ? "No later changes to the entries found." : "Warning: the audit log has been changed or is incomplete.";
    $("#intact").className = d.intact ? "good" : "bad";
    $("#f-log").search.value = logText;
    $("#logcsv").href = "api/export/audit_log.csv?search=" + encodeURIComponent(logText);
    onSubmit($("#f-log"), async x => { logText = x.search; await route(); });
    const fill = () => {
      for (const e of d.entries) row($("#log"), when(e.time), e.who, e.action, [e.document.slice(0, 8), e.detail].filter(Boolean).join(" · "));
      $("#more").replaceChildren(...(d.entries.length ? [] : ["No entries."]));
      const last = d.entries.at(-1);
      if (d.entries.length === 200) $("#more").append(button("Show older", "plain small", async () => { d = await call(url + "&before=" + last.seq); fill(); }));
    };
    fill();
  }
};

const PARTS = {
  users: ["Users", d => {
    $("#portalnote").hidden = !d.portal;
    for (const u of d.users) {
      const lock = button(u.active ? "Lock" : "Unlock", "plain small", async () => { await call("api/users/" + u.id + "/active", "POST", { active: !u.active }); route(); });
      lock.setAttribute("aria-label", (u.active ? "Lock " : "Unlock ") + u.name);
      const edit = button("Edit", "plain small", async () => editUser(u));
      edit.setAttribute("aria-label", "Edit " + u.name);
      const cell = el("span", "", { className: "acts" }); cell.append(edit, lock);
      row($("#users"), u.name, ROLES[u.role] + (u.portal ? " (Portal)" : ""), u.areas.join(", ") || "all", u.active ? "active" : "locked", cell);
    }
    onSubmit($("#f-user"), async x => { await call("api/users", "POST", { ...x, areas: split(x.areas, ",") }); route(); });
  }],
  clients: ["Access keys", d => {
    for (const c of d.clients) {
      const b = button("Revoke", "warn small", async () => {
        if (!confirm("Revoke access “" + c.name + "”? This cannot be undone.")) return;
        await call("api/clients/" + c.id, "DELETE"); route();
      });
      b.setAttribute("aria-label", "Revoke access " + c.name);
      const over = c.expires && new Date(c.expires) < new Date();
      row($("#clients"), c.name, c.permission === "read" ? "Read" : "Submit", c.area, when(c.last_used), !c.expires ? "unlimited" : over ? "expired" : when(c.expires), c.active ? b : "revoked");
    }
    onSubmit($("#f-client"), async x => {
      const r = await call("api/clients", "POST", { ...x, days: Number(x.days) });
      await pages.admin("clients");
      $("#keytext").textContent = r.key; $("#key").hidden = false; $("#key").scrollIntoView({ block: "center" });
      $("#copy").onclick = () => act(null, async () => { await navigator.clipboard.writeText(r.key); $("#copy").textContent = "Copied"; });
    });
  }],
  options: ["Rules and options", d => {
    const f = $("#f-options"), o = d.options;
    f.four_eyes.checked = o.four_eyes; f.max_mb.value = o.max_mb; f.retention_days.value = o.retention_days;
    f.terms.value = o.terms.join("\n"); f.manual_areas.value = o.manual_areas.join("\n");
    for (const t of d.allTypes) {
      const l = el("label", "", { className: "check" });
      l.append(el("input", "", { type: "checkbox", name: "types", value: t, checked: o.types.includes(t) }), " " + t.slice(1).toUpperCase());
      $("#types").append(l);
    }
    onSubmit(f, async () => {
      const days = Number(f.retention_days.value);
      if (days && days !== o.retention_days && !confirm("Released and rejected documents decided more than " + days + " days ago will be deleted now and automatically in future. Continue?")) return;
      const r = await call("api/options", "POST", { values: { four_eyes: f.four_eyes.checked, max_mb: Number(f.max_mb.value), retention_days: days,
        terms: split(f.terms.value, "\n"), manual_areas: split(f.manual_areas.value, "\n"), types: [...f.querySelectorAll("[name=types]:checked")].map(x => x.value) } });
      o.retention_days = days;
      me = await call("api/me");
      $("#saved").textContent = "Saved." + (r.deleted ? " " + r.deleted + " old document(s) deleted." : "");
    });
  }],
  system: ["System", d => {
    const h = Math.floor(d.uptime / 3600);
    for (const [k, v] of [["Version", d.version + ", rules " + d.rules], ["Text recognition", d.ocr ? "available" : "missing: scans and images count as not scannable"], ["Running for", h ? h + " hours" : Math.floor(d.uptime / 60) + " minutes"],
      ["Queue", d.queue], ["Size of the store", size(d.store)], ["Free disk space", size(d.free)], ["Time limit per file", d.timeout + " minutes"], ["Page limit per file", d.pages],
      ["Sign-in through portal", d.portal ? "set up" : "not set up"], ["Environment", "Python " + d.python + ", " + d.system]]) row($("#sys"), k, v);
    $("#selftest").onclick = () => act($("#selftest"), async () => {
      $("#selftest").textContent = "Running …";
      try {
        const r = await call("api/system/selftest", "POST");
        if (!$("#tests")) return;
        $("#tests").replaceChildren(); $("#testtable").hidden = false;
        for (const t of r.results) row($("#tests"), el("span", t.ok ? "passed" : "Error", { className: t.ok ? "good" : "bad" }), t.name, t.detail);
      } finally { if ($("#selftest")) $("#selftest").textContent = "Start self-test"; }
    });
  }]
};

function editUser(u) {
  const box = $("#edit"), f = box.querySelector("form");
  $("#editname").textContent = u.name; $("#editmsg").textContent = "";
  f.role.value = u.role; f.areas.value = u.areas.join(", "); f.password.value = "";
  $("#editrole").hidden = $("#editpw").hidden = u.portal;
  $("#cancel").onclick = () => box.close();
  f.onsubmit = async e => {
    e.preventDefault();
    try {
      await call("api/users/" + u.id, "POST", { role: f.role.value, areas: split(f.areas.value, ",") });
      if (f.password.value) await call("api/users/" + u.id + "/password", "POST", { password: f.password.value });
      box.close(); await start();
    } catch (x) { $("#editmsg").textContent = x.message; }
  };
  box.showModal();
}

const KINDS = [["clear", "Clear"], ["flagged", "Flagged"], ["not_scannable", "Not scannable"]];
function svg(tag, attrs, text) { const e = document.createElementNS("http://www.w3.org/2000/svg", tag); for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v); if (text != null) e.textContent = text; return e; }

function chart(days) {
  const box = $("#chart"), day = t => new Date(t + "T12:00").toLocaleDateString("en-GB", { day: "2-digit", month: "2-digit" });
  for (const [k, name] of KINDS) { const s = el("span", ""); s.append(el("i", "", { className: "key " + k }), name); $("#legend").append(s); }
  for (const d of [...days].reverse()) if (KINDS.some(([k]) => d[k])) row($("#days"), day(d.day), ...KINDS.map(([k]) => d[k]));
  const sum = d => KINDS.reduce((n, [k]) => n + d[k], 0), most = Math.max(...days.map(sum));
  if (!most) { box.append(el("p", "No scanned documents in this period yet.", { className: "mut" })); view.querySelector("details").hidden = $("#legend").hidden = true; return; }
  const step = [1, 2, 5, 10, 20, 50, 100, 200, 500, 1000, 2000, 5000].find(s => most / s <= 4) || most, top = Math.ceil(most / step) * step;
  const draw = () => {
    const W = box.clientWidth, H = 200, L = 36, B = 24, T = 8, y = n => T + (H - T - B) * (1 - n / top), w = (W - L) / days.length, bar = Math.min(24, w - 2);
    const s = svg("svg", { width: W, height: H, role: "img", "aria-label": "Bars per day, highest day " + most + " documents. The values are in the table below." });
    for (let n = 0; n <= top; n += step) s.append(svg("line", { x1: L, x2: W, y1: y(n), y2: y(n), class: "grid" }), svg("text", { x: L - 8, y: y(n) + 4, "text-anchor": "end" }, n));
    days.forEach((d, i) => {
      const x = L + i * w, g = svg("g", { class: "day" });
      let from = 0;
      const used = KINDS.filter(([k]) => d[k]);
      used.forEach(([k], n) => {
        const y0 = y(from) - (n ? 2 : 0), y1 = Math.min(y(from + d[k]), y0 - 1), X = x + (w - bar) / 2, r = n === used.length - 1 ? Math.min(4, bar / 2, y0 - y1) : 0;
        g.append(svg("path", { class: k, d: `M${X} ${y0}V${y1 + r}Q${X} ${y1} ${X + r} ${y1}H${X + bar - r}Q${X + bar} ${y1} ${X + bar} ${y1 + r}V${y0}Z` }));
        from += d[k];
      });
      g.append(svg("rect", { x, y: T, width: w, height: H - T - B, class: "hit" }));
      g.onpointerenter = () => {
        tip.replaceChildren(el("strong", day(d.day)), ...KINDS.map(([k, name]) => { const p = el("span", ""); p.append(el("i", "", { className: "key " + k }), name + ": " + d[k]); return p; }));
        tip.hidden = false; tip.style.left = Math.max(0, Math.min(W - tip.offsetWidth, x + w / 2 - tip.offsetWidth / 2)) + "px";
      };
      g.onpointerleave = () => { tip.hidden = true; };
      s.append(g);
      const every = W < 500 ? 7 : 5;
      if ((days.length - 1 - i) % every === 0) s.append(svg("text", { x: Math.min(x + w / 2, W - 16), y: H - 6, "text-anchor": "middle" }, day(d.day)));
    });
    box.replaceChildren(s, tip);
  };
  const tip = el("div", "", { id: "tip", hidden: true });
  let last = 0;
  new ResizeObserver(() => { if (box.clientWidth && box.clientWidth !== last) { last = box.clientWidth; draw(); } }).observe(box);
}

async function list() {
  clearTimeout(timer);
  const mine = turn, wanted = tab + page;
  const query = new URLSearchParams({ view: tab, ...filter });
  const d = await call("api/documents?" + query + "&offset=" + page * 100).catch(e => { say(e.message); return null; });
  if (!d || mine !== turn || wanted !== tab + page || !$("#list")) return;
  for (const b of $("#tabs").children) {
    b.setAttribute("aria-pressed", b.dataset.tab === tab);
    b.textContent = b.dataset.text + ({ open: " (" + d.open + ")", scanning: " (" + d.scanning + ")" }[b.dataset.tab] || "");
  }
  opened(d.open);
  $("#csv").href = "api/export/documents.csv?" + query;
  const body = $("#list tbody"), reader = me.role === "reader";
  const here = new Set(d.documents.map(x => x.id));
  for (const id of chosen) if (!here.has(id)) chosen.delete(id);
  const count = () => { $("#bulk").hidden = !chosen.size; $("#picked").textContent = chosen.size + " selected."; $("#all").checked = here.size > 0 && chosen.size === here.size; };
  body.replaceChildren();
  for (const x of d.documents) {
    const held = x.state === "quarantine";
    const box = el("input", "", { type: "checkbox", checked: chosen.has(x.id) });
    box.setAttribute("aria-label", "Select " + x.name);
    box.onchange = () => { chosen[box.checked ? "add" : "delete"](x.id); count(); };
    const tr = row(body, box, el("a", x.name, { href: "#document/" + x.id }), x.area,
      el("span", held ? x.result : STATES[x.state], { className: "b " + (held ? { cleared: "note" }[x.status] || x.status : x.state) }), when(x.received));
    tr.cells[0].className = "sel"; tr.cells[0].hidden = reader; tr.cells[2].className = tr.cells[4].className = "opt";
  }
  count();
  $("#list").hidden = !d.documents.length; $("#empty").hidden = !!d.documents.length;
  $("#empty").textContent = Object.values(filter).some(Boolean) ? "No document matches the filter." : reader ? "No released documents." : tab === "open" ? "Nothing to decide." : "No documents in this view.";
  $("#pages").replaceChildren();
  for (const [text, step, on] of [["Newer", -1, page > 0], ["Older", 1, d.more]]) if (on) {
    const b = el("button", text, { type: "button", className: "plain small" });
    b.onclick = () => { page += step; chosen.clear(); list(); };
    $("#pages").append(b, " ");
  }
  if (d.scanning) timer = setTimeout(list, 1000);
}

async function send(files) {
  say("");
  const errors = [], area = $("#area").value;
  for (const f of files) {
    const form = new FormData();
    form.append("area", area); form.append("file", f, f.name);
    try { await call("api/documents", "POST", form); } catch (e) { errors.push(f.name + ": " + e.message); say(errors.join(" ")); }
    if ($("#list")) list();
  }
}

async function route() {
  clearTimeout(timer); turn++;
  if (me.setup) return pages.setup();
  if (!me.name) return pages.login();
  let [name, id] = location.hash.slice(1).split("/");
  const allowed = { reader: ["documents", "document"], reviewer: ["overview", "documents", "document", "text_check"], admin: ["overview", "documents", "document", "text_check", "admin", "audit_log"] }[me.role];
  if (!me.portal) allowed.push("password");
  if (!allowed.includes(name) || (name === "document" && !/^[0-9a-f]{32}$/.test(id))) name = allowed[0];
  for (const a of document.querySelectorAll("nav a")) a.toggleAttribute("aria-current", a.hash === "#" + name);
  try { await pages[name](id); } catch (e) { view.replaceChildren(); say(e.message); }
}

async function start() {
  me = await call("api/me");
  $("#nav").hidden = !me.name;
  if (me.name) $("#who").textContent = me.name;
  $("#home").hidden = !me.portalHome; $("#home").href = me.portalHome; // DOCGUARD_PORTAL_HOME
  rights();
  await route();
}

$("#logout").onclick = () => act(null, async () => { await call("api/logout", "POST"); location.hash = ""; location.reload(); });
addEventListener("hashchange", () => { say(""); route(); });
addEventListener("dragover", e => { e.preventDefault(); $("#drop")?.classList.add("over"); });
addEventListener("dragleave", e => { if (!e.relatedTarget) $("#drop")?.classList.remove("over"); });
addEventListener("drop", e => { e.preventDefault(); $("#drop")?.classList.remove("over"); if ($("#drop") && me.role !== "reader") send([...e.dataTransfer.files]); });
start().catch(e => say(e.message));
