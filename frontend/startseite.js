// Startfläche auf /app/home (ERPNext Custom HTML Block "Erik Startseite").
// Erik sagt live, was ansteht. Lampe: grün = läuft, orange = wartet auf dich,
// grau = Backend nicht erreichbar. Nur lesende Abfragen.

const API = "http://127.0.0.1:8000";
const POLL_MS = 10000;

const box = root_element.querySelector(".erik");
const hello = root_element.querySelector("[data-hello]");
const news = root_element.querySelector("[data-news]");
const lager = root_element.querySelector("[data-lager]");
const LAGER_TEXT = lager.textContent;

// Stunde der Geschäftszeit (simulierte Uhr, GET /clock), bis sie da ist die echte
let businessHour = null;

async function loadClock() {
  try {
    const clock = await get("/clock");
    const hour = parseInt(String(clock.local || "").slice(11, 13), 10);
    businessHour = Number.isNaN(hour) ? null : hour;
  } catch (error) {
    businessHour = null;                         // ohne Uhr: echte Zeit
  }
}

function greet() {
  const hour = businessHour === null ? new Date().getHours() : businessHour;
  const word = hour < 5 ? "Hallo" : hour < 11 ? "Guten Morgen" : hour < 18 ? "Hallo" : "Guten Abend";
  const full = (window.frappe && frappe.session && frappe.session.user_fullname) || "";
  const first = full.trim().split(/\s+/)[0];
  hello.textContent = first && first !== "Administrator" ? `${word}, ${first}!` : `${word}!`;
}

async function get(path) {
  const response = await fetch(API + path);
  if (!response.ok) throw new Error(response.status);
  return response.json();
}

function setLamp(state) {
  box.classList.toggle("is-on", state === "on");
  box.classList.toggle("is-waiting", state === "waiting");
}

function tell(processes, states) {
  const inState = state => processes.filter(p => (states[p.id] || {}).state === state);
  const waiting = inState("waiting_user");
  const running = inState("running");
  const parts = [];

  if (running.length === 1) parts.push(`Ich arbeite gerade an „${running[0].name}“.`);
  if (running.length > 1) parts.push(`Ich arbeite gerade an ${running.length} Prozessen.`);
  if (waiting.length === 1) parts.push(`„${waiting[0].name}“ wartet auf dich.`);
  if (waiting.length > 1) parts.push(`${waiting.length} Prozesse warten auf dich, zuletzt „${waiting[0].name}“.`);
  if (!parts.length) parts.push("Alles erledigt. Sag mir, was die Bäckerei als Nächstes braucht.");

  news.textContent = parts.join(" ");
  setLamp(waiting.length ? "waiting" : "on");
}

function tellLager(inbound, outbound) {
  const parts = [];
  if (inbound.length) parts.push(inbound.length === 1 ? "1 Lieferung annehmen" : `${inbound.length} Lieferungen annehmen`);
  if (outbound.length) parts.push(outbound.length === 1 ? "1 Auftrag rausschicken" : `${outbound.length} Aufträge rausschicken`);
  lager.textContent = parts.join(", ") || "Gerade nichts zu tun";
  lager.classList.toggle("due", parts.length > 0);
}

async function refresh() {
  if (document.hidden || !box.offsetParent) return;
  try {
    const [processes, states] = await Promise.all([get("/processes"), get("/processes/activity")]);
    tell([...processes].sort((a, b) => String(b.created_at).localeCompare(String(a.created_at))), states);
  } catch (error) {
    news.textContent = "Ich bin gerade nicht erreichbar. Starte das Backend auf deinem Rechner, dann bin ich wieder da.";
    setLamp("off");
    lager.textContent = LAGER_TEXT;
    lager.classList.remove("due");
    return;
  }
  try {
    tellLager(...(await Promise.all([get("/warehouse/inbound"), get("/warehouse/outbound")])));
  } catch (error) {
    lager.textContent = LAGER_TEXT;              // ERPNext kurz nicht erreichbar
    lager.classList.remove("due");
  }
}

greet();
loadClock().then(greet);
setTimeout(refresh, 0);
const timer = setInterval(() => {
  if (!box.isConnected) return clearInterval(timer);   // Seite verlassen
  loadClock().then(greet);
  refresh();
}, POLL_MS);
