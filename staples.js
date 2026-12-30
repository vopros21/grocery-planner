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
  const loose = new Set(), odd = new Set();
  for (const store of new Set(items.map(r => r.store || ""))) {
    const seen = new Set(items.flatMap((r, i) =>
      sizes[i] && sizes[i][1] === "kg" && (r.store || "") === store && toFloat(r.weight_kg) > 0 ? [sizes[i][0]] : []));
    if ([...seen].some(z => Math.abs(z * 200 - Math.round(z * 200)) > 0.002)) (seen.size > 1 ? loose : odd).add(store);
  }
  if (loose.size) odd.forEach(s => loose.add(s));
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

const WEIGHED_NAME_RE = /\b(ls|frac|kg)\b/;

function stapleLine(r, pack) {
  const qty = toFloat(r.qty) || 1, paid = toFloat(r.total_price), discount = toFloat(r.discount);
  const size = !pack ? qty : pack.size === null ? toFloat(r.weight_kg) : pack.size * qty;
  return { date: r.date, store: r.store || "", pack: pack ? pack.label : "per item", unit: pack ? pack.unit : "un", size: pack ? pack.size : null,
           paid: paid / size, shelf: roundTo(paid + discount, 4) / size, item: paid / qty, promo: discount > 0 };
}

const stapleGroup = (x) => [x.store, x.pack, x.unit, x.unit === "un" ? x.shelf.toFixed(2) : ""].join("|");

function stapleSeries(lines, cfg) {
  const days = new Map();
  for (const x of lines) days.set(x.date, [...(days.get(x.date) || []), x.shelf]);
  const dates = [...days.keys()].sort(), last = lines[lines.length - 1];
  const span = diffDays(parseISODate(dates[0]), parseISODate(dates[dates.length - 1]));
  const enough = dates.length >= cfg.min_dates && span >= cfg.min_span_days;
  const out = { store: last.store, pack: last.pack, unit: last.unit, size: last.size, dates: dates.length, span, first: dates[0], enough,
                last: { date: last.date, paid: last.paid, shelf: last.shelf, item: last.item }, usual: medianOf(lines.map(x => x.paid)),
                rising: null, lowest: null, promo: null };

  const promos = lines.filter(x => x.promo), promoDates = [...new Set(promos.map(x => x.date))].sort();
  if (promoDates.length === 1) {
    out.promo = { kind: "one", price: Math.min(...promos.map(x => x.paid)), date: promoDates[0], dates: 1 };
  } else if (enough && promoDates.length >= cfg.promo_min_dates) {
    const price = medianOf(promos.map(x => x.paid));
    out.promo = { kind: "usual", price, date: promoDates[promoDates.length - 1], dates: promoDates.length, saving_pct: (1 - price / last.shelf) * 100 };
  } else if (enough && !promos.length) {
    out.promo = { kind: "none", price: null, date: null, dates: 0 };
  }
  if (!enough) return out;

  const low = lines.reduce((a, b) => (cents(b.paid) < cents(a.paid) || (cents(b.paid) === cents(a.paid) && b.date > a.date) ? b : a));
  out.lowest = { paid: low.paid, date: low.date };
  if (dates.length > cfg.recent_dates && last.unit !== "un") {
    const shelf = dates.map(d => medianOf(days.get(d)));
    const before = medianOf(shelf.slice(0, -cfg.recent_dates)), now = medianOf(shelf.slice(-cfg.recent_dates));
    const pct = (now / before - 1) * 100;
    if (pct >= cfg.rising_pct - 1e-9) out.rising = { pct, before, now, from: dates[0], to: dates[dates.length - 1] };
  }
  return out;
}

function stapleBestStore(series, cfg) {
  let best = null;
  series.forEach((a, i) => series.slice(i + 1).forEach(b => {
    if (!a.enough || !b.enough || a.unit === "un" || a.store === b.store || a.unit !== b.unit) return;
    const same = a.size === null || b.size === null ? a.size === b.size
      : Math.abs(a.size - b.size) <= Math.max(a.size, b.size) * cfg.comparable_size_pct / 100;
    if (same && (!best || a.dates + b.dates > best[0].dates + best[1].dates)) best = [a, b];
  }));
  if (!best) return null;
  const [a, b] = best[1].usual < best[0].usual ? [best[1], best[0]] : best;
  return { store: cents(a.usual) === cents(b.usual) ? null : a.store, price: a.usual, other: b.store, other_price: b.usual, unit: a.unit };
}

function productSignals(rows, key, category, cfg, unverified) {
  const order = (a, b) => (a < b ? -1 : a > b ? 1 : 0);
  rows = rows.filter(r => parseISODate(r.date)).sort((a, b) => order(a.date, b.date));
  const packs = packSizes(rows, isLiquid(category, key), isWine(category, key));
  const weighed = packs.some(p => p && p.label === "by weight") || WEIGHED_NAME_RE.test(key);
  const priced = rows.map((r, i) => [r, packs[i]]).filter(([r, p]) => toFloat(r.total_price) > 0 && (p || !weighed));
  const used = priced.filter(([r]) => r.date >= cfg.signals_from && !unverified.has(r) && r.weight_source !== "suggested");
  const perItem = used.some(([, p]) => !p);

  const trends = new Map(), groups = new Map();
  const put = (map, k, v) => map.has(k) ? map.get(k).push(v) : map.set(k, [v]);
  for (const [r, p] of priced) {
    if (!perItem && !p) continue;
    const x = stapleLine(r, perItem ? null : p);
    put(trends, stapleGroup(x), { date: x.date, paid: x.paid });
  }
  for (const [r, p] of used) {
    const x = stapleLine(r, perItem ? null : p);
    put(groups, stapleGroup(x), x);
  }
  const series = [...groups].map(([k, g]) => ({ ...stapleSeries(g, cfg), trend: trends.get(k) })).sort((a, b) =>
    b.enough - a.enough || b.dates - a.dates || order(a.store, b.store) || order(a.pack, b.pack) || a.last.shelf - b.last.shelf);
  return { per_item: perItem, series, best_store: stapleBestStore(series, cfg) };
}

function promoOffer(item) {
  // Size unknown, and a later shelf price in that shop is already as low as the promotion.
  const outdated = (s) => s.unit === "un" && item.series.some(x => x.store === s.store && x.last.date > s.last.date && x.last.shelf < s.promo.price + 0.005);
  const offers = item.series.filter(s => s.promo && s.promo.kind === "usual" && s.promo.saving_pct > 0 && !outdated(s));
  if (!offers.length) return null;
  const s = offers.reduce((a, b) => (b.promo.saving_pct > a.promo.saving_pct ? b : a));
  const cheaper = item.series.filter(c => c !== s && s.unit !== "un" && c.unit === s.unit && c.last.paid < s.promo.price - 0.005);
  const c = cheaper.length ? cheaper.reduce((a, b) => (b.last.paid < a.last.paid ? b : a)) : null;
  return { store: s.store, pack: s.pack, unit: s.unit, size: s.size, price: s.promo.price, dates: s.promo.dates,
           normal: s.last.shelf, normal_date: s.last.date, saving_pct: s.promo.saving_pct,
           cheaper: c && { store: c.store, pack: c.pack, unit: c.unit, paid: c.last.paid, date: c.last.date } };
}

function computeStaples(rows, products, categoryOverrides, unverified, cfg, today) {
  const rowKey = (r) => [r.date, r.store, normalizeName(r.name), toFloat(r.qty), toFloat(r.total_price)].join("|");
  const left = new Map(), doubtful = new Set(), groups = new Map();
  for (const u of unverified) left.set(rowKey(u), (left.get(rowKey(u)) || 0) + 1);
  for (const r of rows) {
    const key = normalizeName(r.name), id = rowKey(r);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(r);
    if (left.get(id) > 0) { left.set(id, left.get(id) - 1); doubtful.add(r); }
  }
  const since = addDays(today || utcToday(), -cfg.rank_days).toISOString().slice(0, 10);
  const recent = new Map(products.map(p =>
    [p.key, new Set(groups.get(p.key).filter(r => parseISODate(r.date) && r.date >= since).map(r => r.date)).size]));
  const staples = products.filter(p => p.stockable).sort((a, b) =>
    recent.get(b.key) - recent.get(a.key) || b.purchaseDatesCount - a.purchaseDatesCount || (a.key < b.key ? -1 : 1));
  const items = staples.map(p => {
    const item = { key: p.key, name: p.name, suggested_buy: p.suggestedBuy, unit_type: p.unitType, running_low: p.runningLow, recent_dates: recent.get(p.key),
                   ...productSignals(groups.get(p.key), p.key, resolveCategory(p.key, groups.get(p.key), categoryOverrides), cfg, doubtful) };
    return { ...item, offer: promoOffer(item) };
  });
  const promo = items.filter(i => i.offer && i.recent_dates)
    .sort((a, b) => roundTo(b.offer.saving_pct, 6) - roundTo(a.offer.saving_pct, 6) || (a.key < b.key ? -1 : 1));
  const top = items.filter(i => i.recent_dates && !promo.includes(i)).slice(0, cfg.top);
  const rising = items.filter(i => i.series.some(s => s.rising));
  const used = staples.flatMap(p => groups.get(p.key)).filter(r => (r.date || "") >= cfg.signals_from);
  return {
    from: cfg.signals_from, to: used.reduce((m, r) => (m === null || r.date > m ? r.date : m), null), rank_days: cfg.rank_days,
    promo_show: cfg.promo_show, promo, top, rising: rising.filter(i => !promo.includes(i) && !top.includes(i)), rising_count: rising.length,
    judged: items.filter(i => i.series.some(s => s.enough && s.unit !== "un")).length,
    unverified_rows: used.filter(r => doubtful.has(r)).length,
    suggested_rows: used.filter(r => r.weight_source === "suggested").length,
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
  const W = 72, H = 22, ns = "http://www.w3.org/2000/svg";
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

const wherePack = (s) => `${s.store}, ${s.pack}`;
// What one pack costs, for comparing with the price tag.
const packPrice = (x, s) => (s.size && s.pack !== "1 " + s.unit ? ` (${eur(x * s.size)} a pack)` : "");

function buyLine(p, bufferMonths) {
  if (!p.suggested_buy) return el("div", "muted", "No buy quantity yet: not bought often enough");
  return el("div", "", `Buy now (${bufferMonths}mo): `, el("strong", "", `${p.suggested_buy} ${p.unit_type}`), " ",
    el("span", "tag " + (p.running_low ? "low" : "ok"), p.running_low ? "running low" : "stocked"));
}

function stapleHead(p, ...tags) {
  const name = el("button", "link staple-name", p.name);
  name.type = "button";
  name.dataset.key = p.key;
  for (const s of p.series.filter(s => s.rising)) tags.push(el("span", "tag rise", `▲ rising +${s.rising.pct.toFixed(0)}%`));
  return el("div", "staple-head", name, el("span", "staple-tags", ...tags));
}

function risingLines(p) {
  return p.series.filter(s => s.rising).map(({ rising: r, ...s }) => el("div", "",
    `${wherePack(s)}: shelf price ${perUnit(r.before, s.unit)} → ${perUnit(r.now, s.unit)} between ${day(r.from)} and ${day(r.to)}.`));
}

// One shop and pack size. Every price in here belongs to it.
function seriesBlock(s) {
  const head = el("div", "series-head", el("strong", "", wherePack(s) + (s.unit === "un" ? `, normally ${eur(s.last.shelf)}` : "")));
  if (s.trend.length > 1) head.append(sparkline(s.trend, wherePack(s) + (s.unit === "un" ? "" : `, per ${s.unit}`)));
  const promo = s.promo || {}, text = {
    usual: () => el("span", "target", `usual promo price ${perUnit(promo.price, s.unit)}${packPrice(promo.price, s)}`),
    one: () => `one promo seen: ${perUnit(promo.price, s.unit)}${packPrice(promo.price, s)} on ${day(promo.date)}`,
    none: () => "no discounts seen",
  }[promo.kind];
  const box = el("div", "series", head, el("div", "", `Last paid ${perUnit(s.last.paid, s.unit)}${packPrice(s.last.paid, s)}, ${day(s.last.date)}`));
  const line = el("div", "");
  if (text) line.append(text());
  if (s.lowest && promo.kind !== "none") line.append(` · lowest ${perUnit(s.lowest.paid, s.unit)}, ${day(s.lowest.date)}`);
  if (!s.enough) line.append(el("span", "muted", `${text ? " · " : ""}not enough history (${s.dates} date${s.dates === 1 ? "" : "s"}, ${s.span} days)`));
  box.append(line);
  return box;
}

function stapleCard(p, bufferMonths) {
  const card = el("div", "staple", stapleHead(p), ...p.series.map(seriesBlock));
  if (!p.series.length) card.append(el("div", "muted", "No usable prices yet."));
  if (p.per_item) card.append(el("div", "muted", "Pack size unknown: prices are per item."));
  card.append(...risingLines(p));
  if (p.best_store) {
    const b = p.best_store;
    card.append(el("div", "", b.store
      ? `Best store: ${b.store}, usually ${perUnit(b.price, b.unit)} against ${perUnit(b.other_price, b.unit)} at ${b.other}`
      : `Same usual price in both stores: ${perUnit(b.price, b.unit)}`));
  }
  card.append(buyLine(p, bufferMonths));
  return card;
}

function promoCard(p, bufferMonths) {
  const o = p.offer;
  const card = el("div", "staple", stapleHead(p, el("span", "tag ok", `save ${o.saving_pct.toFixed(0)}%`)),
    el("div", "", `${wherePack(o)}: `, el("span", "target", `usual promo price ${perUnit(o.price, o.unit)}${packPrice(o.price, o)}`)),
    el("div", "", `Normal price ${perUnit(o.normal, o.unit)}${packPrice(o.normal, o)}, last seen ${day(o.normal_date)} · ${o.dates} promos seen`));
  if (o.cheaper) card.append(el("div", "", `Cheaper per ${o.cheaper.unit}: ${wherePack(o.cheaper)}, last paid ${perUnit(o.cheaper.paid, o.cheaper.unit)}, ${day(o.cheaper.date)}`));
  card.append(...risingLines(p), buyLine(p, bufferMonths));
  return card;
}

function renderStaples(box, data, bufferMonths) {
  const grid = (items, card) => el("div", "staples", ...items.map(p => card(p, bufferMonths)));
  const left = [data.unverified_rows && `${data.unverified_rows} without a readable receipt`,
                data.suggested_rows && `${data.suggested_rows} with only a suggested weight`].filter(Boolean).join(" and ");
  const parts = [el("p", "staple-note",
    `Long-life items. Prices come from your receipts between ${day(data.from)} and ${day(data.to)}, not from the shops today: ` +
    `compare them with the shelf.` + (left ? ` Left out: ${left}.` : ""))];

  parts.push(el("h3", "staples-title", "Worth buying on promo"));
  if (data.promo.length) parts.push(grid(data.promo.slice(0, data.promo_show), promoCard));
  else parts.push(el("p", "staple-note", "No usual promo price yet: that needs two promotions of the same item."));
  const more = data.promo.slice(data.promo_show);
  if (more.length) parts.push(el("details", "staples-more", el("summary", "", `Show ${more.length} more`), grid(more, promoCard)));

  parts.push(el("h3", "staples-title", "Staples"),
    el("p", "staple-note", `The other long-life items you bought on most days in the last ${data.rank_days} days.`), grid(data.top, stapleCard));
  if (data.rising.length) parts.push(el("h3", "staples-title", "Other items getting more expensive"), grid(data.rising, stapleCard));
  const judged = `${data.judged} product${data.judged === 1 ? "" : "s"} with enough history`;
  parts.push(el("p", "staple-note rising-note", `Rising prices: ${data.rising_count || "none"} of ${judged}.`));
  box.replaceChildren(...parts);
}
