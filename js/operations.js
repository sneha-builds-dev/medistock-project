/**
 * MediStock — Operations Controller (operations.js)
 * Powers purchases.html, sales.html, suppliers.html, and alerts.html
 */

document.addEventListener("DOMContentLoaded", async () => {
  const page = document.body.dataset.page;

  if (page === "purchases") {
    const user = await MediStock.initProtectedPage(
      "purchases",
      "Purchases & Stock-In",
      "Record supplier invoices and replenish batch-wise inventory"
    );
    if (user) await initPurchasesPage(user);
  } else if (page === "sales") {
    const user = await MediStock.initProtectedPage(
      "sales",
      "Sales & Dispensing",
      "Generate customer invoices with automatic FEFO batch deduction"
    );
    if (user) await initSalesPage(user);
  } else if (page === "suppliers") {
    const user = await MediStock.initProtectedPage(
      "suppliers",
      "Supplier Directory",
      "Manage pharmaceutical distributors, drug licenses, and contacts"
    );
    if (user) await initSuppliersPage(user);
  } else if (page === "alerts") {
    const user = await MediStock.initProtectedPage(
      "alerts",
      "Automated Alerts & Monitoring",
      "Monitor low-stock warnings, expiry alerts, and AWS SNS notifications"
    );
    if (user) await initAlertsPage(user);
  }
});

/* ==================== PURCHASES ==================== */
async function initPurchasesPage(user) {
  let medicinesList = [];
  const itemsContainer = document.getElementById("poItemsContainer");
  const supSelect = document.getElementById("po_supplier_id");
  document.getElementById("po_purchase_date").value = new Date().toISOString().slice(0, 10);
  document.getElementById("po_invoice_number").value = "PO-" + new Date().toISOString().slice(0, 10).replace(/-/g, "") + "-" + Math.floor(100 + Math.random() * 900);

  function recalcTotal() {
    let total = 0;
    itemsContainer.querySelectorAll(".po-item-row").forEach((row) => {
      const qty = Number(row.querySelector(".po-qty").value || 0);
      const cost = Number(row.querySelector(".po-cost").value || 0);
      const sub = qty * cost;
      row.querySelector(".po-subtotal").textContent = MediStock.formatCurrency(sub);
      total += sub;
    });
    document.getElementById("poGrandTotal").textContent = MediStock.formatCurrency(total);
  }

  function addPoRow() {
    const row = document.createElement("div");
    row.className = "po-item-row row g-2 align-items-end border rounded p-2 mb-2 bg-light";
    const options = medicinesList
      .map((m) => `<option value="${m.id}" data-price="${m.unit_price}">${MediStock.escapeHtml(m.name)} (${MediStock.escapeHtml(m.unit)})</option>`)
      .join("");

    row.innerHTML = `
      <div class="col-md-3">
        <label class="form-label small fw-semibold mb-1">Medicine *</label>
        <select class="form-select form-select-sm po-med" required><option value="">Select...</option>${options}</select>
      </div>
      <div class="col-md-2">
        <label class="form-label small fw-semibold mb-1">Batch No *</label>
        <input type="text" class="form-control form-control-sm po-batch" placeholder="e.g. B26-01" required />
      </div>
      <div class="col-md-2">
        <label class="form-label small fw-semibold mb-1">Expiry Date *</label>
        <input type="date" class="form-control form-control-sm po-expiry" required />
      </div>
      <div class="col-md-1">
        <label class="form-label small fw-semibold mb-1">Qty *</label>
        <input type="number" class="form-control form-control-sm po-qty" min="1" value="10" required />
      </div>
      <div class="col-md-2">
        <label class="form-label small fw-semibold mb-1">Unit Cost *</label>
        <input type="number" step="0.01" min="0.01" class="form-control form-control-sm po-cost" placeholder="0.00" required />
      </div>
      <div class="col-md-2 d-flex justify-content-between align-items-center">
        <div>
          <small class="text-muted d-block">Subtotal</small>
          <span class="fw-bold po-subtotal">₹0.00</span>
        </div>
        <button type="button" class="btn btn-sm btn-outline-danger po-remove" title="Remove"><i class="bi bi-x"></i></button>
      </div>
    `;

    row.querySelector(".po-med").addEventListener("change", (e) => {
      const sel = e.target.options[e.target.selectedIndex];
      if (sel && sel.dataset.price && !row.querySelector(".po-cost").value) {
        row.querySelector(".po-cost").value = (Number(sel.dataset.price) * 0.72).toFixed(2);
        recalcTotal();
      }
    });
    row.querySelector(".po-qty").addEventListener("input", recalcTotal);
    row.querySelector(".po-cost").addEventListener("input", recalcTotal);
    row.querySelector(".po-remove").addEventListener("click", () => {
      if (itemsContainer.querySelectorAll(".po-item-row").length > 1) {
        row.remove();
        recalcTotal();
      }
    });
    itemsContainer.appendChild(row);
    recalcTotal();
  }

  async function loadPurchases() {
    const data = await MediStock.apiFetch("/api/purchases");
    const tbody = document.getElementById("purchasesHistoryBody");
    const rows = data.purchases || [];
    tbody.innerHTML = rows.length
      ? rows
          .map(
            (p) => `
            <tr>
              <td class="fw-semibold text-primary">${MediStock.escapeHtml(p.invoice_number)}</td>
              <td>${MediStock.escapeHtml(p.supplier_name)}</td>
              <td>${MediStock.escapeHtml(p.purchase_date)}</td>
              <td>${p.items_count} item(s)</td>
              <td class="fw-bold">${MediStock.formatCurrency(p.total_amount)}</td>
              <td>${MediStock.statusBadge(p.payment_status)}</td>
              <td class="text-end"><button class="btn btn-sm btn-light border" onclick="viewPoDetail(${p.id})"><i class="bi bi-eye"></i> Details</button></td>
            </tr>
          `
          )
          .join("")
      : `<tr><td colspan="7" class="text-center text-muted py-4">No purchases recorded yet.</td></tr>`;
  }

  window.viewPoDetail = async (id) => {
    const data = await MediStock.apiFetch(`/api/purchases/${id}`);
    const p = data.purchase;
    const rows = (data.items || [])
      .map(
        (it) => `<tr><td>${MediStock.escapeHtml(it.medicine_name)}</td><td>${MediStock.escapeHtml(it.batch_number)}</td><td>${MediStock.escapeHtml(it.expiry_date)}</td><td>${it.quantity}</td><td>${MediStock.formatCurrency(it.unit_cost)}</td><td class="fw-semibold">${MediStock.formatCurrency(it.subtotal)}</td></tr>`
      )
      .join("");
    document.getElementById("poDetailBody").innerHTML = `
      <div class="mb-3"><strong>Invoice:</strong> ${MediStock.escapeHtml(p.invoice_number)} • <strong>Supplier:</strong> ${MediStock.escapeHtml(p.supplier_name)} • <strong>Total:</strong> ${MediStock.formatCurrency(p.total_amount)}</div>
      <div class="table-responsive"><table class="table table-sm ms-table mb-0"><thead><tr><th>Medicine</th><th>Batch</th><th>Expiry</th><th>Qty</th><th>Unit Cost</th><th>Subtotal</th></tr></thead><tbody>${rows}</tbody></table></div>
    `;
    new bootstrap.Modal(document.getElementById("poDetailModal")).show();
  };

  const [medData, supData] = await Promise.all([
    MediStock.apiFetch("/api/medicines"),
    MediStock.apiFetch("/api/suppliers"),
  ]);
  medicinesList = medData.medicines || [];
  (supData.suppliers || []).forEach((s) => {
    if (s.status === "ACTIVE") {
      const opt = document.createElement("option");
      opt.value = s.id;
      opt.textContent = s.name;
      supSelect.appendChild(opt);
    }
  });

  addPoRow();
  document.getElementById("addPoItemBtn").addEventListener("click", addPoRow);

  document.getElementById("purchaseForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const items = [];
    itemsContainer.querySelectorAll(".po-item-row").forEach((row) => {
      items.push({
        medicine_id: row.querySelector(".po-med").value,
        batch_number: row.querySelector(".po-batch").value,
        expiry_date: row.querySelector(".po-expiry").value,
        quantity: row.querySelector(".po-qty").value,
        unit_cost: row.querySelector(".po-cost").value,
      });
    });

    try {
      const res = await MediStock.apiFetch("/api/purchases", {
        method: "POST",
        body: {
          supplier_id: supSelect.value,
          invoice_number: document.getElementById("po_invoice_number").value,
          purchase_date: document.getElementById("po_purchase_date").value,
          payment_status: document.getElementById("po_payment_status").value,
          notes: document.getElementById("po_notes").value,
          items,
        },
      });
      MediStock.showToast(res.message, "success");
      itemsContainer.innerHTML = "";
      addPoRow();
      document.getElementById("po_invoice_number").value = "PO-" + Date.now().toString().slice(-6);
      await MediStock.refreshNotifications();
      await loadPurchases();
    } catch (err) {
      MediStock.showToast(err.message, "danger");
    }
  });

  if (!["admin", "pharmacist"].includes(user.role)) {
    document.getElementById("purchaseForm").querySelector("button[type='submit']").disabled = true;
  }

  await loadPurchases();
}

/* ==================== SALES ==================== */
async function initSalesPage() {
  let medicinesList = [];
  const itemsContainer = document.getElementById("saleItemsContainer");

  function recalcTotal() {
    let total = 0;
    itemsContainer.querySelectorAll(".sale-item-row").forEach((row) => {
      const qty = Number(row.querySelector(".sale-qty").value || 0);
      const price = Number(row.querySelector(".sale-price").value || 0);
      const sub = qty * price;
      row.querySelector(".sale-subtotal").textContent = MediStock.formatCurrency(sub);
      total += sub;
    });
    document.getElementById("saleGrandTotal").textContent = MediStock.formatCurrency(total);
  }

  function addSaleRow() {
    const row = document.createElement("div");
    row.className = "sale-item-row row g-2 align-items-end border rounded p-2 mb-2 bg-light";
    const options = medicinesList
      .map(
        (m) =>
          `<option value="${m.id}" data-price="${m.unit_price}" data-avail="${m.available_stock}">${MediStock.escapeHtml(m.name)} (Avail: ${m.available_stock})</option>`
      )
      .join("");

    row.innerHTML = `
      <div class="col-md-5">
        <label class="form-label small fw-semibold mb-1">Medicine (FEFO Auto-Batch) *</label>
        <select class="form-select form-select-sm sale-med" required><option value="">Select...</option>${options}</select>
      </div>
      <div class="col-md-2">
        <label class="form-label small fw-semibold mb-1">Quantity *</label>
        <input type="number" class="form-control form-control-sm sale-qty" min="1" value="1" required />
      </div>
      <div class="col-md-2">
        <label class="form-label small fw-semibold mb-1">Unit Price *</label>
        <input type="number" step="0.01" min="0.01" class="form-control form-control-sm sale-price" required />
      </div>
      <div class="col-md-3 d-flex justify-content-between align-items-center">
        <div>
          <small class="text-muted d-block">Subtotal</small>
          <span class="fw-bold sale-subtotal">₹0.00</span>
        </div>
        <button type="button" class="btn btn-sm btn-outline-danger sale-remove"><i class="bi bi-x"></i></button>
      </div>
    `;

    row.querySelector(".sale-med").addEventListener("change", (e) => {
      const sel = e.target.options[e.target.selectedIndex];
      if (sel && sel.dataset.price) {
        row.querySelector(".sale-price").value = Number(sel.dataset.price).toFixed(2);
        recalcTotal();
      }
    });
    row.querySelector(".sale-qty").addEventListener("input", recalcTotal);
    row.querySelector(".sale-price").addEventListener("input", recalcTotal);
    row.querySelector(".sale-remove").addEventListener("click", () => {
      if (itemsContainer.querySelectorAll(".sale-item-row").length > 1) {
        row.remove();
        recalcTotal();
      }
    });
    itemsContainer.appendChild(row);
    recalcTotal();
  }

  async function loadSales() {
    const [medRes, salesRes] = await Promise.all([
      MediStock.apiFetch("/api/medicines"),
      MediStock.apiFetch("/api/sales"),
    ]);
    medicinesList = medRes.medicines || [];

    const tbody = document.getElementById("salesHistoryBody");
    const rows = salesRes.sales || [];
    tbody.innerHTML = rows.length
      ? rows
          .map(
            (s) => `
            <tr>
              <td class="fw-semibold text-primary">${MediStock.escapeHtml(s.invoice_number)}</td>
              <td>${MediStock.escapeHtml(s.customer_name)}<br><small class="text-muted">${MediStock.escapeHtml(s.prescription_ref || "Walk-in")}</small></td>
              <td>${MediStock.escapeHtml(s.sale_date)}</td>
              <td><span class="badge bg-light text-dark border">${MediStock.escapeHtml(s.payment_method)}</span></td>
              <td class="fw-bold">${MediStock.formatCurrency(s.total_amount)}</td>
              <td class="text-end"><button class="btn btn-sm btn-light border" onclick="viewSaleDetail(${s.id})"><i class="bi bi-receipt"></i> Invoice</button></td>
            </tr>
          `
          )
          .join("")
      : `<tr><td colspan="6" class="text-center text-muted py-4">No sales recorded yet.</td></tr>`;
  }

  window.viewSaleDetail = async (id) => {
    const data = await MediStock.apiFetch(`/api/sales/${id}`);
    const s = data.sale;
    const rows = (data.items || [])
      .map(
        (it) => `<tr><td>${MediStock.escapeHtml(it.medicine_name)}</td><td>${MediStock.escapeHtml(it.batch_number)}</td><td>${it.quantity}</td><td>${MediStock.formatCurrency(it.unit_price)}</td><td class="fw-semibold">${MediStock.formatCurrency(it.subtotal)}</td></tr>`
      )
      .join("");
    document.getElementById("saleDetailBody").innerHTML = `
      <div class="mb-3"><strong>Invoice:</strong> ${MediStock.escapeHtml(s.invoice_number)} • <strong>Patient/Customer:</strong> ${MediStock.escapeHtml(s.customer_name)} • <strong>Total:</strong> ${MediStock.formatCurrency(s.total_amount)}</div>
      <div class="table-responsive"><table class="table table-sm ms-table mb-0"><thead><tr><th>Medicine</th><th>Batch</th><th>Qty</th><th>Price</th><th>Subtotal</th></tr></thead><tbody>${rows}</tbody></table></div>
    `;
    new bootstrap.Modal(document.getElementById("saleDetailModal")).show();
  };

  await loadSales();
  addSaleRow();
  document.getElementById("addSaleItemBtn").addEventListener("click", addSaleRow);

  document.getElementById("saleForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const items = [];
    itemsContainer.querySelectorAll(".sale-item-row").forEach((row) => {
      items.push({
        medicine_id: row.querySelector(".sale-med").value,
        quantity: row.querySelector(".sale-qty").value,
        unit_price: row.querySelector(".sale-price").value,
      });
    });

    try {
      const res = await MediStock.apiFetch("/api/sales", {
        method: "POST",
        body: {
          customer_name: document.getElementById("sale_customer_name").value,
          customer_phone: document.getElementById("sale_customer_phone").value,
          prescription_ref: document.getElementById("sale_prescription_ref").value,
          payment_method: document.getElementById("sale_payment_method").value,
          notes: document.getElementById("sale_notes").value,
          items,
        },
      });
      MediStock.showToast(`Invoice ${res.invoice_number} created!`, "success");
      document.getElementById("saleForm").reset();
      await MediStock.refreshNotifications();
      await loadSales();
      itemsContainer.innerHTML = "";
      addSaleRow();
    } catch (err) {
      MediStock.showToast(err.message, "danger");
    }
  });
}

/* ==================== SUPPLIERS ==================== */
async function initSuppliersPage(user) {
  const tbody = document.getElementById("suppliersTableBody");
  const searchEl = document.getElementById("supplierSearchInput");
  const modalEl = document.getElementById("supplierModal");
  const modal = new bootstrap.Modal(modalEl);
  let cachedSuppliers = [];

  async function loadSuppliers() {
    const q = searchEl.value.trim();
    const data = await MediStock.apiFetch(`/api/suppliers${q ? `?search=${encodeURIComponent(q)}` : ""}`);
    cachedSuppliers = data.suppliers || [];
    const canModify = ["admin", "pharmacist"].includes(user.role);

    tbody.innerHTML = cachedSuppliers.length
      ? cachedSuppliers
          .map(
            (s) => `
            <tr>
              <td><div class="fw-semibold">${MediStock.escapeHtml(s.name)}</div><small class="text-muted">${MediStock.escapeHtml(s.license_number || "No license")}</small></td>
              <td>${MediStock.escapeHtml(s.contact_person)}</td>
              <td>${MediStock.escapeHtml(s.phone)}<br><small class="text-muted">${MediStock.escapeHtml(s.email || "")}</small></td>
              <td>${s.total_orders} order(s)<br><small class="text-muted">${MediStock.formatCurrency(s.total_purchased)}</small></td>
              <td>${MediStock.statusBadge(s.status)}</td>
              <td class="text-end">
                ${canModify ? `<button class="btn btn-sm btn-outline-primary me-1" onclick="editSupplier(${s.id})"><i class="bi bi-pencil"></i></button>` : ""}
                ${user.role === "admin" ? `<button class="btn btn-sm btn-outline-danger" onclick="deleteSupplier(${s.id})"><i class="bi bi-trash"></i></button>` : ""}
              </td>
            </tr>
          `
          )
          .join("")
      : `<tr><td colspan="6" class="text-center text-muted py-4">No suppliers found.</td></tr>`;
  }

  document.getElementById("addSupplierBtn").addEventListener("click", () => {
    document.getElementById("supplierModalTitle").textContent = "Add New Supplier";
    document.getElementById("supplierForm").reset();
    document.getElementById("sup_id").value = "";
    modal.show();
  });

  window.editSupplier = (id) => {
    const s = cachedSuppliers.find((x) => x.id === id);
    if (!s) return;
    document.getElementById("supplierModalTitle").textContent = `Edit Supplier: ${s.name}`;
    document.getElementById("sup_id").value = s.id;
    document.getElementById("sup_name").value = s.name;
    document.getElementById("sup_contact").value = s.contact_person;
    document.getElementById("sup_phone").value = s.phone;
    document.getElementById("sup_email").value = s.email || "";
    document.getElementById("sup_license").value = s.license_number || "";
    document.getElementById("sup_address").value = s.address || "";
    document.getElementById("sup_status").value = s.status || "ACTIVE";
    modal.show();
  };

  window.deleteSupplier = async (id) => {
    if (!confirm("Delete or deactivate this supplier?")) return;
    try {
      const res = await MediStock.apiFetch(`/api/suppliers/${id}`, { method: "DELETE" });
      MediStock.showToast(res.message, "success");
      await loadSuppliers();
    } catch (err) {
      MediStock.showToast(err.message, "danger");
    }
  };

  document.getElementById("supplierForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const id = document.getElementById("sup_id").value;
    const payload = {
      name: document.getElementById("sup_name").value,
      contact_person: document.getElementById("sup_contact").value,
      phone: document.getElementById("sup_phone").value,
      email: document.getElementById("sup_email").value,
      license_number: document.getElementById("sup_license").value,
      address: document.getElementById("sup_address").value,
      status: document.getElementById("sup_status").value,
    };

    try {
      const res = await MediStock.apiFetch(id ? `/api/suppliers/${id}` : "/api/suppliers", {
        method: id ? "PUT" : "POST",
        body: payload,
      });
      MediStock.showToast(res.message, "success");
      modal.hide();
      await loadSuppliers();
    } catch (err) {
      MediStock.showToast(err.message, "danger");
    }
  });

  let t = null;
  searchEl.addEventListener("input", () => {
    clearTimeout(t);
    t = setTimeout(loadSuppliers, 250);
  });

  await loadSuppliers();
}

/* ==================== ALERTS ==================== */
async function initAlertsPage() {
  const statusEl = document.getElementById("alertStatusFilter");
  const typeEl = document.getElementById("alertTypeFilter");
  const tbody = document.getElementById("alertsTableBody");

  async function loadAlerts() {
    const params = new URLSearchParams({ status: statusEl.value, type: typeEl.value });
    const data = await MediStock.apiFetch(`/api/alerts?${params.toString()}`);
    const s = data.summary || {};

    document.getElementById("alertActiveCount").textContent = s.active_count || 0;
    document.getElementById("alertCriticalCount").textContent = s.critical_count || 0;
    document.getElementById("alertStockCount").textContent = s.stock_alert_count || 0;
    document.getElementById("alertExpiryCount").textContent = s.expiry_alert_count || 0;

    const alerts = data.alerts || [];
    if (!alerts.length) {
      tbody.innerHTML = `<tr><td colspan="6" class="text-center text-muted py-5">No alerts match the selected filter.</td></tr>`;
      return;
    }

    tbody.innerHTML = alerts
      .map(
        (a) => `
        <tr>
          <td>${MediStock.statusBadge(a.severity)}<br><small class="text-muted">${MediStock.escapeHtml(a.alert_type)}</small></td>
          <td>
            <div class="fw-semibold text-dark">${MediStock.escapeHtml(a.title)}</div>
            <small class="text-muted">${MediStock.escapeHtml(a.message)}</small>
          </td>
          <td>${MediStock.escapeHtml(a.medicine_name)}${a.batch_number ? `<br><small class="text-muted">Batch: ${MediStock.escapeHtml(a.batch_number)}</small>` : ""}</td>
          <td>${MediStock.statusBadge(a.status)}</td>
          <td><small class="text-muted">${MediStock.escapeHtml(a.created_at)}</small></td>
          <td class="text-end text-nowrap">
            ${
              a.status !== "RESOLVED"
                ? `
                  ${a.status === "ACTIVE" ? `<button class="btn btn-sm btn-outline-primary me-1" onclick="ackAlert(${a.id})" title="Acknowledge"><i class="bi bi-eye"></i></button>` : ""}
                  <button class="btn btn-sm btn-outline-success me-1" onclick="resolveAlert(${a.id})" title="Mark Resolved"><i class="bi bi-check2"></i></button>
                  <button class="btn btn-sm btn-outline-info" onclick="notifySns(${a.id})" title="Send AWS SNS Alert"><i class="bi bi-cloud-arrow-up"></i> SNS</button>
                `
                : `<small class="text-muted">Resolved ${MediStock.escapeHtml((a.resolved_at || "").slice(0, 10))}</small>`
            }
          </td>
        </tr>
      `
      )
      .join("");
  }

  window.ackAlert = async (id) => {
    try {
      await MediStock.apiFetch(`/api/alerts/${id}/acknowledge`, { method: "POST" });
      MediStock.showToast("Alert acknowledged.", "info");
      await loadAlerts();
    } catch (err) {
      MediStock.showToast(err.message, "danger");
    }
  };

  window.resolveAlert = async (id) => {
    try {
      await MediStock.apiFetch(`/api/alerts/${id}/resolve`, { method: "POST" });
      MediStock.showToast("Alert resolved.", "success");
      await MediStock.refreshNotifications();
      await loadAlerts();
    } catch (err) {
      MediStock.showToast(err.message, "danger");
    }
  };

  window.notifySns = async (id) => {
    try {
      const res = await MediStock.apiFetch(`/api/alerts/${id}/notify`, { method: "POST" });
      const msg = res.sns.delivered
        ? `Sent via AWS SNS (MessageId: ${res.sns.message_id})`
        : res.sns.simulated
        ? `AWS SNS Simulated: ${res.sns.reason}`
        : `SNS Error: ${res.sns.error}`;
      MediStock.showToast(msg, res.sns.delivered ? "success" : "info");
    } catch (err) {
      MediStock.showToast(err.message, "danger");
    }
  };

  document.getElementById("scanAlertsBtn").addEventListener("click", async () => {
    const res = await MediStock.apiFetch("/api/alerts/scan", { method: "POST" });
    MediStock.showToast(
      `Scan complete: ${res.summary.created} created, ${res.summary.resolved} resolved.`,
      "info"
    );
    await MediStock.refreshNotifications();
    await loadAlerts();
  });

  statusEl.addEventListener("change", loadAlerts);
  typeEl.addEventListener("change", loadAlerts);
  window.addEventListener("medistock:scanned", loadAlerts);
  await loadAlerts();
}
