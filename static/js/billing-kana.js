// Candidate only. The server validates every save and every new output independently.
(() => {
  "use strict";
  const limits = new Map([
    ["collector_name_kana", 40], ["withdrawal_bank_name_kana", 15],
    ["withdrawal_branch_name_kana", 15], ["bank_name_kana", 15],
    ["branch_name_kana", 15], ["account_holder_kana", 30],
  ]);
  const allowed = /^[0-9A-Z .,/()｢｣ｱ-ﾝﾞﾟ-]*$/;
  const convert = value => value.replace(/[ｦｧｨｩｪｫｬｭｮｯｰ｡､･]/g,
    c => "ｵｱｲｳｴｵﾔﾕﾖﾂ-.,."["ｦｧｨｩｪｫｬｭｮｯｰ｡､･".indexOf(c)]);

  for (const field of document.querySelectorAll("input[name]")) {
    const limit = limits.get(field.name);
    if (!limit || field.type !== "text" || field.disabled || field.readOnly) continue;
    const message = document.createElement("span");
    message.className = "block text-sm text-amber-800 break-words";
    message.setAttribute("aria-live", "polite");
    const hint = document.createElement("span");
    const button = document.createElement("button");
    button.className = "rounded border border-indigo-300 px-3 py-1.5 text-xs font-medium text-indigo-700";
    button.type = "button";
    button.textContent = "候補を使う";
    message.append(hint, button);
    (field.closest("label") || field).after(message);
    const serverError = field.parentElement.querySelector(".mf-errors");
    const initial = field.value;
    function refresh() {
      const value = field.value;
      const invalid = !allowed.test(value);
      const candidate = convert(value);
      const suggest = invalid && allowed.test(candidate) && candidate.trim() === candidate && candidate.length <= limit;
      if (serverError) serverError.hidden = initial !== value;
      field.dataset.kanaError = invalid ? "半角カナの大文字・英大文字・数字・空白・許可記号を使ってください。" : "";
      if (!field.hasAttribute("data-field")) {
        field.setAttribute("aria-invalid", String(invalid || Boolean(serverError && !serverError.hidden)));
      }
      message.hidden = !invalid;
      button.hidden = !suggest;
      hint.textContent = !invalid ? "" : suggest
        ? "変換候補「" + candidate + "」を届出内容と照合してください。 "
        : field.dataset.kanaError + " 例　ｼｮ→ｼﾖ、ｯ→ﾂ、ｰ→-";
    }
    button.addEventListener("click", () => {
      refresh();
      if (button.hidden) return;
      field.value = convert(field.value);
      field.dispatchEvent(new Event("input", { bubbles: true }));
      field.focus();
    });
    field.addEventListener("input", refresh);
    window.addEventListener("pageshow", refresh);
    refresh();
  }
})();
