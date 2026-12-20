// GSI XYZ tiles. Only the selected image is handed off to the drawing editor.
(() => {
  'use strict';
  const SOURCE = 'https://maps.gsi.go.jp/development/ichiran.html';
  const TILE_URL = 'https://cyberjapandata.gsi.go.jp/xyz/';
  const TYPES = { pale: '淡色地図', std: '標準地図' };
  const LAST = 'handwriting-gsi-last-view';
  const W = 1600, H = 1132, TILE = 256;
  const clamp = (x, low, high) => Math.max(low, Math.min(high, x));
  let picker;

  // Coordinates are fractions of the Web Mercator world, independent of zoom.
  function project(lat, lon, zoom) {
    if (!Number.isFinite(lat) || !Number.isFinite(lon) || !Number.isFinite(zoom) ||
        Math.abs(lat) > 85.051129 || Math.abs(lon) > 180) return null;
    const y = .5 - Math.asinh(Math.tan(lat * Math.PI / 180)) / (2 * Math.PI);
    return { x: (lon + 180) / 360, y, zoom: clamp(zoom, 5, 18) };
  }
  function coordinates(view) {
    return {
      lat: Math.atan(Math.sinh(Math.PI * (1 - 2 * view.y))) * 180 / Math.PI,
      lon: view.x * 360 - 180,
      zoom: view.zoom,
    };
  }
  function previous(key) {
    try {
      const saved = JSON.parse(localStorage.getItem(key));
      const view = saved && project(saved.lat, saved.lon, saved.zoom);
      if (view) return { view, style: saved.style === 'std' ? 'std' : 'pale' };
    } catch { /* Private browsing can disable storage. */ }
    return { view: project(35.681236, 139.767125, 17), style: 'pale' };
  }
  function parseLocation(text) {
    const value = text.normalize('NFKC').trim();
    const pair = value.match(/^([+-]?\d+(?:\.\d+)?)(?:\s*[,、]\s*|\s+)([+-]?\d+(?:\.\d+)?)$/);
    if (pair) return project(+pair[1], +pair[2], 17);
    // A pasted URL only supplies its center and zoom. Never request the pasted URL.
    try {
      const url = new URL(value);
      if (url.origin !== 'https://maps.gsi.go.jp' || url.username || url.password) return null;
      const point = url.hash.match(/^#(\d{1,2})\/(-?\d+(?:\.\d+)?)\/(-?\d+(?:\.\d+)?)(?:\/|&|$)/);
      return point && project(+point[2], +point[3], +point[1]);
    } catch { return null; }
  }

  function tilesFor(view, style) {
    const z = Math.floor(view.zoom);
    const world = TILE * 2 ** view.zoom, size = world / 2 ** z;
    const left = view.x * world - W / 2, top = view.y * world - H / 2;
    const tiles = [];
    for (let y = Math.floor(top / size); y < (top + H) / size; y++) {
      for (let x = Math.floor(left / size); x < (left + W) / size; x++) {
        // Round shared edges in the same direction to avoid hairline seams.
        const dx = Math.round(x * size - left), dy = Math.round(y * size - top);
        const w = Math.round((x + 1) * size - left) - dx;
        const h = Math.round((y + 1) * size - top) - dy;
        if (dx < W && dy < H && dx + w > 0 && dy + h > 0) {
          tiles.push({ key: style + '/' + z + '/' + x + '/' + y + '.png', dx, dy, w, h });
        }
      }
    }
    return tiles;
  }

  function tileImage(key, signal) {
    return new Promise((resolve, reject) => {
      const image = new Image();
      image.crossOrigin = 'anonymous';
      image.referrerPolicy = 'no-referrer';
      const timeout = setTimeout(fail, 12000);
      function release() {
        clearTimeout(timeout);
        signal.removeEventListener('abort', fail);
        image.onload = image.onerror = null;
      }
      function fail() {
        release();
        image.removeAttribute('src');
        reject(new Error('Tile unavailable'));
      }
      signal.addEventListener('abort', fail, { once:true });
      image.onerror = fail;
      image.onload = () => {
        if (image.naturalWidth !== TILE || image.naturalHeight !== TILE) return fail();
        release();
        resolve(image);
      };
      image.src = TILE_URL + key;
    });
  }

  function open({ onPick, onCancel } = {}) {
    if (picker?.open) return;
    const dialog = picker = document.createElement('dialog');
    dialog.className = 'gsi-picker';
    dialog.setAttribute('aria-labelledby', 'gsi-title');
    dialog.innerHTML = `
      <div class="gsi-head">
        <div>
          <h2 id="gsi-title">地理院地図を取り込む</h2>
          <p>ドラッグで移動、2本指で拡大・縮小できます。表示範囲の地図を国土地理院から取得します。</p>
        </div>
        <button type="button" class="gsi-close" aria-label="閉じる" data-gsi="cancel">
          <svg viewBox="0 0 24 24" width="20" height="20" aria-hidden="true"><path d="M5 5l14 14M19 5 5 19"/></svg>
        </button>
      </div>
      <div class="gsi-entry">
        <label for="gsi-location">緯度・経度 または <a href="https://maps.gsi.go.jp/" target="_blank" rel="noopener noreferrer">地理院地図</a>のURL</label>
        <div>
          <input id="gsi-location" maxlength="8192" autocomplete="off" autocapitalize="off" spellcheck="false" placeholder="例　35.681236, 139.767125">
          <button type="button" data-gsi="move">移動</button>
        </div>
      </div>
      <div class="gsi-tools">
        <div class="gsi-switch" role="group" aria-label="地図の種類">
          <button type="button" data-style="pale">淡色地図</button>
          <button type="button" data-style="std">標準地図</button>
        </div>
        <button type="button" class="gsi-reset" data-gsi="reset">
          <svg viewBox="0 0 24 24" width="16" height="16" aria-hidden="true">
            <path d="M3 4v6h6M3 10a9 9 0 1 1 2 8"/>
          </svg>最初の範囲
        </button>
      </div>
      <div class="gsi-stage">
        <div class="gsi-frame">
          <canvas width="${W}" height="${H}" tabindex="0" aria-label="取り込む地図。矢印キーで移動、プラスとマイナスで拡大縮小"></canvas>
        </div>
      </div>
      <div class="gsi-tools gsi-info">
        <a href="${SOURCE}" rel="noreferrer noopener" target="_blank">出典　国土地理院</a>
        <div class="gsi-size" role="group" aria-label="地図の拡大率">
          <button type="button" data-gsi="out" aria-label="地図を縮小">−</button>
          <span></span>
          <button type="button" data-gsi="in" aria-label="地図を拡大">＋</button>
        </div>
      </div>
      <div class="gsi-notice">
        <span role="status"></span>
        <button type="button" data-gsi="retry" hidden>再読み込み</button>
      </div>
      <div class="gsi-actions">
        <input type="file" accept="image/png,image/jpeg" hidden>
        <button type="button" data-gsi="file">地理院地図の保存画像を使う</button>
        <button type="button" data-gsi="online" hidden>地図に戻る</button>
        <button type="button" data-gsi="cancel">キャンセル</button>
        <button type="button" class="gsi-primary" data-gsi="pick" disabled>この範囲を取り込む</button>
      </div>`;
    const $ = selector => dialog.querySelector(selector);
    const button = name => $('[data-gsi="' + name + '"]');
    const canvas = $('canvas'), ctx = canvas.getContext('2d');
    const input = $('#gsi-location'), upload = $('input[type=file]');
    const fingers = new Map(), cache = new Map();
    const key = LAST + ':' + (document.getElementById('pages')?.dataset.user || '');
    let { view, style } = previous(key);
    let initial = { ...view }, online = null, file = null;
    let frame, timer, controller, lastMap, picked = false, complete = false;
    const scale = () => (file ? Math.min(W / file.naturalWidth, H / file.naturalHeight) : TILE) * 2 ** view.zoom;
    const minZoom = () => file ? 0 : 5;
    const maxZoom = () => file ? 3 : 18;

    function notice(message, error = false, retry = false) {
      $('.gsi-notice').classList.toggle('gsi-error', error);
      $('[role=status]').textContent = message;
      button('retry').hidden = !retry;
    }
    function stop() {
      clearTimeout(timer);
      cancelAnimationFrame(frame);
      controller?.abort();
      controller = null;
      button('pick').disabled = true;
      complete = false;
    }
    function constrain() {
      function center(value, length, half) {
        return length < 2 * half ? length / 2 : clamp(value, half, length - half);
      }
      view.x = center(view.x, file ? file.naturalWidth : 1, W / 2 / scale());
      view.y = center(view.y, file ? file.naturalHeight : 1, H / 2 / scale());
    }
    function paint() {
      ctx.fillStyle = file ? '#fff' : '#e8eff2';
      ctx.fillRect(0, 0, W, H);
      if (file) {
        const ratio = scale();
        ctx.drawImage(file, W/2-view.x*ratio, H/2-view.y*ratio, file.naturalWidth*ratio, file.naturalHeight*ratio);
        return;
      }
      // Keep the old view under the fingers until tiles at the new zoom have arrived.
      if (lastMap?.style === style && Math.abs(lastMap.zoom - view.zoom) <= 2) {
        const k = 2 ** (view.zoom - lastMap.zoom);
        const x = (lastMap.x - view.x) * scale() + W * (1 - k) / 2;
        const y = (lastMap.y - view.y) * scale() + H * (1 - k) / 2;
        ctx.drawImage(lastMap.image, x, y, W * k, H * k);
      }
      for (const tile of tilesFor(view, style)) {
        const image = cache.get(tile.key);
        if (image) ctx.drawImage(image, tile.dx, tile.dy, tile.w, tile.h);
      }
    }
    function updateControls() {
      button('out').disabled = view.zoom <= minZoom();
      button('in').disabled = view.zoom >= maxZoom();
      button('online').hidden = !file;
      $('.gsi-entry').hidden = !!file;
      $('.gsi-size span').textContent = file ? Math.round(2 ** view.zoom * 100) + '%' : 'Lv. ' + (+view.zoom.toFixed(1));
      if (!file) {
        const point = coordinates(view);
        input.value = point.lat.toFixed(6) + ', ' + point.lon.toFixed(6);
        input.removeAttribute('aria-invalid');
      }
      for (const node of dialog.querySelectorAll('[data-style]')) {
        node.setAttribute('aria-pressed', String(style === node.dataset.style));
      }
    }
    async function finish() {
      const job = controller = new AbortController();
      try {
        if (!file) {
          const tiles = tilesFor(view, style);
          const keep = new Set(tiles.map(t => t.key));
          for (const id of cache.keys()) if (!keep.has(id)) cache.delete(id);
          const missing = tiles.filter(t => !cache.has(t.key));
          // Limit requests and only load the area the user settled on.
          async function worker() {
            while (!job.signal.aborted && missing.length) {
              const tile = missing.shift();
              const image = await tileImage(tile.key, job.signal);
              if (job.signal.aborted) return;
              cache.set(tile.key, image);
              ctx.drawImage(image, tile.dx, tile.dy, tile.w, tile.h);
            }
          }
          await Promise.all(Array.from({ length: 5 }, worker));
        }
        if (job.signal.aborted || !dialog.open) return;
        paint();
        ctx.getImageData(0, 0, 1, 1); // Do not return a canvas blocked by CORS.
        if (!file) {
          const image = lastMap?.image || document.createElement('canvas');
          image.width = W;
          image.height = H;
          image.getContext('2d').drawImage(canvas, 0, 0);
          lastMap = { ...view, style, image };
        }
        complete = true;
        button('pick').disabled = false;
        notice(file ? '保存画像の種類に合わせて「淡色地図」か「標準地図」を選んでください。'
          : '取り込んだ場所と倍率を、このブラウザーで職員ごとに記憶します。');
      } catch {
        if (job.signal.aborted || !dialog.open) return;
        job.abort();
        lastMap = null;
        canvas.width = W;
        paint();
        notice('地図を取得できません。範囲を動かすか、再読み込み、保存画像の取り込みをお試しください。', true, !file);
      }
    }
    function redraw(dragging = false) {
      stop();
      constrain();
      updateControls();
      frame = requestAnimationFrame(paint);
      notice('地図を読み込んでいます…');
      if (!dragging) timer = setTimeout(finish, file ? 0 : 160);
    }
    function move() {
      const next = parseLocation(input.value);
      if (!next) {
        input.setAttribute('aria-invalid','true');
        input.focus();
        notice('緯度, 経度の順に数字を入力するか、地理院地図のURLを貼り付けてください。', true);
        return;
      }
      view = next;
      initial = { ...next };
      redraw();
    }
    input.addEventListener('focus', () => input.select());
    input.addEventListener('keydown', event => {
      if (event.key === 'Enter' && !event.isComposing) { event.preventDefault(); move(); }
    });
    input.addEventListener('input', () => {
      stop();
      input.removeAttribute('aria-invalid');
      notice('「移動」を押して、新しい範囲を確認してください。');
    });

    upload.addEventListener('change', async () => {
      const source = upload.files?.[0];
      upload.value = '';
      if (!source) return;
      stop();
      const job = controller = new AbortController();
      const url = URL.createObjectURL(source);
      try {
        notice('保存画像を開いています…');
        if (source.size > 20 * 1024 * 1024 || !['image/png','image/jpeg'].includes(source.type)) throw Error();
        const bytes = new Uint8Array(await source.slice(0, 4).arrayBuffer());
        if (!(bytes[0] === 255 && bytes[1] === 216 && bytes[2] === 255) &&
            !(bytes[0] === 137 && bytes[1] === 80 && bytes[2] === 78 && bytes[3] === 71)) throw Error();
        const image = new Image();
        image.src = url;
        await image.decode();
        if (job.signal.aborted || !dialog.open) return;
        if (!file) online = { view, initial, style };
        file = image;
        view = { x: image.naturalWidth / 2, y: image.naturalHeight / 2, zoom: 0 };
        initial = { ...view };
        canvas.width = W;
        redraw();
      } catch {
        if (!job.signal.aborted) notice('地理院地図で保存した20MB以下のPNGかJPEGを選んでください。', true, !file);
      } finally { URL.revokeObjectURL(url); }
    });

    function zoomTo(to, anchor = { x:0, y:0 }, dest = anchor, dragging = false) {
      const before = scale();
      view.zoom = clamp(to, minZoom(), maxZoom());
      view.x += anchor.x / before - dest.x / scale();
      view.y += anchor.y / before - dest.y / scale();
      redraw(dragging);
    }
    function point(event) {
      const box = canvas.getBoundingClientRect();
      return {
        x: ((event.clientX - box.left) / box.width - .5) * W,
        y: ((event.clientY - box.top) / box.height - .5) * H,
      };
    }
    function gesture() {
      const [a, b] = fingers.values();
      if (!b) return { ...a, distance: 1 };
      return {
        x: (a.x + b.x) / 2,
        y: (a.y + b.y) / 2,
        distance: Math.max(1, Math.hypot(a.x - b.x, a.y - b.y)),
      };
    }
    canvas.addEventListener('pointerdown', event => {
      if (event.button !== 0 || fingers.size >= 2) return;
      canvas.setPointerCapture(event.pointerId);
      fingers.set(event.pointerId, point(event));
    });
    canvas.addEventListener('pointermove', event => {
      if (!fingers.has(event.pointerId)) return;
      const before = gesture();
      fingers.set(event.pointerId, point(event));
      const after = gesture();
      zoomTo(view.zoom + Math.log2(after.distance / before.distance), before, after, true);
    });
    for (const type of ['pointerup','pointercancel','lostpointercapture']) {
      canvas.addEventListener(type, event => {
        if (fingers.delete(event.pointerId) && !fingers.size) redraw();
      });
    }
    canvas.addEventListener('wheel', event => {
      event.preventDefault();
      zoomTo(view.zoom - Math.sign(event.deltaY) * .25, point(event));
    }, { passive:false });
    canvas.addEventListener('keydown', event => {
      const step = W / 12 / scale();
      switch (event.key) {
        case 'ArrowUp': view.y -= step; break;
        case 'ArrowDown': view.y += step; break;
        case 'ArrowLeft': view.x -= step; break;
        case 'ArrowRight': view.x += step; break;
        case '+': case '=': zoomTo(view.zoom + .5); return;
        case '-': zoomTo(view.zoom - .5); return;
        default: return;
      }
      event.preventDefault();
      redraw();
    });
    function pick() {
      if (!complete || button('pick').disabled) return;
      const image = document.createElement('canvas');
      image.width = W;
      image.height = H;
      image.getContext('2d').drawImage(canvas, 0, 0);
      if (!file) {
        try { localStorage.setItem(key, JSON.stringify({ ...coordinates(view), style })); } catch { /* Optional. */ }
      }
      picked = true;
      dialog.close();
      onPick?.({
        canvas: image, style,
        label: '地理院地図・' + TYPES[style],
        attribution: '国土地理院の地理院タイル（' + TYPES[style] + '）を加工して作成',
      });
    }
    dialog.addEventListener('click', event => {
      const action = event.target.closest('button');
      if (!action || action.disabled) return;
      if (action.dataset.style) { style = action.dataset.style; redraw(); return; }
      switch (action.dataset.gsi) {
        case 'move': move(); break;
        case 'reset': view = { ...initial }; redraw(); break;
        case 'in': zoomTo(view.zoom + .5); break;
        case 'out': zoomTo(view.zoom - .5); break;
        case 'retry': redraw(); break;
        case 'file': upload.click(); break;
        case 'online': file = null; ({ view, initial, style } = online); redraw(); break;
        case 'cancel': dialog.close(); break;
        case 'pick': pick(); break;
      }
    });
    dialog.addEventListener('close', () => {
      stop();
      cache.clear();
      dialog.remove();
      if (picker === dialog) picker = null;
      if (!picked) onCancel?.();
    }, { once:true });
    document.body.appendChild(dialog);
    dialog.showModal();
    redraw();
  }
  window.MapPicker = { open };
})();
