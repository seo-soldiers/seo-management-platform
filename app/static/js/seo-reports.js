

(function () {
  var search = document.getElementById('pageSearch');
  var typeFilter = document.getElementById('pageTypeFilter');
  var statusFilter = document.getElementById('pageStatusFilter');
  var dateFilter = document.getElementById('pageDateFilter');
  var dateFrom = document.getElementById('pageDateFrom');
  var dateTo = document.getElementById('pageDateTo');
  var fromWrap = document.getElementById('pageDateFromWrap');
  var toWrap = document.getElementById('pageDateToWrap');
  var rows = Array.prototype.slice.call(document.querySelectorAll('tr.page-row'));
  var noResults = document.getElementById('noPageResults');
  if (!rows.length) return;
  function toggleCustomDates() {
    var custom = dateFilter && dateFilter.value === 'custom';
    if (fromWrap) fromWrap.classList.toggle('d-none', !custom);
    if (toWrap) toWrap.classList.toggle('d-none', !custom);
  }
  function inDateRange(dateStr) {
    if (!dateFilter || dateFilter.value === 'all') return true;
    if (!dateStr) return dateFilter.value === 'all';
    var d = new Date(dateStr + 'T00:00:00');
    var now = new Date(); var today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
    var v = dateFilter.value;
    if (v === 'today') return d.getTime() === today.getTime();
    if (v === 'yesterday') { var y=new Date(today); y.setDate(y.getDate()-1); return d.getTime()===y.getTime(); }
    if (v === '7d') { var s=new Date(today); s.setDate(s.getDate()-6); return d>=s && d<=today; }
    if (v === '30d') { var s2=new Date(today); s2.setDate(s2.getDate()-29); return d>=s2 && d<=today; }
    if (v === 'custom') {
      var f = dateFrom && dateFrom.value ? new Date(dateFrom.value+'T00:00:00') : null;
      var t = dateTo && dateTo.value ? new Date(dateTo.value+'T00:00:00') : null;
      if (f && d < f) return false;
      if (t && d > t) return false;
      return true;
    }
    return true;
  }
  function statusMatch(sc, filter) {
    if (!filter) return true;
    if (filter === 'error') return !sc;
    var n = parseInt(sc, 10);
    if (isNaN(n)) return filter === 'error';
    if (filter === '2xx') return n>=200 && n<300;
    if (filter === '3xx') return n>=300 && n<400;
    if (filter === '4xx') return n>=400 && n<500;
    if (filter === '5xx') return n>=500 && n<600;
    if (filter === '404') return n===404;
    return String(n) === filter;
  }
  function applyPageFilters() {
    var q = (search ? search.value : '').toLowerCase().trim();
    var type = typeFilter ? typeFilter.value : '';
    var status = statusFilter ? statusFilter.value : '';
    var shown = 0;
    rows.forEach(function (row) {
      var txt = (row.innerText || '').toLowerCase();
      var rowType = row.getAttribute('data-type') || '';
      var rowStatus = row.getAttribute('data-status') || '';
      var rowDate = row.getAttribute('data-sitemap-lastmod') || '';
      var ok = (!q || txt.indexOf(q) !== -1) && (!type || rowType === type) && statusMatch(rowStatus, status) && inDateRange(rowDate);
      row.style.display = ok ? '' : 'none';
      if (ok) shown++;
    });
    if (noResults) noResults.classList.toggle('d-none', shown !== 0);
  }
  if (search) search.addEventListener('input', applyPageFilters);
  if (typeFilter) typeFilter.addEventListener('change', applyPageFilters);
  if (statusFilter) statusFilter.addEventListener('change', applyPageFilters);
  if (dateFilter) dateFilter.addEventListener('change', function () { toggleCustomDates(); applyPageFilters(); });
  if (dateFrom) dateFrom.addEventListener('change', applyPageFilters);
  if (dateTo) dateTo.addEventListener('change', applyPageFilters);
  document.querySelectorAll('.js-status-filter').forEach(function (btn) {
    btn.addEventListener('click', function () {
      if (statusFilter) { statusFilter.value = btn.getAttribute('data-status') || ''; applyPageFilters(); }
    });
  });
  toggleCustomDates();
})();


(function () {
  var ps = document.getElementById('projectSelect');
  if (ps) ps.addEventListener('change', function () {
    var v = ps.value; if (!v) return;
    window.location.href = '/seo-reports/impressions?project_id=' + encodeURIComponent(v);
  });

  var copyBtn = document.getElementById('copyImpressionsSheetBtn');
  var impTable = document.getElementById('impressionsTable');
  if (copyBtn && impTable) {
    copyBtn.addEventListener('click', async function () {
      var headers = Array.prototype.slice.call(impTable.querySelectorAll('thead th')).map(function (th) { return (th.innerText||'').replace(/\t/g,' ').replace(/\n/g,' ').trim(); });
      if (headers.length) headers = headers.slice(0, -1);
      var rows = Array.prototype.slice.call(impTable.querySelectorAll('tbody tr')).filter(function (r) { return r.querySelectorAll('td').length > 1; });
      var lines = [headers.join('\t')];
      rows.forEach(function (row) {
        var cells = Array.prototype.slice.call(row.querySelectorAll('td')).map(function (td) { return (td.innerText||'').replace(/\t/g,' ').replace(/\n/g,' ').trim(); });
        if (cells.length) cells = cells.slice(0, -1);
        lines.push(cells.join('\t'));
      });
      var tsv = lines.join('\n'); var copied=false;
      try { await navigator.clipboard.writeText(tsv); copied=true; } catch(e){ var ta=document.createElement('textarea'); ta.value=tsv; document.body.appendChild(ta); ta.select(); try{copied=document.execCommand('copy');}catch(err){} document.body.removeChild(ta); }
      var orig='Copy Google Sheet format'; copyBtn.textContent = copied ? 'Copied!' : 'Copy failed'; setTimeout(function(){copyBtn.textContent=orig;},2000);
    });
  }

  document.querySelectorAll('.js-delete-impression').forEach(function (f) {
    f.addEventListener('submit', function (e) { if (!window.confirm('Delete this impression entry?')) e.preventDefault(); });
  });

  // Chart
  var canvas = document.getElementById('impressionsChart');
  var dataEl = document.getElementById('impressions-data');
  if (canvas && dataEl && window.Chart) {
    var payload = {};
    try { payload = JSON.parse(dataEl.textContent || '{}'); } catch (e) {}
    var allLabels = payload.labels || [], allValues = payload.values || [], allChanges = payload.changes || [], allDates = payload.dates || [];
    var chart = null;
    function buildFiltered(range) {
      var fromEl = document.getElementById('impressionsFrom'), toEl = document.getElementById('impressionsTo');
      var now = new Date(); var today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
      var from = null, to = null;
      if (range === '7d') { from = new Date(today); from.setDate(from.getDate()-6); to = today; }
      else if (range === '30d') { from = new Date(today); from.setDate(from.getDate()-29); to = today; }
      else if (range === '3m') { from = new Date(today); from.setMonth(from.getMonth()-3); to = today; }
      else if (range === 'custom') {
        if (fromEl && fromEl.value) from = new Date(fromEl.value + 'T00:00:00');
        if (toEl && toEl.value) to = new Date(toEl.value + 'T00:00:00');
      }
      var labels=[], values=[], changes=[];
      for (var i=0;i<allDates.length;i++) {
        var d = allDates[i] ? new Date(allDates[i] + 'T00:00:00') : null;
        var ok = true;
        if (range !== 'all') {
          if (!d) ok = false;
          if (ok && from && d < from) ok = false;
          if (ok && to && d > to) ok = false;
        }
        if (ok) { labels.push(allLabels[i]); values.push(allValues[i]); changes.push(allChanges[i]); }
      }
      return {labels:labels, values:values, changes:changes};
    }
    function renderChart(range) {
      var f = buildFiltered(range || 'all');
      var showY1 = false; // always hidden by default; user enables via legend
      if (chart) chart.destroy();
      chart = new Chart(canvas, {
        type: 'line',
        data: { labels: f.labels, datasets: [
          { label: 'Impressions', data: f.values, borderColor: '#0d6efd', backgroundColor: 'rgba(13,110,253,0.10)', tension: 0.3, fill: true, pointRadius: 4, pointHoverRadius: 6, yAxisID: 'y' },
          { label: '% Change', data: f.changes, borderColor: '#198754', backgroundColor: 'rgba(25,135,84,0.10)', tension: 0.3, fill: false, pointRadius: 4, pointHoverRadius: 6, spanGaps: true, yAxisID: 'y1', hidden: !showY1 }
        ]},
        options: {
          responsive: true, interaction: { mode: 'index', intersect: false },
          plugins: {
            tooltip: { callbacks: { label: function(ctx){ var label=ctx.dataset.label||''; var v=ctx.parsed.y; if(label==='% Change') return label+': '+(v==null?'—':(v>0?'+':'')+v+'%'); return label+': '+(v==null?'—':Number(v).toLocaleString()); } } },
            legend: { onClick: function(e, legendItem, legend){ var idx=legendItem.datasetIndex; var ci=legend.chart; var meta=ci.getDatasetMeta(idx); meta.hidden = meta.hidden===null ? !ci.data.datasets[idx].hidden : !meta.hidden; if(ci.data.datasets[idx].label==='% Change'){ ci.options.scales.y1.display = !meta.hidden; } ci.update(); } }
          },
          scales: { y: { beginAtZero: true, title: { display: true, text: 'Impressions' } }, y1: { display: showY1, position: 'right', title: { display: true, text: '% Change (%)' }, grid: { drawOnChartArea: false } } }
        }
      });
    }
    var rangeSel = document.getElementById('impressionsRange');
    var fromEl = document.getElementById('impressionsFrom');
    var toEl = document.getElementById('impressionsTo');
    function toggleCustomRange() { var custom = rangeSel && rangeSel.value === 'custom'; if (fromEl) fromEl.classList.toggle('d-none', !custom); if (toEl) toEl.classList.toggle('d-none', !custom); }
    if (rangeSel) rangeSel.addEventListener('change', function () { toggleCustomRange(); renderChart(rangeSel.value); });
    if (fromEl) fromEl.addEventListener('change', function () { renderChart(rangeSel ? rangeSel.value : 'all'); });
    if (toEl) toEl.addEventListener('change', function () { renderChart(rangeSel ? rangeSel.value : 'all'); });
    toggleCustomRange(); renderChart(rangeSel ? rangeSel.value : 'all');
  }

  // Impression modal (bulk add + edit)
  var impModal = document.getElementById('impressionModal');
  var impForm = document.getElementById('impressionForm');
  if (impModal && impForm) {
    var bulkSection = document.getElementById('impBulkSection');
    var singleSection = document.getElementById('impSingleSection');
    var impTitle = document.getElementById('impressionModalLabel');
    var impSubmit = document.getElementById('impSubmitBtn');
    var bulkDate = document.getElementById('imp_bulk_date');
    var hiddenProject = document.getElementById('imp_project_id_hidden');
    var singleProject = document.getElementById('imp_project');
    var singleDate = document.getElementById('imp_date');
    var singleCount = document.getElementById('imp_count');

    function todayStr() { var d=new Date(); var pad=function(n){return String(n).padStart(2,'0');}; return d.getFullYear()+'-'+pad(d.getMonth()+1)+'-'+pad(d.getDate()); }
    function setBulkMode() {
      impForm.action = '/seo-reports/impressions/bulk';
      if (impTitle) impTitle.textContent = 'Add Impressions';
      if (impSubmit) impSubmit.textContent = 'Save Impressions';
      if (bulkSection) bulkSection.classList.remove('d-none');
      if (singleSection) singleSection.classList.add('d-none');
      if (bulkDate) { bulkDate.required = true; bulkDate.name = 'date_value'; bulkDate.value = todayStr(); }
      if (singleDate) { singleDate.required = false; singleDate.name = 'date_value_single'; }
      if (singleCount) { singleCount.required = false; singleCount.name = 'impressions_single'; }
      document.querySelectorAll('.imp-bulk-input').forEach(function(i){ i.value=''; i.disabled = false; });
      loadBulkByDate();
    }
    function setEditMode(btn) {
      var id = btn.getAttribute('data-id');
      var pid = btn.getAttribute('data-project') || '';
      var dt = btn.getAttribute('data-date') || '';
      var imps = btn.getAttribute('data-impressions') || '';
      impForm.action = '/seo-reports/impressions/' + id + '/edit';
      if (impTitle) impTitle.textContent = 'Edit Impression';
      if (impSubmit) impSubmit.textContent = 'Update Impression';
      if (bulkSection) bulkSection.classList.add('d-none');
      if (singleSection) singleSection.classList.remove('d-none');
      if (bulkDate) { bulkDate.required = false; bulkDate.name = 'date_value_bulk'; }
      if (singleProject) { singleProject.value = pid; singleProject.disabled = false; }
      if (hiddenProject) hiddenProject.value = pid;
      if (singleDate) { singleDate.required = true; singleDate.name = 'date_value'; singleDate.value = dt; }
      if (singleCount) { singleCount.required = true; singleCount.name = 'impressions'; singleCount.value = imps; }
      document.querySelectorAll('.imp-bulk-input').forEach(function(i){ i.disabled = true; });
    }
    async function loadBulkByDate() {
      if (!bulkDate || !bulkDate.value) return;
      try {
        var res = await fetch('/seo-reports/impressions/by-date?date_value=' + encodeURIComponent(bulkDate.value));
        if (!res.ok) return;
        var data = await res.json();
        var map = {};
        (data.items || []).forEach(function(it){ map[String(it.project_id)] = it.impressions; });
        document.querySelectorAll('.imp-bulk-input').forEach(function(i){
          var pid = i.getAttribute('data-project-id');
          i.value = (pid && map[pid] !== undefined) ? map[pid] : '';
        });
      } catch (e) {}
    }
    if (bulkDate) bulkDate.addEventListener('change', loadBulkByDate);
    impModal.addEventListener('show.bs.modal', function (e) {
      var btn = e.relatedTarget;
      if (btn && btn.classList.contains('js-edit-impression')) { setEditMode(btn); return; }
      setBulkMode();
    });
  }
})();


(function () {
  var modal = document.getElementById('rankingTargetModal');
  var form = document.getElementById('rankingTargetForm');
  var title = document.getElementById('rankingTargetModalLabel');
  if (modal && form) {
    modal.addEventListener('show.bs.modal', function (e) {
      var btn = e.relatedTarget;
      var edit = btn && btn.classList.contains('js-edit-ranking-target');
      if (edit) {
        form.action = btn.getAttribute('data-edit-action') || form.action;
        if (title) title.textContent = 'Edit Target';
        var u = document.getElementById('ranking_url'); if (u) u.value = btn.getAttribute('data-url') || '';
        var k = document.getElementById('ranking_keyword'); if (k) k.value = btn.getAttribute('data-keyword') || '';
      } else {
        // reset to add - action is already set in template; keep it
        if (title) title.textContent = 'Add Target';
        var u2 = document.getElementById('ranking_url'); if (u2) u2.value = '';
        var k2 = document.getElementById('ranking_keyword'); if (k2) k2.value = '';
        var defaultAction = form.getAttribute('data-default-action');
        if (defaultAction) form.action = defaultAction;
      }
    });
    if (!form.getAttribute('data-default-action')) form.setAttribute('data-default-action', form.action);
  }
  document.querySelectorAll('.js-delete-ranking-target').forEach(function (f) {
    f.addEventListener('submit', function (e) { if (!window.confirm('Delete this ranking target?')) e.preventDefault(); });
  });
  var copyBtn = document.getElementById('copyRankingsSheetBtn');
  var table = document.getElementById('rankingsTable');
  if (copyBtn && table) {
    copyBtn.addEventListener('click', async function () {
      var headers = Array.prototype.slice.call(table.querySelectorAll('thead th')).map(function (th) { return (th.innerText||'').replace(/\t/g,' ').replace(/\n/g,' ').trim(); });
      if (headers.length) headers = headers.slice(0, -1);
      var rows = Array.prototype.slice.call(table.querySelectorAll('tbody tr')).filter(function (r) { return r.querySelectorAll('td').length > 1; });
      var lines = [headers.join('\t')];
      rows.forEach(function (row) {
        var cells = Array.prototype.slice.call(row.querySelectorAll('td')).map(function (td) { return (td.innerText||'').replace(/\t/g,' ').replace(/\n/g,' ').trim(); });
        if (cells.length) cells = cells.slice(0, -1);
        lines.push(cells.join('\t'));
      });
      var tsv = lines.join('\n'); var copied=false;
      try { await navigator.clipboard.writeText(tsv); copied=true; } catch(e){ var ta=document.createElement('textarea'); ta.value=tsv; document.body.appendChild(ta); ta.select(); try{copied=document.execCommand('copy');}catch(err){} document.body.removeChild(ta); }
      var orig='Copy Google Sheet format'; copyBtn.textContent = copied ? 'Copied!' : 'Copy failed'; setTimeout(function(){copyBtn.textContent=orig;},2000);
    });
  }
})();


(function () {
  var modal = document.getElementById('rankingHistoryModal');
  if (!modal) return;
  modal.addEventListener('show.bs.modal', async function (e) {
    var btn = e.relatedTarget;
    var url = btn ? btn.getAttribute('data-history-url') : '';
    var body = document.getElementById('rankingHistoryBody');
    var meta = document.getElementById('rankingHistoryMeta');
    var title = document.getElementById('rankingHistoryTitle');
    if (body) body.innerHTML = '<tr><td colspan="4" class="p-3 hint">Loading...</td></tr>';
    if (meta) meta.textContent = '';
    if (!url) return;
    try {
      var res = await fetch(url, {headers:{'Accept':'application/json'}});
      var data = await res.json();
      if (!data.ok) { if (body) body.innerHTML = '<tr><td colspan="4" class="p-3 text-danger">Failed to load history.</td></tr>'; return; }
      if (title) title.textContent = 'Ranking History';
      if (meta) meta.textContent = (data.target.url || '') + ' — ' + (data.target.keyword || '');
      var updates = data.updates || [];
      if (!updates.length) { if (body) body.innerHTML = '<tr><td colspan="4" class="p-3 hint">No SERP updates yet.</td></tr>'; return; }
      var html = '';
      updates.forEach(function(u){
        var ch = '—';
        if (u.diff !== null && u.diff !== undefined) {
          if (u.diff > 0) ch = '<span class="badge text-bg-success">▲ '+u.diff+'</span>';
          else if (u.diff < 0) ch = '<span class="badge text-bg-danger">▼ '+Math.abs(u.diff)+'</span>';
          else ch = '<span class="badge text-bg-secondary">No Change</span>';
          if (u.prev !== null && u.prev !== undefined && u.position !== null && u.position !== undefined) ch += ' <span class="small text-muted">'+u.prev+' → '+u.position+'</span>';
        }
        html += '<tr><td>'+ (u.date||'—') +'</td><td>'+ (u.position==null?'—':u.position) +'</td><td>'+ (u.serp_page==null?'—':u.serp_page) +'</td><td>'+ ch +'</td></tr>';
      });
      if (body) body.innerHTML = html;
    } catch(err) {
      if (body) body.innerHTML = '<tr><td colspan="4" class="p-3 text-danger">Failed to load history.</td></tr>';
    }
  });
})();


(function () {
  var dateInput = document.getElementById('ranking_checked_date');
  var modal = document.getElementById('rankingBulkModal');
  if (!dateInput || !modal) return;
  var form = modal.querySelector('form');
  function projectIdFromAction() {
    var a = form ? (form.getAttribute('action') || '') : '';
    var m = a.match(/\/seo-reports\/projects\/(\d+)\/rankings\/updates\/bulk/);
    return m ? m[1] : null;
  }
  async function loadByDate() {
    var pid = projectIdFromAction();
    if (!pid || !dateInput.value) return;
    try {
      var res = await fetch('/seo-reports/projects/' + pid + '/rankings/updates/by-date?date_value=' + encodeURIComponent(dateInput.value), {headers:{'Accept':'application/json'}});
      if (!res.ok) return;
      var data = await res.json();
      var map = {};
      (data.items || []).forEach(function(it){ map[String(it.target_id)] = it; });
      document.querySelectorAll('input[name^="position_"]').forEach(function(inp){
        var tid = inp.name.replace('position_','');
        var sp = document.querySelector('input[name="serp_page_'+tid+'"]');
        var it = map[tid];
        if (it) {
          inp.value = (it.position === null || it.position === undefined) ? 0 : it.position;
          if (sp) sp.value = (it.serp_page === null || it.serp_page === undefined) ? 0 : it.serp_page;
        } else {
          inp.value = 0;
          if (sp) sp.value = 0;
        }
      });
    } catch(e) {}
  }
  dateInput.addEventListener('change', loadByDate);
  modal.addEventListener('show.bs.modal', function(){ setTimeout(loadByDate, 0); });
})();
