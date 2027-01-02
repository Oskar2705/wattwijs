"use strict";

/* ================= hulpjes ================= */
const $ = (s, el = document) => el.querySelector(s);
const nl1 = new Intl.NumberFormat("nl-NL", { minimumFractionDigits: 1, maximumFractionDigits: 1 });
const nl2 = new Intl.NumberFormat("nl-NL", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const nl0 = new Intl.NumberFormat("nl-NL", { maximumFractionDigits: 0 });
const SVGNS = "http://www.w3.org/2000/svg";

const fmtW = (w) => {
  if (w == null) return "–";
  const a = Math.abs(w);
  return a < 1000 ? `${nl0.format(a)} W` : `${nl1.format(a / 1000)} kW`;
};
const fmtKwh = (wh, unit = true) => {
  if (wh == null) return "–";
  const k = wh / 1000;
  const s = k < 10 ? nl2.format(k) : nl1.format(k);
  return unit ? `${s} kWh` : s;
};
const eurFmt = new Intl.NumberFormat("nl-NL", { style: "currency", currency: "EUR" });
const eur = (v) => (v == null ? "–" : eurFmt.format(v));
const cent = (v) => (v == null ? "–" : `${Math.abs(v) < 0.1 ? nl1.format(v * 100) : nl0.format(v * 100)} cent`);
const clock = (ts) => new Date(ts * 1000).toLocaleTimeString("nl-NL", { hour: "2-digit", minute: "2-digit" });
const dayWord = (ts) => {
  const d = localDate(new Date(ts * 1000)), t = localDate();
  const tm = localDate(new Date(Date.now() + 86400000));
  return d === t ? "vandaag" : d === tm ? "morgen" : dayName(d, { weekday: "long" });
};
const pct = (v) => (v == null ? "–" : `${nl0.format(v)}%`);
const esc = (s) => String(s ?? "").replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" })[c]);
// De server vult de naam uit APP_NAME in de pagina in.
const APP_NAME = ($('meta[name="apple-mobile-web-app-title"]') || {}).content || document.title;

const COLORS = { sun: "var(--sun)", grid: "var(--grid)", batt: "var(--batt)", house: "var(--house)", hp: "var(--hp)", ac: "var(--ac)" };

function el(tag, attrs = {}, parent) {
  const n = document.createElementNS(SVGNS, tag);
  for (const [k, v] of Object.entries(attrs)) n.setAttribute(k, v);
  if (parent) parent.appendChild(n);
  return n;
}

async function getJSON(url) {
  const r = await fetch(url, { cache: "no-store" });
  if (!r.ok) throw new Error(`${r.status}`);
  return r.json();
}

function localDate(d = new Date()) {
  const z = new Date(d.getTime() - d.getTimezoneOffset() * 60000);
  return z.toISOString().slice(0, 10);
}
const dayName = (iso, opts = { weekday: "long", day: "numeric", month: "long", year: "numeric" }) =>
  new Date(iso + "T12:00:00").toLocaleDateString("nl-NL", opts);

/* ================= tooltip ================= */
const tip = $("#tooltip");
let tipOwner = null;
function showTip(html, x, y) {
  tip.innerHTML = html;
  tip.hidden = false;
  const r = tip.getBoundingClientRect();
  let left = x + 16, top = y - r.height / 2;
  if (left + r.width > innerWidth - 8) left = x - r.width - 16;
  if (left < 8) {
    // Smal scherm: midden onder (of boven) het aangetikte punt, binnen het scherm.
    left = x - r.width / 2;
    top = y + 12 + r.height > innerHeight - 8 ? y - r.height - 12 : y + 12;
  }
  left = Math.max(8, Math.min(left, innerWidth - r.width - 8));
  top = Math.max(8, Math.min(top, innerHeight - r.height - 8));
  tip.style.left = `${left}px`;
  tip.style.top = `${top}px`;
}
const hideTip = () => { tip.hidden = true; tipOwner = null; };
// Op een touchscreen: tik buiten een grafiek of paneel, of scrollen, sluit het infovenster.
document.addEventListener("pointerdown", (e) => {
  if (!e.target.closest(".pv, .chart")) hideTip();
}, { passive: true });
window.addEventListener("scroll", () => { if (!tip.hidden) hideTip(); }, { passive: true });
const tipRow = (color, label, value) => `<div class="row"><i style="--c:${color}"></i><span>${label}</span><span>${value}</span></div>`;

/* ================= grafieken ================= */
function niceScale(v) {
  // Rond stapgrootte af op 1, 2 of 5 x 10^n; geeft {max, step}.
  if (v <= 0) return { max: 1, step: 0.25 };
  const raw = v / 4;
  const p = Math.pow(10, Math.floor(Math.log10(raw)));
  const n = raw / p;
  const step = (n <= 1 ? 1 : n <= 2 ? 2 : n <= 5 ? 5 : 10) * p;
  return { max: Math.ceil(v / step) * step, step };
}

function chartFrame(host) {
  host.innerHTML = "";
  const w = host.clientWidth || 600, h = host.clientHeight || 280;
  const m = { l: 44, r: 12, t: 12, b: 28 };
  const svg = el("svg", { viewBox: `0 0 ${w} ${h}`, preserveAspectRatio: "none" }, host);
  return { svg, w, h, m, iw: w - m.l - m.r, ih: h - m.t - m.b };
}

function yAxis(f, scale, fmt) {
  const { max, step } = scale;
  const g = el("g", { class: "axis" }, f.svg);
  const n = Math.round(max / step);
  for (let i = 0; i <= n; i++) {
    const v = step * i, y = f.m.t + f.ih - (v / max) * f.ih;
    el("line", { x1: f.m.l, x2: f.m.l + f.iw, y1: y, y2: y, class: i === 0 ? "base" : "gridl" }, g);
    const t = el("text", { x: f.m.l - 8, y: y + 4, "text-anchor": "end" }, g);
    t.textContent = fmt(v);
  }
}

/* Lijngrafiek met kruisdraad. series: [{name,color,values:[number|null]}], x: [timestamps] */
function lineChart(host, { x, series, x0, x1, yFmt, xTickFmt, xTicks, tooltip }) {
  const f = chartFrame(host);
  const allY = series.flatMap((s) => s.values.filter((v) => v != null));
  if (!x.length || !allY.length) {
    const t = el("text", { x: f.w / 2, y: f.h / 2, "text-anchor": "middle", class: "empty" }, f.svg);
    t.textContent = "Nog geen gegevens voor deze dag";
    return;
  }
  const scale = niceScale(Math.max(...allY) * 1.02);
  const max = scale.max;
  yAxis(f, scale, yFmt);
  const sx = (t) => f.m.l + ((t - x0) / (x1 - x0)) * f.iw;
  const sy = (v) => f.m.t + f.ih - (v / max) * f.ih;
  const gx = el("g", { class: "axis" }, f.svg);
  for (const t of xTicks) {
    const tx = el("text", { x: sx(t), y: f.h - 6, "text-anchor": "middle" }, gx);
    tx.textContent = xTickFmt(t);
  }
  const labels = [];
  for (const s of series) {
    let d = "", pen = false, lastPt = null;
    s.values.forEach((v, i) => {
      if (v == null) { pen = false; return; }
      d += `${pen ? "L" : "M"}${sx(x[i]).toFixed(1)} ${sy(v).toFixed(1)}`;
      pen = true;
      lastPt = [sx(x[i]), sy(v)];
    });
    el("path", { d, fill: "none", stroke: s.color, "stroke-width": 2, "stroke-linejoin": "round", "stroke-linecap": "round", "vector-effect": "non-scaling-stroke", ...(s.dash ? { "stroke-dasharray": "6 4" } : {}) }, f.svg);
    if (lastPt) labels.push({ y: lastPt[1], x: lastPt[0], s });
  }
  // directe labels aan het eind van elke lijn, botsingen voorkomen
  labels.sort((a, b) => a.y - b.y);
  for (let i = 1; i < labels.length; i++) if (labels[i].y - labels[i - 1].y < 15) labels[i].y = labels[i - 1].y + 15;
  // en niet door de tijdas heen: van onderen af weer omhoog schuiven
  let floor = f.m.t + f.ih - 6;
  for (let i = labels.length - 1; i >= 0; i--) { labels[i].y = Math.min(labels[i].y, floor); floor = labels[i].y - 15; }
  for (const l of labels) {
    if (l.x > f.m.l + f.iw - 70) continue; // dag bijna vol: legenda volstaat
    const t = el("text", { x: l.x + 6, y: l.y + 4, class: "dlabel" }, f.svg);
    t.textContent = l.s.name;
  }

  const cross = el("line", { y1: f.m.t, y2: f.m.t + f.ih, class: "crosshair", visibility: "hidden" }, f.svg);
  const dots = series.map((s) => el("circle", { r: 4.5, fill: s.color, stroke: "var(--surface)", "stroke-width": 2, visibility: "hidden" }, f.svg));
  const hit = el("rect", { x: f.m.l, y: f.m.t, width: f.iw, height: f.ih, fill: "transparent" }, f.svg);
  const move = (ev) => {
    const r = f.svg.getBoundingClientRect();
    const px = ((ev.clientX - r.left) / r.width) * f.w;
    const t = x0 + ((px - f.m.l) / f.iw) * (x1 - x0);
    let best = 0;
    for (let i = 1; i < x.length; i++) if (Math.abs(x[i] - t) < Math.abs(x[best] - t)) best = i;
    const cx = sx(x[best]);
    cross.setAttribute("x1", cx); cross.setAttribute("x2", cx); cross.setAttribute("visibility", "visible");
    series.forEach((s, k) => {
      const v = s.values[best];
      dots[k].setAttribute("visibility", v == null ? "hidden" : "visible");
      if (v != null) { dots[k].setAttribute("cx", cx); dots[k].setAttribute("cy", sy(v)); }
    });
    showTip(tooltip(best), ev.clientX, ev.clientY);
  };
  hit.addEventListener("pointermove", move);
  hit.addEventListener("pointerdown", move);
  hit.addEventListener("pointerleave", (ev) => { if (ev.pointerType !== "mouse") return; hideTip(); cross.setAttribute("visibility", "hidden"); dots.forEach((d) => d.setAttribute("visibility", "hidden")); });
}

/* Gegroepeerde staafgrafiek. series: [{name,color,values}] */
function barChart(host, { n, series, tick, tickEvery = 1, yFmt, tooltip }) {
  const f = chartFrame(host);
  const all = series.flatMap((s) => s.values.filter((v) => v != null));
  if (!all.length || Math.max(...all) <= 0) {
    const t = el("text", { x: f.w / 2, y: f.h / 2, "text-anchor": "middle", class: "empty" }, f.svg);
    t.textContent = "Geen gegevens in deze periode";
    return;
  }
  const scale = niceScale(Math.max(...all) * 1.02);
  const max = scale.max;
  yAxis(f, scale, yFmt);
  const slot = f.iw / n;
  const groupW = Math.min(slot * 0.78, 64);
  const gap = 2;
  const bw = Math.max((groupW - gap * (series.length - 1)) / series.length, 1.5);
  const sy = (v) => f.m.t + f.ih - (v / max) * f.ih;
  const gx = el("g", { class: "axis" }, f.svg);
  const bars = el("g", {}, f.svg);
  for (let i = 0; i < n; i++) {
    const cx = f.m.l + slot * i + slot / 2;
    if (i % tickEvery === 0) {
      const t = el("text", { x: cx, y: f.h - 6, "text-anchor": "middle" }, gx);
      t.textContent = tick(i);
    }
    series.forEach((s, k) => {
      const v = s.values[i];
      if (!v || v <= 0) return;
      const x = cx - groupW / 2 + k * (bw + gap);
      const y = sy(v), h = f.m.t + f.ih - y;
      const r = Math.min(4, bw / 2, h);
      el("path", { d: `M${x} ${y + h}V${y + r}q0 -${r} ${r} -${r}h${bw - 2 * r}q${r} 0 ${r} ${r}V${y + h}Z`, fill: s.color }, bars);
    });
  }
  // Eén aanraakvlak over de hele grafiek, bovenop de staven: zo valt er bij hoveren of
  // met een vinger schuiven nooit een gat, ook niet boven op een staaf.
  const band = el("rect", { y: f.m.t, width: slot, height: f.ih, fill: "var(--grid-line)", "fill-opacity": ".6", visibility: "hidden" }, f.svg);
  f.svg.insertBefore(band, bars);
  const hit = el("rect", { x: f.m.l, y: f.m.t, width: f.iw, height: f.ih, fill: "transparent" }, f.svg);
  const show = (ev) => {
    const r = f.svg.getBoundingClientRect();
    const px = ((ev.clientX - r.left) / r.width) * f.w;
    const i = Math.max(0, Math.min(n - 1, Math.floor((px - f.m.l) / slot)));
    band.setAttribute("x", f.m.l + slot * i);
    band.setAttribute("visibility", "visible");
    showTip(tooltip(i), ev.clientX, ev.clientY);
  };
  hit.addEventListener("pointermove", show);
  hit.addEventListener("pointerdown", show);
  hit.addEventListener("pointerleave", (ev) => { if (ev.pointerType !== "mouse") return; band.setAttribute("visibility", "hidden"); hideTip(); });
}

function legend(host, items, box = false) {
  host.innerHTML = items.map(([name, color, dash]) => `<span><i class="${box ? "box" : dash ? "dash" : ""}" style="--c:${color}"></i>${name}</span>`).join("");
}

/* ================= live ================= */
let live = null;

function setFlow(id, watts, reverse) {
  const p = $(`#f-${id}`);
  const on = watts != null && watts > 15;
  p.classList.toggle("on", on);
  p.classList.toggle("rev", !!reverse);
  if (on) {
    const kw = watts / 1000;
    p.style.animationDuration = `${Math.max(0.35, 2.4 - kw * 0.55).toFixed(2)}s`;
    p.style.strokeWidth = `${(4 + Math.min(kw, 3) * 1.6).toFixed(1)}`;
  }
}

// Waar de batterij mee laadt. Komt het van allebei, of weten we het niet, dan staat er niets.
function chargeSource(n) {
  if (n.grid_w == null || n.solar_w == null || n.house_w == null) return "";
  const spare = n.solar_w - n.house_w;
  return spare <= 25 ? " van het net" : n.grid_w <= 25 ? " zonnestroom" : "";
}

function renderLive(d) {
  live = d;
  const n = d.now;
  $("#siteName").textContent = d.site_name && d.site_name !== "Thuis" ? d.site_name : "";
  document.title = $("#siteName").textContent ? `${APP_NAME} ${$("#siteName").textContent}` : APP_NAME;
  $("#demoNote").hidden = !d.demo;

  const anyOnline = Object.values(d.sources).some((s) => s.configured && s.online);
  const pulse = $("#pulse");
  pulse.className = "pulse " + (anyOnline ? "live" : "stale");
  $("#pulseText").textContent = anyOnline
    ? `Live, bijgewerkt om ${new Date().toLocaleTimeString("nl-NL", { hour: "2-digit", minute: "2-digit", second: "2-digit" })}`
    : "Geen verbinding met de apparaten";

  // schema
  $("#v-sun").textContent = fmtW(n.solar_w);
  $("#v-grid").textContent = n.grid_w == null ? "–" : `${fmtW(n.grid_w)} ${n.grid_w < -15 ? "terug" : n.grid_w > 15 ? "af" : ""}`.trim();
  $("#v-house").textContent = fmtW(n.house_w);
  // Net als bij de andere bolletjes staat het vermogen groot; daaronder wat hij doet en hoe vol hij is.
  const bw = n.battery_w == null || Math.abs(n.battery_w) > 25 ? n.battery_w : 0;
  const full = n.soc == null ? "" : `${pct(n.soc)} vol`;
  $("#v-batt").textContent = !n.battery_configured ? "uit" : fmtW(bw);
  $("#v-battSub").textContent = !n.battery_configured || n.battery_w == null ? ""
    : [bw > 0 ? "laadt" : bw < 0 ? "levert" : "", full].filter(Boolean).join(", ");
  $("#v-hp").textContent = fmtW(n.heatpump_w);
  const hasAc = !!n.aircon_configured;
  const flow = $("#flow");
  if (flow.classList.contains("no-ac") === hasAc) {
    flow.classList.toggle("no-ac", !hasAc);
    flow.setAttribute("viewBox", hasAc ? "0 0 380 372" : "0 0 380 330");
  }
  $("#acTab").hidden = !(hasAc || n.heating_configured || n.heatpump_w != null);
  if (hasAc !== curveHasAc && curveData) drawCurve();
  $(".tabs").classList.toggle("five", hasAc);
  if (hasAc) {
    $("#v-ac").textContent = n.aircon_w == null ? "–" : n.aircon_on ? `≈ ${fmtW(n.aircon_w)}` : "uit";
    setFlow("ac", n.aircon_w, false);
  }
  setFlow("sun", n.solar_w, false);
  setFlow("grid", n.grid_w == null ? null : Math.abs(n.grid_w), n.grid_w < 0);
  setFlow("batt", n.battery_w == null ? null : Math.abs(n.battery_w), n.battery_w < 0);
  setFlow("hp", n.heatpump_w, false);
  const fill = $("#battFill");
  const h = n.soc == null ? 0 : (Math.max(0, Math.min(100, n.soc)) / 100) * 21;
  fill.setAttribute("height", h.toFixed(1));
  fill.setAttribute("y", (10 - h).toFixed(1));

  // verhaal
  const s = [];
  const li = (c, html) => s.push(`<li style="--c:${c}"><span>${html}</span></li>`);
  if (n.solar_w == null) li(COLORS.sun, "Geen gegevens van de zonnepanelen.");
  else if (n.solar_w < 15) li(COLORS.sun, "De zonnepanelen leveren nu niets.");
  else li(COLORS.sun, `De zon levert <strong>${fmtW(n.solar_w)}</strong>.`);
  if (n.house_w == null) li(COLORS.house, `Het verbruik van het huis is nu onbekend${n.battery_configured && n.battery_w == null ? ", omdat de batterij niet antwoordt" : ""}.`);
  else {
    const parts = [];
    if (n.heatpump_w > 30) parts.push(`de warmtepomp <strong>${fmtW(n.heatpump_w)}</strong>`);
    if (n.aircon_w > 30) parts.push(`de airco's ongeveer <strong>${fmtW(n.aircon_w)}</strong>`);
    li(COLORS.house, `Het huis gebruikt <strong>${fmtW(n.house_w)}</strong>${parts.length ? `, waarvan ${parts.join(" en ")}` : ""}.`);
  }
  for (const r of (n.heating_rooms || []).slice(0, 2)) {
    if (r.room_temp == null) continue;
    const set = r.on && r.target != null ? ` (ingesteld op ${nl1.format(r.target)} °C${r.heating_pct > 0 ? ", verwarmt" : ""})` : r.on ? "" : " (verwarming uit)";
    li(COLORS.hp, `${esc(r.name)}: <strong>${nl1.format(r.room_temp)} °C</strong>${set}. <a href="#klimaat">Opwarmen</a>`);
  }
  if (hasAc && n.aircon_on != null) {
    li(COLORS.ac, n.aircon_on ? `${n.aircon_on === 1 ? "Er staat 1 airco aan" : `Er staan ${n.aircon_on} airco's aan`}. <a href="#klimaat">Bedienen</a>` : `Alle airco's staan uit. <a href="#klimaat">Bedienen</a>`);
  }
  if (!n.battery_configured) { /* batterij niet in gebruik */ }
  else if (n.battery_w == null) li(COLORS.batt, "Geen gegevens van de thuisbatterij.");
  else if (n.battery_w > 25) li(COLORS.batt, `De batterij laadt op met <strong>${fmtW(n.battery_w)}</strong>${chargeSource(n)} en is <strong>${pct(n.soc)}</strong> vol.`);
  else if (n.battery_w < -25) li(COLORS.batt, `De batterij levert <strong>${fmtW(n.battery_w)}</strong>${n.grid_w < -25 ? "" : " aan het huis"} en is nog <strong>${pct(n.soc)}</strong> vol.`);
  else li(COLORS.batt, `De batterij staat stil en is <strong>${pct(n.soc)}</strong> vol.`);
  if (n.grid_w == null) li(COLORS.grid, "Geen gegevens van de slimme meter.");
  else if (n.grid_w > 25) li(COLORS.grid, `Je neemt <strong>${fmtW(n.grid_w)}</strong> af van het net.`);
  else if (n.grid_w < -25) li(COLORS.grid, `Je levert <strong>${fmtW(n.grid_w)}</strong> terug aan het net.`);
  else li(COLORS.grid, "Er gaat bijna niets van of naar het net.");
  const pn = d.price && d.price.now;
  if (pn) {
    const lvl = pn.level ? `, ${pn.level} voor vandaag` : "";
    li("var(--ink)", `Stroom kost nu <strong>${cent(pn.all_in)}</strong> per kWh${lvl}. ${pn.export < 0 ? `Terugleveren kost <strong>${cent(-pn.export)}</strong>.` : `Terugleveren levert <strong>${cent(pn.export)}</strong> op.`}`);
  }
  $("#story").innerHTML = s.join("");
  renderPriceTips(d.price, d.price_error);

  const hp = n.heatpump || {};
  const parts = [];
  if (hp.supply_temperature != null) parts.push(`aanvoer ${nl1.format(hp.supply_temperature)} °C`);
  if (hp.outdoor_temperature != null) parts.push(`buiten ${nl1.format(hp.outdoor_temperature)} °C`);
  // Onder ~300 W draait alleen de circulatiepomp; de "warmte" is dan nawarmte uit de leidingen
  // en een rendement zegt niets. Boven 8× is de cloudwaarde van stroom of warmte niet van hetzelfde moment.
  const HP_COMPRESSOR_W = 300, COP_MAX = 8;
  if (n.heatpump_w != null && n.heatpump_w < HP_COMPRESSOR_W) {
    parts.push("compressor staat uit");
  } else if (hp.heat_output_w > 50 && n.heatpump_w >= HP_COMPRESSOR_W) {
    const cop = hp.heat_output_w / n.heatpump_w;
    parts.push(`maakt ${fmtW(hp.heat_output_w)} warmte` + (cop >= 1 && cop <= COP_MAX ? ` (rendement ${nl1.format(cop)}×)` : ""));
  }
  if (Number(hp.fault_code) > 0) parts.push(`storingscode ${esc(hp.fault_code)} (zie de MyDeWarmte-app)`);
  $("#hpDetail").textContent = parts.length ? `Warmtepomp: ${parts.join(", ")}.` : "";

  // vandaag
  const t = d.today;
  const tile = (k, c, v, sub = "", hero = false) =>
    `<div class="tile${hero ? " hero" : ""}"><div class="k">${c ? `<i style="--c:${c}"></i>` : ""}${k}</div><div class="v">${v}</div>${sub ? `<div class="s">${sub}</div>` : ""}</div>`;
  const kwh = (wh) => `${fmtKwh(wh, false)}<small>kWh</small>`;
  $("#today").innerHTML = [
    tile("Zelf voorzien", "", t.self_sufficiency == null ? "–" : `${nl0.format(t.self_sufficiency)}<small>%</small>`, "van het verbruik kwam van eigen zon", true),
    tile("Opgewekt", COLORS.sun, kwh(t.solar_wh)),
    tile("Verbruikt", COLORS.house, kwh(t.house_wh), [hasAc && t.aircon_wh >= 50 ? `waarvan airco's ≈ ${fmtKwh(t.aircon_wh)}` : "", t.charge_wh >= 50 ? "laden van de batterij telt niet mee" : ""].filter(Boolean).join("; ")),
    tile("Warmtepomp", COLORS.hp, kwh(t.heatpump_wh)),
    tile("Van het net", COLORS.grid, kwh(t.import_wh), t.grid_to_batt_wh >= 50 ? `waarvan ${fmtKwh(t.grid_to_batt_wh)} in de batterij` : ""),
    tile("Teruggeleverd", COLORS.grid, kwh(t.export_wh)),
    n.battery_configured
      ? tile("Batterij geladen", COLORS.batt, kwh(t.charge_wh), `ontladen ${fmtKwh(t.discharge_wh)}`)
      : tile("Batterij", COLORS.batt, "uit", "niet aangesloten"),
  ].join("");

  // euro's vandaag
  const money = $("#todayMoney");
  money.hidden = t.net_cost == null;
  if (t.net_cost != null) {
    const before = localDate() < d.contract_start;
    money.innerHTML = [
      tile("Kosten vandaag", "", eur(t.net_cost), "afname min teruglevering"),
      tile("Stroom van het net", COLORS.grid, eur(t.cost_import)),
      tile("Teruglevering", COLORS.sun, eur(t.revenue_export)),
      tile("Gemiddeld betaald", COLORS.grid, t.import_wh > 100 ? cent(t.cost_import / (t.import_wh / 1000)) : "–",
        d.price && d.price.today_avg != null ? `per kWh van het net; daggemiddelde ${cent(d.price.today_avg)}` : "per kWh van het net"),
    ].join("") + (before ? `<div class="money-note">Indicatie met de prijzen van Frank Energie. Tot ${dayName(d.contract_start, { day: "numeric", month: "long", year: "numeric" })} geldt nog het oude contract met salderen.</div>` : `<div class="money-note">Zonder vaste kosten, netbeheerkosten en de jaarlijkse vermindering energiebelasting.</div>`);
  }

  // meldingen
  const alerts = d.open_alerts || [];
  $("#panelBadge").hidden = !alerts.length;
  $("#panelBadge").textContent = alerts.length;
  // Wegklikken geldt per melding: een nieuwe melding verschijnt weer. Het rode bolletje bij
  // Zonnepanelen blijft staan zolang de melding open is.
  const shown = alerts.filter((a) => !dismissedAlerts().includes(alertKey(a)));
  const strip = $("#alertStrip");
  strip.hidden = !shown.length || location.hash === "#panelen";
  if (shown.length) {
    strip.className = "alert-strip verdict bad";
    const one = shown[0];
    const deadOne = shown.length === 1 && one.deviation != null && one.deviation <= -75;
    strip.innerHTML = `${warnIcon()}<div><h2>${shown.length === 1 ? `Zonnepaneel ${esc(one.name)} ${deadOne ? "levert (bijna) niets op" : "levert te weinig op"}` : `${shown.length} zonnepanelen leveren te weinig op`}</h2><p><a href="#panelen">Bekijk de panelen</a></p></div><button class="close" aria-label="Melding wegklikken" title="Wegklikken">×</button>`;
    strip.querySelector(".close").onclick = () => {
      saveDismissed([...dismissedAlerts(), ...shown.map(alertKey)]);
      strip.hidden = true;
    };
  }
  renderPriceStrip(d.price);

  // bronnen
  const names = { grid: "Slimme meter", battery: "Thuisbatterij", solar: "Zonnepanelen", heatpump: "Warmtepomp", aircon: "Airco's", heating: "Verwarming" };
  $("#sources").innerHTML = Object.entries(d.sources)
    .map(([k, src]) => {
      const asleep = k === "solar" && d.solar_asleep;
      const cls = !src.configured || asleep ? "" : src.online ? "ok" : "down";
      const txt = !src.configured ? "niet ingesteld" : asleep ? "slaapt tot het licht wordt" : src.online ? (src.mode ? `verbonden via ${src.mode}` : "verbonden") : "geen verbinding";
      return `<li class="${cls}" title="${esc(src.error || "")}"><span class="st"></span>${names[k]}: ${txt}</li>`;
    })
    .join("");
}

// Versie van deze pagina; de server geeft de zijne mee, zodat een app die lang openstaat zich bijwerkt.
const PAGE_VERSION = new URL(document.currentScript.src).searchParams.get("v");
function updateIfNeeded(version) {
  if (!version || !PAGE_VERSION || version === PAGE_VERSION) return;
  try {
    if (sessionStorage.getItem("updatedTo") === version) return;  // één keer proberen, nooit blijven herladen
    sessionStorage.setItem("updatedTo", version);
  } catch { return; }
  location.reload();
}

async function pollLive(returned = false) {
  try {
    const r = await fetch("/api/live", { cache: "no-store" });
    if (!r.ok) throw new Error(`${r.status}`);
    const d = await r.json();
    const saved = r.headers.get("X-Opgeslagen") === "1";  // geen verbinding: de laatst bewaarde stand (sw.js)
    if (returned && !saved) updateIfNeeded(d.version);
    renderLive(d);
    if (saved) {
      $("#pulse").className = "pulse stale";
      $("#pulseText").textContent = `Geen verbinding, dit is de stand van ${when(d.now.ts)}`;
    }
  } catch (e) {
    $("#pulse").className = "pulse stale";
    $("#pulseText").textContent = `Geen verbinding met ${APP_NAME}`;
  }
}

let curveData = null;
let curveHasAc = false;
async function loadCurve() {
  curveData = await getJSON("/api/curve");
  drawCurve();
}
function drawCurve() {
  if (!curveData) return;
  curveHasAc = drawDayCurve(curveData, $("#curveChart"), $("#curveLegend"));
}
// Lijngrafiek per 5 minuten van één dag: vandaag op Nu, elke dag in Geschiedenis.
// Geeft terug of de airco-lijn getoond is.
function drawDayCurve(data, chartEl, legendEl) {
  const day = data.day;
  const x0 = new Date(day + "T00:00:00").getTime() / 1000;
  const x1 = x0 + 86400;
  const pts = data.points;
  const x = pts.map((p) => p.ts);
  const kw = (k) => pts.map((p) => (p[k] == null ? null : Math.max(p[k], 0) / 1000));
  const hasAc = !!(live && live.now.aircon_configured) || pts.some((p) => p.aircon_w > 0);
  // Volgorde bewust: de airco (teal) staat niet naast de warmtepomp (roze), en is gestippeld
  // omdat die twee kleuren voor kleurenblinden op elkaar lijken.
  const series = [
    { name: "Zon", color: COLORS.sun, values: kw("solar_w") },
    ...(hasAc ? [{ name: "Airco's (geschat)", color: COLORS.ac, values: kw("aircon_w"), dash: true }] : []),
    { name: "Verbruik huis", color: COLORS.house, values: kw("house_w") },
    { name: "Warmtepomp", color: COLORS.hp, values: kw("heatpump_w") },
  ];
  legend(legendEl, series.map((s) => [s.name, s.color, s.dash]));
  lineChart(chartEl, {
    x, series, x0, x1,
    yFmt: (v) => (Number.isInteger(v) ? nl0.format(v) : nl1.format(v)),
    xTicks: (chartEl.clientWidth < 560 ? [0, 6, 12, 18, 24] : [0, 3, 6, 9, 12, 15, 18, 21, 24]).map((h) => x0 + h * 3600),
    xTickFmt: (t) => `${Math.round((t - x0) / 3600)}:00`,
    tooltip: (i) => {
      const p = pts[i];
      const tm = new Date(p.ts * 1000).toLocaleTimeString("nl-NL", { hour: "2-digit", minute: "2-digit" });
      return `<b>${tm}</b>` +
        tipRow(COLORS.sun, "Zon", fmtW(p.solar_w)) +
        tipRow(COLORS.house, "Verbruik huis", fmtW(p.house_w)) +
        tipRow(COLORS.hp, "Warmtepomp", fmtW(p.heatpump_w)) +
        (hasAc ? tipRow(COLORS.ac, "Airco's (geschat)", fmtW(p.aircon_w)) : "") +
        `<div class="sep"></div>` +
        tipRow(COLORS.grid, p.grid_w < 0 ? "Terug naar net" : "Van het net", fmtW(p.grid_w)) +
        tipRow(COLORS.batt, p.battery_w < 0 ? "Batterij levert" : "Batterij laadt", fmtW(p.battery_w)) +
        tipRow(COLORS.batt, "Batterij vol", pct(p.soc));
    },
  });
  return hasAc;
}

/* ================= meldingen wegklikken ================= */
const alertKey = (a) => `${a.serial}:${a.opened_day}`;
function dismissedAlerts() {
  try { return JSON.parse(localStorage.getItem("dismissedAlerts") || "[]"); } catch { return []; }
}
function saveDismissed(keys) {
  try { localStorage.setItem("dismissedAlerts", JSON.stringify([...new Set(keys)].slice(-50))); } catch { /* privémodus */ }
}

/* ================= prijzen ================= */
// Bovenaan Nu en Klimaat: in één oogopslag het goedkoopste moment.
function renderPriceStrip(p) {
  const strip = $("#priceStrip");
  const view = (location.hash || "#nu").slice(1);
  const b = p && p.cheapest_2h;
  strip.hidden = !b || !["nu", "klimaat", "airco", ""].includes(view);
  if (strip.hidden) return;
  const neg = (p.negative || [])[0];
  const now = p.now;
  const cheapNow = now && b.start * 1000 <= Date.now() && Date.now() < b.end * 1000;
  const main = neg
    ? `<strong>Negatieve prijs ${dayWord(neg.start)} ${clock(neg.start)} tot ${clock(neg.end)}</strong><span>terugleveren kost dan geld; zet dan juist de vaatwasser of wasmachine aan</span>`
    : cheapNow
      ? `<strong>Nu is het goedkoopste moment, tot ${clock(b.end)}</strong><span>gemiddeld ${cent(b.avg)} per kWh</span>`
      : `<strong>Goedkoopst: ${dayWord(b.start)} ${clock(b.start)} tot ${clock(b.end)}</strong><span>gemiddeld ${cent(b.avg)} per kWh</span>`;
  const nowTxt = now ? `<em class="lvl ${now.level || ""}">Nu ${cent(now.all_in)}${now.level ? `, ${now.level}` : ""}</em>` : "";
  strip.innerHTML = `${tipIcon.clock}<div>${main}</div>${nowTxt}`;
}

/* ================= prijzen (kaart) ================= */
const tipIcon = {
  clock: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>`,
  up: `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 17l6-6 4 4 6-7"/><path d="M15 8h5v5"/></svg>`,
};

function renderPriceTips(p, error) {
  const card = $("#priceCard");
  const wasHidden = card.hidden;
  card.hidden = !p && !error;
  if (!p) {
    if (error) $("#priceTips").innerHTML = `<li class="warn">${warnIcon()}<span>De stroomprijzen konden niet worden opgehaald: ${esc(error)}</span></li>`;
    return;
  }
  if (wasHidden) drawPrices();
  const tips = [];
  for (const w of p.negative || []) {
    tips.push(`<li class="warn">${warnIcon()}<span><strong>Negatieve prijs ${dayWord(w.start)} ${clock(w.start)} tot ${clock(w.end)}.</strong> Terugleveren kost dan geld (tot ${cent(-w.min_export)} per kWh); stroom gebruiken is dan juist gunstig.</span></li>`);
  }
  if (p.cheapest_2h) {
    const b = p.cheapest_2h;
    tips.push(`<li>${tipIcon.clock}<span>Goedkoopste 2 uur voor de wasmachine of vaatwasser (de nacht telt niet mee): <strong>${dayWord(b.start)} ${clock(b.start)} tot ${clock(b.end)}</strong>, gemiddeld ${cent(b.avg)}.</span></li>`);
  }
  if (p.next_high) {
    tips.push(`<li>${tipIcon.up}<span>Duurste moment van de rest van vandaag: <strong>${clock(p.next_high.ts)}</strong>, ${cent(p.next_high.all_in)}. Dan liever geen grote verbruikers aan.</span></li>`);
  }
  if (!p.has_tomorrow) tips.push(`<li>${infoIcon()}<span>De prijzen voor morgen komen rond 13:00 binnen.</span></li>`);
  $("#priceTips").innerHTML = tips.join("");
}

let priceData = null;
async function loadPrices() {
  priceData = await getJSON("/api/prices");
  drawPrices();
}

function drawPrices() {
  const host = $("#priceChart");
  if (!priceData || $("#priceCard").hidden) return;
  const rows = priceData.prices;
  const batt = rows.length ? battChart() : null;
  host.classList.toggle("with-batt", !!batt);
  $("#priceTitle").textContent = batt ? "Stroomprijs en batterij" : "Stroomprijs vandaag en morgen";
  legend($("#priceLegend"), [["Afnameprijs", "var(--grid)"], ["Terugleverprijs", "var(--sun)"]]);
  renderPriceBatt(batt);
  const f = chartFrame(host);
  const bottom = f.m.t + f.ih;  // onderkant van alles; de prijzen krijgen het bovenste deel
  if (batt) f.ih -= BATT_PANEL;
  if (!rows.length) {
    const t = el("text", { x: f.w / 2, y: f.h / 2, "text-anchor": "middle", class: "empty" }, f.svg);
    t.textContent = priceData.error ? "Prijzen ophalen lukt niet" : "Nog geen prijzen";
    return;
  }
  const last = rows[rows.length - 1].ts + 900;
  const x0 = priceData.start, x1 = Math.max(last, x0 + 86400);
  const hi = Math.max(...rows.map((r) => r.all_in)) * 100;
  const lo = Math.min(0, ...rows.map((r) => r.export)) * 100;
  const sc = niceScale(hi - lo);
  let step = sc.step;
  const yMin = lo < 0 ? -Math.ceil(-lo / step) * step : 0;
  const yMax = Math.ceil(hi / step) * step;
  const sx = (t) => f.m.l + ((t - x0) / (x1 - x0)) * f.iw;
  const sy = (v) => f.m.t + f.ih - ((v - yMin) / (yMax - yMin)) * f.ih;
  const ga = el("g", { class: "axis" }, f.svg);
  for (let v = yMin; v <= yMax + 1e-9; v += step) {
    el("line", { x1: f.m.l, x2: f.m.l + f.iw, y1: sy(v), y2: sy(v), class: Math.abs(v) < 1e-9 ? "base" : "gridl" }, ga);
    const t = el("text", { x: f.m.l - 8, y: sy(v) + 4, "text-anchor": "end" }, ga);
    t.textContent = nl0.format(v);
  }
  const narrow = host.clientWidth < 560;
  for (let h = 0; h * 3600 <= x1 - x0; h += narrow ? 12 : 3) {
    const t = el("text", { x: sx(x0 + h * 3600), y: f.h - 6, "text-anchor": "middle" }, ga);
    t.textContent = `${h % 24}:00`;
  }
  // scheiding vandaag/morgen
  const mid = x0 + 86400;
  if (x1 > mid) {
    el("line", { x1: sx(mid), x2: sx(mid), y1: f.m.t, y2: bottom, class: "daysep" }, f.svg);
    const t = el("text", { x: sx(mid) + 6, y: f.m.t + 12, class: "daylabel" }, f.svg);
    t.textContent = "morgen";
  }
  const now = Date.now() / 1000;
  const bw = Math.max(f.iw / ((x1 - x0) / 900) - 1, 1);
  const g = el("g", {}, f.svg);
  for (const r of rows) {
    const v = r.all_in * 100, y0 = sy(0), y = sy(v);
    el("rect", { x: sx(r.ts) + 0.5, y: Math.min(y, y0), width: bw, height: Math.max(Math.abs(y0 - y), 1), fill: "var(--grid)", "fill-opacity": r.ts + 900 < now ? 0.35 : 0.9 }, g);
  }
  let d = "";
  rows.forEach((r, i) => { d += `${i ? "L" : "M"}${(sx(r.ts) + bw / 2).toFixed(1)} ${sy(r.export * 100).toFixed(1)}`; });
  el("path", { d, fill: "none", stroke: "var(--sun)", "stroke-width": 2, "stroke-linejoin": "round" }, f.svg);
  if (now >= x0 && now <= x1) {
    el("line", { x1: sx(now), x2: sx(now), y1: f.m.t, y2: bottom, class: "nowline" }, f.svg);
    const t = el("text", { x: sx(now), y: f.m.t - 2, "text-anchor": "middle", class: "nowlabel" }, f.svg);
    t.textContent = "nu";
  }
  if (batt) drawBattPanel(f, batt, sx, bottom, x1);
  const hl = el("rect", { y: f.m.t, height: bottom - f.m.t, width: bw + 2, fill: "var(--ink)", "fill-opacity": 0.08, visibility: "hidden" }, f.svg);
  const hit = el("rect", { x: f.m.l, y: f.m.t, width: f.iw, height: bottom - f.m.t, fill: "transparent" }, f.svg);
  const move = (ev) => {
    const r0 = f.svg.getBoundingClientRect();
    const t = x0 + (((ev.clientX - r0.left) / r0.width) * f.w - f.m.l) / f.iw * (x1 - x0);
    const r = rows.find((x) => t >= x.ts && t < x.ts + 900);
    if (!r) { hl.setAttribute("visibility", "hidden"); hideTip(); return; }
    hl.setAttribute("x", sx(r.ts) - 0.5); hl.setAttribute("visibility", "visible");
    showTip(`<b>${dayWord(r.ts)} ${clock(r.ts)} – ${clock(r.ts + 900)}</b>` +
      tipRow("var(--grid)", "Afname kost", cent(r.all_in)) +
      tipRow("var(--sun)", r.export < 0 ? "Terugleveren kost" : "Terugleveren levert", cent(Math.abs(r.export))) + battTip(batt, r.ts), ev.clientX, ev.clientY);
  };
  hit.addEventListener("pointermove", move);
  hit.addEventListener("pointerdown", move);
  hit.addEventListener("pointerleave", (ev) => { if (ev.pointerType !== "mouse") return; hl.setAttribute("visibility", "hidden"); hideTip(); });
}

/* ================= batterij onder de stroomprijs ================= */
// De batterij krijgt een eigen vak onder de prijzen, op dezelfde tijdlijn: procenten en centen passen niet op één as.
const BATT_PANEL = 158;
const BATT_DOES = {
  net: { label: "Laadt van het net", color: "var(--grid)" },
  zon: { label: "Laadt zonnestroom", color: "var(--sun)" },
  levert: { label: "Levert aan het huis", color: "var(--batt)" },
};
const battBox = { data: null, busy: false, msg: "" };

function battChart() {
  const d = battBox.data, c = d && d.chart;
  return c && (c.past.length || c.plan.length) ? { ...c, mode: d.mode } : null;
}

function renderPriceBatt(c) {
  $("#priceBatt").hidden = !c;
  if (!c) return;
  const trial = c.mode === "proef", plan = c.plan.length > 0;
  const used = new Set([...c.past, ...c.plan].map((q) => q.does));
  legend($("#priceBattLegend"), [["Gemeten", COLORS.batt], ...(plan ? [[trial ? "Ons plan (proef)" : "Verwacht", COLORS.batt, true]] : [])]);
  $("#priceBattLegend").insertAdjacentHTML("beforeend", Object.entries(BATT_DOES).filter(([k]) => used.has(k))
    .map(([, v]) => `<span><i class="box" style="--c:${v.color}"></i>${v.label}</span>`).join(""));
  $("#priceBattNote").textContent = !plan ? ""
    : trial ? `De stippellijn is wat ${APP_NAME} zou doen. De batterij wordt nu nog door zijn eigen app gestuurd en kan dus iets anders doen.`
      : "De stippellijn is een verwachting. Die verandert mee met de zon en het verbruik.";
  $("#priceBattNote").hidden = !plan;
  const tile = (day, v, sub) => `<div class="tile"><div class="k">${day}</div><div class="v">${eur(Math.abs(v))}</div><div class="s">${v < 0 ? "extra kosten" : "bespaard"}${sub}</div></div>`;
  const who = trial ? " met ons plan" : "";
  const tiles = [
    ...(c.saved_today == null ? [] : [tile("Vandaag tot nu toe", c.saved_today, ", gemeten")]),
    ...c.savings.filter((s) => Math.abs(s.saved) >= 0.01).map((s) => tile(dayWord(s.start) === "vandaag" ? "Rest van vandaag" : dayWord(s.start).replace(/^./, (x) => x.toUpperCase()), s.saved, `${who}, verwacht`)),
  ];
  $("#priceBattTiles").hidden = !tiles.length;
  $("#priceBattTiles").innerHTML = tiles.join("");
  $("#priceBattFrom").hidden = !!tiles.length || !c.savings_from;
  $("#priceBattFrom").textContent = c.savings_from
    ? `Vanaf ${dayName(c.savings_from, { day: "numeric", month: "long" })}, met het nieuwe contract, staat hier ook wat de batterij per dag bespaart.` : "";
}

/* Toppen en dalen van het laadniveau: alleen waar de lijn echt omkeert, niet bij elk rimpeltje. */
function turningPoints(pts, min = 8) {
  const out = [];
  let hi = 0, lo = 0, dir = 0;
  for (let i = 1; i < pts.length; i++) {
    if (pts[i].soc > pts[hi].soc) hi = i;
    if (pts[i].soc <= pts[lo].soc) lo = dir < 0 && pts[i].soc === pts[lo].soc ? lo : i;
    if (dir >= 0 && pts[hi].soc - pts[i].soc >= min) { out.push({ ...pts[hi], top: true }); dir = -1; lo = i; }
    else if (dir <= 0 && pts[i].soc - pts[lo].soc >= min) { out.push({ ...pts[lo], top: false }); dir = 1; hi = i; }
  }
  const end = pts[pts.length - 1];
  if (end) out.push({ ...end, top: dir > 0 });
  return out;
}

function drawBattPanel(f, c, sx, bottom, x1) {
  const top = bottom - BATT_PANEL + 52, base = bottom - 14;  // onderin blijft plek voor de strook
  const sy = (v) => base - (Math.max(0, Math.min(100, v)) / 100) * (base - top);
  const g = el("g", { class: "axis" }, f.svg);
  for (const v of [0, 50, 100]) {
    el("line", { x1: f.m.l, x2: f.m.l + f.iw, y1: sy(v), y2: sy(v), class: v ? "gridl" : "base" }, g);
    el("text", { x: f.m.l - 8, y: sy(v) + 4, "text-anchor": "end" }, g).textContent = `${v}%`;
  }
  el("text", { x: f.m.l, y: top - 22, class: "paneltitle" }, f.svg).textContent = "Hoe vol is de batterij";

  // Gemeten staat op het midden van het kwartier, het plan op het eind ervan.
  const nowPt = c.now ? [{ t: c.now.ts, soc: c.now.soc }] : [];
  const past = c.past.filter((q) => !c.now || q.ts + 450 < c.now.ts).map((q) => ({ t: q.ts + 450, soc: q.soc })).concat(nowPt);
  const plan = c.plan.length ? nowPt.concat(c.plan.map((q) => ({ t: q.ts + 900, soc: q.soc })).filter((q) => q.t <= x1)) : [];
  const path = (pts, dash) => {
    if (pts.length < 2) return;
    // Een gat in de metingen blijft een gat.
    const d = pts.map((p, i) => `${i && p.t - pts[i - 1].t < 2700 ? "L" : "M"}${sx(p.t).toFixed(1)} ${sy(p.soc).toFixed(1)}`).join("");
    el("path", { d, fill: "none", stroke: COLORS.batt, "stroke-width": 2.5, "stroke-linejoin": "round", "stroke-linecap": dash ? "butt" : "round", ...(dash ? { "stroke-dasharray": "5 3" } : {}) }, f.svg);
  };
  path(past);
  path(plan, true);

  const strip = el("g", {}, f.svg);
  for (const [list, op] of [[c.past.filter((q) => !c.now || q.ts + 900 <= c.now.ts), 0.45], [c.plan, 1]]) {
    for (let i = 0; i < list.length;) {
      let j = i;
      while (j + 1 < list.length && list[j + 1].does === list[i].does && list[j + 1].ts === list[j].ts + 900) j++;
      const kind = BATT_DOES[list[i].does];
      if (kind) el("rect", { x: sx(list[i].ts), y: base + 5, width: Math.max(sx(list[j].ts + 900) - sx(list[i].ts) - 1, 1.5), height: 9, rx: 2, fill: kind.color, "fill-opacity": op }, strip);
      i = j + 1;
    }
  }

  // Percentages bij de toppen en dalen; wat te dicht op een eerder getal staat valt weg.
  const taken = [];
  for (const p of turningPoints(past.concat(plan.slice(1)))) {
    const x = Math.max(f.m.l + 16, Math.min(sx(p.t), f.m.l + f.iw - 14));
    const y = p.top || sy(p.soc) > base - 22 ? sy(p.soc) - 9 : sy(p.soc) + 17;
    if (taken.some((q) => Math.abs(q.x - x) < 34 && Math.abs(q.y - y) < 14)) continue;
    taken.push({ x, y });
    el("circle", { cx: sx(p.t), cy: sy(p.soc), r: 4, fill: COLORS.batt, stroke: "var(--surface)", "stroke-width": 2 }, f.svg);
    el("text", { x, y, "text-anchor": "middle", class: "battpct" }, f.svg).textContent = pct(p.soc);
  }
}

function battTip(c, ts) {
  if (!c) return "";
  const planned = c.plan.find((q) => q.ts === ts), q = planned || c.past.find((x) => x.ts === ts);
  if (!q) return "";
  const does = BATT_DOES[q.does];
  return `<div class="sep"></div>` +
    tipRow(COLORS.batt, planned ? (c.mode === "proef" ? "Batterij, ons plan" : "Batterij, verwacht") : "Batterij vol", pct(q.soc)) +
    tipRow(does ? does.color : "var(--rule)", does ? does.label : q.does === "bewaart" ? "Bewaart voor later" : "Staat stil", does ? fmtW(q.w) : "");
}

/* ================= slim laden van de batterij ================= */

async function loadBattery() {
  if (battBox.busy) return;
  battBox.data = await getJSON("/api/battery");
  renderBattery();
  drawPrices();
}

function battLine(b) {
  const [lo, hi] = [nl0.format(b.low * 100), nl0.format(b.high * 100)];
  const price = lo === hi ? `${lo} cent` : `${lo} tot ${hi} cent`;
  const level = `van ${pct(b.from)} naar ${pct(b.soc)}`;
  if (b.does === "net") return `laden van het net voor ${price}, ${level}`;
  if (b.does === "zon") return `laden met zonnestroom, ${level}`;
  if (b.does === "levert") return `stroom aan het huis geven, ${level}, bij een prijs van ${price}`;
  if (b.does === "bewaart") return `${pct(b.soc)} bewaren voor een duurder moment`.replace("(nu", "(stroom kost dan");
  return b.soc >= 95 ? "vol, staat stil" : b.soc <= battBox.data.limits.min_soc + 3 ? "leeg, staat stil" : `staat stil op ${pct(b.soc)}`;
}

/* Wie stuurt de batterij, wat deed hij vandaag en wat leverde hij op. Staat er ook als de app alleen meekijkt. */
function renderBattWatch(w) {
  $("#battWho").hidden = w.online && !w.text;
  $("#battWho").textContent = w.online ? w.text || "" : "De batterij geeft nu geen gegevens door.";
  $("#battWarn").hidden = !w.warning;
  $("#battWarn").textContent = w.warning || "";
  const t = w.today;
  const tile = (k, v, sub) => `<div class="tile"><div class="k">${k}</div><div class="v">${v}</div>${sub ? `<div class="s">${sub}</div>` : ""}</div>`;
  const kwh = (wh) => `${fmtKwh(wh, false)}<small>kWh</small>`;
  const from = t.grid_wh < 50 ? (t.sun_wh < 50 ? "" : "van de zon") : `${fmtKwh(t.grid_wh)} van het net${t.grid_price == null ? "" : ` voor gemiddeld ${cent(t.grid_price)}`}${t.sun_wh < 50 ? "" : `, ${fmtKwh(t.sun_wh)} van de zon`}`;
  $("#battTiles").innerHTML = [
    tile("Vandaag geladen", kwh(t.grid_wh + t.sun_wh), from),
    tile("Vandaag geleverd", kwh(t.out_wh), t.out_price == null ? "" : `stroom kostte toen gemiddeld ${cent(t.out_price)}`),
    t.month == null ? "" : tile(t.month < 0 ? "Deze maand gekost" : "Deze maand bespaard", eur(Math.abs(t.month)), "schatting; stroom die nog in de batterij zit telt niet mee"),
  ].join("");
}

function renderBattery() {
  const d = battBox.data, card = $("#battCard");
  card.hidden = !d || !d.watch;
  if (card.hidden) return;
  renderBattWatch(d.watch);
  $("#battSmart").hidden = d.mode === "uit";
  if (d.mode === "uit") return;
  $("#battTitle").textContent = d.mode === "proef" ? "Ons eigen plan (proef)" : "Slim laden";
  $("#battHint").textContent = d.mode === "proef" ? "Zo zou de app de batterij sturen. Hij stuurt nog niets."
    : d.on && d.gain > 0 ? `Verwacht voordeel van dit plan: ${eur(d.gain)}` : "";
  $("#battText").textContent = d.text;
  $("#battSun").hidden = !d.sun;
  $("#battSun").textContent = d.sun || "";
  battSelect("#battMin", d.limits.lowest, 50, d.limits.min_soc);
  battSelect("#battMax", 50, d.limits.highest, d.limits.grid_max_soc);
  const err = battBox.msg || d.error;
  $("#battError").hidden = !err;
  $("#battError").textContent = err || "";
  const btn = $("#battBtn");
  btn.textContent = battBox.busy ? "Bezig…" : d.on ? "Slim laden uitzetten" : "Slim laden aanzetten";
  btn.disabled = battBox.busy;
  btn.hidden = d.mode === "proef";  // er wordt nog niets gestuurd, dus er is niets uit te zetten

  const st = (d.chart && d.chart.steps) || [];
  $("#battPlan").hidden = !st.length;
  $("#battPlan").innerHTML = st.slice(0, 6).map((b, i) =>
    `<li><b>${i === 0 ? "nu" : `${dayWord(b.start) === "vandaag" ? "" : `${dayWord(b.start)} `}${clock(b.start)}`} tot ${clock(b.end)}</b><span>${battLine(b)}</span></li>`).join("");
}

function battSelect(id, lo, hi, value) {
  const el = $(id);
  el.disabled = battBox.busy;
  if (document.activeElement === el && !battBox.busy) return;  // niet onder iemands vinger veranderen
  const opts = new Set([lo, value, hi]);
  for (let v = Math.ceil(lo / 10) * 10; v <= hi; v += 10) opts.add(v);
  el.innerHTML = [...opts].sort((a, b) => a - b).map((v) => `<option value="${v}">${v}%</option>`).join("");
  el.value = value;
}

async function sendBattery(changes) {
  battBox.busy = true; battBox.msg = "";
  renderBattery();
  try {
    battBox.data = await postJSON("/api/battery", changes);
  } catch (e) {
    battBox.msg = `Dat lukte niet: ${e.message}`;
    battBox.data = await getJSON("/api/battery").catch(() => battBox.data);
  }
  battBox.busy = false;
  renderBattery();
  drawPrices();
}
$("#battBtn").addEventListener("click", () => sendBattery({ on: !battBox.data.on }));
$("#battMin").addEventListener("change", (ev) => sendBattery({ min_soc: +ev.target.value }));
$("#battMax").addEventListener("change", (ev) => sendBattery({ grid_max_soc: +ev.target.value }));

/* ================= geschiedenis ================= */
const hist = { mode: "hour", key: localDate(), data: null, curve: null, fire: new Set(), table: false, view: "bars" };
try { if (localStorage.getItem("histView") === "lines") hist.view = "lines"; } catch { /* privémodus */ }

function shiftKey(mode, key, dir) {
  if (mode === "hour") { const d = new Date(key + "T12:00:00"); d.setDate(d.getDate() + dir); return localDate(d); }
  if (mode === "day") { const [y, m] = key.split("-").map(Number); const d = new Date(y, m - 1 + dir, 1); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`; }
  return String(Number(key) + dir);
}
function defaultKey(mode) {
  const t = localDate();
  return mode === "hour" ? t : mode === "day" ? t.slice(0, 7) : t.slice(0, 4);
}
function keyLabel(mode, key) {
  if (mode === "hour") return dayName(key);
  if (mode === "day") return new Date(key + "-15T12:00:00").toLocaleDateString("nl-NL", { month: "long", year: "numeric" });
  return key;
}

async function loadHistory() {
  const [mode, key] = [hist.mode, hist.key];
  const range = mode === "hour" ? [key, key] : mode === "day" ? [`${key}-01`, localDate(new Date(+key.slice(0, 4), +key.slice(5, 7), 0, 12))] : null;
  const [data, curve, fire, batt] = await Promise.all([
    getJSON(`/api/history?mode=${mode}&key=${key}`),
    mode === "hour" ? getJSON(`/api/curve?day=${key}`).catch(() => null) : null,
    range ? getJSON(`/api/fire?start=${range[0]}&end=${range[1]}`).catch(() => ({ days: [] })) : { days: [] },
    mode === "hour" && live && live.now.battery_configured ? getJSON(`/api/battery/day?day=${key}`).catch(() => null) : null,
  ]);
  if (mode !== hist.mode || key !== hist.key) return; // intussen verder geklikt
  hist.data = data;
  hist.curve = curve;
  hist.batt = batt;
  hist.fire = new Set(fire.days);
  drawHistory();
}

function bucketLabel(mode, b, long = false) {
  if (mode === "hour") return long ? `${b}:00 – ${b + 1}:00` : `${b}`;
  if (mode === "day") return long ? dayName(b, { weekday: "short", day: "numeric", month: "long" }) + (hist.fire.has(b) ? " 🔥 vuurtje" : "") : String(Number(b.slice(8)));
  return new Date(b + "-15T12:00:00").toLocaleDateString("nl-NL", { month: long ? "long" : "short" });
}

/* Eén dag: wat was het plan van de batterij en wat deed hij echt. */
const MAKER = {
  laden: { label: (w) => `laden tot ${w.target}%`, does: "net" },
  leveren: { label: (w) => `leveren tot ${w.target}%`, does: "levert" },
  zon: { label: () => "alleen zonnestroom opslaan", does: "zon" },
  onbekend: { label: () => "onbekend", does: null },
};

function drawHistBatt() {
  const d = hist.batt;
  $("#histBattCard").hidden = !d || !(d.past.length || d.maker.length || d.plan.length);
  if ($("#histBattCard").hidden) return;
  const trial = d.mode !== "aan";
  const strips = [
    ["Echt", d.past.map((q) => ({ start: q.ts, end: q.ts + 900, does: q.does }))],
    ...(d.maker.length ? [["Batterij-app", d.maker.map((w) => ({ ...w, does: MAKER[w.kind].does }))]] : []),
    ...(d.plan.length ? [["Ons plan", d.plan.map((q) => ({ start: q.ts, end: q.ts + 900, does: q.does }))]] : []),
  ];
  const used = new Set(strips.flatMap(([, l]) => l.map((q) => q.does)));
  legend($("#histBattLegend"), [["Gemeten", COLORS.batt], ...(d.plan.length ? [[trial ? "Ons plan (proef)" : "Ons plan", COLORS.batt, true]] : [])]);
  $("#histBattLegend").insertAdjacentHTML("beforeend", Object.entries(BATT_DOES).filter(([k]) => used.has(k))
    .map(([, v]) => `<span><i class="box" style="--c:${v.color}"></i>${v.label}</span>`).join(""));

  const host = $("#histBattChart"), f = chartFrame(host), row = 31;  // per strook een naam met de balk eronder
  const base = f.m.t + f.ih - strips.length * row - 6, top = f.m.t + 14;
  const sx = (t) => f.m.l + ((t - d.start) / (d.end - d.start)) * f.iw;
  const sy = (v) => base - (Math.max(0, Math.min(100, v)) / 100) * (base - top);
  const g = el("g", { class: "axis" }, f.svg);
  for (const v of [0, 50, 100]) {
    el("line", { x1: f.m.l, x2: f.m.l + f.iw, y1: sy(v), y2: sy(v), class: v ? "gridl" : "base" }, g);
    el("text", { x: f.m.l - 8, y: sy(v) + 4, "text-anchor": "end" }, g).textContent = `${v}%`;
  }
  for (let t = d.start; t <= d.end; t += 3600) {
    const h = t === d.end ? 24 : new Date(t * 1000).getHours();
    if (h % (f.w < 560 ? 6 : 3) === 0) el("text", { x: sx(t), y: f.h - 6, "text-anchor": "middle" }, g).textContent = `${h}:00`;
  }
  const line = (pts, dash) => {
    const p = pts.map((q, i) => `${i && q.t - pts[i - 1].t < 2700 ? "L" : "M"}${sx(q.t).toFixed(1)} ${sy(q.soc).toFixed(1)}`).join("");
    if (pts.length > 1) el("path", { d: p, fill: "none", stroke: COLORS.batt, "stroke-width": dash ? 2 : 2.5, "stroke-linejoin": "round", ...(dash ? { "stroke-dasharray": "5 3", "stroke-opacity": 0.75 } : {}) }, f.svg);
  };
  const real = d.past.map((q) => ({ t: q.ts + 450, soc: q.soc }));
  line(d.plan.map((q) => ({ t: q.ts + 900, soc: q.soc })), true);
  line(real);
  const taken = [];
  for (const p of turningPoints(real)) {
    const x = Math.max(f.m.l + 16, Math.min(sx(p.t), f.m.l + f.iw - 14));
    const y = p.top || sy(p.soc) > base - 22 ? sy(p.soc) - 9 : sy(p.soc) + 17;
    if (taken.some((q) => Math.abs(q.x - x) < 34 && Math.abs(q.y - y) < 14)) continue;
    taken.push({ x, y });
    el("circle", { cx: sx(p.t), cy: sy(p.soc), r: 4, fill: COLORS.batt, stroke: "var(--surface)", "stroke-width": 2 }, f.svg);
    el("text", { x, y, "text-anchor": "middle", class: "battpct" }, f.svg).textContent = pct(p.soc);
  }
  strips.forEach(([name, list], k) => {
    const y = base + 21 + k * row;
    for (let i = 0; i < list.length;) {
      let j = i;
      while (j + 1 < list.length && list[j + 1].does === list[i].does && list[j + 1].start === list[j].end) j++;
      const kind = BATT_DOES[list[i].does];
      if (kind) el("rect", { x: sx(list[i].start), y, width: Math.max(sx(list[j].end) - sx(list[i].start) - 1, 1.5), height: 10, rx: 2, fill: kind.color }, f.svg);
      i = j + 1;
    }
    el("text", { x: f.m.l, y: y - 4, class: "striplabel" }, f.svg).textContent = name;
  });
  const hit = el("rect", { x: f.m.l, y: f.m.t, width: f.iw, height: f.ih, fill: "transparent" }, f.svg);
  const move = (ev) => {
    const r = f.svg.getBoundingClientRect();
    const t = d.start + (((ev.clientX - r.left) / r.width) * f.w - f.m.l) / f.iw * (d.end - d.start);
    const q = d.past.find((x) => t >= x.ts && t < x.ts + 900), p = d.plan.find((x) => t >= x.ts && t < x.ts + 900);
    const w = d.maker.find((x) => t >= x.start && t < x.end);
    if (!q && !p && !w) return hideTip();
    const does = q && BATT_DOES[q.does];
    const own = p && BATT_DOES[p.does];
    showTip(`<b>${clock(Math.floor(t / 900) * 900)}</b>` +
      (q ? tipRow(COLORS.batt, "Batterij vol", pct(q.soc)) + tipRow(does ? does.color : "var(--rule)", does ? does.label : "Stond stil", does ? fmtW(q.w) : "") : "") +
      (w ? tipRow("var(--rule)", "Plan batterij-app", MAKER[w.kind].label(w)) : "") +
      (p ? tipRow(own ? own.color : "var(--rule)", `Ons plan: ${own ? own.label.toLowerCase() : p.does === "bewaart" ? "bewaren" : "stilstaan"}`, pct(p.soc)) : ""), ev.clientX, ev.clientY);
  };
  hit.addEventListener("pointermove", move);
  hit.addEventListener("pointerdown", move);
  hit.addEventListener("pointerleave", (ev) => { if (ev.pointerType === "mouse") hideTip(); });

  const notes = [];
  if (!d.maker.length) notes.push("Voor deze dag is het plan van de batterij-app niet bewaard.");
  if (d.plan.length && trial) notes.push("Ons plan is een proef: de batterij volgde het niet.");
  if (d.plan.length && d.plan_made - d.start > 3600) notes.push(`Ons plan is die dag pas om ${clock(d.plan_made)} bewaard.`);
  if (d.odd_soc) notes.push("Het percentage klopte deze dag niet goed: het past niet bij de stroom die erin en eruit ging. De batterij schat het zelf.");
  $("#histBattNote").hidden = !notes.length;
  $("#histBattNote").textContent = notes.join(" ");
  const did = (x) => {
    if (!x) return "nog niet gemeten";
    const kwhs = [x.in_wh >= 50 ? `${fmtKwh(x.in_wh)} geladen` : "", x.out_wh >= 50 ? `${fmtKwh(x.out_wh)} geleverd` : ""].filter(Boolean);
    return `van ${pct(x.from)} naar ${pct(x.to)}${kwhs.length ? `, ${kwhs.join(" en ")}` : ", stond stil"}${x.busy ? " (tot nu toe)" : ""}`;
  };
  $("#histBattList").innerHTML = d.maker.map((w) =>
    `<li><b>${clock(w.start)} tot ${w.end === d.end ? "24:00" : clock(w.end)}</b><span>Plan: ${MAKER[w.kind].label(w)}</span><span>Echt: ${did(w.done)}</span></li>`).join("");
}

function drawHistory() {
  const d = hist.data;
  if (!d) return;
  drawHistBatt();
  $("#histLabel").textContent = keyLabel(hist.mode, hist.key) + (hist.mode === "hour" && hist.fire.has(hist.key) ? " 🔥" : "");
  const today = defaultKey(hist.mode);
  $("#histNext").disabled = hist.key >= today;
  const fd = d.first_day || localDate();
  const first = hist.mode === "hour" ? fd : hist.mode === "day" ? fd.slice(0, 7) : fd.slice(0, 4);
  $("#histPrev").disabled = hist.key <= first;

  const t = d.total;
  $("#histSum").innerHTML = [
    ["Opgewekt", fmtKwh(t.solar_wh)], ["Verbruikt", fmtKwh(t.house_wh)], ["Van het net", fmtKwh(t.import_wh)],
    ["Teruggeleverd", fmtKwh(t.export_wh)], ["Zelf voorzien", pct(t.self_sufficiency)],
    ...(t.net_cost != null ? [["Kosten stroom", eur(t.net_cost)]] : []),
  ].map(([k, v]) => `<span>${k} <strong>${v}</strong></span>`).join("");

  const rows = d.rows;
  const series = [
    { name: "Opgewekt", color: COLORS.sun, values: rows.map((r) => r.solar_wh) },
    { name: "Verbruikt", color: COLORS.house, values: rows.map((r) => r.house_wh) },
  ];
  const small = $("#histChart").clientWidth < 560;
  $("#histView").hidden = hist.mode !== "hour";
  document.querySelectorAll("#histView button").forEach((b) => b.setAttribute("aria-checked", String(b.dataset.view === hist.view)));
  const lines = hist.mode === "hour" && hist.view === "lines";
  $("#histHint").hidden = !lines;
  if (lines) {
    $("#histTitle").textContent = "Verloop van de dag";
    drawDayCurve(hist.curve || { day: hist.key, points: [] }, $("#histChart"), $("#histLegend"));
  } else {
    $("#histTitle").textContent = hist.mode === "hour" ? "Opwek en verbruik per uur" : hist.mode === "day" ? "Opwek en verbruik per dag" : "Opwek en verbruik per maand";
    legend($("#histLegend"), series.map((s) => [s.name, s.color]), true);
    barChart($("#histChart"), {
      n: rows.length, series,
      tick: (i) => bucketLabel(hist.mode, rows[i].bucket),
      tickEvery: hist.mode === "hour" ? (small ? 3 : 2) : hist.mode === "day" ? (small ? 5 : 2) : 1,
      yFmt: (v) => (Number.isInteger(v / 1000) ? nl0.format(v / 1000) : nl1.format(v / 1000)),
      tooltip: (i) => {
        const r = rows[i];
        if (r.solar_wh == null) return `<b>${bucketLabel(hist.mode, r.bucket, true)}</b>Geen gegevens`;
        return `<b>${bucketLabel(hist.mode, r.bucket, true)}</b>` +
          tipRow(COLORS.sun, "Opgewekt", fmtKwh(r.solar_wh)) +
          tipRow(COLORS.house, "Verbruikt", fmtKwh(r.house_wh)) +
          tipRow(COLORS.hp, "waarvan warmtepomp", fmtKwh(r.heatpump_wh)) +
          (r.aircon_wh > 0 ? tipRow(COLORS.ac, "waarvan airco's (geschat)", fmtKwh(r.aircon_wh)) : "") +
          `<div class="sep"></div>` +
          tipRow(COLORS.grid, "Van het net", fmtKwh(r.import_wh)) +
          tipRow(COLORS.grid, "Teruggeleverd", fmtKwh(r.export_wh)) +
          tipRow(COLORS.batt, "Batterij geladen", fmtKwh(r.charge_wh)) +
          tipRow(COLORS.batt, "Batterij ontladen", fmtKwh(r.discharge_wh)) +
          (r.net_cost != null ? `<div class="sep"></div>` + tipRow("var(--ink)", "Kosten (netto)", eur(r.net_cost)) : "");
      },
    });
  }

  const hasMoney = rows.some((r) => r.net_cost != null);
  $("#histMoneyCard").hidden = !hasMoney;
  if (hasMoney) {
    const ms = [
      { name: "Kosten stroom van het net", color: COLORS.grid, values: rows.map((r) => r.cost_import) },
      { name: "Opbrengst teruglevering", color: COLORS.sun, values: rows.map((r) => (r.revenue_export == null ? null : Math.max(r.revenue_export, 0))) },
    ];
    $("#histMoneyTitle").textContent = hist.mode === "hour" ? "Kosten en opbrengst per uur" : hist.mode === "day" ? "Kosten en opbrengst per dag" : "Kosten en opbrengst per maand";
    const periodStart = hist.mode === "hour" ? hist.key : hist.mode === "day" ? `${hist.key}-01` : `${hist.key}-01-01`;
    const startsBefore = periodStart < d.contract_start;
    $("#histMoneyHint").textContent = startsBefore ? "Indicatie: vóór de overstap gold nog het oude contract" : "Variabele kosten, zonder vaste kosten";
    legend($("#histMoneyLegend"), ms.map((x) => [x.name, x.color]), true);
    barChart($("#histMoneyChart"), {
      n: rows.length, series: ms,
      tick: (i) => bucketLabel(hist.mode, rows[i].bucket),
      tickEvery: hist.mode === "hour" ? (small ? 3 : 2) : hist.mode === "day" ? (small ? 5 : 2) : 1,
      yFmt: (v) => eurFmt.format(v).replace(",00", ""),
      tooltip: (i) => {
        const r = rows[i];
        if (r.net_cost == null) return `<b>${bucketLabel(hist.mode, r.bucket, true)}</b>Geen prijzen of gegevens`;
        return `<b>${bucketLabel(hist.mode, r.bucket, true)}</b>` +
          tipRow(COLORS.grid, "Stroom van het net", eur(r.cost_import)) +
          tipRow(COLORS.sun, "Teruglevering", eur(r.revenue_export)) +
          `<div class="sep"></div>` + tipRow("var(--ink)", "Netto kosten", eur(r.net_cost)) +
          tipRow(COLORS.batt, "Batterij leverde op", eur(r.battery_value));
      },
    });
  }

  const acCol = t.aircon_wh > 0 ? [["aircon_wh", "Airco"]] : [];
  const cols = [["solar_wh", "Opgewekt"], ["house_wh", "Verbruikt"], ["heatpump_wh", "Warmtepomp"], ...acCol, ["import_wh", "Van net"], ["export_wh", "Terug"], ["charge_wh", "Batterij in"], ["discharge_wh", "Batterij uit"]];
  $("#histTable").innerHTML = `<table><thead><tr><th>${hist.mode === "hour" ? "Uur" : hist.mode === "day" ? "Dag" : "Maand"}</th>${cols.map(([, l]) => `<th>${l}</th>`).join("")}</tr></thead><tbody>` +
    rows.filter((r) => r.solar_wh != null).map((r) => `<tr><td>${bucketLabel(hist.mode, r.bucket, true)}</td>${cols.map(([k]) => `<td>${fmtKwh(r[k], false)}</td>`).join("")}</tr>`).join("") +
    `</tbody><tfoot><tr><td>Totaal (kWh)</td>${cols.map(([k]) => `<td>${fmtKwh(t[k], false)}</td>`).join("")}</tr></tfoot></table>`;
  if (t.net_cost != null) {
    const ecols = [["cost_import", "Kosten net"], ["revenue_export", "Teruglevering"], ["net_cost", "Netto"], ["battery_value", "Batterij"]];
    $("#histTable").innerHTML += `<table style="margin-top:1rem"><thead><tr><th>In euro's</th>${ecols.map(([, l]) => `<th>${l}</th>`).join("")}</tr></thead><tbody>` +
      rows.filter((r) => r.net_cost != null).map((r) => `<tr><td>${bucketLabel(hist.mode, r.bucket, true)}</td>${ecols.map(([k]) => `<td>${eur(r[k])}</td>`).join("")}</tr>`).join("") +
      `</tbody><tfoot><tr><td>Totaal</td>${ecols.map(([k]) => `<td>${eur(t[k])}</td>`).join("")}</tr></tfoot></table>`;
  }
}

function initHistory() {
  document.querySelectorAll("#histView button").forEach((b) =>
    b.addEventListener("click", () => {
      hist.view = b.dataset.view;
      try { localStorage.setItem("histView", hist.view); } catch { /* privémodus */ }
      drawHistory();
    })
  );
  document.querySelectorAll(".controls .seg button").forEach((b) =>
    b.addEventListener("click", () => {
      document.querySelectorAll(".controls .seg button").forEach((x) => x.setAttribute("aria-checked", String(x === b)));
      hist.mode = b.dataset.mode;
      hist.key = defaultKey(hist.mode);
      loadHistory();
    })
  );
  $("#histPrev").addEventListener("click", () => { hist.key = shiftKey(hist.mode, hist.key, -1); loadHistory(); });
  $("#histNext").addEventListener("click", () => { hist.key = shiftKey(hist.mode, hist.key, 1); loadHistory(); });
  $("#tableToggle").addEventListener("click", (e) => {
    hist.table = !hist.table;
    $("#histTable").hidden = !hist.table;
    e.target.textContent = hist.table ? "Verberg tabel" : "Toon als tabel";
    e.target.setAttribute("aria-expanded", String(hist.table));
  });
  const f = $("#exportForm");
  const today = localDate();
  f.end.value = today;
  f.start.value = localDate(new Date(Date.now() - 30 * 86400000));
  f.addEventListener("submit", (e) => {
    e.preventDefault();
    location.href = `/api/export.csv?start=${f.start.value}&end=${f.end.value}`;
  });
}

/* ================= panelen ================= */
const pan = { day: null, data: null };
const warnIcon = () => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linejoin="round" aria-hidden="true"><path d="M12 3 2 21h20Z"/><path d="M12 10v5M12 18v.01" stroke-linecap="round"/></svg>`;
const infoIcon = () => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="M12 11v6M12 7.5v.01"/></svg>`;

async function loadPanels() {
  pan.data = await getJSON(`/api/panels${pan.day ? `?day=${pan.day}` : ""}`);
  pan.day = pan.data.day;
  drawPanels();
}

function drawPanels() {
  const d = pan.data;
  const shortDate = (s) => dayName(s, { day: "numeric", month: "long" });
  $("#panLabel").textContent = dayName(d.day);
  const idx = d.days.indexOf(d.day);
  $("#panPrev").disabled = idx <= 0;
  $("#panNext").disabled = idx < 0 || idx >= d.days.length - 1;

  const verdict = (cls, icon, title, text) => `<div class="verdict ${cls}">${icon}<div><h2>${title}</h2><p>${text}</p></div></div>`;
  const low = d.panels.filter((p) => p.status === "low");
  const lowText = (p) => (p.reason === "dead" ? `Paneel ${esc(p.name)} leverde (bijna) niets` : `Paneel ${esc(p.name)} bleef achter`);
  let v = "";
  if (!d.configured) {
    v = verdict("neutral", infoIcon(), "De paneelcontrole staat uit", "Vul de SolarEdge-inloggegevens in om de opbrengst per paneel te zien.");
  } else if (d.open_alerts.length) {
    const a = d.open_alerts;
    v = verdict("bad", warnIcon(),
      a.length === 1 ? `Zonnepaneel ${esc(a[0].name)} ${a[0].deviation != null && a[0].deviation <= -75 ? "levert (bijna) niets op" : "levert te weinig op"}` : `${a.length} zonnepanelen leveren te weinig op`,
      a.map((x) => {
        const p = d.panels.find((q) => q.serial === x.serial);
        return p && p.reason === "dead"
          ? `Paneel ${esc(x.name)} levert sinds ${shortDate(x.opened_day)} (bijna) niets meer op.`
          : `Paneel ${esc(x.name)} wekt sinds ${shortDate(x.opened_day)} ${x.deviation != null ? `${nl0.format(Math.abs(x.deviation))}% ` : ""}minder op dan normaal.`;
      }).join(" ") +
        " Als dit zo blijft, bel dan de installateur.");
  } else if (!d.panels.length) {
    v = verdict("neutral", infoIcon(), "Nog geen paneelgegevens",
      d.error ? `Ophalen bij SolarEdge lukt niet: ${esc(d.error)}` : "De gegevens per paneel worden binnen een uur opgehaald.");
  } else if (d.stale_since && idx === d.days.length - 1) {
    v = verdict("neutral", infoIcon(), "Geen nieuwe gegevens van de panelen",
      `De laatste gegevens zijn van ${dayName(d.stale_since.slice(0, 10), { weekday: "long", day: "numeric", month: "long" })}. Zolang dat zo is, kan de app niet zien of een paneel kapot is.`);
  } else if (low.length) {
    v = verdict("neutral", infoIcon(), low.map(lowText).join(", "),
      `Blijft dit ${d.consecutive_days} zonnige dagen op rij zo, dan krijg je vanzelf een melding.`);
  }  // niets aan de hand: dan staat er ook niets
  $("#panelVerdict").innerHTML = v;

  drawRoof(d);
  const fetched = d.fetched_at ? new Date(d.fetched_at) : null;
  $("#panHint").innerHTML = !d.panels.length || d.final ? ""
    : (fetched ? `Bijgewerkt om ${fetched.toLocaleTimeString("nl-NL", { hour: "2-digit", minute: "2-digit" })}. ` : "")
      + `Controle om ${esc(d.check_time)}`;

  const max = Math.max(1, ...d.panels.map((p) => p.wh || 0));
  const groups = {};
  for (const p of d.panels) (groups[p.grp] ||= []).push(p);
  const max2 = Math.max(max, ...d.panels.map((p) => p.reference_wh || 0));
  $("#panelBars").innerHTML = `<p class="hint"><span class="medkey"><i></i> streepje = wat dit paneel normaal haalt</span></p>` + Object.entries(groups).map(([g, ps]) => {
    return `<div class="pgroup"><h4>${esc(g)}</h4>` + ps.map((p) => {
      const exp = p.reference_wh;
      const isLow = p.status === "low";
      const dev = p.reason === "dead" ? "levert niets" : p.deviation == null ? "" : `${p.deviation > 0 ? "+" : ""}${nl0.format(p.deviation)}%`;
      return `<div class="prow${isLow ? " low" : ""}">
        <span class="nm">${esc(p.name)}${isLow ? `<span class="warn" title="Wijkt te veel af">⚠</span>` : ""}</span>
        <span class="track" aria-hidden="true"><span class="bar" style="width:${((p.wh || 0) / max2) * 100}%"></span>${exp ? `<span class="med" style="left:${(exp / max2) * 100}%"></span>` : ""}</span>
        <span class="num">${fmtKwh(p.wh)}<small>${p.status === "skip" ? "telt niet mee" : dev}</small></span>
      </div>`;
    }).join("") + `</div>`;
  }).join("");

  $("#panExplain").textContent =
    (d.layout && d.layout.length
      ? `Elke avond om ${d.check_time} wordt elk paneel vergeleken met de panelen naast hem in dezelfde rij, die dezelfde ligging hebben. ` +
        `Vaste verschillen, zoals een paneel dat altijd wat schaduw heeft, leert de app vanzelf. Levert een paneel ` +
        `${d.consecutive_days} zonnige dagen op rij ${nl0.format(d.threshold_pct)}% of meer minder op dan op zijn gewone mindere dagen, dan krijg je een melding. `
      : `Elke avond om ${d.check_time} wordt gekeken of er een paneel is dat (bijna) niets oplevert. `) +
    `Een paneel dat minder dan ${nl0.format(d.dead_share * 100)}% doet van de andere panelen, wordt altijd als kapot gemeld. ` +
    `Donkere dagen tellen verder niet mee.`;
  $("#alertHistory").innerHTML = d.recent_alerts.length
    ? d.recent_alerts.map((a) => `<li>Paneel ${esc(a.name)}: gemeld op ${shortDate(a.opened_day)}${a.deviation != null ? ` (${nl0.format(a.deviation)}%)` : ""}${a.closed_day ? `, weer normaal sinds ${shortDate(a.closed_day)}` : ", nog niet opgelost"}</li>`).join("")
    : "<li>Nog geen meldingen.</li>";
}

function panelTip(p) {
  const st = p.reason === "dead" ? "Levert (bijna) niets" : p.status === "low" ? "Te laag"
    : p.status === "skip" ? "Telt niet mee (te weinig zon)" : p.status === "pending" ? "Nog te vroeg om te beoordelen" : "Normaal";
  return `<b>Paneel ${esc(p.name)}</b>` +
    tipRow("var(--grid)", "Opbrengst", fmtKwh(p.wh)) +
    (p.reference_wh ? tipRow("var(--ink)", "Normaal voor dit paneel", fmtKwh(p.reference_wh)) : "") +
    (p.deviation != null && p.reason !== "dead" ? tipRow("var(--ink)", "Verschil", `${p.deviation > 0 ? "+" : ""}${nl0.format(p.deviation)}%`) : "") +
    `<div class="sep"></div>${st}${p.compared_with ? `, vergeleken met ${esc(p.compared_with)}` : ""}`;
}

function drawRoof(d) {
  const roof = $("#roof");
  const wrap = $("#panelListWrap");
  const byName = Object.fromEntries(d.panels.map((p) => [p.name, p]));
  if (!d.layout || !d.layout.length || !d.panels.length) {
    roof.innerHTML = d.panels.length ? `<p class="hint">Stel <code>PANEL_LAYOUT</code> in om de panelen te tonen zoals ze op het dak liggen, en om ze eerlijk met hun buren te vergelijken.</p>` : "";
    wrap.open = true;
    return;
  }
  const placed = new Set(d.layout.flat());
  const rest = d.panels.filter((p) => !placed.has(p.name)).map((p) => p.name);
  const rows = [...d.layout, ...(rest.length ? [rest] : [])];
  const max = Math.max(1, ...d.panels.map((p) => p.wh || 0));
  roof.innerHTML = rows.map((row, i) => {
    const label = i >= d.layout.length ? `<p class="roof-label">Niet ingedeeld</p>` : "";
    return label + `<div class="roof-row">` + row.map((name) => {
      const p = byName[name];
      if (!p) return `<div class="pv skip" style="--lvl:.1"><span class="wh">?</span><span class="nm">${esc(name)}</span></div>`;
      const lvl = 0.22 + 0.78 * ((p.wh || 0) / max);
      const cls = p.reason === "dead" ? "dead" : p.status === "low" ? "low" : p.status === "skip" ? "skip" : "";
      const ink = cls === "dead" ? "" : lvl > 0.62 ? "--pv-ink:#fff;" : "";
      const sub = p.reason === "dead" ? "<small>⚠ levert niets</small>" : p.status === "low" ? `<small>⚠ ${nl0.format(p.deviation)}%</small>` : "";
      const wh = (p.wh || 0) >= 1000 ? `${nl2.format(p.wh / 1000)} kWh` : `${nl0.format(p.wh || 0)} Wh`;
      return `<button class="pv ${cls}" style="--lvl:${lvl.toFixed(3)};${ink}" data-serial="${esc(p.serial)}" aria-label="Paneel ${esc(p.name)}: ${wh}">
        <span class="wh"><span>${wh}${sub}</span></span><span class="nm">${esc(p.name)}</span></button>`;
    }).join("") + `</div>`;
  }).join("") + `<div class="roof-legend"><span>minder</span><span class="ramp"></span><span>meer opbrengst</span><span><i class="warnkey"></i> wijkt af</span></div>`;
  if (pan.layoutShown !== true) { wrap.open = false; pan.layoutShown = true; }  // daarna blijft hij zoals je hem zet
  roof.querySelectorAll(".pv[data-serial]").forEach((b) => {
    const p = d.panels.find((x) => x.serial === b.dataset.serial);
    const show = (x, y) => { showTip(panelTip(p), x, y); tipOwner = b; };
    const anchor = () => { const r = b.getBoundingClientRect(); return [r.left + r.width / 2, r.bottom + 8]; };
    // Hoe begon de aanraking? Safari op iPhone geeft de klik daarna door alsof het een muis is.
    let startedWith = "";
    b.addEventListener("pointerdown", (ev) => { startedWith = ev.pointerType || ""; });
    b.addEventListener("pointermove", (ev) => { if (ev.pointerType === "mouse") show(ev.clientX, ev.clientY); });
    b.addEventListener("pointerleave", (ev) => { if (ev.pointerType === "mouse") hideTip(); });
    b.addEventListener("click", () => {
      const viaMouse = startedWith === "mouse" && matchMedia("(hover: hover)").matches;
      startedWith = "";
      if (viaMouse) return;  // muis: zweven regelt het al
      if (tipOwner === b && !tip.hidden) { hideTip(); return; }  // nog een tik = sluiten
      show(...anchor());
    });
    b.addEventListener("keydown", (ev) => { if (ev.key === "Escape") hideTip(); });
    b.addEventListener("focus", () => { if (b.matches(":focus-visible")) show(...anchor()); });
    b.addEventListener("blur", hideTip);
  });
}

function initPanels() {
  $("#panPrev").addEventListener("click", () => { const i = pan.data.days.indexOf(pan.day); if (i > 0) { pan.day = pan.data.days[i - 1]; loadPanels(); } });
  $("#panNext").addEventListener("click", () => { const i = pan.data.days.indexOf(pan.day); if (i < pan.data.days.length - 1) { pan.day = pan.data.days[i + 1]; loadPanels(); } });
}

/* ================= meldingen ================= */
const isIOS = /iPad|iPhone|iPod/.test(navigator.userAgent) || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
const isStandalone = () => window.navigator.standalone === true || matchMedia("(display-mode: standalone)").matches;
const pushSupported = () => "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
let swReg = null;
let pushCfg = null;

async function registerSW() {
  if (!("serviceWorker" in navigator)) return null;
  try { swReg = await navigator.serviceWorker.register("/sw.js", { scope: "/" }); } catch (e) { swReg = null; }
  return swReg;
}

function b64ToBytes(s) {
  const pad = "=".repeat((4 - (s.length % 4)) % 4);
  const raw = atob((s + pad).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(raw, (c) => c.charCodeAt(0));
}

const postJSON = (url, body) => fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) })
  .then(async (r) => { const d = await r.json().catch(() => ({})); if (!r.ok) throw new Error(d.detail || r.status); return d; });
const sendJSON = (url, method) => fetch(url, { method })
  .then(async (r) => { const d = await r.json().catch(() => ({})); if (!r.ok) throw new Error(d.detail || r.status); return d; });

function pushMsg(text, err = false) {
  const m = $("#pushMsg");
  if (m) { m.textContent = text; m.className = "push-msg" + (err ? " err" : ""); }
}

async function renderPush() {
  const box = $("#pushBox");
  if (!pushCfg) pushCfg = await getJSON("/api/push/config").catch(() => null);
  if (!pushCfg || !pushCfg.enabled) {
    box.innerHTML = `<p>Pushmeldingen staan uit op de server (<code>PUSH_ENABLED</code>).</p>`;
    return;
  }
  if (window.feithNative) return renderPushNative(box);
  if (isIOS && !isStandalone()) {
    box.innerHTML = `<h3>Eerst de app op je beginscherm zetten</h3>
      <p>Op een iPhone kunnen meldingen alleen binnenkomen als ${esc(APP_NAME)} als app op het beginscherm staat.</p>
      <ol>
        <li>Tik in Safari op de <strong>drie puntjes (•••)</strong> naast de adresbalk en kies <strong>Deel</strong>. Op een oudere iPhone tik je direct op de deelknop (het vierkantje met het pijltje omhoog).</li>
        <li>Scroll omlaag en kies <strong>Zet op beginscherm</strong>. Laat <strong>Open als webapp</strong> aan staan en tik op <strong>Voeg toe</strong>.</li>
        <li>Open ${esc(APP_NAME)} via het nieuwe icoon en kom terug naar dit scherm (het belletje rechtsboven).</li>
      </ol>
      <p>Zie je "Zet op beginscherm" niet? Scroll in het deelmenu helemaal naar beneden, tik op <strong>Wijzig taken</strong> en voeg het toe. Gebruik Safari zelf, niet de ingebouwde browser van WhatsApp of Mail.</p>`;
    return;
  }
  if (!pushSupported()) {
    box.innerHTML = `<p>Deze browser ondersteunt geen pushmeldingen. Gebruik op een iPhone Safari (iOS 16.4 of nieuwer) en zet de app op het beginscherm.</p>`;
    return;
  }
  const reg = swReg || (await registerSW()) || (await navigator.serviceWorker.ready);
  const sub = await reg.pushManager.getSubscription();
  let prefs = null;
  if (sub) prefs = (await postJSON("/api/push/status", { endpoint: sub.endpoint }).catch(() => ({}))).prefs;

  if (!sub || !prefs) {
    const denied = Notification.permission === "denied";
    box.innerHTML = `<h3>Meldingen ontvangen</h3>
      <p>Krijg elke ochtend het goedkoopste moment voor de vaatwasser en wasmachine, een seintje als er een zonnepaneel kapot is, en af en toe een leuk record.</p>
      ${denied ? `<p class="push-msg err">Meldingen zijn geblokkeerd voor deze app. Zet ze aan via Instellingen → Meldingen → ${esc(APP_NAME)}, en probeer het opnieuw.</p>` : ""}
      <div class="btns"><button class="btn" id="pushOn" ${denied ? "disabled" : ""}>Meldingen aanzetten</button></div>
      <div class="push-msg" id="pushMsg"></div>`;
    $("#pushOn").addEventListener("click", async (e) => {
      e.target.disabled = true;
      pushMsg("Even geduld…");
      try {
        const perm = await Notification.requestPermission();
        if (perm !== "granted") throw new Error("Je hebt geen toestemming gegeven voor meldingen.");
        const s = await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: b64ToBytes(pushCfg.public_key) });
        const label = isIOS ? "iPhone" : /Android/.test(navigator.userAgent) ? "Android" : "Computer";
        await postJSON("/api/push/subscribe", { subscription: s.toJSON(), label });
        await postJSON("/api/push/test", { endpoint: s.endpoint });
        renderPush();
      } catch (err) {
        e.target.disabled = false;
        pushMsg(`Aanzetten lukte niet: ${err.message || err}`, true);
      }
    });
    return;
  }

  renderPushSettings(box, sub.endpoint, prefs, async () => {
    await postJSON("/api/push/unsubscribe", { endpoint: sub.endpoint }).catch(() => {});
    await sub.unsubscribe().catch(() => {});
    renderPush();
  });
}

// In de iOS-app is er geen service worker: de app regelt de meldingen zelf via Apple (APNs)
// en geeft ons het endpoint ("apns:<token>") via window.feithNative.
const nativePost = (msg) => window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.feith
  && window.webkit.messageHandlers.feith.postMessage(msg);

async function renderPushNative(box) {
  const n = window.feithNative;
  let prefs = null;
  if (n.endpoint) prefs = (await postJSON("/api/push/status", { endpoint: n.endpoint }).catch(() => ({}))).prefs;
  if (n.endpoint && prefs) {
    return renderPushSettings(box, n.endpoint, prefs, async () => {
      await postJSON("/api/push/unsubscribe", { endpoint: n.endpoint }).catch(() => {});
      nativePost({ action: "disablePush" });
      n.endpoint = null;
      renderPush();
    });
  }
  const denied = n.permission === "denied";
  box.innerHTML = `<h3>Meldingen ontvangen</h3>
    <p>Krijg elke ochtend het goedkoopste moment voor de vaatwasser en wasmachine, een seintje als er een zonnepaneel kapot is, en af en toe een leuk record.</p>
    ${!pushCfg.apns ? `<p class="push-msg err">De server is nog niet ingesteld voor meldingen naar de app (APNs). Vraag de beheerder om dat te doen.</p>` : ""}
    ${denied ? `<p class="push-msg err">Meldingen zijn uitgezet voor deze app. Zet ze aan via Instellingen → Meldingen → ${esc(APP_NAME)}, en probeer het opnieuw.</p>` : ""}
    <div class="btns"><button class="btn" id="pushOn" ${denied || !pushCfg.apns ? "disabled" : ""}>Meldingen aanzetten</button></div>
    <div class="push-msg" id="pushMsg"></div>`;
  $("#pushOn").addEventListener("click", (e) => {
    e.target.disabled = true;
    pushMsg("Even geduld…");
    const done = async (ev) => {
      window.removeEventListener("feith-native-push", done);
      const d = ev.detail || {};
      if (d.error || !d.endpoint) {
        e.target.disabled = false;
        return pushMsg(`Aanzetten lukte niet: ${d.error || "geen antwoord van de app"}`, true);
      }
      n.endpoint = d.endpoint;
      await postJSON("/api/push/test", { endpoint: d.endpoint }).catch(() => {});
      renderPush();
    };
    window.addEventListener("feith-native-push", done);
    nativePost({ action: "enablePush" });
  });
}

function renderPushSettings(box, endpoint, prefs, turnOff) {
  const sub = { endpoint };
  box.innerHTML = `<h3>Meldingen staan aan</h3>
    <p>Kies welke meldingen je op deze telefoon wilt krijgen.</p>
    <ul class="switches">${pushCfg.kinds.map((k) => `<li><span>${esc(k.label)}</span>
      <label class="switch"><input type="checkbox" data-kind="${k.key}" ${prefs[k.key] ? "checked" : ""} aria-label="${esc(k.label)}"><span></span></label></li>`).join("")}</ul>
    <div class="btns">
      <button class="btn ghost" id="pushTest">Stuur een testmelding</button>
      <button class="btn ghost" id="pushMorning">Stuur het ochtendbericht nu</button>
      <button class="btn ghost" id="pushEvening">Stuur het avondoverzicht nu</button>
      <button class="btn ghost" id="pushExport">Voorbeeld terugleverbericht</button>
      <button class="btn ghost" id="pushOff">Meldingen uitzetten</button>
    </div>
    <div class="push-msg" id="pushMsg"></div>`;
  box.querySelectorAll("input[data-kind]").forEach((i) => i.addEventListener("change", async () => {
    try {
      await postJSON("/api/push/prefs", { endpoint: sub.endpoint, prefs: { [i.dataset.kind]: i.checked } });
      pushMsg("Opgeslagen.");
    } catch (err) { i.checked = !i.checked; pushMsg(`Opslaan lukte niet: ${err.message}`, true); }
  }));
  $("#pushTest").addEventListener("click", () => postJSON("/api/push/test", { endpoint: sub.endpoint })
    .then(() => pushMsg("Testmelding verstuurd.")).catch((err) => pushMsg(`Versturen lukte niet: ${err.message}`, true)));
  $("#pushExport").addEventListener("click", () => postJSON("/api/push/test", { endpoint: sub.endpoint, kind: "export" })
    .then(() => pushMsg("Voorbeeld verstuurd.")).catch((err) => pushMsg(`Versturen lukte niet: ${err.message}`, true)));
  $("#pushMorning").addEventListener("click", () => postJSON("/api/push/test", { endpoint: sub.endpoint, kind: "morning" })
    .then(() => pushMsg("Ochtendbericht verstuurd.")).catch((err) => pushMsg(`Versturen lukte niet: ${err.message}`, true)));
  $("#pushEvening").addEventListener("click", () => postJSON("/api/push/test", { endpoint: sub.endpoint, kind: "evening" })
    .then(() => pushMsg("Avondoverzicht verstuurd.")).catch((err) => pushMsg(`Versturen lukte niet: ${err.message}`, true)));
  $("#pushOff").addEventListener("click", turnOff);
}

/* ================= airco ================= */
const ac = { data: null, busy: new Set(), msg: {}, timerOpen: null, timerTime: {}, allMsg: null };
// "90" -> "1½ uur", "45" -> "45 min", "150" -> "2 u 30 min"
function timerLabel(m) {
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60), r = m % 60;
  if (!r) return `${h} uur`;
  if (r === 30) return `${h}½ uur`;
  return `${h} u ${r} min`;
}
const CLOCK_SVG = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="12" cy="13" r="8"/><path d="M12 9v4l2.5 2.5M9 2h6"/></svg>`;
const AC_MODES = [["auto", "Auto"], ["cool", "Koelen"], ["heat", "Verwarmen"], ["dry", "Drogen"], ["fan", "Ventileren"]];
const AC_FANS = [["auto", "Auto"], ["quiet", "Stil"], ["low", "Laag"], ["medium", "Midden"], ["high", "Hoog"]];
const AC_AIRS = [["3d", "3D-auto"], ["swing", "Op en neer"], ["up", "Omhoog"], ["mid", "Midden"], ["down", "Omlaag"]];
const AC_DOING = { cool: "Koelt", heat: "Verwarmt", dry: "Droogt", auto: "Regelt", fan: "Ventileert" };

async function loadAircon() {
  ac.data = await getJSON("/api/aircon");
  $("#acWrap").hidden = !ac.data.configured;
  renderAircon();
}
function loadClimate() {
  loadAircon().catch(showAcError);
  loadHeating().catch(showHeatError);
  // weekoverzicht: hooguit eens per 5 minuten opnieuw (de rest van Klimaat ververst elke 10 s)
  if (!hs.editing && Date.now() - hs.loadedAt > 300000) loadHeatStats().catch(() => {});
}
function showAcError(e) {
  const box = $("#acError");
  box.hidden = false;
  box.textContent = `De airco's konden niet worden opgehaald: ${e.message || e}`;
}

function acStatus(u) {
  if (!u.online) return ["down", u.error ? `Niet bereikbaar: ${u.error}` : "Niet bereikbaar"];
  if (u.fault) return ["down", `Storing ${u.fault}, zie de Smart M-Air-app`];
  if (!u.on) return ["", "Uit"];
  if (u.mode === "fan") return ["run", `Ventileert, ongeveer ${fmtW(u.power_w)}`];
  if (u.compressor) return ["run", `${AC_DOING[u.mode] || "Draait"}, ongeveer ${fmtW(u.power_w)}`];
  return ["", "Aan, temperatuur bereikt"];
}

function acCard(u, canControl) {
  const busy = ac.busy.has(u.id);
  const dis = !canControl || busy || !u.online || u.on == null ? "disabled" : "";
  const [cls, text] = acStatus(u);
  const shown = acPending[u.id]?.target ?? u.target;  // nog aan het tikken: toon wat er gekozen is
  const target = shown == null ? "–" : `${nl1.format(shown)} °C`;
  const room = u.room_temp == null ? "–" : `${nl1.format(u.room_temp)} °C`;
  const msg = ac.msg[u.id];
  const sw = canControl
    ? `<label class="switch" title="${u.on ? "Uitzetten" : "Aanzetten"}"><input type="checkbox" data-act="power" ${u.on ? "checked" : ""} ${dis} aria-label="${esc(u.name)} ${u.on ? "uitzetten" : "aanzetten"}"><span></span></label>`
    : "";
  return `<div class="card ac-card${u.on ? "" : " off"}${busy ? " busy" : ""}" data-id="${esc(u.id)}">
    <div class="ac-top"><div><h3>${esc(u.name)}</h3><p class="ac-status ${cls}"><span class="st"></span>${esc(text)}</p></div>${sw}</div>
    <div class="ac-temp">
      <div class="ac-room">In de kamer<strong>${room}</strong></div>
      <div class="ac-set">
        ${canControl ? `<button data-act="down" ${dis || (u.target <= u.min ? "disabled" : "")} aria-label="Een halve graad lager">−</button>` : ""}
        <output aria-live="polite">${target}<small>ingesteld</small></output>
        ${canControl ? `<button data-act="up" ${dis || (u.target >= u.max ? "disabled" : "")} aria-label="Een halve graad hoger">+</button>` : ""}
      </div>
    </div>
    <div class="ac-row"><span class="ac-lbl">Stand</span>
      <div class="ac-modes" role="group" aria-label="Stand">
        ${AC_MODES.map(([k, l]) => `<button data-act="mode" data-mode="${k}" aria-pressed="${u.mode === k}" ${dis}>${l}</button>`).join("")}
      </div>
    </div>
    <div class="ac-row"><span class="ac-lbl">Luchtstroom</span>
      <div class="ac-modes" role="group" aria-label="Luchtstroom">
        ${AC_AIRS.filter(([k]) => k !== "3d" || u.has_3d !== false).map(([k, l]) => `<button data-act="air" data-air="${k}" aria-pressed="${u.air === k}" ${dis}>${l}</button>`).join("")}
      </div>
    </div>
    <div class="ac-row"><span class="ac-lbl">Ventilator</span>
      <div class="ac-modes" role="group" aria-label="Ventilator">
        ${AC_FANS.map(([k, l]) => `<button data-act="fan" data-fan="${k}" aria-pressed="${u.fan === k}" ${dis}>${l}</button>`).join("")}
      </div>
    </div>
    ${acTimerRow(u, canControl, busy)}
    <p class="ac-msg${msg && msg.err ? " err" : ""}">${busy ? "Bezig, de airco krijgt de opdracht…" : msg ? esc(msg.text) : ""}</p>
  </div>`;
}

/* ---- uit-timers ---- */
function fmtLeft(sec) {
  const m = Math.max(1, Math.round(sec / 60));
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60), r = m % 60;
  return r ? `${h} u ${r} min` : `${h} uur`;
}
function timerWhen(offAt) {
  const left = offAt - Date.now() / 1000;
  const day = localDate(new Date(offAt * 1000)) === localDate() ? "" : " morgen";
  return `<strong>${clock(offAt)}</strong>${day} <span>(nog ${fmtLeft(left)})</span>`;
}
function defaultTimerTime() {
  const d = new Date(Date.now() + 2 * 3600 * 1000);
  d.setMinutes(Math.ceil(d.getMinutes() / 15) * 15, 0, 0);
  return d.toTimeString().slice(0, 5);
}
function timerPicker(scope, dis) {
  const val = ac.timerTime[scope] || defaultTimerTime();
  return `<div class="ac-picker" data-scope="${esc(scope)}">
    <span class="ac-lbl">${scope === "all" ? "Alle airco's die aan staan uitzetten over" : "Uitzetten over"}</span>
    <div class="ac-modes" role="group" aria-label="Uitzetten over">
      ${((ac.data && ac.data.timer_minutes) || [30, 60, 90, 120, 180]).map((m) => `<button data-act="timer-min" data-min="${m}" ${dis}>${timerLabel(m)}</button>`).join("")}
    </div>
    <div class="ac-at">
      <label>of om <input type="time" data-act="timer-time" value="${esc(val)}" ${dis}></label>
      <button class="btn" data-act="timer-at" ${dis}>Instellen</button>
      <button class="linkbtn" data-act="timer-close">Annuleren</button>
    </div>
  </div>`;
}
function acTimerRow(u, canControl, busy) {
  if (!canControl) return u.off_at ? `<p class="ac-timer-on">${CLOCK_SVG}<span>Gaat uit om ${timerWhen(u.off_at)}</span></p>` : "";
  const dis = busy || !u.online ? "disabled" : "";
  if (u.off_at) {
    return `<div class="ac-timer-on">${CLOCK_SVG}<span>Gaat uit om ${timerWhen(u.off_at)}</span>
      <button class="linkbtn" data-act="timer-stop" ${dis}>Timer stoppen</button></div>`;
  }
  if (!u.on) return "";
  if (ac.timerOpen === u.id) return timerPicker(u.id, dis);
  return `<button class="ac-timer-btn" data-act="timer-open" ${dis}>${CLOCK_SVG}Timer: na een tijd uitzetten</button>`;
}
function renderAcAll(d, units) {
  const box = $("#acAll");
  const on = units.filter((u) => u.online && u.on);
  const timed = units.filter((u) => u.off_at);
  if (!d.control || (on.length < 2 && !timed.length && ac.timerOpen !== "all")) {
    box.hidden = true;
    if (ac.timerOpen === "all") ac.timerOpen = null;
    return;
  }
  box.hidden = false;
  const msg = ac.allMsg;
  const busy = ac.busy.has("all");
  const dis = busy ? "disabled" : "";
  let html = "";
  if (ac.timerOpen === "all") html += timerPicker("all", dis);
  else {
    html += `<div class="ac-all-row">`;
    if (on.length >= 2) html += `<button class="ac-timer-btn" data-act="timer-open" ${dis}>${CLOCK_SVG}Alle airco's na een tijd uitzetten</button>`;
    if (timed.length >= 2) html += `<button class="linkbtn" data-act="timer-stop-all" ${dis}>Alle ${timed.length} timers stoppen</button>`;
    html += `</div>`;
  }
  html += `<p class="ac-msg${msg && msg.err ? " err" : ""}">${busy ? "Bezig…" : msg ? esc(msg.text) : ""}</p>`;
  box.innerHTML = html;
}
function timerAt(scope) {
  const v = ac.timerTime[scope] || defaultTimerTime();
  const [h, m] = v.split(":").map(Number);
  if (Number.isNaN(h) || Number.isNaN(m)) return null;
  const d = new Date();
  d.setHours(h, m, 0, 0);
  if (d.getTime() <= Date.now() + 30000) d.setDate(d.getDate() + 1);  // al voorbij: morgen
  return Math.round(d.getTime() / 1000);
}
async function acTimer(scope, body) {
  const all = scope === "all";
  ac.busy.add(scope);
  if (all) ac.allMsg = null; else ac.msg[scope] = null;
  renderAircon();
  try {
    if (all) {
      const r = await postJSON("/api/aircon/timer", body);
      for (const u of ac.data.units) if (r.units.includes(u.id)) u.off_at = r.off_at;
      ac.allMsg = { text: `${r.units.length === 1 ? "De airco gaat" : `${r.units.length} airco's gaan`} uit om ${clock(r.off_at)}.` };
    } else {
      const unit = await postJSON(`/api/aircon/${encodeURIComponent(scope)}/timer`, body);
      const i = ac.data.units.findIndex((u) => u.id === scope);
      if (i >= 0) ac.data.units[i] = unit;
      ac.msg[scope] = { text: "Timer ingesteld." };
    }
    ac.timerOpen = null;
  } catch (e) {
    const m = { text: `Lukte niet: ${e.message || e}`, err: true };
    if (all) ac.allMsg = m; else ac.msg[scope] = m;
  } finally {
    ac.busy.delete(scope);
    renderAircon();
  }
}
async function acTimerStop(scope) {
  const all = scope === "all";
  ac.busy.add(scope);
  renderAircon();
  try {
    await sendJSON(all ? "/api/aircon/timer" : `/api/aircon/${encodeURIComponent(scope)}/timer`, "DELETE");
    for (const u of ac.data.units) if (all || u.id === scope) u.off_at = null;
    const m = { text: all ? "Alle timers zijn gestopt." : "Timer gestopt; de airco blijft aan." };
    if (all) ac.allMsg = m; else ac.msg[scope] = m;
  } catch (e) {
    const m = { text: `Lukte niet: ${e.message || e}`, err: true };
    if (all) ac.allMsg = m; else ac.msg[scope] = m;
  } finally {
    ac.busy.delete(scope);
    renderAircon();
  }
}
function onTimerClick(b, scope) {
  const act = b.dataset.act;
  if (act === "timer-open") { ac.timerOpen = scope; renderAircon(); }
  else if (act === "timer-close") { ac.timerOpen = null; renderAircon(); }
  else if (act === "timer-min") acTimer(scope, { minutes: Number(b.dataset.min) });
  else if (act === "timer-at") {
    const at = timerAt(scope);
    if (at) acTimer(scope, { at });
  }
  else if (act === "timer-stop") acTimerStop(scope);
  else if (act === "timer-stop-all") acTimerStop("all");
  else return false;
  return true;
}

function renderAircon() {
  const d = ac.data;
  if (!d) return;
  $("#acError").hidden = true;
  if (!d.configured) return;
  const units = d.units || [];
  const on = units.filter((u) => u.online && u.on).length;
  const total = units.reduce((a, u) => a + (u.online && u.power_w ? u.power_w : 0), 0);
  $("#acSummary").textContent = units.length
    ? `${on ? `${on} van de ${units.length} aan` : "Alle airco's uit"}${on ? `, samen ongeveer ${fmtW(total)}` : ""}`
    : "Verbinden met de airco's…";
  $("#acUnits").innerHTML = units.map((u) => acCard(u, d.control)).join("");
  renderAcAll(d, units);
}

async function acCommand(id, changes, okText) {
  ac.busy.add(id);
  ac.msg[id] = null;
  renderAircon();
  try {
    const unit = await postJSON(`/api/aircon/${encodeURIComponent(id)}`, changes);
    const i = ac.data.units.findIndex((u) => u.id === id);
    if (i >= 0) ac.data.units[i] = unit;
    ac.msg[id] = { text: okText(unit) };
  } catch (e) {
    ac.msg[id] = { text: `Lukte niet: ${e.message || e}`, err: true };
  } finally {
    ac.busy.delete(id);
    renderAircon();
    pollLive();
  }
}

// Temperatuurknoppen: een paar tikken snel achter elkaar worden één opdracht.
const acPending = {};
function acNudge(u, delta) {
  const p = acPending[u.id] || (acPending[u.id] = { target: u.target });
  p.target = Math.min(u.max, Math.max(u.min, Math.round((p.target + delta) * 2) / 2));
  const card = $(`.ac-card[data-id="${CSS.escape(u.id)}"] output`);
  if (card) card.innerHTML = `${nl1.format(p.target)} °C<small>ingesteld</small>`;
  clearTimeout(p.t);
  p.t = setTimeout(() => {
    delete acPending[u.id];
    if (p.target !== u.target) acCommand(u.id, { target: p.target }, (x) => `Ingesteld op ${nl1.format(x.target)} °C.`);
  }, 900);
}

function initAircon() {
  $("#acUnits").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-act]");
    if (!b || b.disabled) return;
    const id = b.closest(".ac-card").dataset.id;
    const u = ac.data.units.find((x) => x.id === id);
    if (!u) return;
    if (onTimerClick(b, id)) return;
    if (b.dataset.act === "up") acNudge(u, 0.5);
    else if (b.dataset.act === "down") acNudge(u, -0.5);
    else if (b.dataset.act === "air") {
      const label = AC_AIRS.find(([k]) => k === b.dataset.air)[1];
      acCommand(id, { air: b.dataset.air }, () => `Luchtstroom staat op ${b.dataset.air === "3d" ? label : label.toLowerCase()}.`);
    }
    else if (b.dataset.act === "fan") {
      const label = AC_FANS.find(([k]) => k === b.dataset.fan)[1].toLowerCase();
      acCommand(id, { fan: b.dataset.fan }, () => `Ventilator staat op ${label}.`);
    }
    else if (b.dataset.act === "mode") {
      const label = AC_MODES.find(([k]) => k === b.dataset.mode)[1].toLowerCase();
      acCommand(id, { mode: b.dataset.mode }, () => `Staat aan op ${label}.`);
    }
  });
  $("#acAll").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-act]");
    if (b && !b.disabled) onTimerClick(b, "all");
  });
  // Onthoud de ingevulde tijd, ook als de kaart opnieuw wordt getekend.
  $("#view-klimaat").addEventListener("input", (e) => {
    const inp = e.target.closest("input[data-act=timer-time]");
    if (inp) ac.timerTime[inp.closest(".ac-picker").dataset.scope] = inp.value;
  });
  $("#acUnits").addEventListener("change", (e) => {
    const inp = e.target.closest("input[data-act=power]");
    if (!inp) return;
    const id = inp.closest(".ac-card").dataset.id;
    acCommand(id, { on: inp.checked }, (x) => (x.on ? "Staat aan." : "Staat uit."));
  });
}

/* ================= verwarming (tado) ================= */
const heat = { data: null, busy: new Set(), msg: {}, pending: {}, awayOpen: null, awayValue: null };

async function loadHeating() {
  heat.data = await getJSON("/api/heating");
  $("#heatWrap").hidden = !heat.data.configured;
  renderHeating();
}
function showHeatError(e) {
  const box = $("#heatError");
  box.hidden = false;
  box.textContent = `De verwarming kon niet worden opgehaald: ${e.message || e}`;
}

function heatStatus(r) {
  if (r.online === false) return ["down", "Geen verbinding met de thermostaat"];
  if (r.window_open) return ["down", "Raam open, verwarming staat even uit"];
  if (!r.on) return ["", r.mode === "schedule" ? "Uit volgens schema" : "Uit (vorstbeveiliging)"];
  if (r.heating_pct > 0) return ["heat", `Verwarmt (${nl0.format(r.heating_pct)}%)`];
  return ["", "Op temperatuur"];
}

function heatModeLine(r) {
  if (r.pending) return "Opdracht verstuurd; tado bevestigt bij de volgende update.";
  if (r.mode === "boost") return "Boost staat aan.";
  if (r.mode === "manual") {
    if (isAway(r)) return `Afwezig tot ${when(r.manual_until)}, daarna weer volgens schema.`;
    if (r.manual_until) return `Handmatig tot ${clock(r.manual_until)}, daarna weer volgens schema.`;
    if (r.manual_type === "NEXT_TIME_BLOCK") return "Handmatig tot het volgende blok in het schema.";
    return "Handmatig, tot je het terugzet op schema.";
  }
  if (r.next_change_at) {
    const to = r.next_change_target == null ? "uit" : `${nl1.format(r.next_change_target)} °C`;
    return `Volgens schema. Om ${clock(r.next_change_at)} naar ${to}.`;
  }
  return "Volgens schema.";
}

// Dag erbij als het niet vandaag is: "13:30" of "zo 13:30".
const when = (ts) => {
  ts = Math.round(ts / 60) * 60;  // tado's timer loopt op de seconde: 21:29:58 is 21:30
  const d = new Date(ts * 1000);
  return localDate(d) === localDate() ? clock(ts) : `${d.toLocaleDateString("nl-NL", { weekday: "short" })} ${clock(ts)}`;
};
const awaySettings = () => (heat.data && heat.data.away) || { temp: 16, lead_hours: 2.5 };
// Afwezig = een tado-timer op de afwezig-temperatuur (of lager).
const isAway = (r) => r.mode === "manual" && r.manual_type === "TIMER" && r.manual_until && r.target != null && r.target <= awaySettings().temp + 0.25;

function awayBlock(r, dis) {
  const a = awaySettings();
  if (isAway(r)) {
    const back = r.manual_until + a.lead_hours * 3600;
    return `<button class="btn away stop" data-act="hschedule" ${dis}>Ik ben thuis<small>Afwezig: ${nl1.format(r.target)} °C. Om ${when(r.manual_until)} warmt het huis weer op, op tijd voor ${when(back)}. Tik om nu al terug te gaan naar het schema.</small></button>`;
  }
  if (heat.awayOpen === r.id) {
    return `<form class="away-form" data-room="${esc(r.id)}">
      <label>Hoe laat ben je terug? <input type="datetime-local" name="until" value="${heat.awayValue || defaultReturn()}" min="${localDate()}T00:00" required></label>
      <div class="away-btns"><button class="btn" type="submit" ${dis}>Zet op afwezig</button><button class="btn ghost" type="button" data-act="haway-cancel">Annuleer</button></div>
      <p class="hint">Tot ${nl1.format(a.lead_hours)} uur voor je terugkomt staat de kamer op ${nl1.format(a.temp)} °C. Daarna warmt de warmtepomp rustig op. Voor een paar uur weg loont het niet; dan kun je hem gewoon laten staan.</p>
    </form>`;
  }
  return `<button class="btn away" data-act="haway" ${dis}>Afwezig<small>Ik ben een dag of langer weg</small></button>`;
}

function defaultReturn() {
  // Standaard: vandaag om 18:00, of morgen als dat al (bijna) geweest is.
  const d = new Date();
  if (d.getHours() >= 14) d.setDate(d.getDate() + 1);
  return `${localDate(d)}T18:00`;
}

function comfortBtn(r, dis) {
  const c = (heat.data && heat.data.comfort) || { temp: 21, hours: 3 };
  const warming = r.mode === "manual" && r.manual_type === "TIMER" && r.manual_until && !isAway(r);
  // Tijdens het opwarmen wordt dezelfde knop "Stop opwarmen": per ongeluk getikt is zo hersteld.
  if (warming) {
    return `<button class="btn comfort stop" data-act="hschedule" ${dis}>Stop opwarmen<small>warmt nu op tot ${clock(r.manual_until)}; tik om terug te gaan naar het schema</small></button>`;
  }
  return `<button class="btn comfort" data-act="hcomfort" ${dis}>Opwarmen naar ${nl1.format(c.temp)} °C<small>${nl0.format(c.hours)} uur, daarna weer volgens schema</small></button>`;
}

function heatCard(r) {
  const busy = heat.busy.has(r.id);
  const dis = busy || r.online === false ? "disabled" : "";
  const [cls, text] = heatStatus(r);
  const shown = heat.pending[r.id]?.target ?? r.target;
  const target = shown == null ? "uit" : `${nl1.format(shown)} °C`;
  const msg = heat.msg[r.id];
  return `<div class="card ac-card${r.on ? "" : " off"}${busy ? " busy" : ""}" data-room="${esc(r.id)}">
    <div class="ac-top"><div><h3>${esc(r.name)}</h3><p class="ac-status ${cls}"><span class="st"></span>${esc(text)}</p></div></div>
    <div class="ac-temp">
      <div class="ac-room">In de kamer<strong>${r.room_temp == null ? "–" : `${nl1.format(r.room_temp)} °C`}</strong>${r.humidity != null ? `<span class="ac-sub">vochtigheid ${nl0.format(r.humidity)}%</span>` : ""}</div>
      <div class="ac-set">
        <button data-act="hdown" ${dis || (shown != null && shown <= 5 ? "disabled" : "")} aria-label="Een halve graad lager">−</button>
        <output aria-live="polite">${target}<small>ingesteld</small></output>
        <button data-act="hup" ${dis || (shown != null && shown >= 25 ? "disabled" : "")} aria-label="Een halve graad hoger">+</button>
      </div>
    </div>
    ${comfortBtn(r, dis)}
    ${awayBlock(r, dis)}
    <div class="ac-row">
      <div class="ac-modes" role="group" aria-label="Stand">
        <button data-act="hschedule" aria-pressed="${r.mode === "schedule"}" ${dis}>Volgens schema</button>
        <button data-act="hoff" aria-pressed="${!r.on && r.mode !== "schedule"}" ${dis}>Uit</button>
      </div>
    </div>
    <p class="ac-msg${msg && msg.err ? " err" : ""}">${busy ? "Bezig, tado krijgt de opdracht…" : msg ? esc(msg.text) : esc(heatModeLine(r))}</p>
  </div>`;
}

function renderHeating() {
  const d = heat.data;
  if (!d || !d.configured) return;
  $("#heatError").hidden = !d.error;
  if (d.error) $("#heatError").textContent = `tado: ${d.error}`;
  const t = d.tado || {};
  if (!t.linked) {
    $("#heatSummary").textContent = "";
    $("#heatRooms").innerHTML = `<div class="card ac-card">
      <h3>Koppel tado</h3>
      ${t.login ? `<p>Open de link en log in met het tado-account. Controleer dat de code <strong>${esc(t.login.user_code)}</strong> is. Daarna verschijnen de kamers hier vanzelf.</p>
        <p><a class="btn" href="${esc(t.login.url)}" target="_blank" rel="noopener">Inloggen bij tado</a></p>`
      : `<p>Koppel eenmalig het tado-account, dan kun je hier de temperatuur per kamer instellen.</p>
        <p><button class="btn" data-act="hlogin">Koppel tado</button></p>`}
    </div>`;
    $("#heatNote").textContent = "";
    return;
  }
  const rooms = d.rooms || [];
  const warm = rooms.filter((r) => r.heating_pct > 0).length;
  $("#heatSummary").textContent = rooms.length ? (warm ? `${warm} van de ${rooms.length} kamers verwarmen` : "Geen kamer verwarmt nu") : "Kamers ophalen…";
  $("#heatRooms").innerHTML = rooms.map(heatCard).join("");
  const upd = d.updated ? `Bijgewerkt om ${clock(d.updated)}. ` : "";
  const left = t.remaining != null ? `Nog ${t.remaining} aanvragen bij tado vandaag. ` : "";
  const until = t.termination === "manual" ? "Een handmatige temperatuur blijft staan tot je hem terugzet op schema." : "Een handmatige temperatuur geldt tot het volgende blok in het schema.";
  $("#heatNote").innerHTML = `${esc(upd)}${esc(left)}${esc(until)} <button class="linkbtn" data-act="hlogout">tado ontkoppelen</button>`;
}

async function heatCommand(id, changes, okText) {
  heat.busy.add(id);
  heat.msg[id] = null;
  renderHeating();
  try {
    const room = await postJSON(`/api/heating/${encodeURIComponent(id)}`, changes);
    const i = heat.data.rooms.findIndex((r) => String(r.id) === String(id));
    if (i >= 0) heat.data.rooms[i] = room;
    heat.msg[id] = { text: okText(room) };
  } catch (e) {
    heat.msg[id] = { text: `Lukte niet: ${e.message || e}`, err: true };
  } finally {
    heat.busy.delete(id);
    delete heat.pending[id];
    renderHeating();
  }
}

function heatNudge(r, delta) {
  const p = heat.pending[r.id] || (heat.pending[r.id] = { target: r.target ?? 20 });
  p.target = Math.min(25, Math.max(5, Math.round((p.target + delta) * 2) / 2));
  const out = $(`.ac-card[data-room="${CSS.escape(String(r.id))}"] output`);
  if (out) out.innerHTML = `${nl1.format(p.target)} °C<small>ingesteld</small>`;
  clearTimeout(p.t);
  p.t = setTimeout(() => heatCommand(r.id, { target: p.target }, (x) => `Ingesteld op ${nl1.format(x.target)} °C.`), 1200);
}

function initHeating() {
  $("#heatRooms").addEventListener("click", async (e) => {
    const b = e.target.closest("button[data-act]");
    if (!b || b.disabled) return;
    if (b.dataset.act === "hlogin") {
      b.disabled = true;
      try { await postJSON("/api/heating/login", {}); } catch (err) { showHeatError(err); }
      return loadHeating().catch(showHeatError);
    }
    const id = b.closest(".ac-card").dataset.room;
    const r = heat.data.rooms.find((x) => String(x.id) === id);
    if (!r) return;
    if (b.dataset.act === "hup") heatNudge(r, 0.5);
    else if (b.dataset.act === "hdown") heatNudge(r, -0.5);
    else if (b.dataset.act === "hcomfort") heatCommand(r.id, { mode: "comfort" }, (x) => `Warmt op naar ${nl1.format(x.target)} °C tot ${clock(x.manual_until)}.`);
    else if (b.dataset.act === "hschedule") heatCommand(r.id, { mode: "schedule" }, () => b.classList.contains("away") ? "Welkom thuis: weer volgens schema." : b.classList.contains("stop") ? "Opwarmen gestopt, weer volgens schema." : "Weer volgens schema.");
    else if (b.dataset.act === "haway") { heat.awayOpen = r.id; heat.awayValue = null; renderHeating(); }
    else if (b.dataset.act === "haway-cancel") { heat.awayOpen = null; renderHeating(); }
    else if (b.dataset.act === "hoff") heatCommand(r.id, { mode: "off" }, () => "Verwarming staat uit in deze kamer.");
  });
  // Het formulier wordt bij elke verversing opnieuw getekend: onthoud wat er al is ingevuld.
  $("#heatRooms").addEventListener("input", (e) => { if (e.target.name === "until") heat.awayValue = e.target.value; });
  $("#heatRooms").addEventListener("submit", (e) => {
    const f = e.target.closest(".away-form");
    if (!f) return;
    e.preventDefault();
    const until = new Date(f.until.value).getTime() / 1000;
    const a = awaySettings();
    if (until - Date.now() / 1000 < (a.lead_hours + 0.5) * 3600) {
      // Zo kort weg: het huis koelt nauwelijks af, dus lager zetten levert niets op.
      heat.awayOpen = null;
      heat.msg[f.dataset.room] = { text: until < Date.now() / 1000 ? "Die tijd is al geweest." : "Voor zo kort weg loont lager zetten niet. De verwarming blijft gewoon volgens schema." };
      return renderHeating();
    }
    heat.awayOpen = null;
    heatCommand(f.dataset.room, { mode: "away", until }, (x) => `Afwezig: ${nl1.format(x.target)} °C tot ${when(x.manual_until)}. Daarna warmt het huis op voor je thuiskomst.`);
  });
  $("#heatNote").addEventListener("click", async (e) => {
    if (!e.target.closest("[data-act=hlogout]")) return;
    if (!confirm("tado ontkoppelen? Je kunt daarna opnieuw koppelen.")) return;
    await postJSON("/api/heating/logout", {}).catch(showHeatError);
    loadHeating().catch(showHeatError);
  });
}

/* ================= navigatie ================= */
/* ================= verwarming per week ================= */
const hs = { data: null, editing: null, loadedAt: 0 };
const n1 = (v) => (v == null ? "–" : nl1.format(v));
const n2 = (v) => (v == null ? "–" : nl2.format(v));
const shortDay = (iso) => new Date(iso + "T12:00:00").toLocaleDateString("nl-NL", { day: "numeric", month: "short" });

async function loadHeatStats() {
  hs.data = await getJSON("/api/heatstats");
  hs.loadedAt = Date.now();
  $("#hsWrap").hidden = !(hs.data.weeks.length || (live && live.heatpump_w != null));
  renderHeatStats();
}

function renderHeatStats() {
  const d = hs.data;
  if (!d) return;
  // Belangrijkste eerst (op een telefoon past maar een deel; de rest is opzij te schuiven)
  const cols = [
    ["Buiten", (w) => (w.outdoor_temp == null ? "–" : `${n1(w.outdoor_temp)}°`)],
    ["Stroom per graaddag", (w) => (w.hp_kwh_per_dd == null ? "–" : `${n2(w.hp_kwh_per_dd)} kWh`)],
    ...(d.weeks.some((w) => w.fire_days) ? [["Vuurtje", (w) => (w.fire_days ? `🔥 ${w.fire_days} ${w.fire_days === 1 ? "dag" : "dagen"}` : "–")]] : []),
    ["Gas per graaddag", (w) => (w.gas_m3_per_dd == null ? "–" : `${nl2.format(w.gas_m3_per_dd)} m³`)],
    ["Warmtepomp", (w) => (w.hp_kwh == null ? "–" : `${n1(w.hp_kwh)} kWh`)],
    ["Gas", (w) => (w.gas_heating_m3 == null ? "–" : `${n1(w.gas_heating_m3)} m³` + (w.gas_days < w.days ? "*" : ""))],
    ["Ketel bij", (w) => (w.boiler_h == null ? "–" : `${n1(w.boiler_h)} uur`)],
    ["COP", (w) => n1(w.cop)],
    ["Aanvoer", (w) => (w.supply_temp == null ? "–" : `${nl0.format(w.supply_temp)}°`)],
    ["Streef", (w) => (w.target_supply_temp == null ? "–" : `${nl0.format(w.target_supply_temp)}°`)],
    ["Graaddagen", (w) => n1(w.degree_days)],
  ];
  const nowStart = (() => { const t = new Date(); t.setDate(t.getDate() - ((t.getDay() + 6) % 7)); return localDate(t); })();
  if (!d.weeks.length) {
    $("#hsTable").innerHTML = `<p class="hint">Nog geen gegevens. Vanaf nu wordt elke minuut bijgehouden wat de warmtepomp doet.</p>`;
  } else {
    $("#hsTable").innerHTML = `<table><thead><tr><th>Week van</th>${cols.map(([l]) => `<th>${l}</th>`).join("")}<th>Notitie</th></tr></thead><tbody>` +
      d.weeks.map((w) => `<tr class="${w.week_start === nowStart ? "now" : ""}"><td>${shortDay(w.week_start)}</td>` +
        cols.map(([, f]) => `<td>${f(w)}</td>`).join("") +
        `<td class="note" data-week="${w.week_start}">${hs.editing === w.week_start
          ? `<input type="text" maxlength="200" value="${esc(w.note)}" placeholder="bijv. stooklijn 55/35, eco aan">`
          : `<button type="button">${w.note ? esc(w.note) : "+ notitie"}</button>`}</td></tr>`).join("") +
      `</tbody></table>` +
      (d.weeks.some((w) => w.gas_days && w.gas_days < w.days) ? `<p class="hint">* Gas niet voor alle dagen van die week ingevuld.</p>` : "") +
      (d.weeks.some((w) => w.fire_days) ? `<p class="hint">🔥 Dagen met een vuurtje tellen wel mee in het totaal, maar niet bij stroom en gas per graaddag.</p>` : "");
    const inp = $("#hsTable td.note input");
    if (inp) { inp.focus(); inp.setSelectionRange(inp.value.length, inp.value.length); }
  }
  $("#hsTempSrc").textContent = (d.temp_source === "open-meteo"
    ? " De buitentemperatuur komt van Open-Meteo, zodat elke week met dezelfde bron wordt gerekend."
    : " De buitentemperatuur komt van de sensor van de warmtepomp.")
    + (d.weeks.some((w) => w.pump_source === "dewarmte" || w.pump_source === "gemengd")
      ? " Stroom en warmte van de warmtepomp komen uit zijn eigen meting (DeWarmte)." : "");
  renderFireDays(d.fire_days || []);
  // gaslijst en basis
  $("#gasList").innerHTML = d.gas.slice(0, 8).map((g) =>
    `<li>${shortDay(g.start)} t/m ${shortDay(g.end)}: <strong>${n2(g.m3)} m³</strong><button type="button" data-id="${g.id}" aria-label="Verwijder">verwijder</button></li>`).join("");
  const base = $("#gasBaseForm input");
  if (document.activeElement !== base) base.value = d.gas_base_m3_day ? nl2.format(d.gas_base_m3_day) : "";
}

function renderFireDays(days) {
  const on = new Set(days);
  const out = [];
  for (let i = 6; i >= 0; i--) {
    const t = new Date(); t.setDate(t.getDate() - i);
    const iso = localDate(t);
    const label = i === 0 ? "vandaag" : i === 1 ? "gisteren" : dayName(iso, { weekday: "short", day: "numeric" });
    out.push(`<button type="button" data-day="${iso}" aria-pressed="${on.has(iso)}">${on.has(iso) ? "🔥 " : ""}${label}</button>`);
  }
  $("#fireDays").innerHTML = out.join("");
}

async function saveNote(week, text) {
  hs.editing = null;
  $("#noteMsg").textContent = "";
  try {
    await postJSON("/api/heatstats/note", { week_start: week, text });
    const w = hs.data.weeks.find((x) => x.week_start === week);
    if (w) w.note = text.trim();
  } catch (e) {
    $("#noteMsg").textContent = `Notitie opslaan lukte niet: ${e.message || e}`;
  }
  renderHeatStats();
}

function gasMsg(text, err = false) {
  const m = $("#gasMsg");
  m.textContent = text;
  m.classList.toggle("err", err);
}

function lastWeekRange() {
  const t = new Date();
  const mon = new Date(t); mon.setDate(t.getDate() - ((t.getDay() + 6) % 7) - 7);
  const sun = new Date(mon); sun.setDate(mon.getDate() + 6);
  return [localDate(mon), localDate(sun)];
}

function initHeatStats() {
  $("#fireDays").addEventListener("click", async (ev) => {
    const b = ev.target.closest("button[data-day]");
    if (!b) return;
    const on = b.getAttribute("aria-pressed") !== "true";
    b.disabled = true;
    try {
      await postJSON("/api/fire", { day: b.dataset.day, on });
      $("#fireMsg").textContent = "";
      await loadHeatStats();
    } catch (e) {
      $("#fireMsg").textContent = `Opslaan lukte niet: ${e.message || e}`;
      b.disabled = false;
    }
  });
  const f = $("#gasForm");
  const [s, e] = lastWeekRange();
  f.start.value = s; f.end.value = e;
  f.end.max = localDate(); f.start.max = localDate();
  f.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    const btn = f.querySelector("button");
    btn.disabled = true;
    try {
      await postJSON("/api/heatstats/gas", { start: f.start.value, end: f.end.value, m3: f.m3.value });
      gasMsg(`Opgeslagen: ${f.m3.value} m³ van ${shortDay(f.start.value)} t/m ${shortDay(f.end.value)}.`);
      f.m3.value = "";
      await loadHeatStats();
    } catch (err) {
      gasMsg(`Lukte niet: ${err.message || err}`, true);
    } finally {
      btn.disabled = false;
    }
  });
  $("#gasList").addEventListener("click", async (ev) => {
    const b = ev.target.closest("button[data-id]");
    if (!b) return;
    try {
      await sendJSON(`/api/heatstats/gas/${b.dataset.id}`, "DELETE");
      gasMsg("Verwijderd.");
      await loadHeatStats();
    } catch (err) {
      gasMsg(`Lukte niet: ${err.message || err}`, true);
    }
  });
  const bf = $("#gasBaseForm");
  bf.addEventListener("submit", async (ev) => {
    ev.preventDefault();
    try {
      const r = await postJSON("/api/heatstats/gas-base", { m3: bf.m3.value || "0" });
      gasMsg(`Opgeslagen: ${nl2.format(r.gas_base_m3_day)} m³ per dag voor douchen en koken.`);
      await loadHeatStats();
    } catch (err) {
      gasMsg(`Lukte niet: ${err.message || err}`, true);
    }
  });
  const tbl = $("#hsTable");
  tbl.addEventListener("click", (ev) => {
    const td = ev.target.closest("td.note");
    if (!td || hs.editing) return;
    if (ev.target.closest("button")) { hs.editing = td.dataset.week; renderHeatStats(); }
  });
  tbl.addEventListener("keydown", (ev) => {
    const inp = ev.target.closest("td.note input");
    if (!inp) return;
    if (ev.key === "Enter") { ev.preventDefault(); inp.blur(); }
    if (ev.key === "Escape") { hs.editing = null; renderHeatStats(); }
  });
  tbl.addEventListener("focusout", (ev) => {
    const inp = ev.target.closest("td.note input");
    if (inp && hs.editing) saveNote(inp.closest("td").dataset.week, inp.value);
  });
}


/* ================= dagrapport ================= */
const rep = { day: localDate(), data: null };

function addDays(iso, n) {
  const d = new Date(iso + "T12:00:00");
  d.setDate(d.getDate() + n);
  return localDate(d);
}

async function loadReport(day) {
  rep.day = day || localDate();
  $("#repLabel").textContent = rep.day === localDate() ? "Vandaag" : dayName(rep.day, { weekday: "long", day: "numeric", month: "long" });
  $("#repNext").disabled = rep.day >= localDate();
  const d = rep.data = await getJSON(`/api/report?day=${rep.day}`);
  $("#repPrev").disabled = !!d.first_day && rep.day <= d.first_day;
  $("#repTitle").textContent = d.has_data ? d.title.replace(/^Vandaag/, d.is_today ? "Vandaag" : dayName(d.day, { weekday: "long" }).replace(/^./, (c) => c.toUpperCase())) : "Voor deze dag zijn nog geen gegevens";

  // verwachting van die ochtend
  const f = d.forecast, box = $("#repForecast");
  if (f && (f.sun_hours != null || f.solar_kwh != null)) {
    const parts = [];
    if (f.sun_hours != null) parts.push(f.sun_hours < 0.75 ? "nauwelijks zon" : `zo'n ${nl0.format(Math.max(1, Math.round(f.sun_hours)))} uur zon`);
    const lead = parts.join("").replace(/^./, (c) => c.toUpperCase());
    let html = `<h3>${d.is_today ? "Verwachting voor vandaag" : "Verwachting van die ochtend"}</h3><p>${lead}`;
    if (f.sun_window && f.sun_hours >= 0.75) html += `, vooral tussen ${clock(f.sun_window.start)} en ${clock(f.sun_window.end)}`;
    html += ".</p>";
    if (f.solar_kwh != null && d.totals) {
      html += `<p class="vs">Verwacht ${fmtKwh(f.solar_kwh * 1000)}, ${d.is_today ? "tot nu toe" : ""} opgewekt <strong>${fmtKwh(d.totals.solar_wh)}</strong>.</p>`.replace(",  opgewekt", ", opgewekt");
    }
    if (f.block) html += `<p>Meeste stroom over tussen ${clock(f.block.start)} en ${clock(f.block.end)} (tot ${nl1.format(f.block.surplus_w / 1000)} kW).</p>`;
    box.innerHTML = html;
    box.hidden = false;
  } else box.hidden = true;

  // het verhaal
  $("#repStory").innerHTML = d.story.length ? d.story.map((p) => `<p>${esc(p)}</p>`).join("")
    : `<p class="rep-empty">${d.is_today ? "Er is vandaag nog te weinig gemeten voor een rapport." : "Er is voor deze dag niets gemeten."}</p>`;

  // per uur: opwek tegenover verwachting en verbruik
  const hrs = d.hours || [];
  $("#repChartCard").hidden = !hrs.some((h) => h.solar_wh || h.house_wh || h.forecast_wh);
  drawReportChart();

  // cijfers
  const t = d.totals;
  const tile = (k, c, v, sub = "") => `<div class="tile"><div class="k">${c ? `<i style="--c:${c}"></i>` : ""}${k}</div><div class="v">${v}</div>${sub ? `<div class="s">${sub}</div>` : ""}</div>`;
  const kwh = (wh) => `${fmtKwh(wh, false)}<small>kWh</small>`;
  $("#repTiles").innerHTML = !t ? "" : [
    tile("Eigen stroom", "", t.self_sufficiency == null ? "–" : `${nl0.format(t.self_sufficiency)}<small>%</small>`, "van het verbruik"),
    tile("Opgewekt", COLORS.sun, kwh(t.solar_wh)),
    tile("Verbruikt", COLORS.house, kwh(t.house_wh)),
    tile("Warmtepomp", COLORS.hp, kwh(t.heatpump_wh)),
    tile("Van het net", COLORS.grid, kwh(t.import_wh)),
    tile("Teruggeleverd", COLORS.grid, kwh(t.export_wh)),
    ...(t.charge_wh + t.discharge_wh >= 50 ? [tile("Uit de batterij", COLORS.batt, kwh(t.discharge_wh), `geladen ${fmtKwh(t.charge_wh)}`)] : []),
    ...(d.money && t.net_cost != null ? [tile("Kosten", "", eur(t.net_cost), "afname min teruglevering")] : []),
  ].join("");
  $("#repTiles").hidden = !t;
}

function drawReportChart() {
  const d = rep.data, el = $("#repChart");
  if (!d || $("#repChartCard").hidden) return;
  const byH = new Map((d.hours || []).map((h) => [h.hour, h]));
  const first = Math.min(6, ...[...byH.keys()].filter((h) => (byH.get(h).solar_wh || byH.get(h).forecast_wh)));
  const last = Math.max(20, ...[...byH.keys()].filter((h) => (byH.get(h).solar_wh || byH.get(h).forecast_wh)));
  const hours = [];
  for (let h = first; h <= last; h++) hours.push(byH.get(h) || { hour: h });
  const w = el.clientWidth || 600, H = el.clientHeight || 220, padL = 34, padB = 22, padT = 8;
  const max = Math.max(500, ...hours.map((h) => Math.max(h.solar_wh || 0, h.forecast_wh || 0, h.house_wh || 0))) * 1.08;
  const bw = (w - padL) / hours.length;
  const y = (v) => padT + (H - padT - padB) * (1 - v / max);
  const step = max > 4000 ? 1000 : 500;
  let svg = `<svg viewBox="0 0 ${w} ${H}" role="img" aria-label="Opwek, verwachting en verbruik per uur">`;
  for (let v = 0; v <= max; v += step) {
    svg += `<line x1="${padL}" x2="${w}" y1="${y(v)}" y2="${y(v)}" stroke="var(--rule)"/><text x="${padL - 6}" y="${y(v) + 4}" text-anchor="end" font-size="11" fill="var(--ink-3)">${nl1.format(v / 1000)}</text>`;
  }
  const pts = [];
  hours.forEach((h, i) => {
    const x = padL + i * bw;
    // eerst de verwachting (gestippeld), daaroverheen wat echt is opgewekt
    if (h.forecast_wh) svg += `<rect x="${x + bw * 0.18}" y="${y(h.forecast_wh)}" width="${bw * 0.64}" height="${y(0) - y(h.forecast_wh)}" rx="3" fill="none" stroke="var(--sun)" stroke-width="1.5" stroke-dasharray="4 3"><title>${h.hour}:00 verwacht ${fmtKwh(h.forecast_wh)}</title></rect>`;
    if (h.solar_wh) svg += `<rect x="${x + bw * 0.18}" y="${y(h.solar_wh)}" width="${bw * 0.64}" height="${y(0) - y(h.solar_wh)}" rx="3" fill="var(--sun)"><title>${h.hour}:00 opgewekt ${fmtKwh(h.solar_wh)}</title></rect>`;
    if (h.house_wh != null) pts.push(`${x + bw / 2},${y(h.house_wh)}`);
    if (h.hour % 3 === 0) svg += `<text x="${x + bw / 2}" y="${H - 6}" text-anchor="middle" font-size="11" fill="var(--ink-3)">${h.hour}:00</text>`;
  });
  if (pts.length > 1) svg += `<polyline points="${pts.join(" ")}" fill="none" stroke="var(--house)" stroke-width="2" stroke-linejoin="round"/>`;
  el.innerHTML = svg + "</svg>";
  const hasFc = hours.some((h) => h.forecast_wh);
  $("#repLegend").innerHTML = `<span><i class="box" style="--c:var(--sun)"></i>Opgewekt (kWh)</span>${hasFc ? `<span><span class="fc"></span>Verwacht</span>` : ""}<span><i style="--c:var(--house)"></i>Verbruik</span>`;
}

function initReport() {
  $("#repPrev").addEventListener("click", () => { location.hash = `#rapport/${addDays(rep.day, -1)}`; });
  $("#repNext").addEventListener("click", () => { location.hash = `#rapport/${addDays(rep.day, 1)}`; });
  $("#repHist").addEventListener("click", () => { hist.mode = "hour"; hist.key = rep.day; });
}

function route() {
  let view = (location.hash || "#nu").slice(1);
  let viewArg = "";
  if (view.includes("/")) [view, viewArg] = view.split("/", 2);
  if (view === "airco") view = "klimaat"; // oude link
  if (view === "prijzen") { // tik op de prijsbalk: naar de prijskaart op Nu
    history.replaceState(null, "", "#nu");
    view = "nu";
    setTimeout(() => $("#priceCard").scrollIntoView({ behavior: "smooth", block: "start" }), 50);
  }
  const views = ["nu", "geschiedenis", "panelen", "klimaat", "meldingen", "rapport"];
  const v = views.includes(view) ? view : "nu";
  for (const id of views) $(`#view-${id}`).hidden = id !== v;
  document.querySelectorAll("a[data-view]").forEach((a) => (a.dataset.view === v ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current")));
  hideTip();
  if (live) renderLive(live);
  if (v === "nu") { loadCurve().catch(() => {}); loadPrices().catch(() => {}); loadBattery().catch(() => {}); }
  if (v === "geschiedenis") loadHistory().catch(() => {});
  if (v === "panelen") loadPanels().catch(() => {});
  if (v === "klimaat") loadClimate();
  if (v === "rapport") loadReport(/^\d{4}-\d{2}-\d{2}$/.test(viewArg) ? viewArg : localDate()).catch((e) => { $("#repStory").textContent = `Laden lukte niet: ${e.message || e}`; });
  if (v === "meldingen") renderPush().catch((e) => { $("#pushBox").textContent = `Laden lukte niet: ${e.message || e}`; });
}

window.addEventListener("hashchange", route);
let resizeT;
window.addEventListener("resize", () => {
  clearTimeout(resizeT);
  resizeT = setTimeout(() => { drawCurve(); drawPrices(); if (!$("#view-geschiedenis").hidden) drawHistory(); if (!$("#view-rapport").hidden) drawReportChart(); }, 150);
});

registerSW();
initHistory();
initPanels();
initAircon();
initHeating();
initHeatStats();
initReport();
route();
pollLive();
setInterval(() => { if (!document.hidden) pollLive(); }, 5000);
setInterval(() => { if (!document.hidden && !$("#view-nu").hidden) { loadCurve().catch(() => {}); loadPrices().catch(() => {}); loadBattery().catch(() => {}); } }, 60000);
// Zonnepanelen-tab open op vandaag: elke minuut verversen (de server haalt hooguit eens per paar minuten nieuwe data)
setInterval(() => {
  if (document.hidden || $("#view-panelen").hidden || !pan.data) return;
  const last = pan.data.days[pan.data.days.length - 1];
  if (!pan.day || pan.day === last) loadPanels().catch(() => {});
}, 60000);
// Airco-tab open: elke 10 seconden de toestand ophalen (de server vraagt de airco's zelf elke minuut uit)
setInterval(() => { if (!document.hidden && !$("#view-klimaat").hidden && climateIdle()) loadClimate(); }, 10000);

// Niet verversen terwijl iemand iets invult: dan zou bijvoorbeeld de datumkiezer dichtklappen.
function climateIdle() {
  return !ac.busy.size && !heat.busy.size && !ac.timerOpen && !heat.awayOpen;
}

// De app kan dagen openstaan. Is het intussen een andere dag, dan gaan de schermen die op "vandaag"
// stonden mee; een dag die je zelf hebt gekozen blijft staan.
let openDay = localDate();
function followToday() {
  const now = localDate();
  if (now === openDay) return false;
  const was = openDay;
  openDay = now;
  for (const n of [10, 7, 4]) if (hist.key === was.slice(0, n)) { hist.key = now.slice(0, n); break; }
  if (pan.data && pan.day === pan.data.days[pan.data.days.length - 1]) pan.day = null;
  $("#exportForm").end.value = now;
  $("#gasForm").end.max = $("#gasForm").start.max = now;
  return true;
}
setInterval(() => { if (!document.hidden && followToday()) route(); }, 60000);
document.addEventListener("visibilitychange", () => {
  if (document.hidden) return;
  pollLive(true);
  const newDay = followToday();
  const v = location.hash.slice(1).split("/")[0] || "nu";
  if (newDay || ["nu", "geschiedenis", "panelen", "rapport"].includes(v)) route();
  else if (v === "klimaat" && climateIdle()) loadClimate();
});
