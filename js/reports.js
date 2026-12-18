/**
 * MediStock — Reports & AWS Cloud Integration Controller (reports.js)
 */

document.addEventListener("DOMContentLoaded", async () => {
  const user = await MediStock.initProtectedPage(
    "reports",
    "Inventory Reports & AWS Cloud",
    "Generate valuation, reorder, expiry, and audit reports with S3 cloud backup"
  );
  if (!user) return;

  let currentReportType = "valuation";

  async function loadReport(type) {
    currentReportType = type;
    try {
      const data = await MediStock.apiFetch(`/api/reports?type=${encodeURIComponent(type)}`);
      document.getElementById("reportTitle").textContent = data.title;
      document.getElementById("reportGeneratedAt").textContent = `Generated: ${data.generated_at}`;
      renderReportTable(type, data.rows || []);
    } catch (err) {
      MediStock.showToast(err.message, "danger");
    }
  }

  function renderReportTable(type, rows) {
    const thead = document.getElementById("reportTableHead");
    const tbody = document.getElementById("reportTableBody");
    const strip = document.getElementById("reportSummaryStrip");

    if (!rows.length) {
      thead.innerHTML = "";
      tbody.innerHTML = `<tr><td class="text-center py-5 text-muted">No records available for this report.</td></tr>`;
      strip.innerHTML = "";
      return;
    }

    if (type === "valuation") {
      const totalCost = rows.reduce((s, r) => s + Number(r.cost_value || 0), 0);
      const totalRetail = rows.reduce((s, r) => s + Number(r.retail_value || 0), 0);
      const totalUnits = rows.reduce((s, r) => s + Number(r.usable_qty || 0), 0);

      strip.innerHTML = `
        <div class="col-md-4"><div class="p-3 bg-light rounded border"><small class="text-muted">Total Usable Units</small><div class="fs-5 fw-bold">${MediStock.formatNumber(totalUnits)}</div></div></div>
        <div class="col-md-4"><div class="p-3 bg-light rounded border"><small class="text-muted">Cost Valuation</small><div class="fs-5 fw-bold text-primary">${MediStock.formatCurrency(totalCost)}</div></div></div>
        <div class="col-md-4"><div class="p-3 bg-light rounded border"><small class="text-muted">Retail Valuation</small><div class="fs-5 fw-bold text-success">${MediStock.formatCurrency(totalRetail)}</div></div></div>
      `;

      thead.innerHTML = `<tr><th>Medicine</th><th>Category</th><th>Usable Qty</th><th>Cost Value</th><th>Retail Value</th><th>Est. Margin</th></tr>`;
      tbody.innerHTML = rows
        .map(
          (r) => `
          <tr>
            <td class="fw-semibold">${MediStock.escapeHtml(r.name)}<br><small class="text-muted">${MediStock.escapeHtml(r.manufacturer)}</small></td>
            <td>${MediStock.escapeHtml(r.category)}</td>
            <td>${MediStock.formatNumber(r.usable_qty)} ${MediStock.escapeHtml(r.unit)}</td>
            <td>${MediStock.formatCurrency(r.cost_value)}</td>
            <td class="fw-semibold">${MediStock.formatCurrency(r.retail_value)}</td>
            <td class="text-success fw-semibold">${MediStock.formatCurrency(r.potential_margin)}</td>
          </tr>
        `
        )
        .join("");
    } else if (type === "low_stock") {
      const totalEst = rows.reduce((s, r) => s + Number(r.estimated_reorder_cost || 0), 0);
      strip.innerHTML = `
        <div class="col-md-6"><div class="p-3 bg-warning-subtle rounded border"><small class="text-warning-emphasis">Medicines Below Threshold</small><div class="fs-5 fw-bold">${rows.length}</div></div></div>
        <div class="col-md-6"><div class="p-3 bg-light rounded border"><small class="text-muted">Estimated Reorder Budget</small><div class="fs-5 fw-bold text-primary">${MediStock.formatCurrency(totalEst)}</div></div></div>
      `;

      thead.innerHTML = `<tr><th>Medicine</th><th>Category</th><th>Available</th><th>Min Level</th><th>Suggested Reorder</th><th>Est. Cost</th></tr>`;
      tbody.innerHTML = rows
        .map(
          (r) => `
          <tr>
            <td class="fw-semibold">${MediStock.escapeHtml(r.name)}<br><small class="text-muted">${MediStock.escapeHtml(r.generic_name)}</small></td>
            <td>${MediStock.escapeHtml(r.category)}</td>
            <td class="text-danger fw-bold">${r.available_stock} ${MediStock.escapeHtml(r.unit)}</td>
            <td>${r.min_stock_level}</td>
            <td><span class="badge bg-primary-subtle text-primary-emphasis">+${r.reorder_quantity} ${MediStock.escapeHtml(r.unit)}</span></td>
            <td>${MediStock.formatCurrency(r.estimated_reorder_cost)}</td>
          </tr>
        `
        )
        .join("");
    } else if (type === "expiry") {
      const riskVal = rows.reduce((s, r) => s + Number(r.at_risk_value || 0), 0);
      strip.innerHTML = `
        <div class="col-md-6"><div class="p-3 bg-danger-subtle rounded border"><small class="text-danger-emphasis">Batches At Risk (≤30d or Expired)</small><div class="fs-5 fw-bold">${rows.length}</div></div></div>
        <div class="col-md-6"><div class="p-3 bg-light rounded border"><small class="text-muted">At-Risk Cost Value</small><div class="fs-5 fw-bold text-danger">${MediStock.formatCurrency(riskVal)}</div></div></div>
      `;

      thead.innerHTML = `<tr><th>Medicine</th><th>Batch</th><th>Expiry Date</th><th>Days Left</th><th>Qty</th><th>At-Risk Value</th><th>Status</th></tr>`;
      tbody.innerHTML = rows
        .map(
          (r) => `
          <tr>
            <td class="fw-semibold">${MediStock.escapeHtml(r.medicine_name)}</td>
            <td>${MediStock.escapeHtml(r.batch_number)}</td>
            <td>${MediStock.escapeHtml(r.expiry_date)}</td>
            <td class="fw-bold ${r.days_to_expiry <= 0 ? "text-danger" : "text-warning"}">${r.days_to_expiry}d</td>
            <td>${r.quantity} ${MediStock.escapeHtml(r.unit)}</td>
            <td>${MediStock.formatCurrency(r.at_risk_value)}</td>
            <td>${MediStock.statusBadge(r.risk_status)}</td>
          </tr>
        `
        )
        .join("");
    } else {
      strip.innerHTML = `<div class="col-12"><div class="p-3 bg-light rounded border"><small class="text-muted">Showing latest ${rows.length} stock ledger movements</small></div></div>`;
      thead.innerHTML = `<tr><th>Timestamp</th><th>Medicine</th><th>Batch</th><th>Type</th><th>Change</th><th>Balance</th><th>By</th></tr>`;
      tbody.innerHTML = rows
        .map(
          (r) => `
          <tr>
            <td><small>${MediStock.escapeHtml(r.created_at)}</small></td>
            <td class="fw-semibold">${MediStock.escapeHtml(r.medicine_name)}</td>
            <td>${MediStock.escapeHtml(r.batch_number)}</td>
            <td><span class="badge bg-primary-subtle text-primary-emphasis">${MediStock.escapeHtml(r.transaction_type)}</span></td>
            <td class="${r.quantity_change > 0 ? "text-success" : "text-danger"} fw-bold">${r.quantity_change > 0 ? "+" : ""}${r.quantity_change}</td>
            <td>${r.balance_after}</td>
            <td>${MediStock.escapeHtml(r.performed_by)}</td>
          </tr>
        `
        )
        .join("");
    }
  }

  async function loadAwsStatus() {
    try {
      const aws = await MediStock.apiFetch("/api/aws/status");
      document.getElementById("awsStatusPanel").innerHTML = `
        <div class="d-flex justify-content-between py-2 border-bottom"><span class="text-muted">Database Engine</span><span class="fw-semibold">${aws.db_engine === "mysql" ? "AWS RDS MySQL" : "SQLite (Local Dev)"}</span></div>
        <div class="d-flex justify-content-between py-2 border-bottom"><span class="text-muted">AWS Integration</span><span class="badge ${aws.aws_enabled ? "bg-success" : "bg-info text-dark"}">${aws.aws_enabled ? "LIVE" : "SIMULATION"}</span></div>
        <div class="d-flex justify-content-between py-2 border-bottom"><span class="text-muted">AWS Region</span><span class="fw-semibold">${MediStock.escapeHtml(aws.aws_region)}</span></div>
        <div class="d-flex justify-content-between py-2 border-bottom"><span class="text-muted">S3 Reports Bucket</span><span class="fw-semibold">${MediStock.escapeHtml(aws.s3_bucket)}</span></div>
        <div class="d-flex justify-content-between py-2"><span class="text-muted">boto3 SDK</span><span class="fw-semibold">${aws.boto3_installed ? "Installed" : "Missing"}</span></div>
      `;

      const evBody = document.getElementById("cloudEventsBody");
      const events = aws.recent_cloud_events || [];
      evBody.innerHTML = events.length
        ? events
            .map(
              (ev) => `
              <tr>
                <td><small>${MediStock.escapeHtml(ev.timestamp)}</small></td>
                <td><span class="badge bg-primary-subtle text-primary-emphasis">${MediStock.escapeHtml(ev.service)}</span></td>
                <td>${MediStock.escapeHtml(ev.status)}</td>
                <td><small class="text-muted">${MediStock.escapeHtml(ev.details)}</small></td>
              </tr>
            `
            )
            .join("")
        : `<tr><td colspan="4" class="text-center text-muted py-3">No cloud sync events recorded in this session yet.</td></tr>`;
    } catch {
      // Ignore error
    }
  }

  document.querySelectorAll("[data-report-type]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-report-type]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      loadReport(btn.dataset.reportType);
    });
  });

  document.getElementById("exportCsvBtn").addEventListener("click", () => {
    window.location.href = `/api/reports/export?type=${encodeURIComponent(currentReportType)}`;
  });

  document.getElementById("printReportBtn").addEventListener("click", () => window.print());

  document.getElementById("backupS3Btn").addEventListener("click", async () => {
    const btn = document.getElementById("backupS3Btn");
    const box = document.getElementById("s3BackupResult");
    btn.disabled = true;
    try {
      const res = await MediStock.apiFetch("/api/aws/s3/backup-report", {
        method: "POST",
        body: { type: currentReportType },
      });
      const s3 = res.s3;
      box.classList.remove("d-none");
      if (s3.uploaded) {
        box.className = "alert alert-success mt-3 mb-0";
        box.innerHTML = `<strong>Uploaded to AWS S3:</strong> <code>s3://${MediStock.escapeHtml(s3.bucket)}/${MediStock.escapeHtml(s3.key)}</code> (${s3.size_bytes} bytes)`;
      } else if (s3.simulated) {
        box.className = "alert alert-info mt-3 mb-0";
        box.innerHTML = `<strong>S3 Backup Simulated (Local Mode):</strong> Target key <code>s3://${MediStock.escapeHtml(s3.bucket)}/${MediStock.escapeHtml(s3.key)}</code> (${s3.size_bytes} bytes). Set <code>AWS_ENABLED=true</code> in <code>.env</code> for live upload.`;
      } else {
        box.className = "alert alert-danger mt-3 mb-0";
        box.textContent = `S3 Error: ${s3.error || "Upload failed"}`;
      }
      await loadAwsStatus();
    } catch (err) {
      MediStock.showToast(err.message, "danger");
    } finally {
      btn.disabled = false;
    }
  });

  await Promise.all([loadReport("valuation"), loadAwsStatus()]);
});
