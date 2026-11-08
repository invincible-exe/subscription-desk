/* Dashboard behaviour: sidebar toggle + subscription trend chart. */
(function () {
  "use strict";

  document.addEventListener("DOMContentLoaded", function () {
    var toggler = document.querySelector("[data-sidebar-toggle]");
    var sidebar = document.querySelector(".sidebar");
    if (toggler && sidebar) {
      toggler.addEventListener("click", function () {
        sidebar.classList.toggle("open");
      });
    }

    // auto-dismiss message alerts after a while
    window.setTimeout(function () {
      document.querySelectorAll(".messages li").forEach(function (el) {
        el.style.transition = "opacity .4s";
        el.style.opacity = "0";
        window.setTimeout(function () {
          el.remove();
        }, 450);
      });
    }, 7000);

    var canvas = document.getElementById("trendChart");
    if (!canvas || typeof Chart === "undefined") return;

    var labels = JSON.parse(canvas.dataset.labels || "[]");
    var subs = JSON.parse(canvas.dataset.subscriptions || "[]");
    var revenue = JSON.parse(canvas.dataset.revenue || "[]");

    Chart.defaults.font.family = getComputedStyle(document.body).fontFamily;
    Chart.defaults.color = "#63636b";

    new Chart(canvas, {
      type: "bar",
      data: {
        labels: labels,
        datasets: [
          {
            label: "New subscriptions",
            data: subs,
            backgroundColor: "rgba(22,22,26,0.85)",
            yAxisID: "y",
            barPercentage: 0.55,
            categoryPercentage: 0.8,
          },
          {
            label: "Revenue (KES)",
            data: revenue,
            type: "line",
            borderColor: "#9c2b2f",
            backgroundColor: "rgba(156,43,47,0.08)",
            borderWidth: 2,
            tension: 0.3,
            pointRadius: 3,
            pointBackgroundColor: "#9c2b2f",
            fill: true,
            yAxisID: "y1",
          },
        ],
      },
      options: {
        responsive: true,
        maintainAspectRatio: false,
        interaction: { mode: "index", intersect: false },
        plugins: {
          legend: {
            position: "bottom",
            labels: { boxWidth: 12, boxHeight: 12, usePointStyle: false },
          },
        },
        scales: {
          y: {
            beginAtZero: true,
            ticks: { precision: 0 },
            grid: { color: "#e4e4e7" },
            title: { display: true, text: "Subscriptions" },
          },
          y1: {
            beginAtZero: true,
            position: "right",
            grid: { drawOnChartArea: false },
            title: { display: true, text: "KES" },
          },
          x: { grid: { display: false } },
        },
      },
    });
  });
})();
