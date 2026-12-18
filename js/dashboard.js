/**
 * MediStock — Dashboard Controller (dashboard.js)
 */

document.addEventListener("DOMContentLoaded", async () => {
  const user = await MediStock.initProtectedPage(
    "dashboard",
    "Dashboard Overview",
    "Real-time medical inventory telemetry, alerts & cloud status"
  );
  if (!user) return;

  let stockChart = null;
  let categoryChart = null;

  async function loadDashboard() {
    try {
      const data = await MediStock.apiFetch("/api/dashboard");
      const k = data.kpis;

      document.getElementById("kpiTotalMedicines").textContent = MediStock.formatNumber(k.total_medicines);
      document.getElementById("kpiUsableUnits").textContent = MediStock.formatNumber(k.usable_units);
      document.getElementById("kpiLowStock").textContent = MediStock.formatNumber(k.low_stock_count + k.out_of_stock_count);
      document.getElementById("kpiOutOfStockNote").textContent = `${k.out_of_stock_count} out of stock • ${k.low_stock_count} low`;
      document.getElementById("kpiExpiringSoon").textContent = MediStock.formatNumber(k.expiring_soon_batches + k.expired_batches);
      document.getElementById("kpiExpiredNote").textContent = `${k.expired_batches} expired • ${k.expiring_soon_batches} expiring ≤30d`;
      document.getElementById("kpiInventoryValue").textContent = MediStock.formatCurrency(k.inventory_value);
      document.getElementById("kpiTodaySales").textContent = MediStock.formatCurrency(k.today_sales_amount);
      document.getElementById("kpiTodaySalesCount").textContent = `${k.today_sales_count} invoice(s) today`;

      // AWS status widget
      document.getElementById("awsDbMode").textContent = data.aws.db_engine;
      document.getElementById("awsS3Bucket").textContent = data.aws.s3_bucket || "Not set";
      document.getElementById("awsSnsStatus").textContent = data.aws.aws_enabled
        ? data.aws.sns_configured
          ? "Live SNS Active"
          : "Enabled (No Topic ARN)"
        : "Local Simulation Mode";

      renderCharts(data.charts);
      renderRecentAlerts(data.recent_alerts);
      renderRecentTransactions(data.recent_transactions);
    } catch (err) {
      MediStock.showToast(err.message, "danger");
    }
  }

  function renderCharts(charts) {
    if (typeof Chart === "undefined") return;

    const healthCtx = document.getElementById("stockHealthChart");
    if (healthCtx) {
      if (stockChart) stockChart.destroy();
      const sh = charts.stock_health;
      stockChart = new Chart(healthCtx, {
        type: "doughnut",
        data: {
          labels: ["Healthy Stock", "Low Stock", "Out of Stock"],
          datasets: [
            {
              data: [sh.healthy, sh.low_stock, sh.out_of_stock],
              backgroundColor: ["#10b981", "#f59e0b", "#ef4444"],
              borderWidth: 2,
              borderColor: "#ffffff",
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          cutout: "66%",
          plugins: {
            legend: { position: "bottom" },
          },
        },
      });
    }

    const catCtx = document.getElementById("categoryChart");
    if (catCtx) {
      if (categoryChart) categoryChart.destroy();
      const cats = charts.category_breakdown || [];
      categoryChart = new Chart(catCtx, {
        type: "bar",
        data: {
          labels: cats.map((c) => c.category),
          datasets: [
            {
              label: "Usable Units in Stock",
              data: cats.map((c) => c.total_qty),
              backgroundColor: "#0d6efd",
              borderRadius: 6,
            },
          ],
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          plugins: { legend: { display: false } },
          scales: {
            y: { beginAtZero: true, grid: { color: "#eef3f9" } },
            x: { grid: { display: false } },
          },
        },
      });
    }
  }

  function renderRecentAlerts(alerts) {
    const tbody = document.getElementById("recentAlertsBody");
    if (!alerts || !alerts.length) {
      tbody.innerHTML = `<tr><td colspan="4" class="text-center text-muted py-4">No active alerts. Inventory is in good shape.</td></tr>`;
      return;
    }
    tbody.innerHTML = alerts
      .map(
        (a) => `
        <tr>
          <td>${MediStock.statusBadge(a.severity)}</td>
          <td>
            <div class="fw-semibold text-dark">${MediStock.escapeHtml(a.title)}</div>
            <small class="text-muted">${MediStock.escapeHtml(a.message)}</small>
          </td>
          <td><span class="badge bg-light text-dark border">${MediStock.escapeHtml(a.alert_type)}</span></td>
          <td class="text-end">
            <a href="/alerts.html" class="btn btn-sm btn-outline-primary">Review</a>
          </td>
        </tr>
      `
      )
      .join("");
  }

  function renderRecentTransactions(txs) {
    const tbody = document.getElementById("recentTransactionsBody");
    if (!txs || !txs.length) {
      tbody.innerHTML = `<tr><td colspan="5" class="text-center text-muted py-4">No stock movements recorded yet.</td></tr>`;
      return;
    }
    tbody.innerHTML = txs
      .map((t) => {
        const isPlus = Number(t.quantity_change) > 0;
        const deltaCls = isPlus ? "text-success fw-bold" : "text-danger fw-bold";
        const deltaTxt = isPlus ? `+${t.quantity_change}` : `${t.quantity_change}`;
        return `
          <tr>
            <td>
              <div class="fw-semibold">${MediStock.escapeHtml(t.medicine_name)}</div>
              <small class="text-muted">Batch: ${MediStock.escapeHtml(t.batch_number)}</small>
            </td>
            <td><span class="badge bg-primary-subtle text-primary-emphasis">${MediStock.escapeHtml(t.transaction_type)}</span></td>
            <td class="${deltaCls}">${deltaTxt}</td>
            <td>${MediStock.formatNumber(t.balance_after)}</td>
            <td><small class="text-muted">${MediStock.escapeHtml(t.created_at)}</small></td>
          </tr>
        `;
      })
      .join("");
  }

  const scanBtn = document.getElementById("runDashboardScanBtn");
  if (scanBtn) {
    scanBtn.addEventListener("click", async () => {
      scanBtn.disabled = true;
      try {
        const res = await MediStock.apiFetch("/api/alerts/scan", { method: "POST" });
        MediStock.showToast(
          `Monitoring scan complete: ${res.summary.created} created, ${res.summary.resolved} resolved.`,
          "info"
        );
        await MediStock.refreshNotifications();
        await loadDashboard();
      } catch (err) {
        MediStock.showToast(err.message, "danger");
      } finally {
        scanBtn.disabled = false;
      }
    });
  }

  window.addEventListener("medistock:scanned", loadDashboard);
  await loadDashboard();
});
