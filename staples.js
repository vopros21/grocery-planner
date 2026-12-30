// Staples section and price series, shared by the public page (index.html) and the
// planner on strix (templates/planner.html, served by Flask at /staples.js).
//
// Part 1 is a port of pack_sizes (analysis.py) and staples.py; it uses helpers from
// index.html and only runs there. Part 2 draws, on both pages. After a change, raise ?v= in both.

// ── 1. Calculation ─────────────────────────────────────────────────────────

const cents = (x) => Math.round(x * 100) / 100;

function sizeLabel(size, unit) {
  return size < 1 ? `${Math.round(size * 1000)} ${unit === "L" ? "ml" : "g"}` : `${+size.toFixed(3)} ${unit}`;
}

function packSizes(items, liquid, wine) {
  const qtyOf = (r) => toFloat(r.qty) || 1;
  const shelfTotal = (r) => roundTo(toFloat(r.total_price) + toFloat(r.discount), 4);
  const spot = (r) => `${r.store || ""}|${cents(shelfTotal(r) / qtyOf(r)).toFixed(2)}`;
  const sizes = items.map(r => {
    const weighed = toFloat(r.weight_kg), printed = sizeFromName(r.name);
    return weighed > 0 ? [roundTo(weighed / qtyOf(r), 4), printed ? printed[1] : liquid ? "L" : "kg"] : printed;
  });
  const loose = new Set();
  for (const store of new Set(items.map(r => r.store || ""))) {
    const seen = new Set(items.flatMap((r, i) =>
      sizes[i] && sizes[i][1] === "kg" && (r.store || "") === store && toFloat(r.weight_kg) > 0 ? [sizes[i][0]] : []));
    if (seen.size > 1 && [...seen].some(z => Math.abs(z * 200 - Math.round(z * 200)) > 0.002)) loose.add(store);
  }
  const atPrice = new Map();
  items.forEach((r, i) => {
    if (!sizes[i]) return;
    if (!atPrice.has(spot(r))) atPrice.set(spot(r), new Map());
    atPrice.get(spot(r)).set(sizes[i].join("|"), sizes[i]);
  });
  const none = !sizes.some(Boolean);
  return items.map((r, i) => {
    if (loose.has(r.store || "")) return toFloat(r.weight_kg) > 0 ? { size: null, unit: "kg", label: "by weight" } : null;
    let z = sizes[i];
    const same = atPrice.get(spot(r));
    if (!z && same && same.size === 1) z = [...same.values()][0];
    if (!z && wine && none) z = [WINE_BOTTLE, "L"];
    return z ? { size: z[0], unit: z[1], label: sizeLabel(z[0], z[1]) } : null;
  });
}

function medianOf(values) {
  const v = [...values].sort((a, b) => a - b), mid = v.length >> 1;
  return v.length % 2 ? v[mid] : (v[mid - 1] + v[mid]) / 2;
}

function percentileOf(values, p) {
  const v = [...values].sort((a, b) => a - b), at = (v.length - 1) * p / 100, low = Math.floor(at);
  return v[low] + (v[Math.min(low + 1, v.length - 1)] - v[low]) * (at - low);
}

function stapleLine(r, pack) {
  const qty = toFloat(r.qty) || 1, paid = toFloat(r.total_price);
  const size = !pack ? qty : pack.size === null ? toFloat(r.weight_kg) : pack.size * qty;
  return { date: r.date, store: r.store || "", pack: pack ? pack.label : null, unit: pack ? pack.unit : "un", size: pack ? pack.size : null,
           paid: paid / size, shelf: roundTo(paid + toFloat(r.discount), 4) / size, item: paid / qty };
}

function stapleSeries(lines, cfg) {
  const days = new Map();
  for (const x of lines) days.set(x.date, [...(days.get(x.date) || []), x.shelf]);
  const dates = [...days.keys()].sort(), last = lines[lines.length - 1];
  const out = { store: last.store, pack: last.pack, unit: last.unit, size: last.size, dates: dates.length,
                first: dates[0], last: dates[dates.length - 1], rising: null, target: null, target_kind: null, lowest: null, usual: null };
  out.enough = dates.length >= cfg.min_dates && diffDays(parseISODate(out.first), parseISODate(out.last)) >= cfg.min_span_days;
  if (!out.enough) return out;

  const shelf = dates.map(d => medianOf(days.get(d)));
  if (shelf.length > cfg.recent_dates) { // else there is nothing earlier to compare with
    const before = medianOf(shelf.slice(0, -cfg.recent_dates)), now = medianOf(shelf.slice(-cfg.recent_dates));
    const pct = (now / before - 1) * 100;
    if (pct >= cfg.rising_pct - 1e-9) out.rising = { pct, before, now, from: out.first, to: out.last };
  }

  const paid = lines.map(x => x.paid);
  out.usual = medianOf(paid);
  const low = lines.reduce((a, b) => (cents(b.paid) < cents(a.paid) || (cents(b.paid) === cents(a.paid) && b.date > a.date) ? b : a));
  out.lowest = { paid: low.paid, date: low.date, store: low.store };
  out.target = percentileOf(paid, cfg.good_price_percentile);
  out.target_kind = new Set(paid.map(cents)).size === 1 ? "constant" : cents(out.target) >= cents(medianOf(shelf)) ? "usual" : "price";
  return out;
}

function stapleBestStore(series, cfg) {
  let best = null;
  series.forEach((a, i) => series.slice(i + 1).forEach(b => {
    if (!a.enough || !b.enough || a.store === b.store || a.unit !== b.unit) return;
    const same = a.size === null || b.size === null ? a.size === b.size
      : Math.abs(a.size - b.size) <= Math.max(a.size, b.size) * cfg.comparable_size_pct / 100;
    if (same && (!best || a.dates + b.dates > best[0].dates + best[1].dates)) best = [a, b];
  }));
  if (!best) return null;
  const [a, b] = best[1].usual < best[0].usual ? [best[1], best[0]] : best;
  return { store: cents(a.usual) === cents(b.usual) ? null : a.store, price: a.usual, other: b.store, other_price: b.usual, unit: a.unit };
}

function productSignals(rows, key, category, cfg, unverified) {
  rows = rows.filter(r => parseISODate(r.date)).sort((a, b) => (a.date < b.date ? -1 : a.date > b.date ? 1 : 0));
  const packs = packSizes(rows, isLiquid(category, key), isWine(category, key));
  const priced = rows.map((r, i) => [r, packs[i]]).filter(([r]) => toFloat(r.total_price) > 0);
  const used = priced.filter(([r]) => r.date >= cfg.signals_from && !unverified.has(r));

  const out = { status: "ok", series: [], best_store: null, last: null, trend: [], trend_pack: null, trend_unit: null };
  const lines = priced.map(([r, p]) => stapleLine(r, p));
  if (lines.length) {
    const { date, store, pack, unit, paid, item } = lines[lines.length - 1];
    out.last = { date, store, pack, unit, paid, item };
  }
  if (used.some(([, p]) => !p)) out.status = "size_unknown";
  else if (used.length) {
    const groups = new Map();
    for (const [r, p] of used) {
      const k = [r.store || "", p.label, p.unit].join("|");
      groups.set(k, [...(groups.get(k) || []), stapleLine(r, p)]);
    }
    const order = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
    out.series = [...groups.values()].map(g => stapleSeries(g, cfg)).sort((a, b) =>
      b.enough - a.enough || b.dates - a.dates || order(a.store, b.store) || order(a.pack, b.pack));
    out.best_store = stapleBestStore(out.series, cfg);
  }
  if (out.status === "ok" && !out.series.some(s => s.enough)) out.status = "too_little";

  if (lines.length) {
    const main = out.series[0] || lines[lines.length - 1], perItem = out.status === "size_unknown";
    out.trend_pack = perItem ? null : main.pack;
    out.trend_unit = perItem ? "un" : main.unit;
    out.trend_store = main.store;
    out.trend = lines.filter(x => x.store === main.store && (perItem || (x.pack === main.pack && x.unit === main.unit)))
      .map(x => ({ date: x.date, paid: perItem ? x.item : x.paid }));
  }
  return out;
}

function computeStaples(rows, products, categoryOverrides, unverified, cfg) {
  const rowKey = (r) => [r.date, r.store, normalizeName(r.name), toFloat(r.qty), toFloat(r.total_price)].join("|");
  const left = new Map(), doubtful = new Set(), groups = new Map();
  for (const u of unverified) left.set(rowKey(u), (left.get(rowKey(u)) || 0) + 1);
  for (const r of rows) {
    const key = normalizeName(r.name), id = rowKey(r);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(r);
    if (left.get(id) > 0) { left.set(id, left.get(id) - 1); doubtful.add(r); }
  }
  const staples = products.filter(p => p.stockable)
    .sort((a, b) => b.purchaseDatesCount - a.purchaseDatesCount || (a.key < b.key ? -1 : 1));
  const items = staples.map(p => ({
    key: p.key, name: p.name, purchase_dates_count: p.purchaseDatesCount, suggested_buy: p.suggestedBuy, unit_type: p.unitType, running_low: p.runningLow,
    ...productSignals(groups.get(p.key), p.key, resolveCategory(p.key, groups.get(p.key), categoryOverrides), cfg, doubtful),
  }));
  const used = staples.flatMap(p => groups.get(p.key)).filter(r => (r.date || "") >= cfg.signals_from);
  const count = (status) => items.filter(i => i.status === status).length;
  return {
    from: cfg.signals_from, to: used.reduce((m, r) => (m === null || r.date > m ? r.date : m), null),
    unverified_rows: used.filter(r => doubtful.has(r)).length,
    top: items.slice(0, cfg.top), rising: items.slice(cfg.top).filter(i => i.series.some(s => s.rising)),
    skipped: { size_unknown: count("size_unknown"), too_little: count("too_little") },
  };
}

// ── 2. Drawing ─────────────────────────────────────────────────────────────

const STORE_COLORS = { Continente: "#d0451f", Lidl: "#0071e3" };
const eur = (x) => "€" + x.toFixed(2);
const day = (iso) => iso.replaceAll("-", "\u2011"); // a date that does not break over two lines
const perUnit = (x, unit) => eur(x) + (unit === "un" ? " each" : "/" + unit);

// Chart.js datasets for the history pop-up: colour = shop, marker and dash = pack size.
function packDatasets(points) {
  const packs = [...new Set(points.map(r => r.pack))].sort((a, b) => (a === null) - (b === null) || String(a).localeCompare(String(b)));
  const sized = packs.some(p => p !== null);
  const shapes = ["circle", "rect", "triangle", "rectRot", "crossRot", "star"], dashes = [[], [6, 3], [2, 3], [10, 3, 2, 3]];
  const stores = [...new Set(points.map(r => r.store))].sort();
  return stores.flatMap((store, i) => packs.flatMap((pack, k) => {
    const own = points.filter(r => r.store === store && r.pack === pack);
    if (!own.length) return [];
    const color = STORE_COLORS[store] || `hsl(${((i * 137.508) % 360).toFixed(1)}, 55%, 45%)`;
    return [{
      label: (store || "(unknown store)") + (!sized ? "" : pack === null ? ", size unknown" : ", " + pack),
      // Round to cents, like the table: total/weight division leaves noise
      // (0.32999999999999996, 9.9869 vs 9.9886) that isn't a real price change.
      data: own.map(r => ({ x: Date.parse(r.date), y: Math.round(r.price * 100) / 100 })).sort((a, b) => a.x - b.x),
      borderColor: color, backgroundColor: color, tension: 0, borderWidth: 2,
      pointStyle: shapes[k % shapes.length], borderDash: dashes[k % dashes.length], pointRadius: 4, pointHoverRadius: 6,
    }];
  }));
}

// "0.66 L (2 × 330 ml)"
function qtyText(r) {
  const num = (x) => String(+x.toFixed(3));
  if (!r.is_weight) return num(r.qty);
  return `${num(r.weight_kg)} ${r.price_unit}` + (r.qty > 1 && r.pack && r.pack !== "by weight" ? ` (${num(r.qty)} × ${r.pack})` : "");
}

function el(tag, cls, ...children) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  e.append(...children);
  return e;
}

// The paid price over time. At least ±5% around the middle, so that cents do not look like a jump.
function sparkline(points, what) {
  const W = 96, H = 30, ns = "http://www.w3.org/2000/svg";
  const svg = document.createElementNS(ns, "svg");
  const add = (tag, attrs, text) => {
    const n = document.createElementNS(ns, tag);
    for (const k in attrs) n.setAttribute(k, attrs[k]);
    if (text) n.textContent = text;
    svg.appendChild(n);
  };
  for (const [k, v] of Object.entries({ width: W, height: H, viewBox: `0 0 ${W} ${H}`, role: "img" })) svg.setAttribute(k, v);
  const xs = points.map(p => Date.parse(p.date)), ys = points.map(p => p.paid);
  const lo = Math.min(...ys), hi = Math.max(...ys), mid = (lo + hi) / 2, half = Math.max((hi - lo) / 2, mid * 0.05);
  const x0 = Math.min(...xs), dx = Math.max(...xs) - x0 || 1;
  const at = points.map((p, i) => [4 + (xs[i] - x0) / dx * (W - 8), H / 2 - (ys[i] - mid) / half * (H / 2 - 5)].map(v => v.toFixed(1)));
  const text = `Paid for ${what}: ${eur(ys[0])} on ${points[0].date}, ${eur(ys[ys.length - 1])} on ${points[points.length - 1].date}, between ${eur(lo)} and ${eur(hi)}`;
  svg.setAttribute("aria-label", text);
  add("title", {}, text);
  add("polyline", { points: at.map(p => p.join(",")).join(" "), fill: "none", stroke: "#0071e3", "stroke-width": 2, "stroke-linejoin": "round" });
  const [cx, cy] = at[at.length - 1];
  add("circle", { cx, cy, r: 3.5, fill: "#0071e3", stroke: "#fff", "stroke-width": 1.5 });
  return svg;
}

function risingText(s) {
  const r = s.rising;
  return `${s.store}, ${s.pack}: shelf price ${perUnit(r.before, s.unit)} → ${perUnit(r.now, s.unit)} between ${day(r.from)} and ${day(r.to)}`;
}

function stapleCard(p, bufferMonths) {
  const name = el("button", "link staple-name", p.name);
  name.type = "button";
  name.dataset.key = p.key;
  const left = el("div", "", name);
  for (const s of p.series.filter(s => s.rising)) left.append(" ", el("span", "tag rise", `▲ rising +${s.rising.pct.toFixed(0)}%`));
  const head = el("div", "staple-head", left);
  const what = [p.trend_store, p.trend_pack].filter(Boolean).join(", ") + (p.trend_unit === "un" ? ", per item" : ", per " + p.trend_unit);
  if (p.trend.length > 1) head.append(sparkline(p.trend, what));
  const card = el("div", "staple", head);

  if (p.last) {
    const l = p.last;
    const pack = l.unit !== "un" && l.pack !== "by weight" ? ` (${eur(l.item)} for ${l.pack})` : "";
    card.append(el("div", "", `Last paid ${perUnit(l.paid, l.unit)}${pack}, ${l.store}, ${day(l.date)}`));
  }
  const known = p.series.filter(s => s.enough);
  for (const s of known) {
    const line = el("div", "", `${s.store}, ${s.pack}: `);
    const pack = (x) => (s.size && s.pack !== "1 " + s.unit ? ` (${eur(x * s.size)} a pack)` : "");
    const lowest = ` Lowest paid ${perUnit(s.lowest.paid, s.unit)}, ${day(s.lowest.date)}, ${s.lowest.store}.`;
    if (s.target_kind === "constant") line.append(`no discounts seen, always ${perUnit(s.usual, s.unit)}${pack(s.usual)}.`);
    else if (s.target_kind === "usual") line.append(`too few discounts for a target.${lowest}`);
    else line.append(el("span", "target", `stock up at ${perUnit(s.target, s.unit)} or less${pack(s.target)}.`), lowest);
    card.append(line);
    if (s.rising) card.append(el("div", "", risingText(s) + "."));
  }
  if (p.status === "size_unknown") card.append(el("div", "muted", "Pack size unknown for some purchases, so no signals."));
  else if (!known.length) card.append(el("div", "muted", "Not enough history."));
  if (p.best_store) {
    const b = p.best_store;
    card.append(el("div", "", b.store
      ? `Best store: ${b.store}, usually ${perUnit(b.price, b.unit)} against ${perUnit(b.other_price, b.unit)} at ${b.other}`
      : `Same usual price in both stores: ${perUnit(b.price, b.unit)}`));
  }
  const buy = el("div", "", p.suggested_buy ? `Buy now (${bufferMonths}mo): ` : "No buy quantity: not bought recently or often enough");
  if (p.suggested_buy) buy.append(el("strong", "", `${p.suggested_buy} ${p.unit_type}`), " ",
    el("span", "tag " + (p.running_low ? "low" : "ok"), p.running_low ? "running low" : "stocked"));
  card.append(buy);
  return card;
}

function renderStaples(box, data, bufferMonths) {
  const grid = (items) => el("div", "staples", ...items.map(p => stapleCard(p, bufferMonths)));
  const parts = [el("p", "staple-note",
    `The ${data.top.length} long-life items you buy most often. Prices come from your receipts between ${day(data.from)} and ${day(data.to)}, ` +
    `not from the shops today: compare the target with the shelf.` +
    (data.unverified_rows ? ` ${data.unverified_rows} purchases without a readable receipt are left out.` : "")), grid(data.top)];
  if (data.rising.length) parts.push(el("h3", "staples-more", "Other long-life items getting more expensive"), grid(data.rising));
  else parts.push(el("p", "staple-note staples-more",
    `No ${data.top.some(p => p.series.some(s => s.rising)) ? "other " : ""}long-life item with enough history is getting more expensive.`));
  box.replaceChildren(...parts);
}
