(function () {
  "use strict";

  // Funktioniert als normales Script und als Frappe "Custom HTML Block" (root_element)
  const root =
    (typeof root_element !== "undefined" && root_element && root_element.querySelector
      ? root_element.querySelector("#bestellportal")
      : null) || document.getElementById("bestellportal");

  if (!root || root.dataset.initialized) return;
  root.dataset.initialized = "true";

  // =====================================================
  // KONFIGURATION
  // =====================================================

  const CONFIG = {
    API_BASE_URL: "http://127.0.0.1:8000",
    ERP_LINKS: true,              // Belegnummern als Links in ERPNext (/app/<doctype>/<name>)
    REFRESH_MS: 20000,            // Listen automatisch aktualisieren (nur sichtbarer Tab)
    MAX_PDF_MB: 5
  };

  const $ = (sel) => root.querySelector(sel);
  const state = {
    view: "supplier",
    supplier: "",
    customer: "",
    catalog: [],
    qty: {},                     // item_code -> Menge im Formular
    editing: null,               // Portal-Bestellung, die gerade geändert wird
    confirmCancel: null,         // id, bei der "Wirklich stornieren?" offen ist
    uploadFor: null,             // Bestellung, für die eine PDF gewählt wird
    reviewing: false,            // Schritt 2: Bestellung prüfen, dann verbindlich abschicken
    payFor: null,                // Portal-Bestellung, deren Rechnung bezahlt wird
    reportFor: null,             // Bestellung, zu der der Lieferant etwas meldet
    busy: false
  };

  // =====================================================
  // API
  // =====================================================

  async function api(endpoint, options = {}) {
    const response = await fetch(CONFIG.API_BASE_URL + endpoint, {
      ...options,
      headers: { "Content-Type": "application/json", ...(options.headers || {}) }
    });
    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      let detail = error.detail;
      if (Array.isArray(detail)) detail = detail.map(d => d.msg || JSON.stringify(d)).join(", ");
      throw new Error(detail || `HTTP-Fehler ${response.status}`);
    }
    const text = await response.text();
    return text ? JSON.parse(text) : null;
  }

  const post = (endpoint, body) => api(endpoint, { method: "POST", body: JSON.stringify(body) });

  // =====================================================
  // HILFSFUNKTIONEN
  // =====================================================

  function el(tag, attrs = {}, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value === null || value === undefined || value === false) continue;
      if (key === "class") node.className = value;
      else if (key.startsWith("on")) node.addEventListener(key.slice(2), value);
      else node.setAttribute(key, value === true ? "" : value);
    }
    for (const child of children.flat()) {
      if (child === null || child === undefined || child === false) continue;
      node.append(child instanceof Node ? child : document.createTextNode(String(child)));
    }
    return node;
  }

  const euro = (value) =>
    (Number(value) || 0).toLocaleString("de-DE", { style: "currency", currency: "EUR" });

  const num = (value) => (Number(value) || 0).toLocaleString("de-DE", { maximumFractionDigits: 3 });

  function dateDe(value) {
    if (!value) return "–";
    const d = new Date(String(value).length <= 10 ? value + "T00:00:00" : value);
    return isNaN(d) ? value : d.toLocaleDateString("de-DE", { day: "2-digit", month: "2-digit", year: "numeric" });
  }

  function isoDate(d) {
    return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
  }

  function docLink(doctype, name) {
    if (!name) return "–";
    if (!CONFIG.ERP_LINKS) return name;
    const slug = doctype.toLowerCase().replace(/ /g, "-");
    return el("a", { href: `/app/${slug}/${encodeURIComponent(name)}`, target: "_blank", rel: "noopener" }, name);
  }

  let toastTimer = null;
  function toast(text, kind = "ok") {
    const box = $("#bpToast");
    box.textContent = text;
    box.className = "bp-toast" + (kind === "ok" ? "" : " " + kind);
    box.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { box.hidden = true; }, kind === "error" ? 9000 : 6000);
  }

  function empty(text) { return el("div", { class: "bp-empty" }, text); }
  function loading() { return el("div", { class: "bp-empty" }, el("span", { class: "bp-spin" }), " Lädt …"); }

  async function fillSelect(select, endpoint, saved) {
    try {
      const names = await api(endpoint);
      select.replaceChildren(el("option", { value: "" }, "– bitte wählen –"),
        ...names.map(n => el("option", { value: n }, n)));
      if (saved && names.includes(saved)) select.value = saved;
    } catch (error) {
      select.replaceChildren(el("option", { value: "" }, "Backend nicht erreichbar"));
      toast(`Konnte die Liste nicht laden: ${error.message}`, "error");
    }
  }

  function remember(key, value) {
    try { localStorage.setItem("bestellportal." + key, value); } catch (e) { /* egal */ }
  }

  function recall(key) {
    try { return localStorage.getItem("bestellportal." + key) || ""; } catch (e) { return ""; }
  }

  // =====================================================
  // ANSICHT WECHSELN
  // =====================================================

  function showView(view) {
    state.view = view;
    root.querySelectorAll(".bp-switch button").forEach(b => {
      const active = b.dataset.view === view;
      b.classList.toggle("active", active);
      b.setAttribute("aria-selected", active ? "true" : "false");
    });
    $("#bpSupplier").hidden = view !== "supplier";
    $("#bpCustomer").hidden = view !== "customer";
    remember("view", view);
    refresh();
  }

  function refresh() {
    if (state.view === "supplier") loadPurchaseOrders();
    else loadCustomerOrders();
  }

  // =====================================================
  // LIEFERANT
  // =====================================================

  const INVOICE_STATE = {
    delivered: ["Rechnung an Agent übergeben", "green"],
    matched: ["Rechnung übermittelt, Agent beschäftigt", "blue"],
    parked: ["Rechnung wartet auf Wareneingang", "orange"],
    unmatched: ["Rechnung ohne Agenten-Prozess", "red"],
    rejected_sender: ["Rechnung abgelehnt", "red"],
    invalid: ["Rechnung nicht lesbar", "red"]
  };

  let poLoading = false;
  async function loadPurchaseOrders(quiet = false) {
    const box = $("#bpPurchaseOrders");
    if (!state.supplier) { box.replaceChildren(empty("Bitte oben einen Lieferanten wählen.")); return; }
    if (quiet && poLoading) return;            // Abruf läuft noch: nicht stapeln
    poLoading = true;
    if (!quiet) box.replaceChildren(loading());
    try {
      const orders = await api(`/portal/supplier/orders?supplier=${encodeURIComponent(state.supplier)}`);
      box.replaceChildren(...(orders.length ? orders.map(purchaseOrderCard)
        : [empty("Keine offenen Bestellungen der Bäckerei bei diesem Lieferanten.")]));
    } catch (error) {
      box.replaceChildren(empty(`Bestellungen konnten nicht geladen werden: ${error.message}`));
    } finally {
      poLoading = false;
    }
  }

  function purchaseOrderCard(order) {
    const received = Math.round(Number(order.per_received) || 0);
    const billed = Math.round(Number(order.per_billed) || 0);
    const invoice = order.invoice;
    const [invoiceText, invoiceColor] = invoice ? (INVOICE_STATE[invoice.status] || [invoice.status, ""]) : [];
    const invoiceDone = invoice && ["delivered", "matched", "parked"].includes(invoice.status);

    const rows = (order.items || []).map(i => el("tr", {},
      el("td", {}, el("div", {}, i.item_name || i.item_code), el("div", { class: "bp-sub" }, i.item_code)),
      el("td", { class: "num" }, `${num(i.qty)} ${i.uom || ""}`),
      el("td", { class: "num" }, num(i.received_qty)),
      el("td", { class: "num" }, euro(i.rate))
    ));

    const demoButton = el("button", { type: "button", class: "bp-btn primary small" }, "⚡ Rechnung hochladen (Demo)");
    demoButton.addEventListener("click", () => sendDemoInvoice(order, demoButton));
    const pdfButton = el("button", { type: "button", class: "bp-btn ghost small" }, "📄 PDF hochladen");
    pdfButton.addEventListener("click", () => {
      state.uploadFor = order;
      $("#bpPdfInput").value = "";
      $("#bpPdfInput").click();
    });

    return el("article", { class: "bp-card" },
      el("div", { class: "bp-card-head" },
        el("div", {},
          el("strong", {}, docLink("Purchase Order", order.name)),
          el("div", { class: "bp-sub" }, `bestellt ${dateDe(order.transaction_date)} · Lieferung bis ${dateDe(order.schedule_date)}`)),
        el("strong", {}, euro(order.grand_total))),
      el("div", { class: "bp-chips" },
        el("span", { class: "bp-chip " + (received >= 100 ? "green" : received > 0 ? "orange" : "") },
          `Ware erhalten ${received} %`),
        el("span", { class: "bp-chip " + (billed >= 100 ? "green" : "") }, `berechnet ${billed} %`),
        invoice ? el("span", { class: "bp-chip " + invoiceColor }, invoiceText) : null,
        order.process_id ? null : el("span", { class: "bp-chip red", title: "Diese Bestellung hat kein Agent angelegt" }, "ohne Agent")),
      el("table", {},
        el("thead", {}, el("tr", {}, el("th", {}, "Artikel"), el("th", { class: "num" }, "Menge"),
          el("th", { class: "num" }, "erhalten"), el("th", { class: "num" }, "Preis"))),
        el("tbody", {}, rows)),
      invoice && invoice.bill_no
        ? el("div", { class: "bp-invoice-note" }, `Letzte Rechnung: ${invoice.bill_no} über ${euro(invoice.total)}`
          + (invoice.error ? ` – ${invoice.error}` : ""))
        : null,
      reportList(order.reports || []),
      el("div", { class: "bp-card-foot" },
        order.process_id && received < 100
          ? el("button", { type: "button", class: "bp-btn ghost small", onclick: () => openReport(order) },
            "⚠️ Lieferung / Problem melden") : null,
        invoiceDone ? null : pdfButton, invoiceDone ? null : demoButton,
        invoiceDone ? el("span", { class: "bp-invoice-note" }, "Rechnung liegt vor.") : null)
    );
  }

  // =====================================================
  // LIEFERANT: LIEFERUNG / PROBLEM MELDEN
  // =====================================================

  const REPORT_KIND = { partial: "📦 Teillieferung", delay: "⏳ Lieferverzug", other: "⚠️ Problem" };

  function reportList(reports) {
    if (!reports.length) return null;
    return el("div", { class: "bp-reports" }, reports.map(r => {
      let detail = "";
      if (r.kind === "partial") detail = (r.payload.items || []).map(i => `${i.item_code}: ${num(i.deliverable)} statt ${num(i.ordered)}`).join(", ");
      if (r.kind === "delay") detail = `neu ${dateDe(r.payload.new_date)}`;
      if (!detail && r.payload.text) detail = r.payload.text;
      return el("div", {}, `${REPORT_KIND[r.kind] || r.kind} gemeldet am ${dateDe(r.created_at)}`,
        detail ? ` – ${detail}` : "", " ",
        el("span", { class: "bp-chip " + (r.status === "delivered" ? "green" : "orange") },
          r.status === "delivered" ? "beim Agenten" : "wartet auf Zustellung"));
    }));
  }

  function reportKind() {
    const checked = root.querySelector('input[name="bpKind"]:checked');
    return checked ? checked.value : "partial";
  }

  function showReportKind() {
    const kind = reportKind();
    $("#bpReportPartial").hidden = kind !== "partial";
    $("#bpReportDelay").hidden = kind !== "delay";
    $("#bpReportTextLabel").textContent = kind === "other"
      ? "Beschreibung des Problems" : "Nachricht an die Bäckerei (optional)";
  }

  function openReport(order) {
    state.reportFor = order;
    $("#bpReportOrder").textContent = `Bestellung ${order.name} · Lieferung bis ${dateDe(order.schedule_date)}`;
    $("#bpReportItems").replaceChildren(...(order.items || []).map(i => el("tr", {},
      el("td", {}, el("div", {}, i.item_name || i.item_code), el("div", { class: "bp-sub" }, i.item_code)),
      el("td", { class: "num" }, `${num(i.qty)} ${i.uom || ""}`),
      el("td", { class: "num" }, el("input", { type: "number", min: "0", max: String(i.qty), step: "any",
        value: String(i.qty), "data-item": i.item_code, "aria-label": `lieferbar ${i.item_name || i.item_code}` })))));
    const tomorrow = today(); tomorrow.setDate(tomorrow.getDate() + 1);
    $("#bpReportDate").value = "";
    $("#bpReportDate").min = isoDate(tomorrow);
    $("#bpReportText").value = "";
    root.querySelector('input[name="bpKind"][value="partial"]').checked = true;
    showReportKind();
    $("#bpReportSubmit").disabled = false;
    $("#bpReportDialog").hidden = false;
  }

  function closeReport() {
    state.reportFor = null;
    $("#bpReportDialog").hidden = true;
  }

  async function sendReport(event) {
    event.preventDefault();
    const order = state.reportFor;
    if (!order) return;
    const kind = reportKind();
    const body = { purchase_order: order.name, supplier: state.supplier, kind, items: [],
      new_date: "", text: $("#bpReportText").value.trim() };
    if (kind === "partial") {
      body.items = [...root.querySelectorAll("#bpReportItems input")].map(input =>
        ({ item_code: input.dataset.item, qty: Number(String(input.value).replace(",", ".")) }));
      const ordered = Object.fromEntries((order.items || []).map(i => [i.item_code, Number(i.qty)]));
      if (!body.items.some(i => i.qty < ordered[i.item_code])) {
        toast("Bitte bei mindestens einem Artikel eine kleinere lieferbare Menge eintragen.", "error"); return;
      }
    }
    if (kind === "delay") {
      body.new_date = $("#bpReportDate").value;
      if (!body.new_date) { toast("Bitte den neuen Liefertermin wählen.", "error"); return; }
    }
    if (kind === "other" && !body.text) { toast("Bitte das Problem beschreiben.", "error"); return; }

    const button = $("#bpReportSubmit");
    button.disabled = true;
    button.replaceChildren(el("span", { class: "bp-spin" }), " Wird gesendet …");
    try {
      const result = await post("/portal/supplier/report", body);
      closeReport();
      toast(`Meldung zu ${order.name} gesendet. ${result.message}`, result.delivery === "delivered" ? "ok" : "info");
      loadPurchaseOrders(true);
    } catch (error) {
      toast(error.message, "error");
    } finally {
      button.disabled = false;
      button.textContent = "Meldung senden";
    }
  }

  async function sendDemoInvoice(order, button) {
    button.disabled = true;
    button.replaceChildren(el("span", { class: "bp-spin" }), " Wird übermittelt …");
    try {
      const result = await post("/portal/supplier/invoice/demo", { purchase_order: order.name, supplier: state.supplier });
      toast(`${result.message} (${result.invoice.bill_no}, ${euro(result.invoice.total)})`,
        result.status === "unmatched" || result.status === "duplicate" ? "info" : "ok");
    } catch (error) {
      toast(error.message, "error");
    }
    loadPurchaseOrders(true);
  }

  async function uploadPdf(file) {
    const order = state.uploadFor;
    if (!order || !file) return;
    if (file.size > CONFIG.MAX_PDF_MB * 1024 * 1024) { toast(`Die PDF ist größer als ${CONFIG.MAX_PDF_MB} MB.`, "error"); return; }
    const content = await new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(",").pop());
      reader.onerror = () => reject(reader.error);
      reader.readAsDataURL(file);
    });
    toast(`Lade ${file.name} hoch …`, "info");
    try {
      const result = await post("/portal/supplier/invoice", {
        purchase_order: order.name, supplier: state.supplier, filename: file.name, content_base64: content
      });
      toast(`${result.message} (${result.invoice.bill_no}, ${euro(result.invoice.total)})`,
        result.status === "unmatched" || result.status === "duplicate" ? "info" : "ok");
    } catch (error) {
      toast(error.message, "error");
    }
    loadPurchaseOrders(true);
  }

  // =====================================================
  // KUNDE: SORTIMENT UND FORMULAR
  // =====================================================

  async function loadCatalog() {
    const box = $("#bpCatalog");
    box.replaceChildren(loading());
    try {
      state.catalog = await api("/portal/catalog");
      renderCatalog();
    } catch (error) {
      box.replaceChildren(empty(`Sortiment konnte nicht geladen werden: ${error.message}`));
    }
  }

  function renderCatalog() {
    const box = $("#bpCatalog");
    if (!state.catalog.length) { box.replaceChildren(empty("Keine Artikel im Sortiment.")); return; }
    box.replaceChildren(...state.catalog.map(item => {
      const input = el("input", { type: "number", min: "0", step: "1", inputmode: "numeric",
        "aria-label": `Menge ${item.item_name}`, value: state.qty[item.item_code] || 0 });
      const row = el("div", { class: "bp-item" + ((state.qty[item.item_code] || 0) > 0 ? " selected" : "") });
      const set = (value) => {
        const qty = Math.max(0, Math.round(Number(value) || 0));
        state.qty[item.item_code] = qty;
        input.value = qty;
        row.classList.toggle("selected", qty > 0);
        updateTotal();
      };
      input.addEventListener("input", () => set(input.value));
      const step = (delta) => el("button", { type: "button", "aria-label": delta > 0 ? "mehr" : "weniger",
        onclick: () => set((state.qty[item.item_code] || 0) + delta) }, delta > 0 ? "+" : "−");
      row.append(
        el("div", {}, el("div", { class: "bp-item-name" }, item.item_name), el("div", { class: "bp-item-code" }, item.item_code)),
        el("div", { class: "bp-price" }, `${euro(item.rate)} / ${item.uom || "Stk"}`),
        el("div", { class: "bp-stepper" }, step(-5), input, step(5))
      );
      return row;
    }));
    updateTotal();
  }

  function selectedItems() {
    return Object.entries(state.qty).filter(([, q]) => q > 0).map(([item_code, qty]) => ({ item_code, qty }));
  }

  function updateTotal() {
    const rates = Object.fromEntries(state.catalog.map(i => [i.item_code, Number(i.rate) || 0]));
    const total = selectedItems().reduce((sum, i) => sum + i.qty * (rates[i.item_code] || 0), 0);
    $("#bpTotal").textContent = euro(total);
  }

  // "heute" = Geschäftsdatum des Backends (Simulationsuhr, GET /clock);
  // ohne Backend-Uhr das Datum des Browsers
  let businessDay = null;

  function today() {
    return businessDay ? new Date(businessDay + "T00:00:00") : new Date();
  }

  async function loadBusinessDay() {
    try {
      const c = await api("/clock");
      businessDay = c && c.enabled && c.available ? String(c.local || c.now).slice(0, 10) : null;
    } catch (error) {
      businessDay = null;
    }
  }

  function defaultDeliveryDate() {
    const d = today();
    d.setDate(d.getDate() + 1);
    return isoDate(d);
  }

  function resetForm() {
    state.editing = null;
    state.qty = {};
    $("#bpDeliveryDate").value = defaultDeliveryDate();
    $("#bpDeliveryDate").min = isoDate(today());
    $("#bpNote").value = "";
    $("#bpFormTitle").textContent = "Neue Bestellung";
    $("#bpEditCancel").hidden = true;
    $("#bpOrderForm").classList.remove("editing");
    setReview(false);
    renderCatalog();
  }

  // Schritt 1: zusammenstellen ("prüfen") – Schritt 2: verbindlich abschicken
  function setReview(on) {
    state.reviewing = on;
    $("#bpCatalog").hidden = on;
    $("#bpFormFields").hidden = on;
    $("#bpReview").hidden = !on;
    $("#bpBack").hidden = !on;
    $("#bpSubmit").textContent = on
      ? (state.editing ? "Änderung verbindlich senden" : "Verbindlich bestellen")
      : (state.editing ? "Änderung prüfen" : "Bestellung prüfen");
  }

  function showReview() {
    const names = Object.fromEntries(state.catalog.map(i => [i.item_code, i]));
    $("#bpReviewItems").replaceChildren(...selectedItems().map(i => {
      const item = names[i.item_code] || {};
      return el("li", {}, `${num(i.qty)} × ${item.item_name || i.item_code} à ${euro(item.rate)} = `,
        el("strong", {}, euro(i.qty * (Number(item.rate) || 0))));
    }));
    const note = $("#bpNote").value.trim();
    $("#bpReviewMeta").replaceChildren(...[
      el("span", {}, `Kunde: ${state.customer}`),
      el("span", {}, `Liefertermin: ${dateDe($("#bpDeliveryDate").value)}`),
      note ? el("span", {}, `Sonderwünsche: ${note}`) : null].filter(Boolean));
    setReview(true);
  }

  function startEdit(order) {
    state.editing = order;
    state.qty = Object.fromEntries((order.items || []).map(i => [i.item_code, Number(i.qty) || 0]));
    $("#bpDeliveryDate").value = order.delivery_date || defaultDeliveryDate();
    $("#bpNote").value = order.note || "";
    $("#bpFormTitle").textContent = `Bestellung #${order.id} ändern`;
    $("#bpEditCancel").hidden = false;
    $("#bpOrderForm").classList.add("editing");
    setReview(false);
    renderCatalog();
    $("#bpOrderForm").scrollIntoView({ behavior: "smooth", block: "start" });
  }

  async function submitOrder(event) {
    event.preventDefault();
    if (state.busy) return;
    if (!state.customer) { toast("Bitte oben einen Kunden wählen.", "error"); return; }
    const items = selectedItems();
    if (!items.length) { toast("Bitte mindestens einen Artikel mit Menge wählen.", "error"); return; }
    if (!$("#bpDeliveryDate").value) { toast("Bitte einen Liefertermin wählen.", "error"); return; }

    // Schritt 1 → Schritt 2: erst zeigen, was bestellt wird
    if (!state.reviewing) { showReview(); return; }

    const body = {
      customer: state.customer,
      items,
      delivery_date: $("#bpDeliveryDate").value,
      note: $("#bpNote").value.trim()
    };
    const button = $("#bpSubmit");
    const label = button.textContent;
    state.busy = true;
    button.disabled = true;
    button.replaceChildren(el("span", { class: "bp-spin" }), " Wird gesendet …");
    try {
      const result = state.editing
        ? await post(`/portal/customer/orders/${state.editing.id}/change`, body)
        : await post("/portal/customer/orders", body);
      toast(`${state.editing ? "Änderung" : "Bestellung"} #${result.order.id} gesendet. ${result.message}`,
        result.delivery === "delivered" ? "ok" : "info");
      resetForm();
      loadCustomerOrders(true);
    } catch (error) {
      toast(error.message, "error");
      button.textContent = label;
      setReview(false);
    } finally {
      state.busy = false;
      button.disabled = false;
      if (button.querySelector(".bp-spin")) button.textContent = label;
    }
  }

  // =====================================================
  // KUNDE: MEINE BESTELLUNGEN
  // =====================================================

  const ORDER_STATE = {
    submitted: ["übermittelt", "blue"],
    changed: ["geändert", "orange"],
    cancelled: ["storniert", "red"]
  };

  let soLoading = false;
  async function loadCustomerOrders(quiet = false) {
    const box = $("#bpCustomerOrders");
    if (!state.customer) { box.replaceChildren(empty("Bitte oben einen Kunden wählen.")); return; }
    if (quiet && soLoading) return;            // Abruf läuft noch: nicht stapeln
    soLoading = true;
    if (!quiet) box.replaceChildren(loading());
    try {
      const orders = await api(`/portal/customer/orders?customer=${encodeURIComponent(state.customer)}`);
      box.replaceChildren(...(orders.length ? orders.map(customerOrderCard)
        : [empty("Noch keine Bestellungen über das Portal.")]));
    } catch (error) {
      box.replaceChildren(empty(`Bestellungen konnten nicht geladen werden: ${error.message}`));
    } finally {
      soLoading = false;
    }
  }

  function customerOrderCard(order) {
    const [stateText, stateColor] = ORDER_STATE[order.status] || [order.status, ""];
    const so = order.sales_order;
    const cancelled = order.status === "cancelled";
    const delivered = so && Number(so.per_delivered) >= 100;
    const canChange = !cancelled && !delivered && !(so && so.status === "Cancelled");

    const actions = el("div", { class: "bp-order-actions" });
    if (canChange && state.confirmCancel === order.id) {
      actions.append(el("div", { class: "bp-confirm" }, "Bestellung wirklich stornieren?",
        el("button", { type: "button", class: "bp-btn danger small", onclick: () => cancelOrder(order) }, "Ja, stornieren"),
        el("button", { type: "button", class: "bp-btn ghost small",
          onclick: () => { state.confirmCancel = null; loadCustomerOrders(true); } }, "Nein")));
    } else if (canChange) {
      actions.append(
        el("button", { type: "button", class: "bp-btn ghost small", onclick: () => startEdit(order) }, "✏️ Ändern"),
        el("button", { type: "button", class: "bp-btn danger small",
          onclick: () => { state.confirmCancel = order.id; loadCustomerOrders(true); } }, "Stornieren"));
    }

    return el("article", { class: "bp-order" + (cancelled ? " cancelled" : "") },
      el("div", { class: "bp-card-head" },
        el("div", {}, el("strong", {}, `Bestellung #${order.id}`),
          el("div", { class: "bp-sub" }, `vom ${dateDe(order.created_at)} · Lieferung ${dateDe(order.delivery_date)}`)),
        el("strong", {}, euro(order.total))),
      el("div", { class: "bp-chips" },
        el("span", { class: "bp-chip " + stateColor }, stateText),
        so ? el("span", { class: "bp-chip " + (so.status === "Cancelled" ? "red" : so.status === "Draft" ? "" : "green") },
          "Auftrag: ", so.status_de || so.status || "–")
          : (!cancelled ? el("span", { class: "bp-chip" }, "Bäckerei bearbeitet …") : null),
        (order.pending || []).length ? el("span", { class: "bp-chip orange",
          title: "Der Agent ist gerade beschäftigt oder wartet auf eine Freigabe" }, "Nachricht wartet auf Zustellung") : null),
      el("ul", {}, (order.items || []).map(i => el("li", {}, `${num(i.qty)} × ${i.item_name || i.item_code}`))),
      invoiceRow(order),
      el("div", { class: "bp-order-meta" },
        so ? el("span", {}, "Kundenauftrag ", docLink("Sales Order", so.name)) : null,
        order.documents && order.documents["Delivery Note"]
          ? el("span", {}, "Lieferschein ", docLink("Delivery Note", order.documents["Delivery Note"])) : null,
        order.documents && order.documents["Sales Invoice"]
          ? el("span", {}, "Rechnung ", docLink("Sales Invoice", order.documents["Sales Invoice"])) : null,
        order.note ? el("span", {}, `Sonderwünsche: ${order.note}`) : null),
      actions
    );
  }

  function invoiceRow(order) {
    const inv = order.sales_invoice;
    if (!inv) return null;
    const paid = inv.outstanding_amount <= 0.005;
    let right;
    if (paid) right = el("span", { class: "bp-chip green" }, "✓ bezahlt");
    else if (inv.payment_in_progress) right = el("span", { class: "bp-chip orange" }, "Zahlung wird gebucht …");
    else if (inv.can_pay) right = el("button", { type: "button", class: "bp-btn primary small",
      onclick: () => openPay(order) }, "💶 Rechnung begleichen");
    return el("div", { class: "bp-invoice-row" },
      el("span", {}, "Rechnung ", docLink("Sales Invoice", inv.name), " · ",
        paid ? `${euro(inv.grand_total)}` : `offen ${euro(inv.outstanding_amount)} von ${euro(inv.grand_total)}`,
        inv.due_date && !paid ? ` · fällig ${dateDe(inv.due_date)}` : ""),
      right);
  }

  // =====================================================
  // KUNDE: RECHNUNG BEGLEICHEN (Fenster)
  // =====================================================

  function openPay(order) {
    const inv = order.sales_invoice;
    state.payFor = order;
    $("#bpPayInvoice").textContent = inv.name;
    $("#bpPayOpen").textContent = euro(inv.outstanding_amount);
    $("#bpPayDue").textContent = dateDe(inv.due_date);
    $("#bpPayAmount").value = "";                     // Betrag bewusst selbst eintragen
    $("#bpPaySubmit").disabled = false;
    $("#bpPayDialog").hidden = false;
    setTimeout(() => $("#bpPayAmount").focus(), 0);
  }

  function closePay() {
    state.payFor = null;
    $("#bpPayDialog").hidden = true;
  }

  async function sendPayment(event) {
    event.preventDefault();
    const order = state.payFor;
    if (!order) return;
    const raw = $("#bpPayAmount").value.trim().replace(/\s|€/g, "");
    // "1.234,50" / "21,00" (deutsch) oder "21.00"
    const amount = Number(raw.includes(",") ? raw.replace(/\./g, "").replace(",", ".") : raw);
    if (!(amount > 0)) { toast("Bitte einen Betrag größer 0 eintragen.", "error"); return; }
    if (amount > order.sales_invoice.outstanding_amount + 0.005) {
      toast(`Der Betrag ist höher als der offene Betrag (${euro(order.sales_invoice.outstanding_amount)}).`, "error");
      return;
    }
    const button = $("#bpPaySubmit");
    button.disabled = true;
    button.replaceChildren(el("span", { class: "bp-spin" }), " Wird gesendet …");
    try {
      const result = await post(`/portal/customer/orders/${order.id}/pay`, { customer: state.customer, amount });
      closePay();
      toast(`Zahlung über ${euro(amount)} gesendet (Referenz ${result.reference}). ${result.message}`,
        result.delivery === "delivered" ? "ok" : "info");
      loadCustomerOrders(true);
    } catch (error) {
      toast(error.message, "error");
    } finally {
      button.disabled = false;
      button.textContent = "💶 Zahlung senden";
    }
  }

  async function cancelOrder(order) {
    state.confirmCancel = null;
    try {
      const result = await post(`/portal/customer/orders/${order.id}/cancel`, { customer: state.customer });
      toast(`Stornierung von #${order.id} gesendet. ${result.message}`, result.delivery === "delivered" ? "ok" : "info");
      if (state.editing && state.editing.id === order.id) resetForm();
    } catch (error) {
      toast(error.message, "error");
    }
    loadCustomerOrders(true);
  }

  // =====================================================
  // START
  // =====================================================

  root.querySelectorAll(".bp-switch button").forEach(b => b.addEventListener("click", () => showView(b.dataset.view)));

  $("#bpSupplierSelect").addEventListener("change", (e) => {
    state.supplier = e.target.value;
    remember("supplier", state.supplier);
    loadPurchaseOrders();
  });

  $("#bpCustomerSelect").addEventListener("change", (e) => {
    state.customer = e.target.value;
    remember("customer", state.customer);
    resetForm();
    loadCustomerOrders();
  });

  $("#bpSupplierRefresh").addEventListener("click", () => loadPurchaseOrders());
  $("#bpCustomerRefresh").addEventListener("click", () => { loadCatalog(); loadCustomerOrders(); });
  $("#bpPdfInput").addEventListener("change", (e) => uploadPdf(e.target.files && e.target.files[0]));
  $("#bpOrderForm").addEventListener("submit", submitOrder);
  $("#bpEditCancel").addEventListener("click", resetForm);
  $("#bpBack").addEventListener("click", () => setReview(false));
  $("#bpPayForm").addEventListener("submit", sendPayment);
  $("#bpReportForm").addEventListener("submit", sendReport);
  $("#bpReportCancel").addEventListener("click", closeReport);
  $("#bpReportDialog").addEventListener("click", (e) => { if (e.target === $("#bpReportDialog")) closeReport(); });
  root.querySelectorAll('input[name="bpKind"]').forEach(r => r.addEventListener("change", showReportKind));
  $("#bpPayCancel").addEventListener("click", closePay);
  $("#bpPayDialog").addEventListener("click", (e) => { if (e.target === $("#bpPayDialog")) closePay(); });
  root.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!$("#bpPayDialog").hidden) closePay();
    if (!$("#bpReportDialog").hidden) closeReport();
  });

  (async function init() {
    state.supplier = recall("supplier");
    state.customer = recall("customer");
    await loadBusinessDay();
    resetForm();
    await Promise.all([
      fillSelect($("#bpSupplierSelect"), "/portal/suppliers", state.supplier),
      fillSelect($("#bpCustomerSelect"), "/portal/customers", state.customer),
      loadCatalog()
    ]);
    state.supplier = $("#bpSupplierSelect").value;
    state.customer = $("#bpCustomerSelect").value;
    showView(recall("view") === "customer" ? "customer" : "supplier");

    // Status aktualisieren (Rechnung gebucht, Auftrag bestätigt …), solange die Seite offen ist
    setInterval(() => {
      if (document.hidden || state.busy || state.payFor || state.reportFor) return;
      if (state.view === "supplier") loadPurchaseOrders(true);
      else if (!state.confirmCancel) loadCustomerOrders(true);
    }, CONFIG.REFRESH_MS);
  })();
})();
