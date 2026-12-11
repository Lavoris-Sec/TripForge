function resetPendingForms() {
    for (const form of document.querySelectorAll("form[data-pending]")) {
        form.removeAttribute("aria-busy");
        for (const button of form.querySelectorAll("[data-original-label]")) {
            button.textContent = button.dataset.originalLabel;
            delete button.dataset.originalLabel;
            button.removeAttribute("aria-disabled");
        }
    }
}

document.addEventListener("submit", (event) => {
    const form = event.target;
    if (!form.matches("form[data-pending]")) return;
    if (form.getAttribute("aria-busy") === "true") {
        event.preventDefault();
        return;
    }
    form.setAttribute("aria-busy", "true");
    const button = event.submitter;
    if (button instanceof HTMLButtonElement) {
        button.dataset.originalLabel = button.textContent;
        button.textContent = "Подождите…";
        button.setAttribute("aria-disabled", "true");
    }
});

window.addEventListener("pageshow", resetPendingForms);

const manualReserve = document.querySelector("[data-manual-reserve]");
if (manualReserve) {
    const copy = manualReserve.querySelector("[data-reserve-copy]");
    const paste = manualReserve.querySelector("[data-reserve-paste]");
    const prompt = manualReserve.querySelector("[data-reserve-prompt]");
    const reply = manualReserve.querySelector('[name="source_notes"]');
    const status = manualReserve.querySelector("[data-reserve-status]");
    copy.hidden = false;
    paste.hidden = false;
    copy.addEventListener("click", async () => {
        try {
            await navigator.clipboard.writeText(prompt.value);
            status.textContent = "Запрос скопирован.";
        } catch {
            prompt.closest("details").open = true;
            prompt.focus();
            prompt.select();
            status.textContent = "Запрос выделен. Нажмите Ctrl+C.";
        }
    });
    paste.addEventListener("click", async () => {
        try {
            const text = await navigator.clipboard.readText();
            if (!text.trim()) {
                status.textContent = "Буфер обмена пуст.";
                return;
            }
            if (reply.maxLength >= 0 && text.length > reply.maxLength) {
                status.textContent = "Ответ слишком длинный. Скопируйте только JSON.";
                return;
            }
            reply.value = text;
            reply.focus();
            status.textContent = "Ответ вставлен. Сверьте источники перед импортом.";
        } catch {
            reply.focus();
            status.textContent = "Нажмите Ctrl+V, чтобы вставить ответ.";
        }
    });
}

function showHousingCopyButton() {
    const button = document.querySelector("[data-copy-housing-query]");
    if (button) button.hidden = false;
}

showHousingCopyButton();
document.addEventListener("click", async (event) => {
    const button = event.target.closest("[data-copy-housing-query]");
    if (!button) return;
    const section = button.closest("[data-housing-search]");
    const input = section.querySelector("#housing-search-query");
    const status = section.querySelector("[data-housing-copy-status]");
    try {
        await navigator.clipboard.writeText(input.value);
        status.textContent = "Параметры скопированы.";
    } catch {
        input.focus();
        input.select();
        status.textContent = "Параметры выделены. Нажмите Ctrl+C.";
    }
});

async function generateTrip(form, progress) {
    let finished = false;
    let timer;
    let lastMarkup = "";
    const poll = async () => {
        try {
            const response = await fetch(form.dataset.pipelineStatus, {cache: "no-store"});
            if (response.ok && !response.redirected && new URL(response.url).origin === location.origin) {
                const markup = await response.text();
                if (!finished && markup.trim() && lastMarkup !== markup) {
                    const page = new DOMParser().parseFromString(markup, "text/html");
                    progress.replaceChildren(...page.body.childNodes);
                    lastMarkup = markup;
                }
            }
        } catch {
            // A failed progress request must not interrupt the generation POST.
        } finally {
            if (!finished) timer = window.setTimeout(poll, 1200);
        }
    };
    progress.textContent = "Уточняем города и точки поездки.";
    timer = window.setTimeout(poll, 400);
    try {
        const response = await fetch(form.action, {method: "POST", body: new FormData(form)});
        if (!response.ok || !response.redirected || new URL(response.url).origin !== location.origin) {
            throw new Error("Generation request failed");
        }
        window.location.assign(response.url);
    } finally {
        finished = true;
        window.clearTimeout(timer);
    }
}

const generationForm = document.querySelector("form[data-pipeline-status]");
if (generationForm) {
    const progress = document.getElementById("pipeline-progress");
    generationForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (generationForm.getAttribute("aria-busy") === "true") return;
        try {
            await generateTrip(generationForm, progress);
        } catch {
            progress.textContent = "Запрос прервался. Обновите страницу для проверки результата.";
            resetPendingForms();
        }
    });
}

const createForm = document.querySelector("form[data-trip-create]");
if (createForm) {
    createForm.addEventListener("submit", async (event) => {
        if (event.submitter?.name !== "generate") return;
        event.preventDefault();
        if (createForm.getAttribute("aria-busy") === "true") return;
        const progress = document.getElementById("pipeline-progress");
        progress.textContent = "Сохраняем параметры поездки.";
        let detailUrl;
        try {
            // FormData omits the submit button. Saving first gives polling a concrete trip ID.
            const data = new FormData(createForm);
            const response = await fetch(createForm.action, {method: "POST", body: data});
            if (!response.ok || new URL(response.url).origin !== location.origin) throw new Error("Trip save failed");
            const page = new DOMParser().parseFromString(await response.text(), "text/html");
            if (!response.redirected) {
                const validated = page.querySelector("form[data-trip-create]");
                if (!validated) throw new Error("Missing validation details");
                createForm.replaceChildren(...validated.childNodes);
                document.dispatchEvent(new Event("tripforge:form-replaced"));
                createForm.querySelector(".errorlist")?.scrollIntoView();
                resetPendingForms();
                return;
            }
            detailUrl = response.url;
            const nextForm = page.querySelector("form[data-pipeline-status]");
            if (!nextForm) throw new Error("Missing generation form");
            nextForm.action = new URL(nextForm.getAttribute("action"), detailUrl).href;
            nextForm.dataset.pipelineStatus = new URL(nextForm.dataset.pipelineStatus, detailUrl).href;
            nextForm.elements.search_mode.value = data.get("search_mode");
            await generateTrip(nextForm, progress);
        } catch {
            if (detailUrl) window.location.assign(detailUrl);
            else {
                progress.textContent = "Не удалось получить подтверждение. Проверьте раздел «Мои поездки» перед повтором.";
                resetPendingForms();
            }
        }
    });
}

const copyCommand = document.querySelector("[data-copy-command]");
const refinement = document.querySelector("[data-refinement-status]");
if (refinement) {
    let remaining = 110;
    const pollRefinement = async () => {
        try {
            const response = await fetch(refinement.dataset.refinementStatus, {cache: "no-store"});
            if (response.ok && !response.redirected) {
                const {status, operator_pending: operatorPending, generation_pending: generationPending} = await response.json();
                if (!generationPending && refinement.hasAttribute("data-generation-pending")) {
                    location.reload();
                    return;
                }
                if (!generationPending && !operatorPending && !["queued", "running"].includes(status)) {
                    const detail = await fetch(location.href, {cache: "no-store"});
                    if (detail.ok && !detail.redirected) {
                        const page = new DOMParser().parseFromString(await detail.text(), "text/html");
                        for (const id of ["trip-refinement", "housing", "leisure", "schedule", "budget"]) {
                            const current = document.getElementById(id);
                            const updated = page.getElementById(id);
                            if (updated) current?.replaceWith(updated);
                            else if (id === "trip-refinement") current?.remove();
                        }
                        showHousingCopyButton();
                        return;
                    }
                }
            }
        } catch {
            // The preliminary draft is still usable during a failed status request.
        }
        if (--remaining > 0) window.setTimeout(pollRefinement, 4000);
        else refinement.textContent = "Уточнение ещё не получено. Черновик доступен.";
    };
    window.setTimeout(pollRefinement, 3000);
}

if (copyCommand) {
    const command = document.getElementById("telegram-link-command");
    const status = document.getElementById("telegram-copy-status");
    copyCommand.hidden = false;
    copyCommand.addEventListener("click", async () => {
        try {
            await navigator.clipboard.writeText(command.value);
            status.textContent = "Команда скопирована.";
        } catch {
            command.focus();
            command.select();
            status.textContent = "Команда выделена. Нажмите Ctrl+C или выберите «Копировать».";
        }
    });
}

const calendarFields = 'input[type="date"], input[type="datetime-local"], input[type="time"]';

function validateCalendar(field) {
    field.setCustomValidity("");
    const predecessor = field.dataset.after ? document.getElementById(field.dataset.after) : null;
    if (field.validity.badInput || field.validity.rangeOverflow) {
        field.setCustomValidity("Введите корректную дату с четырёхзначным годом.");
    } else if (field.validity.rangeUnderflow) {
        field.setCustomValidity("Дата раньше допустимой границы.");
    } else if (field.value && predecessor?.value && predecessor.validity.valid && field.valueAsNumber <= predecessor.valueAsNumber) {
        field.setCustomValidity(field.type === "time"
            ? "Время окончания должно быть позже начала."
            : "Дата и время окончания должны быть позже начала.");
    }
}

document.addEventListener("input", (event) => {
    if (!event.target.matches(calendarFields)) return;
    const overflow = event.target.validity.rangeOverflow;
    for (const field of event.target.form?.querySelectorAll(calendarFields) ?? []) {
        validateCalendar(field);
    }
    if (overflow) event.target.reportValidity();
});

const describeWait = document.querySelector("[data-describe-wait]");
if (describeWait && describeWait.querySelector("[data-describe-status]")) {
    const poll = async () => {
        try {
            const response = await fetch(describeWait.dataset.describeWait, {headers: {Accept: "application/json"}});
            const state = await response.json();
            if (!state.open || state.ready) {
                window.location.reload();
                return;
            }
        } catch {
            // A missed check is harmless; the next one follows.
        }
        window.setTimeout(poll, 2500);
    };
    window.setTimeout(poll, 2500);
}
