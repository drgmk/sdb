(() => {
  const status = document.getElementById("queue-status");
  const label = status.querySelector("span");
  const cold = status.dataset.cold === "true";
  const version = Number(status.dataset.version);

  async function poll() {
    try {
      const response = await fetch(status.dataset.endpoint, {cache: "no-store"});
      if (response.redirected || response.status === 401 || response.status === 403) {
        label.textContent = "Reload to check the review queue.";
        return;
      }
      if (!response.ok) throw new Error(response.statusText);
      const state = await response.json();
      if (state.state === "error") {
        label.textContent = "Could not update the review queue."
          + (cold ? "" : " Showing the previous queue.");
        return;
      }
      if (cold && state.version > version) {
        window.location.reload();
        return;
      }
      if (state.state === "ready") {
        label.textContent = "An updated review queue is ready.";
        return;
      }
      const progress = state.total
        ? ` ${state.processed.toLocaleString()} of ${state.total.toLocaleString()} targets checked.`
        : "";
      label.textContent = (cold ? "Preparing" : "Updating") + " the review queue."
        + progress + (cold ? "" : " Showing the previous queue.");
      setTimeout(poll, 2000);
    } catch {
      setTimeout(poll, 5000);
    }
  }
  setTimeout(poll, 1000);
})();
