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
