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
    ERP_LINKS: true,            // Belegnummern als Link nach ERPNext (/app/...)
    // 3D-Bibliothek (wird beim Öffnen der Seite geladen)
    THREE_URL: "https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js"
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
  // 3D-BETRIEBSGELÄNDE (Three.js, cdnjs)
  // =====================================================
  // Das ganze Gelände als 3D-Modell: Lieferanten links, Rohstofflager mit
  // Silos, Backstube, Versand, Bürogebäude (Finanzen), Kunden rechts, die
  // Straße dazwischen. Gebäude und Schilder sind anklickbar und öffnen das
  // Detail-Panel. Silos, Kisten, Lkw und Statusfarben kommen aus GET /twin.

  // Arbeitsaufträge: Menge, erledigt, Anteil
  function production() {
    const orders = (data && data.production) || [];
    const qty = orders.reduce((s, o) => s + (o.qty || 0), 0);
    const done = orders.reduce((s, o) => s + (o.produced_qty || 0), 0);
    return { orders, qty, done, ratio: qty ? done / qty : 0 };
  }

  const LVL_COLOR = { ok: 0x22c55e, warn: 0xf59e0b, bad: 0xef4444, info: 0x3b5bfd, unknown: 0x94a3b8 };
  const SILO_COLOR = { ok: 0xf3d98b, order: 0xf87171, review: 0xfbbf24, over: 0xa5b4fc, unknown: 0xcbd5e1 };

  // Ansicht beim Start und für "Ansicht zurücksetzen"
  const HOME_VIEW = { theta: 0.5, phi: 0.86, radius: 175, target: [2, 0, -4] };

  // angeklicktes Fahrzeug: {kind: "po", name} oder {kind: "trip", date}, im Panel hervorgehoben
  let focusDoc = null;

  const world = {
    ready: false, failed: false, T: null,
    renderer: null, scene: null, camera: null,
    zones: {}, pickables: [], labels: {},
    dyn: {},                         // Objekte, die sich mit den Daten ändern
    view: { ...HOME_VIEW, target: HOME_VIEW.target.slice() },
    goal: null,                      // Kamerafahrt zu einer Zone
    hover: null, auto: false, time: 0
  };

  function loadThree() {
    if (window.THREE) return Promise.resolve(window.THREE);
    return new Promise((resolve, reject) => {
      const existing = document.querySelector("script[data-dt-three]");
      const script = existing || document.createElement("script");
      script.addEventListener("load", () => window.THREE ? resolve(window.THREE) : reject(new Error("THREE fehlt")));
      script.addEventListener("error", () => reject(new Error("Three.js nicht ladbar")));
      if (!existing) {
        script.src = CONFIG.THREE_URL;
        script.async = true;
        script.dataset.dtThree = "1";
        document.head.appendChild(script);
      }
    });
  }

  // ---------- Bausteine ----------

  function mat(color, extra = {}) {
    const T = world.T;
    return new T.MeshStandardMaterial({ color, roughness: 0.85, metalness: 0.02, flatShading: true, ...extra });
  }

  function mesh(geometry, material, x = 0, y = 0, z = 0, shadow = true) {
    const m = new world.T.Mesh(geometry, material);
    m.position.set(x, y, z);
    m.castShadow = shadow;
    m.receiveShadow = true;
    return m;
  }

  // Quader, der auf dem Boden steht (y = Unterkante)
  function block(w, h, d, color, x, y, z, extra) {
    return mesh(new world.T.BoxGeometry(w, h, d), mat(color, extra), x, y + h / 2, z);
  }

  function cylinder(r, h, color, x, y, z, seg = 20, extra) {
    return mesh(new world.T.CylinderGeometry(r, r, h, seg), mat(color, extra), x, y + h / 2, z);
  }

  // Satteldach: Dreieck in x/y, Länge in z
  function roof(w, h, d, color, x, y, z) {
    const T = world.T;
    const shape = new T.Shape();
    shape.moveTo(-w / 2 - 0.4, 0);
    shape.lineTo(w / 2 + 0.4, 0);
    shape.lineTo(0, h);
    shape.closePath();
    const g = new T.ExtrudeGeometry(shape, { depth: d + 0.8, bevelEnabled: false });
    g.translate(0, 0, -(d + 0.8) / 2);
    return mesh(g, mat(color), x, y, z);
  }

  // Fensterband (leicht leuchtend)
  function windows(group, w, rows, x, y0, z, color = 0xbfdbfe, dz = 0.06, rowGap = 2.2) {
    for (let r = 0; r < rows; r++) {
      group.add(block(w, 1, 0.12, color, x, y0 + r * rowGap, z + dz, { emissive: color, emissiveIntensity: 0.25, roughness: 0.3 }));
    }
  }

  function tree(x, z, s = 1) {
    const T = world.T;
    const g = new T.Group();
    g.add(cylinder(0.35 * s, 1.6 * s, 0x8b5e34, 0, 0, 0, 6));
    const crown = mesh(new T.ConeGeometry(1.6 * s, 3.6 * s, 7), mat(0x3f9d5a), 0, 1.4 * s + 1.8 * s, 0);
    g.add(crown);
    g.position.set(x, 0, z);
    return g;
  }

  function car(color, x, z, rot = 0) {
    const g = new world.T.Group();
    g.add(block(3.2, 1, 1.6, color, 0, 0.35, 0));
    g.add(block(1.8, 0.8, 1.4, 0xdbeafe, -0.2, 1.35, 0, { roughness: 0.3 }));
    g.position.set(x, 0, z);
    g.rotation.y = rot;
    return g;
  }

  function truck(color, label) {
    const T = world.T;
    const g = new T.Group();
    g.add(block(6, 3, 2.8, color, -1.2, 0.8, 0));                       // Koffer
    g.add(block(2.2, 2.4, 2.6, 0x1e293b, 2.9, 0.8, 0));                  // Kabine
    g.add(block(0.1, 1, 2.2, 0xbfdbfe, 4.02, 2, 0, { emissive: 0x93c5fd, emissiveIntensity: 0.3 }));
    [-3, 0.6, 3].forEach(wx => [-1.4, 1.4].forEach(wz => {
      const wheel = mesh(new T.CylinderGeometry(0.6, 0.6, 0.4, 12), mat(0x0f172a), wx, 0.6, wz);
      wheel.rotation.x = Math.PI / 2;
      g.add(wheel);
    }));
    g.userData.label = label;
    return g;
  }

  // Zone registrieren: alles darin ist anklickbar
  function zone(key, group, anchorY, focus) {
    group.traverse(o => {
      if (o.isMesh) {
        o.userData.zone = key;
        world.pickables.push(o);
      }
    });
    const p = group.position;
    world.zones[key] = {
      group,
      anchor: new world.T.Vector3(p.x, anchorY, p.z),
      focus: focus || [p.x, 0, p.z]
    };
    world.scene.add(group);
    return group;
  }

  // ---------- Szene aufbauen ----------

  function buildWorld() {
    const T = world.T;
    const scene = world.scene;

    // Boden, Gelände, Straßen
    const ground = mesh(new T.PlaneGeometry(260, 200), mat(0x9fd29a), 0, 0, 0, false);
    ground.rotation.x = -Math.PI / 2;
    scene.add(ground);

    const site = mesh(new T.BoxGeometry(70, 0.2, 40), mat(0xe7e5e4), 2, 0.1, -6, false);   // Betriebshof
    scene.add(site);

    const road = mesh(new T.BoxGeometry(220, 0.25, 9), mat(0x475569), 0, 0.13, 20, false);
    scene.add(road);
    for (let x = -105; x < 110; x += 8) {
      scene.add(mesh(new T.BoxGeometry(4, 0.05, 0.45), mat(0xf8fafc, { emissive: 0xffffff, emissiveIntensity: 0.15 }), x, 0.28, 20, false));
    }
    // Zufahrt zum Hof und Querstraßen zu Lieferanten und Kunden
    scene.add(mesh(new T.BoxGeometry(8, 0.24, 12), mat(0x64748b), 2, 0.12, 11, false));
    scene.add(mesh(new T.BoxGeometry(7, 0.24, 30), mat(0x64748b), -62, 0.12, 4, false));
    scene.add(mesh(new T.BoxGeometry(7, 0.24, 30), mat(0x64748b), 66, 0.12, 4, false));

    // Zaun um das Gelände
    const fence = mat(0x94a3b8);
    [[-33, -26, 0.3, 40, true], [37, -26, 0.3, 40, true]].forEach(([x]) =>
      scene.add(mesh(new T.BoxGeometry(0.3, 1.4, 40), fence, x, 0.7, -6)));
    scene.add(mesh(new T.BoxGeometry(70, 1.4, 0.3), fence, 2, 0.7, -26));
    scene.add(mesh(new T.BoxGeometry(30, 1.4, 0.3), fence, -18, 0.7, 14));
    scene.add(mesh(new T.BoxGeometry(30, 1.4, 0.3), fence, 22, 0.7, 14));

    // Bäume und Parkplatz
    [[-38, -30], [-90, -20], [-80, 30], [40, -32], [30, 30], [90, -24], [96, 30], [-48, 34],
     [52, 36], [-8, 34], [14, 36], [-20, -34], [8, -34], [74, -28], [-74, -32], [110, 0], [-112, 6]]
      .forEach(([x, z], i) => scene.add(tree(x, z, 0.8 + (i % 3) * 0.2)));
    [[-31, 10, 0xef4444], [-27, 10, 0x3b82f6], [-23, 10, 0xf8fafc], [-19, 10, 0x22c55e]]
      .forEach(([x, z, c]) => scene.add(car(c, x, z, Math.PI / 2)));

    buildSuppliers();
    buildStock();
    buildBakery();
    buildShipping();
    buildOffice();
    buildCustomers();
    buildAgent();
    buildTrucks();
  }

  function buildSuppliers() {
    const T = world.T;
    const g = new T.Group();
    g.position.set(-70, 0, -8);

    // Mühle mit drehenden Flügeln
    g.add(cylinder(3, 12, 0xe7d3b0, -6, 0, -4, 10));
    g.add(mesh(new T.ConeGeometry(3.6, 4, 10), mat(0x92400e), -6, 14, -4));
    const blades = new T.Group();
    for (let i = 0; i < 4; i++) {
      const b = block(1.2, 8, 0.2, 0xfafaf9, 0, 0, 0);
      b.position.y = 4;
      const arm = new T.Group();
      arm.add(b);
      arm.rotation.z = i * Math.PI / 2;
      blades.add(arm);
    }
    blades.position.set(-6, 10, -0.6);
    g.add(blades);
    world.dyn.mill = blades;

    // Molkerei (Scheune + Tank)
    g.add(block(10, 6, 8, 0xb91c1c, 6, 0, -6));
    g.add(roof(10, 3.5, 8, 0x7f1d1d, 6, 6, -6));
    g.add(cylinder(2, 9, 0xe2e8f0, 13, 0, -6, 14, { metalness: 0.5, roughness: 0.4 }));

    // Großhandel
    g.add(block(12, 5, 7, 0x64748b, 2, 0, 6));
    g.add(block(12.4, 0.5, 7.4, 0x334155, 2, 5, 6));
    windows(g, 9, 1, 2, 1.6, 9.5);

    zone("suppliers", g, 19, [-70, 0, -6]);
  }

  function buildStock() {
    const T = world.T;
    const g = new T.Group();
    g.position.set(-15, 0, -3);

    // Halle
    g.add(block(16, 8, 12, 0xf1f5f9, 2, 0, 0));
    g.add(roof(16, 3.5, 12, 0x3b5bfd, 2, 8, 0));
    g.add(block(5, 5, 0.2, 0x94a3b8, 2, 0, 6.05));                         // Rolltor
    for (let i = 0; i < 4; i++) g.add(block(5, 0.12, 0.25, 0x64748b, 2, 0.8 + i * 1.1, 6.1));
    windows(g, 12, 1, 2, 6, 6);

    // Zwei Silos mit Füllstand (Bestand / Skala)
    world.dyn.silos = [];
    [[-10, -3], [-10, 3.5]].forEach(([sx, sz]) => {
      const shell = mesh(new T.CylinderGeometry(2.6, 2.6, 13, 20, 1, true),
        mat(0xe2e8f0, { transparent: true, opacity: 0.35, side: T.DoubleSide, roughness: 0.3 }), sx, 6.5, sz, false);
      g.add(shell);
      g.add(mesh(new T.ConeGeometry(2.7, 2, 20), mat(0xcbd5e1, { metalness: 0.4 }), sx, 14, sz));
      g.add(cylinder(2.8, 0.4, 0x94a3b8, sx, 0, sz, 20));
      const fill = mesh(new T.CylinderGeometry(2.4, 2.4, 1, 20), mat(SILO_COLOR.unknown), sx, 0.5, sz);
      g.add(fill);
      world.dyn.silos.push({ fill, height: 12.6 });
    });

    // Paletten im Hof (übrige Artikel)
    world.dyn.pallets = [];
    for (let i = 0; i < 3; i++) {
      const p = new T.Group();
      p.add(block(2.6, 0.4, 2.6, 0xa16207, 0, 0, 0));
      const load = block(2.3, 1, 2.3, 0xfde68a, 0, 0.4, 0);
      p.add(load);
      p.position.set(12, 0, -4 + i * 3.6);
      g.add(p);
      world.dyn.pallets.push(load);
    }

    zone("stock", g, 20, [-15, 0, -3]);
  }

  function buildBakery() {
    const T = world.T;
    const g = new T.Group();
    g.position.set(7, 0, -15);

    g.add(block(14, 7, 10, 0xfde7c8, 0, 0, 0));
    g.add(roof(14, 4, 10, 0xd97706, 0, 7, 0));
    g.add(block(2, 9, 2, 0x78716c, 4, 7, -2));                            // Schornstein
    // Ofenfenster: leuchten, wenn produziert wird
    world.dyn.oven = [];
    [-4, 0, 4].forEach(x => {
      const w = block(2.6, 2, 0.15, 0xffb347, x, 2, 5.05, { emissive: 0xff7a1a, emissiveIntensity: 0.6, roughness: 0.4 });
      g.add(w);
      world.dyn.oven.push(w.material);
    });
    g.add(block(3, 4, 0.2, 0x92400e, -5.2, 0, 5.05));                    // Tür
    // Fortschritt der Arbeitsaufträge: Säule neben dem Gebäude
    g.add(block(1.6, 10, 1.6, 0xe2e8f0, 9, 0, 4, { transparent: true, opacity: 0.45 }));
    const bar = block(1.3, 1, 1.3, 0x22c55e, 9, 0, 4, { emissive: 0x16a34a, emissiveIntensity: 0.35 });
    g.add(bar);
    world.dyn.prodBar = bar;

    // Rauch
    world.dyn.smoke = [];
    for (let i = 0; i < 6; i++) {
      const puff = mesh(new T.SphereGeometry(1, 8, 6), mat(0xe5e7eb, { transparent: true, opacity: 0.6 }), 4, 16, -2, false);
      puff.userData.phase = i / 6;
      g.add(puff);
      world.dyn.smoke.push(puff);
    }

    zone("bakery", g, 22, [7, 0, -15]);
  }

  function buildShipping() {
    const T = world.T;
    const g = new T.Group();
    g.position.set(27, 0, -3);

    g.add(block(12, 7, 12, 0xecfdf3, 0, 0, 0));
    g.add(block(12.6, 0.6, 12.6, 0x16a34a, 0, 7, 0));
    g.add(block(12, 1.2, 4, 0xa8a29e, 0, 0, 8));                          // Rampe
    [-3.5, 0, 3.5].forEach(x => g.add(block(2.6, 3.4, 0.2, 0x64748b, x, 1.2, 6.05)));

    zone("shipping", g, 16, [25, 0, 3]);
  }

  function buildOffice() {
    const T = world.T;
    const g = new T.Group();
    g.position.set(-22, 0, -19);

    const glass = { roughness: 0.15, metalness: 0.35 };
    g.add(block(9, 16, 7, 0x1e3a8a, 0, 0, 0, glass));
    for (let f = 0; f < 6; f++) {
      g.add(block(9.2, 0.35, 7.2, 0xe2e8f0, 0, 1.6 + f * 2.5, 0));
    }
    windows(g, 7.6, 6, 0, 0.8, 3.5, 0x93c5fd, 0.06, 2.5);
    g.add(block(10, 0.6, 8, 0x0f172a, 0, 16, 0));
    // Ring auf dem Dach: Liquidität (grün / orange / rot)
    const ring = mesh(new T.TorusGeometry(2.6, 0.45, 10, 32), mat(LVL_COLOR.unknown, { emissive: LVL_COLOR.unknown, emissiveIntensity: 0.6 }), 0, 19, 0, false);
    ring.rotation.x = Math.PI / 2;
    g.add(ring);
    world.dyn.financeRing = ring;
    // Budget-Balken am Gebäude
    g.add(block(0.4, 12, 1.2, 0xe2e8f0, 4.8, 1, 0));
    const budget = block(0.5, 1, 1, 0x3b5bfd, 4.85, 1, 0, { emissive: 0x3b5bfd, emissiveIntensity: 0.3 });
    g.add(budget);
    world.dyn.budgetBar = budget;

    zone("finance", g, 25, [-22, 0, -19]);
  }

  function buildCustomers() {
    const T = world.T;
    const g = new T.Group();
    g.position.set(72, 0, -8);

    // Café, Hotel, Schule, Laden
    g.add(block(7, 5, 6, 0xfef3c7, -8, 0, -6));
    g.add(roof(7, 2.5, 6, 0xbe185d, -8, 5, -6));
    g.add(block(7.4, 0.3, 2, 0xf472b6, -8, 3.4, -2.6));                     // Markise
    g.add(block(8, 14, 7, 0xe0e7ff, 6, 0, -7));                            // Hotel
    windows(g, 6.5, 5, 6, 1.5, -3.5, 0xfde68a, 0.06, 2.5);
    g.add(block(10, 5, 7, 0xfee2e2, -6, 0, 7));                            // Schule
    g.add(roof(10, 3, 7, 0x991b1b, -6, 5, 7));
    g.add(block(7, 4.5, 6, 0xdcfce7, 8, 0, 7));                            // Laden
    g.add(block(7.4, 0.6, 6.4, 0x15803d, 8, 4.5, 7));

    zone("customers", g, 20, [72, 0, -6]);
  }

  function buildAgent() {
    const T = world.T;
    const g = new T.Group();
    g.position.set(4, 0, 4);
    const core = mesh(new T.IcosahedronGeometry(1.8, 1), mat(0x3b5bfd, { emissive: 0x3b5bfd, emissiveIntensity: 0.55, roughness: 0.3, flatShading: true }), 0, 34, 0, false);
    const halo = mesh(new T.TorusGeometry(3, 0.18, 8, 40), mat(0x93c5fd, { emissive: 0x93c5fd, emissiveIntensity: 0.8 }), 0, 34, 0, false);
    halo.rotation.x = Math.PI / 2.4;
    const beam = mesh(new T.CylinderGeometry(0.08, 0.08, 32, 6), mat(0x93c5fd, { transparent: true, opacity: 0.35, emissive: 0x93c5fd }), 0, 17, 0, false);
    g.add(core, halo, beam);
    world.dyn.agent = { core, halo, beam };
    zone("agent", g, 39, [4, 6, 4]);
  }

  // Fahrzeuge: je offene Bestellung ein Lkw, je Liefertag ein Lieferwagen
  function buildTrucks() {
    const T = world.T;
    world.dyn.fleetIn = new T.Group();
    world.dyn.fleetOut = new T.Group();
    world.scene.add(world.dyn.fleetIn, world.dyn.fleetOut);
  }

  // Lieferwagen mit Ladeanzeige darüber (Anteil der Tageskapazität)
  function van(trip, front) {
    const T = world.T;
    const g = new T.Group();
    g.add(block(4.2, 2.6, 2.6, 0xf8fafc, -0.9, 0.7, 0));                   // Laderaum
    g.add(block(4.24, 0.45, 2.64, 0x16a34a, -0.9, 1.4, 0));                // Streifen
    g.add(block(1.8, 2, 2.4, 0x15803d, 2.1, 0.7, 0));                      // Kabine
    g.add(block(0.08, 0.9, 2, 0xbfdbfe, 3.02, 1.7, 0, { emissive: 0x93c5fd, emissiveIntensity: 0.3 }));
    [-2.2, 2.1].forEach(wx => [-1.25, 1.25].forEach(wz => {
      const wheel = mesh(new T.CylinderGeometry(0.55, 0.55, 0.35, 12), mat(0x0f172a), wx, 0.55, wz);
      wheel.rotation.x = Math.PI / 2;
      g.add(wheel);
    }));
    // Scheinwerfer: an beim nächsten Liefertag
    [-0.8, 0.8].forEach(wz => g.add(block(0.1, 0.35, 0.5, 0xfffbeb, 3.02, 0.9, wz,
      { emissive: 0xfde68a, emissiveIntensity: front ? 1 : 0.05 })));
    // Ladeanzeige
    const ratio = trip.utilisation == null ? 0 : Math.max(0, trip.utilisation);
    const color = LVL_COLOR[trip.status] || LVL_COLOR.unknown;
    g.add(block(4.4, 0.5, 0.5, 0xe2e8f0, -0.9, 4, 0));
    const fill = block(4.4 * Math.min(1, ratio) || 0.05, 0.56, 0.56, color, -0.9 - 2.2 + 2.2 * Math.min(1, ratio), 3.97, 0,
      { emissive: color, emissiveIntensity: 0.5 });
    g.add(fill);
    if (trip.status === "bad") fill.userData.blink = true;
    return g;
  }

  // Punkt auf einem Weg (Liste von [x, z]), t = 0 … 1, mit Fahrtrichtung
  function along(path, t) {
    const seg = [];
    let total = 0;
    for (let i = 1; i < path.length; i++) {
      const len = Math.hypot(path[i][0] - path[i - 1][0], path[i][1] - path[i - 1][1]);
      seg.push(len);
      total += len;
    }
    let rest = clamp(t, 0, 1) * total;
    for (let i = 0; i < seg.length; i++) {
      if (rest <= seg[i] || i === seg.length - 1) {
        const f = seg[i] ? Math.min(1, rest / seg[i]) : 0;
        const [x0, z0] = path[i], [x1, z1] = path[i + 1];
        return { x: x0 + (x1 - x0) * f, z: z0 + (z1 - z0) * f, angle: -Math.atan2(z1 - z0, x1 - x0), total };
      }
      rest -= seg[i];
    }
    return { x: path[0][0], z: path[0][1], angle: 0, total };
  }

  // auf der Straße von links bis zur Zufahrt des Geländes; angekommene Lkw stehen davor
  const ROUTE_IN = [[-100, 17.5], [-2, 17.5]];
  const MAX_TRUCKS = 8, MAX_VANS = 4;
  const VAN_BAYS = [15, 21.5, 28, 34.5];

  // Wie weit ist die Bestellung? Bestelldatum = losgefahren, Liefertermin = am Tor
  function progressOf(d) {
    const today = businessToday().getTime();
    const start = d.transaction_date ? new Date(d.transaction_date + "T00:00:00").getTime() : null;
    const end = d.schedule_date ? new Date(d.schedule_date + "T00:00:00").getTime() : null;
    if (!end) return 0.5;
    if (today >= end) return 1;
    if (!start || end <= start) return 0.6;
    return clamp((today - start) / (end - start), 0.05, 0.95);
  }

  function fleetPickables() {
    const fleets = [world.dyn.fleetIn, world.dyn.fleetOut];
    world.pickables = world.pickables.filter(o => !o.userData.fleet);
    fleets.forEach(f => f.traverse(o => {
      if (o.isMesh) {
        o.userData.fleet = true;
        world.pickables.push(o);
      }
    }));
  }

  function tagMeshes(group, info) {
    group.traverse(o => { if (o.isMesh) Object.assign(o.userData, info); });
  }

  function updateFleets() {
    const d = world.dyn;
    const T = world.T;
    d.fleetIn.clear();
    d.fleetOut.clear();
    world.vanTags = [];

    // Einkauf: ein Lkw je offene Bestellung, Abstand mindestens eine Lkw-Länge
    const deliveries = ((data && data.deliveries) || []).slice();
    const total = along(ROUTE_IN, 0).total;
    const gap = 9 / total;
    let ahead = 1 + gap;
    deliveries.map(o => ({ o, t: progressOf(o) }))
      .sort((a, b) => b.t - a.t)
      .slice(0, MAX_TRUCKS)
      .forEach(({ o, t }) => {
        const tt = Math.min(t, ahead - gap);
        ahead = tt;
        const late = dueLevel(o.schedule_date) === "bad";
        const g = truck(late ? 0xdc2626 : o.per_received > 0 ? 0x0ea5e9 : 0x64748b);
        const p = along(ROUTE_IN, Math.max(0, tt));
        g.position.set(p.x, 0, p.z);
        g.rotation.y = p.angle;
        g.scale.setScalar(0.85);
        tagMeshes(g, { zone: "suppliers", doc: { kind: "po", name: o.name },
          tip: `${o.name} · ${o.supplier}\nLiefertermin ${shortDate(o.schedule_date)}` +
            (late ? " · überfällig" : t >= 1 ? " · heute am Tor" : ` · ${Math.round(t * 100)} % der Strecke`) +
            (o.per_received > 0 ? `\n${num(o.per_received)} % schon erhalten` : "") });
        if (late) g.userData.blink = true;
        d.fleetIn.add(g);
      });

    // Versand: ein Lieferwagen je Liefertag (1 Fahrzeug, 1 Fahrt pro Tag)
    const trips = ((data && data.delivery_trips) || {}).trips || [];
    trips.slice(0, MAX_VANS).forEach((trip, i) => {
      const front = i === 0;
      const g = van(trip, front);
      g.position.set(VAN_BAYS[i], 0, front ? 10.5 : 8.5);
      g.rotation.y = -Math.PI / 2;                                // Front zur Straße
      g.scale.setScalar(1.3);
      const kg = trip.weight_kg == null ? "–" : num(trip.weight_kg);
      tagMeshes(g, { zone: "shipping", doc: { kind: "trip", date: trip.date },
        tip: `Lieferfahrt ${shortDate(trip.date)}: ${trip.orders.length} Auftr${trip.orders.length === 1 ? "ag" : "äge"}\n` +
          `${kg} / ${num(trip.capacity_kg)} kg` + (trip.status === "unknown" ? " · Gewicht fehlt" : "") });
      d.fleetOut.add(g);
      const due = dueLevel(trip.date);
      world.vanTags.push({ anchor: new T.Vector3(VAN_BAYS[i], 7.6, front ? 10.5 : 8.5), trip, due, more: 0 });
    });
    if (trips.length > MAX_VANS) world.vanTags[world.vanTags.length - 1].more = trips.length - MAX_VANS;

    fleetPickables();
    drawVanTags();
  }

  // kleine Schilder über den Lieferwagen: Tag und Auslastung
  function drawVanTags() {
    const box = $("#dtLabels");
    box.querySelectorAll(".dt-van").forEach(n => n.remove());
    (world.vanTags || []).forEach(v => {
      const t = v.trip;
      const kg = t.weight_kg == null ? "?" : num(t.weight_kg);
      const tag = el("button", {
        type: "button", class: `dt-van lvl-${t.status}` + (v.due ? " due-" + v.due : ""),
        title: `${t.orders.map(o => o.customer).join(", ")}`,
        onclick: () => select("shipping", { kind: "trip", date: t.date })
      }, el("strong", {}, v.due === "bad" ? `überfällig ${shortDate(t.date)}` : v.due ? "heute" : shortDate(t.date)),
        el("span", {}, `${kg} / ${num(t.capacity_kg)} kg`),
        v.more ? el("em", {}, `+${v.more} Tage`) : null);
      box.appendChild(tag);
      v.el = tag;
    });
  }

  // erst beim Hineinzoomen sichtbar; überlappende Schilder rücken nach oben
  function placeVanTags() {
    const stage = $("#dtStage");
    const w = stage.clientWidth, h = stage.clientHeight;
    const p = new world.T.Vector3();
    const placed = [];
    (world.vanTags || []).forEach(v => {
      if (!v.el) return;
      p.copy(v.anchor).project(world.camera);
      const visible = p.z < 1 && Math.abs(p.x) < 1.05 && Math.abs(p.y) < 1.05 && world.view.radius < 130;
      v.el.style.display = visible ? "" : "none";
      if (!visible) return;
      const x = (p.x + 1) / 2 * w, lw = v.el.offsetWidth || 90, lh = (v.el.offsetHeight || 32) + 4;
      let y = (1 - p.y) / 2 * h;
      for (const q of placed) {
        if (Math.abs(q.x - x) < (q.w + lw) / 2 && Math.abs(q.y - y) < lh) y = q.y - lh;
      }
      placed.push({ x, y, w: lw });
      v.el.style.transform = `translate(-50%, -100%) translate(${x}px, ${y}px)`;
    });
  }

  // ---------- Status je Zone (für Schilder und Markierungen) ----------

  function zoneInfo() {
    const f = finance();
    const p = production();
    const deliveries = (data && data.deliveries) || [];
    const sales = (data && data.sales) || [];
    const worst = worstMaterial();
    const a = agentInfo();
    const goals = (a.open_goals || []).length;
    const overdueIn = deliveries.some(d => dueLevel(d.schedule_date) === "bad");
    const dueOut = sales.filter(s => dueLevel(s.delivery_date)).length;
    const stockLvl = worst ? (STATUS[worst.status] || STATUS.unknown).lvl : "unknown";
    return {
      suppliers: { icon: "🚚", title: "Lieferanten", value: `${deliveries.length} Lieferung${deliveries.length === 1 ? "" : "en"} unterwegs`, lvl: overdueIn ? "warn" : "ok" },
      stock: { icon: "🏭", title: "Rohstofflager",
        value: worst && worst.status !== "ok" ? `${STATUS[worst.status].label}: ${worst.item_name}`
          : `${inTarget().ok} / ${inTarget().known} im Ziel`, lvl: stockLvl === "info" ? "unknown" : stockLvl },
      bakery: { icon: "🔥", title: "Backstube", value: p.orders.length ? `${p.orders.length} Aufträge · ${pct(p.ratio)}` : "keine Aufträge", lvl: "ok" },
      shipping: (() => {
        const next = (((data && data.delivery_trips) || {}).trips || [])[0];
        if (!next) return { icon: "📦", title: "Versand", value: `${sales.length} offen · ${dueOut} fällig`, lvl: "ok" };
        return { icon: "📦", title: "Versand · nächste Fahrt",
          value: `${shortDate(next.date)}: ${next.weight_kg == null ? "?" : num(next.weight_kg)} / ${num(next.capacity_kg)} kg`,
          lvl: next.status === "unknown" ? "unknown" : next.status };
      })(),
      finance: { icon: "🏦", title: "Büro · Finanzen", value: f ? `${euro(f.projected_liquidity)} verfügbar` : "keine Daten",
        lvl: f ? (f.liquidity_status === "ok" && f.budget_status === "bad" ? "warn" : f.liquidity_status) : "unknown" },
      customers: { icon: "🧑‍🍳", title: "Kunden", value: data && data.customers != null ? `${data.customers} aktiv` : "–", lvl: "ok" },
      agent: { icon: "🤖", title: "KI-Agent", value: a.stopped ? "Not-Aus aktiv" : goals ? `${goals} Zielabweichung${goals === 1 ? "" : "en"}` : "überwacht",
        lvl: a.stopped ? "bad" : goals ? "warn" : "ok" }
    };
  }

  // ---------- Daten -> Szene ----------

  function updateWorld() {
    if (!world.ready || !data) return;
    const T = world.T;
    const d = world.dyn;

    // Silos: die ersten beiden Artikel, Füllhöhe = Bestand / Skala
    materials().slice(0, 2).forEach((m, i) => {
      const silo = d.silos[i];
      if (!silo) return;
      const ratio = clamp((m.actual_qty || 0) / scaleOf(m), 0.03, 1);
      silo.target = ratio * silo.height;
      silo.fill.material.color.setHex(SILO_COLOR[m.status] || SILO_COLOR.unknown);
    });
    // Paletten: weitere Artikel
    d.pallets.forEach((load, i) => {
      const m = materials()[i + 2];
      load.visible = !!m;
      if (!m) return;
      const ratio = clamp((m.actual_qty || 0) / scaleOf(m), 0.1, 1);
      load.scale.y = ratio * 2.5;
      load.position.y = 0.4 + ratio * 1.25;
      load.material.color.setHex(SILO_COLOR[m.status] || SILO_COLOR.unknown);
    });

    // Produktion
    const p = production();
    d.prodTarget = clamp(p.ratio, 0.02, 1) * 9.6;
    d.ovenOn = p.orders.length > 0;

    updateFleets();

    // Finanzen
    const f = finance();
    const fl = f ? f.liquidity_status : "unknown";
    d.financeRing.material.color.setHex(LVL_COLOR[fl] || LVL_COLOR.unknown);
    d.financeRing.material.emissive.setHex(LVL_COLOR[fl] || LVL_COLOR.unknown);
    const b = f && f.monthly_budget ? clamp(f.committed_this_month / f.monthly_budget, 0.02, 1) : 0.02;
    d.budgetBar.scale.y = b * 12;
    d.budgetBar.position.y = 1 + b * 6;
    d.budgetBar.material.color.setHex(LVL_COLOR[f ? f.budget_status : "unknown"] === LVL_COLOR.ok ? 0x3b5bfd : (LVL_COLOR[f ? f.budget_status : "unknown"] || 0x94a3b8));

    // Agent
    const a = agentInfo();
    const agentColor = a.stopped ? 0xef4444 : (a.open_goals || []).length ? 0xf59e0b : 0x3b5bfd;
    d.agent.core.material.color.setHex(agentColor);
    d.agent.core.material.emissive.setHex(agentColor);
    d.agent.stopped = !!a.stopped;

    drawLabels();
  }

  // ---------- Schilder (HTML über der Szene) ----------

  function drawLabels() {
    const box = $("#dtLabels");
    const info = zoneInfo();
    Object.keys(world.zones).forEach(key => {
      let label = world.labels[key];
      if (!label) {
        label = el("button", { type: "button", class: "dt-pin", onclick: () => select(key) });
        box.appendChild(label);
        world.labels[key] = label;
      }
      const z = info[key];
      label.className = `dt-pin lvl-${z.lvl}` + (selected === key ? " is-selected" : "");
      label.replaceChildren(
        el("span", { class: "dt-pin-icon" }, z.icon),
        el("span", { class: "dt-pin-text" }, el("strong", {}, z.title), el("small", {}, z.value)),
        el("span", { class: "dt-pin-dot" }));
      label.title = `${z.title}: ${z.value} – klicken für Details`;
    });
  }

  // Schilder über den Gebäuden; überlappende Schilder rücken nach oben
  function placeLabels() {
    const T = world.T;
    const stage = $("#dtStage");
    const w = stage.clientWidth, h = stage.clientHeight;
    const v = new T.Vector3();
    const placed = [];
    Object.entries(world.zones).map(([key, z]) => {
      v.copy(z.anchor).project(world.camera);
      return { key, x: (v.x + 1) / 2 * w, y: (1 - v.y) / 2 * h, depth: v.z,
        visible: v.z < 1 && v.x > -1.1 && v.x < 1.1 && v.y > -1.1 && v.y < 1.2 };
    }).sort((a, b) => b.y - a.y).forEach(p => {
      const label = world.labels[p.key];
      if (!label) return;
      label.style.display = p.visible ? "" : "none";
      if (!p.visible) return;
      const lw = label.offsetWidth || 160, lh = (label.offsetHeight || 40) + 6;
      let y = p.y;
      for (let moved = true, n = 0; moved && n < 6; n++) {
        moved = false;
        for (const q of placed) {
          if (Math.abs(q.x - p.x) < (q.w + lw) / 2 && Math.abs(q.y - y) < lh) {
            y = q.y - lh;
            moved = true;
          }
        }
      }
      placed.push({ x: p.x, y, w: lw });
      label.style.transform = `translate(-50%, -100%) translate(${p.x}px, ${y}px)`;
      label.style.zIndex = String(1000 - Math.round(p.depth * 500));
    });
  }

  // ---------- Kamera und Steuerung ----------

  function applyCamera() {
    const { theta, phi, radius, target } = world.view;
    const c = world.camera;
    c.position.set(
      target[0] + radius * Math.sin(phi) * Math.sin(theta),
      target[1] + radius * Math.cos(phi),
      target[2] + radius * Math.sin(phi) * Math.cos(theta));
    c.lookAt(target[0], target[1], target[2]);
  }

  function flyTo(key) {
    const z = world.zones[key];
    if (!z) return;
    const t = z.focus.slice();
    t[1] = Math.max(t[1], 5);
    world.goal = { target: t, radius: key === "agent" ? 140 : key === "shipping" ? 82 : 110 };
  }

  function resetView() {
    world.goal = { target: HOME_VIEW.target.slice(), radius: HOME_VIEW.radius, theta: HOME_VIEW.theta, phi: HOME_VIEW.phi };
  }

  function bindControls(canvas) {
    let drag = null;
    const pointers = new Map();

    canvas.addEventListener("pointerdown", e => {
      canvas.setPointerCapture(e.pointerId);
      pointers.set(e.pointerId, [e.clientX, e.clientY]);
      drag = { x: e.clientX, y: e.clientY, moved: 0, pan: e.button === 2 || e.shiftKey, pinch: null };
      world.goal = null;
    });
    canvas.addEventListener("pointermove", e => {
      if (!drag) return pick(e);
      const last = pointers.get(e.pointerId);
      if (!last) return;
      pointers.set(e.pointerId, [e.clientX, e.clientY]);
      if (pointers.size === 2) {                                    // Zwei Finger: zoomen
        const [a, b] = [...pointers.values()];
        const dist = Math.hypot(a[0] - b[0], a[1] - b[1]);
        if (drag.pinch) world.view.radius = clamp(world.view.radius * drag.pinch / dist, 35, 240);
        drag.pinch = dist;
        drag.moved += 10;
        return;
      }
      const dx = e.clientX - last[0], dy = e.clientY - last[1];
      drag.moved += Math.abs(dx) + Math.abs(dy);
      const v = world.view;
      if (drag.pan) {
        const s = v.radius / 700;
        const cos = Math.cos(v.theta), sin = Math.sin(v.theta);
        v.target[0] = clamp(v.target[0] - (dx * cos + dy * sin) * s, -90, 90);
        v.target[2] = clamp(v.target[2] - (-dx * sin + dy * cos) * s, -50, 40);
      } else {
        v.theta -= dx * 0.006;
        v.phi = clamp(v.phi - dy * 0.005, 0.35, 1.38);
      }
    });
    const end = e => {
      pointers.delete(e.pointerId);
      if (drag && drag.moved < 6 && e.type === "pointerup") {
        const hit = pickHit(e);
        if (hit) select(hit.zone, hit.doc || null);
      }
      if (!pointers.size) drag = null;
    };
    canvas.addEventListener("pointerup", end);
    canvas.addEventListener("pointercancel", end);
    canvas.addEventListener("pointerleave", () => { setHover(null); $("#dtTip").hidden = true; });
    canvas.addEventListener("contextmenu", e => e.preventDefault());
    canvas.addEventListener("wheel", e => {
      e.preventDefault();
      world.goal = null;
      world.view.radius = clamp(world.view.radius * (1 + Math.sign(e.deltaY) * 0.1), 35, 240);
    }, { passive: false });
  }

  const raycaster = { obj: null, mouse: null };

  function pickAt(e) {
    const hit = pickHit(e);
    return hit ? hit.zone : null;
  }

  function pickHit(e) {
    const T = world.T;
    const rect = world.renderer.domElement.getBoundingClientRect();
    raycaster.obj = raycaster.obj || new T.Raycaster();
    raycaster.mouse = raycaster.mouse || new T.Vector2();
    raycaster.mouse.set(((e.clientX - rect.left) / rect.width) * 2 - 1, -((e.clientY - rect.top) / rect.height) * 2 + 1);
    raycaster.obj.setFromCamera(raycaster.mouse, world.camera);
    const hit = raycaster.obj.intersectObjects(world.pickables, false)[0];
    return hit ? hit.object.userData : null;
  }

  // Maus über Gebäude oder Fahrzeug: markieren, bei Fahrzeugen kurze Info
  function pick(e) {
    const hit = pickHit(e);
    setHover(hit ? hit.zone : null);
    const tip = $("#dtTip");
    if (hit && hit.tip) {
      const rect = $("#dtStage").getBoundingClientRect();
      tip.textContent = hit.tip;
      tip.hidden = false;
      tip.style.transform = `translate(${e.clientX - rect.left + 14}px, ${e.clientY - rect.top + 14}px)`;
    } else {
      tip.hidden = true;
    }
  }

  function setHover(key) {
    if (world.hover === key) return;
    const glow = (k, on) => {
      const z = world.zones[k];
      if (!z) return;
      z.group.traverse(o => {
        if (!o.isMesh || !o.material.emissive) return;
        if (o.userData.baseEmissive === undefined) {
          o.userData.baseEmissive = o.material.emissive.getHex();
          o.userData.baseIntensity = o.material.emissiveIntensity;
        }
        if (on) {
          o.material.emissive.setHex(0x3b5bfd);
          o.material.emissiveIntensity = Math.max(o.userData.baseIntensity, 0.18);
        } else {
          o.material.emissive.setHex(o.userData.baseEmissive);
          o.material.emissiveIntensity = o.userData.baseIntensity;
        }
      });
    };
    if (world.hover && world.hover !== selected) glow(world.hover, false);
    world.hover = key;
    if (key) glow(key, true);
    world.renderer.domElement.style.cursor = key ? "pointer" : "grab";
    // die ausgewählte Zone bleibt markiert
    if (selected && selected !== key) glow(selected, true);
  }

  function markSelected() {
    if (!world.ready) return;
    Object.keys(world.zones).forEach(k => {
      world.zones[k].group.traverse(o => {
        if (!o.isMesh || !o.material.emissive || o.userData.baseEmissive === undefined) return;
        if (k !== selected && k !== world.hover) {
          o.material.emissive.setHex(o.userData.baseEmissive);
          o.material.emissiveIntensity = o.userData.baseIntensity;
        }
      });
    });
    const cur = world.hover;
    world.hover = null;
    setHover(cur);
    const ring = world.dyn.selectRing;
    const z = world.zones[selected];
    if (ring && z) {
      ring.visible = selected !== "agent";
      ring.position.set(z.focus[0], 0.35, z.focus[2]);
    }
    drawLabels();
  }

  // ---------- Animation ----------

  function animate(now) {
    if (!root.isConnected) return dispose();
    requestAnimationFrame(animate);
    if (document.hidden) return;
    const dt = Math.min(0.05, (now - (world.last || now)) / 1000);
    world.last = now;
    world.time += dt;
    const t = world.time;
    const d = world.dyn;
    const v = world.view;

    // Kamerafahrt
    if (world.goal) {
      const g = world.goal, k = 1 - Math.pow(0.02, dt);
      [0, 1, 2].forEach(i => (v.target[i] += (g.target[i] - v.target[i]) * k));
      v.radius += (g.radius - v.radius) * k;
      if (g.theta !== undefined) v.theta += (g.theta - v.theta) * k;
      if (g.phi !== undefined) v.phi += (g.phi - v.phi) * k;
      if (Math.abs(g.radius - v.radius) < 0.2 && Math.abs(g.target[0] - v.target[0]) < 0.05) world.goal = null;
    } else if (world.auto) {
      v.theta += dt * 0.08;
    }
    applyCamera();

    // Mühle, Rauch, Ofen
    d.mill.rotation.z += dt * 0.9;
    d.smoke.forEach(p => {
      const ph = (t * 0.25 + p.userData.phase) % 1;
      p.position.set(4 + Math.sin(ph * 6 + p.userData.phase * 9) * 0.8, 16 + ph * 10, -2 - ph * 2);
      p.scale.setScalar(0.6 + ph * 1.8);
      p.material.opacity = d.ovenOn ? 0.55 * (1 - ph) : 0.15 * (1 - ph);
    });
    d.oven.forEach((m, i) => (m.emissiveIntensity = d.ovenOn ? 0.55 + 0.3 * Math.sin(t * 3 + i) : 0.08));

    // Silos und Produktion gleiten zum Zielwert
    d.silos.forEach(s => {
      if (s.target === undefined) return;
      const cur = s.fill.scale.y;
      const next = cur + (s.target - cur) * Math.min(1, dt * 2);
      s.fill.scale.y = Math.max(0.05, next);
      s.fill.position.y = 0.4 + s.fill.scale.y / 2;
    });
    if (d.prodTarget !== undefined) {
      const cur = d.prodBar.scale.y;
      d.prodBar.scale.y = Math.max(0.05, cur + (d.prodTarget - cur) * Math.min(1, dt * 2));
      d.prodBar.position.y = d.prodBar.scale.y / 2;
    }

    // Finanzring dreht sich, Agent schwebt
    d.financeRing.rotation.z += dt * 0.6;
    const bob = Math.sin(t * 1.6) * 0.8;
    d.agent.core.position.y = 34 + bob;
    d.agent.core.rotation.y += dt * 0.8;
    d.agent.halo.position.y = 34 + bob;
    d.agent.halo.rotation.z += dt * (d.agent.stopped ? 0.1 : 1.2);
    d.agent.core.material.emissiveIntensity = d.agent.stopped ? 0.35 : 0.45 + 0.25 * Math.sin(t * 2.5);

    // Überfällige Lkw und überbuchte Lieferfahrten blinken
    const on = Math.sin(t * 6) > 0;
    d.fleetIn.children.forEach(g => { if (g.userData.blink) g.children[0].material.emissive.setHex(on ? 0x7f1d1d : 0x000000); });
    d.fleetOut.traverse(o => { if (o.userData.blink) o.material.emissiveIntensity = on ? 0.9 : 0.15; });

    // Auswahlring pulsiert
    if (d.selectRing && d.selectRing.visible) {
      const s = 1 + 0.06 * Math.sin(t * 3);
      d.selectRing.scale.set(s, s, s);
    }

    world.renderer.render(world.scene, world.camera);
    placeLabels();
    placeVanTags();
  }

  function resize() {
    const stage = $("#dtStage");
    const w = stage.clientWidth, h = stage.clientHeight;
    if (!w || !h || !world.renderer) return;
    world.renderer.setSize(w, h, false);
    world.camera.aspect = w / h;
    world.camera.updateProjectionMatrix();
  }

  function dispose() {
    if (!world.renderer) return;
    world.renderer.dispose();
    world.renderer.forceContextLoss && world.renderer.forceContextLoss();
    world.renderer = null;
  }

  async function initWorld() {
    const stage = $("#dtStage");
    try {
      world.T = await loadThree();
    } catch (error) {
      world.failed = true;
      stage.classList.add("no-3d");
      $("#dtFallback").hidden = false;
      return;
    }
    const T = world.T;
    const renderer = new T.WebGLRenderer({ antialias: true, alpha: true });
    renderer.setPixelRatio(Math.min(window.devicePixelRatio || 1, 2));
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = T.PCFSoftShadowMap;
    renderer.outputEncoding = T.sRGBEncoding;
    renderer.domElement.className = "dt-canvas";
    stage.prepend(renderer.domElement);

    const scene = new T.Scene();
    scene.fog = new T.Fog(0xdbe7f5, 170, 330);
    const camera = new T.PerspectiveCamera(36, 16 / 9, 1, 800);

    scene.add(new T.HemisphereLight(0xffffff, 0x9fb59a, 0.75));
    const sun = new T.DirectionalLight(0xfff4e0, 0.9);
    sun.position.set(-60, 110, 70);
    sun.castShadow = true;
    sun.shadow.mapSize.set(2048, 2048);
    Object.assign(sun.shadow.camera, { left: -120, right: 120, top: 90, bottom: -90, near: 10, far: 320 });
    sun.shadow.bias = -0.0005;
    scene.add(sun);

    Object.assign(world, { renderer, scene, camera });
    buildWorld();

    const ring = mesh(new T.RingGeometry(13, 14.2, 48), mat(0x3b5bfd, { emissive: 0x3b5bfd, emissiveIntensity: 0.6, transparent: true, opacity: 0.85 }), 0, 0.35, 0, false);
    ring.rotation.x = -Math.PI / 2;
    ring.visible = false;
    scene.add(ring);
    world.dyn.selectRing = ring;

    world.ready = true;
    bindControls(renderer.domElement);
    renderer.domElement.style.cursor = "grab";
    new ResizeObserver(resize).observe(stage);
    resize();
    updateWorld();
    markSelected();
    requestAnimationFrame(animate);
  }


  // ---------- Kennzahlen-Fähnchen ----------

  function worstMaterial() {
    const order = { order: 0, review: 1, over: 2, unknown: 3, ok: 4 };
    return [...materials()].sort((a, b) => (order[a.status] ?? 5) - (order[b.status] ?? 5)
      || (a.coverage_days ?? 99) - (b.coverage_days ?? 99))[0];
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
        el("p", { class: "dt-muted" }, "Jeder Lkw im Modell ist eine dieser Bestellungen. Er steht so weit auf der Strecke, wie die Zeit zwischen Bestelldatum und Liefertermin vergangen ist."),
        list.length ? el("ul", { class: "dt-rows" }, list.map(d => el("li", { class: focusDoc && focusDoc.kind === "po" && focusDoc.name === d.name ? "is-focus" : null },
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
      const info = (data && data.delivery_trips) || null;
      const trips = (info && info.trips) || [];
      if (!info) {
        const list = (data && data.sales) || [];
        return [
          el("h3", {}, "📦 Versand · offene Kundenaufträge"),
          el("p", { class: "dt-muted" }, "Lieferfahrten nicht lesbar – hier nur die Aufträge."),
          list.length ? el("ul", { class: "dt-rows" }, list.map(s => el("li", {},
            el("span", {}, el("strong", {}, s.customer), el("br"), docLink("Sales Order", s.name)),
            el("span", { class: "dt-chip" }, shortDate(s.delivery_date))))) : el("p", { class: "dt-muted" }, "Keine offenen Kundenaufträge.")
        ];
      }
      return [
        el("h3", {}, "📦 Versand · Lieferfahrten"),
        el("p", { class: "dt-muted" }, `${info.vehicles || 1} Fahrzeug, ${info.trips_per_vehicle_per_day || 1} Fahrt pro Tag, ` +
          `höchstens ${num(info.capacity_kg)} kg. Gleiche Rechnung wie die harte Regel: Restmenge × Gewicht je Artikel, je Liefertag.`),
        trips.length ? trips.map(t => {
          const due = dueLevel(t.date);
          const lvl = t.status === "unknown" ? "warn" : t.status;
          const focus = focusDoc && focusDoc.kind === "trip" && focusDoc.date === t.date;
          return el("div", { class: "dt-trip" + (focus ? " is-focus" : "") },
            el("div", { class: "dt-status" },
              el("strong", {}, `🚐 ${t.date ? new Date(t.date + "T00:00:00").toLocaleDateString("de-DE", { weekday: "short", day: "2-digit", month: "2-digit" }) : "ohne Datum"}`),
              el("span", { class: "dt-chip " + (due === "bad" ? "bad" : due ? "warn" : "info") }, due === "bad" ? "überfällig" : due ? "heute" : `${t.orders.length} Auftr${t.orders.length === 1 ? "ag" : "äge"}`)),
            meter("Ladung", t.weight_kg || 0, Math.max(t.capacity_kg || 1, t.weight_kg || 0),
              `${t.weight_kg == null ? "?" : num(t.weight_kg)} / ${num(t.capacity_kg)} kg`, lvl,
              [{ value: t.capacity_kg, cls: "limit", title: "Kapazität" }]),
            el("div", { class: "dt-muted" }, t.status === "bad" ? `⚠ ${num(-t.free_kg)} kg zu viel – die Governance blockiert weitere Aufträge für diesen Tag`
              : t.status === "unknown" ? "⚠ Gewicht fehlt bei einem Artikel (Item → Gewicht pro Einheit)" : `noch ${num(t.free_kg)} kg frei`),
            el("ul", { class: "dt-rows" }, t.orders.map(o => el("li", {},
              el("span", {}, el("strong", {}, o.customer), el("br"), docLink("Sales Order", o.name)),
              el("span", { class: "dt-chip info" }, o.weight_kg == null ? "kg fehlt" : `${num(o.weight_kg, 1)} kg`)))));
        }) : el("p", { class: "dt-muted" }, "Keine offenen Lieferungen.")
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
    root.querySelectorAll("[data-zone]").forEach(z => z.classList.toggle("selected", z.dataset.zone === selected));
    markSelected();
  }

  // Klick auf Gebäude, Schild, Fahrzeug oder Kennzahl: Panel zeigen und hinfliegen
  function select(zone, doc = null) {
    selected = zone;
    focusDoc = doc;
    drawPanel();
    if (world.ready) flyTo(zone);
    const focused = $("#dtPanel .is-focus");
    if (focused) focused.scrollIntoView({ block: "nearest", behavior: "smooth" });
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


  // Kopf: Zustand des Agenten
  function drawAgent() {
    const a = agentInfo();
    const goals = (a.open_goals || []).length;
    $("#dtAgentText").textContent = a.stopped ? "Not-Aus aktiv – keine autonomen Aktionen"
      : goals ? `arbeitet an ${goals} Zielabweichung${goals === 1 ? "" : "en"}` : "Zielzustand erfüllt, überwacht weiter";
    $("#dtAgent").classList.toggle("stopped", !!a.stopped);
    $("#dtAgent").classList.toggle("goals", !a.stopped && goals > 0);
  }

  function render() {
    drawAgent(); drawKpis(); drawPanel(); drawFeed(); drawErrors();
    updateWorld();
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
      deliveries: [
        { name: "PUR-ORD-2026-00131", supplier: "Emscher Dairy eG", transaction_date: day(-3), schedule_date: day(1), grand_total: 240, per_received: 0 },
        { name: "PUR-ORD-2026-00134", supplier: "Mühle Schmidt", transaction_date: day(-1), schedule_date: day(4), grand_total: 980, per_received: 0 },
        { name: "PUR-ORD-2026-00129", supplier: "Ruhr Großhandel", transaction_date: day(-6), schedule_date: day(-1), grand_total: 410, per_received: 0 },
        { name: "PUR-ORD-2026-00136", supplier: "Mühle Schmidt", transaction_date: day(0), schedule_date: day(5), grand_total: 620, per_received: 0 }
      ],
      delivery_trips: { capacity_kg: 800, vehicles: 1, trips_per_vehicle_per_day: 1, trips: [
        { date: day(0), weight_kg: 312.5, capacity_kg: 800, free_kg: 487.5, utilisation: 0.39, status: "ok", missing: [],
          orders: [{ name: "SAL-ORD-2026-00041", customer: "Grugapark Bistro", weight_kg: 112.5 }, { name: "SAL-ORD-2026-00044", customer: "Zechenblick Restaurant", weight_kg: 200 }] },
        { date: day(1), weight_kg: 690, capacity_kg: 800, free_kg: 110, utilisation: 0.86, status: "warn", missing: [],
          orders: [{ name: "SAL-ORD-2026-00042", customer: "Lake Baldeney Hotel", weight_kg: 540 }, { name: "SAL-ORD-2026-00045", customer: "Sunshine Daycare", weight_kg: 150 }] },
        { date: day(2), weight_kg: 860, capacity_kg: 800, free_kg: -60, utilisation: 1.075, status: "bad", missing: [],
          orders: [{ name: "SAL-ORD-2026-00043", customer: "Sunshine Daycare", weight_kg: 860 }] }
      ] },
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

  // Ohne 3D (Bibliothek nicht ladbar): Bereiche als Knöpfe
  root.querySelectorAll("#dtFallback [data-zone]").forEach(z => z.addEventListener("click", () => select(z.dataset.zone)));
  $("#dtReset").addEventListener("click", () => world.ready && resetView());
  $("#dtAuto").addEventListener("click", () => {
    world.auto = !world.auto;
    $("#dtAuto").classList.toggle("is-active", world.auto);
  });
  $("#dtAgent").addEventListener("click", () => select("agent"));
  $("#dtAgent").addEventListener("keydown", (e) => { if (e.key === "Enter" || e.key === " ") { e.preventDefault(); select("agent"); } });
  $("#dtRefresh").addEventListener("click", () => load(true));
  document.addEventListener("visibilitychange", () => { if (!document.hidden && document.body.contains(root)) load(); });

  drawPanel();
  initWorld();
  load().then(schedule);
})();