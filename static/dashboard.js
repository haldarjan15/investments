// Renders the allocation donut (Chart.js) and wires up the holdings search box.

(function () {
  const alloc = window.__ALLOCATION__ || [];

  // --- Donut chart -----------------------------------------------------------
  const canvas = document.getElementById("donut");
  if (canvas && alloc.length && window.Chart) {
    // Segment gaps should match the card surface the donut sits on, not the page.
    const surface =
      getComputedStyle(document.documentElement).getPropertyValue("--surface").trim() ||
      getComputedStyle(document.body).backgroundColor;
    new Chart(canvas.getContext("2d"), {
      type: "doughnut",
      data: {
        labels: alloc.map((a) => a.label),
        datasets: [
          {
            data: alloc.map((a) => a.value),
            backgroundColor: alloc.map((a) => a.color),
            borderColor: surface,
            borderWidth: 2, // 2px surface gap between segments (mark spec)
            hoverOffset: 6,
          },
        ],
      },
      options: {
        cutout: "68%",
        plugins: {
          legend: { display: false }, // custom legend below carries identity + %
          tooltip: {
            callbacks: {
              label: (ctx) => {
                const a = alloc[ctx.dataIndex];
                const pct = a.pct != null ? ` (${a.pct.toFixed(2)}%)` : "";
                return `${a.label}: $${Number(a.value).toLocaleString(undefined, {
                  minimumFractionDigits: 2,
                  maximumFractionDigits: 2,
                })}${pct}`;
              },
            },
          },
        },
      },
    });
  }

  // --- Custom legend (identity is never color-alone) -------------------------
  const legend = document.getElementById("legend");
  if (legend) {
    legend.innerHTML = alloc
      .map(
        (a) => `
      <li>
        <span class="dot" style="background:${a.color}"></span>
        <span class="lg-sym">${a.label}</span>
        <span class="lg-pct">${a.pct != null ? a.pct.toFixed(2) + "%" : "–"}</span>
      </li>`
      )
      .join("");
  }

  // --- Holdings search (works across grouped tables too) ---------------------
  const search = document.getElementById("search");
  const tables = document.querySelectorAll("table.holdings-table");
  if (search && tables.length) {
    const rows = [];
    tables.forEach((t) => {
      if (t.tBodies[0]) rows.push(...t.tBodies[0].rows);
    });
    search.addEventListener("input", () => {
      const q = search.value.trim().toLowerCase();
      for (const row of rows) {
        const text = row.cells[0].textContent.toLowerCase();
        row.style.display = !q || text.includes(q) ? "" : "none";
      }
    });
  }
})();
