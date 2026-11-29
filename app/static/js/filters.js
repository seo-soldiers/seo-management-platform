/* Universal, URL-safe list filtering.
 *
 * Every list screen opts in with:
 *   <form data-filter-form> ... </form>
 *   <!-- filter:fragment:start -->
 *   <div data-filter-results> ... table, count, pagination, bulk form ... </div>
 *   <!-- filter:fragment:end -->
 *
 * The server returns only the marked block when X-Filter-Fragment is set. If
 * JavaScript is unavailable the same form performs a normal GET, so the app
 * still works without this file.
 */
(function () {
  "use strict";

  const FILTER_FORM = "[data-filter-form]";
  const RESULTS = "[data-filter-results]";
  const BULK_FORM = "[data-bulk-form]";
  const STORAGE_PREFIX = "blc-filter-state:";
  const BULK_PREFIX = "blc-bulk-state:";
  const SUGGEST_ENDPOINT = "/search/suggestions";

  let activeRequest = null;
  let selection = new Set();

  function storageGet(key) {
    try {
      const raw = window.sessionStorage.getItem(key);
      return raw ? JSON.parse(raw) : null;
    } catch (error) {
      return null;
    }
  }

  function storageSet(key, value) {
    try {
      if (!value || (typeof value === "object" && !Array.isArray(value) && !Object.keys(value).length)) {
        window.sessionStorage.removeItem(key);
      } else {
        window.sessionStorage.setItem(key, JSON.stringify(value));
      }
    } catch (error) {
      /* Storage can be disabled; filtering still works for this page view. */
    }
  }

  function filterKey() {
    return STORAGE_PREFIX + window.location.pathname;
  }

  function bulkKey() {
    return BULK_PREFIX + window.location.pathname;
  }

  function isTypingTarget(target) {
    if (!target) return false;
    const tag = (target.tagName || "").toLowerCase();
    return tag === "input" || tag === "textarea" || tag === "select" || target.isContentEditable;
  }

  function fieldLabel(field) {
    if (field.id) {
      let escaped = field.id;
      try {
        escaped = window.CSS && window.CSS.escape ? window.CSS.escape(field.id) : field.id.replace(/"/g, '\\"');
      } catch (error) {
        escaped = field.id;
      }
      const label = document.querySelector('label[for="' + escaped + '"]');
      if (label) return label.textContent.replace(/\s+/g, " ").trim();
    }
    const wrapper = field.closest("div");
    const label = wrapper ? wrapper.querySelector("label") : null;
    if (label) return label.textContent.replace(/\s+/g, " ").trim();
    return (field.name || "Filter").replace(/[_-]+/g, " ").replace(/\b\w/g, function (char) {
      return char.toUpperCase();
    });
  }

  function selectedText(select) {
    const option = select.options[select.selectedIndex];
    return option ? option.textContent.trim() : select.value;
  }

  function syncDateFields(form) {
    const preset = form.querySelector("[data-date-preset]");
    if (!preset) return;
    form.querySelectorAll("[data-custom-date]").forEach(function (field) {
      const show = preset.value === "custom";
      field.hidden = !show;
      field.classList.toggle("d-none", !show);
    });
  }

  function formValues(form) {
    const params = new URLSearchParams();
    Array.from(form.elements).forEach(function (field) {
      if (!field.name || field.disabled) return;
      const tag = (field.tagName || "").toLowerCase();
      if (["submit", "button", "file", "reset", "image"].includes((field.type || "").toLowerCase())) return;
      if (tag === "select") {
        Array.from(field.selectedOptions || []).forEach(function (option) {
          if (option.value !== "") params.append(field.name, option.value);
        });
        return;
      }
      if ((field.type || "").toLowerCase() === "checkbox" || (field.type || "").toLowerCase() === "radio") {
        if (field.checked) params.append(field.name, field.value || "1");
        return;
      }
      const value = (field.value || "").trim();
      if (value) params.append(field.name, value);
    });
    return params;
  }

  function formState(form) {
    const state = {};
    const params = formValues(form);
    params.forEach(function (value, key) {
      if (Object.prototype.hasOwnProperty.call(state, key)) {
        state[key] = [].concat(state[key], value);
      } else {
        state[key] = value;
      }
    });
    return state;
  }

  function restoreForm(form, state) {
    if (!state || typeof state !== "object") return;
    Array.from(form.elements).forEach(function (field) {
      if (!field.name) return;
      const value = state[field.name];
      if (value === undefined || value === null) {
        if (field.type === "checkbox" || field.type === "radio") {
          field.checked = false;
        } else if (field.tagName === "SELECT") {
          field.selectedIndex = 0;
        } else {
          field.value = "";
        }
        return;
      }
      const values = Array.isArray(value) ? value.map(String) : [String(value)];
      if (field.type === "checkbox" || field.type === "radio") {
        field.checked = values.includes(String(field.value || "1"));
      } else if (field.tagName === "SELECT") {
        Array.from(field.options).forEach(function (option) {
          option.selected = values.includes(option.value);
        });
      } else if (field.type !== "hidden") {
        field.value = values[0];
      }
    });
    syncDateFields(form);
  }

  function renderChips(form) {
    const anchor = form.closest(".filter-bar") || form;
    if (!anchor || !anchor.parentElement) return;
    let chips = anchor.nextElementSibling;
    if (!chips || !chips.hasAttribute("data-filter-chips")) {
      chips = document.createElement("div");
      chips.className = "filter-chips";
      chips.setAttribute("data-filter-chips", "");
      chips.setAttribute("aria-live", "polite");
      anchor.insertAdjacentElement("afterend", chips);
    }
    chips.innerHTML = "";
    let count = 0;

    Array.from(form.elements).forEach(function (field) {
      if (!field.name || field.type === "hidden" || field.type === "submit" || field.type === "button") return;
      if (field.name === "csrf_token" || field.name === "page" || field.name === "per_page") return;
      const tag = (field.tagName || "").toLowerCase();
      const type = (field.type || "").toLowerCase();
      let label = "";
      if (type === "checkbox" || type === "radio") {
        if (!field.checked) return;
        label = fieldLabel(field);
      } else if (tag === "select") {
        if (!field.value || field.value === "all") return;
        label = fieldLabel(field) + ": " + selectedText(field);
      } else {
        const value = (field.value || "").trim();
        if (!value) return;
        label = fieldLabel(field) + ": " + value;
      }
      if (!label) return;
      count += 1;
      const chip = document.createElement("span");
      chip.className = "filter-chip";
      chip.appendChild(document.createTextNode(label));
      const remove = document.createElement("button");
      remove.type = "button";
      remove.setAttribute("data-filter-name", field.name);
      remove.setAttribute("aria-label", "Remove " + label + " filter");
      remove.textContent = "×";
      chip.appendChild(remove);
      chips.appendChild(chip);
    });

    if (count > 0) {
      const summary = document.createElement("span");
      summary.className = "filter-summary";
      summary.textContent = count + " active";
      chips.appendChild(summary);
      const clear = document.createElement("button");
      clear.type = "button";
      clear.className = "filter-clear";
      clear.setAttribute("data-filter-clear-all", "");
      clear.textContent = "Clear all";
      chips.appendChild(clear);
    }
  }

  // "Cleared" means back to the empty/all option. The templates render the
  // current filter values into the HTML (value="{{ q }}", selected on the
  // active option), so field.defaultValue / defaultChecked / defaultSelected
  // describe the filter that arrived in the URL, not the cleared state.
  // Restoring the defaults therefore re-applies the very filter the user
  // just tried to clear (repro: land on /coverage?q=..., click Clear all,
  // and the search re-applies). Only fall back to leaving the choice alone
  // for selects that have no empty/all option at all (e.g. "Window").
  function clearedSelectIndex(field) {
    for (let index = 0; index < field.options.length; index += 1) {
      const value = field.options[index].value;
      if (value === "" || value === "all") return index;
    }
    return -1;
  }

  function clearOneField(field) {
    const type = (field.type || "").toLowerCase();
    if (type === "checkbox" || type === "radio") {
      field.checked = false;
    } else if (field.tagName === "SELECT") {
      const index = clearedSelectIndex(field);
      if (index >= 0) field.selectedIndex = index;
    } else if (type !== "hidden") {
      field.value = "";
    }
  }

  function clearField(form, name) {
    Array.from(form.elements).forEach(function (field) {
      if (field.name !== name) return;
      clearOneField(field);
    });
    syncDateFields(form);
  }

  function resetForm(form) {
    Array.from(form.elements).forEach(function (field) {
      if (!field.name || field.type === "hidden" || field.name === "csrf_token") return;
      // Page size is view state, not a filter, and is never shown as a chip.
      if (field.name === "per_page" || field.name === "page") return;
      clearOneField(field);
    });
    syncDateFields(form);
  }

  function setLoading(loading) {
    const results = document.querySelector(RESULTS);
    if (!results) return;
    results.classList.toggle("is-filtering", Boolean(loading));
    results.setAttribute("aria-busy", loading ? "true" : "false");
  }

  function buildUrl(form, page, pageParam) {
    const url = new URL(form.getAttribute("action") || window.location.pathname, window.location.origin);
    const params = formValues(form);
    const current = new URL(window.location.href);
    const pageName = pageParam || "page";
    // The sidebar project scope is session-backed, but keeping it in the URL
    // makes a copied view link reopen the same scope.
    if (!params.has("project_id") && current.searchParams.has("project_id")) {
      params.set("project_id", current.searchParams.get("project_id"));
    }
    if (!params.has("per_page") && current.searchParams.has("per_page")) {
      params.set("per_page", current.searchParams.get("per_page"));
    }
    // A screen can render two paginated tables. Paging the secondary table must
    // keep the primary table's page, and vice versa.
    if (pageName !== "page" && !params.has("page") && current.searchParams.has("page")) {
      params.set("page", current.searchParams.get("page"));
    }
    if (pageName !== "link_page" && !params.has("link_page") && current.searchParams.has("link_page")) {
      params.set("link_page", current.searchParams.get("link_page"));
    }
    if (page) params.set(pageName, String(page));
    url.search = params.toString();
    return url;
  }

  function syncUrl(url) {
    if (!window.history || !window.history.replaceState) return;
    const next = url.pathname + url.search + url.hash;
    if (next !== window.location.pathname + window.location.search + window.location.hash) {
      window.history.replaceState(null, "", next);
    }
  }

  function applyFilters(form, options) {
    const opts = options || {};
    if (!form) return;
    syncDateFields(form);
    const state = formState(form);
    storageSet(filterKey(), state);
    renderChips(form);

    const url = buildUrl(form, opts.page || 1, opts.pageParam);
    if (activeRequest) activeRequest.abort();
    const controller = new AbortController();
    activeRequest = controller;
    setLoading(true);

    // Preserve focus/cursor in filter form across result swap
    var activeEl = document.activeElement;
    var focusInfo = null;
    if (activeEl && form.contains(activeEl) && (activeEl.name || activeEl.id)) {
      focusInfo = { name: activeEl.name || null, id: activeEl.id || null, start: activeEl.selectionStart, end: activeEl.selectionEnd };
    }

    fetch(url.toString(), {
      method: "GET",
      credentials: "same-origin",
      signal: controller.signal,
      headers: {
        "Accept": "text/html",
        "X-Filter-Fragment": "1",
        "X-Requested-With": "fetch"
      }
    })
      .then(function (response) {
        if (!response.ok) throw new Error("Filter request failed (" + response.status + ")");
        return response.text();
      })
      .then(function (html) {
        const parsed = new DOMParser().parseFromString(html, "text/html");
        const next = parsed.querySelector(RESULTS);
        const current = document.querySelector(RESULTS);
        if (!next || !current) throw new Error("Filter response was incomplete");
        if (opts.mode === "filter") selection = new Set();
        const imported = document.importNode(next, true);
        current.replaceWith(imported);
        syncUrl(url);
        initBulkForm();
        document.dispatchEvent(new CustomEvent("filter:updated", { detail: { results: imported } }));
        // Restore focus/cursor so user can continue typing
        if (focusInfo) {
          var restore = (focusInfo.id && document.getElementById(focusInfo.id)) ||
                        (focusInfo.name && form.querySelector('[name="' + CSS.escape(focusInfo.name) + '"]'));
          if (restore && restore.focus) {
            restore.focus({ preventScroll: true });
            if (typeof focusInfo.start === 'number' && restore.setSelectionRange) {
              try { restore.setSelectionRange(focusInfo.start, focusInfo.end); } catch (e) {}
            }
          }
        }
        setLoading(false);
        // Refresh shared checkbox groups (select-all / counts / submit state)
        // that live inside the replaced result fragment.
        if (window.syncCheckGroups) window.syncCheckGroups();
        if (opts.focusResults) {
          const heading = document.querySelector(RESULTS + " .card") || document.querySelector(RESULTS);
          if (heading && heading.scrollIntoView) {
            heading.scrollIntoView({ block: "start", behavior: "smooth" });
          }
        }
      })
      .catch(function (error) {
        if (error && error.name === "AbortError") return;
        setLoading(false);
        window.alert(error.message || "Could not update the list. Please try again.");
      });
  }

  function debounceApply(form, delay) {
    if (form._filterTimer) window.clearTimeout(form._filterTimer);
    form._filterTimer = window.setTimeout(function () {
      applyFilters(form, { mode: "filter" });
    }, delay == null ? 380 : delay);
  }

  /* --------------------------------------------------------- autocomplete */
  function suggestionForm(field) {
    return field.closest(FILTER_FORM);
  }

  function suggestionScope(form) {
    const action = form.getAttribute("action");
    const path = (action || window.location.pathname).split("?")[0];
    return path || "/";
  }

  function suggestionFieldEnabled(field) {
    if (!field || !field.name) return false;
    if (field.dataset && field.dataset.suggest === "0") return false;
    const form = suggestionForm(field);
    if (!form) return false;
    const type = (field.type || "").toLowerCase();
    if (!["text", "search", "number", "email"].includes(type)) return false;
    return true;
  }

  function closeSuggest() {
    const menu = document.querySelector(".suggest-menu");
    if (!menu) return;
    menu.classList.remove("open");
    menu.innerHTML = "";
    const field = menu._suggestField || null;
    if (field && field.closest) {
      const wrapper = field.closest(".suggestion-wrap");
      if (wrapper) wrapper.classList.remove("open");
    }
    menu._suggestField = null;
    menu._suggestIndex = -1;
    suggestIndex = -1;
  }

  function ensureWrapper(field) {
    let wrapper = field.closest ? field.closest(".suggestion-wrap") : null;
    if (wrapper) return wrapper;
    wrapper = document.createElement("div");
    wrapper.className = "suggestion-wrap";
    if (field.parentElement) field.parentElement.insertBefore(wrapper, field);
    wrapper.appendChild(field);
    return wrapper;
  }

  function openSuggest(field, items) {
    const wrapper = ensureWrapper(field);
    const target = wrapper;
    if (!target) return;
    let menu = target.querySelector(".suggest-menu");
    if (!menu) {
      menu = document.createElement("div");
      menu.className = "suggest-menu";
      menu.setAttribute("role", "listbox");
      menu.setAttribute("aria-live", "polite");
      target.appendChild(menu);
      menu.setAttribute("data-field", field.id || field.name);
    }
    menu._suggestField = field;
    menu.classList.add("open");
    if (wrapper) wrapper.classList.add("open");
    menu.innerHTML = "";
    const visible = items || [];
    visible.forEach(function (item, index) {
      const row = document.createElement("div");
      row.className = "suggest-item";
      row.setAttribute("data-index", String(index));
      row.setAttribute("role", "option");
      row.setAttribute("aria-selected", "false");
      row.textContent = item.value;
      row.addEventListener("mouseenter", function () { setSuggestIndex(index); });
      row.addEventListener("click", function () {
        const value = item.value;
        const active = document.querySelector(FILTER_FORM + ' input[name="' + field.name + '"]');
        const source = field;
        const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set;
        setter.call(source, value);
        source.dispatchEvent(new Event("input", { bubbles: true }));
        applyFilters(suggestionForm(source), { mode: "filter" });
        closeSuggest();
      });
      menu.appendChild(row);
    });
    setSuggestIndex(visible.length ? 0 : -1);
  }

  let suggestIndex = -1;

  function setSuggestIndex(index) {
    const menu = document.querySelector(".suggest-menu");
    if (!menu) return;
    suggestIndex = index;
    Array.from(menu.children).forEach(function (row, position) {
      const selected = position === index;
      row.classList.toggle("active", selected);
      row.setAttribute("aria-selected", selected ? "true" : "false");
    });
  }

  function fetchSuggestions(field, term) {
    const form = suggestionForm(field);
    if (!form || !term) { closeSuggest(); return Promise.resolve([]); }
    const url = new URL(SUGGEST_ENDPOINT, window.location.origin);
    url.searchParams.set("scope", suggestionScope(form));
    url.searchParams.set("field", field.name);
    url.searchParams.set("q", term);
    return fetch(url.toString(), {
      method: "GET",
      credentials: "same-origin",
      headers: { "Accept": "application/json", "X-Requested-With": "fetch" }
    })
      .then(function (response) { return response.ok ? response.json() : { items: [] }; })
      .then(function (payload) {
        const items = (payload && payload.items) || [];
        openSuggest(field, items);
        return items;
      })
      .catch(function () { closeSuggest(); return []; });
  }

  function scheduleSuggestions(field) {
    if (window.suggestTimer) window.clearTimeout(window.suggestTimer);
    window.suggestTimer = window.setTimeout(function () {
      const term = (field.value || "").trim();
      if (term.length < 1) { closeSuggest(); return; }
      fetchSuggestions(field, term);
    }, 180);
  }

  function handleSuggestKeydown(event) {
    const field = event.target;
    if (!field || !field.matches) return;
    const inForm = field.closest(FILTER_FORM);
    const type = (field.type || "").toLowerCase();
    if (!inForm || !suggestionFieldEnabled(field)) return;
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      event.preventDefault();
      const menu = document.querySelector(".suggest-menu");
      if (!menu) return;
      const count = menu.children.length;
      if (!count) return;
      const next = event.key === "ArrowDown" ? ((suggestIndex + 1) % count) : ((suggestIndex - 1 + count) % count);
      setSuggestIndex(next);
      const row = menu.children[next];
      if (row && row.scrollIntoView) row.scrollIntoView({ block: "nearest" });
      return;
    }
    if (event.key === "Enter") {
      const menu = document.querySelector(".suggest-menu");
      if (menu && menu.classList.contains("open") && menu.children.length) {
        event.preventDefault();
        const item = menu.children[suggestIndex];
        const value = item ? item.getAttribute("data-value") || item.textContent : null;
        closeSuggest();
        if (value) {
          const source = field;
          const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, "value").set;
          setter.call(source, value);
          source.dispatchEvent(new Event("input", { bubbles: true }));
          applyFilters(suggestionForm(source), { mode: "filter" });
        }
        return;
      }
      // Enter without a highlighted suggestion still applies the typed filter
      // instead of reloading the page (or doing nothing in multi-field forms).
      const form = suggestionForm(field);
      if (form) {
        event.preventDefault();
        closeSuggest();
        if (form._filterTimer) window.clearTimeout(form._filterTimer);
        applyFilters(form, { mode: "filter" });
      }
      return;
    }
  }

  function initFilterForm(form) {
    if (!form || form.dataset.filterReady === "1") return;
    form.dataset.filterReady = "1";
    // Filtering is AJAX-only; do not show the full-page "Working…" overlay.
    form.setAttribute("data-no-loading", "");
    renderChips(form);
    syncDateFields(form);

    const initial = storageGet(filterKey());
    if (initial && typeof initial === "object" && Object.keys(initial).length) {
      // Explicit URL query parameters win. Otherwise restore the last URL-safe
      // view for this screen, since filters deliberately never enter the URL.
      const hasQuery = Array.from(new URLSearchParams(window.location.search).keys()).some(function (key) {
        return key !== "project_id" && key !== "page" && key !== "per_page";
      });
      if (!hasQuery) {
        restoreForm(form, initial);
        applyFilters(form, { mode: "filter" });
        return;
      }
    }
    renderChips(form);
  }

  function applyFromControl(field, immediate) {
    const form = field.closest(FILTER_FORM);
    if (!form) return;
    if (field.name === "range") syncDateFields(form);
    if (immediate) {
      if (form._filterTimer) window.clearTimeout(form._filterTimer);
      applyFilters(form, { mode: "filter" });
    } else {
      debounceApply(form);
    }
  }

  function initFilterForms() {
    document.querySelectorAll(FILTER_FORM).forEach(initFilterForm);
  }

  /* ------------------------------------------------------------ bulk values */

  function collectBulkValues(form) {
    const values = {};
    Array.from(form.elements).forEach(function (field) {
      if (!field.name) return;
      if (["csrf_token", "page_ids", "select_all", "select_all_matching"].includes(field.name)) return;
      if ((field.type || "").toLowerCase() === "checkbox" || (field.type || "").toLowerCase() === "radio") {
        if (field.checked) values[field.name] = field.value || "1";
        return;
      }
      if (field.value) values[field.name] = field.value;
    });
    return values;
  }

  function restoreBulkValues(form) {
    const saved = storageGet(bulkKey());
    if (!saved || typeof saved !== "object") return;
    Array.from(form.elements).forEach(function (field) {
      if (!field.name || !Object.prototype.hasOwnProperty.call(saved, field.name)) return;
      const type = (field.type || "").toLowerCase();
      if (type === "checkbox" || type === "radio") {
        field.checked = String(field.value || "1") === String(saved[field.name]);
      } else {
        field.value = saved[field.name];
      }
    });
  }

  function saveBulkValues(form) {
    storageSet(bulkKey(), collectBulkValues(form));
  }

  function currentPageBoxes(form) {
    return Array.from(form.querySelectorAll('input[type="checkbox"][name="page_ids"], input[type="checkbox"][name="target_ids"]')).filter(function (box) {
      return !box.disabled && !box.hasAttribute("data-selection-input");
    });
  }

  function totalMatching(form) {
    const value = parseInt(form.getAttribute("data-total-matching") || "0", 10);
    return Number.isFinite(value) ? value : 0;
  }

  function updateSelectionUi(form) {
    const boxes = currentPageBoxes(form);
    const selectedOnPage = boxes.filter(function (box) { return selection.has(String(box.value)); }).length;
    const count = form.querySelector("[data-bulk-count]");
    const pageCount = form.querySelector("[data-bulk-page-count]");
    const button = form.querySelector("[data-select-all-matching]");
    const master = form.querySelector('input[name="select_all"]');
    if (count) count.textContent = String(selection.size);
    if (pageCount) pageCount.textContent = String(selectedOnPage);
    if (master) {
      master.checked = boxes.length > 0 && selectedOnPage === boxes.length;
      master.indeterminate = selectedOnPage > 0 && selectedOnPage < boxes.length;
    }
    if (button) {
      const total = totalMatching(form);
      if (selection.size > 0 && selection.size >= total && total > 0) {
        button.textContent = "Clear selection (" + selection.size + ")";
        button.setAttribute("data-selection-mode", "clear");
      } else {
        button.textContent = total > 0 ? "Select all " + total + " matching result" + (total === 1 ? "" : "s") : "Select all matching results";
        button.setAttribute("data-selection-mode", "add");
      }
      button.hidden = total === 0;
    }
    boxes.forEach(function (box) {
      box.checked = selection.has(String(box.value));
    });
  }

  function fetchMatchingIds(form) {
    const url = form.getAttribute("data-select-all-url");
    if (!url) return Promise.reject(new Error("Select-all is not available here."));
    const filterForm = document.querySelector(FILTER_FORM);
    const params = filterForm ? formValues(filterForm) : new URLSearchParams();
    const target = new URL(url, window.location.origin);
    target.search = params.toString();
    return fetch(target.toString(), {
      credentials: "same-origin",
      headers: { "Accept": "application/json" }
    }).then(function (response) {
      if (!response.ok) throw new Error("Could not load the matching selection.");
      return response.json();
    }).then(function (payload) {
      if (!Array.isArray(payload.ids)) throw new Error("The selection response was incomplete.");
      return payload.ids.map(String);
    });
  }

  function prepareSelectionForSubmit(form) {
    form.querySelectorAll("input[data-selection-input]").forEach(function (input) {
      input.remove();
    });
    const boxes = currentPageBoxes(form);
    if (!selection.size) {
      boxes.forEach(function (box) { box.disabled = false; });
      return;
    }
    boxes.forEach(function (box) {
      box.checked = selection.has(String(box.value));
      box.disabled = true;
    });
    const inputName = boxes.length ? String(boxes[0].name) : "page_ids";
    selection.forEach(function (id) {
      const input = document.createElement("input");
      input.type = "hidden";
      input.name = inputName;
      input.value = id;
      input.setAttribute("data-selection-input", "1");
      form.appendChild(input);
    });
  }

  function initBulkForm() {
    const form = document.querySelector(BULK_FORM);
    if (!form) return;
    restoreBulkValues(form);
    updateSelectionUi(form);

    if (form.dataset.bulkReady !== "1") {
      form.dataset.bulkReady = "1";
      form.addEventListener("input", function (event) {
        if (event.target.closest("[data-selection-input]")) return;
        saveBulkValues(form);
      });
      form.addEventListener("change", function (event) {
        const field = event.target;
        if ((field.name || "") === "select_all") {
          currentPageBoxes(form).forEach(function (box) {
            if (field.checked) selection.add(String(box.value));
            else selection.delete(String(box.value));
          });
          updateSelectionUi(form);
          return;
        }
        if ((field.name || "") === "page_ids") {
          const id = String(field.value);
          if (field.checked) selection.add(id);
          else selection.delete(id);
          updateSelectionUi(form);
          return;
        }
        saveBulkValues(form);
      });
      form.addEventListener("submit", function () {
        saveBulkValues(form);
        prepareSelectionForSubmit(form);
      });
    }
  }

  document.addEventListener("click", function (event) {
    const remove = event.target.closest("[data-filter-name]");
    if (remove) {
      const form = document.querySelector(FILTER_FORM);
      if (!form) return;
      event.preventDefault();
      clearField(form, remove.getAttribute("data-filter-name"));
      applyFilters(form, { mode: "filter" });
      return;
    }
    const clearAll = event.target.closest("[data-filter-clear-all]");
    if (clearAll) {
      const form = document.querySelector(FILTER_FORM);
      if (!form) return;
      event.preventDefault();
      resetForm(form);
      applyFilters(form, { mode: "filter" });
      return;
    }
    const selectAll = event.target.closest("[data-select-all-matching]");
    if (selectAll) {
      const form = selectAll.closest(BULK_FORM);
      if (!form) return;
      event.preventDefault();
      if (selectAll.getAttribute("data-selection-mode") === "clear") {
        selection = new Set();
        updateSelectionUi(form);
        return;
      }
      selectAll.disabled = true;
      selectAll.textContent = "Selecting…";
      fetchMatchingIds(form)
        .then(function (ids) {
          selection = new Set(ids);
          updateSelectionUi(form);
        })
        .catch(function (error) {
          window.alert(error.message || "Could not select all matching results.");
          updateSelectionUi(form);
        })
        .finally(function () {
          selectAll.disabled = false;
        });
      return;
    }
    const pageLink = event.target.closest(RESULTS + " .pagination a[data-filter-page]");
    if (pageLink) {
      const form = document.querySelector(FILTER_FORM);
      const page = parseInt(pageLink.getAttribute("data-filter-page") || "0", 10);
      const pageParam = pageLink.getAttribute("data-filter-param") || "page";
      if (!form || !page) return;
      event.preventDefault();
      applyFilters(form, {
        page: page,
        pageParam: pageParam,
        mode: "pagination",
        focusResults: pageParam === "page"
      });
    }
  });

  // Dynamically replaced result fragments must refresh checkbox groups
  // (select-all / counts / submit enablement) that app.js owns.
  document.addEventListener("filter:updated", function () {
    if (window.syncCheckGroups) window.syncCheckGroups();
  });

  document.addEventListener("submit", function (event) {
    const form = event.target.closest(FILTER_FORM);
    if (!form) return;
    event.preventDefault();
    if (form._filterTimer) window.clearTimeout(form._filterTimer);
    applyFilters(form, { mode: "filter" });
  });

  document.addEventListener("input", function (event) {
    const field = event.target.closest(FILTER_FORM + " input, " + FILTER_FORM + " textarea");
    if (!field || ["hidden", "submit", "button", "date", "datetime-local"].includes((field.type || "").toLowerCase())) return;
    applyFromControl(field, ["checkbox", "radio"].includes((field.type || "").toLowerCase()));
    if (suggestionFieldEnabled(field)) scheduleSuggestions(field);
  });

  document.addEventListener("click", function (event) {
    const menu = document.querySelector(".suggest-menu");
    if (!menu) return;
    if (event.target.closest(".suggest-menu")) return;
    const field = menu._suggestField;
    const wrapper = field && field.closest ? field.closest(".suggestion-wrap") : null;
    if (wrapper && wrapper.contains(event.target)) return;
    closeSuggest();
  });

  document.addEventListener("focusout", function (event) {
    const field = event.target;
    if (!field || !field.closest) return;
    const wrapper = field.closest(".suggestion-wrap");
    if (!wrapper) return;
    const related = event.relatedTarget;
    if (related && wrapper.contains(related)) return;
    closeSuggest();
  });

  document.addEventListener("change", function (event) {
    const field = event.target.closest(FILTER_FORM + " select, " + FILTER_FORM + " input[type=checkbox], " + FILTER_FORM + " input[type=radio], " + FILTER_FORM + " input[type=date]");
    if (!field) return;
    applyFromControl(field, true);
  });

  document.addEventListener("keydown", function (event) {
    if (event.key === "ArrowDown" || event.key === "ArrowUp" || event.key === "Enter") {
      handleSuggestKeydown(event);
      if (event.defaultPrevented) return;
    }
    if (event.key === "/" && !event.ctrlKey && !event.metaKey && !event.altKey && !isTypingTarget(event.target)) {
      const search = document.querySelector(FILTER_FORM + ' input[name="q"], ' + FILTER_FORM + ' input[type="search"], ' + FILTER_FORM + ' input[name="keyword"]');
      if (search) {
        event.preventDefault();
        search.focus();
        search.select();
      }
      return;
    }
    if (event.key === "Escape") {
      const form = event.target.closest(FILTER_FORM);
      if (form) {
        const field = event.target;
        const type = (field.type || "").toLowerCase();
        if (["text", "search", "number", "date", "datetime-local"].includes(type) && field.value) {
          event.preventDefault();
          field.value = "";
          if (form._filterTimer) window.clearTimeout(form._filterTimer);
          applyFilters(form, { mode: "filter" });
          return;
        }
      }
      const clear = document.querySelector("[data-filter-clear-all]");
      if (clear) {
        event.preventDefault();
        clear.click();
      }
    }
  });

  // The fragment swap can happen before DOMContentLoaded when a saved filter is
  // restored; initialise immediately as well.
  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", function () {
      initFilterForms();
      initBulkForm();
    });
  } else {
    initFilterForms();
    initBulkForm();
  }
})();
