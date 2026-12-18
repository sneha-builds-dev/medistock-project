/**
 * MediStock — Medicines Controller (medicines.js)
 * Powers medicines.html, add_medicine.html, and edit_medicine.html
 */

document.addEventListener("DOMContentLoaded", async () => {
  const page = document.body.dataset.page;

  if (page === "medicines") {
    const user = await MediStock.initProtectedPage(
      "medicines",
      "Medicine Catalog",
      "Search, filter, inspect, and manage registered pharmaceutical items"
    );
    if (!user) return;
    await initMedicinesList(user);
  } else if (page === "add_medicine") {
    const user = await MediStock.initProtectedPage(
      "add_medicine",
      "Add New Medicine",
      "Register a medicine and optionally add its opening inventory batch"
    );
    if (!user) return;
    await initAddMedicine();
  } else if (page === "edit_medicine") {
    const user = await MediStock.initProtectedPage(
      "medicines",
      "Edit Medicine",
      "Update medicine specifications, pricing, and reorder thresholds"
    );
    if (!user) return;
    await initEditMedicine();
  }
});

async function initMedicinesList(user) {
  const searchEl = document.getElementById("medSearchInput");
  const catEl = document.getElementById("medCategoryFilter");
  const statusEl = document.getElementById("medStatusFilter");
  const tbody = document.getElementById("medicinesTableBody");
  const countLabel = document.getElementById("medCountLabel");
  let categoriesLoaded = false;

  async function fetchMedicines() {
    const params = new URLSearchParams();
    if (searchEl.value.trim()) params.set("search", searchEl.value.trim());
    if (catEl.value && catEl.value !== "all") params.set("category", catEl.value);
    if (statusEl.value && statusEl.value !== "ALL") params.set("status", statusEl.value);

    try {
      const data = await MediStock.apiFetch(`/api/medicines?${params.toString()}`);
      if (!categoriesLoaded) {
        (data.categories || []).forEach((c) => {
          const opt = document.createElement("option");
          opt.value = c;
          opt.textContent = c;
          catEl.appendChild(opt);
        });
        categoriesLoaded = true;
      }

      const list = data.medicines || [];
      countLabel.textContent = `${list.length} medicine(s) shown`;

      if (!list.length) {
        tbody.innerHTML = `<tr><td colspan="8" class="text-center py-5 text-muted">No medicines match your current filters.</td></tr>`;
        return;
      }

      const canEdit = ["admin", "pharmacist"].includes(user.role);
      const canDelete = user.role === "admin";

      tbody.innerHTML = list
        .map(
          (m) => `
          <tr>
            <td>
              <div class="fw-semibold text-dark">${MediStock.escapeHtml(m.name)}</div>
              <small class="text-muted">${MediStock.escapeHtml(m.generic_name)} • ${MediStock.escapeHtml(m.dosage_form)}</small>
            </td>
            <td><span class="badge bg-primary-subtle text-primary-emphasis">${MediStock.escapeHtml(m.category)}</span></td>
            <td>${MediStock.escapeHtml(m.manufacturer)}</td>
            <td class="fw-semibold">${MediStock.formatCurrency(m.unit_price)}<br><small class="text-muted fw-normal">per ${MediStock.escapeHtml(m.unit)}</small></td>
            <td>
              <span class="fw-bold ${m.available_stock <= m.min_stock_level ? "text-danger" : "text-dark"}">${MediStock.formatNumber(m.available_stock)}</span>
              <small class="text-muted"> / min ${m.min_stock_level}</small>
            </td>
            <td>${m.nearest_expiry ? MediStock.escapeHtml(m.nearest_expiry) : '<span class="text-muted">N/A</span>'}</td>
            <td>${MediStock.statusBadge(m.stock_status)}</td>
            <td class="text-end text-nowrap">
              <button class="btn btn-sm btn-light border me-1" onclick="viewMedicineDetail(${m.id})" title="View Batches">
                <i class="bi bi-eye"></i>
              </button>
              ${
                canEdit
                  ? `<a href="/edit_medicine.html?id=${m.id}" class="btn btn-sm btn-outline-primary me-1" title="Edit"><i class="bi bi-pencil"></i></a>`
                  : ""
              }
              ${
                canDelete
                  ? `<button class="btn btn-sm btn-outline-danger" onclick="deleteMedicine(${m.id}, '${MediStock.escapeHtml(m.name).replace(/'/g, "\\'")}')" title="Archive"><i class="bi bi-trash"></i></button>`
                  : ""
              }
            </td>
          </tr>
        `
        )
        .join("");
    } catch (err) {
      MediStock.showToast(err.message, "danger");
    }
  }

  let debounceTimer = null;
  searchEl.addEventListener("input", () => {
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(fetchMedicines, 250);
  });
  catEl.addEventListener("change", fetchMedicines);
  statusEl.addEventListener("change", fetchMedicines);

  window.viewMedicineDetail = async (id) => {
    try {
      const data = await MediStock.apiFetch(`/api/medicines/${id}`);
      const m = data.medicine;
      document.getElementById("medDetailTitle").textContent = `${m.name} (${m.generic_name})`;
      const batchRows = (data.batches || []).length
        ? data.batches
            .map(
              (b) => `
              <tr>
                <td class="fw-semibold">${MediStock.escapeHtml(b.batch_number)}</td>
                <td>${MediStock.escapeHtml(b.expiry_date)}</td>
                <td>${MediStock.formatNumber(b.quantity)}</td>
                <td>${MediStock.formatCurrency(b.selling_price)}</td>
                <td>${MediStock.escapeHtml(b.rack_location || "-")}</td>
                <td>${MediStock.statusBadge(b.status)}</td>
              </tr>
            `
            )
            .join("")
        : `<tr><td colspan="6" class="text-center text-muted py-3">No batches recorded yet.</td></tr>`;

      document.getElementById("medDetailBody").innerHTML = `
        <div class="row g-3 mb-3">
          <div class="col-md-6"><strong>Category:</strong> ${MediStock.escapeHtml(m.category)}</div>
          <div class="col-md-6"><strong>Manufacturer:</strong> ${MediStock.escapeHtml(m.manufacturer)}</div>
          <div class="col-md-6"><strong>Storage:</strong> ${MediStock.escapeHtml(m.storage_condition)}</div>
          <div class="col-md-6"><strong>Min Stock / Reorder:</strong> ${m.min_stock_level} / ${m.reorder_quantity} ${MediStock.escapeHtml(m.unit)}</div>
          <div class="col-12"><strong>Description:</strong> ${MediStock.escapeHtml(m.description || "—")}</div>
        </div>
        <h6 class="fw-bold mb-2">Batch-Wise Stock Breakdown</h6>
        <div class="table-responsive">
          <table class="table table-sm ms-table mb-0">
            <thead><tr><th>Batch</th><th>Expiry</th><th>Qty</th><th>Price</th><th>Rack</th><th>Status</th></tr></thead>
            <tbody>${batchRows}</tbody>
          </table>
        </div>
      `;
      new bootstrap.Modal(document.getElementById("medDetailModal")).show();
    } catch (err) {
      MediStock.showToast(err.message, "danger");
    }
  };

  window.deleteMedicine = async (id, name) => {
    if (!confirm(`Archive medicine "${name}"? Existing historical transactions remain preserved.`)) return;
    try {
      const res = await MediStock.apiFetch(`/api/medicines/${id}`, { method: "DELETE" });
      MediStock.showToast(res.message, "success");
      await MediStock.refreshNotifications();
      await fetchMedicines();
    } catch (err) {
      MediStock.showToast(err.message, "danger");
    }
  };

  await fetchMedicines();
}

async function initAddMedicine() {
  const form = document.getElementById("addMedicineForm");
  const toggleBatch = document.getElementById("enableInitialBatch");
  const batchSection = document.getElementById("initialBatchSection");
  const supplierSelect = document.getElementById("initial_supplier_id");

  try {
    const supData = await MediStock.apiFetch("/api/suppliers");
    (supData.suppliers || []).forEach((s) => {
      if (s.status === "ACTIVE") {
        const opt = document.createElement("option");
        opt.value = s.id;
        opt.textContent = s.name;
        supplierSelect.appendChild(opt);
      }
    });
  } catch {
    // Ignore supplier load error
  }

  toggleBatch.addEventListener("change", () => {
    batchSection.classList.toggle("d-none", !toggleBatch.checked);
    ["initial_batch_number", "initial_quantity", "initial_expiry_date"].forEach((id) => {
      const el = document.getElementById(id);
      if (el) el.required = toggleBatch.checked;
    });
  });

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const alertBox = document.getElementById("addMedAlertBox");
    alertBox.classList.add("d-none");

    const payload = {
      name: document.getElementById("name").value,
      generic_name: document.getElementById("generic_name").value,
      category: document.getElementById("category").value,
      manufacturer: document.getElementById("manufacturer").value,
      dosage_form: document.getElementById("dosage_form").value,
      unit: document.getElementById("unit").value,
      unit_price: document.getElementById("unit_price").value,
      min_stock_level: document.getElementById("min_stock_level").value,
      reorder_quantity: document.getElementById("reorder_quantity").value,
      storage_condition: document.getElementById("storage_condition").value,
      description: document.getElementById("description").value,
      requires_prescription: document.getElementById("requires_prescription").checked,
    };

    if (toggleBatch.checked) {
      payload.initial_batch_number = document.getElementById("initial_batch_number").value;
      payload.initial_quantity = document.getElementById("initial_quantity").value;
      payload.initial_expiry_date = document.getElementById("initial_expiry_date").value;
      payload.initial_manufacture_date = document.getElementById("initial_manufacture_date").value;
      payload.initial_cost_price = document.getElementById("initial_cost_price").value;
      payload.initial_supplier_id = supplierSelect.value || null;
      payload.rack_location = document.getElementById("rack_location").value;
    }

    try {
      const res = await MediStock.apiFetch("/api/medicines", { method: "POST", body: payload });
      MediStock.showToast(res.message, "success");
      setTimeout(() => {
        window.location.href = "/medicines.html";
      }, 650);
    } catch (err) {
      alertBox.textContent = err.message;
      alertBox.classList.remove("d-none");
    }
  });
}

async function initEditMedicine() {
  const params = new URLSearchParams(window.location.search);
  const medId = params.get("id");
  if (!medId) {
    window.location.href = "/medicines.html";
    return;
  }

  const form = document.getElementById("editMedicineForm");
  const loadingEl = document.getElementById("editMedLoading");

  try {
    const data = await MediStock.apiFetch(`/api/medicines/${medId}`);
    const m = data.medicine;

    document.getElementById("editMedTitle").textContent = `Edit: ${m.name}`;
    document.getElementById("name").value = m.name || "";
    document.getElementById("generic_name").value = m.generic_name || "";
    document.getElementById("category").value = m.category || "";
    document.getElementById("manufacturer").value = m.manufacturer || "";
    document.getElementById("dosage_form").value = m.dosage_form || "Tablet";
    document.getElementById("unit").value = m.unit || "Strip";
    document.getElementById("unit_price").value = m.unit_price || 0;
    document.getElementById("min_stock_level").value = m.min_stock_level || 0;
    document.getElementById("reorder_quantity").value = m.reorder_quantity || 1;
    document.getElementById("storage_condition").value = m.storage_condition || "";
    document.getElementById("description").value = m.description || "";
    document.getElementById("requires_prescription").checked = Boolean(m.requires_prescription);

    const batchesBody = document.getElementById("editMedBatchesBody");
    const batches = data.batches || [];
    batchesBody.innerHTML = batches.length
      ? batches
          .map(
            (b) => `
            <tr>
              <td class="fw-semibold">${MediStock.escapeHtml(b.batch_number)}</td>
              <td>${MediStock.escapeHtml(b.expiry_date)}</td>
              <td>${MediStock.formatNumber(b.quantity)}</td>
              <td>${MediStock.escapeHtml(b.rack_location || "-")}</td>
              <td>${MediStock.statusBadge(b.status)}</td>
            </tr>
          `
          )
          .join("")
      : `<tr><td colspan="5" class="text-center text-muted py-3">No batches found for this medicine.</td></tr>`;

    loadingEl.classList.add("d-none");
    form.classList.remove("d-none");
  } catch (err) {
    MediStock.showToast(err.message, "danger");
    return;
  }

  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      name: document.getElementById("name").value,
      generic_name: document.getElementById("generic_name").value,
      category: document.getElementById("category").value,
      manufacturer: document.getElementById("manufacturer").value,
      dosage_form: document.getElementById("dosage_form").value,
      unit: document.getElementById("unit").value,
      unit_price: document.getElementById("unit_price").value,
      min_stock_level: document.getElementById("min_stock_level").value,
      reorder_quantity: document.getElementById("reorder_quantity").value,
      storage_condition: document.getElementById("storage_condition").value,
      description: document.getElementById("description").value,
      requires_prescription: document.getElementById("requires_prescription").checked,
    };

    try {
      const res = await MediStock.apiFetch(`/api/medicines/${medId}`, { method: "PUT", body: payload });
      MediStock.showToast(res.message, "success");
      setTimeout(() => {
        window.location.href = "/medicines.html";
      }, 650);
    } catch (err) {
      MediStock.showToast(err.message, "danger");
    }
  });
}
