"use strict";

const KEY = document.querySelector('meta[name="console-key"]').content;
const $ = (selector, root = document) => root.querySelector(selector);
const ui = {
    linkState: $("[data-link-state]"), queue: $("[data-queue]"), recent: $("[data-recent]"), count: $("[data-count]"),
    empty: $("[data-empty]"), idle: $("[data-idle]"), form: $("[data-request]"), kind: $("[data-kind]"),
    title: $("[data-title]"), deadline: $("[data-deadline]"), needsWeb: $("[data-needs-web]"), prompt: $("[data-prompt]"),
    copy: $("[data-copy]"), copyState: $("[data-copy-state]"), chat: $("[data-chat]"), openChat: $("[data-open-chat]"),
    answer: $("[data-answer]"), paste: $("[data-paste]"), localCheck: $("[data-local-check]"),
    verifyRow: $("[data-verify-row]"), verified: $("[data-verified]"), problems: $("[data-problems]"),
    send: $("[data-send]"), release: $("[data-release]"), cancel: $("[data-cancel]"), draftNote: $("[data-draft-note]"),
    notify: $("[data-notify]"), sound: $("[data-sound]"), log: $("[data-log]"),
    pilotMissing: $("[data-pilot-missing]"), pilotControls: $("[data-pilot-controls]"),
    pilotEnabled: $("[data-pilot-enabled]"), pilotSite: $("[data-pilot-site]"), pilotAutoTake: $("[data-pilot-auto-take]"),
    pilotAutoSend: $("[data-pilot-auto-send]"), pilotMode: $("[data-pilot-mode]"), pilotPhase: $("[data-pilot-phase]"),
    pilotOne: $("[data-autopilot-one]"),
};
let state = {requests: [], recent: [], autopilot: {}};
let current = null;   // the request open in the work area (with prompt)
let known = new Set();
let firstLoad = true;

async function call(method, path, body) {
    const response = await fetch(path, {
        method, headers: {"X-Console-Key": KEY, "Content-Type": "application/json"},
        body: body === undefined ? undefined : JSON.stringify(body),
    });
    return response.json();
}

function minutes(seconds) {
    const m = Math.floor(seconds / 60), s = seconds % 60;
    return m >= 60 ? `${Math.floor(m / 60)} ч ${m % 60} мин` : `${m}:${String(s).padStart(2, "0")}`;
}

function draftKey(id) { return `tripforge-draft:${id}`; }

function beep() {
    if (!ui.sound.checked) return;
    try {
        const audio = new AudioContext();
        const tone = audio.createOscillator();
        const gain = audio.createGain();
        tone.frequency.value = 660;
        gain.gain.setValueAtTime(0.08, audio.currentTime);
        gain.gain.exponentialRampToValueAtTime(0.0001, audio.currentTime + 0.35);
        tone.connect(gain).connect(audio.destination);
        tone.start();
        tone.stop(audio.currentTime + 0.35);
    } catch { /* Sound is optional. */ }
}

function announce(items) {
    const fresh = items.filter((item) => !known.has(item.id));
    items.forEach((item) => known.add(item.id));
    if (firstLoad || !fresh.length) return;
    beep();
    if ("Notification" in window && Notification.permission === "granted" && document.hidden) {
        new Notification("TripForge: новый запрос к ИИ", {body: fresh[0].title});
    }
}

function renderQueue() {
    const items = state.requests;
    ui.count.textContent = items.length ? `(${items.length})` : "";
    document.title = items.length ? `(${items.length}) Консоль ИИ — TripForge` : "Консоль ИИ — TripForge";
    ui.empty.hidden = items.length > 0;
    ui.queue.replaceChildren(...items.map((item) => {
        const li = document.createElement("li");
        const button = document.createElement("button");
        button.type = "button";
        button.dataset.id = item.id;
        if (current && current.id === item.id) button.setAttribute("aria-current", "true");
        const title = document.createElement("span");
        title.className = "row-title";
        title.textContent = item.title;
        const meta = document.createElement("span");
        meta.className = "row-meta";
        const parts = [item.kind_label, `осталось ${minutes(item.seconds_left)}`];
        if (item.needs_web) parts.push("нужен поиск в интернете");
        if (item.claimed_by) {
            parts.push(`взял: ${item.claimed_by}`);
            meta.classList.add("taken");
        }
        if (item.seconds_left < 60) meta.classList.add("urgent");
        meta.textContent = parts.join(", ");
        button.append(title, meta);
        button.addEventListener("click", () => open(item.id));
        li.append(button);
        return li;
    }));
    ui.recent.replaceChildren(...state.recent.map((item) => {
        const li = document.createElement("li");
        li.textContent = `${item.title}: ${statusWord(item.status)}`;
        return li;
    }));
}

function statusWord(status) {
    return {done: "ответ применён", answered: "ответ принят", expired: "время вышло", cancelled: "отменён",
            failed: "не удалось"}[status] || status;
}

function renderLink() {
    ui.linkState.classList.toggle("offline", !state.connected);
    ui.linkState.textContent = state.connected
        ? `Связь с сайтом ${state.site} есть. Консоль: ${state.console}.`
        : (state.error || "Подключаюсь к сайту…");
}

function renderPilot() {
    const pilot = state.autopilot || {};
    ui.pilotMissing.hidden = !!pilot.available;
    ui.pilotControls.hidden = !pilot.available;
    ui.pilotOne.hidden = !pilot.available || !pilot.enabled;
    if (!pilot.available) return;
    ui.pilotEnabled.checked = !!pilot.enabled;
    ui.pilotAutoTake.checked = !!pilot.auto_take;
    ui.pilotAutoSend.checked = !!pilot.auto_send;
    ui.pilotMode.textContent = pilot.mode || "";
    ui.pilotPhase.textContent = pilot.enabled ? `Сейчас: ${pilot.phase}${pilot.current ? ` («${pilot.current}»)` : ""}` : "";
    if (!ui.pilotSite.options.length) {
        for (const [value, label] of Object.entries(pilot.sites || {})) ui.pilotSite.add(new Option(label, value));
    }
    ui.pilotSite.value = pilot.site;
    if (current && pilot.drafts && pilot.drafts[current.id] && !ui.answer.value.trim()) {
        ui.answer.value = pilot.drafts[current.id];
        ui.draftNote.hidden = false;
        checkLocally();
    }
}

function renderLog() {
    ui.log.replaceChildren(...(state.log || []).map((entry) => {
        const li = document.createElement("li");
        li.textContent = `${entry.at} ${entry.text}`;
        return li;
    }));
}

function renderDeadline() {
    if (!current) return;
    const item = state.requests.find((row) => row.id === current.id);
    if (!item) {
        ui.deadline.textContent = "Запрос закрыт: время вышло, его отменили или ответ уже принят.";
        ui.deadline.classList.add("urgent");
        ui.send.disabled = true;
        return;
    }
    ui.send.disabled = false;
    ui.deadline.textContent = `Ответ нужен в течение ${minutes(item.seconds_left)}. Попыток с ошибкой: ${item.rejected_answers}.`;
    ui.deadline.classList.toggle("urgent", item.seconds_left < 60);
}

async function refresh() {
    try {
        state = await call("GET", "/api/state");
    } catch {
        state = {...state, connected: false, error: "Окно консоли потеряло связь с программой консоли. Она запущена?"};
    }
    announce(state.requests || []);
    firstLoad = false;
    renderLink();
    renderQueue();
    renderPilot();
    renderLog();
    renderDeadline();
}

async function open(id) {
    if (current && current.id !== id) saveDraft();
    const detail = await call("POST", `/api/requests/${id}/claim`, {});
    if (detail.error && !detail.prompt) {
        alert(detail.error);
        return;
    }
    current = detail;
    ui.idle.hidden = true;
    ui.form.hidden = false;
    ui.kind.textContent = detail.kind_label + (detail.trip ? `, поездка «${detail.trip}»` : "");
    ui.title.textContent = detail.title;
    ui.needsWeb.hidden = !detail.needs_web;
    ui.verifyRow.hidden = !detail.needs_check;
    ui.verified.checked = false;
    ui.prompt.value = detail.prompt;
    ui.answer.value = localStorage.getItem(draftKey(id)) || "";
    ui.draftNote.hidden = true;
    ui.problems.hidden = true;
    ui.copyState.textContent = "";
    checkLocally();
    renderQueue();
    renderDeadline();
    renderPilot();
    ui.copy.focus();
}

function saveDraft() {
    if (!current) return;
    if (ui.answer.value.trim()) localStorage.setItem(draftKey(current.id), ui.answer.value);
    else localStorage.removeItem(draftKey(current.id));
}

function findJson(text) {
    const fenced = [...text.matchAll(/```(?:json)?\s*([\s\S]*?)```/gi)].map((match) => match[1]);
    const start = text.indexOf("{");
    const candidates = [text.trim(), ...fenced, start >= 0 ? text.slice(start, text.lastIndexOf("}") + 1) : ""];
    for (const candidate of candidates) {
        try {
            const value = JSON.parse(candidate.replace(/[“”]/g, '"'));
            if (value && typeof value === "object" && !Array.isArray(value)) return value;
        } catch { /* try the next candidate */ }
    }
    return null;
}

function checkLocally() {
    const text = ui.answer.value;
    if (!text.trim()) {
        ui.localCheck.textContent = "";
        return;
    }
    const value = findJson(text);
    if (!value) {
        ui.localCheck.textContent = "JSON не найден. Скопируйте ответ целиком.";
        return;
    }
    const rows = Array.isArray(value.items) ? `, записей: ${value.items.length}` : "";
    ui.localCheck.textContent = `JSON найден${rows}. Точную проверку сделает сайт.`;
}

async function send(event) {
    event.preventDefault();
    if (!current || ui.send.disabled) return;
    ui.send.setAttribute("aria-busy", "true");
    ui.problems.hidden = true;
    try {
        const result = await call("POST", `/api/requests/${current.id}/answer`,
                                  {answer: ui.answer.value, verified: ui.verified.checked});
        if (result.ok) {
            localStorage.removeItem(draftKey(current.id));
            if (state.autopilot.available) await call("POST", "/api/autopilot", {forget_draft: current.id});
            const notes = (result.notes || []).join(" ");
            showIdle(`Ответ принят. ${notes}`.trim());
        } else {
            const problems = result.problems && result.problems.length ? result.problems : [result.error || "Ответ не принят."];
            ui.problems.replaceChildren(...problems.map((text) => Object.assign(document.createElement("li"), {textContent: text})));
            ui.problems.hidden = false;
        }
    } finally {
        ui.send.removeAttribute("aria-busy");
        refresh();
    }
}

function showIdle(message) {
    current = null;
    ui.form.hidden = true;
    ui.idle.hidden = false;
    const note = ui.idle.querySelector(".accepted") || document.createElement("p");
    note.className = "accepted";
    note.setAttribute("role", "status");
    note.textContent = message || "";
    ui.idle.prepend(note);
    const next = state.requests.find((item) => !item.claimed_by);
    if (next) ui.queue.querySelector(`[data-id="${next.id}"]`)?.focus();
}

ui.copy.addEventListener("click", async () => {
    try {
        await navigator.clipboard.writeText(ui.prompt.value);
        ui.copyState.textContent = "Скопировано. Вставьте в чат ИИ.";
    } catch {
        ui.prompt.closest("details").open = true;
        ui.prompt.select();
        ui.copyState.textContent = "Текст выделен: нажмите Ctrl+C.";
    }
});
ui.paste.addEventListener("click", async () => {
    try {
        ui.answer.value = await navigator.clipboard.readText();
        checkLocally();
        saveDraft();
    } catch {
        ui.answer.focus();
        ui.localCheck.textContent = "Нажмите Ctrl+V, чтобы вставить ответ.";
    }
});
ui.answer.addEventListener("input", () => { checkLocally(); saveDraft(); });
ui.form.addEventListener("submit", send);
document.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey) && current) ui.form.requestSubmit();
});
ui.chat.value = localStorage.getItem("tripforge-chat") || ui.chat.value;
ui.openChat.href = ui.chat.value;
ui.chat.addEventListener("change", () => {
    localStorage.setItem("tripforge-chat", ui.chat.value);
    ui.openChat.href = ui.chat.value;
});
ui.release.addEventListener("click", async () => {
    if (!current) return;
    saveDraft();
    const result = await call("POST", `/api/requests/${current.id}/release`, {});
    if (!result.ok) {
        ui.localCheck.textContent = result.error;
        refresh();
        return;
    }
    showIdle("Запрос вернулся в очередь. Черновик ответа сохранён.");
    refresh();
});
ui.cancel.addEventListener("click", async () => {
    if (!current || !confirm("Отменить запрос? Сайт продолжит без ответа ИИ.")) return;
    const result = await call("POST", `/api/requests/${current.id}/cancel`, {reason: "Отменено в консоли."});
    if (!result.ok) {
        ui.localCheck.textContent = result.error;
        refresh();
        return;
    }
    localStorage.removeItem(draftKey(current.id));
    showIdle("Запрос отменён.");
    refresh();
});
ui.pilotOne.addEventListener("click", async () => {
    if (!current) return;
    await call("POST", `/api/requests/${current.id}/autopilot`, {});
    ui.localCheck.textContent = "Запрос передан автопилоту. Ответ появится здесь.";
});
for (const [element, name] of [[ui.pilotEnabled, "enabled"], [ui.pilotAutoTake, "auto_take"], [ui.pilotAutoSend, "auto_send"]]) {
    element.addEventListener("change", async () => {
        state.autopilot = await call("POST", "/api/autopilot", {[name]: element.checked});
        renderPilot();
    });
}
ui.pilotSite.addEventListener("change", () => call("POST", "/api/autopilot", {site: ui.pilotSite.value}));

ui.sound.checked = localStorage.getItem("tripforge-sound") !== "0";
ui.sound.addEventListener("change", () => localStorage.setItem("tripforge-sound", ui.sound.checked ? "1" : "0"));
if ("Notification" in window && Notification.permission === "default") {
    ui.notify.hidden = false;
    ui.notify.addEventListener("click", async () => {
        await Notification.requestPermission();
        ui.notify.hidden = true;
    });
}

// Keep the lease while a person works on the open request.
setInterval(() => { if (current) call("POST", `/api/requests/${current.id}/claim`, {}); }, 60000);
setInterval(refresh, 2000);
refresh();
