/* Inline page editing: double-click a row, edit, press Enter to save.
 *
 * Rows opt in with data-inline-row and cells with data-inline-field="url" or
 * "primary_keyword". Enter saves through the shared update endpoint; Esc cancels.
 */
(function () {
  "use strict";

  function csrfToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    if (meta && meta.getAttribute("content")) return meta.getAttribute("content");
    const form = document.querySelector("form");
    const field = form ? form.querySelector('input[name="csrf_token"]') : null;
    return field ? field.value : "";
  }

  function fieldsOf(row) {
    return (row.getAttribute("data-inline-fields") || "")
      .split(",")
      .map(function (f) { return f.trim(); })
      .filter(Boolean);
  }

  function cellOf(row, name) {
    return row.querySelector('td[data-inline-field="' + name + '"]');
  }

  function inputsOf(row) {
    const result = [];
    fieldsOf(row).forEach(function (name) {
      const cell = cellOf(row, name);
      const input = cell ? cell.querySelector("input") : null;
      if (input) result.push(input);
    });
    return result;
  }

  function originalValue(cell) {
    if (cell.dataset.inlineOriginalValue !== undefined) return cell.dataset.inlineOriginalValue;
    return (cell.textContent || "").replace(/—/, "").trim();
  }

  function setUrlCell(cell, url, display) {
    cell.innerHTML = "";
    const span = document.createElement("span");
    span.className = "url";
    span.setAttribute("data-value", url || "");
    span.textContent = display || url || "";
    cell.appendChild(span);
  }

  function cleanupRow(row) {
    if (!row) return;
    fieldsOf(row).forEach(function (name) {
      const cell = cellOf(row, name);
      if (!cell) return;
      const inputs = cell.querySelectorAll("input.inline-input");
      inputs.forEach(function (input) { input.remove(); });
      if (cell.dataset.inlineOriginalValue === undefined) cell.dataset.inlineOriginalValue = originalValue(cell);
      if (name === "url") {
        setUrlCell(cell, cell.dataset.inlineOriginalValue, cell.dataset.inlineOriginalDisplay);
      } else {
        cell.textContent = cell.dataset.inlineOriginalValue;
      }
    });
  }

  function save(row) {
    const values = {};
    fieldsOf(row).forEach(function (name) {
      const cell = cellOf(row, name);
      const input = cell ? cell.querySelector("input") : null;
      if (input) values[name] = input.value;
    });
    if (!values.url) {
      alert("Page URL is required.");
      return;
    }
    const payload = new FormData();
    payload.append("csrf_token", csrfToken());
    payload.append("url", values.url);
    payload.append("primary_keyword", values.primary_keyword || "");
    const next = row.getAttribute("data-inline-next");
    if (next) payload.append("next", next);

    fetch(row.getAttribute("data-inline-url"), {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Accept": "application/json",
        "X-Inline-Edit": "1",
        "X-CSRF-Token": csrfToken()
      },
      body: payload
    }).then(function (response) {
      return response.json().then(function (data) { return { status: response.status, data: data }; });
    }).then(function (result) {
      const inputs = inputsOf(row);
      if (!result.data || result.data.ok !== true) {
        alert((result.data && result.data.error) || "Could not save the page. It may have links that are verified, submitted or paid.");
        cleanupRow(row);
        return;
      }
      fieldsOf(row).forEach(function (name) {
        const cell = cellOf(row, name);
        const input = cell ? cell.querySelector("input") : null;
        if (!cell || !input) return;
        const value = name === "url" ? (result.data.url || "") : (result.data.primary_keyword || "");
        if (name === "url") {
          setUrlCell(cell, value, result.data.display_url || value);
        } else {
          cell.textContent = value || "—";
        }
        cell.dataset.inlineOriginalValue = value;
      });
      inputs.forEach(function (input) { input.remove(); });
    }).catch(function () {
      alert("Could not save the page right now. Please try again.");
      cleanupRow(row);
    });
  }

  function startEdit(row, focusName) {
    const fields = fieldsOf(row);
    const inputs = [];
    fields.forEach(function (name) {
      const cell = cellOf(row, name);
      if (!cell) return;
      const value = cell.querySelector("input")
        ? cell.querySelector("input").value
        : (function () {
            const source = cell.querySelector("[data-value]");
            const text = source ? source.getAttribute("data-value") : (cell.textContent || "");
            return (text || "").replace(/^—$/, "").trim();
          })();
      if (name === "url") cell.dataset.inlineOriginalDisplay = (cell.textContent || "").trim();
      cell.dataset.inlineOriginalValue = value;
      const input = document.createElement("input");
      input.type = "text";
      input.className = "inline-input";
      input.setAttribute("data-inline-field", name);
      input.value = value;
      cell.innerHTML = "";
      cell.appendChild(input);
      const rowEl = input.closest("[data-inline-row]");
      input.addEventListener("keydown", function (event) {
        if (event.key === "Enter") {
          event.preventDefault();
          save(rowEl);
        } else if (event.key === "Escape") {
          event.preventDefault();
          cleanupRow(rowEl);
        }
      });
      input.addEventListener("blur", function () {
        const rowEl = input.closest("[data-inline-row]");
        if (rowEl) cleanupRow(rowEl);
      });
      inputs.push(input);
    });
    const target = focusName && fields.indexOf(focusName) >= 0 ? focusName : fields[0];
    const cell = target ? cellOf(row, target) : null;
    const input = cell ? cell.querySelector("input") : null;
    if (input) {
      input.focus();
      input.select();
    }
  }

  document.addEventListener("dblclick", function (event) {
    const row = event.target.closest("[data-inline-row]");
    if (!row || !row.getAttribute("data-inline-url")) return;
    if (event.target.closest("input, button, a, select, textarea, label, [data-check-all], [data-check-item]")) return;
    event.preventDefault();
    const focusName = event.target.getAttribute("data-inline-field") || (row.getAttribute("data-inline-fields") || "").split(",")[0];
    startEdit(row, focusName);
  });
})();
