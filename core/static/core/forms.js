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

const calendarFields = 'input[type="date"], input[type="datetime-local"]';

function validateCalendar(field) {
    field.setCustomValidity("");
    const predecessor = field.dataset.after ? document.getElementById(field.dataset.after) : null;
    if (field.validity.badInput || field.validity.rangeOverflow) {
        field.setCustomValidity("Введите корректную дату с четырёхзначным годом.");
    } else if (field.validity.rangeUnderflow) {
        field.setCustomValidity("Дата раньше допустимой границы.");
    } else if (field.value && predecessor?.value && predecessor.validity.valid && field.valueAsNumber <= predecessor.valueAsNumber) {
        field.setCustomValidity("Дата и время окончания должны быть позже начала.");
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
