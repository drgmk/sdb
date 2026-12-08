(() => {
    const panel = document.getElementById("service-health");
    const button = document.getElementById("service-health-check");
    const status = document.getElementById("service-health-status");
    const results = document.getElementById("service-health-results");
    const rows = document.getElementById("service-health-rows");
    const names = {simbad: "SIMBAD", vizier: "VizieR", irsa: "IRSA", cds: "CDS bulk archive"};
    const dateFormat = new Intl.DateTimeFormat(undefined, {
        year: "numeric", month: "short", day: "numeric",
        hour: "numeric", minute: "2-digit", second: "2-digit", timeZoneName: "short",
    });
    let lastCheck = null;

    function cell(row, text) {
        const td = row.insertCell();
        td.textContent = text;
        return td;
    }

    function render(state) {
        button.disabled = state.running;
        if (state.checked_at !== lastCheck) {
            lastCheck = state.checked_at;
            rows.replaceChildren();
            for (const check of state.checks) {
                const row = rows.insertRow();
                const probe = check.probe;
                const service = cell(row, names[probe.service] || probe.service);
                const operation = document.createElement("small");
                operation.textContent = probe.operation;
                service.append(operation);
                cell(row, probe.endpoint).className = "service-health-endpoint";
                cell(row, probe.role);
                const result = cell(row, check.status === "ok" ? "OK" : check.status.replaceAll("_", " "));
                result.className = check.status === "ok" ? "catalog-status-current" : "excluded";
                const detail = document.createElement("small");
                detail.textContent = check.detail;
                result.append(detail);
                cell(row, check.elapsed_seconds.toFixed(2) + " s");
            }
            results.hidden = state.checks.length === 0;
        }
        const last = lastCheck ? "Last checked " + dateFormat.format(new Date(lastCheck)) : "";
        if (state.running) {
            status.textContent = last ? "Checking… · " + last : "Checking…";
        } else if (state.error) {
            status.textContent = "Check could not run: " + state.error + (last ? " · " + last : "");
        } else {
            status.textContent = last || "Not checked yet";
        }
    }

    async function request(method = "GET") {
        button.disabled = true;
        if (method === "POST") {
            status.textContent = "Starting check…";
        }
        try {
            const response = await fetch(panel.dataset.url, {
                method, cache: "no-store",
                headers: method === "POST" ? {"X-SDB-Token": panel.dataset.token} : {},
            });
            if (response.redirected || !response.headers.get("content-type")?.includes("application/json")) {
                throw new Error("unexpected response; reload the page and sign in if prompted");
            }
            const state = await response.json();
            if (!response.ok && !state.error) {
                throw new Error(state.detail || "HTTP " + response.status);
            }
            render(state);
            if (state.running) setTimeout(request, 1000);
        } catch (error) {
            status.textContent = "Could not read the service check: " + error.message;
            button.disabled = false;
        }
    }

    button.addEventListener("click", () => request("POST"));
    request();
})();
