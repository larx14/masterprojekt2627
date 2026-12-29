(function () {
  "use strict";

  // Funktioniert als normales Script und als Frappe "Custom HTML Block" (root_element)
  const root =
    (typeof root_element !== "undefined" && root_element && root_element.querySelector
      ? root_element.querySelector("#ai-process-app")
      : null) || document.getElementById("ai-process-app");

  if (!root || root.dataset.initialized) return;
  root.dataset.initialized = "true";
  console.info("AI Process App geladen (Version mit Simulationsuhr)");

  // =====================================================
  // KONFIGURATION
  // =====================================================

  const CONFIG = {
    API_BASE_URL: "http://127.0.0.1:8000",

    AGENT_NAME: "Erik",
    AGENT_ROLE: "KI-Mitarbeiter",
    AGENT_AVATAR_URL: null,          // eigenes Bild (URL); null = eingebauter Roboter

    // "message"  = Freigeben/Ablehnen wird als normale Chatnachricht gesendet (läuft mit dem aktuellen Backend)
    // "endpoint" = POST /processes/{id}/approvals/{approval.id}  { decision: "approve" | "reject" | "cancel" }
    APPROVAL_MODE: "message",
    APPROVE_TEXT: "approve",         // wird gesendet, wenn der Agent keine eigenen Wörter vorgibt
    REJECT_TEXT: "reject",
    CANCEL_TEXT: "cancel",
    CHANGE_TEXT: "change: ",         // kommt ins Eingabefeld, der Mitarbeiter schreibt dahinter, was anders sein soll
    APPROVE_LABEL: "Approve",
    CHANGE_LABEL: "Change",
    REJECT_LABEL: "Reject",
    CANCEL_LABEL: "Cancel",
    // Bedeutung der vier Antworten (Tooltip der Buttons): Sie zählen für die Correction Rate
    APPROVE_HINT: "Der Vorschlag stimmt, ausführen",
    CHANGE_HINT: "Der Inhalt stimmt nicht: schreib, was anders sein soll. Danach kommt der neue Vorschlag.",
    REJECT_HINT: "Der Vorschlag ist falsch oder unnötig, nichts ausführen",
    CANCEL_HINT: "Nur aufhören, ohne den Vorschlag zu bewerten",

    // Erkennt Freigabe-Anfragen im Agenten-Text, z. B.
    // Reply with "approve", "change: ...", "reject" or "cancel".   (Governance/chat_format.py: _reply_line)
    // Gruppe 1 = erstes, Gruppe 2 = letztes Wort. "change" und "reject" werden nur
    // angeboten, wenn sie in der Zeile stehen (reines Buchen kann man nicht ändern).
    APPROVAL_TEXT_PATTERN:
      /(?:reply|respond|answer|antworte|antworten\s+sie)\b[^\n]*?["“„'‚]([^"”“'‘]+)["”“'‘][^\n]*?\b(?:or|oder)\b\s*["“„'‚]([^"”“'‘]+)["”“'‘]/i,

    // Dokumentnummer-Präfix -> ERPNext-Doctype (für klickbare Links)
    DOC_PREFIXES: {
      "ACC-PAY": "Payment Entry",
      "ACC-PINV": "Purchase Invoice",
      "ACC-SINV": "Sales Invoice",
      "ACC-JV": "Journal Entry",
      "PUR-ORD": "Purchase Order",
      "PUR-RFQ": "Request for Quotation",
      "SAL-ORD": "Sales Order",
      "SAL-QTN": "Quotation",
      "MAT-STE": "Stock Entry",
      "MAT-PRE": "Purchase Receipt",
      "MAT-DN": "Delivery Note"
    },

    ERP_LINKS: true,                 // Schritte mit doctype + ref werden zu Links (/app/<doctype>/<ref>)
    ACTIVITY_POLL_MS: 1000,
    LOG_POLL_MS: 4000,               // Logging-Panel: Aktualisierung, solange es offen ist
    WAIT_POLL_MS: 5000,              // Agent wartet auf eine E-Mail (Rechnung): so oft nachsehen
    UNREAD_POLL_MS: 15000,
    LIST_STATE_POLL_MS: 2000,        // Prozessliste: arbeitet / wartet (Spinner, Uhr), neue Prozesse
    NEW_PROCESS_CARD_MS: 30000,      // Karte "Erik hat einen Prozess gestartet" bleibt so lange stehen
    DASHBOARD_POLL_MS: 30000,        // Dashboard: Aktualisierung, solange es offen ist
    MAX_RECORDING_SEC: 120,
    SPEECH_LANG: "de-DE",

    // Telefon-Modus
    TTS_VOICE: null,                 // Teil des Stimmennamens, z. B. "Katja" oder "Google Deutsch"; null = automatisch
    TTS_RATE: 1.05,
    CALL_MAX_SPEECH_CHARS: 420,      // längere Antworten werden gekürzt ("Die Details stehen im Chat.")
    CALL_PROGRESS_MS: 10000,         // nach x ms ohne Antwort: Zwischenmeldung
    CALL_CONFIRM_RISK: /payment|zahlung|überweis|bezahl/i,
    CALL_CONFIRM_TEXT: "Das ist eine Zahlung. Zur Sicherheit: Sag „bestätigen“ oder tippe auf Approve.",

    // Demo ohne Backend: CONFIG.DEMO_MODE = true oder ?demo=1 an die URL hängen
    DEMO_MODE: false
  };

  const DEMO = CONFIG.DEMO_MODE || new URLSearchParams(location.search).get("demo") === "1";

  const AUTONOMY = {
    L1: "Nur Vorschläge",
    L2: "Freigabe nötig",
    L3: "Selbstständig"
  };

  // Wer hat den Prozess gestartet? (Backend: started_by / origin,
  // docs/autonomy_integration.md) – der Agent selbst oder ein Mensch.
  const STARTED_BY = {
    agent:   { emoji: "🤖", label: "Autonom",     title: "Vom Agenten selbst gestartet" },
    human:   { emoji: "👤", label: "Mitarbeiter", title: "Von einem Mitarbeiter angelegt" },
    request: { emoji: "📨", label: "Anfrage",     title: "Durch eine Anfrage von außen gestartet" },
    unknown: { emoji: "·",  label: "Unbekannt",   title: "Älterer Prozess, Herkunft nicht gespeichert" }
  };
  const ORIGIN_DETAIL = {
    goal: "Zielabweichung (Forecast / Soll-Ist-Abgleich)",
    followup: "Wiedervorlage des Agenten",
    human: "Prozessseite / Chat",
    web: "Bestellportal",
    mail: "E-Mail",
    external: "Externes Ereignis"
  };

  function startedInfo(process) {
    const info = STARTED_BY[process.started_by] || STARTED_BY.unknown;
    const detail = ORIGIN_DETAIL[process.origin];
    return { ...info, title: detail ? `${info.title}: ${detail}` : info.title };
  }

  // =====================================================
  // ICONS (Lucide, ISC-Lizenz) + AVATAR
  // =====================================================

  const ICONS = {
    search: '<circle cx="11" cy="11" r="8"/><path d="m21 21-4.3-4.3"/>',
    clock: '<circle cx="12" cy="12" r="10"/><polyline points="12 6 12 12 16 14"/>',
    phone: '<path d="M22 16.92v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.5 19.5 0 0 1-6-6 19.79 19.79 0 0 1-3.07-8.67A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91a16 16 0 0 0 6 6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7A2 2 0 0 1 22 16.92z"/>',
    video: '<path d="m22 8-6 4 6 4V8Z"/><rect width="14" height="12" x="2" y="6" rx="2"/>',
    mic: '<path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3Z"/><path d="M19 10v2a7 7 0 0 1-14 0v-2"/><line x1="12" x2="12" y1="19" y2="22"/>',
    send: '<path d="m22 2-7 20-4-9-9-4Z"/><path d="M22 2 11 13"/>',
    check: '<path d="M20 6 9 17l-5-5"/>',
    x: '<path d="M18 6 6 18"/><path d="m6 6 12 12"/>',
    play: '<polygon points="7 4 20 12 7 20 7 4"/>',
    pause: '<rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/>',
    stop: '<rect x="6" y="6" width="12" height="12" rx="2"/>',
    cart: '<circle cx="8" cy="21" r="1"/><circle cx="19" cy="21" r="1"/><path d="M2.05 2.05h2l2.66 12.42a2 2 0 0 0 2 1.58h9.78a2 2 0 0 0 1.95-1.57l1.65-7.43H5.12"/>',
    briefcase: '<rect width="20" height="14" x="2" y="7" rx="2"/><path d="M16 21V5a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v16"/>',
    package: '<path d="m7.5 4.27 9 5.15"/><path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/>',
    file: '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/><path d="M16 13H8"/><path d="M16 17H8"/><path d="M10 9H8"/>',
    list: '<path d="M3 6h18"/><path d="M3 12h18"/><path d="M3 18h12"/>',
    terminal: '<polyline points="4 17 10 11 4 5"/><line x1="12" x2="20" y1="19" y2="19"/>',
    chart: '<path d="M3 3v18h18"/><path d="M7 16v-5"/><path d="M12 16V8"/><path d="M17 16v-9"/>',
    arrowLeft: '<path d="m12 19-7-7 7-7"/><path d="M19 12H5"/>',
    refresh: '<path d="M21 12a9 9 0 0 1-15.5 6.2L3 16"/><path d="M3 21v-5h5"/><path d="M3 12a9 9 0 0 1 15.5-6.2L21 8"/><path d="M21 3v5h-5"/>',
    trash: '<path d="M3 6h18"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6"/><path d="M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><line x1="10" x2="10" y1="11" y2="17"/><line x1="14" x2="14" y1="11" y2="17"/>',
    phoneOff: '<path d="M10.68 13.31a16 16 0 0 0 3.41 2.6l1.27-1.27a2 2 0 0 1 2.11-.45 12.84 12.84 0 0 0 2.81.7 2 2 0 0 1 1.72 2v3a2 2 0 0 1-2.18 2 19.79 19.79 0 0 1-8.63-3.07 19.42 19.42 0 0 1-3.33-2.67m-2.67-3.34a19.79 19.79 0 0 1-3.07-8.63A2 2 0 0 1 4.11 2h3a2 2 0 0 1 2 1.72 12.84 12.84 0 0 0 .7 2.81 2 2 0 0 1-.45 2.11L8.09 9.91"/><line x1="22" x2="2" y1="2" y2="22"/>',
    micOff: '<line x1="2" x2="22" y1="2" y2="22"/><path d="M18.89 13.23A7.12 7.12 0 0 0 19 12v-2"/><path d="M5 10v2a7 7 0 0 0 12 5"/><path d="M15 9.34V5a3 3 0 0 0-5.68-1.33"/><path d="M9 9v3a3 3 0 0 0 5.12 2.12"/><line x1="12" x2="12" y1="19" y2="22"/>',
    alert: '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4"/><path d="M12 17h.01"/>',
    spark: '<path d="m12 3-1.9 5.8a2 2 0 0 1-1.3 1.3L3 12l5.8 1.9a2 2 0 0 1 1.3 1.3L12 21l1.9-5.8a2 2 0 0 1 1.3-1.3L21 12l-5.8-1.9a2 2 0 0 1-1.3-1.3Z"/>'
  };

  function icon(name) {
    const filled = name === "play" || name === "pause" || name === "stop";
    return (
      `<svg viewBox="0 0 24 24" aria-hidden="true" fill="${filled ? "currentColor" : "none"}" ` +
      `stroke="${filled ? "none" : "currentColor"}" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">` +
      (ICONS[name] || "") + "</svg>"
    );
  }

  const ROBOT_SVG =
    "<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 64 64'>" +
    "<defs><linearGradient id='g' x1='0' y1='0' x2='0' y2='1'><stop offset='0' stop-color='#ffffff'/><stop offset='1' stop-color='#d5deeb'/></linearGradient></defs>" +
    "<circle cx='32' cy='32' r='32' fill='#e6ecff'/>" +
    "<line x1='32' y1='10' x2='32' y2='16' stroke='#8a9bb5' stroke-width='2.5'/>" +
    "<circle cx='32' cy='9' r='3.5' fill='#f5a524'/>" +
    "<rect x='8' y='27' width='6' height='12' rx='3' fill='#9fb0c8'/>" +
    "<rect x='50' y='27' width='6' height='12' rx='3' fill='#9fb0c8'/>" +
    "<rect x='12' y='16' width='40' height='32' rx='14' fill='url(#g)' stroke='#b8c4d6'/>" +
    "<rect x='17' y='22' width='30' height='20' rx='9' fill='#1f2a44'/>" +
    "<circle cx='26' cy='31' r='3.6' fill='#5ee6ff'/>" +
    "<circle cx='38' cy='31' r='3.6' fill='#5ee6ff'/>" +
    "<path d='M27.5 37 q4.5 3 9 0' stroke='#5ee6ff' stroke-width='2' fill='none' stroke-linecap='round'/>" +
    "<rect x='21' y='49' width='22' height='9' rx='4.5' fill='#3b5bfd'/>" +
    "</svg>";

  const AVATAR_SRC =
    CONFIG.AGENT_AVATAR_URL || "data:image/svg+xml;charset=utf-8," + encodeURIComponent(ROBOT_SVG);

  // =====================================================
  // STATE
  // =====================================================

  let processes = [];
  let activeProcessId = null;
  let isSending = false;
  let isUpdatingStatus = false;
  let chatLocked = true;

  let activityTimer = null;
  let logTimer = null;
  let logBusy = false;
  let quickRepliesEl = null;
  let waitTimer = null;
  let activitySignature = "";
  let unreadTimer = null;
  let unreadBusy = false;

  let renderedSignature = "";
  let currentRawMessages = [];
  let searchQuery = "";
  let originFilter = "";          // "" | "agent" | "human" | "request"

  const unread = {};               // processId -> Anzahl neuer Agent-Nachrichten
  const procStates = {};           // processId -> "running" | "waiting_email" | "waiting_user" | "idle"
  let listStateTimer = null;
  const decisions = {};            // msgKey -> "approve" | "reject" (lokal getroffen)
  const voiceNotes = new Map();    // processId|text -> { url, duration, peaks }
  const SEEN_KEY = "aiProcessApp.seenAgentMessages";
  const seenCounts = loadSeen();   // processId -> gesehene Agent-Nachrichten

  let currentAudio = null;

  // Telefon-Modus
  const call = {
    active: false,
    processId: null,
    state: "idle",
    muted: false,
    recognition: null,
    speaking: 0,
    hold: false,          // blockiert Zuhören, während eine Aktion läuft
    confirm: null,        // offene Zweitbestätigung (riskante Freigabe)
    spoken: new Set(),    // bereits vorgelesene Nachrichten
    start: 0,
    timer: null,
    progressTimer: null,
    activityText: "",
    errors: 0
  };

  // Aufnahme
  let recorder = null;
  let recStream = null;
  let recChunks = [];
  let recStart = 0;
  let recTimer = null;
  let recognition = null;
  let transcript = "";
  let audioCtx = null;
  let peakTimer = null;
  let peaks = [];
  let recStopping = false;

  // =====================================================
  // DOM
  // =====================================================

  const $ = sel => root.querySelector(sel);

  const activeList = $("#activeProcessList");
  const inactiveList = $("#inactiveProcessList");
  const activeCount = $("#activeCount");
  const inactiveCount = $("#inactiveCount");
  const searchInput = $("#processSearch");

  const agentAvatar = $("#agentAvatar");
  const agentName = $("#agentName");
  const agentState = $("#agentState");
  const agentDot = $("#agentDot");
  const processIdChip = $("#processIdChip");
  const autonomyChip = $("#autonomyChip");
  const statusButton = $("#processStatusButton");
  const logButton = $("#logButton");
  const logPanel = $("#logPanel");
  const logSubtitle = $("#logSubtitle");
  const closeLogButton = $("#closeLog");
  const logBody = $("#logBody");
  const videoButton = $("#videoButton");
  const callButton = $("#callButton");

  const messagesContainer = $("#chatMessages");
  const messageList = $("#messageList");
  const activityEl = $("#agentActivity");
  const logPlaceholder = root.querySelector(".log-placeholder");

  const chatForm = $("#chatForm");
  const input = $("#messageInput");
  const sendButton = $("#sendButton");
  const micButton = $("#micButton");
  const recordingBar = $("#recordingBar");
  const recordingTime = $("#recordingTime");
  const recordingTranscript = $("#recordingTranscript");
  const cancelRecordingButton = $("#cancelRecording");

  const newProcessButton = $("#newProcess");
  const newProcessDialog = $("#newProcessDialog");
  const newProcessForm = $("#newProcessForm");
  const newProcessName = $("#newProcessName");
  const newProcessDescription = $("#newProcessDescription");
  const newProcessAutonomy = $("#newProcessAutonomy");
  const submitNewProcess = $("#submitNewProcess");
  const cancelNewProcess = $("#cancelNewProcess");

  const toastEl = $("#toast");

  const callOverlay = $("#callOverlay");
  const callTimerEl = $("#callTimer");
  const callAvatar = $("#callAvatar");
  const callNameEl = $("#callName");
  const callProcessEl = $("#callProcess");
  const callStatus = $("#callStatus");
  const callAgentLine = $("#callAgentLine");
  const callUserLine = $("#callUserLine");
  const callApproval = $("#callApproval");
  const callApprovalText = $("#callApprovalText");
  const callApproveButton = $("#callApprove");
  const callRejectButton = $("#callReject");
  const callMuteButton = $("#callMute");
  const callHangupButton = $("#callHangup");

  root.querySelectorAll("[data-icon]").forEach(node => {
    node.innerHTML = icon(node.dataset.icon);
  });

  agentAvatar.src = AVATAR_SRC;
  agentName.textContent = CONFIG.AGENT_NAME;
  callAvatar.src = AVATAR_SRC;
  callNameEl.textContent = CONFIG.AGENT_NAME;
  input.placeholder = `Nachricht an ${CONFIG.AGENT_NAME} schreiben …`;

  // =====================================================
  // API
  // =====================================================

  const demoApi = DEMO ? createDemoBackend() : null;

  async function apiRequest(endpoint, options = {}) {

    if (demoApi) return demoApi(endpoint, options);

    const response = await fetch(CONFIG.API_BASE_URL + endpoint, {
      ...options,
      headers: {
        "Content-Type": "application/json",
        ...options.headers
      }
    });

    if (!response.ok) {
      const error = await response.json().catch(() => ({}));
      let detail = error.detail;

      // FastAPI-Validierungsfehler (422) liefern eine Liste
      if (Array.isArray(detail)) {
        detail = detail.map(d => d.msg || JSON.stringify(d)).join(", ");
      } else if (detail && typeof detail !== "string") {
        detail = JSON.stringify(detail);
      }

      throw new Error(detail || `HTTP-Fehler ${response.status}`);
    }

    const text = await response.text();
    return text ? JSON.parse(text) : null;
  }

  // =====================================================
  // HILFSFUNKTIONEN
  // =====================================================

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = text;
    return node;
  }

  function button(className, label) {
    const b = el("button", className, label);
    b.type = "button";
    return b;
  }

  function avatarImg(className) {
    const img = el("img", className);
    img.src = AVATAR_SRC;
    img.alt = "";
    return img;
  }

  function hashString(str) {
    let h = 0;
    for (let i = 0; i < str.length; i++) h = (h * 31 + str.charCodeAt(i)) | 0;
    return h >>> 0;
  }

  function normalizeStatus(status) {
    return (status || "INACTIVE").toUpperCase();
  }

  function getActiveProcess() {
    return processes.find(p => p.id === activeProcessId);
  }

  function formatProcessId(id) {
    return /^\d+$/.test(id) ? "PRC-" + id.padStart(4, "0") : id;
  }

  function parseDate(value) {
    if (!value) return null;
    const d = new Date(value);
    return isNaN(d.getTime()) ? null : d;
  }

  function pad2(n) {
    return String(n).padStart(2, "0");
  }

  function formatTime(d) {
    return `${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
  }

  function formatShortDate(d) {
    return `${pad2(d.getDate())}.${pad2(d.getMonth() + 1)}.`;
  }

  // "Jetzt" in Geschäftszeit: die simulierte Uhr, wenn sie läuft (CLOCK), sonst die echte.
  // Die Zeitstempel vom Backend sind schon Geschäftszeit (business_at, sql/016).
  function businessNow() {
    const ms = clockNowMs();
    return ms === null ? Date.now() : ms;
  }

  function dayLabel(d) {
    const today = new Date(businessNow());
    const yesterday = new Date(businessNow());
    yesterday.setDate(today.getDate() - 1);
    if (d.toDateString() === today.toDateString()) return "Heute";
    if (d.toDateString() === yesterday.toDateString()) return "Gestern";
    return `${formatShortDate(d)}${d.getFullYear()}`;
  }

  function formatDuration(sec) {
    const s = Math.max(0, Math.round(sec || 0));
    return `${Math.floor(s / 60)}:${pad2(s % 60)}`;
  }

  function slugDoctype(doctype) {
    return String(doctype).toLowerCase().trim().replace(/\s+/g, "-");
  }

  function resolveUrl(url) {
    return /^(https?:|blob:|data:)/.test(url) ? url : CONFIG.API_BASE_URL + url;
  }

  function setChatLocked(locked) {
    chatLocked = locked;
    input.disabled = locked;
    sendButton.disabled = locked && !recorder;
    micButton.disabled = locked && !recorder;
  }

  function isNearBottom() {
    const c = messagesContainer;
    return c.scrollHeight - c.scrollTop - c.clientHeight < 80;
  }

  function scrollToBottom() {
    requestAnimationFrame(() => {
      messagesContainer.scrollTop = messagesContainer.scrollHeight;
    });
  }

  function autoGrow() {
    input.style.height = "auto";
    input.style.height = Math.min(input.scrollHeight, 140) + "px";
  }

  let toastTimer = null;
  function toast(text, kind) {
    toastEl.textContent = text;
    toastEl.className = "toast" + (kind === "error" ? " error" : "");
    toastEl.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => (toastEl.hidden = true), 3200);
  }

  function showMessage(message) {
    if (window.frappe && frappe.msgprint) {
      frappe.msgprint(message);
    } else {
      toast(message, "error");
    }
  }

  function setAgentState(state) {
    const labels = {
      online: "online",
      working: "arbeitet …",
      offline: "nicht erreichbar"
    };
    agentState.textContent = `${CONFIG.AGENT_ROLE} · ${labels[state] || state}`;
    agentState.className = "agent-state " + state;
    agentDot.className = "presence " + state;
  }

  // Symbol + Farbe je Prozess anhand von Stichworten
  function processVisual(process) {
    const text = `${process.name} ${process.description || ""}`.toLowerCase();
    const rules = [
      [/bestell|einkauf|lieferant/, "cart", "blue"],
      [/kundenauftrag|auftrag|angebot|verkauf|montage/, "briefcase", "green"],
      [/lager|umbuch|material|bestand/, "package", "orange"],
      [/rechnung|zahlung|buchhalt|mahnung/, "file", "purple"],
      [/inventur|liste|prüf/, "list", "gray"]
    ];
    for (const [re, ic, color] of rules) {
      if (re.test(text)) return { icon: ic, color };
    }
    return { icon: "spark", color: "blue" };
  }

  // =====================================================
  // GELESEN / UNGELESEN (rote Badges)
  // =====================================================

  function loadSeen() {
    if (DEMO) return { 42: 1, 44: 0, 41: 1, 39: 1, 37: 1, 31: 0, 28: 0 };
    try {
      return JSON.parse(localStorage.getItem(SEEN_KEY)) || {};
    } catch (e) {
      return {};
    }
  }

  function saveSeen() {
    if (DEMO) return;
    try {
      localStorage.setItem(SEEN_KEY, JSON.stringify(seenCounts));
    } catch (e) { /* z. B. Privatmodus */ }
  }

  function countAgentMessages(list) {
    return (list || []).filter(m => m.role !== "user").length;
  }

  function markSeen(processId, rawMessages) {
    seenCounts[processId] = countAgentMessages(rawMessages);
    const hadUnread = unread[processId] > 0;
    unread[processId] = 0;
    saveSeen();
    if (hadUnread) renderProcesses();
  }

  async function checkUnread() {

    if (unreadBusy || processes.length === 0 || document.hidden) return;
    unreadBusy = true;

    try {
      // Ein Abruf für alle Prozesse (Backend zählt per SQL), statt jeden Chat zu laden
      let counts = null;
      try {
        counts = await apiRequest("/processes/message-counts");
      } catch (error) {
        counts = null;                           // älteres Backend: Fallback unten
      }

      if (counts) {
        for (const process of processes) {
          if (process.id === activeProcessId) continue;
          const count = counts[process.id] || 0;
          if (seenCounts[process.id] === undefined) {
            seenCounts[process.id] = count;
            continue;
          }
          unread[process.id] = Math.max(0, count - seenCounts[process.id]);
        }
        saveSeen();
        renderProcesses();
        return;
      }

      for (const process of processes) {

        if (process.id === activeProcessId) continue;

        try {
          const messages = await apiRequest(`/processes/${process.id}/messages`);
          const count = countAgentMessages(messages);

          // Erster Kontakt mit diesem Prozess: alte Nachrichten nicht als neu zählen
          if (seenCounts[process.id] === undefined) {
            seenCounts[process.id] = count;
            continue;
          }

          unread[process.id] = Math.max(0, count - seenCounts[process.id]);

        } catch (error) {
          // einzelne Fehler ignorieren, nächster Durchlauf versucht es erneut
        }
      }

      saveSeen();
      renderProcesses();

    } finally {
      unreadBusy = false;
    }
  }

  function startUnreadPolling() {
    if (unreadTimer) return;
    checkUnread();
    unreadTimer = setInterval(checkUnread, CONFIG.UNREAD_POLL_MS);
    pollListStates();
    listStateTimer = setInterval(pollListStates, CONFIG.LIST_STATE_POLL_MS);
  }

  // ---------- Zustand je Prozess für die Liste (arbeitet / wartet) ----------
  // GET /processes/activity -> {id: {state}}. Wechselt ein Prozess z. B.
  // von "running" auf etwas anderes, gibt es neue Nachrichten: dann die
  // roten Zahlen sofort aktualisieren statt erst nach UNREAD_POLL_MS.

  let listStatesBusy = false;
  async function pollListStates() {
    if (DEMO || processes.length === 0 || document.hidden || listStatesBusy) return;
    listStatesBusy = true;
    try {
      const states = await apiRequest("/processes/activity");
      let changed = false;
      let finished = false;

      Object.entries(states || {}).forEach(([id, info]) => {
        const state = (info && info.state) || "idle";
        if (procStates[id] !== state) {
          if (procStates[id] === "running" || procStates[id] === "waiting_email") finished = true;
          procStates[id] = state;
          changed = true;
        }
      });

      if (changed) renderProcesses();
      if (finished) checkUnread();
      await addNewProcesses(states);
    } catch (error) {
      // Backend kurz nicht erreichbar: beim nächsten Mal wieder
    } finally {
      listStatesBusy = false;
    }
  }

  function stateIndicator(processId) {
    const state = procStates[processId];

    if (state === "running" || state === "waiting_email") {
      const spin = el("span", "spinner p-state");
      spin.style.cssText = "display:inline-block; width:12px; height:12px; border-width:2px; flex:none;" +
        (state === "waiting_email" ? " border-top-color:#d97706;" : "");
      spin.title = state === "running"
        ? `${CONFIG.AGENT_NAME} arbeitet …`
        : "Wartet auf die Rechnung per E-Mail";
      return spin;
    }

    if (state === "waiting_user") {
      const clock = el("span", "p-state");
      clock.innerHTML = icon("clock");
      clock.style.cssText = "display:inline-flex; width:14px; height:14px; color:#d97706; flex:none;";
      clock.title = "Wartet auf dich (z. B. Wareneingang oder Freigabe)";
      return clock;
    }

    return null;
  }

  // =====================================================
  // PROZESSE LADEN
  // =====================================================

  function toProcess(process) {
    return {
      id: String(process.id),
      name: process.name,
      description: process.description,
      status: normalizeStatus(process.status),
      autonomy_level: process.autonomy_level || "L1",
      origin: process.origin || "unknown",
      started_by: process.started_by || "unknown",
      created_at: process.created_at
    };
  }

  // ---------- Neue Prozesse ohne Neuladen der Seite ----------
  // Der Agent startet selbst Prozesse (z. B. Einkauf fehlender Rohstoffe),
  // ebenso Bestellportal und E-Mail. /processes/activity nennt alle Prozesse:
  // Unbekannte kommen in die Liste, dazu erscheint eine Karte zum Öffnen.

  async function addNewProcesses(states) {
    const isKnown = id => processes.some(p => p.id === id);
    if (Object.keys(states || {}).every(isKnown)) return;

    const data = await apiRequest("/processes");
    const fresh = (data || []).map(toProcess).filter(p => !isKnown(p.id));
    if (!fresh.length) return;

    fresh.forEach(p => (seenCounts[p.id] = 0));        // alle Nachrichten sind neu (rote Zahl)
    processes = [...fresh, ...processes];
    renderProcesses();
    checkUnread();
    fresh.filter(p => p.started_by === "agent" || p.started_by === "request").forEach(showNewProcess);
  }

  function showNewProcess(process) {
    let stack = root.querySelector("#newProcessCards");
    if (!stack) {
      stack = el("div");
      stack.id = "newProcessCards";
      stack.setAttribute("role", "status");
      stack.style.cssText = "position:absolute; top:96px; right:20px; z-index:20; display:flex; flex-direction:column; gap:10px; width:320px; max-width:80%;";
      root.appendChild(stack);
    }

    const started = startedInfo(process);
    const card = el("div");
    card.style.cssText = "padding:14px 16px; border-radius:14px; background:#fff; border:1px solid #c7d2fe; box-shadow:0 12px 32px rgba(15,23,42,.18); animation:aip-in .25s ease;";
    const head = el("div", null, `${started.emoji} ${process.started_by === "agent" ? CONFIG.AGENT_NAME + " hat einen Prozess gestartet" : "Neue Anfrage"}`);
    head.style.cssText = "font-size:12px; color:#64748b;";
    const name = el("div", null, process.name);
    name.style.cssText = "margin:4px 0 10px; font-size:15px; font-weight:600; color:#0f172a;";

    const close = () => { clearTimeout(timer); card.remove(); };
    const open = button("", "Öffnen");
    open.style.cssText = "padding:7px 14px; border:0; border-radius:9px; background:#3b5bfd; color:#fff; font-weight:600; cursor:pointer;";
    open.addEventListener("click", () => { close(); selectProcess(process.id); });
    const later = button("", "Später");
    later.style.cssText = "padding:7px 14px; margin-left:8px; border:0; border-radius:9px; background:#f1f5f9; color:#334155; cursor:pointer;";
    later.addEventListener("click", close);

    card.append(head, name, open, later);
    stack.appendChild(card);
    const timer = setTimeout(close, CONFIG.NEW_PROCESS_CARD_MS);
  }

  async function loadProcesses() {

    activeList.textContent = "Lade Prozesse …";
    inactiveList.innerHTML = "";

    try {

      const data = await apiRequest("/processes");

      processes = (data || []).map(toProcess);

      renderProcesses();

      if (processes.length > 0) {

        const stillExists = processes.some(p => p.id === activeProcessId);

        await selectProcess(stillExists ? activeProcessId : processes[0].id);

      } else {

        activeProcessId = null;
        stopActivityPolling();

        processIdChip.hidden = true;
        autonomyChip.hidden = true;
        originChip().hidden = true;
        statusButton.textContent = "Kein Status";
        statusButton.className = "status-pill";
        statusButton.disabled = true;

        messageList.innerHTML = "";
        messageList.appendChild(emptyState("Keine Prozesse vorhanden", "Erstelle deinen ersten Prozess."));
        renderedSignature = "";

        setChatLocked(true);
      }

      startUnreadPolling();

    } catch (error) {

      console.error("Fehler beim Laden:", error);

      activeList.textContent = "Prozesse konnten nicht geladen werden.";
      setAgentState("offline");

      showMessage("Backend-Fehler: " + error.message);
    }
  }

  // =====================================================
  // PROZESSE DARSTELLEN
  // =====================================================

  // Filter "Wer hat gestartet" unter der Suche (vom Skript erzeugt, die
  // HTML-Vorlage muss dafür nicht geändert werden)
  function renderOriginFilter() {
    let bar = root.querySelector("#originFilter");
    if (!bar) {
      bar = el("div", "origin-filter");
      bar.id = "originFilter";
      searchInput.closest("label").after(bar);
    }
    bar.innerHTML = "";
    const counts = {};
    processes.forEach(p => (counts[p.started_by] = (counts[p.started_by] || 0) + 1));
    [["", "Alle", processes.length], ["agent", "🤖 Autonom"], ["human", "👤 Mitarbeiter"], ["request", "📨 Anfrage"]]
      .forEach(([key, label, total]) => {
        const n = total ?? counts[key] ?? 0;
        if (key && !n && originFilter !== key) return;   // keine leeren Filter
        const b = button("origin-chip" + (originFilter === key ? " is-active" : ""));
        b.append(label, el("span", "origin-count", String(n)));
        b.title = key ? STARTED_BY[key].title : "Alle Prozesse";
        b.addEventListener("click", () => {
          originFilter = originFilter === key ? "" : key;
          renderProcesses();
        });
        bar.appendChild(b);
      });
  }

  function originChip() {
    let chip = root.querySelector("#originChip");
    if (!chip) {
      chip = el("span", "chip chip-origin");
      chip.id = "originChip";
      chip.hidden = true;
      autonomyChip.after(chip);
    }
    return chip;
  }

  function renderProcesses() {

    const q = searchQuery.trim().toLowerCase();

    const matches = p =>
      (!originFilter || p.started_by === originFilter) &&
      (!q ||
      [p.name, p.description, formatProcessId(p.id), startedInfo(p).label].some(v =>
        (v || "").toLowerCase().includes(q)
      ));
    renderOriginFilter();

    const visible = processes.filter(matches);
    const activeProcesses = visible.filter(p => p.status === "ACTIVE");
    const inactiveProcesses = visible.filter(p => p.status !== "ACTIVE");

    fillList(activeList, activeProcesses, q ? "Keine Treffer." : "Keine aktiven Prozesse.");
    fillList(inactiveList, inactiveProcesses, q ? "Keine Treffer." : "Keine inaktiven Prozesse.");

    activeCount.textContent = activeProcesses.length;
    inactiveCount.textContent = inactiveProcesses.length;
  }

  function fillList(container, items, emptyText) {
    container.innerHTML = "";
    if (items.length === 0) {
      container.appendChild(el("div", "empty-list", emptyText));
      return;
    }
    items.forEach(process => container.appendChild(createProcessButton(process)));
  }

  function createProcessButton(process) {

    const visual = processVisual(process);
    const isInactive = process.status !== "ACTIVE";

    const item = button(
      "process-item" +
      (process.id === activeProcessId ? " selected" : "") +
      (isInactive ? " is-inactive" : "")
    );
    item.title = `${process.name} (${process.status} · ${process.autonomy_level} · ${startedInfo(process).title})`;

    const iconBox = el("span", `p-icon c-${visual.color}`);
    iconBox.innerHTML = icon(visual.icon);

    const body = el("span", "p-body");
    const sub = el("span", "p-sub");
    const started = startedInfo(process);
    if (process.started_by !== "unknown") {
      const originBadge = el("span", "p-origin o-" + process.started_by, `${started.emoji} ${started.label}`);
      originBadge.title = started.title;
      sub.append(originBadge, " ");
    }
    sub.append([process.description, formatProcessId(process.id)].filter(Boolean).join(" · "));
    body.append(el("span", "p-name", process.name), sub);

    const meta = el("span", "p-meta");
    const date = parseDate(process.created_at);
    meta.appendChild(el("span", "p-date", date ? formatShortDate(date) : ""));

    // Zustand: Spinner = arbeitet / wartet auf E-Mail, Uhr = wartet auf dich
    const indicator = stateIndicator(process.id);
    const badges = el("span");
    badges.style.cssText = "display:inline-flex; align-items:center; gap:6px;";
    if (indicator) badges.appendChild(indicator);

    const count = unread[process.id] || 0;
    if (count > 0) {
      const badge = el("span", "badge-unread", count > 9 ? "9+" : String(count));
      badge.title = `${count} neue Nachricht${count === 1 ? "" : "en"} von ${CONFIG.AGENT_NAME}`;
      badges.appendChild(badge);
    } else {
      badges.appendChild(el("span", "badge-level", process.autonomy_level));
    }
    meta.appendChild(badges);

    // Kleiner roter Mülleimer: Prozess mit allen Daten löschen.
    // Kein <button> im <button>, daher ein span mit Tastaturbedienung.
    const trash = el("span", "p-delete");
    trash.innerHTML = icon("trash");
    trash.setAttribute("role", "button");
    trash.tabIndex = 0;
    trash.title = "Prozess löschen";
    trash.style.cssText = "display:inline-flex; width:14px; height:14px; color:#dc2626; opacity:.65; cursor:pointer; flex:none;";
    trash.addEventListener("mouseenter", () => (trash.style.opacity = "1"));
    trash.addEventListener("mouseleave", () => (trash.style.opacity = ".65"));
    const onDelete = event => {
      event.stopPropagation();          // nicht den Prozess auswählen
      event.preventDefault();
      deleteProcess(process);
    };
    trash.addEventListener("click", onDelete);
    trash.addEventListener("keydown", event => {
      if (event.key === "Enter" || event.key === " ") onDelete(event);
    });
    badges.appendChild(trash);

    item.append(iconBox, body, meta);
    item.addEventListener("click", () => selectProcess(process.id));

    return item;
  }

  // =====================================================
  // PROZESS AUSWÄHLEN
  // =====================================================

  async function selectProcess(id) {

    if (typeof dash !== "undefined" && dash.open && dash.processId !== id) closeDashboard();

    if (recorder) await stopRecording(false);
    if (call.active && call.processId !== id) endCall();

    activeProcessId = id;

    // Laufendes Polling des vorherigen Prozesses beenden
    stopActivityPolling();

    const process = processes.find(p => p.id === id);

    if (!process) return;

    unread[id] = 0;
    renderHeader(process);
    renderQuickReplies(null);
    if (!logPanel.hidden) loadLog();
    renderProcesses();

    setChatLocked(true);
    input.placeholder = "Lade Nachrichten …";

    messageList.innerHTML = "";
    messageList.appendChild(emptyState("", "Lade Nachrichten …"));
    renderedSignature = "";

    await loadMessages(id);

    if (activeProcessId === id) {
      input.placeholder = `Nachricht an ${CONFIG.AGENT_NAME} schreiben …`;
      // Prüft, ob noch ein Lauf aktiv ist; gibt sonst das Eingabefeld frei
      startActivityPolling(id);
    }
  }

  function renderHeader(process) {

    processIdChip.innerHTML = "";
    processIdChip.append("Prozess-ID: ", el("strong", null, formatProcessId(process.id)));
    processIdChip.title = process.name;
    processIdChip.hidden = false;

    const level = (process.autonomy_level || "L1").toUpperCase();
    autonomyChip.textContent = `Autonomie ${level} · ${AUTONOMY[level] || ""}`;
    autonomyChip.className = "chip chip-autonomy lvl-" + level.toLowerCase();
    autonomyChip.hidden = false;

    const started = startedInfo(process);
    const chip = originChip();
    chip.textContent = `${started.emoji} ${started.label}`;
    chip.title = started.title;
    chip.className = "chip chip-origin o-" + (process.started_by || "unknown");
    chip.hidden = process.started_by === "unknown" || !process.started_by;

    renderProcessStatus(process);
  }

  // =====================================================
  // NACHRICHTEN LADEN
  // =====================================================

  async function loadMessages(processId) {

    try {

      const messages = await apiRequest(`/processes/${processId}/messages`);

      // Verhindert, dass Nachrichten eines alten Prozesses
      // nach einem schnellen Prozesswechsel angezeigt werden.
      if (activeProcessId !== processId) return;

      renderMessages(messages, true);

    } catch (error) {

      console.error("Fehler beim Laden der Nachrichten:", error);

      if (activeProcessId === processId) {
        messageList.innerHTML = "";
        messageList.appendChild(emptyState("Fehler", "Nachrichten konnten nicht geladen werden."));
        showMessage("Nachrichten konnten nicht geladen werden: " + error.message);
      }
    }
  }

  // Rendert nur neu, wenn sich etwas geändert hat (kein Flackern beim Polling)
  async function refreshMessagesIfChanged(processId) {

    const messages = await apiRequest(`/processes/${processId}/messages`);

    if (activeProcessId !== processId) return;

    renderMessages(messages, false);
  }

  function signatureOf(raw) {
    const json = JSON.stringify(raw || []);
    return (raw || []).length + ":" + hashString(json);
  }

  // Unterstützt optionale Felder direkt an der Nachricht, in "metadata"
  // oder als JSON-String im content (siehe Datenformat in der Antwort).
  function normalizeMessage(raw) {

    let meta = raw.metadata || raw.meta || null;

    if (typeof meta === "string") {
      try { meta = JSON.parse(meta); } catch (e) { meta = null; }
    }

    let content = raw.content === undefined || raw.content === null ? "" : String(raw.content);

    if (!meta && /^\s*\{[\s\S]*\}\s*$/.test(content)) {
      try {
        const parsed = JSON.parse(content);
        if (parsed && (parsed.steps || parsed.approval || parsed.type || parsed.requires_approval)) {
          meta = parsed;
          content = parsed.text || parsed.content || parsed.message || "";
        }
      } catch (e) { /* normaler Text */ }
    }

    meta = meta || {};
    const get = key => (raw[key] !== undefined && raw[key] !== null ? raw[key] : meta[key]);

    let approval = get("approval");
    if (!approval && (get("requires_approval") || get("type") === "approval")) {
      approval = { status: "pending" };
    }
    if (approval && typeof approval !== "object") {
      approval = { status: String(approval) };
    }

    // Freigabe-Anfrage nur als Text (z. B. 'Reply with "approve", "reject" or "cancel".')
    if (!approval && raw.role !== "user") {
      const parsed = parseApprovalText(content);
      if (parsed) {
        approval = {
          status: "pending", parsed, approveText: parsed.approveWord,
          rejectText: parsed.rejectWord || parsed.cancelWord, cancelText: parsed.cancelWord
        };
      }
    }

    const audioUrl = get("audio_url");

    return {
      id: raw.id,
      role: raw.role === "user" ? "user" : "assistant",
      content,
      date: parseDate(raw.created_at || raw.timestamp),
      type: get("type") || (audioUrl ? "audio" : "text"),
      steps: Array.isArray(get("steps")) ? get("steps") : null,
      confidence: get("confidence"),
      approval,
      audioUrl,
      duration: get("duration"),
      speech: get("speech")
    };
  }

  function parseApprovalText(text) {

    const match = String(text || "").match(CONFIG.APPROVAL_TEXT_PATTERN);
    if (!match) return null;

    // Alle Antworten, die der Agent in der "Reply with …"-Zeile anbietet
    const offered = (match[0].match(/["“„'‚][^"”“'‘]+["”“'‘]/g) || []).map(w => w.slice(1, -1).trim());
    const offers = word => offered.find(w => w.toLowerCase().startsWith(word)) || null;
    const first = match[1].trim();
    const last = match[2].trim();

    const result = {
      // Kein Button "Approve", wenn es nichts freizugeben gibt: kein gültiger Vorschlag
      // ("change: ...") oder eine Rückfrage ohne Auswahlliste ("item_code: <value>")
      approveWord: /^change|<\w+>/i.test(first) ? null : first,
      changeWord: offers("change"),
      rejectWord: offers("reject"),
      cancelWord: /^reject/i.test(last) ? null : last,
      title: null,
      risk: null,
      votes: null,
      items: [],
      notes: []
    };

    String(text).split(/\r?\n/).map(l => l.trim()).filter(Boolean).forEach(line => {

      let m;

      if (CONFIG.APPROVAL_TEXT_PATTERN.test(line)) return;               // "Reply with …"-Zeile

      if ((m = line.match(/^(?:step|schritt)\s*:\s*(.+)$/i))) {
        result.title = m[1];
      } else if ((m = line.match(/^[-*•]\s*(.+)$/))) {
        result.items.push(m[1]);
      } else if ((m = line.match(/^(?:proposal|vorschlag)\s*(?:\((\d+)\s*\/\s*(\d+)[^)]*\))?\s*:?\s*$/i))) {
        if (m[1]) result.votes = [Number(m[1]), Number(m[2])];
      } else {
        const risk = line.match(/(?:risk|risiko)\s*:\s*([^.\n]+)\.?/i);
        if (risk) result.risk = risk[1].trim();
        const rest = line.replace(/(?:risk|risiko)\s*:\s*[^.\n]+\.?/i, "").trim();
        if (rest) result.notes.push(rest);
      }
    });

    return result;
  }

  function doctypeForDocName(name) {
    const prefix = Object.keys(CONFIG.DOC_PREFIXES)
      .sort((a, b) => b.length - a.length)
      .find(p => String(name).toUpperCase().startsWith(p + "-"));
    return prefix ? CONFIG.DOC_PREFIXES[prefix] : null;
  }

  function msgKey(message) {
    const id = message.id !== undefined && message.id !== null
      ? message.id
      : (message.date ? message.date.getTime() : "") + "-" + hashString(message.content);
    return activeProcessId + ":" + id;
  }

  function voiceKey(processId, text) {
    return processId + "|" + String(text || "").trim();
  }

  function renderMessages(rawMessages, force) {

    const raw = rawMessages || [];
    const signature = signatureOf(raw);

    if (!force && signature === renderedSignature) return false;

    const stick = force || isNearBottom();

    renderedSignature = signature;
    currentRawMessages = raw;

    const messages = raw.map(normalizeMessage);

    messageList.innerHTML = "";

    if (messages.length === 0) {
      messageList.appendChild(
        emptyState("Noch keine Nachrichten", `Schreib ${CONFIG.AGENT_NAME}, was erledigt werden soll.`)
      );
    }

    let lastDay = null;

    messages.forEach((message, index) => {

      if (message.date) {
        const label = dayLabel(message.date);
        if (label !== lastDay) {
          messageList.appendChild(el("div", "day-divider", label));
          lastDay = label;
        }
      }

      messageList.appendChild(renderChatMessage(message, index, messages));
    });

    markSeen(activeProcessId, raw);
    callOnMessages(messages);

    if (stick) scrollToBottom();

    return true;
  }

  function emptyState(title, text) {
    const box = el("div", "empty-state");
    if (title) box.appendChild(el("strong", null, title));
    box.appendChild(el("span", null, text));
    return box;
  }

  // =====================================================
  // NACHRICHT DARSTELLEN
  // =====================================================

  function renderChatMessage(message, index, messages) {

    const isUser = message.role === "user";
    const row = el("div", "msg-row " + (isUser ? "from-user" : "from-agent"));
    const col = el("div", "msg-col");

    const voice = isUser ? voiceNotes.get(voiceKey(activeProcessId, message.content)) : null;
    const isVoice = Boolean(voice) || message.type === "audio";

    let bubble;

    if (isVoice) {
      bubble = renderVoiceBubble(message, voice);
    } else if (!isUser && (message.steps || message.approval)) {
      bubble = renderPlanCard(message, index, messages);
    } else {
      bubble = el("div", "bubble");
      bubble.appendChild(renderRichText(message.content));
    }

    col.appendChild(bubble);

    const meta = el("div", "msg-meta");
    if (isVoice && message.content) meta.appendChild(el("span", "transcript", `„${message.content}“`));
    if (message.date) meta.appendChild(el("span", null, formatTime(message.date)));

    if (meta.childNodes.length) {
      col.appendChild(meta);
      row.classList.add("has-meta");
    }

    if (!isUser) row.appendChild(avatarImg("msg-avatar"));
    row.appendChild(col);

    return row;
  }

  // **fett** und `code` – alles andere bleibt reiner Text (kein innerHTML)
  function renderRichText(text) {

    const p = el("p", "msg-text");
    const parts = String(text || "").split(/(\*\*[^*]+\*\*|`[^`]+`)/g);

    parts.forEach(part => {
      if (/^\*\*[^*]+\*\*$/.test(part)) {
        p.appendChild(el("strong", null, part.slice(2, -2)));
      } else if (/^`[^`]+`$/.test(part)) {
        p.appendChild(el("code", null, part.slice(1, -1)));
      } else if (part) {
        p.appendChild(document.createTextNode(part));
      }
    });

    return p;
  }

  // ---------- Plan-Karte (Schritte, Confidence, Freigabe) ----------

  function renderPlanCard(message, index, messages) {

    if (message.approval && message.approval.parsed) {
      return renderDecisionCard(message, index, messages);
    }

    const card = el("div", "bubble plan-card");

    if (message.content) card.appendChild(renderRichText(message.content));
    if (message.steps && message.steps.length) card.appendChild(renderSteps(message.steps));

    const confidence = normalizeConfidence(message.confidence);
    if (confidence !== null) card.appendChild(renderConfidence(confidence));

    if (message.approval) card.appendChild(renderApproval(message, index, messages));

    return card;
  }

  function normalizeStepStatus(status) {
    const s = String(status || "").toLowerCase();
    if (/^(done|completed?|success|ok|erledigt|finished)$/.test(s)) return "done";
    if (/^(running|in_progress|active|working|läuft)$/.test(s)) return "running";
    if (/(wait|approval|freigabe|review|blocked)/.test(s)) return "waiting";
    if (/^(failed|error|fehler|cancel+ed|rejected)$/.test(s)) return "failed";
    return "pending";
  }

  const STEP_ICON = {
    done: () => icon("check"),
    failed: () => icon("x"),
    waiting: () => "!",
    running: () => '<span class="spinner"></span>',
    pending: () => ""
  };

  function renderSteps(steps) {

    const list = el("ul", "step-list");

    steps.forEach(rawStep => {

      const step = typeof rawStep === "string" ? { label: rawStep, status: "done" } : rawStep || {};
      const status = normalizeStepStatus(step.status);
      const li = el("li", "step st-" + status);

      const iconBox = el("span", "step-icon");
      iconBox.innerHTML = STEP_ICON[status]();

      li.append(iconBox, el("span", "step-label", step.label || step.title || step.text || ""));

      const ref = step.ref || step.docname;
      const docText = [step.doctype, ref].filter(Boolean).join(" · ");

      if (docText) {
        let tag;
        if (CONFIG.ERP_LINKS && step.doctype && ref) {
          tag = el("a", "step-doc", docText);
          tag.href = `/app/${slugDoctype(step.doctype)}/${encodeURIComponent(ref)}`;
          tag.target = "_blank";
          tag.rel = "noopener";
        } else {
          tag = el("span", "step-doc", docText);
        }
        li.appendChild(tag);
      }

      list.appendChild(li);
    });

    return list;
  }

  function normalizeConfidence(value) {
    if (value === undefined || value === null || value === "") return null;
    let n = Number(value);
    if (isNaN(n)) return null;
    if (n <= 1) n *= 100;
    return Math.round(Math.min(100, Math.max(0, n)));
  }

  function renderConfidence(value, label = "Confidence", valueText = value + " %") {

    const wrap = el("div", "confidence");
    const bar = el("div", "conf-bar");
    const fill = el("div", "conf-fill " + (value >= 80 ? "high" : value >= 50 ? "mid" : "low"));

    fill.style.width = value + "%";
    bar.appendChild(fill);

    wrap.append(el("span", "conf-label", label), bar, el("span", "conf-value", valueText));
    return wrap;
  }

  function approvalState(message, index, messages) {

    const local = decisions[msgKey(message)];
    if (local) return local;

    const status = String(message.approval.status || "pending").toLowerCase();
    if (status !== "pending") return status;

    // Im Message-Modus gilt die nächste Nutzernachricht als Antwort
    const reply = messages.slice(index + 1).find(m => m.role === "user");
    if (!reply) return "pending";

    const answer = reply.content.trim().toLowerCase();
    const approveWord = (message.approval.approveText || CONFIG.APPROVE_TEXT).toLowerCase();

    // Nur eindeutige Antworten: "ja, aber 50 kg" ist keine Freigabe (services/review_answer.py)
    if (/^(bitte |nein,? )?(change|adjust|edit|änder|anpass|korrektur|korrigier)/.test(answer)) return "changed";
    if (answer === approveWord || (/^(approve|approved|ja|ok|freigeben|freigegeben|✅)/.test(answer) && isPlainAnswer(answer))) return "approved";
    if (/^(cancel|abbrechen|abbruch|abort)\b/.test(answer) || /^stopp?[.!]?$/.test(answer)) return "cancelled";
    if (/^(reject|abgelehnt|ablehnen|❌)/.test(answer) || (/^nein\b/.test(answer) && isPlainAnswer(answer))) return "rejected";
    return "answered";
  }

  // Keine Zahl und keine Einschränkung: "ja, mach das" ja, "ja, aber nur 10 kg" nein
  function isPlainAnswer(text) {
    return !/\d/.test(text)
      && !/(^|[^a-zäöüß])(aber|nur|statt|stattdessen|sondern|nicht|kein\w*|ohne|lieber|erst|but|only|instead|not|don't)(?![a-zäöüß])/i.test(text);
  }

  function renderApproval(message, index, messages) {

    const wrap = el("div", "approval");
    const state = approvalState(message, index, messages);

    if (message.approval.question) {
      wrap.appendChild(el("p", "approval-q", message.approval.question));
    }

    if (state === "pending") {

      const actions = el("div", "approval-actions");
      const approve = button("btn btn-primary");
      approve.innerHTML = icon("check");
      approve.append(CONFIG.APPROVE_LABEL);
      approve.title = CONFIG.APPROVE_HINT;
      const change = button("btn btn-soft", CONFIG.CHANGE_LABEL);
      change.title = CONFIG.CHANGE_HINT;
      const reject = button("btn btn-danger-soft");
      reject.innerHTML = icon("x");
      reject.append(CONFIG.REJECT_LABEL);
      reject.title = CONFIG.REJECT_HINT;
      const cancel = button("btn btn-soft", CONFIG.CANCEL_LABEL);
      cancel.title = CONFIG.CANCEL_HINT;

      approve.addEventListener("click", () => decideApproval(message, "approve"));
      reject.addEventListener("click", () => decideApproval(message, "reject"));
      cancel.addEventListener("click", () => decideApproval(message, "cancel"));
      change.addEventListener("click", () => {
        if (chatLocked) return;
        input.value = CONFIG.CHANGE_TEXT;
        autoGrow();
        input.focus();
        input.setSelectionRange(input.value.length, input.value.length);
      });

      // Bei Text-Anfragen nur die Antworten, die der Agent in der Nachricht anbietet
      const offer = message.approval.parsed || { approveWord: true, changeWord: true, rejectWord: true, cancelWord: true };
      if (offer.approveWord) actions.append(approve);
      if (offer.changeWord) actions.append(change);
      if (offer.rejectWord) actions.append(reject);
      if (offer.cancelWord) actions.append(cancel);
      wrap.appendChild(actions);

    } else {

      const labels = {
        approve: ["ok", "Freigegeben"],
        approved: ["ok", "Freigegeben"],
        changed: ["info", "Änderung verlangt"],
        reject: ["no", "Abgelehnt"],
        rejected: ["no", "Abgelehnt"],
        cancel: ["no", "Abgebrochen"],
        cancelled: ["no", "Abgebrochen"],
        answered: ["info", "Beantwortet"]
      };
      const [cls, label] = labels[state] || ["info", state];

      const chip = el("span", "decision-chip " + cls);
      chip.innerHTML = icon(cls === "no" ? "x" : "check");
      chip.appendChild(document.createTextNode(label));
      wrap.appendChild(chip);
    }

    return wrap;
  }

  function renderDecisionCard(message, index, messages) {

    const info = message.approval.parsed;
    const state = approvalState(message, index, messages);
    const card = el("div", "bubble plan-card decision-card" + (state === "pending" ? "" : " is-done"));

    const head = el("div", "dc-head");
    const badge = el("span", "dc-badge");
    badge.innerHTML = icon("alert");
    badge.append(state === "pending" ? "Freigabe erforderlich" : "Freigabe-Anfrage");
    head.appendChild(badge);
    if (info.risk) head.appendChild(el("span", "dc-risk", "Risiko: " + info.risk));
    card.appendChild(head);

    if (info.title) card.appendChild(el("p", "dc-title", info.title));
    info.notes.forEach(note => card.appendChild(el("p", "dc-note", note)));

    if (info.items.length || info.votes) {

      const box = el("div", "dc-proposal");
      const boxHead = el("div", "dc-proposal-head");
      boxHead.appendChild(el("span", null, "Vorschlag"));
      if (info.votes) boxHead.appendChild(el("span", null, `${info.votes[0]}/${info.votes[1]} Votes`));
      box.appendChild(boxHead);

      info.items.forEach(item => {
        const row = el("div", "dc-item");
        const kv = item.match(/^([^:]{1,30}):\s*(.+)$/);

        if (kv) {
          row.appendChild(el("span", "dc-key", kv[1]));
          const docName = kv[2].trim();
          const doctype = CONFIG.ERP_LINKS ? doctypeForDocName(docName) : null;
          if (doctype) {
            const link = el("a", "dc-val", docName);
            link.href = `/app/${slugDoctype(doctype)}/${encodeURIComponent(docName)}`;
            link.target = "_blank";
            link.rel = "noopener";
            link.title = `${doctype} in ERPNext öffnen`;
            row.appendChild(link);
          } else {
            row.appendChild(el("span", "dc-val", docName));
          }
        } else {
          row.appendChild(el("span", "dc-val", item));
        }
        box.appendChild(row);
      });

      card.appendChild(box);
    }

    if (info.votes && info.votes[1] > 0) {
      card.appendChild(
        renderConfidence(Math.round((info.votes[0] / info.votes[1]) * 100), "Zustimmung", `${info.votes[0]}/${info.votes[1]}`)
      );
    }

    card.appendChild(renderApproval(message, index, messages));
    return card;
  }

  async function decideApproval(message, decision) {

    if (isSending || !activeProcessId) return;

    const key = msgKey(message);
    const processId = activeProcessId;
    let ok = false;

    decisions[key] = decision;
    renderMessages(currentRawMessages, true);

    if (CONFIG.APPROVAL_MODE === "endpoint" && message.approval && message.approval.id != null) {

      isSending = true;
      setChatLocked(true);

      try {
        await apiRequest(
          `/processes/${processId}/approvals/${encodeURIComponent(message.approval.id)}`,
          { method: "POST", body: JSON.stringify({ decision }) }
        );
        ok = true;
      } catch (error) {
        showMessage("Entscheidung konnte nicht gesendet werden: " + error.message);
      } finally {
        isSending = false;
      }

      if (activeProcessId === processId) {
        if (ok) {
          await refreshMessagesIfChanged(processId).catch(() => {});
          startActivityPolling(processId);
        } else {
          setChatLocked(false);
        }
      }

    } else {
      const approval = message.approval || {};
      ok = await sendText({
        approve: approval.approveText || CONFIG.APPROVE_TEXT,
        reject: approval.rejectText || CONFIG.REJECT_TEXT,
        cancel: approval.cancelText || CONFIG.CANCEL_TEXT
      }[decision]);
    }

    if (!ok) {
      delete decisions[key];
      if (activeProcessId === processId) renderMessages(currentRawMessages, true);
    }
  }

  // ---------- Sprachnachricht ----------

  function pseudoPeaks(seed, n) {
    let x = hashString(String(seed)) || 1;
    const out = [];
    for (let i = 0; i < n; i++) {
      x = (x * 1103515245 + 12345) & 0x7fffffff;
      out.push(0.25 + (x % 1000) / 1333);
    }
    return out;
  }

  function resamplePeaks(values, n) {
    if (!values.length) return pseudoPeaks(Date.now(), n);
    const out = [];
    const size = values.length / n;
    for (let i = 0; i < n; i++) {
      const chunk = values.slice(Math.floor(i * size), Math.max(Math.floor((i + 1) * size), Math.floor(i * size) + 1));
      out.push(chunk.reduce((a, b) => a + b, 0) / chunk.length);
    }
    const max = Math.max(...out) || 1;
    return out.map(v => Math.max(0.15, v / max));
  }

  function renderVoiceBubble(message, voice) {

    const bubble = el("div", "bubble voice");
    const play = button("voice-play");
    play.innerHTML = icon("play");

    const wave = el("div", "voice-wave");
    const bars = (voice ? voice.peaks : pseudoPeaks(message.content || message.id, 28)).map(p => {
      const bar = el("span");
      bar.style.height = Math.round(Math.max(0.15, p) * 100) + "%";
      wave.appendChild(bar);
      return bar;
    });

    const knownDuration = voice ? voice.duration : Number(message.duration) || 0;
    const time = el("span", "voice-time", formatDuration(knownDuration));
    const src = voice ? voice.url : message.audioUrl ? resolveUrl(message.audioUrl) : null;

    if (src) {

      const audio = new Audio(src);
      const total = () => knownDuration || (isFinite(audio.duration) ? audio.duration : 1);

      const reset = () => {
        play.innerHTML = icon("play");
        bars.forEach(b => b.classList.remove("played"));
        time.textContent = formatDuration(total());
      };

      play.addEventListener("click", () => {
        if (audio.paused) {
          if (currentAudio && currentAudio !== audio) currentAudio.pause();
          currentAudio = audio;
          audio.play().catch(() => toast("Audio konnte nicht abgespielt werden.", "error"));
        } else {
          audio.pause();
        }
      });

      audio.addEventListener("play", () => (play.innerHTML = icon("pause")));
      audio.addEventListener("pause", () => (play.innerHTML = icon("play")));
      audio.addEventListener("ended", reset);
      audio.addEventListener("loadedmetadata", () => {
        if (!knownDuration && isFinite(audio.duration)) time.textContent = formatDuration(audio.duration);
      });
      audio.addEventListener("timeupdate", () => {
        const ratio = audio.currentTime / total();
        bars.forEach((b, i) => b.classList.toggle("played", i / bars.length <= ratio));
        time.textContent = formatDuration(audio.currentTime);
      });

    } else {
      play.disabled = true;
      play.title = "Audio nicht mehr verfügbar (nur in dieser Sitzung gespeichert)";
    }

    bubble.append(play, wave, time);
    return bubble;
  }

  // =====================================================
  // NACHRICHT SENDEN
  // =====================================================

  // Angemeldeter ERPNext-Nutzer (null = nicht angemeldet). Name und Rolle liest
  // das Backend selbst aus ERPNext (services/user_service.py).
  function currentUser() {
    const user = window.frappe && frappe.session && frappe.session.user;
    return user && user !== "Guest" ? user : null;
  }

  async function sendText(message, options = {}) {

    if (!message || !activeProcessId || isSending) return false;

    const processId = activeProcessId;

    isSending = true;
    setChatLocked(true);
    sendButton.classList.add("is-loading");
    renderQuickReplies(null);

    try {

      // Backend speichert die Nachricht und startet den Agenten
      // im Hintergrund; die Antwort kommt sofort zurück.
      await apiRequest(`/processes/${processId}/messages`, {
        method: "POST",
        body: JSON.stringify({ message, user: currentUser() })
      });

      if (options.clearInput) {
        input.value = "";
        autoGrow();
      }

      if (activeProcessId === processId) {
        await refreshMessagesIfChanged(processId);   // eigene Nachricht sofort zeigen
        scrollToBottom();
        startActivityPolling(processId);             // Fortschritt + neue Nachrichten
      }

      return true;

    } catch (error) {

      console.error("Fehler beim Senden:", error);
      showMessage("Nachricht konnte nicht gesendet werden: " + error.message);

      if (activeProcessId === processId) setChatLocked(false);

      return false;

    } finally {

      isSending = false;
      sendButton.classList.remove("is-loading");
    }
  }

  async function handleSubmit(event) {

    event.preventDefault();

    if (recorder) {
      await stopRecording(true);
      return;
    }

    const message = input.value.trim();
    if (!message) return;

    await sendText(message, { clearInput: true });
  }

  // =====================================================
  // LIVE-FORTSCHRITT DES AGENTEN + NEUE NACHRICHTEN
  // =====================================================

  function hideActivity() {
    activityEl.hidden = true;
    activityEl.innerHTML = "";
    activitySignature = "";
  }

  function stopActivityPolling() {
    if (activityTimer) clearInterval(activityTimer);
    activityTimer = null;
    hideActivity();
  }

  function renderActivity(activity) {

    if (!activity || !activity.running) {
      hideActivity();
      setAgentState("online");
      return;
    }

    setAgentState("working");
    call.activityText = activity.text || "";

    const signature = JSON.stringify([activity.text, activity.steps]);
    if (signature === activitySignature) return;

    const wasHidden = activityEl.hidden;
    const stick = isNearBottom();
    activitySignature = signature;

    const row = el("div", "msg-row from-agent");
    const col = el("div", "msg-col");
    const card = el("div", "bubble activity-card");

    const head = el("div", "activity-head");
    head.append(el("span", "spinner"), el("span", null, activity.text || `${CONFIG.AGENT_NAME} arbeitet …`));
    card.appendChild(head);

    if (Array.isArray(activity.steps) && activity.steps.length) {
      card.appendChild(renderSteps(activity.steps));
    } else {
      const dots = el("div", "typing");
      dots.append(el("span"), el("span"), el("span"));
      card.appendChild(dots);
    }

    col.appendChild(card);
    row.append(avatarImg("msg-avatar"), col);

    activityEl.innerHTML = "";
    activityEl.appendChild(row);
    activityEl.hidden = false;

    if (wasHidden || stick) scrollToBottom();
  }

  function startActivityPolling(processId) {

    stopActivityPolling();
    setChatLocked(true);

    let busy = false;
    let failures = 0;

    const tick = async () => {

      // Überlappende Abfragen vermeiden
      if (busy) return;
      busy = true;

      try {

        if (activeProcessId !== processId) {
          stopActivityPolling();
          return;
        }

        // Erst Status, dann Nachrichten: ist der Lauf fertig,
        // sind alle Nachrichten schon gespeichert.
        const activity = await apiRequest(`/processes/${processId}/activity`);

        await refreshMessagesIfChanged(processId);

        if (activeProcessId !== processId) return;

        failures = 0;
        renderActivity(activity);

        if (!activity || !activity.running) {
          stopActivityPolling();
          setChatLocked(false);
          // Agent wartet auf Ware / Rechnung -> Buttons "Ware ist da" / "Abbrechen"
          renderQuickReplies(activity && activity.waiting);
          pollListStates();             // hat der Lauf selbst einen Prozess gestartet?
          if (!logPanel.hidden) loadLog();
          if (call.active) callMaybeListen();
          else input.focus();
        }

      } catch (error) {

        console.error("Fehler beim Abrufen des Fortschritts:", error);

        if (++failures >= 3 && activeProcessId === processId) {
          setAgentState("offline");
        }

      } finally {
        busy = false;
      }
    };

    tick();
    activityTimer = setInterval(tick, CONFIG.ACTIVITY_POLL_MS);
  }

  // =====================================================
  // STATUS
  // =====================================================

  function renderProcessStatus(process) {

    const status = normalizeStatus(process.status);
    const active = status === "ACTIVE";

    statusButton.textContent = active ? "Aktiv" : "Inaktiv";
    statusButton.className = "status-pill " + (active ? "is-active" : "is-inactive");
    statusButton.title = active ? "Klicken, um auf INACTIVE zu setzen" : "Klicken, um auf ACTIVE zu setzen";
    statusButton.disabled = false;
  }

  async function toggleProcessStatus() {

    if (isUpdatingStatus) return;

    const process = getActiveProcess();
    if (!process) return;

    const newStatus = process.status === "ACTIVE" ? "INACTIVE" : "ACTIVE";

    isUpdatingStatus = true;
    statusButton.disabled = true;
    statusButton.textContent = "Speichere …";

    try {

      const result = await apiRequest(`/processes/${process.id}/status`, {
        method: "PATCH",
        body: JSON.stringify({ status: newStatus })
      });

      // Status aus der Backend-Antwort übernehmen (= Stand in der DB)
      process.status = normalizeStatus((result && result.status) || newStatus);

      renderProcesses();

    } catch (error) {

      console.error("Fehler beim Ändern des Status:", error);
      showMessage("Status konnte nicht geändert werden: " + error.message);

    } finally {

      isUpdatingStatus = false;

      const current = getActiveProcess();
      if (current) renderProcessStatus(current);
    }
  }

  // =====================================================
  // PROZESS LÖSCHEN
  // DELETE /processes/{id}: löscht Chat, Agentenverlauf, Decision Log,
  // Belegzuordnung und Rechnungs-Mails in Supabase. Belege in ERPNext bleiben.
  // =====================================================

  async function deleteProcess(process) {

    const ok = confirm(
      `Prozess „${process.name}“ endgültig löschen?\n\n` +
      "Gelöscht werden der Chat, der Verlauf des Agenten, die Einträge im Decision Log " +
      "und die zugeordneten Rechnungs-Mails. Die Belege in ERPNext bleiben erhalten.\n\n" +
      "Das kann nicht rückgängig gemacht werden."
    );
    if (!ok) return;

    try {
      await apiRequest(`/processes/${process.id}`, { method: "DELETE" });
    } catch (error) {
      showMessage("Prozess konnte nicht gelöscht werden: " + error.message);
      return;
    }

    delete unread[process.id];
    delete procStates[process.id];
    delete seenCounts[process.id];
    saveSeen();

    if (activeProcessId === process.id) {
      if (call.active) endCall(true);
      stopActivityPolling();
      renderQuickReplies(null);
      activeProcessId = null;
    }

    toast(`Prozess „${process.name}“ gelöscht.`);
    await loadProcesses();
  }

  // =====================================================
  // NEUEN PROZESS ERSTELLEN
  // =====================================================

  function openCreateProcessDialog() {
    newProcessForm.reset();
    newProcessAutonomy.value = "L1";
    newProcessDialog.showModal();
    newProcessName.focus();
  }

  function closeCreateProcessDialog() {
    newProcessDialog.close();
  }

  async function createProcess(event) {

    event.preventDefault();

    const name = newProcessName.value.trim();

    if (!name) {
      newProcessName.focus();
      return;
    }

    const description = newProcessDescription.value.trim() || null;
    const autonomyLevel = newProcessAutonomy.value;

    submitNewProcess.disabled = true;
    submitNewProcess.textContent = "Erstelle …";

    try {

      const created = await apiRequest("/processes", {
        method: "POST",
        body: JSON.stringify({
          name,
          description,
          autonomy_level: autonomyLevel
        })
      });

      closeCreateProcessDialog();

      // Neuen Prozess direkt auswählen
      if (created && created.id !== undefined) {
        activeProcessId = String(created.id);
      }

      await loadProcesses();

      toast("Prozess erfolgreich erstellt.");

    } catch (error) {

      console.error("Fehler beim Erstellen:", error);
      showMessage("Prozess konnte nicht erstellt werden: " + error.message);

    } finally {

      submitNewProcess.disabled = false;
      submitNewProcess.textContent = "Erstellen";
    }
  }

  // =====================================================
  // AUDIO: SPRACHNACHRICHT AUFNEHMEN
  // Aufnahme (MediaRecorder) + Spracherkennung (Web Speech API).
  // An das Backend geht der erkannte Text; das Audio bleibt lokal abspielbar.
  // =====================================================

  async function startRecording() {

    if (recorder || chatLocked || !activeProcessId || call.active) return;

    const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;

    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia || !window.MediaRecorder) {
      toast("Mikrofon nicht verfügbar (Browser oder fehlendes HTTPS).", "error");
      return;
    }

    if (!SpeechRecognition) {
      toast("Spracherkennung wird von diesem Browser nicht unterstützt (Chrome/Edge nutzen).", "error");
      return;
    }

    try {
      recStream = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch (error) {
      toast("Kein Mikrofonzugriff: " + error.message, "error");
      return;
    }

    recChunks = [];
    peaks = [];
    transcript = "";
    recStart = Date.now();

    recorder = new MediaRecorder(recStream);
    recorder.addEventListener("dataavailable", e => {
      if (e.data && e.data.size) recChunks.push(e.data);
    });
    recorder.start();

    // Pegel für die Waveform
    const AudioCtx = window.AudioContext || window.webkitAudioContext;
    if (AudioCtx) {
      audioCtx = new AudioCtx();
      const analyser = audioCtx.createAnalyser();
      analyser.fftSize = 512;
      audioCtx.createMediaStreamSource(recStream).connect(analyser);
      const buffer = new Uint8Array(analyser.fftSize);
      peakTimer = setInterval(() => {
        analyser.getByteTimeDomainData(buffer);
        let max = 0;
        for (let i = 0; i < buffer.length; i++) max = Math.max(max, Math.abs(buffer[i] - 128));
        peaks.push(max / 128);
      }, 100);
    }

    // Live-Transkript
    recognition = new SpeechRecognition();
    recognition.lang = CONFIG.SPEECH_LANG;
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.onresult = event => {
      let text = "";
      for (let i = 0; i < event.results.length; i++) text += event.results[i][0].transcript;
      transcript = text.trim();
      recordingTranscript.textContent = transcript ? `„${transcript}“` : "Höre zu …";
    };
    recognition.onerror = event => console.warn("Spracherkennung:", event.error);
    try { recognition.start(); } catch (e) { /* läuft bereits */ }

    // UI
    input.hidden = true;
    recordingBar.hidden = false;
    recordingTranscript.textContent = "Höre zu …";
    recordingTime.textContent = "0:00";
    micButton.classList.add("recording");
    micButton.innerHTML = icon("stop");
    micButton.title = "Aufnahme beenden und senden";
    sendButton.disabled = false;
    micButton.disabled = false;

    recTimer = setInterval(() => {
      const seconds = (Date.now() - recStart) / 1000;
      recordingTime.textContent = formatDuration(seconds);
      if (seconds >= CONFIG.MAX_RECORDING_SEC) stopRecording(true);
    }, 250);
  }

  function cleanupRecording() {

    clearInterval(recTimer);
    clearInterval(peakTimer);

    if (recStream) recStream.getTracks().forEach(track => track.stop());
    if (audioCtx) audioCtx.close().catch(() => {});

    recorder = null;
    recStream = null;
    recognition = null;
    audioCtx = null;

    micButton.classList.remove("recording");
    micButton.innerHTML = icon("mic");
    micButton.title = "Sprachnachricht aufnehmen";
    recordingBar.hidden = true;
    input.hidden = false;

    setChatLocked(chatLocked);
  }

  async function stopRecording(send) {

    if (!recorder || recStopping) return;
    recStopping = true;

    const rec = recorder;
    const recog = recognition;
    const processId = activeProcessId;
    const duration = (Date.now() - recStart) / 1000;

    const stopped = new Promise(resolve => rec.addEventListener("stop", resolve, { once: true }));
    const recogEnded = recog
      ? new Promise(resolve => {
          recog.onend = resolve;
          setTimeout(resolve, 1500);
        })
      : Promise.resolve();

    try { if (rec.state !== "inactive") rec.stop(); } catch (e) { /* ignorieren */ }
    try { if (recog) (send ? recog.stop() : recog.abort()); } catch (e) { /* ignorieren */ }

    await Promise.all([stopped, recogEnded]);

    const chunks = recChunks;
    const mimeType = rec.mimeType || "audio/webm";
    const recordedPeaks = peaks.slice();

    cleanupRecording();
    recStopping = false;

    if (!send) return;

    const text = transcript.trim();

    if (!text) {
      toast("Keine Sprache erkannt – bitte nochmal versuchen oder tippen.", "error");
      return;
    }

    if (processId !== activeProcessId) return;

    voiceNotes.set(voiceKey(processId, text), {
      url: URL.createObjectURL(new Blob(chunks, { type: mimeType })),
      duration,
      peaks: resamplePeaks(recordedPeaks, 28)
    });

    await sendText(text);
  }

  // =====================================================
  // TELEFON-MODUS (Phase 1)
  // Zuhören (Web Speech API) -> Text in den Chat senden -> Antwort vorlesen
  // (speechSynthesis) -> wieder zuhören. Mikro ist aus, solange Erik spricht.
  // =====================================================

  const SpeechRec = window.SpeechRecognition || window.webkitSpeechRecognition;

  const YES_RE = /^(ja|jo|jawohl|klar|genau|approve|approved|yes|freigeben|gib (es |das )?frei|genehmig\w*|mach (das|es)|passt|okay|ok|einverstanden)\b/;
  const NO_RE = /^(nein|nee|no|reject|ablehnen|lieber nicht)\b/;
  const STOP_RE = /^(cancel|abbrechen|abbruch|stopp?)\b/;
  const CONFIRM_RE = /(bestätig|confirm)/;
  const HANGUP_RE = /^(auflegen|leg auf|tschüs+|ciao|anruf beenden|bye|ende)\b/;
  const FILLERS = ["Einen Moment.", "Alles klar, ich schaue nach.", "Okay, einen Moment bitte."];

  let voiceCache = null;
  if (window.speechSynthesis) {
    speechSynthesis.onvoiceschanged = () => (voiceCache = null);
  }

  let speakChain = Promise.resolve();

  function callBusy() {
    return isSending || activityTimer !== null;
  }

  function setCallState(state) {

    call.state = state;
    callOverlay.dataset.state = state;

    const labels = {
      listening: "Hört zu …",
      thinking: `${CONFIG.AGENT_NAME} denkt nach …`,
      speaking: `${CONFIG.AGENT_NAME} spricht …`,
      muted: "Stummgeschaltet"
    };
    callStatus.textContent = labels[state] || "";

    // Bei langen Läufen zwischendurch Bescheid geben
    if (state === "thinking") {
      if (!call.progressTimer) call.progressTimer = setTimeout(speakProgress, CONFIG.CALL_PROGRESS_MS);
    } else {
      clearTimeout(call.progressTimer);
      call.progressTimer = null;
    }
  }

  function speakProgress() {
    call.progressTimer = null;
    if (!call.active || call.state !== "thinking" || !callBusy()) return;
    speak(call.activityText ? `Ich bin noch dran: ${call.activityText}` : "Ich bin noch dran, einen Moment.");
  }

  async function startCall() {

    if (call.active) return;

    if (!activeProcessId) {
      toast("Bitte zuerst einen Prozess auswählen.");
      return;
    }

    if (!SpeechRec || !window.speechSynthesis) {
      toast("Telefonie braucht Chrome oder Edge (Spracherkennung + Sprachausgabe).", "error");
      return;
    }

    if (recorder) await stopRecording(false);

    const process = getActiveProcess();

    Object.assign(call, {
      active: true,
      processId: activeProcessId,
      muted: false,
      speaking: 0,
      hold: true,
      confirm: null,
      errors: 0,
      start: Date.now(),
      spoken: new Set(),
      activityText: ""
    });

    // Vorhandene Nachrichten nicht nochmal vorlesen
    currentRawMessages.map(normalizeMessage).forEach(m => {
      if (m.role !== "user") call.spoken.add(msgKey(m));
    });

    callProcessEl.textContent = process ? `${process.name} · ${formatProcessId(process.id)}` : "";
    callAgentLine.textContent = "";
    callUserLine.textContent = "";
    callMuteButton.innerHTML = icon("mic");
    callMuteButton.classList.remove("is-muted");
    callTimerEl.textContent = "0:00";
    callOverlay.hidden = false;
    callButton.classList.add("in-call");
    toggleLogPanel(false);

    call.timer = setInterval(() => {
      callTimerEl.textContent = formatDuration((Date.now() - call.start) / 1000);
    }, 1000);

    renderCallApproval();
    setCallState("speaking");

    const pending = findPendingApproval();
    let greeting = `Hallo, hier ist ${CONFIG.AGENT_NAME}.`;

    if (callBusy()) greeting += " Ich arbeite gerade noch an deiner Anfrage.";
    else if (pending) greeting += " Es wartet noch eine Freigabe. " + toSpeech(pending.message, pending.index, pending.messages);
    else greeting += " Was kann ich für dich tun?";

    await speak(greeting);

    call.hold = false;
    callMaybeListen();
  }

  function endCall(silent) {

    if (!call.active) return;

    call.active = false;
    stopListening();

    try { speechSynthesis.cancel(); } catch (e) { /* ignorieren */ }

    clearInterval(call.timer);
    clearTimeout(call.progressTimer);
    call.progressTimer = null;
    call.speaking = 0;
    call.confirm = null;
    call.hold = false;
    call.state = "idle";

    callOverlay.hidden = true;
    callOverlay.dataset.state = "idle";
    callButton.classList.remove("in-call");

    if (!silent) toast(`Anruf beendet · ${formatDuration((Date.now() - call.start) / 1000)}`);
  }

  function callMaybeListen() {

    if (!call.active || call.hold || call.speaking > 0) return;

    if (callBusy()) {
      setCallState("thinking");
      return;
    }

    if (call.muted) {
      setCallState("muted");
      return;
    }

    callListen();
  }

  function callListen() {

    if (call.recognition) return;

    setCallState("listening");

    const rec = new SpeechRec();
    rec.lang = CONFIG.SPEECH_LANG;
    rec.continuous = false;          // Browser beendet nach einer Sprechpause selbst
    rec.interimResults = true;
    rec.maxAlternatives = 1;

    let finalText = "";
    let interimText = "";

    rec.onresult = event => {
      finalText = "";
      interimText = "";
      for (let i = 0; i < event.results.length; i++) {
        const result = event.results[i];
        if (result.isFinal) finalText += result[0].transcript;
        else interimText += result[0].transcript;
      }
      const live = `${finalText} ${interimText}`.trim();
      if (live) callUserLine.textContent = `„${live}“`;
    };

    rec.onerror = event => {
      if (event.error === "not-allowed" || event.error === "service-not-allowed") {
        toast("Kein Mikrofonzugriff – Anruf beendet.", "error");
        endCall(true);
      } else if (event.error !== "no-speech" && event.error !== "aborted") {
        call.errors++;
        console.warn("Spracherkennung:", event.error);
      }
    };

    rec.onend = () => {

      if (call.recognition !== rec) return;      // bewusst gestoppt
      call.recognition = null;

      if (!call.active) return;

      const text = (finalText || interimText).trim();

      if (text) {
        call.errors = 0;
        handleUtterance(text);
        return;
      }

      if (call.errors > 8) {
        toast("Spracherkennung nicht erreichbar – Anruf beendet.", "error");
        endCall(true);
        return;
      }

      setTimeout(callMaybeListen, call.errors > 2 ? 1500 : 150);
    };

    call.recognition = rec;

    try {
      rec.start();
    } catch (error) {
      call.recognition = null;
      setTimeout(callMaybeListen, 800);
    }
  }

  function stopListening() {
    const rec = call.recognition;
    call.recognition = null;
    if (rec) {
      try { rec.abort(); } catch (e) { /* ignorieren */ }
    }
  }

  async function handleUtterance(text) {

    const lower = text.toLowerCase().replace(/[.!?,;:„“"]/g, "").trim();
    const isShort = lower.split(/\s+/).length <= 4;   // "ja, aber …" soll nichts freigeben

    callUserLine.textContent = `„${text}“`;
    call.hold = true;

    try {

      if (HANGUP_RE.test(lower) && isShort) {
        await speak("Alles klar, bis später!");
        endCall();
        return;
      }

      // Zweite Bestätigung bei riskanten Freigaben (z. B. Zahlungen)
      if (call.confirm) {
        const pending = call.confirm;
        if (CONFIRM_RE.test(lower)) {
          call.confirm = null;
          await callDecide(pending, "approve");
        } else if (NO_RE.test(lower) || STOP_RE.test(lower)) {
          call.confirm = null;
          await callDecide(pending, STOP_RE.test(lower) ? "cancel" : "reject");
        } else {
          await speak("Bitte sag „bestätigen“ oder „abbrechen“.");
        }
        return;
      }

      const pending = findPendingApproval();

      // "ja aber 50 Kilo" ist kurz, aber keine Freigabe: geht als Text an den Agenten
      if (pending && isShort) {

        if ((YES_RE.test(lower) || CONFIRM_RE.test(lower)) && isPlainAnswer(lower)) {
          if (isRiskyApproval(pending.message)) {
            call.confirm = pending;
            renderCallApproval();
            await speak(CONFIG.CALL_CONFIRM_TEXT);
          } else {
            await callDecide(pending, "approve");
          }
          return;
        }

        if (lower === "lieber nicht" || (NO_RE.test(lower) && isPlainAnswer(lower))) {
          await callDecide(pending, "reject");
          return;
        }

        if (STOP_RE.test(lower)) {
          await callDecide(pending, "cancel");
          return;
        }
      }

      // Normale Nachricht -> in den Chat
      setCallState("thinking");

      const ok = await sendText(text);

      if (!ok) {
        await speak("Das hat leider nicht geklappt. Versuch es bitte nochmal.");
        return;
      }

      await speak(FILLERS[Math.floor(Math.random() * FILLERS.length)]);

    } finally {
      call.hold = false;
      callMaybeListen();
    }
  }

  async function callDecide(pending, decision) {

    await speak({
      approve: "Alles klar, ich gebe das frei.",
      reject: "Okay, ich lehne das ab.",
      cancel: "Okay, ich breche das ab."
    }[decision]);

    if (!call.active) return;

    setCallState("thinking");
    await decideApproval(pending.message, decision);
    renderCallApproval();
  }

  async function callButtonDecision(decision) {

    const pending = call.confirm || findPendingApproval();
    if (!pending || call.hold || isSending) return;

    call.confirm = null;
    stopListening();
    call.hold = true;

    try {
      await callDecide(pending, decision);   // Klick ist eine bewusste Entscheidung, keine Rückfrage
    } finally {
      call.hold = false;
      callMaybeListen();
    }
  }

  function toggleMute() {

    if (!call.active) return;

    call.muted = !call.muted;
    callMuteButton.innerHTML = icon(call.muted ? "micOff" : "mic");
    callMuteButton.classList.toggle("is-muted", call.muted);
    callMuteButton.title = call.muted ? "Stummschaltung aufheben" : "Stummschalten";

    if (call.muted) {
      stopListening();
      if (call.speaking === 0 && !call.hold && !callBusy()) setCallState("muted");
    } else {
      callMaybeListen();
    }
  }

  function findPendingApproval() {

    const messages = currentRawMessages.map(normalizeMessage);

    for (let i = messages.length - 1; i >= 0; i--) {
      const message = messages[i];
      if (message.role === "user") return null;
      if (message.approval && approvalState(message, i, messages) === "pending") {
        return { message, index: i, messages };
      }
    }

    return null;
  }

  function isRiskyApproval(message) {
    const parsed = message.approval && message.approval.parsed;
    const text = [parsed && parsed.risk, message.content].filter(Boolean).join(" ");
    return CONFIG.CALL_CONFIRM_RISK.test(text);
  }

  function renderCallApproval() {

    if (!call.active) return;

    const pending = call.confirm || findPendingApproval();
    callApproval.hidden = !pending;
    if (!pending) return;

    const parsed = pending.message.approval.parsed;

    callApprovalText.textContent = call.confirm
      ? "Zahlung wirklich freigeben? Sag „bestätigen“ oder tippe auf Approve."
      : (parsed && parsed.title) || "Freigabe erforderlich";

    callApproval.classList.toggle("is-confirm", Boolean(call.confirm));
    callApproveButton.textContent = CONFIG.APPROVE_LABEL;
    callRejectButton.textContent = CONFIG.REJECT_LABEL;
  }

  // Wird bei jedem Neu-Rendern der Nachrichten aufgerufen
  function callOnMessages(messages) {

    if (!call.active || activeProcessId !== call.processId) return;

    messages.forEach((message, index) => {
      if (message.role === "user") return;
      const key = msgKey(message);
      if (call.spoken.has(key)) return;
      call.spoken.add(key);
      speak(toSpeech(message, index, messages));
    });

    renderCallApproval();
  }

  // ---------- Text -> Sprechfassung ----------

  function toSpeech(message, index, messages) {

    if (message.speech) return cleanForSpeech(message.speech);   // vom Agenten geliefert (empfohlen)

    const approval = message.approval;
    const pending = approval && approvalState(message, index, messages) === "pending";
    const parts = [];

    if (approval && approval.parsed) {
      const p = approval.parsed;
      parts.push("Ich brauche deine Freigabe.");
      if (p.title) parts.push(p.title);
      if (p.risk) parts.push(`Risiko: ${p.risk}.`);
      if (p.items.length) parts.push(`Vorschlag: ${p.items.join(", ")}.`);
      if (p.votes) parts.push(`${p.votes[0]} von ${p.votes[1]} Stimmen dafür.`);
    } else {
      parts.push(message.content);

      if (message.steps && message.steps.length) {
        const steps = message.steps.map(s => (typeof s === "string" ? { label: s, status: "done" } : s));
        const done = steps.filter(s => normalizeStepStatus(s.status) === "done").length;
        const waiting = steps.find(s => normalizeStepStatus(s.status) === "waiting");
        parts.push(`${done} von ${steps.length} Schritten sind erledigt.`);
        if (waiting) parts.push(`Offen ist noch: ${waiting.label || waiting.title || ""}.`);
      }

      const confidence = normalizeConfidence(message.confidence);
      if (confidence !== null && pending) parts.push(`Ich bin mir zu ${confidence} Prozent sicher.`);
    }

    if (pending) {
      parts.push(approval.parsed && approval.parsed.changeWord
        ? "Soll ich das freigeben? Sag ja, nein oder zum Beispiel: Ändere die Menge auf 50 Kilo."
        : "Soll ich das freigeben? Sag ja oder nein.");
    }

    return cleanForSpeech(parts.join(" "));
  }

  function cleanForSpeech(text) {

    let t = String(text || "");

    t = t.replace(/https?:\/\/\S+/g, "");
    t = t.replace(/\*\*|__|`/g, "").replace(/[#>]/g, "");
    // ACC-PAY-2026-00081 -> "Payment Entry Nummer 81"
    t = t.replace(/\b([A-Z]{2,6}(?:-[A-Z]{2,6})?)-(\d{4})-0*(\d+)\b/g,
      (all, prefix, year, number, offset, str) => {
        const doctype = CONFIG.DOC_PREFIXES[prefix] || "Dokument";
        const before = str.slice(Math.max(0, offset - doctype.length - 1), offset).trim();
        return before.endsWith(doctype) ? `Nummer ${number}` : `${doctype} Nummer ${number}`;
      });
    t = t.replace(/[\p{Extended_Pictographic}️‍]/gu, "");
    t = t.replace(/(\d)\s*[×x]\s*(\d)/g, "$1 mal $2");
    t = t.replace(/€/g, " Euro").replace(/\bStk\./g, "Stück").replace(/\bz\.\s?B\./g, "zum Beispiel").replace(/\bca\./g, "circa");
    t = t.replace(/\s*(→|->)\s*/g, " nach ").replace(/\s*·\s*/g, ", ");
    t = t.replace(/^\s*[-*•]\s*/gm, "").replace(/\s*\n+\s*/g, ". ");
    t = t.replace(/([:!?;,.])\s*\.(\s|$)/g, "$1$2").replace(/\s{2,}/g, " ").trim();

    if (t.length > CONFIG.CALL_MAX_SPEECH_CHARS) {
      const cut = t.slice(0, CONFIG.CALL_MAX_SPEECH_CHARS);
      const end = Math.max(cut.lastIndexOf(". "), cut.lastIndexOf("! "), cut.lastIndexOf("? "));
      t = (end > 80 ? cut.slice(0, end + 1) : cut + " …") + " Die Details stehen im Chat.";
    }

    return t;
  }

  // ---------- Sprachausgabe ----------

  function pickVoice() {

    if (voiceCache) return voiceCache;

    const lang = CONFIG.SPEECH_LANG.slice(0, 2).toLowerCase();
    const voices = speechSynthesis.getVoices().filter(v => (v.lang || "").toLowerCase().startsWith(lang));

    voiceCache =
      (CONFIG.TTS_VOICE && voices.find(v => v.name.includes(CONFIG.TTS_VOICE))) ||
      voices.find(v => /natural|online|google/i.test(v.name)) ||
      voices[0] ||
      null;

    return voiceCache;
  }

  function splitSentences(text) {
    const parts = text.match(/[^.!?]+[.!?]*\s*/g) || [text];
    const chunks = [];
    let current = "";
    parts.forEach(part => {
      if (current && (current + part).length > 180) {
        chunks.push(current.trim());
        current = "";
      }
      current += part;
    });
    if (current.trim()) chunks.push(current.trim());
    return chunks;
  }

  // Reiht Sätze nacheinander ein; Promise ist erfüllt, wenn der Text gesprochen wurde
  function speak(text) {
    const run = speakChain.then(() => speakNow(text));
    speakChain = run.catch(() => {});
    return run;
  }

  function speakNow(text) {

    return new Promise(resolve => {

      if (!call.active || !text) return resolve();

      stopListening();
      call.speaking++;
      setCallState("speaking");
      callAgentLine.textContent = text;

      const chunks = splitSentences(text);
      let i = 0;

      const finishAll = () => {
        call.speaking = Math.max(0, call.speaking - 1);
        resolve();
        if (call.speaking === 0) callMaybeListen();
      };

      const next = () => {

        if (!call.active || i >= chunks.length) return finishAll();

        const chunk = chunks[i++];
        const utterance = new SpeechSynthesisUtterance(chunk);
        utterance.lang = CONFIG.SPEECH_LANG;
        utterance.rate = CONFIG.TTS_RATE;
        const voice = pickVoice();
        if (voice) utterance.voice = voice;

        // Chrome feuert "end" manchmal nicht -> Sicherheits-Timeout
        let done = false;
        const fallback = setTimeout(finish, 2500 + chunk.length * 90);
        function finish() {
          if (done) return;
          done = true;
          clearTimeout(fallback);
          next();
        }

        utterance.onend = finish;
        utterance.onerror = finish;

        try { speechSynthesis.resume(); } catch (e) { /* ignorieren */ }
        speechSynthesis.speak(utterance);
      };

      next();
    });
  }

  // =====================================================
  // PLATZHALTER (Video) + LOGGING
  // =====================================================

  // ---------- Schnellantworten beim Warten (Ware / Rechnung) ----------
  // Das Backend meldet in GET /processes/{id}/activity unter "waiting",
  // worauf der Agent wartet, mit den Buttons (label, message, kind).
  // Ein Klick schickt "message" als normale Chatnachricht.

  function renderQuickReplies(waiting) {

    stopWaitPolling();

    if (!quickRepliesEl) {
      quickRepliesEl = el("div", "quick-replies");
      quickRepliesEl.style.cssText = "display:flex; flex-direction:column; align-items:flex-end; gap:8px; margin:6px 12px 10px;";
      messagesContainer.appendChild(quickRepliesEl);
    }

    quickRepliesEl.innerHTML = "";
    const actions = waiting && Array.isArray(waiting.actions) ? waiting.actions : [];
    quickRepliesEl.hidden = actions.length === 0;
    if (!actions.length) return;

    // Wartet auf eine E-Mail (Rechnung): Infokarte, der Agent macht von selbst weiter
    if (waiting.auto && waiting.info) {
      const card = el("div", "bubble activity-card");
      card.style.maxWidth = "520px";
      const head = el("div", "activity-head");
      head.append(el("span", "spinner"), el("span", null, waiting.info));
      card.appendChild(head);
      quickRepliesEl.appendChild(card);
    }

    const row = el("div");
    row.style.cssText = "display:flex; gap:8px; flex-wrap:wrap; justify-content:flex-end;";

    actions.forEach(action => {
      const isCancel = action.kind === "cancel";
      const b = button(isCancel ? "btn btn-soft btn-sm" : "btn btn-primary btn-sm");
      if (!isCancel) b.innerHTML = icon("check");
      b.append(action.label);
      b.addEventListener("click", async () => {
        if (isCancel && !confirm("Prozess hier wirklich abbrechen?")) return;
        await sendText(action.message);
      });
      row.appendChild(b);
    });

    quickRepliesEl.appendChild(row);
    if (waiting.auto && activeProcessId) startWaitPolling(activeProcessId);
    if (isNearBottom()) scrollToBottom();
  }

  // Die Rechnungs-Mail setzt den Prozess im Backend fort, ohne dass hier
  // etwas gesendet wird. Deshalb fragt die Seite alle WAIT_POLL_MS nach.
  function startWaitPolling(processId) {

    stopWaitPolling();

    waitTimer = setInterval(async () => {
      if (activeProcessId !== processId || isSending) return stopWaitPolling();
      try {
        const activity = await apiRequest(`/processes/${processId}/activity`);
        if (activeProcessId !== processId) return;

        if (activity && activity.running) {
          renderQuickReplies(null);              // Agent arbeitet wieder
          startActivityPolling(processId);
        } else if (!activity || !activity.waiting) {
          renderQuickReplies(null);              // schon fertig gelaufen
          await refreshMessagesIfChanged(processId);
        }
      } catch (error) {
        // Backend kurz nicht erreichbar: beim nächsten Mal wieder
      }
    }, CONFIG.WAIT_POLL_MS);
  }

  function stopWaitPolling() {
    if (waitTimer) clearInterval(waitTimer);
    waitTimer = null;
  }

  // ---------- Logging-Panel ----------
  // GET /processes/{id}/log (services/log_service.py): Verlauf des Agenten
  // + decision_log. Wird alle LOG_POLL_MS neu geladen, solange das Panel offen ist.

  const LOG_TAGS = {
    run: ["think", "RUN"],
    plan: ["think", "PLAN"],
    prep: ["vote", "PREP"],
    gate: ["vote", "GATE"],
    human: ["wait", "HUMAN"],
    wait: ["wait", "WAIT"],
    step: ["tool", "STEP"],
    result: ["think", "DONE"],
    error: ["error", "ERROR"],
    other: ["", "INFO"]
  };

  function toggleLogPanel(open) {
    const show = open === undefined ? logPanel.hidden : open;
    logPanel.hidden = !show;
    logButton.classList.toggle("is-open", show);

    clearInterval(logTimer);
    logTimer = null;

    if (show) {
      if (logPlaceholder) logPlaceholder.hidden = true;
      loadLog(true);
      logTimer = setInterval(() => { if (!document.hidden) loadLog(false); }, CONFIG.LOG_POLL_MS);
    }
  }

  async function loadLog(showLoading) {

    const process = getActiveProcess();
    logSubtitle.textContent = process
      ? `${process.name} · ${formatProcessId(process.id)}`
      : "Detaillierte Schritte des Agenten";

    if (!process) {
      logBody.innerHTML = "";
      return;
    }
    if (logBusy || DEMO) return;
    logBusy = true;

    const processId = process.id;
    if (showLoading) {
      logBody.innerHTML = "";
      logBody.appendChild(el("div", "log-line", "Lade Log …"));
    }

    try {
      const log = await apiRequest(`/processes/${processId}/log`);
      if (activeProcessId !== processId || logPanel.hidden) return;

      const lines = (log && log.lines) || [];
      const signature = lines.length + ":" + hashString(JSON.stringify(lines));
      if (!showLoading && logBody.dataset.signature === signature) return;   // nichts Neues
      logBody.dataset.signature = signature;

      const stick = logBody.scrollHeight - logBody.scrollTop - logBody.clientHeight < 40;
      logBody.innerHTML = "";

      if (!lines.length) {
        logBody.appendChild(el("div", "log-line", "Noch keine Einträge."));
        return;
      }

      lines.forEach(line => {
        const [level, tag] = LOG_TAGS[line.kind] || LOG_TAGS.other;
        if (line.kind === "run") {
          const sep = el("div", "log-sep");
          sep.style.cssText = "border-top:1px solid rgba(127,127,127,.35); margin:8px 0 4px;";
          logBody.appendChild(sep);
        }
        appendLog({ level, tag, text: line.text, time: line.time });
      });

      if (stick || showLoading) logBody.scrollTop = logBody.scrollHeight;

    } catch (error) {
      if (showLoading) {
        logBody.innerHTML = "";
        logBody.appendChild(el("div", "log-line", "Log konnte nicht geladen werden: " + error.message));
      }
    } finally {
      logBusy = false;
    }
  }

  function appendLog(entry) {
    const line = el("div", "log-line");
    line.append(
      // time: "18:06:12" vom Backend oder ein Date
      el("span", "log-time", entry.time instanceof Date ? formatTime(entry.time) : (entry.time || "")),
      el("span", "log-tag " + (entry.level || ""), entry.tag || ""),
      el("span", null, entry.text || "")
    );
    logBody.appendChild(line);
  }

  function placeholder(label) {
    toast(`${label} mit ${CONFIG.AGENT_NAME} – kommt bald.`);
  }

  // =====================================================
  // DASHBOARD
  // Übersicht aller Prozesse (GET /dashboard) und Detail eines Prozesses
  // (GET /dashboard/process/{id}). Öffnen: Button "Dashboard" in der
  // Seitenleiste oder Klick auf den Prozess-ID-Chip im Chat (Detail).
  // =====================================================

  const dash = {
    open: false,
    processId: null,          // null = Übersicht, sonst Detail
    data: null,
    detail: null,
    sort: { key: "last_activity", dir: -1 },
    timer: null,
    busy: false,
    tab: "processes",          // Übersicht: "processes" | "analysis"
    calibView: "all",          // Kalibrierungskurve: "all" | "risk" | "mode"
    openVariants: new Set(),   // aufgeklappte Varianten bleiben beim Aktualisieren offen
    logOpen: false
  };

  const STATE_INFO = {
    running: ["Arbeitet", "st-running"],
    waiting_user: ["Wartet auf dich", "st-user"],
    waiting_email: ["Wartet auf E-Mail", "st-email"],
    idle: ["Bereit", "st-idle"],
    unknown: ["Unbekannt", "st-idle"]
  };
  const DECISION_INFO = {
    auto: ["Automatisch", "dec-auto"],
    escalate: ["Freigabe", "dec-escalate"],
    needs_human: ["Rückfrage", "dec-human"]
  };
  const HUMAN_INFO = {
    approve: "freigegeben", select: "andere Option gewählt", edit: "korrigiert",
    revise: "Änderung verlangt", reject: "abgelehnt", cancel: "abgebrochen (ohne Urteil)",
    provide_info: "Angabe ergänzt"
  };
  const RULE_INFO = {
    new_supplier: "Neuer Lieferant", amount_limit: "Betragsgrenze", price_deviation: "Preisabweichung",
    invoice_mismatch: "Rechnung weicht ab", rule_data_unavailable: "Regeldaten fehlen",
    employee_change: "Nach Änderung"
  };
  const INVOICE_STATUS_DE = {
    delivered: ["zugeordnet", "ok"], received: ["empfangen", ""], processing: ["in Arbeit", ""],
    unmatched: ["keine Bestellung", "bad"], invalid: ["nicht lesbar", "bad"],
    rejected_sender: ["Absender gesperrt", "bad"], duplicate: ["doppelt", ""]
  };
  const MAIL_STATUS_DE = {
    draft: ["Entwurf", "dec-escalate"], sending: ["wird gesendet", ""], sent: ["gesendet", "ok"],
    delivered: ["empfangen", "human"], matched: ["wartet", ""], delivering: ["wird übergeben", ""],
    invoice: ["Rechnung", ""]
  };
  const DOCTYPE_DE = {
    "Material Request": "Materialanforderung", "Purchase Order": "Bestellung",
    "Purchase Receipt": "Wareneingang", "Purchase Invoice": "Eingangsrechnung",
    "Payment Entry": "Zahlung", "Supplier": "Lieferant"
  };

  const dashView = $("#dashboardView");
  const dashBody = $("#dashBody");
  const dashTitle = $("#dashTitle");
  const dashSubtitle = $("#dashSubtitle");
  const dashFilters = $("#dashFilters");
  const dashBack = $("#dashBack");
  const dashDays = $("#dashDays");
  const dashLevel = $("#dashLevel");
  const dashState = $("#dashState");
  const dashSearch = $("#dashSearch");
  const dashTabs = $("#dashTabs");
  const chatMain = root.querySelector("main.chat");

  // ---------- Hilfen ----------

  function pct(value) {
    return value === null || value === undefined ? "–" : Math.round(value * 100) + " %";
  }

  function num(value) {
    return value === null || value === undefined ? "–" : String(value);
  }

  function relTime(value) {
    const d = parseDate(value);
    if (!d) return "–";
    const sec = Math.round((businessNow() - d.getTime()) / 1000);
    if (sec < 60) return "gerade eben";
    if (sec < 3600) return `vor ${Math.round(sec / 60)} Min.`;
    if (sec < 86400) return `vor ${Math.round(sec / 3600)} Std.`;
    if (sec < 7 * 86400) return `vor ${Math.round(sec / 86400)} Tg.`;
    return formatShortDate(d) + d.getFullYear();
  }

  function pill(text, cls) {
    return el("span", "dash-pill " + (cls || ""), text);
  }

  function statePill(state) {
    const [label, cls] = STATE_INFO[state] || STATE_INFO.unknown;
    const p = pill("", cls);
    if (state === "running" || state === "waiting_email") p.appendChild(el("span", "spinner dash-spin"));
    p.appendChild(document.createTextNode(label));
    return p;
  }

  function startedPill(process) {
    const info = startedInfo(process);
    const p = pill(`${info.emoji} ${info.label}`, "org-" + (process.started_by || "unknown"));
    p.title = info.title;
    return p;
  }

  // Dashboard-Filter "Gestartet von" (vom Skript erzeugt, neben "Zustand")
  function dashOriginSelect() {
    let select = root.querySelector("#dashOrigin");
    if (!select) {
      const label = el("label", "dash-field");
      label.appendChild(el("span", null, "Gestartet von"));
      select = el("select");
      select.id = "dashOrigin";
      [["", "Alle"], ["agent", "🤖 Autonom"], ["human", "👤 Mitarbeiter"], ["request", "📨 Anfrage"],
       ["unknown", "Unbekannt"]].forEach(([v, t]) => {
        const o = el("option", null, t);
        o.value = v;
        select.appendChild(o);
      });
      select.addEventListener("input", () => dash.data && renderOverview());
      dashState.closest("label").after(label);
      label.appendChild(select);
    }
    return select;
  }

  // Alle Prozesse oder nur die Testfälle (Prozessname beginnt mit T01, T02 …)
  function dashTestsSelect() {
    let select = root.querySelector("#dashTests");
    if (!select) {
      const label = el("label", "dash-field");
      label.appendChild(el("span", null, "Daten"));
      select = el("select");
      select.id = "dashTests";
      [["", "Alle Prozesse"], ["1", "Nur Testfälle"]].forEach(([v, t]) => {
        const o = el("option", null, t);
        o.value = v;
        select.appendChild(o);
      });
      select.addEventListener("change", () => loadDashboard(true));
      dashLevel.closest("label").after(label);
      label.appendChild(select);
    }
    return select;
  }

  function levelPill(level) {
    return pill(level || "–", "lvl lvl-" + String(level || "").toLowerCase());
  }

  function decisionPill(decision) {
    const [label, cls] = DECISION_INFO[decision] || [decision || "–", ""];
    return pill(label, cls);
  }

  function confBar(value) {
    const wrap = el("span", "dash-conf");
    const bar = el("span", "dash-conf-bar");
    const fill = el("span", "dash-conf-fill " + (value >= 0.8 ? "high" : value >= 0.5 ? "mid" : "low"));
    fill.style.width = Math.round((value || 0) * 100) + "%";
    bar.appendChild(fill);
    wrap.append(bar, el("span", "dash-conf-val", value === null || value === undefined ? "–" : value.toFixed(2)));
    return wrap;
  }

  function docLink(doctype, docname) {
    const a = el("a", "dash-doc", docname);
    a.href = `/app/${slugDoctype(doctype)}/${encodeURIComponent(docname)}`;
    a.target = "_blank";
    a.rel = "noopener";
    a.title = `${DOCTYPE_DE[doctype] || doctype} in ERPNext öffnen`;
    return a;
  }

  function card(title, extraClass) {
    const c = el("section", "dash-card " + (extraClass || ""));
    if (title) c.appendChild(el("h3", "dash-card-title", title));
    return c;
  }

  function emptyNote(text) {
    return el("div", "dash-empty", text);
  }

  // ---------- SVG-Diagramme ----------

  const SVG_NS = "http://www.w3.org/2000/svg";

  function svg(tag, attrs, text) {
    const node = document.createElementNS(SVG_NS, tag);
    Object.entries(attrs || {}).forEach(([k, v]) => node.setAttribute(k, v));
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function barChart(values, opts = {}) {
    // values: [{label, value, title?}]
    const W = 560, H = opts.height || 180, P = { l: 30, r: 8, t: 10, b: 24 };
    const box = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "dash-svg", role: "img" });
    const max = Math.max(1, ...values.map(v => v.value));
    const step = (W - P.l - P.r) / Math.max(1, values.length);
    const bw = Math.max(2, Math.min(36, step * 0.7));

    [0, 0.5, 1].forEach(f => {
      const y = H - P.b - f * (H - P.t - P.b);
      box.appendChild(svg("line", { x1: P.l, x2: W - P.r, y1: y, y2: y, class: "grid" }));
      box.appendChild(svg("text", { x: P.l - 6, y: y + 4, class: "axis", "text-anchor": "end" },
        String(Math.round(max * f))));
    });

    const labelEvery = Math.ceil(values.length / 10);
    values.forEach((v, i) => {
      const h = (v.value / max) * (H - P.t - P.b);
      const x = P.l + i * step + (step - bw) / 2;
      const rect = svg("rect", { x, y: H - P.b - h, width: bw, height: Math.max(0, h), rx: 3,
        class: "bar " + (v.cls || "") });
      rect.appendChild(svg("title", {}, v.title || `${v.label}: ${v.value}`));
      box.appendChild(rect);
      if (i % labelEvery === 0) {
        box.appendChild(svg("text", { x: x + bw / 2, y: H - 6, class: "axis", "text-anchor": "middle" }, v.label));
      }
    });
    return box;
  }

  // Kalibrierungskurve: Ansichten der Karte und Namen der einzelnen Kurven
  const CALIB_VIEWS = [["all", "Gesamt"], ["risk", "Nach Risiko"], ["mode", "Nach Modus"]];
  const CALIB_DE = {
    conf_consistency: "Übereinstimmung der Vorschläge", conf_verbal: "Selbsteinschätzung des Agenten",
    draft: "Entwurf anlegen", submit: "Buchen (submit)", payment: "Zahlung",
    single: "Ein Modell (single)", ensemble: "Mehrere Modelle (ensemble)"
  };

  function calibrationPanel(curve, maxN) {
    // oben: x = Konfidenz, y = Trefferquote, Diagonale = perfekt kalibriert
    // unten: Anzahl der gelabelten Entscheidungen je Punkt (Skala für alle Kurven gleich)
    const W = 320, H = 290, P = { l: 36, r: 12, t: 10, b: 84 }, base = H - 32, barMax = 28;
    const box = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "dash-svg", role: "img",
      "aria-label": `Kalibrierungskurve ${CALIB_DE[curve.key] || curve.key}` });
    const X = v => P.l + v * (W - P.l - P.r);
    const Y = v => H - P.b - v * (H - P.t - P.b);

    [0, 0.25, 0.5, 0.75, 1].forEach(f => {
      box.appendChild(svg("line", { x1: X(0), x2: X(1), y1: Y(f), y2: Y(f), class: "grid" }));
      box.appendChild(svg("text", { x: P.l - 6, y: Y(f) + 4, class: "axis", "text-anchor": "end" }, Math.round(f * 100) + "%"));
      box.appendChild(svg("text", { x: X(f), y: H - 18, class: "axis", "text-anchor": "middle" }, f.toLocaleString("de-DE")));
    });
    box.appendChild(svg("line", { x1: X(0), x2: X(1), y1: base, y2: base, class: "grid" }));
    box.appendChild(svg("text", { x: P.l - 6, y: base, class: "axis", "text-anchor": "end" }, "n"));
    box.appendChild(svg("line", { x1: X(0), y1: Y(0), x2: X(1), y2: Y(1), class: "diag" }));
    box.appendChild(svg("text", { x: (W + P.l) / 2, y: H - 4, class: "axis", "text-anchor": "middle" }, "Konfidenz"));

    if (curve.threshold) {
      const x = X(curve.threshold);
      box.appendChild(svg("line", { x1: x, x2: x, y1: Y(1), y2: Y(0), class: "limit" }));
    }

    curve.points.forEach(p => {
      const x = X(p.confidence), h = Math.max(2, p.n / maxN * barMax);
      box.appendChild(svg("line", { x1: x, x2: x, y1: Y(p.low), y2: Y(p.high), class: "range" }));
      box.appendChild(svg("rect", { x: x - 5, y: base - h, width: 10, height: h, rx: 2, class: "bar" }));
      box.appendChild(svg("text", { x, y: base - h - 3, class: "axis", "text-anchor": "middle" }, p.n));
    });
    box.appendChild(svg("polyline", {
      points: curve.points.map(p => `${X(p.confidence)},${Y(p.accuracy)}`).join(" "), class: "line s-single" }));
    curve.points.forEach(p => {
      const x = X(p.confidence);
      box.appendChild(svg("circle", { cx: x, cy: Y(p.accuracy), r: 5, class: "dot s-single" }));
      const hit = svg("rect", { x: x - 10, y: P.t, width: 20, height: base - P.t, class: "hit" });
      hit.appendChild(svg("title", {}, `Konfidenz ${fmt(p.confidence)}: ${pct(p.accuracy)} richtig, n = ${p.n}\n` +
        `95-%-Bereich: ${pct(p.low)} bis ${pct(p.high)}`));
      box.appendChild(hit);
    });
    return box;
  }

  function calibrationCard(views) {
    const c = card("Kalibrierungskurve", "dash-wide");
    if (!views) {
      c.appendChild(emptyNote("Die Kurve braucht das aktuelle Backend – bitte neu starten."));
      return c;
    }
    const tabs = el("div", "dash-tabs");
    const panels = el("div", "dash-calib-panels");

    const show = view => {
      dash.calibView = view;           // bleibt beim automatischen Aktualisieren erhalten
      [...tabs.children].forEach(t => {
        t.classList.toggle("is-active", t.dataset.view === view);
        t.setAttribute("aria-pressed", String(t.dataset.view === view));
      });
      panels.innerHTML = "";
      const curves = views[view];
      const maxN = Math.max(1, ...curves.flatMap(k => k.points.map(p => p.n)));
      curves.forEach(curve => {
        const panel = el("div", "dash-calib-panel");
        panel.appendChild(el("h4", null, CALIB_DE[curve.key] || curve.key));
        if (curve.n) {
          panel.appendChild(el("p", null, `n = ${curve.n} · richtig ${pct(curve.accuracy)} · ECE ${fmt(curve.ece, 3)} · AUROC ${fmt(curve.auroc)}` +
            (view !== "risk" ? "" : curve.threshold ? ` · Schwelle L2: ${curve.threshold.toLocaleString("de-DE")} (gepunktet)`
              : " · auf L2 immer mit Freigabe")));
          panel.appendChild(calibrationPanel(curve, maxN));
        } else {
          panel.appendChild(emptyNote("Noch keine gelabelten Entscheidungen."));
        }
        panels.appendChild(panel);
      });
    };

    CALIB_VIEWS.forEach(([view, label]) => {
      const tab = button("dash-tab", label);
      tab.dataset.view = view;
      tab.addEventListener("click", () => show(view));
      tabs.appendChild(tab);
    });
    c.append(tabs, panels);
    c.appendChild(hint("Punkte auf der gestrichelten Linie = Konfidenz stimmt, darunter = zu selbstsicher. " +
      "Senkrechter Strich = 95-%-Bereich: Je länger, desto weniger Fälle stecken dahinter. Balken unten = Anzahl der Fälle."));
    show(dash.calibView);
    return c;
  }

  // ---------- Tab "Auswertung" (Forschungsfragen) ----------

  const REASON_DE = {
    low_confidence: "Konfidenz unter Schwelle",
    hard_rule: "Harte Regel ausgelöst",
    employee_change: "Neu vorgelegt nach Änderung",
    level_l1: "L1: Freigabe immer nötig",
    missing_info: "Angabe fehlt",
    tie: "Gleichstand zweier Varianten",
    payment: "Zahlung (Pflicht-Freigabe)",
    invalid: "Keine gültige Aktion",
    other: "Sonstiges"
  };
  const HUMAN_DE = { ...HUMAN_INFO, open: "noch offen" };
  const RISK_DE = { draft: "Entwurf anlegen", submit: "Buchen (submit)", payment: "Zahlung", cancel: "Stornieren" };

  function fmt(value, digits = 2) {
    return value === null || value === undefined ? "–" : Number(value).toFixed(digits).replace(".", ",");
  }

  function sectionHead(kicker, title, text) {
    const head = el("div", "dash-section");
    head.append(el("span", "dash-section-kicker", kicker), el("h3", null, title));
    if (text) head.appendChild(el("p", null, text));
    return head;
  }

  function hint(text) {
    return el("p", "dash-hint", text);
  }

  // Waagerechte Balken: [[Label, Anzahl], ...]
  function hBars(entries, cls) {
    if (!entries.length) return emptyNote("Noch keine Daten.");
    const max = Math.max(1, ...entries.map(e => e[1]));
    const total = entries.reduce((s, e) => s + e[1], 0);
    const wrap = el("div", "dash-hbars");
    entries.forEach(([label, value]) => {
      const row = el("div", "dash-hbar");
      const track = el("span", "dash-hbar-track");
      const fill = el("span", "dash-hbar-fill " + (cls || ""));
      fill.style.width = Math.round(value / max * 100) + "%";
      track.appendChild(fill);
      const labelEl = el("span", "dash-hbar-label", label);
      labelEl.title = label;
      row.append(labelEl, track,
        el("span", "dash-hbar-val", `${value} · ${Math.round(value / total * 100)} %`));
      wrap.appendChild(row);
    });
    return wrap;
  }

  // Gestapelte waagerechte Balken: rows = [{label: Node|Text, counts: {auto, escalate, needs_human}}]
  function hStack(rows) {
    const wrap = el("div", "dash-stack");
    rows.forEach(r => {
      const counts = r.counts || {};
      const total = ["auto", "escalate", "needs_human"].reduce((s, d) => s + (counts[d] || 0), 0);
      const row = el("div", "dash-stack-row wide");
      if (typeof r.label === "string") {
        const labelEl = el("span", "dash-stack-label", r.label);
        labelEl.title = r.label;
        row.appendChild(labelEl);
      } else {
        row.appendChild(r.label);
      }
      const bar = el("div", "dash-stack-bar");
      if (!total) bar.appendChild(el("span", "dash-stack-none", "keine Entscheidungen"));
      ["auto", "escalate", "needs_human"].forEach(d => {
        if (!counts[d]) return;
        const seg = el("span", "seg " + DECISION_INFO[d][1]);
        seg.style.flex = String(counts[d]);
        seg.title = `${DECISION_INFO[d][0]}: ${counts[d]} (${Math.round(counts[d] / total * 100)} %)`;
        seg.textContent = counts[d];
        bar.appendChild(seg);
      });
      row.append(bar, el("span", "dash-stack-total", total ? String(total) : ""));
      wrap.appendChild(row);
    });
    const legend = el("div", "dash-legend");
    ["auto", "escalate", "needs_human"].forEach(d => {
      const item = el("span", "dash-legend-item");
      item.append(el("i", DECISION_INFO[d][1]), document.createTextNode(DECISION_INFO[d][0]));
      legend.appendChild(item);
    });
    wrap.appendChild(legend);
    return wrap;
  }

  // Konfidenz-Verteilung: richtig / falsch / ungelabelt je Konfidenzbereich
  function histChart(hist) {
    const W = 360, H = 200, P = { l: 30, r: 8, t: 10, b: 26 };
    const box = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "dash-svg", role: "img" });
    const totals = hist.map(h => h.correct + h.wrong + h.unlabelled);
    const max = Math.max(1, ...totals);
    const step = (W - P.l - P.r) / hist.length, bw = step * 0.62;
    const Y = v => (v / max) * (H - P.t - P.b);

    [0, 0.5, 1].forEach(f => {
      const y = H - P.b - f * (H - P.t - P.b);
      box.appendChild(svg("line", { x1: P.l, x2: W - P.r, y1: y, y2: y, class: "grid" }));
      box.appendChild(svg("text", { x: P.l - 6, y: y + 4, class: "axis", "text-anchor": "end" }, String(Math.round(max * f))));
    });

    hist.forEach((h, i) => {
      const x = P.l + i * step + (step - bw) / 2;
      let y = H - P.b;
      [["correct", "s-correct", "richtig"], ["wrong", "s-wrong", "falsch"], ["unlabelled", "s-open", "ohne Label"]]
        .forEach(([key, cls, label]) => {
          if (!h[key]) return;
          const height = Y(h[key]);
          y -= height;
          const rect = svg("rect", { x, y, width: bw, height, class: "seg " + cls });
          rect.appendChild(svg("title", {}, `Konfidenz ${h.bin}: ${h[key]} ${label}`));
          box.appendChild(rect);
        });
      box.appendChild(svg("text", { x: x + bw / 2, y: H - 8, class: "axis", "text-anchor": "middle" }, h.bin.replace(/\./g, ",")));
    });

    const wrap = el("div");
    wrap.appendChild(box);
    const legend = el("div", "dash-legend");
    [["s-correct", "richtig"], ["s-wrong", "falsch"], ["s-open", "ohne Label"]].forEach(([cls, text]) => {
      const item = el("span", "dash-legend-item");
      item.append(el("i", cls), document.createTextNode(text));
      legend.appendChild(item);
    });
    wrap.appendChild(legend);
    return wrap;
  }

  // Schwelle: Anteil automatisch (coverage) und Fehlerquote darin
  function thresholdChart(points) {
    const W = 360, H = 220, P = { l: 36, r: 12, t: 12, b: 34 };
    const box = svg("svg", { viewBox: `0 0 ${W} ${H}`, class: "dash-svg", role: "img" });
    const X = v => P.l + v * (W - P.l - P.r);
    const Y = v => H - P.b - v * (H - P.t - P.b);

    [0, 0.25, 0.5, 0.75, 1].forEach(f => {
      box.appendChild(svg("line", { x1: X(0), x2: X(1), y1: Y(f), y2: Y(f), class: "grid" }));
      box.appendChild(svg("text", { x: P.l - 6, y: Y(f) + 4, class: "axis", "text-anchor": "end" }, Math.round(f * 100) + "%"));
    });
    [0, 0.2, 0.4, 0.6, 0.8, 1].forEach(f =>
      box.appendChild(svg("text", { x: X(f), y: H - P.b + 14, class: "axis", "text-anchor": "middle" }, f.toFixed(1).replace(".", ","))));
    box.appendChild(svg("text", { x: (W + P.l) / 2, y: H - 4, class: "axis", "text-anchor": "middle" }, "Konfidenz-Schwelle"));

    let any = false;
    [["coverage", "s-coverage", "läuft automatisch"], ["error", "s-error", "davon falsch"]].forEach(([key, cls, label]) => {
      const pts = points.filter(p => p[key] !== null && p[key] !== undefined);
      if (!pts.length) return;
      any = true;
      box.appendChild(svg("polyline", { points: pts.map(p => `${X(p.threshold)},${Y(p[key])}`).join(" "), class: "line " + cls }));
      pts.forEach(p => {
        const c = svg("circle", { cx: X(p.threshold), cy: Y(p[key]), r: 3, class: "dot " + cls });
        c.appendChild(svg("title", {}, `Schwelle ${fmt(p.threshold, 1)}: ${Math.round(p[key] * 100)} % ${label}`));
        box.appendChild(c);
      });
    });

    const wrap = el("div");
    wrap.appendChild(box);
    if (!any) wrap.appendChild(emptyNote("Noch keine gelabelten Entscheidungen."));
    const legend = el("div", "dash-legend");
    [["s-coverage", "Anteil, der automatisch liefe"], ["s-error", "Fehlerquote darin"]].forEach(([cls, text]) => {
      const item = el("span", "dash-legend-item");
      item.append(el("i", cls), document.createTextNode(text));
      legend.appendChild(item);
    });
    wrap.appendChild(legend);
    return wrap;
  }

  // Kleine Vergleichstabelle: rows = [[Label, Wert, Wert, ...]]
  function miniTable(headers, rows) {
    const table = el("table", "dash-table compact dash-mini");
    const head = el("tr");
    headers.forEach(h => {
      const th = el("th");
      if (h instanceof Node) th.appendChild(h);
      else th.textContent = h;
      head.appendChild(th);
    });
    table.appendChild(el("thead")).appendChild(head);
    const body = el("tbody");
    rows.forEach(r => {
      const tr = el("tr");
      r.forEach((cell, i) => {
        const td = el("td", i === 0 ? "" : "dash-num");
        if (cell instanceof Node) td.appendChild(cell);
        else td.textContent = cell;
        tr.appendChild(td);
      });
      body.appendChild(tr);
    });
    table.appendChild(body);
    const wrap = el("div", "dash-table-wrap");
    wrap.appendChild(table);
    return wrap;
  }

  // Correction Rate: gleiche Zahlen wie python -m Governance.report (Abschnitt KORREKTUREN)
  function correctionCard(view) {

    const c = card("Correction Rate", "dash-span2");
    if (!view) {
      c.appendChild(emptyNote("Die Correction Rate braucht das aktuelle Backend – bitte neu starten."));
      return c;
    }

    const groups = [view.by_level.L1, view.by_level.L2, view.by_level.L3, view.all];
    const need = g => g.correction_need === null ? "–" : pct(g.correction_need) + (g.n_auto_unlabelled ? "*" : "");

    c.appendChild(miniTable(["", levelPill("L1"), levelPill("L2"), levelPill("L3"), "Gesamt"], [
      ["Vorschläge", ...groups.map(g => num(g.n_proposals))],
      ["vom Menschen beurteilt", ...groups.map(g => num(g.n_reviews))],
      ["davon korrigiert", ...groups.map(g => num(g.n_corrected))],
      ["Correction Rate", ...groups.map(g => pct(g.correction_rate))],
      ["automatisch und falsch", ...groups.map(g => num(g.n_auto_wrong))],
      ["automatisch, ohne Label", ...groups.map(g => num(g.n_auto_unlabelled))],
      ["Korrekturbedarf gesamt", ...groups.map(need)]
    ]));

    const fields = Object.entries(view.fields);
    if (fields.length) {
      c.appendChild(el("h4", null, "Was wurde korrigiert?"));
      c.appendChild(hBars(fields, "warn"));
    }

    c.appendChild(hint("Correction Rate = geändert oder abgelehnt / beurteilte Vorschläge. Rückfragen, reines Buchen und Cancel zählen nicht. " +
      "L2 und L3 legen nur unsichere Fälle oder Regelverstöße vor, eine höhere Rate heißt dort nicht: schlechter."));
    c.appendChild(hint("Korrekturbedarf = (korrigiert + automatisch und falsch) / alle beurteilten Vorschläge: für den Vergleich der Stufen. " +
      "* = vorläufig, es fehlen noch Labels für automatische Aktionen."));
    return c;
  }

  function renderAnalysis(data) {

    const a = data.analysis;
    if (!a) {
      dashBody.appendChild(emptyNote("Die Auswertung braucht das aktuelle Backend – bitte neu starten."));
      return;
    }
    const m = a.metrics;

    // ---------- Forschungsfrage 1 ----------
    dashBody.appendChild(sectionHead("Forschungsfrage 1",
      "Ist die Konfidenz ein verlässlicher Indikator für richtige Entscheidungen?",
      "Konfidenz = Anteil der Antworten, die auf die gewählte Variante fallen. Richtig/falsch kommt aus den Labels."));

    if ((m.all.labelled || 0) < 20) {
      dashBody.appendChild(hint(
        `Erst ${m.all.labelled || 0} gelabelte Entscheidungen – die Kurven sind noch nicht belastbar. ` +
        "Automatische Entscheidungen labeln: python -m Governance.label_tool"));
    }

    dashBody.appendChild(calibrationCard(data.charts.calibration_views));

    const rq1 = el("div", "dash-charts");

    const metrics = card("Kennzahlen der Kalibrierung");
    metrics.appendChild(miniTable(["", "Alle", "Single", "Ensemble"], [
      ["Entscheidungen", num(m.all.decisions), num(m.single.decisions), num(m.ensemble.decisions)],
      ["davon gelabelt", num(m.all.labelled), num(m.single.labelled), num(m.ensemble.labelled)],
      ["Ø Konfidenz", fmt(m.all.avg_confidence), fmt(m.single.avg_confidence), fmt(m.ensemble.avg_confidence)],
      ["Trefferquote", pct(m.all.accuracy), pct(m.single.accuracy), pct(m.ensemble.accuracy)],
      ["ECE ↓", fmt(m.all.ece, 3), fmt(m.single.ece, 3), fmt(m.ensemble.ece, 3)],
      ["Brier ↓", fmt(m.all.brier, 3), fmt(m.single.brier, 3), fmt(m.ensemble.brier, 3)],
      ["AUROC ↑", fmt(m.all.auroc), fmt(m.single.auroc), fmt(m.ensemble.auroc)]
    ]));
    metrics.appendChild(hint("ECE: Abstand Konfidenz ↔ Trefferquote (0 = perfekt). Brier: Fehler der Wahrscheinlichkeit (0 = perfekt). " +
      "AUROC: Wie gut trennt die Konfidenz richtige von falschen Entscheidungen (0,5 = Zufall, 1 = perfekt)."));
    rq1.appendChild(metrics);

    const hist = card("Konfidenz-Verteilung: richtig oder falsch?");
    hist.appendChild(histChart(a.confidence_hist));
    hist.appendChild(hint("Gute Konfidenz: falsche Entscheidungen liegen links, richtige rechts."));
    rq1.appendChild(hist);

    const thr = card("Schwelle: Automatisierung vs. Fehler");
    thr.appendChild(thresholdChart(a.thresholds));
    thr.appendChild(hint("Wenn alles ab dieser Konfidenz automatisch liefe: wie viel wäre das, und wie viel davon falsch? " +
      "Zeigt, welche Schwelle menschliche Aufsicht sinnvoll entlastet."));
    rq1.appendChild(thr);

    const agree = card("Ensemble: Modelle einig oder uneinig?");
    const g = a.agreement;
    agree.appendChild(miniTable(["", "Einig", "Uneinig"], [
      ["Entscheidungen", num(g.agree.decisions), num(g.disagree.decisions)],
      ["Ø Konfidenz", fmt(g.agree.avg_confidence), fmt(g.disagree.avg_confidence)],
      ["Trefferquote", pct(g.agree.accuracy), pct(g.disagree.accuracy)],
      ["davon gelabelt", num(g.agree.labelled), num(g.disagree.labelled)],
      ["an Mensch übergeben", num(g.agree.escalated), num(g.disagree.escalated)]
    ]));
    agree.appendChild(hint("Einig = jedes Modell hat mehrheitlich die gewählte Variante vorgeschlagen. " +
      "Ist die Trefferquote bei Uneinigkeit deutlich niedriger, ist Uneinigkeit ein zusätzliches Warnsignal."));
    rq1.appendChild(agree);

    dashBody.appendChild(rq1);

    // ---------- Forschungsfrage 2 ----------
    dashBody.appendChild(sectionHead("Forschungsfrage 2",
      "Wie wirken sich die Autonomiestufen auf Erfolg und menschliches Eingreifen aus?",
      "L1 schlägt nur vor, L2 handelt ab einer Konfidenz-Schwelle, L3 handelt selbst und fragt nur bei harten Regeln."));

    const rq2 = el("div", "dash-charts");

    const levels = card("Vergleich der Autonomiestufen", "dash-span2");
    const L = a.by_level;
    const cols = ["L1", "L2", "L3"];
    levels.appendChild(miniTable(["", ...cols.map(c => levelPill(c))], [
      ["Prozesse", ...cols.map(c => num(L[c].processes))],
      ["Entscheidungen", ...cols.map(c => num(L[c].decisions))],
      ["automatisch", ...cols.map(c => pct(L[c].auto_rate))],
      ["Eingriffe pro Prozess", ...cols.map(c => fmt(L[c].interventions_per_process, 1))],
      ["Prozesse mit Eingriff", ...cols.map(c => pct(L[c].processes_with_intervention))],
      ["Trefferquote", ...cols.map(c => pct(L[c].accuracy))],
      ["Fehler ohne Mensch", ...cols.map(c => L[c].auto_wrong ? `${L[c].auto_wrong} (${pct(L[c].auto_error_rate)})` : "0")],
      ["Ø Konfidenz", ...cols.map(c => fmt(L[c].avg_confidence))]
    ]));
    levels.appendChild(hint("„Fehler ohne Mensch“: automatisch ausgeführt und als falsch gelabelt – der Preis für weniger Eingriffe."));
    rq2.appendChild(levels);

    rq2.appendChild(correctionCard(data.charts.corrections));

    const byLevel = card("Entscheidungen je Autonomiestufe");
    byLevel.appendChild(hStack(["L1", "L2", "L3"].map(lvl => ({ label: levelPill(lvl), counts: data.charts.by_level[lvl] }))));
    rq2.appendChild(byLevel);

    const reasons = card("Warum musste der Mensch eingreifen?");
    reasons.appendChild(hBars(Object.entries(a.escalation_reasons).map(([k, v]) => [REASON_DE[k] || k, v]), "warn"));
    rq2.appendChild(reasons);

    const human = card("Wie hat der Mensch reagiert?");
    human.appendChild(hBars(Object.entries(a.human_actions).map(([k, v]) => [HUMAN_DE[k] || k, v])));
    human.appendChild(hint("Freigegeben = Vorschlag war gut. Korrigiert/abgelehnt = der Eingriff war nötig."));
    rq2.appendChild(human);

    const steps = card("Eingriffe je Prozessschritt (Purchase-to-Pay)");
    steps.appendChild(a.by_step.length
      ? hStack(a.by_step.map(s => ({ label: DOCTYPE_DE[s.doctype] || s.doctype, counts: s })))
      : emptyNote("Noch keine Daten."));
    rq2.appendChild(steps);

    const risk = card("Entscheidungen je Risikoklasse");
    const risks = Object.entries(a.by_risk);
    risk.appendChild(risks.length
      ? hStack(risks.map(([r, counts]) => ({ label: RISK_DE[r] || r, counts })))
      : emptyNote("Noch keine Daten."));
    rq2.appendChild(risk);

    const rules = card("Ausgelöste harte Regeln");
    rules.appendChild(hBars(Object.entries(data.charts.rule_hits || {}).sort((x, y) => y[1] - x[1])
      .map(([k, v]) => [RULE_INFO[k] || k, v]), "bad"));
    rq2.appendChild(rules);

    const perDay = card("Entscheidungen pro Tag");
    // Projektstart 13.11.2026: Tage davor nicht anzeigen
    perDay.appendChild(barChart(data.charts.decisions_per_day.filter(d => d.day >= "2026-11-13").map(d => ({
      label: d.day.slice(8, 10) + "." + d.day.slice(5, 7), value: d.n, title: `${d.day}: ${d.n}` }))));
    rq2.appendChild(perDay);

    dashBody.appendChild(rq2);
  }

  // ---------- Öffnen / Schließen ----------

  function openDashboard(processId) {
    if (!dashView) return;
    if (call.active) endCall(true);
    dash.open = true;
    dash.processId = processId || null;
    dashView.hidden = false;
    chatMain.classList.add("dash-open");
    $("#dashboardButton").classList.add("selected");
    toggleLogPanel(false);
    loadDashboard(true);
    clearInterval(dash.timer);
    dash.timer = setInterval(() => { if (!document.hidden) loadDashboard(false); }, CONFIG.DASHBOARD_POLL_MS);
  }

  function closeDashboard() {
    dash.open = false;
    dashView.hidden = true;
    chatMain.classList.remove("dash-open");
    $("#dashboardButton").classList.remove("selected");
    clearInterval(dash.timer);
    dash.timer = null;
  }

  async function loadDashboard(showLoading) {
    if (!dash.open) return;
    if (dash.busy) {
      if (showLoading) dash.again = true;   // Filter geändert, während noch geladen wird
      return;
    }
    dash.busy = true;

    const processId = dash.processId;
    if (showLoading) {
      dashBody.innerHTML = "";
      dashBody.appendChild(el("div", "dash-loading", "Lade Dashboard …"));
    }

    try {
      if (processId) {
        const detail = await apiRequest(`/dashboard/process/${processId}`);
        if (dash.processId !== processId) return;
        dash.detail = detail;
        renderDetail();
      } else {
        const params = new URLSearchParams({ days: dashDays.value });
        if (dashLevel.value) params.set("level", dashLevel.value);
        if (dashTestsSelect().value) params.set("tests", "true");
        dash.data = await apiRequest(`/dashboard?${params}`);
        if (dash.processId) return;
        renderOverview();
      }
    } catch (error) {
      if (showLoading) {
        dashBody.innerHTML = "";
        dashBody.appendChild(emptyNote("Dashboard konnte nicht geladen werden: " + error.message));
      }
    } finally {
      dash.busy = false;
      if (dash.again) {
        dash.again = false;
        loadDashboard(true);
      }
    }
  }

  // ---------- Übersicht ----------

  function kpiTile(label, value, sub, cls) {
    const tile = el("div", "dash-kpi " + (cls || ""));
    tile.append(el("div", "dash-kpi-label", label), el("div", "dash-kpi-value", value));
    if (sub) tile.appendChild(el("div", "dash-kpi-sub", sub));
    return tile;
  }

  function renderOverview() {
    const data = dash.data;
    if (!data) return;

    dashTitle.textContent = "Dashboard";
    dashSubtitle.textContent = `${data.filters.tests ? "Nur Testfälle" : "Alle Prozesse"} von ${CONFIG.AGENT_NAME}` +
      ` · letzte ${data.filters.days} Tage` + (data.filters.level ? ` · ${data.filters.level}` : "");
    dashBack.hidden = true;
    dashFilters.hidden = false;
    dashTabs.hidden = false;
    dashTabs.querySelectorAll("[data-tab]").forEach(b => b.classList.toggle("is-active", b.dataset.tab === dash.tab));
    // Zustand + Suche filtern nur die Prozessliste
    dashState.closest("label").hidden = dash.tab !== "processes";
    dashOriginSelect().closest("label").hidden = dash.tab !== "processes";
    dashSearch.closest("label").hidden = dash.tab !== "processes";

    const k = data.kpis;
    const scroll = dashBody.scrollTop;
    dashBody.innerHTML = "";

    // Ein altes Backend kennt den Filter nicht und würde still alle Prozesse liefern
    if (dashTestsSelect().value && data.filters.tests === undefined) {
      dashBody.appendChild(emptyNote("Der Filter „Nur Testfälle“ braucht das aktuelle Backend – bitte neu starten."));
      return;
    }
    if (data.filters.tests && !data.processes.length && !k.decisions) {
      dashBody.appendChild(emptyNote("Keine Testfälle für diese Auswahl. Ein Prozess zählt als Testfall, wenn sein Name mit der Nummer beginnt, z. B. „T01 Einkauf“."));
      return;
    }

    if (dash.tab === "analysis") {
      renderAnalysis(data);
      dashBody.scrollTop = scroll;
      return;
    }

    // Kennzahlen
    const kpis = el("div", "dash-kpis");
    kpis.append(
      kpiTile("Prozesse", num(k.processes), `${k.active} aktiv`),
      kpiTile("Arbeitet gerade", num(k.running), "Läufe im Moment", k.running ? "accent" : ""),
      kpiTile("Wartet auf dich", num(k.waiting_user), "Ware oder Freigabe", k.waiting_user ? "warn" : ""),
      kpiTile("Wartet auf E-Mail", num(k.waiting_email), "Rechnungen", k.waiting_email ? "warn" : ""),
      kpiTile("Entscheidungen", num(k.decisions), `${pct(k.auto_rate)} automatisch`),
      kpiTile("Eskalationsquote", pct(k.escalation_rate), "Freigaben + Rückfragen"),
      kpiTile("Ø Konfidenz", k.avg_confidence === null ? "–" : k.avg_confidence.toFixed(2), "schreibende Schritte"),
      kpiTile("Trefferquote", pct(k.accuracy), `${k.labelled} gelabelt`, "good"),
      kpiTile("Belege", num(k.documents), "in ERPNext angelegt"),
      kpiTile("Rechnungs-Mails", num(Object.values(k.invoices || {}).reduce((a, b) => a + b, 0)),
        `${(k.invoices || {}).delivered || 0} gebucht`)
    );
    dashBody.appendChild(kpis);

    // Prozesstabelle (Diagramme: Tab "Auswertung")
    const table = renderProcessTable(data.processes);
    table.classList.add("dash-wide");
    dashBody.appendChild(table);

    // Letzte Entscheidungen
    const recent = card("Letzte Entscheidungen", "dash-wide");
    recent.appendChild(renderDecisionTable(data.recent_decisions, true));
    dashBody.appendChild(recent);

    dashBody.scrollTop = scroll;
  }

  function renderProcessTable(processes) {
    const c = card("Prozesse", "dash-processes");
    const q = dashSearch.value.trim().toLowerCase();
    const state = dashState.value;

    const startedFilter = dashOriginSelect().value;
    let rows = processes.filter(p =>
      (!state || p.state === state) &&
      (!startedFilter || (p.started_by || "unknown") === startedFilter) &&
      (!q || [p.name, p.description, p.id, formatProcessId(p.id)].some(v => (v || "").toLowerCase().includes(q))));

    const { key, dir } = dash.sort;
    rows = rows.slice().sort((a, b) => {
      const va = a[key] ?? "", vb = b[key] ?? "";
      return (va > vb ? 1 : va < vb ? -1 : 0) * dir;
    });

    if (!rows.length) {
      c.appendChild(emptyNote("Keine Prozesse für diese Filter."));
      return c;
    }

    const table = el("table", "dash-table");
    const head = el("tr");
    [["name", "Prozess"], ["started_by", "Gestartet"], ["autonomy_level", "Stufe"], ["state", "Zustand"], ["decisions", "Entsch."],
     ["avg_confidence", "Ø Konf."], [null, "Belege"], ["last_activity", "Zuletzt"]].forEach(([k, label]) => {
      const th = el("th", k ? "sortable" : "", label);
      if (k) {
        if (dash.sort.key === k) th.classList.add(dash.sort.dir > 0 ? "asc" : "desc");
        th.addEventListener("click", () => {
          dash.sort = { key: k, dir: dash.sort.key === k ? -dash.sort.dir : (k === "name" ? 1 : -1) };
          renderOverview();
        });
      }
      head.appendChild(th);
    });
    table.appendChild(el("thead")).appendChild(head);

    const body = el("tbody");
    rows.forEach(p => {
      const tr = el("tr", "clickable" + (p.status !== "ACTIVE" ? " is-inactive" : ""));
      tr.title = "Details anzeigen";
      tr.addEventListener("click", () => showProcess(p.id));

      const nameCell = el("td");
      const nameBox = el("div", "dash-name");
      const visual = processVisual(p);
      const ic = el("span", `p-icon c-${visual.color} dash-icon`);
      ic.innerHTML = icon(visual.icon);
      const txt = el("div");
      txt.append(el("strong", null, p.name),
        el("span", "dash-muted", [p.description, formatProcessId(p.id).slice(0, 8)].filter(Boolean).join(" · ")));
      nameBox.append(ic, txt);
      nameCell.appendChild(nameBox);

      const docsCell = el("td");
      const docs = el("div", "dash-docs");
      docsCell.appendChild(docs);
      (p.documents || []).slice(-3).forEach(d => {
        const a = docLink(d.doctype, d.docname);
        a.addEventListener("click", e => e.stopPropagation());
        docs.appendChild(a);
      });
      if ((p.documents || []).length > 3) docs.appendChild(el("span", "dash-muted", `+${p.documents.length - 3}`));
      if (!(p.documents || []).length) docs.appendChild(el("span", "dash-muted", "–"));

      const decisions = el("td", "dash-num");
      decisions.textContent = p.decisions;
      if (p.escalated) decisions.appendChild(el("span", "dash-muted", ` · ${p.escalated} Freig.`));

      const conf = el("td");
      conf.appendChild(p.avg_confidence === null ? el("span", "dash-muted", "–") : confBar(p.avg_confidence));

      const stateCell = el("td");
      stateCell.appendChild(statePill(p.state));
      const levelCell = el("td");
      levelCell.appendChild(levelPill(p.autonomy_level));

      const startedCell = el("td");
      startedCell.appendChild(startedPill(p));

      tr.append(nameCell, startedCell, levelCell, stateCell, decisions, conf, docsCell, el("td", "dash-muted dash-nowrap", relTime(p.last_activity)));
      body.appendChild(tr);
    });
    table.appendChild(body);

    const scroller = el("div", "dash-table-wrap");
    scroller.appendChild(table);
    c.appendChild(scroller);
    return c;
  }

  function renderDecisionTable(decisions, withProcess) {
    if (!decisions || !decisions.length) return emptyNote("Noch keine Entscheidungen.");

    const table = el("table", "dash-table compact");
    const head = el("tr");
    ["Zeit", withProcess ? "Prozess" : null, "Schritt", "Risiko", "Entscheidung", "Konfidenz", "Mensch"]
      .filter(Boolean).forEach(t => head.appendChild(el("th", null, t)));
    table.appendChild(el("thead")).appendChild(head);

    const names = Object.fromEntries((dash.data?.processes || []).map(p => [p.id, p.name]));
    const body = el("tbody");
    decisions.forEach(d => {
      const tr = el("tr", withProcess && d.process_id ? "clickable" : "");
      if (withProcess && d.process_id) tr.addEventListener("click", () => showProcess(d.process_id));
      const date = parseDate(d.created_at);
      tr.appendChild(el("td", "dash-muted", date ? `${formatShortDate(date)} ${formatTime(date)}` : "–"));
      if (withProcess) tr.appendChild(el("td", null, names[d.process_id] || (d.process_id || "–").slice(0, 8)));
      const step = el("td");
      step.append(el("div", null, d.step_description || d.step_id || "–"), el("span", "dash-muted", d.summary || ""));
      tr.appendChild(step);
      tr.appendChild(el("td", null, d.risk || "–"));
      const dec = el("td");
      dec.appendChild(decisionPill(d.decision));
      (d.rule_hits || []).forEach(h => dec.appendChild(pill(RULE_INFO[h] || h, "rule")));
      tr.appendChild(dec);
      const conf = el("td");
      conf.appendChild(confBar(d.conf_consistency));
      tr.appendChild(conf);
      const human = el("td");
      if (d.human_action) human.appendChild(pill(HUMAN_INFO[d.human_action] || d.human_action, "human"));
      if (d.correct === true) human.appendChild(pill("✓ richtig", "ok"));
      if (d.correct === false) human.appendChild(pill("✗ falsch", "bad"));
      if (!human.childNodes.length) human.appendChild(el("span", "dash-muted", "–"));
      tr.appendChild(human);
      body.appendChild(tr);
    });
    table.appendChild(body);
    const wrap = el("div", "dash-table-wrap");
    wrap.appendChild(table);
    return wrap;
  }

  // ---------- Detail eines Prozesses ----------

  function showProcess(processId) {
    dash.processId = processId;
    dash.detail = null;
    loadDashboard(true);
  }

  function renderDetail() {
    const detail = dash.detail;
    if (!detail) return;
    const p = detail.process;
    const k = detail.kpis;

    dashTitle.textContent = p.name;
    dashSubtitle.textContent = `${formatProcessId(p.id)}${p.description ? " · " + p.description : ""}`;
    dashBack.hidden = false;
    dashFilters.hidden = true;
    dashTabs.hidden = true;

    const scroll = dashBody.scrollTop;
    dashBody.innerHTML = "";

    // Kopf
    const top = el("div", "dash-detail-top");
    const chips = el("div", "dash-chips");
    chips.append(startedPill(p), levelPill(p.autonomy_level), statePill(p.state),
      pill(p.status === "ACTIVE" ? "Aktiv" : "Inaktiv", p.status === "ACTIVE" ? "ok" : ""),
      el("span", "dash-muted", "angelegt " + relTime(p.created_at)));
    top.appendChild(chips);
    dashBody.appendChild(top);

    const kpis = el("div", "dash-kpis small");
    kpis.append(
      kpiTile("Entscheidungen", num(k.decisions)),
      kpiTile("Automatisch", num(k.auto)),
      kpiTile("Freigaben / Rückfragen", num(k.escalated), null, k.escalated ? "warn" : ""),
      kpiTile("Ø Konfidenz", k.avg_confidence === null ? "–" : k.avg_confidence.toFixed(2)),
      kpiTile("Belege", num(k.documents)),
      kpiTile("Chatnachrichten", num(k.messages))
    );
    dashBody.appendChild(kpis);

    const grid = el("div", "dash-grid");

    // Zeitstrahl der Entscheidungen
    const timeline = card("Ablauf: alle Aktionen des Agenten");
    const writes = detail.decisions.filter(d => d.risk !== "read");
    if (!writes.length) timeline.appendChild(emptyNote("Noch keine schreibenden Aktionen."));
    const list = el("ol", "dash-timeline");
    writes.forEach(d => {
      const li = el("li", "tl-item " + ((DECISION_INFO[d.decision] || [])[1] || ""));
      const date = parseDate(d.created_at);
      const head = el("div", "tl-head");
      head.append(el("span", "tl-time", date ? `${formatShortDate(date)} ${formatTime(date)}` : ""),
        decisionPill(d.decision), pill(d.risk || "–", "risk"));
      (d.rule_hits || []).forEach(h => head.appendChild(pill(RULE_INFO[h] || h, "rule")));
      if (d.human_action) head.appendChild(pill("Mensch: " + (HUMAN_INFO[d.human_action] || d.human_action), "human"));
      if (d.correct === true) head.appendChild(pill("✓ richtig", "ok"));
      if (d.correct === false) head.appendChild(pill("✗ falsch", "bad"));
      li.appendChild(head);
      li.appendChild(el("div", "tl-title", d.step_description || d.step_id));
      if (d.summary) li.appendChild(el("div", "tl-summary", d.summary));

      const meta = el("div", "tl-meta");
      meta.appendChild(confBar(d.conf_consistency));
      meta.appendChild(el("span", "dash-muted",
        (d.n_samples === 0 ? "Konfidenz vom Entwurf" : `${d.n_samples || "?"} Varianten · ${d.sampling_mode || "single"}`) +
        (d.threshold !== null && d.threshold !== undefined ? ` · Schwelle ${Number(d.threshold).toFixed(2)}` : "")));
      if (d.sample_models && typeof d.sample_models === "object") {
        Object.entries(d.sample_models).forEach(([model, v]) =>
          meta.appendChild(pill(`${model} ${v.winner}/${v.samples}`, "model")));
      }
      li.appendChild(meta);
      if (d.reason) li.appendChild(el("div", "tl-reason", d.reason));
      if (Array.isArray(d.variants) && d.variants.length) li.appendChild(renderVariants(d));
      list.appendChild(li);
    });
    timeline.appendChild(list);
    grid.appendChild(timeline);

    // Seitenspalte: Belege, Rechnungen, Log
    const side = el("div", "dash-side");

    const docs = card("Belege in ERPNext");
    if (!detail.documents.length) docs.appendChild(emptyNote("Noch keine Belege."));
    const docList = el("ul", "dash-list");
    detail.documents.forEach(d => {
      const li = el("li");
      li.append(el("span", null, DOCTYPE_DE[d.doctype] || d.doctype), docLink(d.doctype, d.docname));
      docList.appendChild(li);
    });
    docs.appendChild(docList);
    side.appendChild(docs);

    // E-Mails des Vorgangs: eingegangen, Entwürfe des Agenten, gesendet
    const mailCard = card("E-Mails");
    const mails = detail.mails || [];
    if (!mails.length) mailCard.appendChild(emptyNote("Keine E-Mails zu diesem Vorgang."));
    mails.slice().reverse().forEach(m => {
      const box = el("details", "dash-mail " + (m.direction === "out" ? "is-out" : "is-in"));
      box.open = dash.openVariants.has("mail-" + m.id);
      box.addEventListener("toggle", () => {
        if (box.open) dash.openVariants.add("mail-" + m.id);
        else dash.openVariants.delete("mail-" + m.id);
      });
      const head = el("summary");
      const [label, cls] = MAIL_STATUS_DE[m.status] || [m.status, ""];
      head.append(
        el("span", "dash-mail-dir", m.direction === "out" ? "↗" : "↙"),
        el("span", "dash-mail-subject", m.subject || "(ohne Betreff)"),
        pill(label, cls)
      );
      box.appendChild(head);
      const date = parseDate(m.at);
      box.appendChild(el("div", "dash-muted",
        (m.direction === "out" ? "an " + (m.recipient || "?") : "von " + (m.sender || "?")) +
        (date ? ` · ${formatShortDate(date)} ${formatTime(date)}` : "") + ` · #${m.id}`));
      box.appendChild(el("div", "dash-mail-body", m.body || ""));
      if (m.status === "draft") {
        box.appendChild(el("div", "dash-mail-hint",
          `Zum Versenden im Chat schreiben: „Sende Entwurf ${m.id}“ (mit Freigabe).`));
      }
      mailCard.appendChild(box);
    });
    side.appendChild(mailCard);

    const inv = card("Rechnungs-Mails");
    if (!detail.invoices.length) inv.appendChild(emptyNote("Keine Rechnung per E-Mail."));
    const invList = el("ul", "dash-list");
    detail.invoices.forEach(i => {
      const li = el("li");
      const info = i.invoice || {};
      const total = typeof info.total === "number" ? " · " + info.total.toFixed(2).replace(".", ",") + " €" : "";
      li.append(el("span", null, (info.bill_no || i.sender || "–") + total),
        pill(...(INVOICE_STATUS_DE[i.status] || [i.status, ""])));
      if (i.error) li.appendChild(el("div", "dash-muted", i.error));
      invList.appendChild(li);
    });
    inv.appendChild(invList);
    side.appendChild(inv);

    const log = card("Technischer Verlauf");
    const details = el("details", "dash-log");
    details.open = dash.logOpen;
    details.addEventListener("toggle", () => (dash.logOpen = details.open));
    details.appendChild(el("summary", null, `${detail.log.length} Einträge anzeigen`));
    const logBox = el("div", "dash-log-lines");
    detail.log.forEach(line => {
      const row = el("div", "dash-log-line k-" + line.kind);
      row.append(el("span", "dash-muted", line.time || ""), el("span", null, line.text));
      logBox.appendChild(row);
    });
    details.appendChild(logBox);
    log.appendChild(details);
    side.appendChild(log);

    grid.appendChild(side);
    dashBody.appendChild(grid);
    dashBody.scrollTop = scroll;
  }

  // ---------- Varianten einer Entscheidung ----------
  // decision_log.distribution: alle Antworten der Modelle, gruppiert.
  // Gewählte Variante mit allen Feldern, die anderen nur mit den Feldern,
  // in denen sie abweichen.

  const VARIANT_KIND = {
    missing: ["Angabe fehlt", "Das Modell hat gemeldet, dass ihm eine Information fehlt."],
    invalid: ["Unbrauchbar", "Die Antwort war ungültig (Format oder Pflichtfelder)."]
  };

  function fieldLabel(path) {
    return String(path).replace(/^data\./, "");
  }

  function fieldValue(value) {
    if (value === undefined) return "(fehlt)";
    if (value === null || value === "") return "–";
    return typeof value === "object" ? JSON.stringify(value) : String(value);
  }

  function renderVariants(decision) {

    const variants = decision.variants;
    const n = variants.reduce((sum, v) => sum + v.count, 0) || decision.n_samples || 1;

    const details = el("details", "dash-variants");
    details.open = dash.openVariants.has(decision.id);
    details.addEventListener("toggle", () => {
      if (details.open) dash.openVariants.add(decision.id);
      else dash.openVariants.delete(decision.id);
    });

    details.appendChild(el("summary", null, variants.length === 1
      ? `Gewählte Aktion anzeigen · alle ${n} Antworten gleich`
      : `${variants.length} Varianten · ${variants.map(v => `${v.count}/${n}`).join(" · ")}`));

    const chosen = variants.find(v => v.chosen) || variants[0];

    variants.forEach(v => {
      const box = el("div", "dash-var" + (v.chosen ? " is-chosen" : "") + (v.kind !== "action" ? " is-special" : ""));

      const head = el("div", "dash-var-head");
      const share = el("span", "dash-var-share");
      const bar = el("span", "dash-var-bar");
      const fill = el("span", "dash-var-fill");
      fill.style.width = Math.round(v.share * 100) + "%";
      bar.appendChild(fill);
      share.append(bar, el("strong", null, `${v.count}/${n}`));
      head.appendChild(share);

      if (v.chosen) head.appendChild(pill("gewählt", "ok"));
      if (VARIANT_KIND[v.kind]) head.appendChild(pill(VARIANT_KIND[v.kind][0], "bad"));
      Object.entries(v.models || {}).forEach(([model, count]) =>
        head.appendChild(pill(`${model} ${count}×`, "model")));
      box.appendChild(head);

      if (VARIANT_KIND[v.kind]) {
        box.appendChild(el("div", "dash-var-note", VARIANT_KIND[v.kind][1]));

      } else if (v.chosen) {
        const table = el("div", "dash-var-fields");
        Object.entries(v.fields || {}).forEach(([key, value]) =>
          table.append(el("span", "k", fieldLabel(key)), el("span", "v", fieldValue(value))));
        box.appendChild(table);

      } else if (v.diff && v.diff.length) {
        const table = el("div", "dash-var-fields");
        v.diff.forEach(key => {
          const val = el("span", "v");
          val.append(el("mark", null, fieldValue((v.fields || {})[key])));
          val.appendChild(el("span", "dash-var-was", "statt " + fieldValue((chosen.fields || {})[key])));
          table.append(el("span", "k", fieldLabel(key)), val);
        });
        box.appendChild(table);

      } else {
        box.appendChild(el("div", "dash-var-note", "Gleiche Felder wie die gewählte Variante."));
      }

      details.appendChild(box);
    });

    return details;
  }

  // ---------- Events ----------
  // (nur wenn das HTML das Dashboard enthält, sonst läuft die Seite wie bisher)

  if (dashView && $("#dashboardButton")) {

  $("#dashboardButton").addEventListener("click", () => openDashboard(null));
  // "Zum Chat": in der Detailansicht direkt in den Chat dieses Prozesses
  $("#dashClose").addEventListener("click", async () => {
    const id = dash.processId;
    closeDashboard();
    if (id && id !== activeProcessId) await selectProcess(id);
  });
  $("#dashRefresh").addEventListener("click", () => loadDashboard(true));
  dashTabs.querySelectorAll("[data-tab]").forEach(b => b.addEventListener("click", () => {
    dash.tab = b.dataset.tab;
    dashBody.scrollTop = 0;
    renderOverview();
  }));
  dashBack.addEventListener("click", () => {
    dash.processId = null;
    loadDashboard(!dash.data);
    if (dash.data) renderOverview();
  });
  [dashDays, dashLevel].forEach(s => s.addEventListener("change", () => loadDashboard(true)));
  [dashState, dashSearch].forEach(s => s.addEventListener("input", () => dash.data && renderOverview()));

  // Prozess-ID-Chip im Chat -> Dashboard mit diesem Prozess
  const openFromChip = () => activeProcessId && openDashboard(activeProcessId);
  processIdChip.addEventListener("click", openFromChip);
  processIdChip.addEventListener("keydown", e => {
    if (e.key === "Enter" || e.key === " ") { e.preventDefault(); openFromChip(); }
  });
  root.addEventListener("keydown", e => {
    if (e.key === "Escape" && dash.open) closeDashboard();
  });

  }


  // =====================================================
  // EVENTS
  // =====================================================

  newProcessButton.addEventListener("click", openCreateProcessDialog);
  newProcessForm.addEventListener("submit", createProcess);
  cancelNewProcess.addEventListener("click", closeCreateProcessDialog);
  newProcessDialog.addEventListener("click", event => {
    if (event.target === newProcessDialog) closeCreateProcessDialog();   // Klick auf Hintergrund
  });

  statusButton.addEventListener("click", toggleProcessStatus);
  chatForm.addEventListener("submit", handleSubmit);

  input.addEventListener("input", autoGrow);
  input.addEventListener("keydown", event => {
    if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
      event.preventDefault();
      chatForm.requestSubmit();
    }
  });

  micButton.addEventListener("click", () => (recorder ? stopRecording(true) : startRecording()));
  cancelRecordingButton.addEventListener("click", () => stopRecording(false));
  root.addEventListener("keydown", event => {
    if (event.key === "Escape" && recorder) stopRecording(false);
  });

  searchInput.addEventListener("input", () => {
    searchQuery = searchInput.value;
    renderProcesses();
  });

  callButton.addEventListener("click", () => (call.active ? endCall() : startCall()));
  callHangupButton.addEventListener("click", () => endCall());
  callMuteButton.addEventListener("click", toggleMute);
  callApproveButton.addEventListener("click", () => callButtonDecision("approve"));
  callRejectButton.addEventListener("click", () => callButtonDecision("reject"));
  window.addEventListener("beforeunload", () => endCall(true));
  videoButton.addEventListener("click", () => placeholder("Videocall"));
  logButton.addEventListener("click", () => toggleLogPanel());
  closeLogButton.addEventListener("click", () => toggleLogPanel(false));

  // =====================================================
  // DEMO-BACKEND (nur bei DEMO_MODE / ?demo=1)
  // =====================================================

  function createDemoBackend() {

    const now = Date.now();
    const minutesAgo = m => new Date(now - m * 60000).toISOString();
    const daysAgo = d => new Date(now - d * 86400000).toISOString();

    const demoClock = { anchor: Date.parse("2027-01-04T05:00:00Z"), real: Date.now(), speed: 120, paused: false };
    const procs = [
      { id: 42, origin: "goal", started_by: "agent", name: "Bestellung Holzschrauben", description: "Müller GmbH", status: "ACTIVE", autonomy_level: "L2", created_at: daysAgo(0) },
      { id: 41, origin: "web", started_by: "request", name: "Kundenauftrag Fenstermontage", description: "Fam. Schmidt", status: "ACTIVE", autonomy_level: "L2", created_at: daysAgo(1) },
      { id: 39, origin: "goal", started_by: "agent", name: "Lagerumbuchung Dämmmaterial", description: "Lager Nord → Baustelle", status: "ACTIVE", autonomy_level: "L3", created_at: daysAgo(2) },
      { id: 44, origin: "human", started_by: "human", name: "Zahlung Lieferant Müller", description: "Eingangsrechnung bezahlen", status: "ACTIVE", autonomy_level: "L2", created_at: daysAgo(0) },
      { id: 37, origin: "mail", started_by: "request", name: "Rechnung Badsanierung Weber", description: "Ausgangsrechnung", status: "ACTIVE", autonomy_level: "L1", created_at: daysAgo(4) },
      { id: 31, origin: "human", started_by: "human", name: "Inventur Kleinteile", description: "Abgeschlossen", status: "INACTIVE", autonomy_level: "L3", created_at: daysAgo(13) },
      { id: 28, origin: "human", started_by: "human", name: "Bestellung Fliesenkleber", description: "Pausiert", status: "INACTIVE", autonomy_level: "L2", created_at: daysAgo(19) }
    ];

    const msgs = {
      42: [
        { id: 1, role: "user", content: "Bitte bestell 500 Holzschrauben 4×40 bei der Müller GmbH. Lieferung bis Freitag.", created_at: minutesAgo(6) },
        {
          id: 2, role: "assistant", created_at: minutesAgo(5),
          content: "Alles klar! Ich habe einen Plan erstellt und die ersten Schritte bereits geprüft:",
          metadata: {
            steps: [
              { label: "Artikel „Holzschraube 4×40“ gefunden", status: "done", doctype: "Item", ref: "SCH-440" },
              { label: "Lagerbestand geprüft: 120 Stk.", status: "done", doctype: "Stock Ledger" },
              { label: "Lieferant Müller GmbH bestätigt", status: "done", doctype: "Supplier" },
              { label: "Bestellung über 500 Stk. anlegen (87,50 €)", status: "waiting", doctype: "Purchase Order" }
            ],
            confidence: 0.92,
            approval: { id: "apr-1", status: "pending" }
          }
        }
      ],
      41: [
        { id: 3, role: "user", content: "Bitte Montagetermin mit Fam. Schmidt abstimmen.", created_at: daysAgo(1) },
        { id: 4, role: "assistant", content: "Ich habe Fam. Schmidt zwei Termine vorgeschlagen.", created_at: daysAgo(1) },
        { id: 5, role: "assistant", content: "Fam. Schmidt hat **Dienstag, 8:00 Uhr** bestätigt. Soll ich das Team einplanen?", created_at: minutesAgo(40) }
      ],
      39: [
        { id: 6, role: "assistant", content: "Umbuchung vorbereitet.", created_at: daysAgo(2) },
        { id: 7, role: "assistant", content: "Erledigt: 40 Rollen Dämmmaterial von Lager Nord zur Baustelle gebucht (`MAT-STE-2026-00311`).", created_at: minutesAgo(90) }
      ],
      37: [
        { id: 8, role: "user", content: "Erstelle die Rechnung für die Badsanierung Weber.", created_at: daysAgo(4) },
        { id: 9, role: "assistant", content: "Entwurf liegt bereit – bitte prüfen, ich buche nichts ohne dich (L1).", created_at: daysAgo(4) }
      ],
      44: [
        { id: 10, role: "user", content: "Bitte die offene Rechnung von Müller bezahlen.", created_at: minutesAgo(3) },
        {
          id: 11, role: "assistant", created_at: minutesAgo(2),
          content: 'Step: Submit the Payment Entry to pay the supplier.\nI need your decision. Payments always need approval. Risk: payment.\nProposal (5/5 votes):\n- Submit Payment Entry\n- Document: ACC-PAY-2026-00081\nReply with "approve", "reject" or "cancel".'
        }
      ],
      31: [],
      28: []
    };

    let nextId = 100;
    const runs = {};

    function simulateAgent(pid, text) {

      const approved = /^approve|freigegeben|gib frei|passt/i.test(text);
      const rejected = /^cancel|abgelehnt/i.test(text);

      const steps = approved
        ? [
            { label: "Bestellung anlegen", status: "running", doctype: "Purchase Order" },
            { label: "Bestellung einreichen", status: "pending" },
            { label: "An Müller GmbH senden", status: "pending", doctype: "Email" }
          ]
        : [
            { label: "Anfrage verstehen", status: "running" },
            { label: "Daten in ERPNext prüfen", status: "pending" },
            { label: "Antwort formulieren", status: "pending" }
          ];

      runs[pid] = { text: approved ? "Führe freigegebene Bestellung aus …" : "Bearbeite Anfrage …", steps };

      let i = 0;
      const timer = setInterval(() => {
        steps[i].status = "done";
        i++;
        if (i < steps.length) {
          steps[i].status = "running";
          return;
        }
        clearInterval(timer);
        delete runs[pid];
        msgs[pid].push({
          id: nextId++, role: "assistant", created_at: new Date().toISOString(),
          content: approved && pid === "44"
            ? "Erledigt ✅ Payment Entry **ACC-PAY-2026-00081** wurde gebucht und an die Müller GmbH angewiesen."
            : approved
            ? "Erledigt ✅ Die Bestellung **PUR-ORD-2026-00187** wurde in ERPNext angelegt und an die Müller GmbH übermittelt. Ich melde mich bei der Auftragsbestätigung."
            : rejected
              ? "Alles klar, ich lege die Bestellung nicht an. Sag mir gern, was ich ändern soll."
              : "Verstanden (Demo-Antwort). Ich kümmere mich darum."
        });
      }, 1200);
    }

    return async function (endpoint, options = {}) {

      await new Promise(resolve => setTimeout(resolve, 120));

      const method = (options.method || "GET").toUpperCase();
      const body = options.body ? JSON.parse(options.body) : {};
      let m;

      if (endpoint === "/processes" && method === "GET") return procs.map(p => ({ ...p }));

      // Simulationsuhr (Demo): läuft nur in diesem Browser
      if (endpoint === "/clock") {
        const at = demoClock.anchor + (demoClock.paused ? 0 : (Date.now() - demoClock.real) * demoClock.speed);
        if (method === "POST") {
          demoClock.anchor = at + (body.jump_hours || 0) * 3600e3;
          demoClock.real = Date.now();
          if (body.seconds_per_hour) demoClock.speed = 3600 / body.seconds_per_hour;
          if (typeof body.paused === "boolean") demoClock.paused = body.paused;
        }
        const now = demoClock.anchor + (demoClock.paused ? 0 : (Date.now() - demoClock.real) * demoClock.speed);
        return { enabled: true, available: true, now: new Date(now).toISOString(), speed: demoClock.speed,
                 seconds_per_hour: 3600 / demoClock.speed, paused: demoClock.paused };
      }

      if (endpoint === "/processes" && method === "POST") {
        const p = { id: nextId++, ...body, status: "ACTIVE", created_at: new Date().toISOString() };
        procs.unshift(p);
        msgs[p.id] = [];
        return p;
      }

      if ((m = endpoint.match(/^\/processes\/(\d+)\/messages$/))) {
        const pid = m[1];
        msgs[pid] = msgs[pid] || [];
        if (method === "GET") return JSON.parse(JSON.stringify(msgs[pid]));
        msgs[pid].push({ id: nextId++, role: "user", content: body.message, created_at: new Date().toISOString() });
        simulateAgent(pid, body.message);
        return { ok: true };
      }

      if ((m = endpoint.match(/^\/processes\/(\d+)\/activity$/))) {
        const run = runs[m[1]];
        return run ? { running: true, text: run.text, steps: JSON.parse(JSON.stringify(run.steps)) } : { running: false };
      }

      if ((m = endpoint.match(/^\/processes\/(\d+)\/status$/))) {
        const p = procs.find(x => String(x.id) === m[1]);
        p.status = body.status;
        return { status: p.status };
      }

      throw new Error("Demo: unbekannter Endpoint " + endpoint);
    };
  }


  // =====================================================
  // SIMULATIONSUHR (GET/POST /clock, config/clock.py)
  // =====================================================
  // Eine Uhr für alle (Tabelle public.sim_clock): die Seite fragt alle
  // CLOCK_POLL_MS nach und rechnet dazwischen selbst weiter.

  const CLOCK_POLL_MS = 10000;
  const CLOCK_SPEEDS = [[30, "30 s/h"], [10, "10 s/h"], [1, "1 s/h"]];
  let clockState = null;
  let clockFetchedAt = 0;
  let clockBusy = false;
  let clockError = "";

  function clockNowMs() {
    if (!clockState) return null;
    const base = Date.parse(clockState.now);
    if (!clockState.enabled || clockState.paused) return clockState.enabled ? base : Date.now();
    return base + (performance.now() - clockFetchedAt) * clockState.speed;
  }

  function clockText(ms) {
    return new Date(ms).toLocaleString("de-DE", {
      weekday: "short", day: "2-digit", month: "2-digit", year: "numeric",
      hour: "2-digit", minute: "2-digit", timeZone: "Europe/Berlin"
    });
  }

  function clockBar() {
    // steht im HTML; fehlt es dort (älteres HTML im Block), legt das Skript es an
    let bar = root.querySelector("#simClock");
    if (!bar) {
      bar = el("div", "sim-clock");
      bar.id = "simClock";
      const head = root.querySelector(".sidebar-head");
      if (head) head.after(bar);
      else root.prepend(bar);
    }
    return bar;
  }

  function renderClock() {
    const bar = clockBar();
    bar.innerHTML = "";
    if (!clockState) {
      bar.append(el("div", "sim-clock-time muted", "🕐 Uhr lädt …"));
      if (clockError) bar.append(el("div", "sim-clock-note", `Backend /clock nicht erreichbar: ${clockError}`));
      return;
    }
    const sim = clockState.enabled && clockState.available;
    const time = el("div", "sim-clock-time", (sim ? "🕐 " : "") + clockText(clockNowMs()));
    time.id = "simClockTime";
    const note = el("div", "sim-clock-note",
      !clockState.enabled ? "Echtzeit (Simulationsuhr aus: SIM_CLOCK=on in .env)"
        : !clockState.available ? "Simulationsuhr fehlt in der DB (sql/014_sim_clock.sql)"
          : clockState.paused ? "Simulation angehalten" : `Simulation · ${speedLabel(clockState.seconds_per_hour)}`);
    bar.append(time, note);
    if (!sim) return;

    const controls = el("div", "sim-clock-controls");
    const pause = button("sim-btn" + (clockState.paused ? " is-active" : ""), clockState.paused ? "▶ Start" : "⏸ Pause");
    pause.title = clockState.paused ? "Simulation weiterlaufen lassen" : "Simulation anhalten";
    pause.addEventListener("click", () => changeClock({ paused: !clockState.paused }));
    controls.appendChild(pause);
    CLOCK_SPEEDS.forEach(([sec, label]) => {
      const active = !clockState.paused && Math.abs(clockState.seconds_per_hour - sec) < 0.01;
      const b = button("sim-btn" + (active ? " is-active" : ""), label);
      b.title = `${sec} echte Sekunden = 1 simulierte Stunde`;
      b.addEventListener("click", () => changeClock({ seconds_per_hour: sec, paused: false }));
      controls.appendChild(b);
    });
    const day = button("sim-btn", "+1 Tag");
    day.title = "Die simulierte Zeit 24 Stunden vorspulen";
    day.addEventListener("click", () => changeClock({ jump_hours: 24 }));
    controls.appendChild(day);
    bar.appendChild(controls);
  }

  function speedLabel(secondsPerHour) {
    if (Math.abs(secondsPerHour - 3600) < 1) return "Echtzeit";
    return `${Math.round(secondsPerHour * 10) / 10} s = 1 h`;
  }

  function tickClock() {
    const t = root.querySelector("#simClockTime");
    if (t && clockState) t.textContent = (clockState.enabled && clockState.available ? "🕐 " : "") + clockText(clockNowMs());
  }

  async function loadClock() {
    try {
      clockState = await apiRequest("/clock");
      clockFetchedAt = performance.now();
      clockError = "";
    } catch (error) {
      clockError = error.message || String(error);
    }
    renderClock();
  }

  async function changeClock(change) {
    if (clockBusy) return;
    clockBusy = true;
    try {
      clockState = await apiRequest("/clock", { method: "POST", body: JSON.stringify(change) });
      clockFetchedAt = performance.now();
      renderClock();
    } catch (error) {
      toast(`Uhr: ${error.message}`, "error");
    } finally {
      clockBusy = false;
    }
  }

  function startClock() {
    try {
      renderClock();
    } catch (error) {
      console.error("Simulationsuhr:", error);
    }
    loadClock().catch(error => console.error("Simulationsuhr:", error));
    setInterval(tickClock, 1000);
    setInterval(() => { if (!document.hidden) loadClock(); }, CLOCK_POLL_MS);
  }

  // =====================================================
  // INITIALISIERUNG
  // =====================================================

  startClock();
  loadProcesses();

})();