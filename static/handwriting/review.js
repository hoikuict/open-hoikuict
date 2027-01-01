// 手書き文書から既存の「文書の確認依頼」へ提出する。
(() => {
  'use strict';
  const extensions = ['.pdf','.docx','.doc','.xlsx','.xls','.odt','.txt','.png','.jpg','.jpeg'];
  const states = {pending:'確認待ち',approved:'確認済み',returned:'差し戻し'};
  const sizeText = size => (size / 1024).toFixed(1) + ' KB';
  const timeText = ms => new Date(ms).toLocaleString('ja-JP',{
    year:'numeric',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit',timeZone:'Asia/Tokyo',
  });
  const escape = s => String(s ?? '').replace(/[&<>"']/g, c => ({
    '&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;',
  })[c]);
  function pngBytes(src) {
    const prefix = 'data:image/png;base64,';
    if (!src?.startsWith(prefix)) return 0;
    const length = src.length - prefix.length;
    if (length % 4) return 0;
    return length * 3 / 4 - (src.endsWith('==') ? 2 : src.endsWith('=') ? 1 : 0);
  }
  function fileError(bytes, files) {
    if (files.length > 4) return '完成画像を含めて5件まで添付できます。追加の文書は4件までです。';
    let total = bytes;
    for (const file of files) {
      const dot = file.name.lastIndexOf('.');
      if (dot < 1 || !extensions.includes(file.name.slice(dot).toLowerCase())) {
        return '「' + file.name + '」は添付できません。Word・PDF・Excel・画像・テキストを選んでください。';
      }
      if (!file.size) return '空のファイルは添付できません。';
      if (file.size > 10 * 1024 * 1024) return '添付ファイルは1件10MBまでです。';
      total += file.size;
    }
    if (!bytes) return '完成画像を読み込めませんでした。原稿を開き直してください。';
    if (bytes > 10 * 1024 * 1024) return '完成画像が10MBを超えています。画像を減らしてから再度お試しください。';
    if (total > 20 * 1024 * 1024) return '添付ファイルは完成画像を含めて合計20MBまでです。';
    return '';
  }
  function field(id, label, limit, rows) {
    const attrs = `name="${id}" id="dr-${id}" maxlength="${limit}" aria-describedby="dr-${id}-count"`;
    return `<div class="dr-field">
      <label for="dr-${id}">${label}${id==='title'?'<span class="dr-required">必須</span>':''}</label>
      <small id="dr-${id}-count"></small>
      ${rows ? `<textarea ${attrs} rows="${rows}"></textarea>` : `<input ${attrs} required>`}
    </div>`;
  }
  function openReview(options, compose) {
    if (document.getElementById('drawing-review')) return;
    const item = compose ? options : options.item;
    const {kind,src,title,ownerName} = item;
    const canDecide = !compose && options.isAdmin && item.status === 'pending';
    const canEdit = !compose && options.isOwner && typeof options.onEdit === 'function';
    const map = kind === 'map';
    const bytes = pngBytes(src);
    const filename = (compose ? title : item.draftTitle) + '.png';
    const files = compose ? [] : item.attachments || [];

    let busy = false;
    const dialog = document.createElement('dialog');
    dialog.id = 'drawing-review';
    dialog.className = 'kg-dialog';
    dialog.setAttribute('aria-labelledby','dr-heading');
    const $ = selector => dialog.querySelector(selector);
    const cancel = compose ? 'キャンセル' : '閉じる';
    const proof = `<div class="dr-proof">
      <div class="dr-line"><strong>${compose?'提出する完成画像':'提出時の完成画像'}</strong>
        <button type="button" data-review="zoom" aria-pressed="false">拡大</button></div>
      <div class="dr-image"><img data-review="proof" alt="${map?'散歩マップ':'手書きお便り'}の完成画像"></div>
      <a class="dr-download" data-review="download"><span>${escape(filename)}</span><small>${sizeText(bytes)}</small></a>
      <p class="dr-muted">${map?escape(item.attribution):'方眼を除いた仕上がりです。'}</p>
    </div>`;
    const request = compose ? `
      <p class="dr-context">${escape(ownerName)}　→　<strong>管理者</strong></p>
      ${field('title','件名',200)}
      ${field('body','確認してほしい内容',20000,6)}
      <div class="dr-files">
        <div class="dr-line"><label for="dr-attachments">文書を添付</label><small id="dr-total"></small></div>
        <div class="dr-base">完成画像 1件を添付済み <small>必須</small></div>
        <div id="dr-extra"></div>
        <label class="dr-picker kg-btn">＋ ファイルを追加
          <input id="dr-attachments" name="attachments" type="file" multiple accept="${extensions.join(',')}" aria-describedby="dr-limits">
        </label>
        <p id="dr-limits" class="dr-muted">完成画像を含めて5件まで。1件10MB、合計20MBまで。<br>PDF、Word、Excel、ODT、TXT、PNG、JPEG</p>
      </div>
    ` : `
      <div class="dr-line"><span class="dr-state ${item.status==='returned'?'returned':''}">${states[item.status]}</span>
        <small>${escape(ownerName)}　${timeText(item.created)}</small></div>
      <h3>${escape(title)}</h3>
      <p class="dr-message">${escape(item.body || '本文なし')}</p>
      ${files.length?'<div><strong>追加の添付文書</strong><div id="dr-extra"></div></div>':''}
      ${canDecide ? `<div class="dr-result">${field('note','確認コメント',5000,4)}
        <p class="dr-muted">差し戻す場合はコメントが必要です。</p></div>` : ''}
      ${item.status === 'pending' ? '' : `<div class="dr-result">
        <strong>確認コメント</strong>
        <p class="dr-muted">${escape(item.reviewer)}　${timeText(item.decided)}</p>
        <p class="dr-message">${escape(item.note || 'コメントなし')}</p>
      </div>`}
    `;
    dialog.innerHTML = `<form novalidate>
      <div class="kg-dhead"><h2 id="dr-heading">${compose?'文書の確認依頼':'文書の確認'}</h2>
        <button type="button" class="kg-btn plain" aria-label="閉じる" data-review="close">
          <svg width="18" height="18" viewBox="0 0 18 18" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M3 3L15 15M15 3L3 15"/></svg>
        </button>
      </div>
      <div class="dr-body">
        <p class="dr-info">${compose?'提出先は管理者です。職員への共有や保護者への配信は行いません。':'提出時の内容です。元の下書きの変更は反映されません。'}</p>
        <div class="dr-layout">${proof}<div class="dr-fields">${request}</div></div>
      </div>
      <div class="dr-error" role="alert" hidden></div>
      <div class="kg-dfoot">
        ${compose?'<p class="dr-help" role="status">提出時に自分の下書きも保存します。提出済みの文書は変更できません。修正後は新しい依頼として提出してください。</p>':''}
        <button type="button" class="kg-btn" data-review="cancel">${cancel}</button>
        ${canEdit?'<button type="button" class="kg-btn" data-review="edit">自分の下書きを開く</button>':''}
        ${compose?`<button type="button" data-review="save-copy" class="kg-btn primary" hidden>別の原稿として保存</button>
          <button type="submit" class="kg-btn primary">管理者に確認を依頼する</button>`:''}
        ${canDecide?`<button type="submit" class="kg-btn primary" name="decision" value="approved">確認済みにする</button>
          <button type="submit" class="kg-btn dr-return" name="decision" value="returned">差し戻す</button>`:''}
      </div>
    </form>`;
    const form = $('form');
    const error = $('.dr-error');
    const img = $('[data-review="proof"]');
    const copyButton = $('[data-review="save-copy"]');
    const submitButton = $('[type="submit"]');
    function warn(message='', target) {
      error.hidden = !message;
      error.textContent = message;
      dialog.querySelectorAll('[aria-invalid]').forEach(el=>el.removeAttribute('aria-invalid'));
      if (target) {
        target.setAttribute('aria-invalid','true');
        target.focus();
      }
    }
    function changed() {
      return compose ? form.elements.title.value !== title || !!form.elements.body.value || files.length > 0
        : canDecide && !!form.elements.note.value;
    }
    function guardNavigation(event) {
      if (!busy && !changed()) return;
      event.preventDefault();
      event.returnValue = '';
    }
    function close() {
      window.removeEventListener('beforeunload',guardNavigation);
      dialog.close();
      dialog.remove();
    }
    function cancelReview() {
      if (busy) return;
      if (changed() && !window.confirm(compose ?
        '入力した件名・確認内容と追加の添付を破棄して閉じますか？' : '入力した確認コメントを破棄して閉じますか？')) return;
      close();
    }
    function setBusy(value) {
      busy = value;
      if (busy) form.setAttribute('aria-busy','true');
      else form.removeAttribute('aria-busy');
      for (const el of form.elements) el.disabled = busy;
    }
    function renderFiles() {
      const extra = $('#dr-extra');
      if (!extra) return;
      extra.replaceChildren();
      files.forEach((file,index) => {
        const row = document.createElement(compose?'div':'a');
        row.className = compose?'dr-file':'dr-download';
        row.innerHTML = `<span>${escape(file.name)}</span><small>${sizeText(file.size)}</small>`;
        if (compose) {
          const remove = document.createElement('button');
          remove.type = 'button';
          remove.dataset.review = 'remove';
          remove.textContent = '削除';
          remove.setAttribute('aria-label',file.name + ' を削除');
          remove.onclick = () => {
            if (busy) return;
            files.splice(index,1);
            warn();
            renderFiles();
          };
          row.append(remove);
        } else {
          row.href = file.url;
          row.download = file.name;
        }
        extra.append(row);
      });
      if (compose) {
        const total = files.reduce((sum,file)=>sum+file.size,bytes);
        $('#dr-total').textContent = `${1+files.length} / 5 件　${(total/1024/1024).toFixed(2)} / 20 MB`;
      }
    }
    if (compose) {
      form.elements.title.value = title;
      // Keep the same fields and File objects in this dialog only. Saving a copy never submits it.
      copyButton.onclick = async () => {
        if (busy || copyButton.hidden) return;
        setBusy(true);
        try {
          const copyTitle = await options.onSaveCopy();
          const link = $('[data-review="download"]');
          link.download = copyTitle + '.png';
          link.querySelector('span').textContent = link.download;
          copyButton.hidden = true;
          submitButton.hidden = false;
          warn();
          $('.dr-help').textContent = '別の原稿として下書きに保存しました。まだ提出していません。内容を確認してから依頼してください。';
        } catch (err) {
          warn(err.message || '別の原稿として保存できませんでした。もう一度お試しください。');
        } finally {
          setBusy(false);
        }
      };
      form.elements.attachments.onchange = event => {
        const more = [...event.target.files];
        event.target.value = '';
        if (!more.length || busy) return;
        const message = fileError(bytes, files.concat(more));
        warn(message);
        if (message) return;
        files.push(...more);
        renderFiles();
      };
    }
    for (const el of form.querySelectorAll('[maxlength]')) {
      const counter = $('#' + el.id + '-count');
      const count = () => {counter.textContent = `${[...el.value].length} / ${el.maxLength}文字`;};
      el.addEventListener('input', count);
      count();
    }
    if (bytes) {
      img.src = src;
      const download = $('[data-review="download"]');
      download.href = src;
      download.download = filename;
    }
    renderFiles();
    const zoom = $('[data-review="zoom"]');
    zoom.onclick = () => {
      const large = $('.dr-image').classList.toggle('dr-large');
      zoom.textContent = large?'全体表示':'拡大';
      zoom.setAttribute('aria-pressed',String(large));
    };
    dialog.addEventListener('cancel',event=>{
      event.preventDefault();
      cancelReview();
    });
    $('[data-review="close"]').onclick = $('[data-review="cancel"]').onclick = cancelReview;
    if (canEdit) $('[data-review="edit"]').onclick = () => {
      if (busy) return;
      close();
      options.onEdit();
    };
    form.onsubmit = async event => {
      event.preventDefault();
      if (busy || (compose ? !copyButton.hidden : !canDecide)) return;
      const {title,body,note} = form.elements;
      const status = event.submitter?.value;
      if (compose) {
        if (!title.value.trim()) return warn('件名を入力してください。',title);
        if ([...title.value.trim()].length > 200) return warn('件名は200文字以内で入力してください。',title);
        if ([...body.value].length > 20000) return warn('本文は20000文字以内で入力してください。',body);
        const message = fileError(bytes,files);
        if (message) return warn(message);
      } else {
        if (!['approved','returned'].includes(status)) return warn('確認結果を選択してください。');
        if ([...note.value].length > 5000) return warn('確認コメントは5000文字以内で入力してください。',note);
        if (status==='returned' && !note.value.trim()) return warn('差し戻す場合は確認コメントを入力してください。',note);
      }
      setBusy(true);
      warn();
      try {
        if (compose) {
          try { await img.decode(); }
          catch { throw Error('完成画像を読み込めませんでした。原稿を開き直してください。'); }
          await options.onSubmit({title:title.value.trim(),body:body.value.trim(),attachments:[...files]});
        } else {
          await options.onDecide({status,note:note.value.trim()});
        }
        close();
      } catch (err) {
        setBusy(false);
        if (compose && err.status === 409 && options.onSaveCopy) {
          submitButton.hidden = true;
          copyButton.hidden = false;
          $('.dr-help').textContent = '件名・確認内容・追加の添付をこの画面に残したまま、原稿をコピーできます。';
          return warn('別の画面で更新されました。「別の原稿として保存」を選んでから、もう一度依頼してください。');
        }
        warn(err.message || '保存できませんでした。もう一度お試しください。');
      }
    };
    document.body.append(dialog);
    dialog.showModal();
    window.addEventListener('beforeunload',guardNavigation);
  }
  window.DrawingReview = {
    compose: options => openReview(options,true),
    detail: options => openReview(options,false),
  };
})();
