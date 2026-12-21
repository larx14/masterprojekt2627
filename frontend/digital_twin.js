(function () {
  "use strict";

  // Funktioniert als normales Script und als Frappe "Custom HTML Block" (root_element)
  const root =
    (typeof root_element !== "undefined" && root_element && root_element.querySelector
      ? root_element.querySelector("#digital-twin")
      : null) || document.getElementById("digital-twin");

  if (!root || root.dataset.initialized) return;
  root.dataset.initialized = "true";

  // =====================================================
  // KONFIGURATION
  // =====================================================

  const CONFIG = {
    API_BASE_URL: "http://127.0.0.1:8000",
    REFRESH_MS: 30000,          // nur solange der Tab sichtbar ist
    ERP_LINKS: true             // Belegnummern als Link nach ERPNext (/app/...)
  };

  // Vorschau ohne Backend: ?demo=1 an die URL hängen
  const DEMO = new URLSearchParams(location.search).get("demo") === "1";

  const $ = (sel) => root.querySelector(sel);
  const SVG = "http://www.w3.org/2000/svg";

  // Ist-Zustand aus GET /twin (services/twin_service.py)
  let data = null;
  let selected = "stock";
  let loading = false;
  let timer = null;

  const STATUS = {
    ok:      { label: "im Ziel",            lvl: "ok" },
    order:   { label: "Nachbestellen",      lvl: "bad" },
    review:  { label: "Lieferung prüfen",   lvl: "warn" },
    over:    { label: "Überbestand",        lvl: "warn" },
    unknown: { label: "kein Forecast",      lvl: "info" }
  };
  const LEVEL_TEXT = { ok: "im Ziel", warn: "knapp", bad: "verletzt", unknown: "unbekannt" };
  const STARTED = { agent: "🤖", human: "👤", request: "📨", unknown: "·" };
  const DECISION = { auto: ["automatisch", ""], escalate: ["Freigabe", "warn"], needs_human: ["Freigabe", "warn"],
                     human: ["Mensch", "info"], blocked: ["blockiert", "bad"] };

  // =====================================================
  // HILFSFUNKTIONEN
  // =====================================================

  const euro = (v) => v === null || v === undefined ? "–"
    : Number(v).toLocaleString("de-DE", { style: "currency", currency: "EUR", maximumFractionDigits: 0 });
  const num = (v, digits = 0) => v === null || v === undefined ? "–"
    : Number(v).toLocaleString("de-DE", { maximumFractionDigits: digits });
  const pct = (v) => `${Math.round(v * 100)} %`;
  const clamp = (v, lo, hi) => Math.max(lo, Math.min(hi, v));

  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") node.className = v;
      else if (k === "style") node.style.cssText = v;
      else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
      else node.setAttribute(k, v);
    }
    for (const c of children.flat()) {
      if (c === null || c === undefined || c === false) continue;
      node.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return node;
  }

  function svg(tag, attrs = {}) {
    const node = document.createElementNS(SVG, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    return node;
  }

  function docLink(doctype, name) {
    if (!CONFIG.ERP_LINKS || !name) return el("strong", {}, name || "–");
    const slug = doctype.toLowerCase().replace(/ /g, "-");
    return el("a", { class: "dt-link", href: `/app/${slug}/${encodeURIComponent(name)}`, target: "_blank" }, name);
  }

  function shortDate(value) {
    if (!value) return "–";
    const d = new Date(value);
    return isNaN(d) ? value : d.toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit" });
  }

  function timeOf(value) {
    const d = new Date(value);
    if (isNaN(d)) return "";
    const today = businessToday().toDateString() === d.toDateString();
    return today ? d.toLocaleTimeString("de-DE", { hour: "2-digit", minute: "2-digit" }) : shortDate(value);
  }

  // "heute" = Geschäftsdatum des Backends (Simulationsuhr, config/clock.py)
  function businessToday() {
    const d = data && data.business_today ? new Date(data.business_today + "T00:00:00") : new Date();
    d.setHours(0, 0, 0, 0);
    return d;
  }

  function dueLevel(dateText) {
    if (!dateText) return "";
    const today = businessToday();
    const d = new Date(dateText); d.setHours(0, 0, 0, 0);
    return d < today ? "bad" : d.getTime() === today.getTime() ? "warn" : "";
  }

  async function api(endpoint) {
    if (DEMO) return demoData();
    const response = await fetch(CONFIG.API_BASE_URL + endpoint);
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      throw new Error(error.detail || `HTTP-Fehler ${response.status}`);
    }
    return response.json();
  }

  // ---------- abgeleitete Werte ----------

  const materials = () => (data && data.materials) || [];
  const finance = () => (data && data.finance) || null;
  const agentInfo = () => (data && data.agent) || {};

  // Skala eines Artikels: Maximalbestand (max. Reichweite) oder doppelter Bestellpunkt
  function scaleOf(m) {
    return Math.max(m.max_stock || 0, (m.reorder_point || 0) * 2, (m.actual_qty || 0) * 1.1, 1);
  }

  function inTarget() {
    const known = materials().filter(m => m.status !== "unknown");
    return { ok: known.filter(m => m.status === "ok").length, known: known.length };
  }

  // =====================================================
  // SZENE ZEICHNEN
  // =====================================================

  const SILOS = [{ x: 252 }, { x: 306 }];
  const SILO_TOP = 232, SILO_H = 112, SILO_W = 46;
  const COLOR = { ok: "url(#dtFlour)", order: "#fca5a5", review: "#fcd34d", over: "#c7d2fe", unknown: "#e2e8f0" };
  const BAR = { ok: "#22c55e", order: "#ef4444", review: "#f59e0b", over: "#818cf8", unknown: "#cbd5e1" };

  function markLine(g, x, w, y, color, dash) {
    g.append(svg("line", { x1: x - 4, x2: x + w + 4, y1: y, y2: y, stroke: color, "stroke-width": 2, "stroke-dasharray": dash }));
  }

  function drawSilos() {
    const g = $("#dtSilos");
    g.replaceChildren();
    materials().slice(0, 2).forEach((m, i) => {
      const { x } = SILOS[i];
      const scale = scaleOf(m);
      const h = SILO_H * clamp((m.actual_qty || 0) / scale, 0, 1);
      g.append(svg("rect", { x, y: SILO_TOP, width: SILO_W, height: SILO_H, rx: 22, fill: "#f1f5f9", stroke: "#cbd5e1" }));
      g.append(svg("rect", { x, y: SILO_TOP + SILO_H - h, width: SILO_W, height: h, fill: COLOR[m.status] || COLOR.unknown,
        "clip-path": `url(#dtSiloClip${i})`, class: "dt-silo-fill" }));
      const yOf = (v) => SILO_TOP + SILO_H * (1 - clamp(v / scale, 0, 1));
      if (m.max_stock) markLine(g, x, SILO_W, yOf(m.max_stock), "#94a3b8", "2 3");
      if (m.reorder_point) markLine(g, x, SILO_W, yOf(m.reorder_point), "#ef4444", "4 3");
      if (m.safety_stock) markLine(g, x, SILO_W, yOf(m.safety_stock), "#f59e0b", "1 3");
      const label = svg("text", { x: x + SILO_W / 2, y: SILO_TOP + SILO_H + 22, class: "dt-small" });
      label.textContent = shortName(m);
      g.append(label);
      g.append(svg("rect", { x: x + 14, y: SILO_TOP + SILO_H, width: 18, height: 8, fill: "#94a3b8" }));
    });
  }

  function shortName(m) {
    const name = m.item_name || m.item_code;
    return name.length > 9 ? name.slice(0, 8) + "…" : name;
  }

  function drawShelves() {
    const g = $("#dtShelves");
    g.replaceChildren();
    materials().slice(2, 5).forEach((m, i) => {
      const y = 248 + i * 42;
      const scale = scaleOf(m);
      g.append(svg("rect", { x: 372, y, width: 40, height: 22, rx: 3, fill: "#fff", stroke: "#e2e8f0" }));
      g.append(svg("rect", { x: 372, y, width: 40 * clamp((m.actual_qty || 0) / scale, 0, 1), height: 22, rx: 3,
        fill: BAR[m.status] || BAR.unknown, opacity: .8, class: "dt-silo-fill" }));
      if (m.reorder_point) {
        const rx = 372 + 40 * clamp(m.reorder_point / scale, 0, 1);
        g.append(svg("line", { x1: rx, x2: rx, y1: y - 2, y2: y + 24, stroke: "#ef4444", "stroke-width": 2 }));
      }
      const t = svg("text", { x: 392, y: y + 33, class: "dt-small" });
      t.textContent = shortName(m);
      g.append(t);
    });
  }

  function drawCrates() {
    const g = $("#dtCrates");
    g.replaceChildren();
    const sales = (data && data.sales) || [];
    sales.slice(0, 8).forEach((s, i) => {
      const x = 728 + (i % 4) * 28, y = 360 - Math.floor(i / 4) * 26;
      const due = dueLevel(s.delivery_date);
      g.append(svg("rect", { x, y, width: 24, height: 22, rx: 3, fill: due === "bad" ? "#fca5a5" : due ? "#fbbf24" : "#fde68a", stroke: "#d97706" }));
      g.append(svg("line", { x1: x, x2: x + 24, y1: y + 11, y2: y + 11, stroke: "#d97706" }));
    });
    const t = svg("text", { x: 781, y: 310, class: "dt-small" });
    t.textContent = `${sales.length} Aufträge offen`;
    g.append(t);
  }

  function drawFinance() {
    const f = finance();
    const gauge = $("#dtGauge");
    if (!f) {
      gauge.setAttribute("stroke-dasharray", "0 100");
      $("#dtCash").textContent = "–";
      $("#dtBudgetText").textContent = "Budget unbekannt";
      return;
    }
    const value = f.projected_liquidity ?? 0;
    const reserve = f.minimum_reserve ?? 0;
    const max = Math.max(reserve * 2.5, value * 1.2, 1);
    gauge.setAttribute("stroke-dasharray", `${clamp(value / max, 0, 1) * 100} 100`);
    gauge.setAttribute("stroke", { ok: "#22c55e", warn: "#f59e0b", bad: "#ef4444" }[f.liquidity_status] || "#94a3b8");
    // Marke für die Mindestreserve auf dem Halbkreis
    const a = Math.PI * (1 - clamp(reserve / max, 0, 1));
    const cx = 898, cy = 132, r = 52;
    const line = $("#dtGaugeReserve");
    line.setAttribute("x1", cx + (r - 9) * Math.cos(a)); line.setAttribute("y1", cy - (r - 9) * Math.sin(a));
    line.setAttribute("x2", cx + (r + 9) * Math.cos(a)); line.setAttribute("y2", cy - (r + 9) * Math.sin(a));
    $("#dtCash").textContent = euro(value);
    const b = f.monthly_budget ? clamp(f.committed_this_month / f.monthly_budget, 0, 1) : 0;
    const bar = $("#dtBudgetBar");
    bar.setAttribute("width", 190 * b);
    bar.setAttribute("fill", { ok: "#3b5bfd", warn: "#f59e0b", bad: "#ef4444" }[f.budget_status] || "#94a3b8");
    $("#dtBudgetText").textContent = `Einkauf Monat ${euro(f.committed_this_month)} / ${euro(f.monthly_budget)}`;
  }

  function production() {
    const orders = (data && data.production) || [];
    const qty = orders.reduce((s, o) => s + (o.qty || 0), 0);
    const done = orders.reduce((s, o) => s + (o.produced_qty || 0), 0);
    return { orders, qty, done, ratio: qty ? done / qty : 0 };
  }

  function drawProduction() {
    const h = 62 * production().ratio;
    const bar = $("#dtProdBar");
    bar.setAttribute("y", 346 - h);
    bar.setAttribute("height", h);
  }

  // Lkw stehen da, wo gerade etwas unterwegs ist (keine Simulation)
  function drawTrucks() {
    const g = $("#dtTrucks");
    g.replaceChildren();
    const deliveries = (data && data.deliveries) || [];
    const dueSales = ((data && data.sales) || []).filter(s => dueLevel(s.delivery_date));
    if (deliveries.length) g.append(truck("#64748b", `${deliveries.length} PO`, 120, 432));
    if (dueSales.length) g.append(truck("#22c55e", `${dueSales.length} SO`, 905, 452));
  }

  function truck(color, label, x, y) {
    const g = svg("g", { transform: `translate(${x} ${y})` });
    g.append(svg("rect", { x: -34, y: -22, width: 40, height: 24, rx: 3, fill: color }));
    g.append(svg("path", { d: "M 6 -16 L 18 -16 L 24 -6 L 24 2 L 6 2 Z", fill: "#1e293b" }));
    g.append(svg("rect", { x: 10, y: -13, width: 8, height: 6, rx: 1, fill: "#bfdbfe" }));
    g.append(svg("circle", { cx: -22, cy: 4, r: 5, fill: "#0f172a" }));
    g.append(svg("circle", { cx: 14, cy: 4, r: 5, fill: "#0f172a" }));
    const t = svg("text", { x: -14, y: -7, "text-anchor": "middle", "font-size": 8, fill: "#fff", "font-weight": 700 });
    t.textContent = label;
    g.append(t);
    return g;
  }

  // ---------- Agent ----------

  function drawAgent() {
    const a = agentInfo();
    const goals = (a.open_goals || []).length;
    let text, caption;
    if (a.stopped) {
      text = "Not-Aus aktiv – keine autonomen Aktionen";
      caption = "Not-Aus aktiv";
    } else if (goals) {
      text = `arbeitet an ${goals} Zielabweichung${goals === 1 ? "" : "en"}`;
      caption = `${goals} offene${goals === 1 ? "s" : ""} Ziel${goals === 1 ? "" : "e"}`;
    } else {
      text = "Zielzustand erfüllt, überwacht weiter";
      caption = "Agent prüft den Zielzustand";
    }
    $("#dtAgentText").textContent = text;
    $("#dtAgent").classList.toggle("stopped", !!a.stopped);
    $("#dtAgent").classList.toggle("goals", !a.stopped && goals > 0);
    const pulse = root.querySelector("#dtAgentPulse .dt-pulse");
    pulse.classList.toggle("acting", !a.stopped && goals > 0);
    pulse.classList.toggle("stopped", !!a.stopped);
    $("#dtAgentCaption").textContent = caption;
  }

  // ---------- Kennzahlen-Fähnchen ----------

  function worstMaterial() {
    const order = { order: 0, review: 1, over: 2, unknown: 3, ok: 4 };
    return [...materials()].sort((a, b) => (order[a.status] ?? 5) - (order[b.status] ?? 5)
      || (a.coverage_days ?? 99) - (b.coverage_days ?? 99))[0];
  }

  function tags() {
    const list = [];
    const first = materials()[0];
    const worst = worstMaterial();
    const f = finance();
    const p = production();
    const deliveries = (data && data.deliveries) || [];
    const sales = (data && data.sales) || [];
    list.push({ zone: "suppliers", x: 86, y: 272, title: "Lieferungen", value: `${deliveries.length} unterwegs`, lvl: "ok" });
    if (first) list.push({ zone: "stock", x: 305, y: 154, title: first.item_name,
      value: `${num(first.actual_qty)} ${first.uom} · BP ${num(first.reorder_point)}`, lvl: STATUS[first.status].lvl });
    if (worst && worst.status !== "ok") list.push({ zone: "stock", x: 405, y: 250, title: STATUS[worst.status].label,
      value: `${worst.item_name}${worst.coverage_days !== null ? ` · ${num(worst.coverage_days, 1)} Tage` : ""}`,
      lvl: STATUS[worst.status].lvl, small: true });
    list.push({ zone: "bakery", x: 575, y: 180, title: "Arbeitsaufträge",
      value: p.orders.length ? `${p.orders.length} offen (${pct(p.ratio)})` : "keine offen", lvl: "ok" });
    list.push({ zone: "shipping", x: 781, y: 256, title: "Versand",
      value: `${sales.filter(s => dueLevel(s.delivery_date)).length} heute fällig`, lvl: sales.some(s => dueLevel(s.delivery_date) === "bad") ? "warn" : "ok" });
    if (f) list.push({ zone: "finance", x: 690, y: 96, title: "über Mindestreserve",
      value: f.minimum_reserve !== null ? euro(f.projected_liquidity - f.minimum_reserve) : "unbekannt", lvl: f.liquidity_status });
    if (data && data.customers !== null && data.customers !== undefined)
      list.push({ zone: "customers", x: 930, y: 244, title: "Kunden", value: `${data.customers} aktiv`, lvl: "ok" });
    return list;
  }

  function drawTags() {
    $("#dtTags").replaceChildren(...tags().map(t => el("div", {
      class: "dt-tag" + (t.lvl === "ok" || t.lvl === "info" || t.lvl === "unknown" ? "" : " " + t.lvl),
      style: `left:${t.x / 10}%;top:${t.y / 5.6}%;${t.small ? "font-size:10.5px" : ""}`,
      onclick: () => select(t.zone)
    }, el("span", {}, t.title), el("strong", {}, t.value))));
  }

  // ---------- KPI-Leiste ----------

  function drawKpis() {
    const f = finance();
    const target = inTarget();
    const goals = (agentInfo().open_goals || []).length;
    const deliveries = (data && data.deliveries) || [];
    const sales = (data && data.sales) || [];
    const below = materials().filter(m => m.status === "order" || m.status === "review").length;
    const kpis = [
      { label: "Lager im Zielzustand", value: target.known ? `${target.ok} / ${target.known}` : "–",
        sub: below ? `${below} Artikel unter Bestellpunkt` : "alle über Bestellpunkt",
        lvl: materials().some(m => m.status === "order") ? "bad" : below || target.ok < target.known ? "warn" : "ok", zone: "stock" },
      { label: "Liquidität nach Verpflichtungen", value: f ? euro(f.projected_liquidity) : "–",
        sub: f && f.minimum_reserve !== null ? `Mindestreserve ${euro(f.minimum_reserve)}` : "Reserve unbekannt",
        lvl: f ? f.liquidity_status : "warn", zone: "finance" },
      { label: "Einkaufsbudget Monat", value: f && f.monthly_budget ? pct(f.committed_this_month / f.monthly_budget) : "–",
        sub: f ? `${euro(Math.max(0, (f.monthly_budget || 0) - (f.committed_this_month || 0)))} frei` : "",
        lvl: f ? f.budget_status : "warn", zone: "finance" },
      { label: "Lieferungen unterwegs", value: String(deliveries.length),
        sub: deliveries[0] ? `nächste: ${deliveries[0].supplier} · ${shortDate(deliveries[0].schedule_date)}` : "keine", lvl: "ok", zone: "suppliers" },
      { label: "Offene Kundenaufträge", value: String(sales.length),
        sub: euro(sales.reduce((s, x) => s + (x.grand_total || 0), 0)) + " Auftragswert", lvl: "ok", zone: "shipping" },
      { label: "Offene Ziele des Agenten", value: String(goals),
        sub: agentInfo().stopped ? "Not-Aus aktiv" : goals ? "autonom gestartete Prozesse" : "nichts zu tun",
        lvl: agentInfo().stopped ? "bad" : goals ? "warn" : "ok", zone: "agent" }
    ];
    $("#dtKpis").replaceChildren(...kpis.map(k => el("div", {
      class: "dt-kpi" + (k.lvl === "ok" ? "" : k.lvl === "unknown" ? " warn" : " " + k.lvl),
      style: "cursor:pointer", onclick: () => select(k.zone)
    }, el("span", {}, k.label), el("strong", {}, k.value), el("small", {}, k.sub))));
  }

  // ---------- Detail-Panel ----------

  // Balken: Ist-Wert auf einer Skala mit Marken (Bestellpunkt, Sicherheitsbestand, Max.)
  function meter(label, current, scale, rightText, lvl, marks = []) {
    return el("div", { class: "dt-meter" },
      el("div", { class: "dt-meter-head" }, el("strong", {}, label), el("span", {}, rightText)),
      el("div", { class: "dt-track" },
        el("div", { class: "dt-fill" + (lvl === "ok" ? "" : " " + lvl), style: `width:${clamp((current || 0) / scale, 0, 1) * 100}%` }),
        ...marks.filter(m => m.value).map(m => el("div", { class: "dt-mark " + m.cls,
          style: `left:${clamp(m.value / scale, 0, 1) * 100}%`, title: `${m.title}: ${num(m.value)}` }))));
  }

  function facts(rows) {
    return el("dl", { class: "dt-facts" }, rows.filter(Boolean).flatMap(([k, v, cls]) =>
      [el("dt", { class: cls }, k), el("dd", { class: cls }, v)]));
  }

  const PANELS = {
    stock: () => [
      el("h3", {}, "🏭 Rohstofflager · Ist gegen Ziel"),
      el("p", { class: "dt-muted" }, "Zielzustand aus dem Wochen-Forecast. Liegt der Bestand inkl. offener Bestellungen am Bestellpunkt oder darunter, startet der Agent einen Prozess."),
      el("div", { class: "dt-legend" },
        el("span", {}, el("i", { style: "background:#ef4444" }), "Bestellpunkt"),
        el("span", {}, el("i", { style: "background:#f59e0b" }), "Sicherheitsbestand"),
        el("span", {}, el("i", { style: "background:#94a3b8" }), "max. Reichweite")),
      materials().length ? materials().map(m => {
        const st = STATUS[m.status] || STATUS.unknown;
        return el("div", { class: "dt-item" },
          el("div", { class: "dt-status" }, el("strong", {}, `${m.item_name} `, el("span", { class: "dt-muted" }, m.item_code)),
            el("span", { class: "dt-chip " + st.lvl }, st.label)),
          meter("Bestand", m.actual_qty, scaleOf(m), `${num(m.actual_qty)} ${m.uom}`, st.lvl === "info" ? "ok" : st.lvl, [
            { value: m.reorder_point, cls: "limit", title: "Bestellpunkt" },
            { value: m.safety_stock, cls: "safety", title: "Sicherheitsbestand" },
            { value: m.max_stock, cls: "max", title: "Maximalbestand" }]),
          facts([
            ["bestellt (unterwegs)", `${num(m.ordered_qty)} ${m.uom}`],
            ["Bestellpunkt", m.reorder_point !== null ? `${num(m.reorder_point)} ${m.uom}` : "–"],
            ["Sicherheitsbestand", m.safety_stock !== null ? `${num(m.safety_stock)} ${m.uom}` : "–"],
            ["Verbrauch (Forecast)", m.per_day !== null ? `${num(m.per_day, 1)} ${m.uom}/Tag` : "–"],
            ["Reichweite", m.coverage_days !== null ? `${num(m.coverage_days, 1)} Tage` + (m.max_coverage_days ? ` (max. ${m.max_coverage_days})` : "") : "–"],
            ["Lieferzeit", m.lead_time_days ? `${m.lead_time_days} Tage` : "–"]
          ]),
          m.forecast_reason ? el("div", { class: "dt-reason" }, `Forecast KW ab ${shortDate(m.forecast_week)}: ${m.forecast_reason}`) : null,
          m.error ? el("div", { class: "dt-reason" }, `⚠ ${m.status === "unknown" ? "Kein gültiger Forecast für diese Woche." : m.error}`) : null);
      }) : el("p", { class: "dt-muted" }, "Keine Artikel im Zielbild (policy/rules.yaml → supply.max_stock_coverage_days).")
    ],
    finance: () => {
      const f = finance();
      if (!f) return [el("h3", {}, "🏦 Finanzdepot"), el("p", { class: "dt-muted" }, "Finanzdaten konnten nicht geladen werden.")];
      const reserveLvl = f.liquidity_status === "unknown" ? "warn" : f.liquidity_status;
      return [
        el("h3", {}, "🏦 Finanzdepot"),
        meter("Liquidität nach Verpflichtungen", f.projected_liquidity, Math.max((f.minimum_reserve || 0) * 2.5, (f.projected_liquidity || 0) * 1.2, 1),
          euro(f.projected_liquidity), reserveLvl, [{ value: f.minimum_reserve, cls: "limit", title: "Mindestreserve" }]),
        facts([
          ["Bank und Kasse", euro(f.liquid_funds)],
          ["− offene Lieferantenrechnungen", euro(f.open_liabilities)],
          ["− offene Bestellungen (nicht berechnet)", euro(f.open_commitments)],
          ["= verfügbar", euro(f.projected_liquidity), "dt-sum"],
          ["Ø Monatsumsatz", euro(f.average_monthly_revenue)],
          ["Mindestreserve", f.minimum_reserve !== null ? `${euro(f.minimum_reserve)} (${pct(f.minimum_liquidity_ratio)})` : "unbekannt"]
        ]),
        el("p", { class: "dt-muted" }, "Eine Bestellung oder Zahlung, die unter die Mindestreserve führt, blockiert die Governance (harte Regel)."),
        meter("Einkaufsbudget diesen Monat", f.committed_this_month, f.monthly_budget || 1,
          `${euro(f.committed_this_month)} / ${euro(f.monthly_budget)}`, f.budget_status === "unknown" ? "warn" : f.budget_status,
          [{ value: (f.monthly_budget || 0) * (f.budget_warning_ratio || 0), cls: "safety", title: "Warnschwelle" }]),
        facts([
          ["Warnschwelle", pct(f.budget_warning_ratio || 0)],
          ["Freigabe nötig ab", f.po_approval_threshold ? `${euro(f.po_approval_threshold)} je Bestellung` : "–"]
        ]),
        f.error ? el("div", { class: "dt-reason" }, `⚠ Umsatz für die Mindestreserve nicht lesbar: ${f.error}`) : null
      ];
    },
    suppliers: () => {
      const list = (data && data.deliveries) || [];
      return [
        el("h3", {}, "🚚 Offene Bestellungen · Ware unterwegs"),
        list.length ? el("ul", { class: "dt-rows" }, list.map(d => el("li", {},
          el("span", {}, docLink("Purchase Order", d.name), el("br"), el("span", { class: "dt-muted" }, `${d.supplier} · ${euro(d.grand_total)}`)),
          el("span", { style: "display:flex;flex-direction:column;align-items:flex-end;gap:4px" },
            el("span", { class: "dt-chip " + (dueLevel(d.schedule_date) === "bad" ? "bad" : "info") }, shortDate(d.schedule_date)),
            el("span", { class: "dt-bar", title: `${num(d.per_received)} % erhalten` }, el("i", { style: `width:${d.per_received}%` }))))))
          : el("p", { class: "dt-muted" }, "Keine offenen Bestellungen.")
      ];
    },
    bakery: () => {
      const p = production();
      return [
        el("h3", {}, "🔥 Backstube · Arbeitsaufträge"),
        p.orders.length ? meter("Fortschritt gesamt", p.done, p.qty || 1, `${num(p.done)} / ${num(p.qty)}`, "ok") : null,
        p.orders.length ? el("ul", { class: "dt-rows" }, p.orders.map(o => el("li", {},
          el("span", {}, el("strong", {}, o.item_name), el("br"), docLink("Work Order", o.name)),
          el("span", { class: "dt-chip info" }, `${num(o.produced_qty)} / ${num(o.qty)} ${o.uom || ""}`))))
          : el("p", { class: "dt-muted" }, "Keine offenen Arbeitsaufträge.")
      ];
    },
    shipping: () => {
      const list = (data && data.sales) || [];
      return [
        el("h3", {}, "📦 Versand · offene Kundenaufträge"),
        list.length ? el("ul", { class: "dt-rows" }, list.map(s => {
          const due = dueLevel(s.delivery_date);
          return el("li", {},
            el("span", {}, el("strong", {}, s.customer), el("br"), docLink("Sales Order", s.name),
              el("span", { class: "dt-muted" }, ` · ${euro(s.grand_total)}`)),
            el("span", { class: "dt-chip" + (due ? " " + due : "") },
              due === "bad" ? `überfällig ${shortDate(s.delivery_date)}` : due ? "heute" : shortDate(s.delivery_date)));
        })) : el("p", { class: "dt-muted" }, "Keine offenen Kundenaufträge.")
      ];
    },
    customers: () => {
      const sales = (data && data.sales) || [];
      const by = {};
      sales.forEach(s => (by[s.customer] = (by[s.customer] || 0) + 1));
      return [
        el("h3", {}, "🧑‍🍳 Kunden"),
        el("p", { class: "dt-muted" }, `${data && data.customers !== null ? data.customers : "–"} aktive Kunden in ERPNext.`),
        Object.keys(by).length ? el("ul", { class: "dt-rows" }, Object.entries(by).map(([c, n]) =>
          el("li", {}, el("span", {}, c), el("span", { class: "dt-chip info" }, `${n} offen`))))
          : el("p", { class: "dt-muted" }, "Kein Kunde wartet gerade auf eine Lieferung.")
      ];
    },
    agent: () => {
      const a = agentInfo();
      const goals = a.open_goals || [];
      return [
        el("h3", {}, "🤖 Agent · Zielbild"),
        el("div", { class: "dt-status" }, el("strong", {}, "Not-Aus"),
          el("span", { class: "dt-chip " + (a.stopped ? "bad" : a.stopped === false ? "" : "warn") },
            a.stopped ? "aktiv" : a.stopped === false ? "aus – Agent darf handeln" : "unbekannt")),
        a.stopped && a.stop_reason ? el("div", { class: "dt-reason" }, a.stop_reason) : null,
        data && data.mission ? el("p", { class: "dt-muted" }, data.mission) : null,
        data && (data.goal_priorities || []).length ? facts(data.goal_priorities.map((g, i) => [`Priorität ${i + 1}`, g.replace(/_/g, " ")])) : null,
        el("div", { class: "dt-status" }, el("strong", {}, "Offene Zielabweichungen"),
          el("span", { class: "dt-chip" + (goals.length ? " warn" : "") }, String(goals.length))),
        goals.length ? el("ul", { class: "dt-rows" }, goals.map(g => el("li", {},
          el("span", {}, el("strong", {}, g.name), el("br"), el("span", { class: "dt-muted" }, `${g.goal_key} · seit ${timeOf(g.created_at)}`)),
          el("span", { class: "dt-chip info" }, g.autonomy_level || "L1"))))
          : el("p", { class: "dt-muted" }, "Keine – der Zielzustand ist erfüllt oder ein Mensch kümmert sich."),
        el("p", { class: "dt-muted" }, `Neue Zielprozesse startet der Agent mit Autonomiestufe ${a.goal_autonomy_level || "L1"}.`)
      ];
    }
  };

  function drawPanel() {
    $("#dtPanel").replaceChildren(...(data ? PANELS[selected]() : [el("p", { class: "dt-muted" }, "Lade Daten …")]).flat().filter(Boolean));
    root.querySelectorAll(".dt-zone").forEach(z => z.classList.toggle("selected", z.dataset.zone === selected));
  }

  function select(zone) {
    selected = zone;
    drawPanel();
  }

  // ---------- Ereignisse ----------

  function drawFeed() {
    const events = (data && data.events) || [];
    $("#dtFeed").replaceChildren(...(events.length ? events.map(e => {
      if (e.kind === "process") {
        return el("li", {}, el("time", {}, timeOf(e.at)),
          el("span", { class: "dt-text" }, `${STARTED[e.started_by] || "·"} Neuer Prozess: ${e.text}`));
      }
      const [label, cls] = DECISION[e.decision] || [e.decision || "–", ""];
      return el("li", {}, el("time", {}, timeOf(e.at)), el("span", { class: "dt-text" }, `⚙️ ${e.text}`),
        el("span", { class: "dt-chip " + cls }, label));
    }) : [el("li", {}, el("span", { class: "dt-muted" }, "Noch keine Ereignisse."))]));
  }

  function drawErrors() {
    const errors = (data && data.errors) || {};
    const box = $("#dtErrors");
    const names = { materials: "Lager", finance: "Finanzen", deliveries: "Bestellungen", sales: "Kundenaufträge",
      production: "Arbeitsaufträge", customers: "Kunden", agent: "Agent", events: "Ereignisse", rules: "Zielbild (rules.yaml)" };
    const keys = Object.keys(errors);
    box.hidden = !keys.length;
    box.replaceChildren(el("strong", {}, "Nicht alles konnte geladen werden:"),
      ...keys.map(k => el("div", {}, `${names[k] || k}: ${errors[k]}`)));
  }

  function render() {
    drawSilos(); drawShelves(); drawCrates(); drawFinance(); drawProduction(); drawTrucks();
    drawAgent(); drawTags(); drawKpis(); drawPanel(); drawFeed(); drawErrors();
    $("#dtCustomerCount").textContent = data && data.customers !== null ? `${data.customers} aktive Kunden` : "–";
  }

  // =====================================================
  // LADEN
  // =====================================================

  async function load(refresh = false) {
    if (loading) return;
    loading = true;
    $("#dtRefresh").disabled = true;
    try {
      data = await api("/twin" + (refresh ? "?refresh=true" : ""));
      const at = new Date(data.business_now || data.checked_at);
      const when = at.toLocaleString("de-DE", { weekday: "short", day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" });
      $("#dtClock").textContent = data.simulated
        ? `Live aus ERPNext · ${data.company} · 🕐 simulierte Zeit ${when}`
        : `Live aus ERPNext · ${data.company} · Stand ${when}`;
      $("#dtLive").classList.remove("off");
      $("#dtMission").textContent = data.mission ? `Zielbild: ${data.mission}` : "";
      render();
    } catch (error) {
      $("#dtClock").textContent = `Backend nicht erreichbar: ${error.message}`;
      $("#dtLive").classList.add("off");
      if (!data) drawPanel();
    } finally {
      loading = false;
      $("#dtRefresh").disabled = false;
    }
  }

  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(async () => {
      if (!document.hidden && document.body.contains(root)) await load();
      if (document.body.contains(root)) schedule();
    }, CONFIG.REFRESH_MS);
  }

  // =====================================================
  // DEMO-DATEN (nur ?demo=1, ohne Backend)
  // =====================================================

  function demoData() {
    const now = new Date();
    const day = (d) => { const x = new Date(now); x.setDate(x.getDate() + d); return x.toISOString().slice(0, 10); };
    return {
      checked_at: now.toISOString(), company: "Masterprojekt",
      business_now: now.toISOString(), business_today: now.toISOString().slice(0, 10), simulated: false,
      mission: "Maintain reliable material availability while minimizing procurement costs and capital commitment, and preserving the company's liquidity at all times.",
      goal_priorities: ["supply_availability", "procurement_costs", "capital_commitment"],
      materials: [
        { item_code: "RM-001", item_name: "Wheat Flour", uom: "Kg", actual_qty: 120, ordered_qty: 0, position: 120, per_day: 22.5,
          safety_stock: 60, reorder_point: 150, lead_time_days: 4, max_coverage_days: 30, max_stock: 675, coverage_days: 5.3,
          status: "order", forecast_week: day(-3), forecast_reason: "Höherer Bedarf vor Weihnachten (+15 %).", error: null },
        { item_code: "RM-002", item_name: "Sugar", uom: "Kg", actual_qty: 140, ordered_qty: 50, position: 190, per_day: 4,
          safety_stock: 12, reorder_point: 30, lead_time_days: 5, max_coverage_days: 30, max_stock: 120, coverage_days: 35,
          status: "over", forecast_week: day(-3), forecast_reason: "Normaler Verbrauch.", error: null },
        { item_code: "RM-004", item_name: "Butter", uom: "Kg", actual_qty: 18, ordered_qty: 40, position: 58, per_day: 6,
          safety_stock: 20, reorder_point: 50, lead_time_days: 2, max_coverage_days: 7, max_stock: 42, coverage_days: 3,
          status: "review", forecast_week: day(-3), forecast_reason: "Croissant-Aktion am Wochenende.", error: null }
      ],
      finance: { currency: "EUR", liquid_funds: 24800, open_liabilities: 3120, open_commitments: 1450, projected_liquidity: 20230,
        average_monthly_revenue: 31500, minimum_liquidity_ratio: 0.2, minimum_reserve: 6300, liquidity_status: "ok",
        monthly_budget: 15000, budget_warning_ratio: 0.8, committed_this_month: 11200, budget_status: "ok",
        po_approval_threshold: 5000, error: null },
      deliveries: [{ name: "PUR-ORD-2026-00131", supplier: "Emscher Dairy eG", schedule_date: day(1), grand_total: 240, per_received: 0 }],
      sales: [
        { name: "SAL-ORD-2026-00041", customer: "Grugapark Bistro", delivery_date: day(0), grand_total: 21, per_delivered: 0 },
        { name: "SAL-ORD-2026-00042", customer: "Lake Baldeney Hotel", delivery_date: day(1), grand_total: 107, per_delivered: 0 },
        { name: "SAL-ORD-2026-00043", customer: "Sunshine Daycare", delivery_date: day(2), grand_total: 42, per_delivered: 0 }
      ],
      production: [{ name: "MFG-WO-2026-00012", item_code: "FG-001", item_name: "Wheat Roll", qty: 300, produced_qty: 180, uom: "Nos", status: "In Process" }],
      customers: 7,
      agent: { stopped: false, stop_reason: "", goal_autonomy_level: "L1",
        open_goals: [{ process_id: "p1", name: "Review flour replenishment", goal_key: "stock:Masterprojekt:RM-001", created_at: now.toISOString(), autonomy_level: "L1" }] },
      events: [
        { at: now.toISOString(), kind: "decision", decision: "escalate", text: "Purchase Order über 200 kg Mehl anlegen" },
        { at: now.toISOString(), kind: "process", started_by: "agent", text: "Review flour replenishment" },
        { at: new Date(now - 3600e3).toISOString(), kind: "process", started_by: "request", text: "Portal-Bestellung: Grugapark Bistro" }
      ],
      errors: {}
    };
  }

  // =====================================================
  // START
  // =====================================================

  root.querySelectorAll(".dt-zone").forEach(z => {
    z.setAttribute("tabindex", "0");
    z.setAttribute("role", "button");
    z.addEventListener("click", () => select(z.dataset.zone));
    z.addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select(z.dataset.zone); } });
  });
  $("#dtAgent").addEventListener("click", () => select("agent"));
  $("#dtAgent").addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select("agent"); } });
  $("#dtRefresh").addEventListener("click", () => load(true));
  document.addEventListener("visibilitychange", () => { if (!document.hidden && document.body.contains(root)) load(); });

  drawPanel();
  load().then(schedule);
})();
