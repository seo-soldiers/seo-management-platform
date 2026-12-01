(function () {
  'use strict';

  function s(v) { return (v == null ? '' : String(v)).trim(); }

  async function copyText(text) {
    if (navigator.clipboard && navigator.clipboard.writeText) {
      await navigator.clipboard.writeText(text);
      return true;
    }
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.style.position = 'fixed';
    ta.style.opacity = '0';
    document.body.appendChild(ta);
    ta.focus();
    ta.select();
    var ok = false;
    try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
    document.body.removeChild(ta);
    return ok;
  }

  function showToast(msg) {
    var el = document.getElementById('wrToast');
    if (!el) {
      el = document.createElement('div');
      el.id = 'wrToast';
      el.style.cssText = 'position:fixed;right:16px;bottom:16px;background:#111827;color:#fff;padding:10px 14px;border-radius:8px;font-size:13px;z-index:2000;opacity:0;transition:opacity .2s;box-shadow:0 6px 18px rgba(0,0,0,.2)';
      document.body.appendChild(el);
    }
    el.textContent = msg;
    el.style.opacity = '1';
    clearTimeout(el._t);
    el._t = setTimeout(function () { el.style.opacity = '0'; }, 1800);
  }

  // List page copy buttons
  document.querySelectorAll('.js-copy-whatsapp[data-report-id]').forEach(function (btn) {
    btn.addEventListener('click', async function () {
      var id = btn.getAttribute('data-report-id');
      if (!id) return;
      var copyIcon = btn.querySelector('.copy-icon');
      var copiedIcon = btn.querySelector('.copied-icon');
      btn.disabled = true;
      try {
        var res = await fetch('/seo-reports/weekly-reports/' + encodeURIComponent(id) + '/whatsapp', { credentials: 'same-origin' });
        var data = await res.json();
        if (!data.ok) throw new Error(data.error || 'Failed');
        var ok = await copyText(data.text || '');
        if (copyIcon && copiedIcon) { copyIcon.style.display = ok ? 'none' : ''; copiedIcon.style.display = ok ? '' : 'none'; }
        showToast(ok ? 'Copied for WhatsApp' : 'Copy failed');
        setTimeout(function () { if (copyIcon && copiedIcon) { copyIcon.style.display = ''; copiedIcon.style.display = 'none'; } }, 1600);
      } catch (e) {
        showToast('Copy failed');
      }
      btn.disabled = false;
    });
  });

  var form = document.getElementById('weeklyReportForm');
  if (!form) return;

  var preview = document.getElementById('wrWhatsappPreview');
  var copyBtn = document.getElementById('wrCopyWhatsapp');
  var copyStatus = document.getElementById('wrCopyStatus');

  function getKV(bodyId, labelName, valueName) {
    var body = document.getElementById(bodyId);
    if (!body) return [];
    var labels = body.querySelectorAll('input[name="' + labelName + '"]');
    var values = body.querySelectorAll('input[name="' + valueName + '"]');
    var items = [];
    for (var i = 0; i < labels.length; i++) {
      var l = s(labels[i].value);
      var v = s(values[i] ? values[i].value : '');
      if (l || v) items.push({ label: l, value: v });
    }
    return items;
  }
  function getBullets() {
    var body = document.getElementById('wrOnpageBody');
    if (!body) return [];
    var items = [];
    body.querySelectorAll('textarea[name="onpage_item"]').forEach(function (ta) {
      var v = s(ta.value);
      if (v) items.push(v);
    });
    return items;
  }

  function buildWhatsApp() {
    var name = s(document.getElementById('wrProjectName').value);
    var start = s(document.getElementById('wrStartDate').value);
    var reportDate = s(document.getElementById('wrReportDate').value);
    var greeting = s(document.getElementById('wrGreeting').value) || 'Dear Client,';
    var intro = s(document.getElementById('wrIntro').value);
    var overview = getKV('wrOverviewBody', 'overview_label', 'overview_value');
    var onpageTitle = s(document.getElementById('wrOnpageTitle').value) || 'ON-PAGE :';
    var onpage = getBullets();
    var offpageTitle = s(document.getElementById('wrOffpageTitle').value) || 'OFF PAGE:';
    var offpage = getKV('wrOffpageBody', 'offpage_label', 'offpage_value');
    var closing = s(document.getElementById('wrClosing').value) || 'Best regards,\nFreshora Digital Technologies';

    function fmtDate(iso) {
      if (!iso) return '';
      var m = iso.match(/^(\d{4})-(\d{2})-(\d{2})$/);
      if (m) return m[3] + '-' + m[2] + '-' + m[1];
      return iso;
    }

    var lines = [];
    if (name) { lines.push('*' + name + '*'); lines.push(''); }
    if (name) lines.push('*Project Name:* ' + name);
    if (fmtDate(start)) lines.push('*Project Start Date:* ' + fmtDate(start));
    if (fmtDate(reportDate)) lines.push('*Weekly Update:* ' + fmtDate(reportDate));
    if (lines.length && lines[lines.length - 1] !== '') lines.push('');
    if (greeting) { lines.push(greeting); lines.push(''); }
    if (intro) { lines.push(intro); lines.push(''); }
    if (overview.length) {
      lines.push('*WEBSITE OVERVIEW*');
      overview.forEach(function (it) {
        if (it.label && it.value) lines.push('• ' + it.label + ': ' + it.value);
        else if (it.label) lines.push('• ' + it.label);
        else if (it.value) lines.push('• ' + it.value);
      });
      lines.push('');
    }
    if (onpage.length) {
      lines.push('*' + onpageTitle + '*');
      onpage.forEach(function (b) {
        if (/^[•\-*]\s/.test(b)) lines.push(b);
        else lines.push('• ' + b);
      });
      lines.push('');
    }
    if (offpage.length) {
      lines.push('*' + offpageTitle + '*');
      offpage.forEach(function (it) {
        if (it.label && it.value) lines.push('• ' + it.label + ' - ' + it.value);
        else if (it.label) lines.push('• ' + it.label);
        else if (it.value) lines.push('• ' + it.value);
      });
      lines.push('');
    }
    closing.split(/\r?\n/).forEach(function (l) { lines.push(l); });
    while (lines.length && lines[lines.length - 1] === '') lines.pop();
    return lines.join('\n');
  }

  function refreshPreview() {
    if (preview) preview.value = buildWhatsApp();
  }

  form.addEventListener('input', function (e) {
    if (e.target && (e.target.matches('input,textarea,select'))) refreshPreview();
  });
  form.addEventListener('change', function (e) {
    if (e.target && (e.target.matches('input,textarea,select'))) refreshPreview();
  });

  document.addEventListener('click', function (e) {
    var rm = e.target.closest('.js-remove-row');
    if (rm) {
      var tr = rm.closest('tr');
      var br = rm.closest('.wr-bullet-row');
      if (tr) tr.remove();
      if (br) {
        br.remove();
        var body = document.getElementById('wrOnpageBody');
        var empty = document.getElementById('wrOnpageEmpty');
        if (body && !body.querySelector('.wr-bullet-row') && empty) empty.style.display = '';
      }
      refreshPreview();
    }
  });

  function addRow(tplId, bodyId) {
    var tpl = document.getElementById(tplId);
    var body = document.getElementById(bodyId);
    if (!tpl || !body) return;
    var node = tpl.content.firstElementChild.cloneNode(true);
    body.appendChild(node);
    refreshPreview();
  }

  var addOverview = document.getElementById('wrAddOverview');
  if (addOverview) addOverview.addEventListener('click', function () { addRow('wrOverviewRowTpl', 'wrOverviewBody'); });
  var addOffpage = document.getElementById('wrAddOffpage');
  if (addOffpage) addOffpage.addEventListener('click', function () { addRow('wrOffpageRowTpl', 'wrOffpageBody'); });
  var addOnpage = document.getElementById('wrAddOnpage');
  if (addOnpage) addOnpage.addEventListener('click', function () {
    var empty = document.getElementById('wrOnpageEmpty');
    if (empty) empty.style.display = 'none';
    addRow('wrOnpageRowTpl', 'wrOnpageBody');
  });

  function applyPrefillData(data, kind) {
    if (kind === 'overview' || kind === 'all') {
      var ob = document.getElementById('wrOverviewBody');
      ob.innerHTML = '';
      (data.overview_items || []).forEach(function (it) {
        var tpl = document.getElementById('wrOverviewRowTpl');
        var node = tpl.content.firstElementChild.cloneNode(true);
        node.querySelector('input[name="overview_label"]').value = it.label || '';
        node.querySelector('input[name="overview_value"]').value = it.value || '';
        ob.appendChild(node);
      });
    }
    if (kind === 'offpage' || kind === 'all') {
      var fb = document.getElementById('wrOffpageBody');
      fb.innerHTML = '';
      (data.offpage_items || []).forEach(function (it) {
        var tpl = document.getElementById('wrOffpageRowTpl');
        var node = tpl.content.firstElementChild.cloneNode(true);
        node.querySelector('input[name="offpage_label"]').value = it.label || '';
        node.querySelector('input[name="offpage_value"]').value = it.value || '';
        fb.appendChild(node);
      });
    }
    if (kind === 'overview' || kind === 'all') {
      var nameEl = document.getElementById('wrProjectName');
      if (nameEl && !s(nameEl.value)) nameEl.value = data.project_name || '';
      var startEl = document.getElementById('wrStartDate');
      if (startEl && !s(startEl.value) && data.project_start_date) startEl.value = data.project_start_date;
      var introEl = document.getElementById('wrIntro');
      if (introEl && data.intro_text) introEl.value = data.intro_text;
    }
    refreshPreview();
  }

  async function prefill(kind, btn) {
    var projectId = s(document.getElementById('wrProjectId').value);
    var reportDate = s(document.getElementById('wrReportDate').value);
    if (!projectId) return;
    var wantSync = (kind === 'overview' || kind === 'all') ? 1 : 0;
    var origHtml = btn ? btn.innerHTML : '';
    if (btn) { btn.disabled = true; btn.innerHTML = wantSync ? '<span class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span>Syncing sitemap...' : '<span class="spinner-border spinner-border-sm me-1" role="status" aria-hidden="true"></span>Loading...'; }
    try {
      var url = '/seo-reports/weekly-reports/prefill?project_id=' + encodeURIComponent(projectId) + '&report_date=' + encodeURIComponent(reportDate) + '&sync=' + wantSync;
      var res = await fetch(url, { credentials: 'same-origin' });
      var data = await res.json();
      if (!data.ok) { alert(data.error || 'Prefill failed'); return; }
      applyPrefillData(data, kind);
      // if syncing in background, poll until done (server continues even if user leaves page)
      var tries = 0;
      while (data.syncing && tries < 120) {
        tries++;
        await new Promise(function (r) { setTimeout(r, 3000); });
        try {
          var r2 = await fetch('/seo-reports/weekly-reports/prefill?project_id=' + encodeURIComponent(projectId) + '&report_date=' + encodeURIComponent(reportDate) + '&sync=0', { credentials: 'same-origin' });
          data = await r2.json();
          if (data.ok) applyPrefillData(data, kind);
          if (!data.syncing) break;
        } catch (e) { break; }
      }
      if (data.sync_error) console.warn('Sitemap sync warning:', data.sync_error);
      if (wantSync && !data.syncing) showToast('Sitemap sync complete');
    } finally {
      if (btn) { btn.disabled = false; btn.innerHTML = origHtml; }
    }
  }

  var prefillOverview = document.getElementById('wrPrefillOverview');
  if (prefillOverview) prefillOverview.addEventListener('click', function () { prefill('overview', prefillOverview); });
  var prefillOffpage = document.getElementById('wrPrefillOffpage');
  if (prefillOffpage) prefillOffpage.addEventListener('click', function () { prefill('offpage', prefillOffpage); });

  var projectSel = document.getElementById('wrProjectId');
  if (projectSel) projectSel.addEventListener('change', function () {
    var opt = projectSel.options[projectSel.selectedIndex];
    var nameEl = document.getElementById('wrProjectName');
    var startEl = document.getElementById('wrStartDate');
    var introEl = document.getElementById('wrIntro');
    var pname = opt ? (opt.getAttribute('data-name') || '') : '';
    var pstart = opt ? (opt.getAttribute('data-start') || '') : '';
    if (nameEl) nameEl.value = pname;
    if (startEl) startEl.value = pstart;
    if (introEl) introEl.value = pname ? ('Here is the current status update for the ' + pname + ' for this week.') : introEl.value;
    refreshPreview();
  });

  if (copyBtn) copyBtn.addEventListener('click', async function () {
    var text = preview ? preview.value : buildWhatsApp();
    var ok = await copyText(text);
    var copyIcon = document.getElementById('wrCopyIcon');
    var copiedIcon = document.getElementById('wrCopiedIcon');
    if (copyIcon && copiedIcon) {
      copyIcon.style.display = ok ? 'none' : '';
      copiedIcon.style.display = ok ? '' : 'none';
      setTimeout(function () { copyIcon.style.display = ''; copiedIcon.style.display = 'none'; }, 1800);
    }
    if (copyStatus) {
      copyStatus.textContent = ok ? 'Copied for WhatsApp.' : 'Copy failed. Select text and copy manually.';
      setTimeout(function () { copyStatus.textContent = ''; }, 2000);
    }
    showToast(ok ? 'Copied for WhatsApp' : 'Copy failed');
  });

  var saveTimer = 0;
  var lastSaved = '';
  var saving = false;
  var explicitSave = false;
  var autosaveCtrl = null;
  form.addEventListener('submit', function () { explicitSave = true; clearTimeout(saveTimer); if (autosaveCtrl) { try { autosaveCtrl.abort(); } catch(e){} autosaveCtrl = null; } });
  function formPayload() { return new FormData(form); }
  async function autosave(silent) {
    if (saving || explicitSave) return;
    var fd = formPayload();
    // don't autosave completely empty new form
    var pid = s(fd.get('project_id'));
    if (!pid) return;
    var sig = JSON.stringify(Array.from(fd.entries()));
    if (sig === lastSaved) return;
    saving = true;
    if (copyStatus && !silent) copyStatus.textContent = 'Saving draft...';
    if (autosaveCtrl) { try { autosaveCtrl.abort(); } catch(e){} }
    autosaveCtrl = (typeof AbortController !== 'undefined') ? new AbortController() : null;
    try {
      var opts = { method: 'POST', body: fd, credentials: 'same-origin' };
      if (autosaveCtrl) opts.signal = autosaveCtrl.signal;
      var res = await fetch('/seo-reports/weekly-reports/autosave', opts);
      var data = await res.json();
      if (explicitSave) return;
      if (data.ok && data.id) {
        lastSaved = sig;
        var rid = document.getElementById('wrReportId');
        if (rid && !s(rid.value)) {
          rid.value = String(data.id);
          form.action = '/seo-reports/weekly-reports/' + data.id + '/edit';
          history.replaceState(null, '', '/seo-reports/weekly-reports/' + data.id + '/edit');
        }
        if (copyStatus && !silent) { copyStatus.textContent = 'Draft saved'; setTimeout(function(){ if (copyStatus.textContent==='Draft saved') copyStatus.textContent=''; }, 1500); }
      }
    } catch (e) {}
    saving = false;
  }
  form.addEventListener('input', function () { clearTimeout(saveTimer); saveTimer = setTimeout(function(){ autosave(true); }, 1500); });
  form.addEventListener('change', function () { clearTimeout(saveTimer); saveTimer = setTimeout(function(){ autosave(true); }, 1500); });
  document.addEventListener('visibilitychange', function () { if (document.visibilityState === 'hidden' && !explicitSave) { var fd = formPayload(); if (navigator.sendBeacon) { try { navigator.sendBeacon('/seo-reports/weekly-reports/autosave', fd); } catch(e){} } } });
  window.addEventListener('pagehide', function () { if (explicitSave) return; var fd = formPayload(); if (navigator.sendBeacon) { try { navigator.sendBeacon('/seo-reports/weekly-reports/autosave', fd); } catch(e){} } });

  lastSaved = JSON.stringify(Array.from(formPayload().entries()));
  refreshPreview();
})();


// Auto-filter for weekly reports list
(function () {
  document.querySelectorAll('form.js-auto-filter').forEach(function (form) {
    if (form.dataset.autoFilterBound) return;
    form.dataset.autoFilterBound = '1';
    var timer = null;
    var clientTarget = form.getAttribute('data-client-search');
    function submitNow() {
      if (form.requestSubmit) form.requestSubmit(); else form.submit();
    }
    function filterRows() {
      if (!clientTarget) return;
      var tbody = document.querySelector(clientTarget);
      if (!tbody) return;
      var q = '';
      var searchEl = form.querySelector('input[type="search"], input[name="q"]');
      if (searchEl) q = (searchEl.value || '').toLowerCase().trim();
      var rows = tbody.querySelectorAll('tr[data-search-row]');
      var any = false;
      rows.forEach(function (tr) {
        var txt = (tr.getAttribute('data-search') || tr.textContent || '').toLowerCase();
        var show = !q || txt.indexOf(q) !== -1;
        tr.style.display = show ? '' : 'none';
        if (show) any = true;
      });
      var empty = tbody.querySelector('.js-client-empty');
      if (!empty) {
        empty = document.createElement('tr');
        empty.className = 'js-client-empty';
        empty.innerHTML = '<td colspan="5" class="text-muted p-3">No matching reports.</td>';
        empty.style.display = 'none';
        tbody.appendChild(empty);
      }
      empty.style.display = any ? 'none' : '';
    }
    form.querySelectorAll('select, input[type="date"]').forEach(function (el) {
      el.addEventListener('change', submitNow);
    });
    form.querySelectorAll('input[type="text"], input[type="search"], input:not([type])').forEach(function (el) {
      el.addEventListener('input', function () {
        if (clientTarget) { clearTimeout(timer); timer = setTimeout(filterRows, 150); return; }
        clearTimeout(timer);
        timer = setTimeout(submitNow, 350);
      });
    });
    if (clientTarget) filterRows();
  });
})();
