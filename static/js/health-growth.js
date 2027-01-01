/* Staff health page. Display-only; no requests, writes, or persistent preferences. */
function renderHealthGrowth() {
  'use strict';
  const dataElement = document.getElementById('measurement-chart-data');
  const toggle = document.getElementById('growth-show-band');
  const selector = document.getElementById('growth-measurement-date');
  const status = document.getElementById('growth-status');
  const error = document.getElementById('growth-chart-error');
  if (!dataElement || !toggle) return;
  let payload;
  try { payload = JSON.parse(dataElement.textContent); }
  catch (_) {
    if (error) { error.hidden = false; error.textContent = 'グラフを読み込めませんでした。測定値は下の一覧で確認できます。'; }
    toggle.disabled = true;
    return;
  }
  const labels = payload.labels || [];
  if (!labels.length || !selector) { toggle.disabled = true; return; }
  const reference = payload.growth_reference || {curves: {}, measurements: []};
  const initialStatus = status.textContent;
  const charts = [];
  const metrics = [
    {id: 'height', key: 'height_cm', values: payload.height_values || [], color: '#0f766e', unit: 'cm'},
    {id: 'weight', key: 'weight_kg', values: payload.weight_values || [], color: '#2563eb', unit: 'kg'},
  ];
  const dayMs = 86400000;
  const dates = labels.map(label => Date.parse(label + 'T00:00:00Z'));
  const formatValue = (value, unit) => Number.isFinite(value) ? `${value.toFixed(1)} ${unit}` : '未測定';
  const boundsText = (bounds, unit) => bounds ? `約${bounds[0].toFixed(1)}〜${bounds[1].toFixed(1)} ${unit}` : '表示なし';
  const boundsAt = (i, key) => toggle.checked ? reference.measurements?.[i]?.[key] : null;
  const ageAt = i => reference.measurements?.[i]?.age_label || '月齢不明';

  function details(index) {
    metrics.forEach(metric => {
      document.getElementById(metric.id + '-chart-detail').textContent =
        `${labels[index]} · ${ageAt(index)} · ${payload.check_types?.[index] || ''}　実測：${formatValue(metric.values[index], metric.unit)}／参考範囲：${boundsText(boundsAt(index, metric.key), metric.unit)}`;
    });
  }

  labels.forEach((label, i) => {
    // Preserve every record, including different check types recorded on the same day.
    const option = document.createElement('option');
    option.value = String(i);
    option.textContent = `${label}（${ageAt(i)}・${payload.check_types?.[i] || ''}）`;
    if (labels.filter(value => value === label).length > 1) option.textContent += ` #${i + 1}`;
    selector.append(option);
  });
  selector.value = String(labels.length - 1);
  selector.addEventListener('change', () => details(Number(selector.value)));
  details(labels.length - 1);

  function datasets(metric) {
    const sets = [{
      label: '実測値', data: dates.map((x, i) => ({x, y: metric.values[i] ?? null})),
      borderColor: metric.color, backgroundColor: metric.color, pointBackgroundColor: '#fff',
      pointBorderWidth: 2, pointRadius: 4, pointHoverRadius: 6, borderWidth: 2.5,
      tension: 0, spanGaps: false, order: 0,
    }];
    if (toggle.checked) {
      for (const segment of reference.curves?.[metric.key] || []) {
        // Use a separate pair per segment so the 24-month height step is never smoothed.
        const lowerIndex = sets.length;
        sets.push({label: '3パーセンタイル', data: segment.map(p => ({x: p.x, y: p.lower})),
          borderColor: '#b6bec8', borderWidth: 1, pointRadius: 0, pointHitRadius: 0, order: 2, spanGaps: false});
        sets.push({label: '97パーセンタイル', data: segment.map(p => ({x: p.x, y: p.upper})),
          borderColor: '#b6bec8', backgroundColor: 'rgba(148,163,184,0.24)', borderWidth: 1,
          pointRadius: 0, pointHitRadius: 0, fill: lowerIndex, order: 2, spanGaps: false});
      }
    }
    const legend = document.getElementById(metric.id + '-chart-legend');
    // All HTML here is fixed UI text; recorded values are always written with textContent.
    legend.innerHTML = '<span class="health-growth-line"></span>実測値' +
      (sets.length > 1 ? '<i class="health-growth-band"></i>94％の範囲' : '');
    return sets;
  }

  function draw() {
    charts.forEach(chart => chart.destroy()); charts.length = 0;
    if (typeof Chart === 'undefined') {
      error.hidden = false;
      error.textContent = 'グラフを読み込めませんでした。測定値は下の一覧で確認できます。';
      return;
    }
    let min = Math.min(...dates), max = Math.max(...dates);
    if (min === max) { min -= 30 * dayMs; max += 30 * dayMs; }
    for (const metric of metrics) {
      charts.push(new Chart(document.getElementById(metric.id + '-chart'), {
        type: 'line', data: {datasets: datasets(metric)}, options: {
          responsive: true, maintainAspectRatio: false, animation: false, parsing: false,
          // Same-day records are valid; don't claim x-values are unique/normalized.
          interaction: {mode: 'nearest', intersect: true},
          plugins: {
            legend: {display: false},
            tooltip: {filter: item => item.datasetIndex === 0, callbacks: {
              title: items => items.length ? `${labels[items[0].dataIndex]} · ${ageAt(items[0].dataIndex)}` : '',
              label: item => `実測：${formatValue(item.parsed.y, metric.unit)}`,
              afterLabel: item => [`種別：${payload.check_types?.[item.dataIndex] || ''}`,
                `参考範囲：${boundsText(boundsAt(item.dataIndex, metric.key), metric.unit)}`],
            }},
          },
          scales: {
            x: {type: 'linear', min, max, ticks: {maxTicksLimit: 4, maxRotation: 0,
              callback: value => new Date(value).toISOString().slice(2, 10).replaceAll('-', '/')},
            title: {display: true, text: '測定日'}, grid: {color: '#e5e7eb'}},
            y: {title: {display: true, text: metric.unit}, ticks: {maxTicksLimit: 6},
              grace: '8%', grid: {color: '#e5e7eb'}},
          },
          onClick(event) {
            // Band samples must not consume clicks intended for measured points.
            const chart = charts.find(c => c.canvas.id === metric.id + '-chart');
            if (!chart) return;
            const matches = chart.getElementsAtEventForMode(event, 'point', {intersect: true}, false);
            const match = matches.find(item => item.datasetIndex === 0);
            if (match) { selector.value = String(match.index); details(match.index); }
          },
        },
      }));
    }
  }
  toggle.addEventListener('change', () => {
    status.textContent = toggle.checked ? initialStatus : '参考範囲を非表示にしています。';
    draw(); details(Number(selector.value));
  });
  try { draw(); }
  catch (_) {
    charts.forEach(chart => chart.destroy());
    error.hidden = false;
    error.textContent = 'グラフを読み込めませんでした。測定値は下の一覧で確認できます。';
  }
}
renderHealthGrowth();
