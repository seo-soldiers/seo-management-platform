/* Coverage trend chart.
 *
 * The chart data lives in a JSON script block inside the filter fragment, so
 * the chart is redrawn whenever filters replace that fragment.
 */
(function () {
  "use strict";

  let chart = null;

  function renderTrend() {
    const node = document.getElementById("chart-trend-data");
    const canvas = document.getElementById("chart-trend");
    if (!node || !canvas || !window.Chart) return;
    const series = JSON.parse(node.textContent);
    if (chart) {
      chart.destroy();
      chart = null;
    }
    const existing = window.Chart.getChart ? window.Chart.getChart(canvas) : null;
    if (existing) existing.destroy();
    chart = new Chart(canvas, {
      type: "bar",
      data: {
        labels: series.map(function (row) { return row.month; }),
        datasets: [
          { label: "Gained", data: series.map(function (row) { return row.gained; }), backgroundColor: "#2f9e6e" },
          { label: "Lost", data: series.map(function (row) { return row.lost; }), backgroundColor: "#d9534f" }
        ]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        scales: { y: { beginAtZero: true, ticks: { precision: 0 } } }
      }
    });
  }

  renderTrend();
  document.addEventListener("filter:updated", renderTrend);
})();
