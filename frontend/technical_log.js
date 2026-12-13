/*
 * Technical log of a chat (process) for the "technical log" button.
 *
 * Backend: GET /processes/{id}/log  (services/log_service.py)
 *   {"waiting": bool,
 *    "lines": [{"time": "18:06:12", "kind": "gate", "run": 2, "text": "..."}],
 *    "decisions": [rows of public.decision_log]}
 *
 * Use: in the click handler of your existing button
 *     showTechnicalLog(processId, document.getElementById("<your log container>"));
 * The container can be any empty <div> (e.g. in a modal or side panel).
 */

const LOG_COLORS = {
    run: "#1f6feb",     // new run
    plan: "#6e7781",
    prep: "#8c959f",
    gate: "#8250df",    // governance decision
    human: "#bf8700",   // answer of the employee
    wait: "#0a7d55",    // waiting point
    step: "#24292f",
    result: "#1a7f37",
    error: "#cf222e",
    other: "#8c959f",
};

async function showTechnicalLog(processId, container) {
    if (!processId || !container) return;
    container.textContent = "Lade Log …";

    let log;
    try {
        const response = await fetch(`${API_BASE_URL}/processes/${processId}/log`);
        if (!response.ok) throw new Error(`HTTP ${response.status}`);
        log = await response.json();
    } catch (error) {
        container.textContent = `Log konnte nicht geladen werden: ${error.message}`;
        return;
    }

    container.innerHTML = "";
    container.style.fontFamily = "ui-monospace, SFMono-Regular, Consolas, monospace";
    container.style.fontSize = "12px";
    container.style.lineHeight = "1.5";

    if (!log.lines || !log.lines.length) {
        container.textContent = "Noch keine Einträge.";
        return;
    }

    let lastRun = null;
    for (const line of log.lines) {
        if (line.run !== lastRun && line.kind === "run") {
            lastRun = line.run;
            const separator = document.createElement("div");
            separator.style.cssText = "border-top:1px solid #d0d7de; margin:8px 0 4px;";
            container.appendChild(separator);
        }

        const row = document.createElement("div");
        row.style.whiteSpace = "pre-wrap";
        row.style.color = LOG_COLORS[line.kind] || LOG_COLORS.other;
        if (line.kind === "run" || line.kind === "result") row.style.fontWeight = "600";

        // textContent: log texts may contain user input, never render them as HTML
        row.textContent = `${line.time ? line.time + "  " : ""}${line.text}`;
        container.appendChild(row);
    }

    container.scrollTop = container.scrollHeight;
}
