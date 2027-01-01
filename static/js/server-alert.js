(() => {
  const panel = document.getElementById("server-alert");
  if (!panel) return;

  const data = panel.dataset;
  const views = JSON.parse(data.views);
  const labels = JSON.parse(data.labels);
  const details = panel.querySelector("details");
  const close = panel.querySelector("button");
  const clock = new Intl.DateTimeFormat("ja-JP", {
    timeZone: "Asia/Tokyo", hour: "2-digit", minute: "2-digit", hourCycle: "h23"
  });
  let lastRead = clock.format(new Date());
  let failures = 0;
  let busy = false;
  let stopped = false;
  let dismissTimer;
  let dismissed = null;

  function dismiss() {
    dismissed = data.node + data.at;
    panel.hidden = true;
    clearTimeout(dismissTimer);
  }

  close.addEventListener("click", dismiss);
  if (data.kind === "ok") dismissTimer = setTimeout(dismiss, Number(data.remaining) * 1000);

  function show({kind, node, at, remaining}) {
    if (kind !== "ok" && kind !== "unknown") dismissed = null;
    if (data.kind === kind && data.node === node && data.at === at) return;
    clearTimeout(dismissTimer);
    Object.assign(data, {kind, node, at, remaining});
    panel.hidden = true;
    details.open = false;
    if (kind === "normal" || (kind === "ok" && (remaining <= 0 || dismissed === node + at))) return;

    const view = views[kind];
    const peer = node === "a" ? labels.b : labels.a;
    const format = text => text.replace("{peer}", peer).replace("{active}", labels[node]);
    panel.setAttribute("role", kind === "lost" ? "alert" : "status");
    panel.querySelector("path").setAttribute("d", view.path);
    panel.querySelector("h2").textContent = format(view.title);
    panel.querySelector(".stamp").textContent = (view.prefix || "") + at + (view.suffix || "");
    panel.querySelector(".message").textContent = format(view.message);
    details.hidden = !view.hint;
    details.querySelector("p").textContent = format(view.hint || "");
    close.hidden = kind !== "ok";
    panel.hidden = false;
    if (kind === "ok") dismissTimer = setTimeout(dismiss, remaining * 1000);
  }

  async function refresh() {
    if (busy || stopped || document.hidden) return;
    busy = true;
    const controller = new AbortController();
    const timeout = setTimeout(() => controller.abort(), 6000);
    try {
      const response = await fetch("/staff/server-alert", {
        cache: "no-store", credentials: "same-origin", redirect: "manual", signal: controller.signal
      });
      if (response.type === "opaqueredirect" || [401, 403, 404].includes(response.status)) {
        stopped = true;
        panel.hidden = true;
        clearTimeout(dismissTimer);
        clearInterval(interval);
        document.removeEventListener("visibilitychange", refresh);
        return;
      }
      if (!response.ok) throw new Error();
      const state = await response.json();
      if (!["normal", "lost", "sync", "ok", "unknown"].includes(state.kind) ||
          !["a", "b"].includes(state.node) || !/^([01]\d|2[0-3]):[0-5]\d$/.test(state.at) ||
          !Number.isInteger(state.remaining) || state.remaining < 0 || state.remaining > 30) {
        throw new Error();
      }
      show(state);
      failures = 0;
      lastRead = clock.format(new Date());
    } catch {
      // A short missed poll is expected during failover. Never infer a specific failure from it.
      if (++failures >= 2) show({kind: "unknown", node: data.node, at: lastRead, remaining: 0});
    } finally {
      clearTimeout(timeout);
      busy = false;
    }
  }

  const interval = setInterval(refresh, 8000);
  document.addEventListener("visibilitychange", refresh);
})();
