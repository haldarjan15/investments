// Expand analyser rows, sort by confidence, and draw compact price history charts.
(function () {
  document.querySelectorAll(".analysis-row").forEach((row) => {
    row.addEventListener("click", () => {
      document.getElementById(row.dataset.target)?.classList.toggle("open");
    });
  });

  document.querySelector(".sort-button")?.addEventListener("click", (event) => {
    const body = document.querySelector("#analysis-table tbody");
    const rows = [...body.querySelectorAll(".analysis-row")];
    const descending = event.currentTarget.dataset.direction !== "desc";
    rows.sort((a, b) => (Number(b.dataset.score) - Number(a.dataset.score)) * (descending ? 1 : -1));
    rows.forEach((row) => {
      body.append(row);
      body.append(document.getElementById(row.dataset.target));
    });
    event.currentTarget.dataset.direction = descending ? "desc" : "asc";
  });

  document.querySelectorAll(".price-chart").forEach((canvas) => {
    if (!window.Chart) return;
    const points = JSON.parse(canvas.dataset.chart || "[]");
    const patterns = JSON.parse(canvas.dataset.patterns || "[]");
    new Chart(canvas, { type: "line", data: { labels: points.map((p) => p.date), datasets: [
      { label: "Close", data: points.map((p) => p.close), borderColor: "#167c80", backgroundColor: "rgba(22,124,128,.10)", fill: true, pointRadius: 0, tension: .2 },
      { label: "20D average", data: points.map((p) => p.sma20), borderColor: "#d88920", pointRadius: 0, borderDash: [4, 3], spanGaps: true },
      { label: "50D average", data: points.map((p) => p.sma50), borderColor: "#8a5aa8", pointRadius: 0, borderDash: [2, 4], spanGaps: true },
      { label: patterns.length ? patterns[patterns.length - 1] : "Pattern", data: points.map((p, i) => i === points.length - 1 ? p.close : null), borderColor: "#d92d20", backgroundColor: "#d92d20", pointRadius: 5, showLine: false, spanGaps: true }
    ] }, options: { responsive: true, maintainAspectRatio: false, plugins: { legend: { display: true, labels: { boxWidth: 10, font: { size: 10 } } } }, scales: { x: { display: false }, y: { ticks: { maxTicksLimit: 4 } } } } });
  });
})();
