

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


(function () {
  var btn = document.getElementById('copyRankingHistorySheetBtn');
  var table = document.getElementById('rankingHistoryPivotTable');
  if (!btn || !table) return;
  btn.addEventListener('click', async function () {
    var rows = Array.prototype.slice.call(table.querySelectorAll('tr'));
    var lines = rows.map(function (row) {
      return Array.prototype.slice.call(row.querySelectorAll('th,td')).map(function (cell) {
        var txt = (cell.innerText || '').replace(/\t/g, ' ').replace(/\n/g, ' ').trim();
        if (cell.colSpan && cell.colSpan > 1) {
          // for colspan header, repeat or just include once with empty tabs
          var parts = [txt];
          for (var i=1;i<cell.colSpan;i++) parts.push('');
          return parts.join('\t');
        }
        return txt;
      }).join('\t');
    });
    var tsv = lines.join('\n');
    var copied = false;
    try { await navigator.clipboard.writeText(tsv); copied = true; }
    catch (e) { var ta=document.createElement('textarea'); ta.value=tsv; document.body.appendChild(ta); ta.select(); try{copied=document.execCommand('copy');}catch(err){} document.body.removeChild(ta); }
    var orig='Copy Google Sheet format'; btn.textContent = copied ? 'Copied!' : 'Copy failed'; setTimeout(function(){btn.textContent=orig;},2000);
  });
})();


(function () {
  document.querySelectorAll('form.js-auto-filter').forEach(function (form) {
    var timer = null;
    function submitNow() {
      if (form.requestSubmit) form.requestSubmit(); else form.submit();
    }
    form.querySelectorAll('select, input[type="date"]').forEach(function (el) {
      el.addEventListener('change', submitNow);
    });
    form.querySelectorAll('input[type="text"], input[type="search"], input:not([type])').forEach(function (el) {
      el.addEventListener('input', function () {
        clearTimeout(timer);
        timer = setTimeout(submitNow, 350);
      });
    });
  });
})();


(function () {
  var token = document.querySelector('meta[name="csrf-token"]');
  var csrf = token ? token.getAttribute('content') : '';
  function applyStatusClass(sel, status) {
    sel.classList.remove('bg-success','bg-warning','bg-danger','text-white','text-dark');
    sel.style.removeProperty('background-color');
    sel.style.removeProperty('color');
    var bg='#dc3545', fg='#fff', cls=['bg-danger','text-white'];
    if (status === 'ranked') { bg='#198754'; fg='#fff'; cls=['bg-success','text-white']; }
    else if (status === 'optimized') { bg='#ffc107'; fg='#212529'; cls=['bg-warning','text-dark']; }
    cls.forEach(function(c){ sel.classList.add(c); });
    sel.style.setProperty('background-color', bg, 'important');
    sel.style.setProperty('color', fg, 'important');
  }
  async function saveStatus(sel) {
    var row = sel.closest('tr');
    var msg = row ? row.querySelector('.js-status-msg') : null;
    var dateInput = row ? row.querySelector('.js-status-updated-input') : null;
    if(msg) msg.textContent = 'Saving...';
    try {
      var fd = new FormData();
      fd.append('status', sel.value);
      fd.append('csrf_token', csrf);
      if (dateInput && dateInput.value) fd.append('status_updated', dateInput.value);
      var res = await fetch(sel.getAttribute('data-url'), {method:'POST', body: fd});
      var data = await res.json();
      if (data.ok) {
        applyStatusClass(sel, data.status);
        if(msg) msg.textContent = 'Saved';
      } else {
        if(msg) msg.textContent = data.error || 'Error';
      }
      setTimeout(function(){ if(msg) msg.textContent=''; }, 1500);
    } catch(e) { if(msg) msg.textContent = 'Error'; }
  }
  document.querySelectorAll('.js-not-ranking-status').forEach(function(sel){
    applyStatusClass(sel, sel.value);
    sel.addEventListener('change', function(){ applyStatusClass(sel, sel.value); saveStatus(sel); });
    var row = sel.closest('tr');
    var dateInput = row ? row.querySelector('.js-status-updated-input') : null;
    if (dateInput) dateInput.addEventListener('change', function(){ saveStatus(sel); });
  });

  var copyBtn = document.getElementById('copyNotRankingSheetBtn');
  var table = document.getElementById('notRankingTable');
  if (copyBtn && table) {
    copyBtn.addEventListener('click', async function(){
      var rows = Array.prototype.slice.call(table.querySelectorAll('tr')).map(function(row){
        var cells = Array.prototype.slice.call(row.querySelectorAll('th,td'));
        var last = cells[cells.length - 1];
        if (last && /action/i.test((last.innerText||'').trim())) cells = cells.slice(0, -1);
        return cells.map(function(cell){
          var sel = cell.querySelector('select');
          var inp = cell.querySelector('input');
          var txt = sel ? (sel.options[sel.selectedIndex] ? sel.options[sel.selectedIndex].text : sel.value) : (inp ? inp.value : (cell.innerText || ''));
          return txt.replace(/\t/g,' ').replace(/\n/g,' ').trim();
        }).join('\t');
      });
      var tsv = rows.join('\n');
      var copied = false;
      try { await navigator.clipboard.writeText(tsv); copied = true; }
      catch(e) { var ta=document.createElement('textarea'); ta.value=tsv; document.body.appendChild(ta); ta.select(); try{copied=document.execCommand('copy');}catch(err){} document.body.removeChild(ta); }
      var orig='Copy Google Sheet format'; copyBtn.textContent = copied ? 'Copied!' : 'Copy failed'; setTimeout(function(){copyBtn.textContent=orig;},2000);
    });
  }
})();

// SERP check select-all (ranking tracking page)
(function(){
  var all = document.getElementById('selectAllRankTargets');
  if(!all) return;
  all.addEventListener('change', function(){
    document.querySelectorAll('.js-rank-target-check').forEach(function(cb){ cb.checked = all.checked; });
  });
})();


// Serper location autosuggest (ranking tracking page)
(function(){
  var input = document.getElementById('serperLocationSuggestions') ? document.getElementById('serper_location') : null;
  var box = document.getElementById('serperLocationSuggestions');
  if(!input || !box) return;
  var timer = null;
  function hide(){ box.classList.add('d-none'); box.innerHTML=''; }
  function show(items){
    box.innerHTML='';
    if(!items || !items.length){ hide(); return; }
    items.forEach(function(it){
      var name = (it && it.name) ? String(it.name) : '';
      if(!name) return;
      var btn = document.createElement('button');
      btn.type = 'button';
      btn.className = 'list-group-item list-group-item-action py-1 px-2 small';
      btn.textContent = name;
      btn.addEventListener('click', function(){ input.value = name; hide(); });
      box.appendChild(btn);
    });
    if(box.children.length) box.classList.remove('d-none'); else hide();
  }
  input.addEventListener('input', function(){
    var q = (input.value || '').trim();
    if(timer) clearTimeout(timer);
    if(q.length < 2){ hide(); return; }
    timer = setTimeout(function(){
      fetch('/seo-reports/serper/locations?q=' + encodeURIComponent(q), {credentials:'same-origin'})
        .then(function(r){ return r.ok ? r.json() : {locations:[]}; })
        .then(function(data){ show((data && data.locations) ? data.locations : []); })
        .catch(function(){ hide(); });
    }, 220);
  });
  document.addEventListener('click', function(e){
    if(e.target === input || box.contains(e.target)) return;
    hide();
  });
  input.addEventListener('keydown', function(e){ if(e.key === 'Escape') hide(); });
})();


// Serper check async job (ranking tracking page)
(function(){
  var form = document.getElementById('serperCheckForm');
  var statusEl = document.getElementById('serperJobStatus');
  var actionsEl = document.getElementById('serperJobActions');
  var cancelBtn = document.getElementById('serperCancelBtn');
  if(!form || !statusEl) return;
  var currentJob = null;
  var pollTimer = null;

  function setStatus(msg, cls){
    statusEl.className = 'mt-2 small ' + (cls || 'text-muted');
    statusEl.textContent = msg;
    statusEl.classList.remove('d-none');
  }
  function setRunning(running){
    var btn = form.querySelector('button[type="submit"]');
    if(btn) btn.disabled = running;
    if(actionsEl) actionsEl.classList.toggle('d-none', !running);
  }
  function stopPoll(){ if(pollTimer){ clearInterval(pollTimer); pollTimer=null; } }

  async function poll(jobId){
    try{
      var r = await fetch('/seo-reports/serper-jobs/' + encodeURIComponent(jobId), {credentials:'same-origin'});
      var data = await r.json();
      if(!data.ok){ setStatus(data.error || 'Job status error', 'text-danger'); setRunning(false); stopPoll(); return; }
      var msg = (data.message || data.status || '') + ' [' + (data.processed||0) + '/' + (data.total||0) + ']';
      if(data.current_keyword) msg += ' - ' + data.current_keyword;
      msg += ' | credits used: ' + (data.credits_used||0);
      if(data.balance !== null && data.balance !== undefined) msg += ' | remaining: ' + data.balance;
      if(data.errors) msg += ' | errors: ' + data.errors;
      setStatus(msg, data.status === 'error' ? 'text-danger' : (data.status === 'cancelled' ? 'text-warning' : 'text-info'));
      if(data.finished){
        setRunning(false); stopPoll(); currentJob = null;
        if(data.status === 'done' || data.status === 'cancelled'){
          setStatus((data.message || msg) + ' Refresh page to see updated rankings.', data.status === 'done' ? 'text-success' : 'text-warning');
        }
      }
    }catch(e){ /* keep polling */ }
  }

  form.addEventListener('submit', async function(e){
    e.preventDefault();
    if(currentJob) return;
    stopPoll();
    setStatus('Starting SERP check...', 'text-info');
    setRunning(true);
    try{
      var fd = new FormData(form);
      var r = await fetch(form.action, {method:'POST', body: fd, credentials:'same-origin'});
      var data = await r.json();
      if(!data.ok){ setStatus(data.error || 'Failed to start check', 'text-danger'); setRunning(false); return; }
      currentJob = data.job_id;
      setStatus('Job started. 0/' + (data.total||0), 'text-info');
      poll(currentJob);
      pollTimer = setInterval(function(){ if(currentJob) poll(currentJob); }, 2500);
    }catch(err){
      setStatus('Failed to start SERP check.', 'text-danger'); setRunning(false);
    }
  });

  if(cancelBtn){
    cancelBtn.addEventListener('click', async function(){
      if(!currentJob) return;
      cancelBtn.disabled = true;
      try{
        var fd = new FormData();
        var csrf = form.querySelector('input[name="csrf_token"]');
        if(csrf) fd.append('csrf_token', csrf.value);
        await fetch('/seo-reports/serper-jobs/' + encodeURIComponent(currentJob) + '/cancel', {method:'POST', body: fd, credentials:'same-origin'});
        setStatus('Cancel requested...', 'text-warning');
      }catch(e){}
      cancelBtn.disabled = false;
    });
  }
})();


// SEO Report Projects - add/edit modal
(function () {
  var modal = document.getElementById('projectModal');
  var form = document.getElementById('projectForm');
  if (!modal || !form) return;
  var title = document.getElementById('projectModalLabel');
  var nameInput = document.getElementById('name');
  var websiteInput = document.getElementById('website_url');
  var teamInput = document.getElementById('team_member_id');
  var startInput = document.getElementById('start_date');
  var endInput = document.getElementById('end_date');

  modal.addEventListener('show.bs.modal', function (e) {
    var btn = e.relatedTarget;
    if (!btn) return;
    var mode = btn.getAttribute('data-mode') || 'add';
    if (mode === 'edit') {
      var row = btn.closest('tr');
      if (title) title.textContent = 'Edit Project';
      form.action = (row && row.getAttribute('data-edit-action')) || '/seo-reports/projects/new';
      if (nameInput) nameInput.value = (row && row.getAttribute('data-name')) || '';
      if (websiteInput) websiteInput.value = (row && row.getAttribute('data-website')) || '';
      if (teamInput) teamInput.value = (row && row.getAttribute('data-team-member-id')) || '';
      if (startInput) startInput.value = (row && row.getAttribute('data-start-date')) || '';
      if (endInput) endInput.value = (row && row.getAttribute('data-end-date')) || '';
    } else {
      if (title) title.textContent = 'Add Project';
      form.action = '/seo-reports/projects/new';
      if (form.reset) form.reset();
      if (teamInput) teamInput.value = '';
    }
  });
})();

// SEO Report Projects - delete modal
(function () {
  var modal = document.getElementById('deleteProjectModal');
  var form = document.getElementById('deleteProjectForm');
  if (!modal || !form) return;
  var nameEl = document.getElementById('deleteProjectName');
  modal.addEventListener('show.bs.modal', function (e) {
    var btn = e.relatedTarget;
    if (!btn) return;
    form.action = btn.getAttribute('data-action') || '';
    if (nameEl) nameEl.textContent = btn.getAttribute('data-name') || 'this project';
  });
})();

// SEO Report Team Members - add/edit modal
(function () {
  var modal = document.getElementById('teamMemberModal');
  var form = document.getElementById('teamMemberForm');
  if (!modal || !form) return;
  var title = document.getElementById('teamMemberModalLabel');
  var nameInput = document.getElementById('member_name');
  var statusInput = document.getElementById('member_status');
  var leaveDateInput = document.getElementById('member_leave_date');
  var extra = document.getElementById('memberExtraFields');

  modal.addEventListener('show.bs.modal', function (e) {
    var btn = e.relatedTarget;
    if (!btn) return;
    var mode = btn.getAttribute('data-mode') || 'add';
    if (mode === 'edit') {
      var row = btn.closest('tr');
      if (title) title.textContent = 'Edit Team Member';
      form.action = (row && row.getAttribute('data-edit-action')) || '/seo-reports/team-members/new';
      if (nameInput) nameInput.value = (row && row.getAttribute('data-name')) || '';
      if (statusInput) statusInput.value = (row && row.getAttribute('data-status')) || 'active';
      if (leaveDateInput) leaveDateInput.value = (row && row.getAttribute('data-leave-date')) || '';
      if (extra) extra.classList.remove('d-none');
    } else {
      if (title) title.textContent = 'Add Team Member';
      form.action = '/seo-reports/team-members/new';
      if (form.reset) form.reset();
      if (statusInput) statusInput.value = 'active';
      if (extra) extra.classList.add('d-none');
    }
  });
})();

// SEO Report Team Members - delete modal
(function () {
  var modal = document.getElementById('deleteMemberModal');
  var form = document.getElementById('deleteMemberForm');
  if (!modal || !form) return;
  var nameEl = document.getElementById('deleteMemberName');
  modal.addEventListener('show.bs.modal', function (e) {
    var btn = e.relatedTarget;
    if (!btn) return;
    form.action = btn.getAttribute('data-action') || '';
    if (nameEl) nameEl.textContent = btn.getAttribute('data-name') || 'this team member';
  });
})();

// Team member leave modal
(function () {
  var modal = document.getElementById('leaveModal');
  var form = document.getElementById('leaveForm');
  if (!modal || !form) return;
  var sel = document.getElementById('leave_status_select');
  var reason = document.getElementById('leave_reason_input');
  var reasonReq = document.getElementById('leaveReasonRequired');
  var start = document.getElementById('leave_start_date_input');
  var end = document.getElementById('leave_end_date_input');
  var durVal = document.getElementById('leave_duration_value');
  var durUnit = document.getElementById('leave_duration_unit');
  var leaveId = document.getElementById('leave_id_input');
  var memberSel = document.getElementById('leave_member_id');

  function syncReason() {
    var isOther = sel && sel.value === 'other';
    if (reasonReq) reasonReq.classList.toggle('d-none', !isOther);
    if (reason) reason.required = !!isOther;
  }
  function syncDurationDefault() {
    if (!sel || !durVal || !durUnit) return;
    if (sel.value === 'half_day' && (!durVal.value || durVal.value === '1') && durUnit.value === 'days') durVal.value = '0.5';
    if (sel.value === 'planned' || sel.value === 'absent' || sel.value === 'sick' || sel.value === 'other') {
      if (durVal.value === '0.5' && sel.value !== 'half_day') durVal.value = '1';
    }
  }
  if (sel) sel.addEventListener('change', function () { syncReason(); syncDurationDefault(); });
  if (durUnit) durUnit.addEventListener('change', syncReason);
  syncReason();

  modal.addEventListener('show.bs.modal', function (e) {
    var btn = e.relatedTarget;
    var isEdit = btn && btn.classList.contains('js-edit-leave');
    form.action = isEdit ? (btn.getAttribute('data-edit-action') || '/seo-reports/team-members/leave') : '/seo-reports/team-members/leave';
    if (leaveId) leaveId.value = '';
    if (!isEdit) {
      if (reason) reason.value = '';
      if (durVal) durVal.value = '1';
      if (durUnit) durUnit.value = 'days';
      if (sel) sel.value = 'planned';
      if (start && !start.value) start.valueAsDate = new Date();
      if (end && !end.value) end.value = start ? start.value : '';
      syncReason(); syncDurationDefault();
      return;
    }
    var sd = btn.getAttribute('data-start-date') || btn.getAttribute('data-date') || '';
    var ed = btn.getAttribute('data-end-date') || sd;
    var type = btn.getAttribute('data-type') || 'planned';
    var rsn = btn.getAttribute('data-reason') || '';
    var dur = parseFloat(btn.getAttribute('data-duration') || '1');
    var mid = btn.getAttribute('data-member-id') || '';
    if (memberSel && mid) memberSel.value = mid;
    if (start) start.value = sd;
    if (end) end.value = ed;
    if (sel) sel.value = type;
    if (reason) reason.value = rsn;
    if (durVal) durVal.value = String(dur > 0 ? dur : 1);
    if (durUnit) durUnit.value = 'days';
    syncReason(); syncDurationDefault();
  });

  form.addEventListener('submit', function (e) {
    if (sel && sel.value === 'other' && reason && !reason.value.trim()) {
      e.preventDefault();
      reason.focus();
      reason.classList.add('is-invalid');
      setTimeout(function(){ reason.classList.remove('is-invalid'); }, 1500);
    }
  });
})();


// Ranking target history modal
(function () {
  var modal = document.getElementById('rankingHistoryModal');
  if (!modal) return;
  var title = document.getElementById('rankingHistoryTitle');
  var meta = document.getElementById('rankingHistoryMeta');
  var body = document.getElementById('rankingHistoryBody');
  modal.addEventListener('show.bs.modal', function (e) {
    var btn = e.relatedTarget;
    if (!btn) return;
    var url = btn.getAttribute('data-history-url');
    if (title) title.textContent = 'Ranking History';
    if (meta) meta.textContent = 'Loading...';
    if (body) body.innerHTML = '<tr><td colspan="4" class="p-3 hint">Loading...</td></tr>';
    if (!url) return;
    fetch(url, {credentials: 'same-origin'})
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data.ok) {
          if (meta) meta.textContent = data.error || 'Failed to load history.';
          if (body) body.innerHTML = '<tr><td colspan="4" class="p-3 text-danger">Failed to load history.</td></tr>';
          return;
        }
        var tgt = data.target || {};
        if (title) title.textContent = 'Ranking History: ' + (tgt.keyword || '');
        if (meta) meta.textContent = tgt.url || '';
        var updates = data.updates || [];
        if (!updates.length) {
          if (body) body.innerHTML = '<tr><td colspan="4" class="p-3 hint">No history yet.</td></tr>';
          return;
        }
        var html = '';
        updates.forEach(function (u) {
          var pos = (u.position !== null && u.position !== undefined && u.position !== 0) ? u.position : null;
          var sp = (u.serp_page !== null && u.serp_page !== undefined && u.serp_page !== 0) ? u.serp_page : null;
          var posCell = pos !== null ? String(pos) : '-';
          var spCell = sp !== null ? String(sp) : '-';
          var diff = u.diff;
          var changeCell = '<span class="text-muted">-</span>';
          if (diff !== null && diff !== undefined) {
            if (diff > 0) changeCell = '<span class="badge text-bg-success">▲ ' + diff + '</span>';
            else if (diff < 0) changeCell = '<span class="badge text-bg-danger">▼ ' + Math.abs(diff) + '</span>';
            else changeCell = '<span class="badge text-bg-secondary">No Change</span>';
            if (u.prev !== null && u.prev !== undefined) changeCell += '<div class="small text-muted">' + u.prev + ' → ' + (pos !== null ? pos : 'NR') + '</div>';
          }
          html += '<tr><td>' + (u.date || '-') + '</td><td>' + posCell + '</td><td>' + spCell + '</td><td>' + changeCell + '</td></tr>';
        });
        if (body) body.innerHTML = html;
      })
      .catch(function () {
        if (meta) meta.textContent = 'Failed to load history.';
        if (body) body.innerHTML = '<tr><td colspan="4" class="p-3 text-danger">Failed to load history.</td></tr>';
      });
  });
})();


// SEO Projects table search
(function () {
  var search = document.getElementById('projectSearch');
  var rows = Array.prototype.slice.call(document.querySelectorAll('tr.project-row'));
  var noResults = document.getElementById('noProjectResults');
  if (!search || !rows.length) return;
  function apply() {
    var q = (search.value || '').toLowerCase().trim();
    var shown = 0;
    rows.forEach(function (row) {
      var name = (row.getAttribute('data-name') || '').toLowerCase();
      var website = (row.getAttribute('data-website') || '').toLowerCase();
      var status = (row.getAttribute('data-status') || '').toLowerCase();
      var match = !q || name.indexOf(q) !== -1 || website.indexOf(q) !== -1 || status.indexOf(q) !== -1;
      row.classList.toggle('d-none', !match);
      if (match) shown++;
    });
    if (noResults) noResults.classList.toggle('d-none', shown !== 0);
  }
  search.addEventListener('input', apply);
})();

// Team Members table search
(function () {
  var search = document.getElementById('memberSearch');
  var rows = Array.prototype.slice.call(document.querySelectorAll('tr.member-row'));
  var noResults = document.getElementById('noMemberResults');
  if (!search || !rows.length) return;
  function apply() {
    var q = (search.value || '').toLowerCase().trim();
    var shown = 0;
    rows.forEach(function (row) {
      var name = (row.getAttribute('data-name') || '').toLowerCase();
      var status = (row.getAttribute('data-status') || '').toLowerCase();
      var match = !q || name.indexOf(q) !== -1 || status.indexOf(q) !== -1;
      row.classList.toggle('d-none', !match);
      if (match) shown++;
    });
    if (noResults) noResults.classList.toggle('d-none', shown !== 0);
  }
  search.addEventListener('input', apply);
})();
