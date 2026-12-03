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

const generationForm = document.querySelector("form[data-pipeline-status]");
if (generationForm) {
    const progress = document.getElementById("pipeline-progress");
    let active = false;
    generationForm.addEventListener("submit", async (event) => {
        event.preventDefault();
        if (active) return;
        active = true;
        let finished = false;
        let timer;
        const poll = async () => {
            try {
                const response = await fetch(generationForm.dataset.pipelineStatus, {cache: "no-store"});
                if (response.ok && !response.redirected) {
                    const markup = await response.text();
                    if (!finished && progress.innerHTML !== markup) progress.innerHTML = markup;
                }
            } catch {
                // A failed progress request must not interrupt the generation POST.
            } finally {
                if (!finished) timer = window.setTimeout(poll, 1200);
            }
        };
        timer = window.setTimeout(poll, 400);
        try {
            const response = await fetch(generationForm.action, {
                method: "POST",
                body: new FormData(generationForm),
            });
            if (!response.ok || !response.redirected) throw new Error("Generation request failed");
            window.location.assign(response.url);
        } catch {
            progress.insertAdjacentText("afterbegin", "Запрос прервался. Обновите страницу для проверки результата. ");
            resetPendingForms();
            active = false;
        } finally {
            finished = true;
            window.clearTimeout(timer);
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
