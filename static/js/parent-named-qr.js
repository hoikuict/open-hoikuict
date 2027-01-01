(() => {
  const controls = document.querySelector(".nqr-controls");
  document.querySelectorAll(".nqr-controls form[data-confirm], form[data-trial-cancel]").forEach((form) => {
    form.addEventListener("submit", (event) => {
      if (!window.confirm(form.dataset.confirm)) event.preventDefault();
    });
  });
  if (!controls) return;
  controls.querySelector("[data-nqr-print]")?.addEventListener("click", () => window.print());
  controls.querySelectorAll("[data-trial-issue]").forEach((issue) => {
    const check = issue.elements.confirmed;
    const submit = issue.querySelector('button[type=submit]');
    check.addEventListener("change", () => { submit.disabled = !check.checked; });
    window.addEventListener("pageshow", () => { check.checked = false; submit.disabled = true; });
  });

  const panel = controls.querySelector("#nqr-support");
  if (!panel) return;
  const open = controls.querySelector("[data-nqr-open]");
  const close = panel.querySelector("[data-nqr-close]");
  const form = panel.querySelector("form");
  const checked = form.elements.confirmed;
  const display = form.querySelector("button");
  const error = form.querySelector("[role=alert]");
  const result = panel.querySelector("[data-nqr-result]");
  const code = result.querySelector("code");
  let timeout, pending;

  function hide() {
    // Discard a late response even when the user has already reopened the panel.
    pending?.abort();
    pending = null;
    clearTimeout(timeout);
    code.textContent = "";
    result.hidden = true;
    error.hidden = true;
    error.textContent = "";
    form.hidden = false;
    checked.checked = false;
    display.disabled = true;
    panel.hidden = true;
    open.setAttribute("aria-expanded", "false");
    close.textContent = "閉じる";
  }

  hide();
  open.hidden = false;
  open.addEventListener("click", () => {
    if (!panel.hidden) return hide();
    panel.hidden = false;
    open.setAttribute("aria-expanded", "true");
    checked.focus();
  });
  close.addEventListener("click", () => { hide(); open.focus(); });
  checked.addEventListener("change", () => {
    if (pending) hide();
    display.disabled = !checked.checked;
  });
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (pending || !checked.checked || panel.hidden || form.hidden) return;
    const request = new AbortController();
    pending = request;
    display.disabled = true;
    error.hidden = true;
    const started = Date.now();
    try {
      const response = await fetch(form.getAttribute("action"), {
        method: "POST", body: new FormData(form), signal: request.signal,
        credentials: "same-origin", redirect: "error", cache: "no-store",
        headers: { Accept: "application/json" },
      });
      const data = await response.json();
      if (request.signal.aborted || document.hidden) return;
      const trial = form.hasAttribute("data-trial-reveal");
      const detail = trial ? data.error : data.detail;
      if (!response.ok && typeof detail === "string") {
        error.textContent = detail;
        error.hidden = false;
        return;
      }
      const remaining = Math.min(30, Number(trial ? data.seconds ?? 30 : data.seconds)) * 1000 - Math.max(0, Date.now() - started);
      if (!response.ok || !/^\d{6}$/.test(data.code) || !(remaining > 0)) throw new Error();
      form.hidden = true;
      code.textContent = data.code;
      result.hidden = false;
      close.textContent = "今すぐ隠す";
      close.focus();
      timeout = setTimeout(hide, remaining);
    } catch {
      if (request.signal.aborted) return;
      error.textContent = "コードを表示できません。画面を更新して送信状況を確認してください。";
      error.hidden = false;
    } finally {
      if (pending === request) {
        pending = null;
        display.disabled = !checked.checked;
      }
    }
  });

  ["beforeprint", "blur", "pagehide", "pageshow"].forEach((name) => window.addEventListener(name, hide));
  document.addEventListener("visibilitychange", () => { if (document.hidden) hide(); });
  document.addEventListener("keydown", (event) => { if (event.key === "Escape") hide(); });
  document.addEventListener("click", (event) => { if (event.target.closest("a")) hide(); });
  document.addEventListener("submit", (event) => { if (event.target !== form) hide(); }, true);
})();
