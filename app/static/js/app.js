(function () {
  "use strict";

  function csrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.getAttribute("content") : "";
  }

  // Preserve the reading position when a filter/tab link reloads the same page.
  // Without this, selecting a tab at the bottom of a long run jumps to the top.
  const SCROLL_KEY = "blc:scroll:";

  document.addEventListener("click", function (event) {
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const link = event.target && event.target.closest ? event.target.closest("a[href]") : null;
    if (!link || link.hasAttribute("download") || link.hasAttribute("data-filter-page")) return;
    if (link.target && link.target !== "_self") return;
    let target;
    try {
      target = new URL(link.href, window.location.href);
    } catch (error) {
      return;
    }
    if (target.origin !== window.location.origin) return;
    if (target.pathname !== window.location.pathname) return;
    if (!target.search) return; // pure in-page anchor or same URL: no reload
    try {
      window.sessionStorage.setItem(SCROLL_KEY + target.pathname, String(window.scrollY));
    } catch (error) {
      /* Storage can be disabled; navigation still works. */
    }
  }, true);

  function restoreScrollPosition() {
    let saved = null;
    try {
      saved = window.sessionStorage.getItem(SCROLL_KEY + window.location.pathname);
      if (saved !== null) {
        window.sessionStorage.removeItem(SCROLL_KEY + window.location.pathname);
      }
    } catch (error) {
      return;
    }
    const y = parseInt(saved, 10);
    if (!Number.isFinite(y)) return;
    // Run after the browser's own hash jump on the reloaded page.
    window.requestAnimationFrame(function () {
      window.scrollTo(0, y);
    });
  }

  function saveScrollPosition() {
    try {
      window.sessionStorage.setItem(
        SCROLL_KEY + window.location.pathname,
        String(window.scrollY)
      );
    } catch (error) {
      /* Storage can be disabled; the reload still works. */
    }
  }

  if (document.readyState === "complete") {
    restoreScrollPosition();
  } else {
    window.addEventListener("load", function () {
      window.requestAnimationFrame(restoreScrollPosition);
    });
  }

  // Confirmation prompts for destructive forms and buttons. A button can carry
  // its own data-confirm (including buttons that post elsewhere with
  // formaction); otherwise the form's message applies to its default action.
  document.addEventListener("submit", function (event) {
    const form = event.target;
    if (!form || form.tagName !== "FORM") return;
    const submitter = event.submitter;
    const buttonMessage = submitter
      ? submitter.getAttribute("data-confirm")
      : null;
    if (buttonMessage) {
      if (!window.confirm(buttonMessage)) event.preventDefault();
      return;
    }
    const formMessage = form.getAttribute("data-confirm");
    if (!formMessage) return;
    if (
      submitter &&
      submitter.hasAttribute("formaction") &&
      submitter.formAction !== form.action
    ) {
      // The form prompt describes its default action; this button posts
      // somewhere else, so it is a different (and usually safe) action.
      return;
    }
    if (!window.confirm(formMessage)) event.preventDefault();
  }, true);

  // "Go back" buttons (inline javascript: URLs are blocked by the CSP).
  document.querySelectorAll("[data-back]").forEach(function (button) {
    button.addEventListener("click", function () {
      window.history.back();
    });
  });

  // Prevent accidental double submits.
  document.querySelectorAll("form[data-once]").forEach(function (form) {
    form.addEventListener("submit", function () {
      const button = form.querySelector('button[type="submit"]');
      if (button) {
        setTimeout(function () {
          button.disabled = true;
          button.dataset.originalText = button.textContent;
          button.textContent = "Working…";
        }, 10);
      }
    });
  });

  // Copy-to-clipboard.
  document.querySelectorAll("[data-copy]").forEach(function (button) {
    button.addEventListener("click", function () {
      const value = button.getAttribute("data-copy");
      if (!value) return;
      navigator.clipboard.writeText(value).then(function () {
        const original = button.textContent;
        button.textContent = "Copied";
        setTimeout(function () { button.textContent = original; }, 1200);
      });
    });
  });

  // Auto-dismiss success alerts after 6 seconds.
  document.querySelectorAll(".alert-success[data-auto-dismiss]").forEach(function (el) {
    setTimeout(function () { el.classList.add("fade"); }, 6000);
  });

  // Project scope switcher: keep the current page, change only project_id.
  document.querySelectorAll("[data-project-switcher]").forEach(function (select) {
    select.addEventListener("change", function () {
      const url = new URL(window.location.href);
      url.searchParams.set("project_id", select.value);
      url.searchParams.delete("page");
      window.location.assign(url.toString());
    });
  });

  // Show the loading overlay for navigations that write data.
  const loading = document.getElementById("app-loading");
  function showLoading() {
    if (loading) loading.classList.add("is-visible");
  }
  function hideLoading() {
    if (loading) loading.classList.remove("is-visible");
  }
  window.addEventListener("pageshow", hideLoading);
  window.addEventListener("pagehide", hideLoading);
  document.querySelectorAll("form").forEach(function (form) {
    form.addEventListener("submit", function (event) {
      if (event.defaultPrevented) return;
      if (form.getAttribute("data-no-loading") !== null) return;
      // Filter forms are submitted with fetch() by filters.js; showing the
      // full-screen overlay here would cover the page until the next reload.
      if (form.matches("[data-filter-form]")) return;
      showLoading();
      // File downloads keep the current page loaded, so clear the overlay.
      if (form.hasAttribute("data-download")) {
        window.addEventListener("focus", hideLoading, { once: true });
        setTimeout(hideLoading, 7000);
      }
    });
  });
  document.querySelectorAll("a[data-loading]").forEach(function (link) {
    link.addEventListener("click", showLoading);
  });

  // Make whole table rows clickable without breaking inner controls.
  document.querySelectorAll("tr[data-href]").forEach(function (row) {
    row.addEventListener("click", function (event) {
      if (event.target.closest("a, button, input, select, label, form")) return;
      window.location.assign(row.getAttribute("data-href"));
    });
    row.addEventListener("keydown", function (event) {
      if (event.key === "Enter" || event.key === " ") {
        if (event.target.closest("a, button, input, select, label, form")) return;
        event.preventDefault();
        window.location.assign(row.getAttribute("data-href"));
      }
    });
  });

  // Custom date range fields only appear when needed.
  document.querySelectorAll("[data-date-preset]").forEach(function (select) {
    const custom = document.querySelectorAll("[data-custom-date]");
    function sync() {
      const show = select.value === "custom";
      custom.forEach(function (field) {
        field.hidden = !show;
        field.classList.toggle("d-none", !show);
      });
    }
    select.addEventListener("change", sync);
    sync();
  });

  // Bulk selection counters.
  document.querySelectorAll("[data-bulk-form]").forEach(function (form) {
    const boxes = function () {
      return Array.from(form.querySelectorAll('input[type="checkbox"][name]:not([name="select_all"])'));
    };
    const count = form.querySelector("[data-bulk-count]");
    const master = form.querySelector('input[name="select_all"]');
    function sync() {
      const selected = boxes().filter(function (box) { return box.checked; }).length;
      if (count) count.textContent = String(selected);
      if (master) {
        const all = boxes();
        master.checked = all.length > 0 && selected === all.length;
        master.indeterminate = selected > 0 && selected < all.length;
      }
    }
    boxes().forEach(function (box) { box.addEventListener("change", sync); });
    if (master) {
      master.addEventListener("change", function () {
        boxes().forEach(function (box) { box.checked = master.checked; });
        sync();
      });
    }
    sync();
  });

  // Native checkbox bulk forms (import batches, batch pages, project pages).
  // These templates use data-check-* instead of the filter-driven selection,
  // so the submit buttons need enabling as soon as a row is checked.
  document.querySelectorAll("form").forEach(function (form) {
    const items = Array.from(form.querySelectorAll("[data-check-item]"));
    const submitButtons = Array.from(form.querySelectorAll("[data-check-submit]"));
    if (!items.length && !submitButtons.length) return;
    const count = form.querySelector("[data-check-count]");
    const master = form.querySelector("[data-check-all]");
    function sync() {
      const checked = items.filter(function (box) { return box.checked; }).length;
      if (count) count.textContent = String(checked);
      submitButtons.forEach(function (button) { button.disabled = checked === 0; });
      if (master) {
        master.checked = items.length > 0 && checked === items.length;
        master.indeterminate = checked > 0 && checked < items.length;
      }
    }
    items.forEach(function (box) { box.addEventListener("change", sync); });
    if (master) {
      master.addEventListener("change", function () {
        items.forEach(function (box) { box.checked = master.checked; });
        sync();
      });
    }
    sync();
  });

  // Pagination / navigation links keep the loading state visible.
  document.querySelectorAll("[data-run-kind][data-run-id]").forEach(function (root) {
    root.setAttribute("data-loading-ready", "1");
  });

  // Run progress polling.
  const progressRoot = document.querySelector("[data-run-kind][data-run-id]");
  if (progressRoot) {
    const kind = progressRoot.getAttribute("data-run-kind");
    const runId = progressRoot.getAttribute("data-run-id");
    const startedActive = progressRoot.getAttribute("data-run-active") !== "0";
    // Only reload a page once we have actually seen the run in progress. A
    // completed run rendered directly by the server must not reload forever.
    let everActive = startedActive;
    let reloaded = false;
    let failures = 0;

    function titleCase(value) {
      return String(value || "")
        .replace(/_/g, " ")
        .replace(/\b[a-z]/g, function (ch) { return ch.toUpperCase(); });
    }

    function parseUtc(value) {
      if (!value) return null;
      const text = String(value).trim();
      if (!text) return null;
      // SQLite returns naive timestamps; treat them as UTC, not local time.
      const normalized = /[zZ]|[+-]\d{2}:?\d{2}$/.test(text) ? text : text + "Z";
      const date = new Date(normalized);
      return isNaN(date.getTime()) ? null : date;
    }

    function formatDuration(totalSeconds) {
      const seconds = Math.max(0, Math.floor(totalSeconds));
      const hours = Math.floor(seconds / 3600);
      const minutes = Math.floor((seconds % 3600) / 60);
      const secs = seconds % 60;
      if (hours) return hours + "h " + String(minutes).padStart(2, "0") + "m";
      if (minutes) return minutes + "m " + String(secs).padStart(2, "0") + "s";
      return secs + "s";
    }

    function tickDuration() {
      const el = document.querySelector("[data-run-duration]");
      if (!el) return;
      const started = parseUtc(el.getAttribute("data-started"));
      if (!started) return;
      const ended = parseUtc(el.getAttribute("data-ended"));
      el.textContent = formatDuration(((ended || new Date()) - started) / 1000);
    }

    function update(payload) {
      const status = payload.status || "pending";
      const active = status === "pending" || status === "running";
      const finalising = payload.phase === "finalising";
      const progress = finalising ? 100 : (payload.progress || 0);
      progressRoot.setAttribute("data-run-active", active ? "1" : "0");
      if (active) everActive = true;

      const bar = document.querySelector("[data-progress-bar]");
      if (bar) {
        bar.style.width = progress + "%";
        bar.setAttribute("aria-valuenow", progress);
      }
      const text = document.querySelector("[data-progress-text]");
      if (text) {
        text.textContent = (payload.checked || 0) + " / " + (payload.total || 0);
      }
      const statusEl = document.querySelector("[data-run-status]");
      if (statusEl) {
        statusEl.textContent = finalising ? "Finalising checks" : titleCase(status);
        statusEl.className = "badge status-" + status;
      }
      const duration = document.querySelector("[data-run-duration]");
      if (duration) {
        if (!active) {
          const ended = parseUtc(duration.getAttribute("data-ended")) || new Date();
          duration.setAttribute("data-ended", ended.toISOString());
        }
        tickDuration();
      }
      if (!active) {
        const cancel = document.querySelector("[data-cancel-run]");
        if (cancel) cancel.remove();
        if (everActive && !reloaded) {
          reloaded = true;
          setTimeout(function () {
            saveScrollPosition();
            window.location.reload();
          }, 1200);
        }
      }
    }

    function poll() {
      fetch("/api/runs/" + encodeURIComponent(kind) + "/" + encodeURIComponent(runId), {
        headers: { "Accept": "application/json" },
        credentials: "same-origin"
      })
        .then(function (response) {
          if (!response.ok) throw new Error("poll failed");
          return response.json();
        })
        .then(function (payload) {
          failures = 0;
          update(payload);
          if (payload.status === "pending" || payload.status === "running") {
            setTimeout(poll, 2500);
          }
        })
        .catch(function () {
          failures += 1;
          if (failures < 5) setTimeout(poll, 4000);
        });
    }

    const cancel = document.querySelector("[data-cancel-run]");
    if (cancel) {
      cancel.addEventListener("click", function (event) {
        event.preventDefault();
        if (!window.confirm("Request cancellation of this run?")) return;
        fetch("/api/runs/" + encodeURIComponent(kind) + "/" + encodeURIComponent(runId) + "/cancel", {
          method: "POST",
          headers: { "X-CSRF-Token": csrfToken(), "Accept": "application/json" },
          credentials: "same-origin"
        }).then(function () {
          cancel.textContent = "Cancellation requested";
          cancel.disabled = true;
        });
      });
    }

    // Live duration ticker. Only poll for active runs; a completed run keeps
    // its final server-rendered duration.
    if (startedActive) {
      tickDuration();
      window.setInterval(tickDuration, 1000);
      setTimeout(poll, 1500);
    } else {
      tickDuration();
    }
  }

  // Chart rendering from embedded JSON.
  function parseJSON(id) {
    const node = document.getElementById(id);
    if (!node) return null;
    try { return JSON.parse(node.textContent); } catch (e) { return null; }
  }

  if (window.Chart) {
    const palette = ["#0f766e", "#14b8a6", "#f59e0b", "#ef4444", "#6366f1", "#64748b", "#84cc16", "#06b6d4", "#a855f7", "#f97316"];

    const distribution = parseJSON("chart-status-data");
    const distributionCanvas = document.getElementById("chart-status");
    if (distribution && distributionCanvas) {
      new Chart(distributionCanvas, {
        type: "doughnut",
        data: {
          labels: distribution.map(function (d) { return d.status; }),
          datasets: [{
            data: distribution.map(function (d) { return d.count; }),
            backgroundColor: distribution.map(function (d, i) { return palette[i % palette.length]; }),
            borderWidth: 0
          }]
        },
        options: {
          maintainAspectRatio: false,
          cutout: "62%",
          plugins: {
            legend: { position: "bottom", labels: { boxWidth: 10, font: { size: 10 } } }
          }
        }
      });
    }

    const httpData = parseJSON("chart-http-data");
    const httpCanvas = document.getElementById("chart-http");
    if (httpData && httpCanvas) {
      new Chart(httpCanvas, {
        type: "bar",
        data: {
          labels: Object.keys(httpData),
          datasets: [{
            label: "URLs",
            data: Object.values(httpData),
            backgroundColor: "#0f766e",
            borderRadius: 5
          }]
        },
        options: {
          maintainAspectRatio: false,
          plugins: { legend: { display: false } },
          scales: {
            y: { beginAtZero: true, ticks: { precision: 0, font: { size: 10 } }, grid: { color: "#eef2f5" } },
            x: { ticks: { font: { size: 10 } }, grid: { display: false } }
          }
        }
      });
    }

    const trendData = parseJSON("chart-trend-data");
    const trendCanvas = document.getElementById("chart-trend");
    if (trendData && trendCanvas) {
      new Chart(trendCanvas, {
        type: "line",
        data: {
          labels: trendData.labels,
          datasets: [
            {
              label: "Verified",
              data: trendData.verified,
              borderColor: "#0f766e",
              backgroundColor: "rgba(15,118,110,.12)",
              fill: true,
              tension: .3
            },
            {
              label: "Missing",
              data: trendData.missing,
              borderColor: "#ef4444",
              backgroundColor: "rgba(239,68,68,.08)",
              fill: true,
              tension: .3
            }
          ]
        },
        options: {
          maintainAspectRatio: false,
          plugins: { legend: { labels: { boxWidth: 10, font: { size: 10 } } } },
          scales: {
            y: { beginAtZero: true, ticks: { precision: 0, font: { size: 10 } }, grid: { color: "#eef2f5" } },
            x: { ticks: { font: { size: 10 } }, grid: { display: false } }
          }
        }
      });
    }
  }
})();


// ---- Submission detail: "Rows that could not be used" search + pagination ----
(function () {
  const table = document.getElementById("error-table");
  if (!table) return;
  const tbody = table.querySelector("tbody");
  if (!tbody) return;
  const allRows = Array.from(tbody.querySelectorAll("tr[data-error-row]"));
  const search = document.getElementById("error-search");
  const filterBtn = document.getElementById("error-filter-btn");
  const clearBtn = document.getElementById("error-clear-btn");
  const prevBtn = document.getElementById("error-prev");
  const nextBtn = document.getElementById("error-next");
  const countEl = document.getElementById("error-count");
  const pageSize = 50;
  let page = 1;
  let filtered = allRows.slice();

  function applyFilter() {
    const term = search ? (search.value || "").trim().toLowerCase() : "";
    filtered = term
      ? allRows.filter(function (row) {
          return (row.getAttribute("data-search") || "").indexOf(term) !== -1;
        })
      : allRows.slice();
    page = 1;
    render();
  }

  function render() {
    const total = filtered.length;
    const pages = Math.max(1, Math.ceil(total / pageSize));
    if (page > pages) page = pages;
    const start = (page - 1) * pageSize;
    const end = start + pageSize;
    allRows.forEach(function (row) { row.style.display = "none"; });
    filtered.slice(start, end).forEach(function (row) { row.style.display = ""; });
    if (countEl) {
      countEl.textContent =
        total === 0
          ? "No matching rows"
          : "Showing " + (start + 1) + "\u2013" + Math.min(end, total) + " of " + total;
    }
    if (prevBtn) prevBtn.disabled = page <= 1;
    if (nextBtn) nextBtn.disabled = page >= pages;
  }

  if (filterBtn) filterBtn.addEventListener("click", applyFilter);
  if (search) {
    search.addEventListener("keydown", function (event) {
      if (event.key === "Enter") { event.preventDefault(); applyFilter(); }
    });
  }
  if (clearBtn) {
    clearBtn.addEventListener("click", function () {
      if (search) search.value = "";
      applyFilter();
    });
  }
  if (prevBtn) prevBtn.addEventListener("click", function () { if (page > 1) { page -= 1; render(); } });
  if (nextBtn) {
    nextBtn.addEventListener("click", function () {
      const pages = Math.max(1, Math.ceil(filtered.length / pageSize));
      if (page < pages) { page += 1; render(); }
    });
  }
  render();
})();

(function () {
  "use strict";
  document.querySelectorAll("[data-back-btn]").forEach(function (btn) {
    btn.addEventListener("click", function () {
      if (window.history.length > 1) window.history.back();
      else window.location.href = "/dashboard";
    });
  });

  var layout = document.querySelector(".layout");
  var button = document.querySelector("[data-sidebar-toggle]");
  if (!layout || !button) return;
  var key = "blc-sidebar-collapsed";
  try {
    if (window.localStorage && localStorage.getItem(key) === "1") {
      layout.classList.add("sidebar-collapsed");
    }
  } catch (error) { /* storage disabled */ }
  button.addEventListener("click", function () {
    layout.classList.toggle("sidebar-collapsed");
    try {
      if (window.localStorage) {
        localStorage.setItem(key, layout.classList.contains("sidebar-collapsed") ? "1" : "0");
      }
    } catch (error) { /* storage disabled */ }
  });
})();

(function () {
  "use strict";
  var sidebar = document.querySelector(".sidebar");
  if (sidebar) {
    var key = "blc-sidebar-scroll";
    try {
      var saved = window.sessionStorage.getItem(key);
      if (saved !== null) sidebar.scrollTop = parseInt(saved, 10) || 0;
    } catch (e) { /* storage disabled */ }
    var saveTimer = 0;
    function saveScroll() {
      try { window.sessionStorage.setItem(key, String(sidebar.scrollTop)); } catch (e) { /* storage disabled */ }
    }
    sidebar.addEventListener("scroll", function () {
      clearTimeout(saveTimer);
      saveTimer = setTimeout(saveScroll, 120);
    }, { passive: true });
    window.addEventListener("beforeunload", saveScroll);
    sidebar.querySelectorAll("a.nav-link").forEach(function (a) {
      a.addEventListener("click", saveScroll);
    });
  }
})();

(function () {
  "use strict";
  document.querySelectorAll("[data-nav-toggle]").forEach(function (button) {
    var targetId = button.getAttribute("aria-controls");
    var group = targetId ? document.getElementById(targetId) : null;
    if (!group) return;
    var key = "blc-nav-" + targetId;
    try {
      var saved = window.localStorage ? localStorage.getItem(key) : null;
      if (saved === "0") {
        button.setAttribute("aria-expanded", "false");
        group.hidden = true;
      } else if (saved === "1") {
        button.setAttribute("aria-expanded", "true");
        group.hidden = false;
      }
    } catch (error) { /* storage disabled */ }
    button.addEventListener("click", function () {
      var expanded = button.getAttribute("aria-expanded") !== "false";
      var next = !expanded;
      button.setAttribute("aria-expanded", next ? "true" : "false");
      group.hidden = !next;
      try {
        if (window.localStorage) localStorage.setItem(key, next ? "1" : "0");
      } catch (error) { /* storage disabled */ }
    });
  });
})();


// Global back button: go to logical parent page, not browser history
(function () {
  function backTarget(path) {
    // SEO report drill-downs
    var m;
    m = path.match(/^\/seo-reports\/projects\/(\d+)\/rankings\/history\/?$/);
    if (m) return '/seo-reports/projects/' + m[1] + '/rankings';
    m = path.match(/^\/seo-reports\/projects\/(\d+)\/rankings\/?$/);
    if (m) return '/seo-reports';
    m = path.match(/^\/seo-reports\/projects\/(\d+)\/pages\/?$/);
    if (m) return '/seo-reports';
    m = path.match(/^\/seo-reports\/projects\/(\d+)\/not-ranking\/?$/);
    if (m) return '/seo-reports';
    m = path.match(/^\/seo-reports\/projects\/(\d+)\/.*$/);
    if (m) return '/seo-reports';
    if (/^\/seo-reports\/team-members\/[^/]+\/leaves\/?$/ .test(path)) return '/seo-reports/team-members';
    if (/^\/seo-reports\/team-members\/leaves\/?$/ .test(path)) return '/seo-reports/team-members';
    if (/^\/seo-reports\/dabl\/[^/]+\/?$/ .test(path)) return '/seo-reports/dabl';
    if (/^\/seo-reports\/weekly-reports\/.+/.test(path)) return '/seo-reports/weekly-reports';
    if (/^\/seo-reports\/weekly-reports\/?$/ .test(path)) return '/seo-reports/overview';
    if (/^\/seo-reports\/.+/.test(path)) return '/seo-reports';
    // Backlinks/admin drill-downs
    if (/^\/projects\/[^/]+/.test(path)) return '/projects';
    if (/^\/submissions\/[^/]+/.test(path)) return '/submissions';
    if (/^\/rechecks\/[^/]+/.test(path)) return '/rechecks';
    if (/^\/schedules\/[^/]+/.test(path)) return '/schedules';
    if (/^\/backlink-checker\/[^/]+/.test(path)) return '/backlink-checker';
    if (/^\/http-checker\/[^/]+/.test(path)) return '/http-checker';
    if (/^\/imports\/[^/]+/.test(path)) return '/imports';
    if (/^\/coverage\/[^/]+/.test(path)) return '/coverage';
    if (/^\/history\/[^/]+/.test(path)) return '/history';
    if (/^\/reports\/[^/]+/.test(path)) return '/reports';
    if (/^\/payouts\/[^/]+/.test(path)) return '/payouts';
    if (/^\/users\/[^/]+/.test(path)) return '/users';
    if (/^\/settings\/.+/.test(path)) return '/settings';
    if (/^\/trash\/.+/.test(path)) return '/trash';
    if (/^\/help\/.+/.test(path)) return '/help';
    if (/^\/crawler\/runs\/[^/]+/.test(path)) return '/crawler';
    if (/^\/crawler\/.+/.test(path)) return '/crawler';
    // Fallback
    if (path.startsWith('/seo-reports')) return '/seo-reports/overview';
    return '/dashboard';
  }
  document.addEventListener('click', function (e) {
    var btn = e.target.closest('[data-back-btn]');
    if (!btn) return;
    e.preventDefault();
    var explicit = btn.getAttribute('data-back-href');
    var target = explicit || backTarget(window.location.pathname);
    window.location.href = target;
  });
})();


// Client audit report file inputs: clear + show selected names
(function () {
  function updateNames(input) {
    var wrap = input.closest('.d-flex');
    var namesEl = wrap ? wrap.nextElementSibling : null;
    if (!namesEl || !namesEl.classList.contains('js-file-names')) {
      // fallback: search within parent
      var parent = input.parentElement;
      if (parent) namesEl = parent.parentElement ? parent.parentElement.querySelector('.js-file-names') : null;
    }
    if (!namesEl) return;
    var files = input.files ? Array.prototype.slice.call(input.files) : [];
    namesEl.textContent = files.length ? files.map(function(f){ return f.name; }).join(', ') : '';
  }
  document.querySelectorAll('.js-clear-file').forEach(function (btn) {
    btn.addEventListener('click', function () {
      var wrap = btn.closest('.d-flex');
      var input = wrap ? wrap.querySelector('input[type="file"]') : null;
      if (!input) return;
      input.value = '';
      updateNames(input);
    });
  });
  document.querySelectorAll('.js-file-input').forEach(function (input) {
    input.addEventListener('change', function () { updateNames(input); });
  });
})();
