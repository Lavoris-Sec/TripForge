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
