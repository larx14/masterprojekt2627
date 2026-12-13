/*
 * Quick-reply buttons for the ERPNext chat page:
 * "Goods received" / "Invoice received" / "Cancel process".
 *
 * Paste this at the END of the existing page script. Adjust the three
 * values in QR_CONFIG to the names in your page (marked with ADJUST).
 *
 * How it works:
 * - The backend reports in GET /processes/{id}/activity what the agent
 *   is waiting for: {"waiting": {"actions": [{label, message, kind}]}}.
 * - The buttons appear above the chat input while the agent waits.
 * - A click puts the button's message into the chat input and clicks the
 *   existing send button. So it is a normal chat message: same 409
 *   check, same polling, same chat history as typing it.
 */

const QR_CONFIG = {
    // ADJUST: id of the chat input field (textarea / input)
    inputSelector: "#chatInput",
    // ADJUST: id of the send button
    sendButtonSelector: "#sendButton",
    // ADJUST: how the page knows the open chat (process id), e.g. a global variable
    getProcessId: () => window.currentProcessId,
    pollMs: 1500,
};

function qrContainer() {
    let box = document.getElementById("quickReplies");
    if (box) return box;

    const input = document.querySelector(QR_CONFIG.inputSelector);
    if (!input) return null;

    box = document.createElement("div");
    box.id = "quickReplies";
    box.style.cssText = "display:none; gap:8px; margin:6px 0; flex-wrap:wrap;";
    input.parentElement.insertBefore(box, input);
    return box;
}

function qrSend(message) {
    const input = document.querySelector(QR_CONFIG.inputSelector);
    const send = document.querySelector(QR_CONFIG.sendButtonSelector);
    if (!input || !send) return;

    input.value = message;
    input.dispatchEvent(new Event("input", { bubbles: true }));
    send.click();
    qrRender(null);  // hide at once; the backend hides them too
}

function qrRender(waiting) {
    const box = qrContainer();
    if (!box) return;

    box.innerHTML = "";
    if (!waiting || !Array.isArray(waiting.actions) || !waiting.actions.length) {
        box.style.display = "none";
        return;
    }

    for (const action of waiting.actions) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = action.label;            // textContent: no HTML injection
        button.className = action.kind === "cancel" ? "btn btn-default btn-sm" : "btn btn-primary btn-sm";
        button.addEventListener("click", () => {
            if (action.kind === "cancel" && !confirm("Stop the process here?")) return;
            qrSend(action.message);
        });
        box.appendChild(button);
    }
    box.style.display = "flex";
}

let qrLastKey = "";

async function qrPoll() {
    const processId = QR_CONFIG.getProcessId();
    if (!processId) {
        qrRender(null);
        return;
    }

    try {
        const response = await fetch(`${API_BASE_URL}/processes/${processId}/activity`);
        if (!response.ok) return;
        const activity = await response.json();

        const waiting = activity.running ? null : activity.waiting;
        const key = processId + JSON.stringify(waiting);
        if (key !== qrLastKey) {          // only redraw on change
            qrLastKey = key;
            qrRender(waiting);
        }
    } catch (error) {
        // backend not reachable: keep the current buttons
    }
}

setInterval(qrPoll, QR_CONFIG.pollMs);
qrPoll();
