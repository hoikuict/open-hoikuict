(() => {
  "use strict";
  const page = document.getElementById("billing-bank");
  if (!page) return;

  function position(element) {
    return {top: element.getBoundingClientRect().top, width: innerWidth, height: innerHeight};
  }

  function reveal(element, point) {
    const top = (document.querySelector(".sb-viewbar")?.offsetHeight ||
      document.querySelector("header.sticky")?.offsetHeight || 0) + 12;
    const bottom = innerHeight - (document.querySelector(".bb-bar")?.offsetHeight || 0) - 12;
    const rect = element.getBoundingClientRect();
    const exact = point?.width === innerWidth && point.height === innerHeight &&
      point.top >= top && point.top + rect.height <= bottom;
    element.focus({preventScroll: true});
    window.scrollBy(0, rect.top - (exact ? point.top : (top + bottom - rect.height) / 2));
  }

  if (page.querySelector(".contract-month")) {
    // Only viewport geometry travels across the document navigation.
    const key = "billing-contract-position";
    let point;
    try {
      point = JSON.parse(sessionStorage.getItem(key));
      sessionStorage.removeItem(key);
    } catch { /* The URL fragment still identifies the correct row. */ }
    page.addEventListener("click", event => {
      const link = event.target.closest(".contract-row a.bb-btn");
      if (!link || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      try { sessionStorage.setItem(key, JSON.stringify(position(link))); } catch { /* optional */ }
    });
    const row = document.getElementById(location.hash.slice(1));
    if (row?.matches(".contract-row")) {
      const notice = page.querySelector("[data-contract-message]");
      if (notice) {
        notice.className = "";
        row.querySelector("h3").after(notice);
      }
      window.addEventListener("pageshow", () => requestAnimationFrame(() => {
        reveal(row.querySelector("a.bb-btn"), point);
      }), {once: true});
    }
    return;
  }

  const form = page.querySelector("form");
  const status = form.querySelector('[role="status"]');
  const verified = form.querySelector("#verified");
  const saved = form.dataset.saved === "1";
  const fields = [...form.querySelectorAll("[data-field]")];
  let preview, restore;
  let leaving = false;

  function changed() {
    const active = preview?.isConnected ? preview.querySelector("form") : form;
    const consent = active.querySelector("#verified");
    return consent ? Number(active.dataset.changed) > 0 || consent.checked
                   : fields.some(field => field.value !== field.dataset.original);
  }

  function setupConsent(review) {
    const checkbox = review.querySelector("#verified");
    const message = review.querySelector('[role="status"]');
    function refresh() {
      review.querySelector('[data-action="save"]').disabled = !checkbox.checked;
      message.textContent = checkbox.checked
        ? "照合済みです。まだ保存していません。"
        : "内容を確認し、表の下の照合欄にチェックしてください";
    }
    function clear() {
      checkbox.checked = false;
      refresh();
    }
    checkbox.addEventListener("change", refresh);
    review.querySelector('[data-action="modify"]').addEventListener("click", clear);
    clear();
    return clear;
  }

  // 入力中の案内用。テスト値などの判定と出力制限の解除はサーバーで行う。
  function formatError(field) {
    const value = field.value;
    if (value !== value.trim() || /[\x00-\x1f]/.test(value)) {
      return "先頭・末尾の空白や制御文字を取り除いてください。";
    }
    if (!value && field.required) return field.tagName === "SELECT" ? "選択してください。" : "入力してください。";
    const digits = Number(field.dataset.digits);
    if (digits && (!/^[0-9]+$/.test(value) || value.length !== digits)) {
      return "半角数字" + digits + "桁で入力してください。";
    }
    const limit = Number(field.dataset.byteLimit);
    if (limit) {
      if (field.dataset.kanaError) return field.dataset.kanaError;
      if (value.length > limit) return "半角" + limit + "バイト以内で入力してください。";
    }
    return "";
  }

  function setupEdit() {
    const groupList = form.querySelector(".bb-checklist");
    const gate = form.querySelector("#bb-gate");
    const stopped = Boolean(gate.closest(".bb-bad"));
    const prefix = form.elements.namedItem("customer_number_facility_code");
    let showErrors = Boolean(form.querySelector('[aria-invalid="true"]'));
    const bar = form.querySelector(".bb-bar");
    new ResizeObserver(() => {
      if (bar.offsetHeight) page.style.setProperty("--bb-actions-height", bar.offsetHeight + "px");
    }).observe(bar);
    const groups = [...groupList.querySelectorAll("button")].map(button => {
      const section = document.getElementById(button.getAttribute("aria-controls"));
      const controls = [...section.querySelectorAll("[data-field]")];
      button.addEventListener("click", () => reveal(controls.find(problem) || controls[0]));
      return { controls, count: button.querySelector("span") };
    });
    const messages = new Map(fields.map(field => {
      const element = document.getElementById("err-" + field.name);
      return [field, { element, originalMessage: element.textContent, initial: field.value }];
    }));
    function problem(field) {
      const { originalMessage, initial } = messages.get(field);
      return originalMessage && field.value === initial ? originalMessage : formatError(field);
    }

    function refresh() {
      const dirty = changed();
      if (showErrors) {
        for (const field of fields) {
          const error = problem(field);
          field.setAttribute("aria-invalid", error ? "true" : "false");
          messages.get(field).element.textContent = error;
        }
      }
      for (const { controls, count } of groups) {
        const issues = controls.filter(problem).length;
        count.textContent = issues ? issues + "項目を確認" : "入力済み";
        count.classList.toggle("bb-pass", !issues);
      }
      if (stopped) {
        if (!fields.some(problem)) gate.textContent = "内容を確認し、照合して保存すると判定が変わります。";
        else if (showErrors) gate.textContent = "赤い欄を修正してから、内容を確認し保存してください。";
        else gate.textContent = "必須項目を入力し、内容を照合して保存してください。";
      } else {
        gate.textContent = dirty ? "入力中の変更はまだ反映されません。" : "作成時に対象の家族口座も確認します。";
      }
      status.classList.toggle("bb-changed", dirty);
      status.textContent = dirty ? "未保存の変更があります" : saved ? "保存済みの設定を表示中" : "まだ登録されていません";
      form.querySelector("#bb-prefix").hidden = !saved || prefix.value === prefix.dataset.original;
    }
    groupList.hidden = false;
    form.addEventListener("input", refresh);
    window.addEventListener("pageshow", refresh);
    refresh();
    return screen => {
      showErrors = true;
      for (const [field, info] of messages) {
        info.initial = field.value;
        info.originalMessage = screen.querySelector("#" + info.element.id).textContent;
      }
      refresh();
      const first = form.querySelector('[aria-invalid="true"]');
      if (first) reveal(first);
    };
  }

  function setupDeparture(screen) {
    const dialog = screen.querySelector("#bb-discard");
    screen.querySelectorAll('a[data-action="billing"], a[data-action="cancelEdit"]').forEach(link => {
      link.addEventListener("click", event => {
        if (!changed() || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
        event.preventDefault();
        dialog.showModal();
      });
    });
    dialog.querySelector('[data-action="close"]').addEventListener("click", () => dialog.close());
    dialog.querySelector('[data-action="confirm"]').addEventListener("click", event => {
      if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      leaving = true;
      dialog.close();
    });
  }

  // Keep the editor in memory while showing the server's signed review. Neither
  // the inputs nor the selected text are copied into history or storage.
  function setupContractReview(displayErrors) {
    const title = document.title;
    let last, waiting, clearConsent, reviewTitle;
    function remember(event) {
      if (event.target.matches("[data-field]")) last = event.target;
    }
    form.addEventListener("focusin", remember);
    form.addEventListener("input", event => {
      remember(event);
      if (page.isConnected) preview = null;
    });

    function showPreview() {
      page.replaceWith(preview);
      document.title = reviewTitle;
      clearConsent();
      window.scrollTo(0, 0);
    }

    window.addEventListener("popstate", event => {
      waiting?.abort();
      if (event.state?.contractReview) {
        if (preview && page.isConnected) showPreview();
        return;
      }
      if (!preview?.isConnected) return;
      preview.replaceWith(page);
      document.title = title;
      restore();
    });
    window.addEventListener("pagehide", () => waiting?.abort());
    window.addEventListener("pageshow", () => {
      if (preview?.isConnected) clearConsent();
    });

    async function submit(event) {
      const button = event.submitter;
      const modifying = button?.dataset.action === "modify";
      const active = event.currentTarget;
      if (active !== form && !modifying) {
        // Only the existing, verified save form may commit the contract.
        leaving = true;
        return;
      }
      event.preventDefault();
      if (waiting) return;
      const controller = waiting = new AbortController();
      const timeout = setTimeout(() => controller.abort(), 15000);
      const screen = active.closest("#billing-bank");
      const field = last;
      const point = field && position(field);
      const selection = field?.selectionStart == null ? null : [field.selectionStart, field.selectionEnd];
      const oldY = window.scrollY;
      screen.inert = true;
      try {
        const response = await fetch(modifying ? button.formAction : active.action, {
          method: "POST", body: new URLSearchParams(new FormData(active)),
          mode: "same-origin", cache: "no-store", redirect: "error", signal: controller.signal
        });
        const html = new DOMParser().parseFromString(await response.text(), "text/html");
        if (!screen.isConnected || controller.signal.aborted) return;
        const next = html.querySelector("#billing-bank[data-contract]");
        if (response.status === 409 && next) {
          // Let the normal server-rendered conflict/lock screen take over.
          // These two endpoints only validate; a save is never retried.
          leaving = true;
          active.action = modifying ? button.formAction : active.action;
          HTMLFormElement.prototype.submit.call(active);
          return;
        }
        if (response.status === 400 && !modifying && next?.querySelector('[aria-invalid="true"]')) {
          screen.inert = false;
          screen.querySelector(':scope > [role="alert"]')?.remove();
          form.before(next.querySelector(':scope > [role="alert"]'));
          displayErrors(next);
          return;
        }
        if (!response.ok || !next) throw new Error();
        if (modifying) {
          history.back();
          return;
        }
        if (!next.querySelector("#verified") || !next.querySelector('[name="review_token"]')) throw new Error();
        preview = next;
        reviewTitle = html.title;
        restore = () => {
          if (!field) { window.scrollTo(0, oldY); return; }
          reveal(field, point);
          if (selection) field.setSelectionRange(...selection);
        };
        clearConsent = setupConsent(preview.querySelector("form"));
        setupDeparture(preview);
        preview.querySelector("form").addEventListener("submit", submit);
        history.pushState({contractReview: true}, "");
        showPreview();
      } catch {
        if (!screen.isConnected) return;
        const message = active.querySelector('[role="status"]');
        message.textContent = "確認できませんでした。接続とログイン状態を確認して、もう一度お試しください。";
      } finally {
        clearTimeout(timeout);
        screen.inert = false;
        waiting = null;
      }
    }
    form.addEventListener("submit", submit);
  }

  setupDeparture(page);
  if (verified) {
    window.addEventListener("pageshow", setupConsent(form));
  } else {
    const displayErrors = setupEdit();
    if (page.hasAttribute("data-contract")) setupContractReview(displayErrors);
  }
  const firstError = form.querySelector('[aria-invalid="true"]') || page.querySelector('[role="alert"]');
  if (firstError) reveal(firstError);
  form.addEventListener("submit", event => { if (!event.defaultPrevented) leaving = true; });
  window.addEventListener("pageshow", () => { leaving = false; });
  window.addEventListener("beforeunload", event => {
    if (leaving || !changed()) return;
    event.preventDefault();
    event.returnValue = true;
  });
})();
