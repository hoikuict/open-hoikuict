// 保護者の成長記録。測定日と参考データは認証済みのページだけから読み取る。
(() => {
  'use strict';
  const root = document.querySelector('.parent-growth');
  const $ = selector => root.querySelector(selector);
  const data = $('#parent-growth-data');
  if (!data) return;

  const dayMs = 86400000;
  const metrics = [
    {key: 'height', label: '身長', unit: 'cm'},
    {key: 'weight', label: '体重', unit: 'kg'}
  ];
  const messages = {
    missing_sex: '性別が未登録のため、参考範囲を表示できません。',
    missing_birth_date: '生年月日が未登録のため、参考範囲を表示できません。',
    unavailable: '参考範囲を読み込めませんでした。実測値は表示しています。',
    out_of_range: '参考値のない月齢では帯を表示していません。実測値は表示しています。'
  };
  const filters = $('.filters');
  const graphs = $('#growth-graphs');
  const history = $('#history');
  const toggle = $('#band');
  const rows = Array.from(history.querySelectorAll('[data-row]')).reverse();
  const format = v => v.toFixed(1);
  const hasValue = v => Number.isFinite(v);
  const hasRange = pair => Array.isArray(pair) && pair.length === 2 && pair.every(hasValue);
  let reference, records, cutoff;
  let visible = [], picked = null, showBand = true;
  let rowTop = null;

  // 表はサーバーで描画済み。グラフだけが失敗しても測定値を参照できる。
  function fallback() {
    $('#growth-error').hidden = false;
    filters.hidden = graphs.hidden = $('#empty').hidden = true;
    history.hidden = false;
    $('#history-heading small').textContent = rows.length + '件';
    $('[data-act=top]').hidden = true;
    history.querySelectorAll('.explanation').forEach(note => { note.hidden = false; });
    rows.forEach(button => {
      button.disabled = true;
      button.setAttribute('aria-pressed', 'false');
      button.closest('tr').hidden = false;
      button.closest('tr').classList.remove('chosen');
    });
  }

  function showPeriod(period) {
    picked = null;
    rowTop = null;
    visible = records.filter(r => period === 'all' || r.time >= cutoff);
    filters.hidden = false;
    filters.querySelectorAll('[data-period]').forEach(button => {
      button.setAttribute('aria-pressed', button.dataset.period === period);
    });
    $('#empty').hidden = visible.length > 0;
    graphs.hidden = history.hidden = !visible.length;
    if (!visible.length) return;
    rows.forEach((button, i) => {
      button.disabled = false;
      button.closest('tr').hidden = period === 'year' && records[i].time < cutoff;
    });
    $('#history-heading small').textContent = visible.length + '件';
    $('[data-act=top]').hidden = false;
    if ($('#estimated-note')) $('#estimated-note').hidden = !visible.some(r => r.estimated);
    if ($('#missing-note')) $('#missing-note').hidden = !visible.some(r => r.height == null || r.weight == null);
    $('.hint').textContent = visible.some(r => r.type)
      ? '同じ日の測定は、履歴の「入所時」「定期健診」から選べます。'
      : 'グラフの点や測定日を選ぶと、その日の値を確認できます。';
    refreshBand();
  }

  function refreshBand() {
    const available = visible.some(r => metrics.some(({key}) => hasValue(r[key]) && hasRange(r.bounds?.[key])));
    const partial = visible.some(r => metrics.some(({key}) => hasValue(r[key]) && !hasRange(r.bounds?.[key])));
    toggle.disabled = !available;
    toggle.checked = available && showBand;
    $('.legend').hidden = $('#source').hidden = !toggle.checked;
    const status = $('.band-status');
    if (!available) status.textContent = messages[reference.status] || messages.out_of_range;
    else if (!showBand) status.textContent = '参考範囲を非表示にしています。';
    else status.textContent = partial ? messages.out_of_range : '';
    redraw();
  }

  function redraw() {
    if (graphs.hidden) return;
    try {
      const focused = document.activeElement;
      const card = focused.closest('.metric');
      const point = focused.dataset.point;
      metrics.forEach(drawChart);
      updateSelection();
      if (card && point != null) card.querySelector(`[data-point="${point}"]`)?.focus({preventScroll: true});
    } catch {
      fallback();
    }
  }

  // 最新値は項目ごとに遡る。日付を指定した場合は両項目ともその記録に固定する。
  function updateSelection() {
    $('[data-act=latest]').hidden = picked == null;
    const indexInPeriod = visible.indexOf(picked);
    for (const [act, step] of [['prev', -1], ['next', 1]]) {
      const button = $('[data-act=' + act + ']');
      button.hidden = !picked || visible.length < 2;
      button.disabled = !visible[indexInPeriod + step];
    }
    for (const {key, label, unit} of metrics) {
      const card = $('#' + key);
      const measured = visible.filter(r => hasValue(r[key]));
      const current = picked ?? measured[measured.length - 1];
      const value = current?.[key];
      const when = card.querySelector('.when');
      when.hidden = !current;
      when.querySelector('strong').textContent = picked ? '選択中' : '最新';
      when.querySelector('span').textContent = current?.caption || '';
      card.querySelector('.value').hidden = !hasValue(value);
      card.querySelector('.value b').textContent = hasValue(value) ? format(value) : '';
      const missing = card.querySelector('.reading .sub');
      missing.hidden = hasValue(value);
      missing.textContent = (current ? 'この日' : 'この期間') + 'の' + label + 'の記録はありません。';

      const change = card.querySelector('.change');
      const index = measured.indexOf(current);
      const previous = measured[index - 1];
      change.hidden = true;
      // 同日の複数記録に前後関係を仮定しない。
      if (previous && !previous.type && !current.type) {
        const delta = Math.round(value * 10) - Math.round(previous[key] * 10);
        const sign = delta > 0 ? '+' : delta < 0 ? '−' : '';
        change.querySelector('b').textContent = sign + format(Math.abs(delta) / 10) + ' ' + unit;
        change.hidden = false;
      }
      const bounds = card.querySelector('.bounds');
      const range = current?.bounds?.[key];
      bounds.hidden = !toggle.checked || !measured.length || !hasRange(range);
      bounds.textContent = bounds.hidden ? '' : `参考範囲　約${format(range[0])}〜${format(range[1])} ${unit}`;
      card.querySelectorAll('[data-point]').forEach(button => {
        button.setAttribute('aria-pressed', Number(button.dataset.point) === current?.id);
      });
    }
    rows.forEach((button, i) => {
      const selected = i === picked?.id;
      button.setAttribute('aria-pressed', selected);
      button.closest('tr').classList.toggle('chosen', selected);
    });
  }

  // 生後の欠測期間と24か月の身長の段差をまたがず、各区間の表示端だけを補間する。
  function clipSegment(segment, start, end) {
    const result = [];
    for (let i = 0; i < segment.length; i++) {
      const point = segment[i];
      const previous = segment[i - 1];
      if (previous) {
        for (const boundary of [start, end]) {
          if (previous[0] < boundary && boundary < point[0]) {
            const f = (boundary - previous[0]) / (point[0] - previous[0]);
            result.push([boundary, ...[1, 2].map(n => previous[n] + f * (point[n] - previous[n]))]);
          }
        }
      }
      if (point[0] >= start && point[0] <= end) result.push(point);
    }
    return result;
  }

  function svgNode(parent, tag, attrs) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    for (const [attr, value] of Object.entries(attrs)) node.setAttribute(attr, value);
    parent.append(node);
    return node;
  }

  function drawChart({key, label, unit}) {
    const plot = $('#' + key + ' .plot');
    const values = visible.map(r => r[key]).filter(hasValue);
    plot.replaceChildren();
    plot.hidden = !values.length;
    if (plot.hidden) return;
    const w = plot.clientWidth, h = plot.clientHeight;
    const left = 34, right = w - 17, top = 15, bottom = h - 31;
    const first = visible[0], last = visible[visible.length - 1];
    let start = first.time, end = last.time;
    if (start === end) { start -= 30 * dayMs; end += 30 * dayMs; }
    const segments = toggle.checked
      ? (reference.curves?.[key] || []).map(s => clipSegment(s, start, end)).filter(s => s.length > 1)
      : [];
    for (const segment of segments) {
      for (const [, lower, upper] of segment) values.push(lower, upper);
    }
    const min = Math.min(...values), max = Math.max(...values);
    const step = [0.1, 0.2, 0.5, 1, 2, 2.5, 3, 4, 5, 10, 20, 50].find(d => d >= (max - min) / 4.5) || 100;
    const low = min === max ? min - 2 * step : Math.floor(min / step) * step;
    const high = min === max ? max + 2 * step : Math.ceil(max / step) * step;
    const y = v => bottom - (bottom - top) * (v - low) / (high - low);
    const x = t => left + (right - left) * (t - start) / (end - start);
    const fragment = document.createDocumentFragment();
    const svg = svgNode(fragment, 'svg', {class: 'graph', 'aria-hidden': 'true', viewBox: `0 0 ${w} ${h}`});
    if (!segments.length) {
      const gradient = svgNode(svgNode(svg, 'defs', {}), 'linearGradient', {
        id: 'shade-' + key, x1: 0, y1: 0, x2: 0, y2: 1
      });
      svgNode(gradient, 'stop', {'stop-color': 'currentColor', 'stop-opacity': .13});
      svgNode(gradient, 'stop', {offset: 1, 'stop-color': 'currentColor', 'stop-opacity': .01});
    }
    for (const segment of segments) {
      const side = n => segment.map(p => x(p[0]) + ',' + y(p[n]));
      svgNode(svg, 'polygon', {
        class: 'reference-area', points: [...side(1), ...side(2).reverse()].join(' '),
        fill: '#dbe0e8', stroke: '#b6bec8', 'stroke-width': 1
      });
    }
    const ticks = Math.round((high - low) / step);
    for (let i = 0; i <= ticks; i++) {
      const v = low + i * step;
      svgNode(svg, 'line', {
        x1: left, y1: y(v), x2: right, y2: y(v), stroke: '#dbe2ee', 'stroke-dasharray': i ? '3 4' : 'none'
      });
      svgNode(svg, 'text', {x: left - 9, y: y(v) + 4, 'text-anchor': 'end'}).textContent = Number(format(v));
    }
    const years = first.date.slice(0, 4) !== last.date.slice(0, 4);
    const oneMonth = first.date.slice(0, 7) === last.date.slice(0, 7);
    const gap = years ? 63 : 41;
    let lastX = -Infinity, lastCaption = '';
    for (const r of visible) {
      const pos = Math.min(x(r.time), w - (years ? 26 : 15));
      if (pos - lastX < gap || (r.date !== last.date && right - pos < gap)) continue;
      const [yr, mo, d] = r.date.split('-').map(Number);
      const caption = years ? yr + '/' + mo : oneMonth && !r.estimated && first.time !== last.time ? mo + '/' + d : mo + '月';
      if (caption === lastCaption) continue;
      svgNode(svg, 'text', {x: pos, y: h - 6, 'text-anchor': 'middle'}).textContent = caption;
      lastX = pos;
      lastCaption = caption;
    }

    // 欠測・同日別種別では線を切る。重なる点は履歴の測定日でも選択できる。
    let run = [];
    function flush() {
      if (run.length > 1) {
        const points = run.map(p => p.join(',')).join(' ');
        if (!segments.length) {
          svgNode(svg, 'polygon', {
            fill: `url(#shade-${key})`, points: `${run[0][0]},${bottom} ${points} ${run[run.length - 1][0]},${bottom}`
          });
        }
        svgNode(svg, 'polyline', {points, fill: 'none', stroke: 'currentColor', 'stroke-width': 2.6, 'stroke-linejoin': 'round'});
      }
      run = [];
    }
    visible.forEach((r, i) => {
      const value = r[key];
      if (!hasValue(value) || r.type) flush();
      if (!hasValue(value)) return;
      const px = x(r.time), py = y(value);
      if (!r.type) run.push([px, py]);
      const gaps = [visible[i - 1], visible[i + 1]]
        .filter(a => a && a.date !== r.date).map(a => Math.abs(x(a.time) - px));
      const button = document.createElement('button');
      button.className = 'dot';
      button.type = 'button';
      button.dataset.point = r.id;
      button.style.left = px + 'px';
      button.style.top = py + 'px';
      button.style.width = Math.max(1, Math.min(34, ...gaps)) + 'px';
      button.title = [r.caption, label, format(value), unit].join(' ');
      button.setAttribute('aria-label', button.title);
      fragment.append(button);
    });
    flush();
    plot.append(fragment);
  }

  function toChart(fromHistory = false) {
    if (fromHistory) {
      // 手でスクロールして履歴を開いた場合も、ブラウザーで同じ行へ戻れるようにする。
      if (location.hash !== '#history') window.history.replaceState(window.history.state, '', '#history');
      window.history.pushState(null, '', '#growth-graphs');
    }
    const charts = $('.charts');
    charts.scrollIntoView({block: 'start'});
    charts.querySelector('[aria-pressed=true]')?.focus({preventScroll: true});
  }

  function toSelectedRow() {
    const button = rows[picked.id];
    const {top, height} = button.getBoundingClientRect();
    // 履歴から来たときは同じ高さに。グラフで選んだ場合や回転後は画面内に戻す。
    if (rowTop != null && rowTop >= 0 && rowTop + height <= innerHeight) {
      window.scrollBy(0, top - rowTop);
    } else {
      button.scrollIntoView({block: 'center'});
    }
    button.focus({preventScroll: true});
  }

  // 選択中の点が隣の点を覆うことがある。click で整数に丸められる前の座標で判定し、
  // スクロール操作は選択にせず、キーボード操作はフォーカスした点をそのまま使う。
  let nearest = null;
  root.addEventListener('pointerdown', event => {
    nearest = null;
    const plot = event.target.closest('.dot')?.parentElement;
    if (!plot) return;
    let distance = Infinity;
    for (const dot of plot.querySelectorAll('[data-point]')) {
      const rect = dot.getBoundingClientRect();
      const d = Math.hypot(event.clientX - rect.left - rect.width / 2, event.clientY - rect.top - rect.height / 2);
      if (d < distance) {
        distance = d;
        nearest = dot;
      }
    }
  });
  root.addEventListener('pointercancel', () => { nearest = null; });

  try {
    const payload = JSON.parse(data.textContent);
    cutoff = Date.parse(payload.today) - 365 * dayMs;
    reference = payload.reference || {status: 'unavailable'};
    records = payload.records.map((record, id) => ({
      ...record, id, time: Date.parse(record.date),
      caption: rows[id].textContent.trim().replace(/\s+/g, ' ')
    }));
    showPeriod('year');
  } catch {
    fallback();
    return;
  }

  toggle.addEventListener('change', () => {
    showBand = toggle.checked;
    refreshBand();
  });
  root.addEventListener('click', event => {
    if (event.target.closest('[data-act=history]') && picked &&
        !event.ctrlKey && !event.metaKey && !event.altKey && !event.shiftKey) {
      event.preventDefault();
      if (location.hash !== '#history') window.history.pushState(null, '', '#history');
      toSelectedRow();
      return;
    }
    let button = event.target.closest('button:enabled');
    if (!button) return;
    if (event.detail && nearest && nearest.parentElement === button.parentElement) {
      button = nearest;
      button.focus({preventScroll: true});
    }
    nearest = null;
    const {act, period, point, row} = button.dataset;
    if (period) return showPeriod(period);
    if (act === 'all') {
      showPeriod('all');
      $('[data-period=all]').focus();
    } else if (act === 'top' || act === 'latest') {
      if (act === 'latest') {
        picked = null;
        rowTop = null;
        updateSelection();
      }
      toChart(act === 'top');
    } else if (act === 'prev' || act === 'next') {
      picked = visible[visible.indexOf(picked) + (act === 'prev' ? -1 : 1)];
      rowTop = null;
      updateSelection();
    } else if (point != null || row != null) {
      rowTop = row != null ? button.getBoundingClientRect().top : null;
      picked = records[Number(point ?? row)];
      updateSelection();
      if (row != null) toChart(true);
    }
  });
  window.addEventListener('popstate', () => {
    // ブラウザーの既定の位置復元後に、選択行とフォーカスをそろえる。
    requestAnimationFrame(() => {
      if (!picked || graphs.hidden) return;
      if (location.hash === '#history') toSelectedRow();
      if (location.hash === '#growth-graphs') toChart();
    });
  });
  window.addEventListener('resize', redraw);
})();
