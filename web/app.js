/* Bill Planner: form state -> /api/quote -> receipt + itemised bill.
   No framework: one state object, render functions, and event delegation. */
"use strict";

const $ = (sel, el = document) => el.querySelector(sel);
const $$ = (sel, el = document) => [...el.querySelectorAll(sel)];

const today = () => { const d = new Date(); d.setHours(0, 0, 0, 0); return d; };
const iso = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const addDays = (d, n) => { const x = new Date(d); x.setDate(x.getDate() + n); return x; };
const parseISO = (s) => { const [y, m, d] = s.split("-").map(Number); return new Date(y, m - 1, d); };

const SCHEDULES = {
  always: { label: "Always on", hours: 24, days: 7 },
  office: { label: "Working hours (10 h, Mon to Fri)", hours: 10, days: 5 },
  custom: { label: "My own hours", hours: null, days: null },
};

const NEW_ITEM = {
  server: () => ({ type: "server", os: "Linux", instance_type: "t3.micro", count: 1, schedule: "always",
    hours_per_day: 24, days_per_week: 7, disk_gb: 20, disk_type: "gp3" }),
  database: () => ({ type: "database", engine: "mysql", instance_type: "db.t3.micro", count: 1, multi_az: false,
    storage_gb: 20, storage_type: "gp3", schedule: "always", hours_per_day: 24, days_per_week: 7 }),
  storage: () => ({ type: "storage", gb: 50, storage_class: "standard" }),
  functions: () => ({ type: "functions", requests_per_month: 1000000, duration_ms: 200, memory_mb: 512, arch: "x86" }),
  transfer: () => ({ type: "transfer", gb_per_month: 50 }),
};

const state = {
  country: "", region: "", currency: "USD", taxRate: 0, taxName: "tax",
  start: iso(today()), end: iso(addDays(today(), 29)),
  items: [], newAccount: false, credits: 100, lat: null, lon: null,
};
let ready = false, sharedView = false;   // sharedView: opened from someone else's link, not yet edited
let catalog = null, userLoc = null, lastQuote = null, nextId = 1, requestSeq = 0, timer = null;

/* ------------------------------------------------------------------ helpers */
async function api(path, opts) {
  const res = await fetch(path, opts);
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || body.detail || `Request failed (${res.status})`);
  return body;
}
function money(usd, { cents = true } = {}) {
  const code = lastQuote ? lastQuote.currency.code : state.currency;
  const rate = lastQuote ? lastQuote.currency.rate : 1;
  try {
    return new Intl.NumberFormat(undefined, { style: "currency", currency: code,
      maximumFractionDigits: cents ? undefined : 0 }).format(usd * rate);
  } catch { return `${code} ${(usd * rate).toFixed(2)}`; }
}
const usd = (v, digits = 4) => `$${Number(v).toLocaleString(undefined, { maximumFractionDigits: digits })}`;
const num = (v, d = 1) => Number(v).toLocaleString(undefined, { maximumFractionDigits: d });
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const dateText = (s, opts = { day: "numeric", month: "short", year: "numeric" }) => parseISO(s).toLocaleDateString("en-GB", opts);  // page copy is English, so dates are too

/* ------------------------------------------------------------------ shareable state in the URL */
function saveHash() {
  const { lat, lon, ...shareable } = state;   // a shared link never carries the visitor's location
  const keep = { ...shareable, items: state.items.map(({ id, ...rest }) => rest) };
  const packed = btoa(unescape(encodeURIComponent(JSON.stringify(keep))));
  history.replaceState(null, "", `#q=${packed}`);
}
function loadHash() {
  const m = location_hash().match(/q=([^&]+)/);
  if (!m) return false;
  try {
    const saved = JSON.parse(decodeURIComponent(escape(atob(m[1]))));
    Object.assign(state, saved);
    state.items = (saved.items || []).map((it) => ({ ...it, id: nextId++ }));
    return true;
  } catch { return false; }
}
function location_hash() { return window.location.hash || ""; }

/* ------------------------------------------------------------------ step 1: location */
async function detectLocation(extra = {}) {
  const tz = Intl.DateTimeFormat().resolvedOptions().timeZone;
  const params = new URLSearchParams({ tz, ...extra });
  userLoc = await api(`/api/locate?${params}`);
  state.lat = userLoc.lat; state.lon = userLoc.lon;
  return userLoc;
}

function describeLocation(loc, how) {
  const rec = loc.recommended_region;
  const where = loc.place ? `${loc.place}, ${loc.country_name}` : loc.country_name;
  const basis = how === "browser location" ? "your browser's location" : `your time zone (${loc.timezone})`;
  const closest = loc.regions[0];
  let text = `From ${basis}, you look to be near ${where}. The closest AWS region you can use straight away is ` +
             `${rec.name}, about ${num(rec.distance_km, 0)} km away.`;
  if (closest.code !== rec.code) {
    text += ` ${closest.name} is closer (${num(closest.distance_km, 0)} km) but has to be switched on in your AWS account first.`;
  }
  $("#loc-summary").textContent = text;
}

async function fillCountries() {
  const list = await api("/api/countries");
  $("#country").innerHTML = list.map((c) => `<option value="${c.code}">${esc(c.name)}</option>`).join("");
}

async function fillRegions() {
  const all = await api("/api/regions");
  const near = userLoc ? userLoc.regions : [];
  const nearCodes = new Set(near.map((r) => r.code));
  const opt = (r, extra = "") => `<option value="${r.code}">${esc(r.name)}${extra}${r.opt_in ? " (opt-in)" : ""}</option>`;
  $("#region").innerHTML =
    (near.length ? `<optgroup label="Closest to you">${near.map((r) => opt(r, `, ${num(r.distance_km, 0)} km`)).join("")}</optgroup>` : "") +
    `<optgroup label="All regions">${all.filter((r) => !nearCodes.has(r.code))
      .sort((a, b) => a.name.localeCompare(b.name)).map((r) => opt(r)).join("")}</optgroup>`;
}

function applyCountryDefaults(d) {
  state.country = d.country;
  state.taxRate = d.tax_rate; state.taxName = d.tax_name;
  if (catalog && catalog.currencies.includes(d.currency)) state.currency = d.currency;
  else state.currency = d.currency || "USD";
  $("#tax-note").textContent = d.tax_note || (d.tax_rate ? `${Math.round(d.tax_rate * 1000) / 10}% ${d.tax_name} is the standard rate in ${d.country_name}. Change it if yours differs.` :
    `We don't know the tax AWS adds in ${d.country_name}. Enter your local rate if one applies.`);
}

function syncLocationFields() {
  $("#country").value = state.country;
  $("#region").value = state.region;
  const cur = $("#currency");
  const codes = catalog ? catalog.currencies : ["USD"];
  if (!codes.includes(state.currency)) codes.push(state.currency);
  cur.innerHTML = codes.map((c) => `<option ${c === state.currency ? "selected" : ""}>${c}</option>`).join("");
  $("#tax").value = Math.round(state.taxRate * 1000) / 10;
}

/* ------------------------------------------------------------------ step 2: dates */
function setSpan({ days, months }) {
  const s = parseISO(state.start);
  let e;
  if (days) e = addDays(s, days - 1);
  else { e = new Date(s); e.setMonth(e.getMonth() + months); e = addDays(e, -1); }
  state.end = iso(e);
  $("#end").value = state.end;
  markSpan();
  changed();
}
function markSpan() {
  const days = Math.round((parseISO(state.end) - parseISO(state.start)) / 864e5) + 1;
  $$(".chips button").forEach((b) => {
    const s = parseISO(state.start);
    let e;
    if (b.dataset.span) e = addDays(s, +b.dataset.span - 1);
    else { e = new Date(s); e.setMonth(e.getMonth() + +b.dataset.months); e = addDays(e, -1); }
    b.setAttribute("aria-pressed", iso(e) === state.end ? "true" : "false");
  });
  $("#period-summary").textContent = days > 0
    ? `${num(days, 0)} days. AWS bills per calendar month, so this becomes ${monthsBetween()} bill${monthsBetween() === 1 ? "" : "s"}.`
    : "The end date needs to be on or after the start date.";
}
function monthsBetween() {
  const s = parseISO(state.start), e = parseISO(state.end);
  return Math.max(0, (e.getFullYear() - s.getFullYear()) * 12 + e.getMonth() - s.getMonth() + 1);
}

/* ------------------------------------------------------------------ step 3: services */
function ec2List(os) { return (catalog && catalog.ec2[os]) || []; }
function rdsList(engine) { return (catalog && catalog.rds[engine]) || []; }
function spec(os, type) { return ec2List(os).find((x) => x.type === type); }
function specText(it) {
  const s = spec(it.os, it.instance_type);
  if (s) return `${num(s.vcpu, 0)} vCPU, ${num(s.memory_gib)} GiB memory, ${usd(s.hourly)} an hour`;
  return catalog ? "Not offered in this region. Pick a size from the list." : "";
}

function scheduleFields(it) {
  const custom = it.schedule === "custom";
  return `
    <label class="field">When it runs
      <select data-f="schedule">${Object.entries(SCHEDULES).map(([k, s]) =>
        `<option value="${k}" ${it.schedule === k ? "selected" : ""}>${s.label}</option>`).join("")}</select>
    </label>
    <div class="fields schedule-custom" ${custom ? "" : "hidden"} style="grid-column: 1 / -1; margin-top: 0">
      <label class="field">Hours a day <input type="number" data-f="hours_per_day" min="0" max="24" step="0.5" value="${it.hours_per_day}"></label>
      <label class="field">Days a week <input type="number" data-f="days_per_week" min="0" max="7" step="1" value="${it.days_per_week}"></label>
    </div>`;
}

const ITEM_VIEW = {
  server: (it) => {
    const listId = `ec2-${it.os}`;
    return {
      title: "Virtual server", what: "An EC2 instance, the computer your app runs on.",
      body: `
      <div class="fields">
        <label class="field">Size
          <input data-f="instance_type" list="${listId}" value="${esc(it.instance_type)}" autocomplete="off" spellcheck="false">
          <span class="spec">${specText(it)}</span>
        </label>
        <label class="field">Operating system
          <select data-f="os">${["Linux", "Windows"].filter((o) => catalog && catalog.ec2[o]).map((o) =>
            `<option ${it.os === o ? "selected" : ""}>${o}</option>`).join("")}</select>
        </label>
        <label class="field">How many <input type="number" data-f="count" min="1" max="1000" step="1" value="${it.count}"></label>
        ${scheduleFields(it)}
        <label class="field">Disk size (GB) <input type="number" data-f="disk_gb" min="0" step="1" value="${it.disk_gb}"></label>
        <label class="field">Disk type
          <select data-f="disk_type">${(catalog ? catalog.disk_types : ["gp3"]).map((d) =>
            `<option value="${d}" ${it.disk_type === d ? "selected" : ""}>${d === "gp3" ? "General purpose SSD (gp3)" : "Older SSD (gp2)"}</option>`).join("")}</select>
        </label>
      </div>`,
    };
  },
  database: (it) => ({
    title: "Database", what: "A managed RDS database. AWS handles backups and updates.",
    body: `
    <div class="fields">
      <label class="field">Engine
        <select data-f="engine">${[["mysql", "MySQL"], ["postgresql", "PostgreSQL"]].filter(([k]) => rdsList(k).length)
          .map(([k, l]) => `<option value="${k}" ${it.engine === k ? "selected" : ""}>${l}</option>`).join("")}</select>
      </label>
      <label class="field">Size
        <select data-f="instance_type">${rdsList(it.engine).filter((r) => r.single).map((r) =>
          `<option value="${r.type}" ${it.instance_type === r.type ? "selected" : ""}>${r.type}, ${usd(it.multi_az ? (r.multi || r.single) : r.single)}/h</option>`).join("")}</select>
      </label>
      <label class="field">How many <input type="number" data-f="count" min="1" max="100" step="1" value="${it.count}"></label>
      <label class="field">Storage (GB, 20 minimum) <input type="number" data-f="storage_gb" min="20" step="1" value="${it.storage_gb}"></label>
      ${scheduleFields(it)}
      <label class="check" style="grid-column: 1 / -1"><input type="checkbox" data-f="multi_az" ${it.multi_az ? "checked" : ""}>
        Keep a standby copy in a second data centre (Multi-AZ). Roughly doubles the price.</label>
    </div>`,
  }),
  storage: (it) => ({
    title: "File storage", what: "S3 for uploads, backups, images and other files.",
    body: `
    <div class="fields">
      <label class="field">Amount stored (GB, on average) <input type="number" data-f="gb" min="0" step="1" value="${it.gb}"></label>
      <label class="field">How often it's read
        <select data-f="storage_class">
          <option value="standard" ${it.storage_class === "standard" ? "selected" : ""}>Often (S3 Standard)</option>
          <option value="standard_ia" ${it.storage_class === "standard_ia" ? "selected" : ""}>Rarely (S3 Infrequent Access)</option>
        </select>
      </label>
    </div>`,
  }),
  functions: (it) => ({
    title: "Functions", what: "Lambda runs your code per request, with no server to keep on.",
    body: `
    <div class="fields three">
      <label class="field">Requests a month <input type="number" data-f="requests_per_month" min="0" step="1000" value="${it.requests_per_month}"></label>
      <label class="field">Average run time (ms) <input type="number" data-f="duration_ms" min="1" step="10" value="${it.duration_ms}"></label>
      <label class="field">Memory (MB)
        <select data-f="memory_mb">${[128, 256, 512, 1024, 1536, 2048, 3008, 4096, 10240].map((m) =>
          `<option ${+it.memory_mb === m ? "selected" : ""}>${m}</option>`).join("")}</select>
      </label>
      <label class="field">Processor
        <select data-f="arch"><option value="x86" ${it.arch === "x86" ? "selected" : ""}>x86</option>
          <option value="arm" ${it.arch === "arm" ? "selected" : ""}>Arm (Graviton, cheaper)</option></select>
      </label>
    </div>`,
  }),
  transfer: (it) => ({
    title: "Data sent to users", what: "Everything your app sends out to the internet: pages, images, downloads, API replies.",
    body: `
    <div class="fields">
      <label class="field">GB sent out a month <input type="number" data-f="gb_per_month" min="0" step="1" value="${it.gb_per_month}"></label>
    </div>
    <p class="hint">A web page with a few images is about 2 MB, so 50,000 page views a month is roughly 100 GB.
      The first 100 GB each month are free.</p>`,
  }),
};

function renderDatalists() {
  $$("datalist[data-ec2]").forEach((d) => d.remove());
  if (!catalog) return;
  for (const [os, list] of Object.entries(catalog.ec2)) {
    const dl = document.createElement("datalist");
    dl.id = `ec2-${os}`; dl.dataset.ec2 = "1";
    dl.innerHTML = list.map((x) => `<option value="${x.type}">${num(x.vcpu, 0)} vCPU, ${num(x.memory_gib)} GiB, ${usd(x.hourly)}/h</option>`).join("");
    document.body.appendChild(dl);
  }
}

let rendering = false;   // re-rendering blurs the focused field, which fires another change event
function renderItems() {
  rendering = true;
  try { drawItems(); } finally { rendering = false; }
}
function drawItems() {
  const box = $("#items");
  box.innerHTML = state.items.map((it) => {
    const v = ITEM_VIEW[it.type](it);
    return `<fieldset class="item" data-id="${it.id}">
      <div class="item-head"><h3>${v.title}</h3><button type="button" class="text-button" data-remove>Remove</button></div>
      <p class="what">${v.what}</p>${v.body}</fieldset>`;
  }).join("");
  $("#items-empty").hidden = state.items.length > 0;
}

function onItemInput(e) {
  const el = e.target.closest("[data-f]");
  const box = e.target.closest(".item");
  if (!el || !box || rendering) return;
  const it = state.items.find((x) => x.id === +box.dataset.id);
  const f = el.dataset.f;
  const value = el.type === "checkbox" ? el.checked : el.type === "number" ? (el.value === "" ? "" : +el.value) : el.value;
  it[f] = value;
  const rerender = ["os", "engine", "multi_az", "schedule"].includes(f) && e.type === "change";
  if (f === "instance_type" && it.type === "server") {
    const sp = $(".spec", box); if (sp) sp.textContent = specText(it);
    el.setAttribute("aria-invalid", spec(it.os, it.instance_type) ? "false" : "true");
  }
  if (f === "schedule" && value !== "custom") { it.hours_per_day = SCHEDULES[value].hours; it.days_per_week = SCHEDULES[value].days; }
  if (f === "engine") { const first = rdsList(value)[0]; if (first && !rdsList(value).some((r) => r.type === it.instance_type)) it.instance_type = first.type; }
  if (rerender) { renderItems(); const again = $(`.item[data-id="${it.id}"] [data-f="${f}"]`); again && again.focus(); }
  changed();
}

/* ------------------------------------------------------------------ quote */
function requestBody() {
  return {
    region: state.region, start: state.start, end: state.end, currency: state.currency,
    tax_rate: (+state.taxRate || 0), tax_name: state.taxName,
    account: { new_account: state.newAccount, credits: +state.credits || 0 },
    lat: state.lat, lon: state.lon, compare: true,
    items: state.items.map(({ id, schedule, ...rest }) => rest),
  };
}

function changed() {
  if (ready) sharedView = false;
  saveHash();
  clearTimeout(timer);
  $("#receipt").classList.add("is-updating");
  timer = setTimeout(runQuote, 350);
}

async function runQuote() {
  const seq = ++requestSeq;
  if (!state.items.length) {
    lastQuote = null;
    $("#receipt").classList.remove("is-updating");
    $("#receipt").innerHTML = `<p class="receipt-wait">Add a service to see what it costs.</p>`;
    $("#bill").hidden = true; $("#mobile-total").hidden = true;
    return;
  }
  try {
    const q = await api("/api/quote", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(requestBody()) });
    if (seq !== requestSeq) return;
    const prev = lastQuote && lastQuote.totals.total;
    lastQuote = q;
    renderReceipt(q, prev);
    renderBill(q);
    renderPriceStatus(q.prices);
  } catch (err) {
    if (seq !== requestSeq) return;
    $("#receipt").innerHTML = `<p class="r-error">This can't be priced yet. ${esc(err.message)}</p>`;
  } finally {
    if (seq === requestSeq) $("#receipt").classList.remove("is-updating");
  }
}

function renderReceipt(q, prevTotal) {
  const t = q.totals;
  const rows = q.months.map((m) => `<li><span>${esc(m.label)}${m.active_days < m.days_in_month ? ` (${m.active_days} days)` : ""}</span>
      <span class="lead"></span><span class="amt">${money(m.subtotal)}</span></li>`).join("");
  const credit = t.credits > 0 ? `<li class="credit"><span>Sign-up credits</span><span class="lead"></span><span class="amt">−${money(t.credits)}</span></li>` : "";
  const tax = q.tax.rate > 0 ? `<li class="sub"><span>${esc(q.tax.name)} ${num(q.tax.rate * 100)}%</span><span class="lead"></span><span class="amt">${money(t.tax)}</span></li>` : "";
  $("#receipt").innerHTML = `
    <div class="r-head"><strong>AWS estimate</strong>
      <span>${esc(q.region.name)}</span>
      <span>${dateText(q.period.start)} to ${dateText(q.period.end)}</span></div>
    <ul class="r-rows">${rows}${credit}${tax}</ul>
    <hr class="r-sep">
    <div class="r-total"><span>Total, ${num(q.period.days, 0)} days</span><output id="r-total-value">${money(t.total)}</output></div>
    <div class="r-foot">
      ${t.credits > 0
        ? `<p>Without credits this would cost ${money(t.before_credits)}, about ${money(t.usage_per_30_days)} every 30 days.</p>`
        : `<p>About ${money(t.per_30_days)} for every 30 days.</p>`}
      ${q.currency.code !== "USD" && t.total > 0 ? `<p>${usd(t.total, 2)} in US dollars.</p>` : ""}
      ${q.credits_unused > 0.005 ? `<p>${usd(q.credits_unused, 2)} of credits left unused.</p>` : ""}
    </div>
    <div class="r-actions">
      ${sharedView ? `<p class="r-shared">This estimate was shared with you. Save your own copy:</p>` : ""}
      <button type="button" class="r-pdf" data-pdf>Download PDF report</button>
      <a href="#bill">See the itemised bill</a>
    </div>`;
  if (prevTotal != null && Math.abs(prevTotal - t.total) > 0.005) {
    const out = $("#r-total-value"); out.classList.add("bump");
  }
  const mob = $("#mobile-total");
  mob.hidden = false;
  mob.innerHTML = `<span>Estimated total</span><strong>${money(t.total)}</strong>`;
}

function qty(l) {
  switch (l.unit) {
    case "hours": return `${num(l.quantity)} h`;
    case "GB-months": return `${num(l.quantity, 2)} GB-month`;
    case "requests": return l.quantity >= 1e6 ? `${num(l.quantity / 1e6, 2)} million` : num(l.quantity, 0);
    case "GB-seconds": return `${num(l.quantity, 0)} GB-s`;
    case "GB": return `${num(l.quantity, 1)} GB`;
    default: return num(l.quantity);
  }
}

function renderBill(q) {
  $("#bill").hidden = false;
  const live = q.prices.overall;
  $("#fx-note").textContent = (q.currency.code !== "USD"
    ? `AWS sets its prices in US dollars. Amounts are converted at 1 USD = ${num(q.currency.rate, 4)} ${q.currency.code}` +
      ` (${q.currency.status === "saved" ? "saved rate" : "rate"} from ${q.currency.updated ? q.currency.updated.slice(5, 16) : "today"}). AWS's own conversion rate may differ slightly.`
    : "") + (q.currency.note ? ` ${q.currency.note}` : "");

  $("#months").innerHTML = q.months.map((m) => `
    <div class="month"><table>
      <caption>${parseISO(m.start).toLocaleDateString("en-GB", { month: "long", year: "numeric" })}
        <span>${dateText(m.start, { day: "numeric", month: "short" })} to ${dateText(m.end, { day: "numeric", month: "short" })}, ${m.active_days} of ${m.days_in_month} days</span></caption>
      <thead><tr><th>Service</th><th>What you're charged for</th><th class="num">Usage</th><th class="num">Free</th><th class="num">AWS rate</th><th class="num">Cost</th></tr></thead>
      <tbody>${m.lines.map((l) => `<tr>
        <td>${esc(l.service)}</td>
        <td>${esc(l.item)}${l.source === "saved" && live === "mixed" ? `<span class="tag" title="AWS couldn't be reached; saved price used">saved price</span>` : ""}<small>${esc(l.detail)}</small></td>
        <td class="num">${qty(l)}</td>
        <td class="num ${l.free ? "free" : ""}">${l.free ? qty({ ...l, quantity: l.free }) : "–"}</td>
        <td class="num">${usd(l.rate, l.rate < 0.001 ? 10 : 4)}<small>${esc(l.rate_unit)}</small></td>
        <td class="num">${money(l.cost)}</td></tr>`).join("")}</tbody>
      <tfoot>
        <tr><td colspan="5">Charges</td><td class="num">${money(m.subtotal)}</td></tr>
        ${m.credits ? `<tr><td colspan="5" class="free">Sign-up credits applied</td><td class="num free">−${money(m.credits)}</td></tr>` : ""}
        ${q.tax.rate ? `<tr><td colspan="5">${esc(q.tax.name)} at ${num(q.tax.rate * 100)}%</td><td class="num">${money(m.tax)}</td></tr>` : ""}
        <tr class="grand"><td colspan="5">Bill for this month</td><td class="num">${money(m.total)}</td></tr>
      </tfoot></table></div>`).join("");

  const near = q.nearby || [];
  const withCredits = q.totals.credits > 0;
  const cost = (r) => (withCredits ? r.before_credits : r.total);
  const allStandIn = near.length && near.every((r) => r.total == null || r.own_prices === false);
  $("#nearby-note").textContent = allStandIn
    ? "AWS couldn't be reached, so every region below is priced with the same saved US East rates. Check again later for a real comparison."
    : withCredits ? "Compared before sign-up credits, so you can see which region costs less to run." : "Closer regions usually respond faster for you. Prices differ by region.";
  $("#nearby").innerHTML = near.length ? `<table class="nearby">
    <thead><tr><th>Region</th><th class="num">Distance</th><th class="num">${withCredits ? "Before credits" : "Total"}</th><th></th></tr></thead>
    <tbody>${near.map((r) => `<tr class="${r.code === q.region.code ? "current" : ""}">
      <td>${esc(r.name)}${r.opt_in ? " <small>(opt-in)</small>" : ""}${!allStandIn && r.own_prices === false ? ` <span class="tag" title="No price for this region could be fetched">US East stand-in</span>` : ""}</td>
      <td class="num">${r.distance_km != null ? `${num(r.distance_km, 0)} km` : "–"}</td>
      <td class="num">${r.total != null ? money(cost(r)) : "not offered"}</td>
      <td>${r.code === q.region.code ? "Your choice" : r.total != null ? `<button type="button" data-use-region="${r.code}">Use this region</button>` : ""}</td>
    </tr>`).join("")}</tbody></table>` : `<p class="hint">Set your location to compare nearby regions.</p>`;

  const names = { "ec2:Linux": "Virtual servers (Linux)", "ec2:Windows": "Virtual servers (Windows)", ebs: "Disks",
    s3: "File storage", lambda: "Functions", "rds:mysql": "MySQL databases", "rds:postgresql": "PostgreSQL databases",
    "rds-storage": "Database storage", egress: "Data transfer out" };
  const groups = new Map();
  Object.entries(q.prices.sources).forEach(([k, s]) => {
    const when = s.published ? dateText(s.published.slice(0, 10)) : "";
    const status = s.status === "live" ? `Fetched from AWS just now. AWS published this file on ${when}.`
      : s.status === "cached" ? `From AWS, checked in the last 12 hours. Published ${when}.`
      : s.status === "stale" ? `AWS couldn't be reached, so the last copy we fetched is used (published ${when}).`
      : `AWS couldn't be reached. Saved price from ${dateText(s.published)}.${s.note ? " " + s.note : ""}`;
    const g = groups.get(status) || { status, parts: [] };
    g.parts.push(s.url ? `<a href="${esc(s.url)}" rel="noopener">${esc(names[k] || k)}</a>` : esc(names[k] || k));
    groups.set(status, g);
  });
  $("#sources").innerHTML = [...groups.values()].map((g) =>
    `<li>${g.parts.join(", ")}<small>${esc(g.status)}</small></li>`).join("");
}

function renderPriceStatus(prices) {
  const box = $("#price-status");
  const dates = Object.values(prices.sources).map((s) => (s.published || "").slice(0, 10)).filter(Boolean).sort();
  const latest = dates.length ? dateText(dates[dates.length - 1]) : "";
  box.classList.remove("is-live", "is-saved", "is-mixed");
  box.classList.add(`is-${prices.overall}`);
  $("#price-status-text").textContent =
    prices.overall === "live" ? `Live AWS prices, latest file published ${latest}.`
    : prices.overall === "mixed" ? "Some AWS prices couldn't be fetched. Lines marked 'saved price' use older rates."
    : `AWS couldn't be reached. Showing saved prices from ${latest}.`;
  $("#refresh-prices").hidden = prices.overall === "live";
}

/* ------------------------------------------------------------------ PDF report */
function saveFile(blob, name) {
  const a = Object.assign(document.createElement("a"), { href: URL.createObjectURL(blob), download: name });
  document.body.appendChild(a); a.click(); a.remove();
  setTimeout(() => URL.revokeObjectURL(a.href), 30000);   // revoking at once can cancel the download in some browsers
}

function reportContext() {
  const chosen = $("#country").selectedOptions[0];
  const ctx = { link: window.location.href };
  if (chosen) ctx.country_name = chosen.textContent;
  if (userLoc && userLoc.country === state.country) {
    ctx.place = userLoc.place ? `${userLoc.place}, ${userLoc.country_name}` : userLoc.country_name;
    ctx.timezone = userLoc.timezone; ctx.method = userLoc.method;
  }
  return ctx;
}

async function downloadPdf(btn) {
  if (!state.items.length || btn.disabled) return;
  const label = btn.textContent;
  btn.disabled = true; btn.textContent = "Preparing your PDF…";
  try {
    const res = await fetch("/api/report.pdf", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ...requestBody(), context: reportContext() }) });
    if (!res.ok) {
      const body = await res.json().catch(() => ({}));
      throw new Error(body.error || `The server answered ${res.status}.`);
    }
    const name = ((res.headers.get("Content-Disposition") || "").match(/filename="([^"]+)"/) || [])[1] || "aws-estimate.pdf";
    saveFile(await res.blob(), name);
    btn.textContent = "Saved to your downloads";
  } catch (err) {
    btn.textContent = "Couldn't make the PDF. Try again";
    btn.title = err.message;
  } finally {
    btn.disabled = false;
    setTimeout(() => { btn.textContent = label; btn.removeAttribute("title"); }, 3500);
  }
}

/* ------------------------------------------------------------------ wiring */
async function loadCatalog() {
  catalog = await api(`/api/catalog?region=${encodeURIComponent(state.region)}`);
  renderDatalists();
  if (!catalog.currencies.includes(state.currency)) catalog.currencies.push(state.currency);
  syncLocationFields();
  renderItems();
}

function wire() {
  $("#country").addEventListener("change", async (e) => {
    applyCountryDefaults(await api(`/api/country/${e.target.value}`));
    syncLocationFields(); changed();
  });
  $("#region").addEventListener("change", async (e) => { state.region = e.target.value; await loadCatalog(); changed(); });
  $("#currency").addEventListener("change", (e) => { state.currency = e.target.value; changed(); });
  $("#tax").addEventListener("input", (e) => { state.taxRate = (+e.target.value || 0) / 100; changed(); });
  $("#use-location").addEventListener("click", () => {
    const btn = $("#use-location");
    if (!navigator.geolocation) { btn.textContent = "Your browser can't share its location."; return; }
    btn.textContent = "Waiting for your browser…";
    navigator.geolocation.getCurrentPosition(async (pos) => {
      const loc = await detectLocation({ lat: pos.coords.latitude.toFixed(3), lon: pos.coords.longitude.toFixed(3), country: state.country });
      describeLocation(loc, "browser location");
      state.region = loc.recommended_region.code;
      await fillRegions(); await loadCatalog(); changed();
      btn.textContent = "Location updated";
    }, () => { btn.textContent = "Location not shared. We'll keep using your time zone."; });
  });

  $("#start").addEventListener("change", (e) => { if (e.target.value) { state.start = e.target.value; markSpan(); changed(); } });
  $("#end").addEventListener("change", (e) => { if (e.target.value) { state.end = e.target.value; markSpan(); changed(); } });
  $(".chips").addEventListener("click", (e) => {
    const b = e.target.closest("button"); if (!b) return;
    setSpan(b.dataset.span ? { days: +b.dataset.span } : { months: +b.dataset.months });
  });

  $(".add-row").addEventListener("click", (e) => {
    const b = e.target.closest("[data-add]"); if (!b) return;
    const it = { ...NEW_ITEM[b.dataset.add](), id: nextId++ };
    state.items.push(it); renderItems(); changed();
    const added = $(`.item[data-id="${it.id}"] input, .item[data-id="${it.id}"] select`);
    added && added.focus();
  });
  $("#items").addEventListener("input", onItemInput);
  $("#items").addEventListener("change", onItemInput);
  $("#items").addEventListener("click", (e) => {
    if (!e.target.closest("[data-remove]")) return;
    const id = +e.target.closest(".item").dataset.id;
    state.items = state.items.filter((x) => x.id !== id); renderItems(); changed();
  });

  $("#new-account").addEventListener("change", (e) => { state.newAccount = e.target.checked; $("#credits-row").hidden = !e.target.checked; changed(); });
  $("#credits").addEventListener("input", (e) => { state.credits = Math.min(200, Math.max(0, +e.target.value || 0)); changed(); });

  $("#nearby").addEventListener("click", async (e) => {
    const b = e.target.closest("[data-use-region]"); if (!b) return;
    state.region = b.dataset.useRegion; $("#region").value = state.region; await loadCatalog(); changed();
    $("#receipt").scrollIntoView({ behavior: "smooth", block: "start" });
  });
  $("#print").addEventListener("click", () => window.print());
  $("#copy-link").addEventListener("click", async (e) => {
    try { await navigator.clipboard.writeText(window.location.href); e.target.textContent = "Link copied"; }
    catch { e.target.textContent = "Copy the address bar instead"; }
    setTimeout(() => (e.target.textContent = "Copy link to this estimate"), 2500);
  });
  $("#download").addEventListener("click", () => {
    const blob = new Blob([JSON.stringify({ request: requestBody(), quote: lastQuote }, null, 2)], { type: "application/json" });
    saveFile(blob, `aws-estimate-${state.region}-${state.start}-to-${state.end}.json`);
  });
  document.addEventListener("click", (e) => { const b = e.target.closest("[data-pdf]"); if (b) downloadPdf(b); });
  $("#refresh-prices").addEventListener("click", async (e) => {
    e.target.textContent = "Checking…";
    try { await api(`/api/refresh?region=${state.region}`, { method: "POST" }); await loadCatalog(); runQuote(); }
    finally { e.target.textContent = "Check again"; }
  });
}

async function init() {
  wire();
  const restored = loadHash();
  sharedView = restored;
  await fillCountries();
  try {
    const loc = await detectLocation(restored && state.country ? { country: state.country } : {});
    describeLocation(loc, loc.method);
    if (!restored) {
      state.region = loc.recommended_region.code;
      applyCountryDefaults(loc);
      state.items = [{ ...NEW_ITEM.server(), id: nextId++ }];
    }
  } catch {
    $("#loc-summary").textContent = "We couldn't work out where you are. Pick your country and a region below.";
    state.region = state.region || "us-east-1";
  }
  await fillRegions();
  await loadCatalog();
  $("#start").value = state.start; $("#end").value = state.end; markSpan();
  $("#new-account").checked = state.newAccount; $("#credits-row").hidden = !state.newAccount; $("#credits").value = state.credits;
  changed();
  ready = true;
}

init();
