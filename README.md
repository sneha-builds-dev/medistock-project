# MediStock: Cloud-Based Medical Inventory Management and Automated Stock Monitoring System Using Flask and AWS

A complete full-stack BTech engineering project designed for hospitals, pharmacies, and medical supply chains. It features a **single-file Flask backend (`file.py`)**, a **modular HTML5 / CSS3 / Bootstrap 5 / JavaScript frontend**, **batch-wise inventory & FEFO dispensing**, **automated low-stock & expiry monitoring**, and **AWS Cloud integration (RDS MySQL, S3, SNS)**.

---

## 1. Architecture & Folder Structure

```text
MediStock/
├── file.py                 # Single-file Flask backend (all routes, models, auth, monitoring, AWS)
├── requirements.txt        # Python dependencies
├── .env                    # Environment configuration (SQLite/RDS, Secret Key, AWS S3/SNS)
├── .gitignore              # Ignored files (.env, *.db, .venv, __pycache__)
├── frontend/
│   ├── index.html          # Landing page & live system status
│   ├── login.html          # Sign-in & staff registration portal
│   ├── dashboard.html      # KPI summary cards, Chart.js analytics, alerts & movements
│   ├── medicines.html      # Medicine catalog with live search & filters
│   ├── add_medicine.html   # Add medicine + optional opening batch
│   ├── edit_medicine.html  # Edit medicine & inspect batches
│   ├── inventory.html      # Batch-wise stock monitoring, adjustments & audit ledger
│   ├── purchases.html      # Multi-item supplier purchase orders (Stock-In)
│   ├── sales.html          # Multi-item dispensing/billing with FEFO auto-batch deduction
│   ├── suppliers.html      # Supplier directory & CRUD
│   ├── alerts.html         # Automated alert center & AWS SNS trigger
│   └── reports.html        # Valuation, Low-Stock, Expiry, Ledger reports + CSV & S3 backup
├── css/
│   └── style.css           # Blue-and-white medical UI theme & responsive layout
├── js/
│   ├── script.js           # Auth guard, CSRF handling, sidebar/topbar shell, notifications
│   ├── dashboard.js        # Dashboard KPIs & Chart.js visualizations
│   ├── medicines.js        # Medicine CRUD & detail views
│   ├── inventory.js        # Batch inventory filters, add batch & stock adjustments
│   ├── operations.js       # Purchases, Sales, Suppliers & Alerts controllers
│   └── reports.js          # Dynamic reports, CSV export, print & AWS S3 backup
└── README.md
```

---

## 2. Database Schema (10 Relational Tables)

All tables use primary keys (`id`) and enforced foreign keys (`PRAGMA foreign_keys = ON` in SQLite; `InnoDB` constraints in AWS RDS MySQL):

1. `users` — Role-based accounts (`admin`, `pharmacist`, `staff`) with Werkzeug password hashes.
2. `suppliers` — Distributor details, drug license numbers, and active/inactive status.
3. `medicines` — Catalog metadata, pricing, `min_stock_level`, and `reorder_quantity`.
4. `inventory` — **Batch-wise** stock tracking (`batch_number`, `manufacture_date`, `expiry_date`, `quantity`, `cost_price`, `selling_price`, `rack_location`, `status`).
5. `purchases` — Supplier purchase headers (`invoice_number`, `supplier_id`, `total_amount`).
6. `purchase_items` — Line items linked to `purchases`, `medicines`, and `inventory`.
7. `sales` — Customer/patient sales invoices (`invoice_number`, `prescription_ref`, `payment_method`).
8. `sale_items` — Dispensed line items deducted via **FEFO (First-Expired, First-Out)**.
9. `stock_transactions` — Immutable audit ledger of every stock movement (`PURCHASE`, `SALE`, `ADJUSTMENT_IN`, `ADJUSTMENT_OUT`, `EXPIRED_WRITE_OFF`).
10. `alerts` — Automated `LOW_STOCK`, `OUT_OF_STOCK`, `EXPIRING_SOON`, and `EXPIRED` alerts with resolution tracking.

---

## 3. Automated Stock & Expiry Monitoring Rules

The monitoring engine (`run_automated_monitoring` in `file.py`) runs automatically at startup and after every purchase, sale, batch update, or manual scan:

- **Duplicate Prevention**: Before creating an alert, the engine checks for an existing `ACTIVE` or `ACKNOWLEDGED` alert of the same `(medicine_id, inventory_id, alert_type)`. If one exists, it updates the message and severity rather than inserting duplicates.
- **Usable Stock Calculation**: Only non-expired, non-quarantined batches (`expiry_date > today`) count toward available stock.
- **Auto-Generation & Auto-Resolution**:
  - `available_stock == 0` -> Raises `OUT_OF_STOCK` (`CRITICAL`) and resolves `LOW_STOCK`.
  - `0 < available_stock <= min_stock_level` -> Raises `LOW_STOCK` (`HIGH`) and resolves `OUT_OF_STOCK`.
  - `available_stock > min_stock_level` -> Automatically marks active `LOW_STOCK` / `OUT_OF_STOCK` alerts as `RESOLVED`.
  - `expiry_date <= today` -> Marks batch `EXPIRED`, raises `EXPIRED` (`CRITICAL`), and resolves `EXPIRING_SOON`.
  - `0 < days_to_expiry <= EXPIRY_WARNING_DAYS` -> Raises `EXPIRING_SOON` (`HIGH` if `<= 7` days, else `MEDIUM`).

---

## 4. Security Features

- **Password Hashing**: `werkzeug.security.generate_password_hash` and `check_password_hash`.
- **Session Security**: Server-signed Flask sessions with `HttpOnly` and `SameSite=Lax` cookies.
- **CSRF Protection**: Per-session `secrets.token_urlsafe(32)` token verified via `X-CSRF-Token` on all `POST`, `PUT`, and `DELETE` endpoints.
- **SQL Injection Prevention**: 100% parameterized SQL queries (`?` for SQLite, adapted to `%s` for MySQL).
- **Role-Based Access Control (RBAC)**: `admin`, `pharmacist`, and `staff` permission enforcement.

---

## 5. Local Setup & Running

### Step 1: Create Virtual Environment & Install Dependencies
```bash
python -m venv .venv
# Windows PowerShell:
.\.venv\Scripts\Activate.ps1
# Linux / macOS:
# source .venv/bin/activate

pip install -r requirements.txt
```

### Step 2: Run the Application
```bash
python file.py
```
Open **http://127.0.0.1:5000** in your browser.

### Demo Login Credentials (Auto-Seeded)
| Role | Username | Password |
| :--- | :--- | :--- |
| Admin | `admin` | `Admin@123` |
| Pharmacist | `pharmacist` | `Pharma@123` |
| Staff | `staff` | `Staff@123` |

---

## 6. AWS Cloud Deployment Guide

Edit `.env` to connect MediStock to live AWS services:

1. **AWS RDS (MySQL)**:
   - Create a MySQL RDS instance and database (e.g., `medistock_db`).
   - Set `DB_ENGINE=mysql`, `RDS_HOST`, `RDS_PORT=3306`, `RDS_USER`, `RDS_PASSWORD`, and `RDS_DB_NAME`.
2. **AWS S3 (Report Backups)**:
   - Create an S3 bucket and set `AWS_S3_BUCKET=<your-bucket>`.
3. **AWS SNS (Critical Alerts)**:
   - Create an SNS topic with email/SMS subscriptions and set `AWS_SNS_TOPIC_ARN=<your-topic-arn>`.
4. **Enable AWS SDK**:
   - Set `AWS_ENABLED=true`, `AWS_REGION`, and configure IAM Role (on EC2/Elastic Beanstalk) or `AWS_ACCESS_KEY_ID` & `AWS_SECRET_ACCESS_KEY`.
   - When `AWS_ENABLED=false`, S3 and SNS actions run in safe **Local Simulation Mode** for offline academic demos.
