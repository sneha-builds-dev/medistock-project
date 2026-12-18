/**
 * MediStock — Batch Inventory & Stock Monitoring Controller (inventory.js)
 */

document.addEventListener("DOMContentLoaded", async () => {
  const user = await MediStock.initProtectedPage(
    "inventory",
    "Batch-Wise Inventory Monitor",
    "Track expiry dates, rack locations, low-stock levels, and stock adjustments"
  );
  if (!user) return;

  let activeFilter = "ALL";
  const searchEl = document.getElementById("invSearchInput");
  const tbody = document.getElementById("inventoryTableBody");
  const txBody = document.getElementById("txLedgerBody");

  async function loadDropdowns() {
    try {
      const [medData, supData] = await Promise.all([
        MediStock.apiFetch("/api/medicines"),
        MediStock.apiFetch("/api/suppliers"),
      ]);
      const medSelect = document.getElementById("batch_medicine_id");
      const supSelect = document.getElementById("batch_supplier_id");
      medSelect.innerHTML = `<option value="">Select Medicine...</option>`;
      (medData.medicines || []).forEach((m) => {
        const opt = document.createElement("option");
        opt.value = m.id;
        opt.textContent = `${m.name} (${m.unit})`;
        opt.dataset.price = m.unit_price;
        medSelect.appendChild(opt);
      });
      supSelect.innerHTML = `<option value="">Direct / Optional Supplier</option>`;
      (supData.suppliers || []).forEach((s) => {
        const opt = document.createElement("option");
        opt.value = s.id;
        opt.textContent = s.name;
        supSelect.appendChild(opt);
      });

      medSelect.addEventListener("change", () => {
        const sel = medSelect.options[medSelect.selectedIndex];
        if (sel && sel.dataset.price) {
          document.getElementById("batch_selling_price").value = sel.dataset.price;
        }
      });
    } catch {
      // Ignore error
    }
  }

  async function loadInventory() {
    const params = new URLSearchParams();
    params.set("filter", activeFilter);
    if (searchEl.value.trim()) params.set("search", searchEl.value.trim());

    try {
      const data = await MediStock.apiFetch(`/api/inventory?${params.toString()}`);
      const rows = data.inventory || [];
      if (!rows.length) {
        tbody.innerHTML = `<tr><td colspan="9" class="text-center py-5 text-muted">No inventory batches match this filter.</td></tr>`;
        return;
      }

      const canModify = ["admin", "pharmacist"].includes(user.role);

      tbody.innerHTML = rows
        .map((r) => {
          const daysBadge =
            r.days_to_expiry <= 0
              ? `<span class="text-danger fw-bold">${r.days_to_expiry}d</span>`
              : r.days_to_expiry <= 30
              ? `<span class="text-warning fw-bold">${r.days_to_expiry}d left</span>`
              : `<span class="text-muted">${r.days_to_expiry}d</span>`;

          return `
            <tr>
              <td>
                <div class="fw-semibold text-dark">${MediStock.escapeHtml(r.medicine_name)}</div>
                <small class="text-muted">${MediStock.escapeHtml(r.category)} • Total Usable: ${r.medicine_total_usable} (Min: ${r.min_stock_level})</small>
              </td>
              <td><span class="fw-semibold text-primary">${MediStock.escapeHtml(r.batch_number)}</span></td>
              <td>${MediStock.escapeHtml(r.supplier_name || "—")}</td>
              <td>${MediStock.escapeHtml(r.expiry_date)}<br>${daysBadge}</td>
              <td><span class="fw-bold">${MediStock.formatNumber(r.quantity)}</span> <small class="text-muted">${MediStock.escapeHtml(r.unit)}</small></td>
              <td>${MediStock.formatCurrency(r.cost_price)} / ${MediStock.formatCurrency(r.selling_price)}</td>
              <td><span class="badge bg-light text-dark border">${MediStock.escapeHtml(r.rack_location || "A1")}</span></td>
              <td>${MediStock.statusBadge(r.health_status)}</td>
              <td class="text-end">
                ${
                  canModify
                    ? `<button class="btn btn-sm btn-outline-primary" onclick="openAdjustModal(${r.id}, '${MediStock.escapeHtml(r.medicine_name).replace(/'/g, "\\'")}', '${MediStock.escapeHtml(r.batch_number).replace(/'/g, "\\'")}', ${r.quantity})">
                        <i class="bi bi-sliders"></i> Adjust
                       </button>`
                    : `<span class="text-muted small">View Only</span>`
                }
              </td>
            </tr>
          `;
        })
        .join("");
    } catch (err) {
      MediStock.showToast(err.message, "danger");
    }
  }

  async function loadTransactions() {
    try {
      const data = await MediStock.apiFetch("/api/transactions");
      const txs = (data.transactions || []).slice(0, 20);
      if (!txs.length) {
        txBody.innerHTML = `<tr><td colspan="6" class="text-center py-4 text-muted">No stock transactions yet.</td></tr>`;
        return;
      }
      txBody.innerHTML = txs
        .map((t) => {
          const plus = Number(t.quantity_change) > 0;
          return `
            <tr>
              <td><small class="text-muted">${MediStock.escapeHtml(t.created_at)}</small></td>
              <td class="fw-semibold">${MediStock.escapeHtml(t.medicine_name)}</td>
              <td>${MediStock.escapeHtml(t.batch_number)}</td>
              <td><span class="badge bg-primary-subtle text-primary-emphasis">${MediStock.escapeHtml(t.transaction_type)}</span></td>
              <td class="${plus ? "text-success" : "text-danger"} fw-bold">${plus ? "+" : ""}${t.quantity_change}</td>
              <td>${MediStock.formatNumber(t.balance_after)} <small class="text-muted d-block">${MediStock.escapeHtml(t.remarks || "")}</small></td>
            </tr>
          `;
        })
        .join("");
    } catch {
      // Ignore error
    }
  }

  // Filter pill clicks
  document.querySelectorAll("#invFilterPills button[data-filter]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("#invFilterPills button").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      activeFilter = btn.dataset.filter;
      loadInventory();
    });
  });

  let timer = null;
  searchEl.addEventListener("input", () => {
    clearTimeout(timer);
    timer = setTimeout(loadInventory, 250);
  });

  // Add Batch Modal Submit
  const addBatchForm = document.getElementById("addBatchForm");
  addBatchForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      medicine_id: document.getElementById("batch_medicine_id").value,
      supplier_id: document.getElementById("batch_supplier_id").value || null,
      batch_number: document.getElementById("batch_number").value,
      manufacture_date: document.getElementById("batch_mfg_date").value,
      expiry_date: document.getElementById("batch_expiry_date").value,
      quantity: document.getElementById("batch_quantity").value,
      cost_price: document.getElementById("batch_cost_price").value,
      selling_price: document.getElementById("batch_selling_price").value,
      rack_location: document.getElementById("batch_rack_location").value,
    };

    try {
      const res = await MediStock.apiFetch("/api/inventory/batches", { method: "POST", body: payload });
      MediStock.showToast(res.message, "success");
      bootstrap.Modal.getInstance(document.getElementById("addBatchModal")).hide();
      addBatchForm.reset();
      await MediStock.refreshNotifications();
      await Promise.all([loadInventory(), loadTransactions()]);
    } catch (err) {
      MediStock.showToast(err.message, "danger");
    }
  });

  // Adjust Stock Modal
  window.openAdjustModal = (invId, medName, batchNo, currentQty) => {
    document.getElementById("adj_inv_id").value = invId;
    document.getElementById("adj_batch_label").textContent = `${medName} — Batch ${batchNo}`;
    document.getElementById("adj_current_qty").textContent = currentQty;
    document.getElementById("adj_quantity").value = 1;
    document.getElementById("adj_remarks").value = "";
    new bootstrap.Modal(document.getElementById("adjustStockModal")).show();
  };

  document.getElementById("adjustStockForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const invId = document.getElementById("adj_inv_id").value;
    const payload = {
      action: document.getElementById("adj_action").value,
      quantity: document.getElementById("adj_quantity").value,
      remarks: document.getElementById("adj_remarks").value,
    };

    try {
      const res = await MediStock.apiFetch(`/api/inventory/${invId}/adjust`, { method: "POST", body: payload });
      MediStock.showToast(res.message, "success");
      bootstrap.Modal.getInstance(document.getElementById("adjustStockModal")).hide();
      await MediStock.refreshNotifications();
      await Promise.all([loadInventory(), loadTransactions()]);
    } catch (err) {
      MediStock.showToast(err.message, "danger");
    }
  });

  document.getElementById("runMonitorScanBtn").addEventListener("click", async () => {
    try {
      const res = await MediStock.apiFetch("/api/alerts/scan", { method: "POST" });
      MediStock.showToast(
        `Scan finished: ${res.summary.created} new alert(s), ${res.summary.resolved} resolved.`,
        "info"
      );
      await MediStock.refreshNotifications();
      await loadInventory();
    } catch (err) {
      MediStock.showToast(err.message, "danger");
    }
  });

  window.addEventListener("medistock:scanned", loadInventory);
  await loadDropdowns();
  await Promise.all([loadInventory(), loadTransactions()]);
});
