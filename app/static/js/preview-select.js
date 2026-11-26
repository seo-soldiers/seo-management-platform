(function () {
  "use strict";

  var form = document.querySelector("[data-preview-select]");
  if (!form) return;

  var selectAll = form.querySelector("[data-select-all]");
  var removeButton = form.querySelector("[data-remove-selected]");
  var counter = form.querySelector("[data-selected-count]");

  function boxes() {
    return Array.prototype.slice.call(
      form.querySelectorAll('input[name="row_numbers"]')
    );
  }

  function sync() {
    var list = boxes();
    var checked = list.filter(function (box) { return box.checked; }).length;
    if (counter) counter.textContent = String(checked);
    if (removeButton) removeButton.disabled = checked === 0;
    if (selectAll) {
      selectAll.checked = list.length > 0 && checked === list.length;
      selectAll.indeterminate = checked > 0 && checked < list.length;
    }
  }

  if (selectAll) {
    selectAll.addEventListener("change", function () {
      boxes().forEach(function (box) { box.checked = selectAll.checked; });
      sync();
    });
  }

  form.addEventListener("change", function (event) {
    if (event.target && event.target.name === "row_numbers") sync();
  });

  form.addEventListener("submit", function (event) {
    if (event.submitter && event.submitter.hasAttribute("data-remove-selected")) {
      if (boxes().filter(function (box) { return box.checked; }).length === 0) {
        event.preventDefault();
        return;
      }
      if (!window.confirm("Remove the selected rows from this preview? Nothing is written yet.")) {
        event.preventDefault();
      }
    }
  });

  sync();
})();
