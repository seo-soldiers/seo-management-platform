(function () {
  const canvas = document.getElementById('gsc-chart');
  const dataEl = document.getElementById('gsc-chart-data');
  if (!canvas || !dataEl || typeof Chart === 'undefined') return;
  let rows = [];
  try { rows = JSON.parse(dataEl.textContent || '[]'); } catch (_) { rows = []; }
  const labels = rows.map(r => (r.keys && r.keys[0]) || r.date || '');
  const clicks = rows.map(r => Number(r.clicks || 0));
  const impressions = rows.map(r => Number(r.impressions || 0));
  const ctr = rows.map(r => Number((r.ctr || 0) * 100));
  const position = rows.map(r => Number(r.position || 0));

  const ctx = canvas.getContext('2d');
  const chart = new Chart(ctx, {
    type: 'line',
    data: {
      labels,
      datasets: [
        { label: 'Clicks', data: clicks, borderColor: '#4285f4', backgroundColor: 'rgba(66,133,244,.08)', yAxisID: 'y', tension: .3, pointRadius: 2 },
        { label: 'Impressions', data: impressions, borderColor: '#7c4dff', backgroundColor: 'rgba(124,77,255,.08)', yAxisID: 'y', tension: .3, pointRadius: 2 },
        { label: 'CTR %', data: ctr, borderColor: '#0f9d58', backgroundColor: 'rgba(15,157,88,.08)', yAxisID: 'y1', tension: .3, pointRadius: 2, hidden: true },
        { label: 'Position', data: position, borderColor: '#f4b400', backgroundColor: 'rgba(244,180,0,.08)', yAxisID: 'y2', tension: .3, pointRadius: 2, hidden: true }
      ]
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      interaction: { mode: 'index', intersect: false },
      plugins: { legend: { display: false } },
      scales: {
        y: { type: 'linear', position: 'left', beginAtZero: true, ticks: { precision: 0 } },
        y1: { type: 'linear', position: 'right', beginAtZero: true, grid: { drawOnChartArea: false }, ticks: { callback: v => v + '%' } },
        y2: { type: 'linear', position: 'right', reverse: true, beginAtZero: false, grid: { drawOnChartArea: false }, suggestedMin: 1 }
      }
    }
  });

  document.querySelectorAll('[data-gsc-metric]').forEach(btn => {
    btn.addEventListener('click', () => {
      const idx = Number(btn.getAttribute('data-gsc-metric'));
      const ds = chart.data.datasets[idx];
      if (!ds) return;
      ds.hidden = !ds.hidden;
      btn.classList.toggle('gsc-metric-off', ds.hidden);
      btn.setAttribute('aria-pressed', ds.hidden ? 'false' : 'true');
      chart.update();
    });
  });

  // Preset buttons are native submit buttons with name/value; no JS needed.
})();
