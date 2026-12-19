(function () {
  "use strict";

  // Funktioniert als normales Script und als Frappe "Custom HTML Block" (root_element)
  const root =
    (typeof root_element !== "undefined" && root_element && root_element.querySelector
      ? root_element.querySelector("#lager-ui")
      : null) || document.getElementById("lager-ui");

  if (!root || root.dataset.initialized) return;
  root.dataset.initialized = "true";

  // =====================================================
  // KONFIGURATION
  // =====================================================

  const CONFIG = {
    API_BASE_URL: "http://127.0.0.1:8000",
    ERP_LINKS: true,          // Belegnummern als Link nach ERPNext
    REFRESH_MS: 20000         // nur solange der Tab sichtbar ist
  };

  const $ = (sel) => root.querySelector(sel);
  const state = { dir: "in", orders: { in: [], out: [] }, busy: false };

  const TEXT = {
    in: { party: "Lieferant", date: "erwartet", done: "erhalten", now: "jetzt erhalten",
          button: "Wareneingang freigeben", doctype: "Purchase Order", empty: "Gerade wartet keine Bestellung auf Ware." },
    out: { party: "Kunde", date: "Liefertermin", done: "geliefert", now: "jetzt versendet",
           button: "Warenausgang freigeben", doctype: "Sales Order", empty: "Gerade wartet kein Kundenauftrag auf den Versand." }
  };

  // =====================================================
  // HILFSFUNKTIONEN
  // =====================================================

  async function api(endpoint, options = {}) {
    const response = await fetch(CONFIG.API_BASE_URL + endpoint, {
      ...options, headers: { "Content-Type": "application/json", ...(options.headers || {}) }
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      let detail = error.detail;
      if (Array.isArray(detail)) detail = detail.map(d => d.msg).join(", ");
      throw new Error(detail || `HTTP-Fehler ${response.status}`);
    }
    return response.json();
  }

  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") node.className = v;
      else if (k.startsWith("on")) node.addEventListener(k.slice(2), v);
      else node.setAttribute(k, v === true ? "" : v);
    }
    for (const c of children.flat()) {
      if (c === null || c === undefined || c === false) continue;
      node.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return node;
  }

  const num = (v) => (Number(v) || 0).toLocaleString("de-DE", { maximumFractionDigits: 3 });

  function dateDe(v) {
    if (!v) return "–";
    const d = new Date(String(v).length <= 10 ? v + "T00:00:00" : v);
    return isNaN(d) ? v : d.toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit", year: "numeric" });
  }

  function docLink(doctype, name) {
    if (!CONFIG.ERP_LINKS) return name;
    return el("a", { href: `/app/${doctype.toLowerCase().replace(/ /g, "-")}/${encodeURIComponent(name)}`,
      target: "_blank", rel: "noopener" }, name);
  }

  let toastTimer;
  function toast(text, kind = "ok") {
    const box = $("#lgToast");
    box.textContent = text;
    box.className = "lg-toast" + (kind === "ok" ? "" : " " + kind);
    box.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { box.hidden = true; }, kind === "error" ? 9000 : 6000);
  }

  // =====================================================
  // LADEN UND ANZEIGEN
  // =====================================================

  let loading = false;
  async function load(quiet = false) {
    if (quiet && loading) return;               // Abruf läuft noch: nicht stapeln
    loading = true;
    if (!quiet) $("#lgList").replaceChildren(el("div", { class: "lg-empty" }, "Lädt …"));
    try {
      const [inbound, outbound] = await Promise.all([api("/warehouse/inbound"), api("/warehouse/outbound")]);
      state.orders = { in: inbound, out: outbound };
      $("#lgCountIn").textContent = inbound.length;
      $("#lgCountOut").textContent = outbound.length;
      render();
    } catch (error) {
      $("#lgList").replaceChildren(el("div", { class: "lg-empty" }, `Konnte nicht laden: ${error.message}`));
    } finally {
      loading = false;
    }
  }

  function render() {
    const orders = state.orders[state.dir];
    $("#lgList").replaceChildren(...(orders.length ? orders.map(card) : [el("div", { class: "lg-empty" }, TEXT[state.dir].empty)]));
  }

  function card(order) {
    const t = TEXT[state.dir];
    const report = order.last_report;
    const pending = report && report.status === "pending";
    // Eine gerade gemeldete Bewegung, die ERPNext noch nicht zeigt: nicht doppelt melden
    const justSent = report && (Date.now() - new Date(report.created_at).getTime()) < 2 * 60 * 1000;

    const inputs = [];
    const rows = order.items.map(item => {
      const open = Math.max(0, item.qty - item.done);
      const input = el("input", { type: "number", min: "0", max: String(open), step: "any", value: String(open),
        "aria-label": `${t.now} ${item.item_name || item.item_code}`, disabled: open <= 0 });
      input.dataset.item = item.item_code;
      inputs.push(input);
      return el("tr", {},
        el("td", {}, el("div", {}, item.item_name || item.item_code), el("div", { class: "lg-sub" }, item.item_code)),
        el("td", { class: "num" }, `${num(item.qty)} ${item.uom || ""}`),
        el("td", { class: "num" }, num(item.done)),
        el("td", { class: "num" }, open > 0 ? input : "✓"));
    });

    const note = el("input", { type: "text", maxlength: "300", placeholder: "Notiz (optional), z. B. Palette beschädigt" });
    const button = el("button", { type: "button", class: "lg-btn",
      disabled: !order.process_id || state.busy || pending || justSent,
      title: pending || justSent ? "Gerade gemeldet – der Agent bucht. Danach kann der Rest gemeldet werden." : null }, t.button);
    button.addEventListener("click", () => send(order, inputs, note, button));

    let status = null;
    if (!order.process_id) status = el("span", { class: "lg-chip red", title: "Nicht vom Agenten angelegt – direkt in ERPNext buchen" }, "ohne Agent");
    else if (pending) status = el("span", { class: "lg-chip orange" }, "Meldung wartet auf Zustellung");
    else if (justSent) status = el("span", { class: "lg-chip green" }, "gemeldet – Agent bucht");

    return el("article", { class: "lg-card" },
      el("div", { class: "lg-card-head" },
        el("div", {}, el("strong", {}, docLink(t.doctype, order.name)), " · ", order.party || "–",
          el("div", { class: "lg-sub" }, `${t.date} ${dateDe(order.date)} · ${order.percent} % ${t.done}`)),
        status),
      el("table", {},
        el("thead", {}, el("tr", {}, el("th", {}, "Artikel"), el("th", { class: "num" }, "bestellt"),
          el("th", { class: "num" }, t.done), el("th", { class: "num" }, t.now))),
        el("tbody", {}, rows)),
      el("div", { class: "lg-card-foot" }, note, button));
  }

  // =====================================================
  // FREIGEBEN
  // =====================================================

  async function send(order, inputs, note, button) {
    const items = inputs.filter(i => !i.disabled).map(i => ({
      item_code: i.dataset.item, qty: Number(String(i.value).replace(",", ".")) || 0 }));
    if (!items.some(i => i.qty > 0)) { toast("Bitte mindestens eine Menge > 0 eintragen.", "error"); return; }

    state.busy = true;
    button.disabled = true;
    button.textContent = "Wird gesendet …";
    try {
      const result = await api("/warehouse/report", { method: "POST", body: JSON.stringify({
        direction: state.dir, document: order.name, items, note: note.value.trim() }) });
      toast(`${order.name}: ${result.complete ? "vollständig" : "Teilmenge"} gemeldet. ${result.message}`,
        result.delivery === "delivered" ? "ok" : "info");
      state.busy = false;
      await load(true);
    } catch (error) {
      toast(error.message, "error");
      button.disabled = false;
      button.textContent = TEXT[state.dir].button;
    } finally {
      state.busy = false;
    }
  }

  // =====================================================
  // START
  // =====================================================

  root.querySelectorAll(".lg-tabs button").forEach(b => b.addEventListener("click", () => {
    state.dir = b.dataset.dir;
    root.querySelectorAll(".lg-tabs button").forEach(x => {
      x.classList.toggle("active", x === b);
      x.setAttribute("aria-selected", x === b ? "true" : "false");
    });
    render();
  }));
  $("#lgRefresh").addEventListener("click", () => load());

  load();
  setInterval(() => {
    // nicht neu laden, während jemand Mengen eintippt
    if (document.hidden || state.busy || root.contains(document.activeElement) && document.activeElement.tagName === "INPUT") return;
    load(true);
  }, CONFIG.REFRESH_MS);
})();
