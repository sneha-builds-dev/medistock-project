/**
 * MediStock — Shared Frontend Core (script.js)
 * Handles authentication, CSRF tokens, unified layout shell (sidebar + topbar),
 * notification panel, toast alerts, and formatting utilities.
 */

window.MediStock = (() => {
  let csrfToken = "";
  let currentUser = null;

  const NAV_ITEMS = [
    { section: "Overview" },
    { id: "dashboard", label: "Dashboard", href: "/dashboard.html", icon: "bi-speedometer2" },
    { id: "alerts", label: "Alerts & Monitor", href: "/alerts.html", icon: "bi-bell-fill", badgeId: "sidebarAlertBadge" },

    { section: "Catalog & Stock" },
    { id: "medicines", label: "Medicines", href: "/medicines.html", icon: "bi-capsule-pill" },
    { id: "add_medicine", label: "Add Medicine", href: "/add_medicine.html", icon: "bi-plus-circle" },
    { id: "inventory", label: "Batch Inventory", href: "/inventory.html", icon: "bi-boxes" },

    { section: "Operations" },
    { id: "purchases", label: "Purchases (Stock-In)", href: "/purchases.html", icon: "bi-cart-plus" },
    { id: "sales", label: "Sales (Dispense)", href: "/sales.html", icon: "bi-receipt" },
    { id: "suppliers", label: "Suppliers", href: "/suppliers.html", icon: "bi-truck" },

    { section: "Analytics & Cloud" },
    { id: "reports", label: "Reports & AWS S3", href: "/reports.html", icon: "bi-file-earmark-bar-graph" },
  ];

  function escapeHtml(str) {
    if (str === null || str === undefined) return "";
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function formatCurrency(val) {
    const num = Number(val || 0);
    return "₹" + num.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }

  function formatNumber(val) {
    return Number(val || 0).toLocaleString("en-IN");
  }

  async function ensureCsrf() {
    if (csrfToken) return csrfToken;
    const res = await fetch("/api/auth/csrf", { credentials: "same-origin" });
    const data = await res.json();
    csrfToken = data.csrf_token || "";
    return csrfToken;
  }

  async function apiFetch(url, options = {}) {
    const method = (options.method || "GET").toUpperCase();
    const headers = Object.assign({ Accept: "application/json" }, options.headers || {});

    if (["POST", "PUT", "PATCH", "DELETE"].includes(method)) {
      await ensureCsrf();
      headers["X-CSRF-Token"] = csrfToken;
      if (options.body && !(options.body instanceof FormData)) {
        headers["Content-Type"] = "application/json";
      }
    }

    const res = await fetch(url, {
      method,
      headers,
      credentials: "same-origin",
      body: options.body && typeof options.body === "object" && !(options.body instanceof FormData)
        ? JSON.stringify(options.body)
        : options.body,
    });

    if (res.status === 401 && !options.skipAuthRedirect) {
      window.location.href = "/login.html";
      throw new Error("Authentication required.");
    }

    const contentType = res.headers.get("content-type") || "";
    const payload = contentType.includes("application/json") ? await res.json() : await res.text();

    if (payload && typeof payload === "object" && payload.csrf_token) {
      csrfToken = payload.csrf_token;
    }

    if (!res.ok) {
      const msg = (payload && payload.error) || `Request failed (${res.status})`;
      throw new Error(msg);
    }
    return payload;
  }

  function showToast(message, type = "success") {
    let container = document.getElementById("msToastContainer");
    if (!container) {
      container = document.createElement("div");
      container.id = "msToastContainer";
      container.className = "toast-container position-fixed bottom-0 end-0 p-3";
      container.style.zIndex = "1090";
      document.body.appendChild(container);
    }

    const colorClass =
      type === "danger"
        ? "text-bg-danger"
        : type === "warning"
        ? "text-bg-warning"
        : type === "info"
        ? "text-bg-primary"
        : "text-bg-success";

    const toastEl = document.createElement("div");
    toastEl.className = `toast align-items-center ${colorClass} border-0 shadow`;
    toastEl.setAttribute("role", "alert");
    toastEl.innerHTML = `
      <div class="d-flex">
        <div class="toast-body fw-medium">${escapeHtml(message)}</div>
        <button type="button" class="btn-close btn-close-white me-2 m-auto" data-bs-dismiss="toast"></button>
      </div>
    `;
    container.appendChild(toastEl);
    const bsToast = new bootstrap.Toast(toastEl, { delay: 3800 });
    bsToast.show();
    toastEl.addEventListener("hidden.bs.toast", () => toastEl.remove());
  }

  function statusBadge(status) {
    const map = {
      IN_STOCK: ["ms-badge-success", "bi-check-circle-fill", "In Stock"],
      HEALTHY: ["ms-badge-success", "bi-check-circle-fill", "Healthy"],
      ACTIVE: ["ms-badge-success", "bi-check-circle-fill", "Active"],
      PAID: ["ms-badge-success", "bi-check-circle-fill", "Paid"],
      LOW_STOCK: ["ms-badge-warning", "bi-exclamation-triangle-fill", "Low Stock"],
      EXPIRING_SOON: ["ms-badge-warning", "bi-clock-history", "Expiring Soon"],
      ACKNOWLEDGED: ["ms-badge-info", "bi-eye-fill", "Acknowledged"],
      RESOLVED: ["ms-badge-success", "bi-check2-all", "Resolved"],
      OUT_OF_STOCK: ["ms-badge-danger", "bi-x-octagon-fill", "Out of Stock"],
      EXPIRED: ["ms-badge-danger", "bi-calendar-x-fill", "Expired"],
      DEPLETED: ["ms-badge-muted", "bi-dash-circle", "Depleted"],
      QUARANTINE: ["ms-badge-danger", "bi-shield-exclamation", "Quarantine"],
      INACTIVE: ["ms-badge-muted", "bi-pause-circle", "Inactive"],
      CRITICAL: ["ms-badge-danger", "bi-fire", "Critical"],
      HIGH: ["ms-badge-warning", "bi-exclamation-circle-fill", "High"],
      MEDIUM: ["ms-badge-info", "bi-info-circle-fill", "Medium"],
    };
    const [cls, icon, label] = map[status] || ["ms-badge-muted", "bi-dot", status || "Unknown"];
    return `<span class="ms-badge ${cls}"><i class="bi ${icon}"></i>${escapeHtml(label)}</span>`;
  }

  function renderLayoutShell(activePageId, pageTitle, pageSubtitle) {
    const sidebarHost = document.getElementById("appSidebar");
    const topbarHost = document.getElementById("appTopbar");

    if (sidebarHost) {
      const navHtml = NAV_ITEMS.map((item) => {
        if (item.section) {
          return `<div class="ms-nav-section">${escapeHtml(item.section)}</div>`;
        }
        const activeCls = item.id === activePageId ? "active" : "";
        const badge = item.badgeId
          ? `<span id="${item.badgeId}" class="ms-nav-badge bg-danger text-white d-none">0</span>`
          : "";
        return `
          <a href="${item.href}" class="ms-nav-link ${activeCls}">
            <i class="bi ${item.icon}"></i>
            <span>${escapeHtml(item.label)}</span>
            ${badge}
          </a>
        `;
      }).join("");

      sidebarHost.innerHTML = `
        <a href="/dashboard.html" class="ms-sidebar-brand">
          <span class="ms-brand-icon"><i class="bi bi-heart-pulse-fill"></i></span>
          <div>
            <div class="fw-bold fs-5 lh-1">MediStock</div>
            <small class="text-white-50" style="font-size: 0.72rem;">Cloud Pharmacy IMS</small>
          </div>
        </a>
        <nav class="ms-sidebar-nav">${navHtml}</nav>
        <div class="ms-sidebar-footer">
          <div class="d-flex align-items-center justify-content-between">
            <span><i class="bi bi-cloud-check me-1"></i>AWS Cloud Ready</span>
            <span class="badge bg-primary-subtle text-primary-emphasis" id="sidebarDbBadge">SQLite</span>
          </div>
        </div>
      `;
    }

    if (topbarHost) {
      topbarHost.innerHTML = `
        <div class="d-flex align-items-center gap-3">
          <button class="btn btn-light border d-lg-none" id="mobileSidebarToggle" aria-label="Toggle navigation">
            <i class="bi bi-list fs-5"></i>
          </button>
          <div>
            <h5 class="mb-0 fw-bold text-dark">${escapeHtml(pageTitle || "MediStock")}</h5>
            <small class="text-muted d-none d-sm-block">${escapeHtml(pageSubtitle || "")}</small>
          </div>
        </div>

        <div class="d-flex align-items-center gap-2 gap-sm-3">
          <a href="/inventory.html" class="btn btn-sm btn-outline-primary d-none d-md-inline-flex align-items-center gap-1">
            <i class="bi bi-shield-check"></i> Stock Monitor
          </a>

          <div class="dropdown">
            <button class="btn btn-light border position-relative rounded-circle p-2" style="width:40px;height:40px;"
                    data-bs-toggle="dropdown" aria-expanded="false" id="notifBellBtn" title="Stock & Expiry Alerts">
              <i class="bi bi-bell fs-6 text-primary"></i>
              <span id="topbarAlertCount" class="position-absolute top-0 start-100 translate-middle badge rounded-pill bg-danger d-none">0</span>
            </button>
            <div class="dropdown-menu dropdown-menu-end ms-notif-menu">
              <div class="p-3 bg-primary-subtle d-flex justify-content-between align-items-center border-bottom">
                <span class="fw-bold text-primary-emphasis"><i class="bi bi-bell-fill me-1"></i>Active Alerts</span>
                <a href="/alerts.html" class="small fw-semibold text-decoration-none">View All</a>
              </div>
              <div class="ms-notif-list" id="topbarNotifList">
                <div class="p-3 text-center text-muted small">Loading alerts...</div>
              </div>
              <div class="p-2 bg-light border-top text-center">
                <button class="btn btn-sm btn-primary w-100" id="topbarScanBtn">
                  <i class="bi bi-arrow-repeat me-1"></i>Run Automated Scan
                </button>
              </div>
            </div>
          </div>

          <div class="dropdown">
            <button class="btn btn-light border d-flex align-items-center gap-2 rounded-pill px-3 py-1" data-bs-toggle="dropdown">
              <span class="bg-primary text-white rounded-circle d-inline-flex align-items-center justify-content-center fw-bold"
                    style="width:28px;height:28px;font-size:0.8rem;" id="userAvatarInitials">MS</span>
              <span class="d-none d-md-inline text-start lh-sm">
                <span class="d-block fw-semibold small" id="topbarUserName">Loading...</span>
                <span class="d-block text-muted" style="font-size:0.7rem;" id="topbarUserRole">User</span>
              </span>
              <i class="bi bi-chevron-down small text-muted"></i>
            </button>
            <ul class="dropdown-menu dropdown-menu-end shadow-sm border">
              <li class="px-3 py-2 border-bottom">
                <div class="fw-semibold small" id="dropdownUserName">-</div>
                <div class="text-muted small" id="dropdownUserEmail">-</div>
              </li>
              <li><a class="dropdown-item py-2" href="/reports.html"><i class="bi bi-cloud-upload me-2 text-primary"></i>AWS S3 Reports</a></li>
              <li><a class="dropdown-item py-2" href="/alerts.html"><i class="bi bi-exclamation-triangle me-2 text-warning"></i>Alert Center</a></li>
              <li><hr class="dropdown-divider"></li>
              <li><button class="dropdown-item py-2 text-danger" id="logoutBtn"><i class="bi bi-box-arrow-right me-2"></i>Sign Out</button></li>
            </ul>
          </div>
        </div>
      `;
    }

    // Mobile drawer backdrop
    let backdrop = document.getElementById("sidebarBackdrop");
    if (!backdrop && sidebarHost) {
      backdrop = document.createElement("div");
      backdrop.id = "sidebarBackdrop";
      backdrop.className = "ms-sidebar-backdrop";
      document.body.appendChild(backdrop);

      const toggleBtn = document.getElementById("mobileSidebarToggle");
      if (toggleBtn) {
        toggleBtn.addEventListener("click", () => {
          sidebarHost.classList.toggle("open");
          backdrop.classList.toggle("show");
        });
      }
      backdrop.addEventListener("click", () => {
        sidebarHost.classList.remove("open");
        backdrop.classList.remove("show");
      });
    }
  }

  async function refreshNotifications() {
    try {
      const data = await apiFetch("/api/alerts?status=ACTIVE_ALL");
      const activeCount = data.summary?.active_count || 0;

      const topBadge = document.getElementById("topbarAlertCount");
      const sideBadge = document.getElementById("sidebarAlertBadge");
      [topBadge, sideBadge].forEach((el) => {
        if (!el) return;
        el.textContent = activeCount > 99 ? "99+" : String(activeCount);
        el.classList.toggle("d-none", activeCount === 0);
      });

      const listEl = document.getElementById("topbarNotifList");
      if (listEl) {
        const items = (data.alerts || []).slice(0, 6);
        if (!items.length) {
          listEl.innerHTML = `<div class="p-4 text-center text-muted small"><i class="bi bi-check-circle text-success fs-4 d-block mb-1"></i>All stock & expiry levels healthy!</div>`;
        } else {
          listEl.innerHTML = items
            .map(
              (a) => `
              <a href="/alerts.html" class="ms-notif-item">
                <div class="d-flex justify-content-between align-items-center mb-1">
                  ${statusBadge(a.severity)}
                  <small class="text-muted">${escapeHtml((a.created_at || "").slice(0, 10))}</small>
                </div>
                <div class="fw-semibold small text-dark">${escapeHtml(a.title)}</div>
                <div class="text-muted" style="font-size:0.76rem;">${escapeHtml(a.message)}</div>
              </a>
            `
            )
            .join("");
        }
      }
    } catch {
      // Ignore silent refresh error
    }
  }

  async function initProtectedPage(activePageId, pageTitle, pageSubtitle) {
    renderLayoutShell(activePageId, pageTitle, pageSubtitle);

    const auth = await apiFetch("/api/auth/me", { skipAuthRedirect: true });
    csrfToken = auth.csrf_token || "";
    if (!auth.authenticated || !auth.user) {
      window.location.href = "/login.html";
      return null;
    }
    currentUser = auth.user;

    const initials = (currentUser.full_name || "MS")
      .split(" ")
      .map((p) => p[0])
      .join("")
      .slice(0, 2)
      .toUpperCase();

    const setEl = (id, text) => {
      const el = document.getElementById(id);
      if (el) el.textContent = text;
    };
    setEl("userAvatarInitials", initials);
    setEl("topbarUserName", currentUser.full_name);
    setEl("topbarUserRole", currentUser.role.toUpperCase());
    setEl("dropdownUserName", currentUser.full_name);
    setEl("dropdownUserEmail", currentUser.email);

    const logoutBtn = document.getElementById("logoutBtn");
    if (logoutBtn) {
      logoutBtn.addEventListener("click", async () => {
        try {
          await apiFetch("/api/auth/logout", { method: "POST" });
          window.location.href = "/login.html";
        } catch (err) {
          showToast(err.message, "danger");
        }
      });
    }

    const topScanBtn = document.getElementById("topbarScanBtn");
    if (topScanBtn) {
      topScanBtn.addEventListener("click", async () => {
        topScanBtn.disabled = true;
        try {
          const res = await apiFetch("/api/alerts/scan", { method: "POST" });
          showToast(
            `Scan done: ${res.summary.created} new, ${res.summary.resolved} resolved (${res.summary.active_total} active).`,
            "info"
          );
          await refreshNotifications();
          window.dispatchEvent(new CustomEvent("medistock:scanned"));
        } catch (err) {
          showToast(err.message, "danger");
        } finally {
          topScanBtn.disabled = false;
        }
      });
    }

    // Update DB badge
    apiFetch("/api/aws/status")
      .then((aws) => {
        const badge = document.getElementById("sidebarDbBadge");
        if (badge) {
          badge.textContent = aws.db_engine === "mysql" ? "AWS RDS" : "SQLite";
        }
      })
      .catch(() => {});

    await refreshNotifications();
    return currentUser;
  }

  return {
    initProtectedPage,
    refreshNotifications,
    apiFetch,
    ensureCsrf,
    showToast,
    statusBadge,
    escapeHtml,
    formatCurrency,
    formatNumber,
    getUser: () => currentUser,
  };
})();
