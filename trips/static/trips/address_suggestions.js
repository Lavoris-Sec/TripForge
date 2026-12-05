function attachAddressSuggestions(input) {
    const form = input.form;
    const city = document.getElementById(input.dataset.suggestCity);
    const choice = document.getElementById(input.dataset.suggestChoice);
    const wrapper = document.createElement("div");
    const panel = document.createElement("ul");
    const status = document.createElement("small");
    wrapper.className = "address-picker";
    panel.id = input.id + "-suggestions";
    panel.className = "address-suggestions";
    panel.hidden = true;
    panel.setAttribute("role", "listbox");
    panel.setAttribute("aria-label", "Подсказки адреса");
    status.setAttribute("aria-live", "polite");
    input.before(wrapper);
    wrapper.append(input, panel);
    wrapper.after(status);
    input.autocomplete = "off";
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-controls", panel.id);
    input.setAttribute("aria-expanded", "false");
    let timer;
    let version = 0;
    let lookups = 0;
    let items = [];
    let active = -1;
    let choosing = false;

    async function request(values) {
        const body = new URLSearchParams(values);
        body.set("csrfmiddlewaretoken", form.elements.csrfmiddlewaretoken.value);
        const response = await fetch(input.dataset.suggestUrl, {method: "POST", body});
        return response.ok ? response.json() : {};
    }

    function close() {
        lookups++;
        clearTimeout(timer);
        panel.replaceChildren();
        panel.hidden = true;
        input.setAttribute("aria-expanded", "false");
        input.removeAttribute("aria-activedescendant");
        items = [];
        active = -1;
    }

    function reset() {
        version++;
        close();
        status.textContent = "";
        if (choice) choice.value = "";
    }

    async function choose(index) {
        const item = items[index];
        if (!item) return;
        reset();
        input.value = item.value;
        choosing = true;
        input.dispatchEvent(new Event("input", {bubbles: true}));
        choosing = false;
        input.focus();
        const selected = version;
        if (!choice || !item.selection) return;
        status.textContent = "Проверяем точность координат…";
        try {
            const reply = await request({selection: item.selection});
            if (selected !== version) return;
            choice.value = reply.point || "";
            status.textContent = reply.point ? "Координаты здания подтверждены." : "Адрес выбран.";
        } catch {
            if (selected === version) status.textContent = "Адрес выбран.";
        }
    }

    city?.addEventListener("input", reset);
    input.addEventListener("blur", close);
    input.addEventListener("keydown", (event) => {
        if (event.key === "Escape") {
            if (!panel.hidden) event.preventDefault();
            close();
        } else if (!panel.hidden && ["ArrowDown", "ArrowUp"].includes(event.key)) {
            event.preventDefault();
            const step = event.key === "ArrowDown" ? 1 : -1;
            active = active < 0 && step < 0 ? items.length - 1 : (active + step + items.length) % items.length;
            for (const [index, option] of Array.from(panel.children).entries()) {
                option.setAttribute("aria-selected", String(index === active));
            }
            const option = panel.children[active];
            input.setAttribute("aria-activedescendant", option.id);
            option.scrollIntoView({block: "nearest"});
        } else if (event.key === "Enter" && active >= 0) {
            event.preventDefault();
            choose(active);
        }
    });
    input.addEventListener("input", () => {
        if (choosing) return;
        reset();
        const current = lookups;
        const query = input.value.trim();
        if (query.length < 3 || (city && !city.value.trim())) return;
        timer = setTimeout(async () => {
            try {
                const result = await request({q: query, city: city?.value || ""});
                if (lookups !== current || document.activeElement !== input) return;
                items = result.items || [];
                for (const [index, item] of items.entries()) {
                    const row = document.createElement("li");
                    row.id = panel.id + "-" + index;
                    row.setAttribute("role", "option");
                    row.setAttribute("aria-selected", "false");
                    row.textContent = item.label;
                    row.addEventListener("mousedown", event => event.preventDefault());
                    row.addEventListener("click", () => choose(index));
                    panel.append(row);
                }
                panel.hidden = !items.length;
                input.setAttribute("aria-expanded", String(!panel.hidden));
                status.textContent = items.length ? "Подсказок: " + items.length : "";
            } catch {
                // A manual address can still be submitted.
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
