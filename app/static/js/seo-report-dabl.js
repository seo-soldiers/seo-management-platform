(function () {
  'use strict';
  var projectSelect = document.getElementById('dablProjectSelect');
  if (projectSelect) {
    projectSelect.addEventListener('change', function () {
      var url = new URL(window.location.href);
      url.searchParams.set('project_id', projectSelect.value);
      window.location.href = url.toString();
    });
  }

  var canvas = document.getElementById('dablChart');
  var dataEl = document.getElementById('dabl-data');
  if (canvas && dataEl && typeof Chart !== 'undefined') {
    try {
      var d = JSON.parse(dataEl.textContent || '{}');
      new Chart(canvas.getContext('2d'), {
        type: 'line',
        data: {
          labels: d.labels || [],
          datasets: [
            { label: 'Domain Authority', data: d.da || [], borderColor: '#0d6efd', backgroundColor: 'rgba(13,110,253,.08)', tension: .3, yAxisID: 'y', hidden: true },
            { label: 'Backlinks', data: d.backlinks || [], borderColor: '#198754', backgroundColor: 'rgba(25,135,84,.08)', tension: .3, yAxisID: 'y1' }
          ]
        },
        options: {
          responsive: true, interaction: { mode: 'index', intersect: false },
          scales: {
            y: { type: 'linear', position: 'left', beginAtZero: true, title: { display: true, text: 'DA' } },
            y1: { type: 'linear', position: 'right', beginAtZero: true, grid: { drawOnChartArea: false }, title: { display: true, text: 'Backlinks' } }
          }
        }
      });
    } catch (e) {}
  }

  var form = document.getElementById('dablForm');
  var modalEl = document.getElementById('dablModal');
  if (!form || !modalEl) return;
  var bulk = document.getElementById('dablBulkSection');
  var single = document.getElementById('dablSingleSection');
  var title = document.getElementById('dablModalLabel');
  var submit = document.getElementById('dablSubmitBtn');
  var bulkDate = document.getElementById('dabl_bulk_date');
  var fields = ['domain_authority','backlinks','backlinks_dofollow','referring_domains','referring_domains_dofollow','domain_authority_nowww','backlinks_nowww','backlinks_dofollow_nowww','referring_domains_nowww','referring_domains_dofollow_nowww'];

  function toggleSection(section, enabled) {
    if (!section) return;
    section.querySelectorAll('input,select,textarea').forEach(function (el) {
      el.disabled = !enabled;
    });
  }

  function setAddMode() {
    form.action = '/seo-reports/dabl/bulk';
    if (title) title.textContent = 'Add DA / Backlinks';
    if (submit) submit.textContent = 'Save DA / BL';
    if (bulk) bulk.classList.remove('d-none');
    if (single) single.classList.add('d-none');
    toggleSection(bulk, true);
    toggleSection(single, false);
    if (bulkDate) { bulkDate.required = true; bulkDate.value = bulkDate.value || new Date().toISOString().slice(0,10); }
  }

  function setEditMode(btn) {
    var id = btn.getAttribute('data-id');
    form.action = '/seo-reports/dabl/' + id + '/edit';
    if (title) title.textContent = 'Edit DA / Backlinks';
    if (submit) submit.textContent = 'Update DA / BL';
    if (bulk) bulk.classList.add('d-none');
    if (single) single.classList.remove('d-none');
    toggleSection(bulk, false);
    toggleSection(single, true);
    if (bulkDate) bulkDate.required = false;
    var pid = btn.getAttribute('data-project') || '';
    var psel = document.getElementById('dabl_project');
    if (psel) psel.value = pid;
    var dateInput = document.getElementById('dabl_date');
    if (dateInput) dateInput.value = btn.getAttribute('data-date') || '';
    fields.forEach(function (f) {
      var inp = document.getElementById('dabl_' + f);
      if (inp) inp.value = btn.getAttribute('data-' + f) || '';
    });
    var hiddenPid = document.getElementById('dabl_project_id_hidden');
    if (hiddenPid) hiddenPid.value = pid;
  }

  setAddMode();

  document.querySelectorAll('.js-edit-dabl').forEach(function (btn) {
    btn.addEventListener('click', function () { setEditMode(btn); });
  });

  modalEl.addEventListener('show.bs.modal', function (e) {
    var rel = e.relatedTarget;
    if (rel && rel.classList.contains('js-edit-dabl')) return;
    setAddMode();
  });

  document.querySelectorAll('.js-delete-dabl').forEach(function (f) {
    f.addEventListener('submit', function (e) {
      if (!confirm('Delete this DA/BL entry?')) e.preventDefault();
    });
  });

  var selectAll = document.getElementById('dablSelectAll');
  var bulkBtn = document.getElementById('dablBulkDeleteBtn');
  var countEl = document.getElementById('dablSelectedCount');
  var bulkForm = document.getElementById('dablBulkDeleteForm');
  function dablChecks() { return Array.prototype.slice.call(document.querySelectorAll('.js-dabl-select')); }
  function syncDablBulk() {
    var checks = dablChecks();
    var selected = checks.filter(function (c) { return c.checked; }).length;
    if (countEl) countEl.textContent = selected + ' selected';
    if (bulkBtn) bulkBtn.disabled = selected === 0;
    if (selectAll) {
      selectAll.checked = checks.length > 0 && selected === checks.length;
      selectAll.indeterminate = selected > 0 && selected < checks.length;
    }
  }
  if (selectAll) {
    selectAll.addEventListener('change', function () {
      dablChecks().forEach(function (c) { c.checked = selectAll.checked; });
      syncDablBulk();
    });
  }
  dablChecks().forEach(function (c) { c.addEventListener('change', syncDablBulk); });
  if (bulkForm) {
    bulkForm.addEventListener('submit', function (e) {
      var selected = dablChecks().filter(function (c) { return c.checked; }).length;
      if (!selected) { e.preventDefault(); return; }
      if (!confirm('Delete ' + selected + ' selected DA/BL entr' + (selected === 1 ? 'y' : 'ies') + '?')) e.preventDefault();
    });
  }
  syncDablBulk();

  async function loadByDate() {
    if (!bulkDate || !bulkDate.value) return;
    try {
      var res = await fetch('/seo-reports/dabl/by-date?date_value=' + encodeURIComponent(bulkDate.value));
      var data = await res.json();
      var map = {};
      (data.items || []).forEach(function (it) { map[String(it.project_id)] = it; });
      form.querySelectorAll('.dabl-bulk').forEach(function (inp) {
        var pid = inp.getAttribute('data-project-id');
        var field = inp.getAttribute('data-field');
        var item = map[String(pid)];
        inp.value = item && item[field] !== null && item[field] !== undefined ? item[field] : '';
      });
    } catch (e) {}
  }
  if (bulkDate) bulkDate.addEventListener('change', loadByDate);
})();
