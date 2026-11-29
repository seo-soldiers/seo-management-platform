(function () {
  'use strict';
  var form = document.getElementById('linkForm');
  var modalEl = document.getElementById('linkModal');
  var filterForm = document.getElementById('masterLinksFilter');

  if (filterForm) {
    filterForm.querySelectorAll('.js-auto-filter').forEach(function (el) {
      el.addEventListener('change', function () {
        filterForm.submit();
      });
    });
    var q = document.getElementById('ml-q');
    if (q) {
      var timer = null;
      q.addEventListener('input', function () {
        clearTimeout(timer);
        timer = setTimeout(function () { filterForm.submit(); }, 400);
      });
      q.addEventListener('keydown', function (e) {
        if (e.key === 'Enter') {
          e.preventDefault();
          clearTimeout(timer);
          filterForm.submit();
        }
      });
    }
  }

  if (!form || !modalEl) return;
  var titleEl = document.getElementById('linkModalTitle');
  var submitBtn = document.getElementById('linkSubmitBtn');
  var catSelect = document.getElementById('link_category_select');
  var catNew = document.getElementById('link_category_new');
  var catHidden = document.getElementById('link_category');

  function syncCategory() {
    if (!catSelect || !catHidden) return;
    if (catSelect.value === '__new__') {
      if (catNew) { catNew.classList.remove('d-none'); catNew.required = true; }
      catHidden.value = catNew ? catNew.value.trim() : '';
    } else {
      if (catNew) { catNew.classList.add('d-none'); catNew.required = false; catNew.value = ''; }
      catHidden.value = catSelect.value || 'General';
    }
  }

  function setCategory(value) {
    if (!catSelect || !catHidden) return;
    var v = (value || 'General').trim() || 'General';
    var has = Array.prototype.some.call(catSelect.options, function (o) { return o.value === v; });
    if (has) {
      catSelect.value = v;
      if (catNew) { catNew.value = ''; catNew.required = false; catNew.classList.add('d-none'); }
      catHidden.value = v;
    } else {
      catSelect.value = '__new__';
      if (catNew) { catNew.value = v; catNew.required = true; catNew.classList.remove('d-none'); }
      catHidden.value = v;
    }
  }

  if (catSelect) catSelect.addEventListener('change', syncCategory);
  if (catNew) catNew.addEventListener('input', syncCategory);
  if (form) form.addEventListener('submit', function () { syncCategory(); });

  function setAddMode() {
    form.action = '/master-links/new';
    if (titleEl) titleEl.textContent = 'Add Link';
    if (submitBtn) submitBtn.textContent = 'Add Link';
    form.reset();
    var date = document.getElementById('link_date');
    if (date) date.value = new Date().toISOString().slice(0, 10);
    setCategory('General');
  }

  function setEditMode(btn) {
    var id = btn.getAttribute('data-id');
    form.action = '/master-links/' + id + '/edit';
    if (titleEl) titleEl.textContent = 'Edit Link';
    if (submitBtn) submitBtn.textContent = 'Save Changes';
    document.getElementById('link_title').value = btn.getAttribute('data-title') || '';
    document.getElementById('link_url').value = btn.getAttribute('data-url') || '';
    setCategory(btn.getAttribute('data-category') || 'General');
    document.getElementById('link_notes').value = btn.getAttribute('data-notes') || '';
    document.getElementById('link_date').value = btn.getAttribute('data-date') || '';
    document.getElementById('link_important').checked = btn.getAttribute('data-important') === '1';
  }

  modalEl.addEventListener('show.bs.modal', function (event) {
    var rel = event.relatedTarget;
    if (rel && rel.classList.contains('js-edit-link')) {
      setEditMode(rel);
      return;
    }
    if (rel && rel.id === 'addLinkBtn') setAddMode();
  });

  document.getElementById('addLinkBtn')?.addEventListener('click', setAddMode);

  document.querySelectorAll('.js-delete-link').forEach(function (f) {
    f.addEventListener('submit', function (e) {
      if (!confirm('Delete this link?')) e.preventDefault();
    });
  });
})();