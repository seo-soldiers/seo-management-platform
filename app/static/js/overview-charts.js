/* Overview charts.
 *
 * Chart.js is already loaded by base.html. Data lives in JSON script blocks so
 * the CSP never needs inline JavaScript and the charts stay cheap to redraw.
 */
(function () {
  "use strict";

  if (!window.Chart) return;

  const palette = ["#0f766e", "#14b8a6", "#f59e0b", "#ef4444", "#6366f1", "#64748b", "#84cc16", "#06b6d4", "#a855f7", "#f97316"];
  const reduceMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  const animation = reduceMotion ? false : { duration: 520, easing: "easeOutQuart" };
  const legend = { position: "bottom", labels: { boxWidth: 10, font: { size: 10 } } };
  const tooltip = { backgroundColor: "#0f172a", padding: 10, cornerRadius: 7 };

  function readJSON(id) {
    const node = document.getElementById(id);
    if (!node) return null;
    try {
      return JSON.parse(node.textContent);
    } catch (error) {
      return null;
    }
  }

  function draw(id, config) {
    const canvas = document.getElementById(id);
    if (!canvas) return;
    const existing = window.Chart.getChart ? window.Chart.getChart(canvas) : null;
    if (existing) existing.destroy();
    new Chart(canvas, config);
  }

  const status = readJSON("chart-overview-status-data");
  if (status && status.length) {
    draw("chart-overview-status", {
      type: "doughnut",
      data: {
        labels: status.map(function (row) { return row.status; }),
        datasets: [{
          data: status.map(function (row) { return row.count; }),
          backgroundColor: status.map(function (_row, index) { return palette[index % palette.length]; }),
          borderWidth: 0,
          hoverOffset: 3
        }]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: animation,
        cutout: "62%",
        plugins: { legend: legend, tooltip: tooltip }
      }
    });
  }

  const links = readJSON("chart-overview-links-data");
  if (links) {
    const labels = ["Approved", "Pending", "Returned", "Planned"];
    const values = [links.approved || 0, links.pending || 0, links.returned || 0, links.planned || 0];
    if (values.some(function (value) { return value > 0; })) {
      draw("chart-overview-links", {
        type: "doughnut",
        data: {
          labels: labels,
          datasets: [{
            data: values,
            backgroundColor: ["#15803d", "#1d4ed8", "#b45309", "#64748b"],
            borderWidth: 0,
            hoverOffset: 3
          }]
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          animation: animation,
          cutout: "62%",
          plugins: { legend: legend, tooltip: tooltip }
        }
      });
    }
  }

  const trend = readJSON("chart-overview-trend-data");
  if (trend && trend.labels && trend.labels.length) {
    draw("chart-overview-trend", {
      type: "line",
      data: {
        labels: trend.labels,
        datasets: [
          {
            label: "Gained",
            data: trend.gained,
            borderColor: "#0f766e",
            backgroundColor: "rgba(15,118,110,.12)",
            fill: true,
            tension: 0.32,
            pointRadius: 3
          },
          {
            label: "Lost",
            data: trend.lost,
            borderColor: "#ef4444",
            backgroundColor: "rgba(239,68,68,.08)",
            fill: true,
            tension: 0.32,
            pointRadius: 3
          }
        ]
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        animation: animation,
        plugins: { legend: legend, tooltip: tooltip },
        scales: {
          y: { beginAtZero: true, ticks: { precision: 0, font: { size: 10 } }, grid: { color: "#eef2f5" } },
          x: { ticks: { font: { size: 10 } }, grid: { display: false } }
        }
      }
    });
  }

  const projects = readJSON("chart-overview-projects-data");
  if (projects && projects.labels && projects.labels.length) {
    draw("chart-overview-projects", {
      type: "bar",
      data: {
        labels: projects.labels,
        datasets: [
          { label: "Approved", data: projects.approved, backgroundColor: "#15803d", borderRadius: 4 },
          { label: "Pending", data: projects.pending, backgroundColor: "#1d4ed8", borderRadius: 4 },
          { label: "Returned", data: projects.returned, backgroundColor: "#b45309", borderRadius: 4 }
        ]
      },
      options: {
        indexAxis: "y",
        responsive: true,
        maintainAspectRatio: false,
        animation: animation,
        plugins: { legend: legend, tooltip: tooltip },
        scales: {
          x: { beginAtZero: true, stacked: true, ticks: { precision: 0, font: { size: 10 } }, grid: { color: "#eef2f5" } },
          y: { stacked: true, ticks: { font: { size: 10 } }, grid: { display: false } }
        }
      }
    });
  }
})();
