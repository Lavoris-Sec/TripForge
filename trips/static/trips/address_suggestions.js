function attachAddressSuggestions(input) {
    const form = input.form;
    const city = document.getElementById(input.dataset.suggestCity);
    const choice = document.getElementById(input.dataset.suggestChoice);
    const panel = document.createElement("ul");
    const status = document.createElement("small");
    panel.className = "address-suggestions";
    panel.hidden = true;
    status.setAttribute("aria-live", "polite");
    input.after(panel, status);
    input.autocomplete = "off";
    let timer;
    let version = 0;

    async function request(values) {
        const body = new URLSearchParams(values);
        body.set("csrfmiddlewaretoken", form.elements.csrfmiddlewaretoken.value);
        const response = await fetch(input.dataset.suggestUrl, {method: "POST", body});
        if (!response.ok) return {};
        return response.json();
    }

    function clear() {
        version++;
        clearTimeout(timer);
        panel.replaceChildren();
        panel.hidden = true;
        status.textContent = "";
        if (choice) choice.value = "";
    }

    city?.addEventListener("input", clear);
    input.addEventListener("keydown", (event) => {
        if (event.key === "Escape") clear();
    });
    input.addEventListener("input", () => {
        clear();
        const current = version;
        const query = input.value.trim();
        if (query.length < 3 || (city && !city.value.trim())) return;
        timer = setTimeout(async () => {
            try {
                const result = await request({q: query, city: city?.value || ""});
                if (version !== current || !input.isConnected) return;
                for (const item of result.items || []) {
                    const row = document.createElement("li");
                    const button = document.createElement("button");
                    button.type = "button";
                    button.className = "link-button";
                    button.textContent = item.label;
                    button.addEventListener("click", async () => {
                        input.value = item.value;
                        input.dispatchEvent(new Event("input"));
                        clear();
                        input.focus();
                        const selected = version;
                        if (!choice || !item.selection) return;
                        status.textContent = "Проверяем точность координат…";
                        try {
                            const reply = await request({selection: item.selection});
                            if (selected !== version) return;
                            choice.value = reply.point || "";
                            status.textContent = reply.point ? "Точные координаты подтверждены DaData." : "Адрес выбран.";
                        } catch {
                            if (selected === version) status.textContent = "Адрес выбран.";
                        }
                    });
                    row.append(button);
                    panel.append(row);
                }
                panel.hidden = !panel.childElementCount;
            } catch {
                // Manual form entry remains available.
            }
        }, 400);
    });
}

function initAddressSuggestions() {
    for (const input of document.querySelectorAll("input[data-suggest-url]:not([data-suggest-ready])")) {
        input.dataset.suggestReady = "1";
        attachAddressSuggestions(input);
    }
}

initAddressSuggestions();
document.addEventListener("tripforge:form-replaced", initAddressSuggestions);
