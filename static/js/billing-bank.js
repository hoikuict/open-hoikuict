(() => {
  "use strict";
  const page = document.getElementById("billing-bank");
  if (!page) return;

  const form = page.querySelector("form");
  const status = form.querySelector('[role="status"]');
  const verified = form.querySelector("#verified");
  const saved = form.dataset.saved === "1";
  const fields = [...form.querySelectorAll("[data-field]")];
  const dialog = page.querySelector("#bb-discard");
  let leaving = false;

  function changed() {
    return verified
      ? Number(form.dataset.changed) > 0 || verified.checked
      : fields.some(field => field.value !== field.dataset.original);
  }

  function refreshConsent() {
    form.querySelector('[data-action="save"]').disabled = !verified.checked;
    status.textContent = verified.checked
      ? "照合済みです。まだ保存していません。"
      : "内容を確認し、表の下の照合欄にチェックしてください";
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
      if (!/^[0-9A-Z .()/｡-ﾟ-]*$/.test(value)) return "半角カナ・英大文字・数字・空白・記号 - . ( ) / を使ってください。";
      if (value.length > limit) return "半角" + limit + "バイト以内で入力してください。";
    }
    return "";
  }

  function setupEdit() {
    const groupList = form.querySelector(".bb-checklist");
    const gate = form.querySelector("#bb-gate");
    const stopped = Boolean(gate.closest(".bb-bad"));
    const prefix = form.elements.namedItem("customer_number_facility_code");
    const showErrors = Boolean(form.querySelector('[aria-invalid="true"]'));
    const groups = [...groupList.querySelectorAll("button")].map(button => {
      const section = document.getElementById(button.getAttribute("aria-controls"));
      const controls = [...section.querySelectorAll("[data-field]")];
      button.addEventListener("click", () => (controls.find(problem) || controls[0]).focus());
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
  }

  if (verified) {
    // 戻る操作などでブラウザーがチェック状態を復元しても再照合を求める。
    function clearConsent() {
      verified.checked = false;
      refreshConsent();
    }
    clearConsent();
    window.addEventListener("pageshow", clearConsent);
    verified.addEventListener("change", refreshConsent);
    form.querySelector('[data-action="modify"]').addEventListener("click", clearConsent);
  } else {
    setupEdit();
  }

  const firstError = form.querySelector('[aria-invalid="true"]') || page.querySelector('[role="alert"]');
  if (firstError) firstError.focus();

  page.querySelectorAll('a[data-action="billing"], a[data-action="cancelEdit"]').forEach(link => {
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
  form.addEventListener("submit", () => { leaving = true; });
  window.addEventListener("pageshow", () => { leaving = false; });
  window.addEventListener("beforeunload", event => {
    if (leaving || !changed()) return;
    event.preventDefault();
    event.returnValue = true;
  });
})();
