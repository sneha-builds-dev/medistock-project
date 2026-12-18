"""
MediStock: Cloud-Based Medical Inventory Management and Automated Stock Monitoring System
Single-file Flask Backend (file.py)

Features:
- Dual database backend support: SQLite (local development) & MySQL (AWS RDS production)
- Secure authentication (Werkzeug PBKDF2/scrypt password hashing, Flask HTTPOnly sessions, CSRF tokens)
- Role-based access control (admin, pharmacist, staff)
- Full CRUD for Medicines and Suppliers
- Batch-wise Inventory management (FEFO-ready, manufacture/expiry dates, rack locations, adjustments)
- Atomic Purchase (Stock-In) and Sales (Stock-Out / Dispensing) transactions with Stock Transactions ledger
- Automated Stock Level & Expiry Date Monitoring with duplicate prevention and auto-resolution
- Report generation (Stock Valuation, Low Stock, Expiry Risk, Transaction Ledger) + CSV export
- AWS Cloud integration (RDS MySQL, S3 report backup, SNS alert notifications via boto3)
"""

import csv
import datetime
import io
import json
import os
import re
import secrets
import sqlite3
from functools import wraps

from dotenv import load_dotenv
from flask import (
    Flask,
    Response,
    g,
    jsonify,
    redirect,
    request,
    send_from_directory,
    session,
)
from werkzeug.security import check_password_hash, generate_password_hash

try:
    import pymysql
    import pymysql.cursors
except ImportError:
    pymysql = None

try:
    import boto3
    from botocore.exceptions import BotoCoreError, ClientError
except ImportError:
    boto3 = None
    BotoCoreError = Exception
    ClientError = Exception


# ==============================================================================
# 1. APPLICATION CONFIGURATION
# ==============================================================================

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
FRONTEND_DIR = os.path.join(BASE_DIR, "frontend")
CSS_DIR = os.path.join(BASE_DIR, "css")
JS_DIR = os.path.join(BASE_DIR, "js")

load_dotenv(os.path.join(BASE_DIR, ".env"))


def _env_bool(key: str, default: bool = False) -> bool:
    val = os.getenv(key)
    if val is None:
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


def _env_int(key: str, default: int) -> int:
    try:
        return int(os.getenv(key, str(default)))
    except ValueError:
        return default


app = Flask(__name__, static_folder=None)
app.config["SECRET_KEY"] = os.getenv("SECRET_KEY") or secrets.token_hex(32)
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = _env_bool("SESSION_COOKIE_SECURE", False)
app.config["PERMANENT_SESSION_LIFETIME"] = datetime.timedelta(
    hours=_env_int("SESSION_LIFETIME_HOURS", 12)
)

DB_ENGINE = os.getenv("DB_ENGINE", "sqlite").strip().lower()
SQLITE_DB_PATH = os.getenv("SQLITE_DB_PATH", "medistock.db")
if not os.path.isabs(SQLITE_DB_PATH):
    SQLITE_DB_PATH = os.path.join(BASE_DIR, SQLITE_DB_PATH)

RDS_CONFIG = {
    "host": os.getenv("RDS_HOST", "localhost"),
    "port": _env_int("RDS_PORT", 3306),
    "user": os.getenv("RDS_USER", "admin"),
    "password": os.getenv("RDS_PASSWORD", ""),
    "database": os.getenv("RDS_DB_NAME", "medistock_db"),
}

EXPIRY_WARNING_DAYS = _env_int("EXPIRY_WARNING_DAYS", 30)
CRITICAL_EXPIRY_DAYS = _env_int("CRITICAL_EXPIRY_DAYS", 7)

AWS_ENABLED = _env_bool("AWS_ENABLED", False)
AWS_REGION = os.getenv("AWS_REGION", "ap-south-1")
AWS_ACCESS_KEY_ID = os.getenv("AWS_ACCESS_KEY_ID", "").strip()
AWS_SECRET_ACCESS_KEY = os.getenv("AWS_SECRET_ACCESS_KEY", "").strip()
AWS_S3_BUCKET = os.getenv("AWS_S3_BUCKET", "medistock-reports-bucket").strip()
AWS_SNS_TOPIC_ARN = os.getenv("AWS_SNS_TOPIC_ARN", "").strip()

CLOUD_ACTIVITY_LOG = []


# ==============================================================================
# 2. DATABASE ABSTRACTION & CONNECTION MANAGEMENT (SQLite + AWS RDS MySQL)
# ==============================================================================


class DBWrapper:
    """Unified parameterized database wrapper supporting SQLite and PyMySQL."""

    def __init__(self, engine: str):
        self.engine = engine
        if engine == "mysql":
            if pymysql is None:
                raise RuntimeError(
                    "PyMySQL is required when DB_ENGINE=mysql. Install it with pip install PyMySQL."
                )
            self.conn = pymysql.connect(
                host=RDS_CONFIG["host"],
                port=RDS_CONFIG["port"],
                user=RDS_CONFIG["user"],
                password=RDS_CONFIG["password"],
                database=RDS_CONFIG["database"],
                charset="utf8mb4",
                cursorclass=pymysql.cursors.DictCursor,
                autocommit=False,
            )
        else:
            self.conn = sqlite3.connect(SQLITE_DB_PATH, check_same_thread=False)
            self.conn.row_factory = sqlite3.Row
            self.conn.execute("PRAGMA foreign_keys = ON;")

    def _adapt_sql(self, sql: str) -> str:
        if self.engine == "mysql":
            return sql.replace("?", "%s")
        return sql

    def execute(self, sql: str, params=()):
        adapted = self._adapt_sql(sql)
        cur = self.conn.cursor()
        cur.execute(adapted, params)
        return cur

    def fetchone(self, sql: str, params=()):
        cur = self.execute(sql, params)
        row = cur.fetchone()
        cur.close()
        if row is None:
            return None
        return dict(row)

    def fetchall(self, sql: str, params=()):
        cur = self.execute(sql, params)
        rows = cur.fetchall()
        cur.close()
        return [dict(r) for r in rows]

    def insert(self, sql: str, params=()) -> int:
        cur = self.execute(sql, params)
        last_id = cur.lastrowid
        cur.close()
        return last_id

    def commit(self):
        self.conn.commit()

    def rollback(self):
        self.conn.rollback()

    def close(self):
        self.conn.close()


def get_db() -> DBWrapper:
    if "db" not in g:
        g.db = DBWrapper(DB_ENGINE)
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        if exception is not None:
            try:
                db.rollback()
            except Exception:
                pass
        db.close()


def now_str() -> str:
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def today_str() -> str:
    return datetime.date.today().strftime("%Y-%m-%d")


def init_schema(db: DBWrapper):
    """Create all 10 relational tables with primary keys and foreign keys."""
    if db.engine == "mysql":
        pk = "INT AUTO_INCREMENT PRIMARY KEY"
        ts_default = "VARCHAR(32) NOT NULL"
        engine_suffix = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4;"
    else:
        pk = "INTEGER PRIMARY KEY AUTOINCREMENT"
        ts_default = "TEXT NOT NULL"
        engine_suffix = ";"

    statements = [
        f"""
        CREATE TABLE IF NOT EXISTS users (
            id {pk},
            full_name VARCHAR(120) NOT NULL,
            username VARCHAR(60) NOT NULL UNIQUE,
            email VARCHAR(150) NOT NULL UNIQUE,
            password_hash VARCHAR(255) NOT NULL,
            role VARCHAR(20) NOT NULL DEFAULT 'staff',
            is_active INTEGER NOT NULL DEFAULT 1,
            last_login VARCHAR(32),
            created_at {ts_default}
        ){engine_suffix}
        """,
        f"""
        CREATE TABLE IF NOT EXISTS suppliers (
            id {pk},
            name VARCHAR(150) NOT NULL,
            contact_person VARCHAR(120) NOT NULL,
            email VARCHAR(150),
            phone VARCHAR(40) NOT NULL,
            address TEXT,
            license_number VARCHAR(80),
            status VARCHAR(20) NOT NULL DEFAULT 'ACTIVE',
            created_at {ts_default}
        ){engine_suffix}
        """,
        f"""
        CREATE TABLE IF NOT EXISTS medicines (
            id {pk},
            name VARCHAR(160) NOT NULL,
            generic_name VARCHAR(160) NOT NULL,
            category VARCHAR(80) NOT NULL,
            manufacturer VARCHAR(140) NOT NULL,
            dosage_form VARCHAR(60) NOT NULL DEFAULT 'Tablet',
            unit VARCHAR(40) NOT NULL DEFAULT 'Strip',
            unit_price DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
            min_stock_level INTEGER NOT NULL DEFAULT 20,
            reorder_quantity INTEGER NOT NULL DEFAULT 50,
            storage_condition VARCHAR(120) DEFAULT 'Room Temperature (15-25°C)',
            description TEXT,
            requires_prescription INTEGER NOT NULL DEFAULT 0,
            is_active INTEGER NOT NULL DEFAULT 1,
            created_at {ts_default},
            updated_at {ts_default}
        ){engine_suffix}
        """,
        f"""
        CREATE TABLE IF NOT EXISTS inventory (
            id {pk},
            medicine_id INTEGER NOT NULL,
            supplier_id INTEGER,
            batch_number VARCHAR(80) NOT NULL,
            manufacture_date VARCHAR(20),
            expiry_date VARCHAR(20) NOT NULL,
            quantity INTEGER NOT NULL DEFAULT 0,
            cost_price DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
            selling_price DECIMAL(10, 2) NOT NULL DEFAULT 0.00,
            rack_location VARCHAR(60) DEFAULT 'A1',
            status VARCHAR(20) NOT NULL DEFAULT 'ACTIVE',
            created_at {ts_default},
            updated_at {ts_default},
            UNIQUE (medicine_id, batch_number),
            FOREIGN KEY (medicine_id) REFERENCES medicines(id) ON DELETE CASCADE,
            FOREIGN KEY (supplier_id) REFERENCES suppliers(id) ON DELETE SET NULL
        ){engine_suffix}
        """,
        f"""
        CREATE TABLE IF NOT EXISTS purchases (
            id {pk},
            invoice_number VARCHAR(80) NOT NULL UNIQUE,
            supplier_id INTEGER NOT NULL,
            purchased_by INTEGER NOT NULL,
            purchase_date VARCHAR(20) NOT NULL,
            total_amount DECIMAL(12, 2) NOT NULL DEFAULT 0.00,
            payment_status VARCHAR(30) NOT NULL DEFAULT 'PAID',
            notes TEXT,
            created_at {ts_default},
            FOREIGN KEY (supplier_id) REFERENCES suppliers(id) ON DELETE RESTRICT,
            FOREIGN KEY (purchased_by) REFERENCES users(id) ON DELETE RESTRICT
        ){engine_suffix}
        """,
        f"""
        CREATE TABLE IF NOT EXISTS purchase_items (
            id {pk},
            purchase_id INTEGER NOT NULL,
            medicine_id INTEGER NOT NULL,
            inventory_id INTEGER NOT NULL,
            batch_number VARCHAR(80) NOT NULL,
            expiry_date VARCHAR(20) NOT NULL,
            quantity INTEGER NOT NULL,
            unit_cost DECIMAL(10, 2) NOT NULL,
            subtotal DECIMAL(12, 2) NOT NULL,
            FOREIGN KEY (purchase_id) REFERENCES purchases(id) ON DELETE CASCADE,
            FOREIGN KEY (medicine_id) REFERENCES medicines(id) ON DELETE RESTRICT,
            FOREIGN KEY (inventory_id) REFERENCES inventory(id) ON DELETE RESTRICT
        ){engine_suffix}
        """,
        f"""
        CREATE TABLE IF NOT EXISTS sales (
            id {pk},
            invoice_number VARCHAR(80) NOT NULL UNIQUE,
            customer_name VARCHAR(150) NOT NULL,
            customer_phone VARCHAR(40),
            prescription_ref VARCHAR(80),
            sold_by INTEGER NOT NULL,
            sale_date VARCHAR(20) NOT NULL,
            total_amount DECIMAL(12, 2) NOT NULL DEFAULT 0.00,
            payment_method VARCHAR(30) NOT NULL DEFAULT 'CASH',
            notes TEXT,
            created_at {ts_default},
            FOREIGN KEY (sold_by) REFERENCES users(id) ON DELETE RESTRICT
        ){engine_suffix}
        """,
        f"""
        CREATE TABLE IF NOT EXISTS sale_items (
            id {pk},
            sale_id INTEGER NOT NULL,
            medicine_id INTEGER NOT NULL,
            inventory_id INTEGER NOT NULL,
            batch_number VARCHAR(80) NOT NULL,
            quantity INTEGER NOT NULL,
            unit_price DECIMAL(10, 2) NOT NULL,
            subtotal DECIMAL(12, 2) NOT NULL,
            FOREIGN KEY (sale_id) REFERENCES sales(id) ON DELETE CASCADE,
            FOREIGN KEY (medicine_id) REFERENCES medicines(id) ON DELETE RESTRICT,
            FOREIGN KEY (inventory_id) REFERENCES inventory(id) ON DELETE RESTRICT
        ){engine_suffix}
        """,
        f"""
        CREATE TABLE IF NOT EXISTS stock_transactions (
            id {pk},
            medicine_id INTEGER NOT NULL,
            inventory_id INTEGER NOT NULL,
            transaction_type VARCHAR(30) NOT NULL,
            quantity_change INTEGER NOT NULL,
            balance_after INTEGER NOT NULL,
            reference_type VARCHAR(40),
            reference_id INTEGER,
            remarks TEXT,
            performed_by INTEGER NOT NULL,
            created_at {ts_default},
            FOREIGN KEY (medicine_id) REFERENCES medicines(id) ON DELETE CASCADE,
            FOREIGN KEY (inventory_id) REFERENCES inventory(id) ON DELETE CASCADE,
            FOREIGN KEY (performed_by) REFERENCES users(id) ON DELETE RESTRICT
        ){engine_suffix}
        """,
        f"""
        CREATE TABLE IF NOT EXISTS alerts (
            id {pk},
            medicine_id INTEGER NOT NULL,
            inventory_id INTEGER,
            alert_type VARCHAR(30) NOT NULL,
            severity VARCHAR(20) NOT NULL,
            title VARCHAR(200) NOT NULL,
            message TEXT NOT NULL,
            status VARCHAR(20) NOT NULL DEFAULT 'ACTIVE',
            sns_notified INTEGER NOT NULL DEFAULT 0,
            created_at {ts_default},
            updated_at {ts_default},
            resolved_at VARCHAR(32),
            resolved_by INTEGER,
            FOREIGN KEY (medicine_id) REFERENCES medicines(id) ON DELETE CASCADE,
            FOREIGN KEY (inventory_id) REFERENCES inventory(id) ON DELETE CASCADE,
            FOREIGN KEY (resolved_by) REFERENCES users(id) ON DELETE SET NULL
        ){engine_suffix}
        """,
    ]

    for stmt in statements:
        cur = db.execute(stmt)
        cur.close()
    db.commit()


# ==============================================================================
# 3. VALIDATION, AUTHENTICATION & CSRF SECURITY HELPERS
# ==============================================================================


def get_csrf_token() -> str:
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


def verify_csrf():
    session_token = session.get("csrf_token")
    req_token = request.headers.get("X-CSRF-Token")
    if not req_token and request.is_json:
        payload = request.get_json(silent=True) or {}
        req_token = payload.get("csrf_token")
    if not req_token:
        req_token = request.form.get("csrf_token")

    if not session_token or not req_token or not secrets.compare_digest(session_token, req_token):
        return False
    return True


def csrf_protect(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if request.method in ("POST", "PUT", "PATCH", "DELETE"):
            if not verify_csrf():
                return jsonify({"error": "Invalid or missing CSRF token. Refresh page and retry."}), 403
        return fn(*args, **kwargs)

    return wrapper


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        user_id = session.get("user_id")
        if not user_id:
            return jsonify({"error": "Authentication required."}), 401
        db = get_db()
        user = db.fetchone(
            "SELECT id, full_name, username, email, role, is_active FROM users WHERE id = ?",
            (user_id,),
        )
        if not user or not user["is_active"]:
            session.clear()
            return jsonify({"error": "Session expired or user inactive."}), 401
        g.current_user = user
        return fn(*args, **kwargs)

    return wrapper


def role_required(*allowed_roles):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            user = getattr(g, "current_user", None)
            if not user or user["role"] not in allowed_roles:
                return jsonify({"error": "Insufficient permissions for this action."}), 403
            return fn(*args, **kwargs)

        return wrapper

    return decorator


def validate_str(data: dict, key: str, label: str, required: bool = True, max_len: int = 200) -> str:
    val = str(data.get(key, "")).strip()
    if required and not val:
        raise ValueError(f"{label} is required.")
    if len(val) > max_len:
        raise ValueError(f"{label} must be at most {max_len} characters.")
    return val


def validate_int(data: dict, key: str, label: str, min_val: int = 0, max_val: int = 1_000_000) -> int:
    raw = data.get(key)
    if raw is None or raw == "":
        raise ValueError(f"{label} is required.")
    try:
        val = int(raw)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a valid integer.")
    if val < min_val or val > max_val:
        raise ValueError(f"{label} must be between {min_val} and {max_val}.")
    return val


def validate_float(data: dict, key: str, label: str, min_val: float = 0.0) -> float:
    raw = data.get(key)
    if raw is None or raw == "":
        raise ValueError(f"{label} is required.")
    try:
        val = round(float(raw), 2)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a valid number.")
    if val < min_val:
        raise ValueError(f"{label} cannot be less than {min_val}.")
    return val


def validate_date(data: dict, key: str, label: str, required: bool = True) -> str:
    val = str(data.get(key, "")).strip()
    if not val:
        if required:
            raise ValueError(f"{label} is required.")
        return ""
    try:
        datetime.datetime.strptime(val, "%Y-%m-%d")
    except ValueError:
        raise ValueError(f"{label} must be in YYYY-MM-DD format.")
    return val


# ==============================================================================
# 4. AWS CLOUD INTEGRATION (S3 BACKUP & SNS ALERTING)
# ==============================================================================


def _get_aws_client(service_name: str):
    if boto3 is None:
        raise RuntimeError("boto3 package is not installed.")
    kwargs = {"region_name": AWS_REGION}
    if AWS_ACCESS_KEY_ID and AWS_SECRET_ACCESS_KEY:
        kwargs["aws_access_key_id"] = AWS_ACCESS_KEY_ID
        kwargs["aws_secret_access_key"] = AWS_SECRET_ACCESS_KEY
    return boto3.client(service_name, **kwargs)


def _record_cloud_event(service: str, action: str, status: str, details: str):
    CLOUD_ACTIVITY_LOG.insert(
        0,
        {
            "timestamp": now_str(),
            "service": service,
            "action": action,
            "status": status,
            "details": details,
        },
    )
    del CLOUD_ACTIVITY_LOG[25:]


def publish_sns_alert(subject: str, message: str) -> dict:
    """Publish alert notification to AWS SNS topic, or return local simulation metadata."""
    if not AWS_ENABLED or not AWS_SNS_TOPIC_ARN:
        reason = (
            "AWS_ENABLED is false (local simulation mode)"
            if not AWS_ENABLED
            else "AWS_SNS_TOPIC_ARN is not configured"
        )
        _record_cloud_event("AWS SNS", "Publish Alert", "SIMULATED", f"{subject} ({reason})")
        return {
            "delivered": False,
            "simulated": True,
            "topic_arn": AWS_SNS_TOPIC_ARN or "arn:aws:sns:ap-south-1:000000000000:medistock-alerts",
            "reason": reason,
            "subject": subject[:100],
        }

    try:
        sns = _get_aws_client("sns")
        resp = sns.publish(
            TopicArn=AWS_SNS_TOPIC_ARN,
            Subject=subject[:100],
            Message=message,
        )
        msg_id = resp.get("MessageId", "")
        _record_cloud_event("AWS SNS", "Publish Alert", "SENT", f"MessageId={msg_id}")
        return {"delivered": True, "simulated": False, "message_id": msg_id}
    except (BotoCoreError, ClientError, Exception) as exc:
        _record_cloud_event("AWS SNS", "Publish Alert", "ERROR", str(exc))
        return {"delivered": False, "simulated": False, "error": str(exc)}


def upload_report_to_s3(filename: str, content_bytes: bytes, content_type: str = "application/json") -> dict:
    """Upload generated inventory report to AWS S3, or simulate in local dev mode."""
    s3_key = f"reports/{datetime.date.today().strftime('%Y/%m')}/{filename}"

    if not AWS_ENABLED or not AWS_S3_BUCKET:
        reason = (
            "AWS_ENABLED is false (local simulation mode)"
            if not AWS_ENABLED
            else "AWS_S3_BUCKET is not configured"
        )
        _record_cloud_event("AWS S3", "Backup Report", "SIMULATED", f"s3://{AWS_S3_BUCKET}/{s3_key}")
        return {
            "uploaded": False,
            "simulated": True,
            "bucket": AWS_S3_BUCKET,
            "key": s3_key,
            "size_bytes": len(content_bytes),
            "reason": reason,
        }

    try:
        s3 = _get_aws_client("s3")
        s3.put_object(
            Bucket=AWS_S3_BUCKET,
            Key=s3_key,
            Body=content_bytes,
            ContentType=content_type,
        )
        _record_cloud_event("AWS S3", "Backup Report", "UPLOADED", f"s3://{AWS_S3_BUCKET}/{s3_key}")
        return {
            "uploaded": True,
            "simulated": False,
            "bucket": AWS_S3_BUCKET,
            "key": s3_key,
            "size_bytes": len(content_bytes),
            "url": f"https://{AWS_S3_BUCKET}.s3.{AWS_REGION}.amazonaws.com/{s3_key}",
        }
    except (BotoCoreError, ClientError, Exception) as exc:
        _record_cloud_event("AWS S3", "Backup Report", "ERROR", str(exc))
        return {"uploaded": False, "simulated": False, "error": str(exc)}


# ==============================================================================
# 5. AUTOMATED STOCK & EXPIRY MONITORING ENGINE
# ==============================================================================


def _upsert_alert(
    db: DBWrapper,
    medicine_id: int,
    inventory_id,
    alert_type: str,
    severity: str,
    title: str,
    message: str,
    now: str,
) -> tuple[int, bool]:
    """
    Create an alert only if no ACTIVE/ACKNOWLEDGED alert of the same scope exists.
    Returns (alert_id, is_newly_created).
    """
    if inventory_id is None:
        existing = db.fetchone(
            """
            SELECT id, status FROM alerts
            WHERE medicine_id = ? AND inventory_id IS NULL
              AND alert_type = ? AND status IN ('ACTIVE', 'ACKNOWLEDGED')
            """,
            (medicine_id, alert_type),
        )
    else:
        existing = db.fetchone(
            """
            SELECT id, status FROM alerts
            WHERE medicine_id = ? AND inventory_id = ?
              AND alert_type = ? AND status IN ('ACTIVE', 'ACKNOWLEDGED')
            """,
            (medicine_id, inventory_id, alert_type),
        )

    if existing:
        db.execute(
            """
            UPDATE alerts
            SET severity = ?, title = ?, message = ?, updated_at = ?
            WHERE id = ?
            """,
            (severity, title, message, now, existing["id"]),
        ).close()
        return existing["id"], False

    alert_id = db.insert(
        """
        INSERT INTO alerts (
            medicine_id, inventory_id, alert_type, severity, title, message,
            status, sns_notified, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, 'ACTIVE', 0, ?, ?)
        """,
        (medicine_id, inventory_id, alert_type, severity, title, message, now, now),
    )
    return alert_id, True


def _resolve_alerts(
    db: DBWrapper,
    medicine_id: int,
    alert_type: str,
    now: str,
    inventory_id=None,
    resolved_by=None,
) -> int:
    if inventory_id is None:
        cur = db.execute(
            """
            UPDATE alerts
            SET status = 'RESOLVED', resolved_at = ?, resolved_by = ?, updated_at = ?
            WHERE medicine_id = ? AND inventory_id IS NULL
              AND alert_type = ? AND status IN ('ACTIVE', 'ACKNOWLEDGED')
            """,
            (now, resolved_by, now, medicine_id, alert_type),
        )
    else:
        cur = db.execute(
            """
            UPDATE alerts
            SET status = 'RESOLVED', resolved_at = ?, resolved_by = ?, updated_at = ?
            WHERE medicine_id = ? AND inventory_id = ?
              AND alert_type = ? AND status IN ('ACTIVE', 'ACKNOWLEDGED')
            """,
            (now, resolved_by, now, medicine_id, inventory_id, alert_type),
        )
    changed = cur.rowcount
    cur.close()
    return changed


def run_automated_monitoring(db: DBWrapper, triggered_by=None) -> dict:
    """
    Scan all active medicines and batch inventory:
    1. Update depleted/expired batch statuses.
    2. Compute usable non-expired available stock per medicine.
    3. Trigger or auto-resolve OUT_OF_STOCK and LOW_STOCK alerts (zero duplicates).
    4. Trigger or auto-resolve EXPIRING_SOON and EXPIRED alerts per batch.
    5. Dispatch AWS SNS notifications for newly created CRITICAL/HIGH alerts when enabled.
    """
    today = datetime.date.today()
    today_iso = today.strftime("%Y-%m-%d")
    now = now_str()

    created_count = 0
    resolved_count = 0
    newly_created_critical = []

    # Step 1: Sync batch statuses & check expiry for all batches
    batches = db.fetchall(
        """
        SELECT i.id, i.medicine_id, i.batch_number, i.expiry_date, i.quantity, i.status,
               m.name AS medicine_name, m.unit
        FROM inventory i
        JOIN medicines m ON m.id = i.medicine_id
        WHERE m.is_active = 1
        """
    )

    for batch in batches:
        qty = int(batch["quantity"])
        exp_date = datetime.datetime.strptime(batch["expiry_date"], "%Y-%m-%d").date()
        days_left = (exp_date - today).days

        if qty <= 0:
            if batch["status"] != "DEPLETED":
                db.execute(
                    "UPDATE inventory SET status = 'DEPLETED', updated_at = ? WHERE id = ?",
                    (now, batch["id"]),
                ).close()
            resolved_count += _resolve_alerts(
                db, batch["medicine_id"], "EXPIRING_SOON", now, inventory_id=batch["id"], resolved_by=triggered_by
            )
            resolved_count += _resolve_alerts(
                db, batch["medicine_id"], "EXPIRED", now, inventory_id=batch["id"], resolved_by=triggered_by
            )
            continue

        if days_left <= 0:
            if batch["status"] not in ("EXPIRED", "QUARANTINE"):
                db.execute(
                    "UPDATE inventory SET status = 'EXPIRED', updated_at = ? WHERE id = ?",
                    (now, batch["id"]),
                ).close()
            resolved_count += _resolve_alerts(
                db, batch["medicine_id"], "EXPIRING_SOON", now, inventory_id=batch["id"], resolved_by=triggered_by
            )
            title = f"Expired Batch: {batch['medicine_name']} ({batch['batch_number']})"
            msg = (
                f"Batch {batch['batch_number']} of {batch['medicine_name']} expired on "
                f"{batch['expiry_date']} ({abs(days_left)} day(s) ago). "
                f"{qty} {batch['unit']}(s) remain and must be quarantined or written off."
            )
            alert_id, is_new = _upsert_alert(
                db, batch["medicine_id"], batch["id"], "EXPIRED", "CRITICAL", title, msg, now
            )
            if is_new:
                created_count += 1
                newly_created_critical.append((alert_id, title, msg))
        elif days_left <= EXPIRY_WARNING_DAYS:
            if batch["status"] in ("EXPIRED", "DEPLETED"):
                db.execute(
                    "UPDATE inventory SET status = 'ACTIVE', updated_at = ? WHERE id = ?",
                    (now, batch["id"]),
                ).close()
            resolved_count += _resolve_alerts(
                db, batch["medicine_id"], "EXPIRED", now, inventory_id=batch["id"], resolved_by=triggered_by
            )
            severity = "HIGH" if days_left <= CRITICAL_EXPIRY_DAYS else "MEDIUM"
            title = f"Expiring Soon: {batch['medicine_name']} ({batch['batch_number']})"
            msg = (
                f"Batch {batch['batch_number']} of {batch['medicine_name']} expires on "
                f"{batch['expiry_date']} (in {days_left} day(s)). Remaining quantity: {qty} {batch['unit']}(s)."
            )
            alert_id, is_new = _upsert_alert(
                db, batch["medicine_id"], batch["id"], "EXPIRING_SOON", severity, title, msg, now
            )
            if is_new:
                created_count += 1
                if severity == "HIGH":
                    newly_created_critical.append((alert_id, title, msg))
        else:
            if batch["status"] in ("EXPIRED", "DEPLETED"):
                db.execute(
                    "UPDATE inventory SET status = 'ACTIVE', updated_at = ? WHERE id = ?",
                    (now, batch["id"]),
                ).close()
            resolved_count += _resolve_alerts(
                db, batch["medicine_id"], "EXPIRING_SOON", now, inventory_id=batch["id"], resolved_by=triggered_by
            )
            resolved_count += _resolve_alerts(
                db, batch["medicine_id"], "EXPIRED", now, inventory_id=batch["id"], resolved_by=triggered_by
            )

    # Step 2: Check usable non-expired available stock per active medicine
    medicines = db.fetchall(
        """
        SELECT m.id, m.name, m.unit, m.min_stock_level, m.reorder_quantity,
               COALESCE(SUM(
                   CASE
                       WHEN i.quantity > 0 AND i.status NOT IN ('EXPIRED', 'QUARANTINE') AND i.expiry_date > ?
                       THEN i.quantity
                       ELSE 0
                   END
               ), 0) AS available_stock
        FROM medicines m
        LEFT JOIN inventory i ON i.medicine_id = m.id
        WHERE m.is_active = 1
        GROUP BY m.id, m.name, m.unit, m.min_stock_level, m.reorder_quantity
        """,
        (today_iso,),
    )

    for med in medicines:
        avail = int(med["available_stock"] or 0)
        min_lvl = int(med["min_stock_level"] or 0)
        med_id = med["id"]

        if avail == 0:
            resolved_count += _resolve_alerts(
                db, med_id, "LOW_STOCK", now, inventory_id=None, resolved_by=triggered_by
            )
            title = f"Out of Stock: {med['name']}"
            msg = (
                f"{med['name']} has 0 usable {med['unit']}(s) in stock "
                f"(minimum threshold: {min_lvl}). Recommended reorder: {med['reorder_quantity']} {med['unit']}(s)."
            )
            alert_id, is_new = _upsert_alert(
                db, med_id, None, "OUT_OF_STOCK", "CRITICAL", title, msg, now
            )
            if is_new:
                created_count += 1
                newly_created_critical.append((alert_id, title, msg))
        elif avail <= min_lvl:
            resolved_count += _resolve_alerts(
                db, med_id, "OUT_OF_STOCK", now, inventory_id=None, resolved_by=triggered_by
            )
            title = f"Low Stock Warning: {med['name']}"
            msg = (
                f"Available usable stock for {med['name']} is {avail} {med['unit']}(s), "
                f"at or below minimum threshold ({min_lvl}). Recommended reorder: {med['reorder_quantity']} {med['unit']}(s)."
            )
            alert_id, is_new = _upsert_alert(
                db, med_id, None, "LOW_STOCK", "HIGH", title, msg, now
            )
            if is_new:
                created_count += 1
                newly_created_critical.append((alert_id, title, msg))
        else:
            resolved_count += _resolve_alerts(
                db, med_id, "LOW_STOCK", now, inventory_id=None, resolved_by=triggered_by
            )
            resolved_count += _resolve_alerts(
                db, med_id, "OUT_OF_STOCK", now, inventory_id=None, resolved_by=triggered_by
            )

    db.commit()

    # Step 3: Trigger AWS SNS for newly raised critical/high alerts if enabled
    sns_dispatched = 0
    if AWS_ENABLED and AWS_SNS_TOPIC_ARN:
        for alert_id, title, msg in newly_created_critical:
            res = publish_sns_alert(f"[MediStock Alert] {title}", msg)
            if res.get("delivered"):
                db.execute("UPDATE alerts SET sns_notified = 1 WHERE id = ?", (alert_id,)).close()
                sns_dispatched += 1
        if sns_dispatched:
            db.commit()

    active_total = db.fetchone(
        "SELECT COUNT(*) AS cnt FROM alerts WHERE status IN ('ACTIVE', 'ACKNOWLEDGED')"
    )["cnt"]

    return {
        "created": created_count,
        "resolved": resolved_count,
        "active_total": active_total,
        "sns_dispatched": sns_dispatched,
        "scanned_at": now,
    }


# ==============================================================================
# 6. INITIAL SEED DATA (RUNS ONCE ON EMPTY DATABASE)
# ==============================================================================


def seed_initial_data(db: DBWrapper):
    existing_users = db.fetchone("SELECT COUNT(*) AS cnt FROM users")["cnt"]
    if existing_users > 0:
        return

    now = now_str()
    today = datetime.date.today()

    def offset_date(days: int) -> str:
        return (today + datetime.timedelta(days=days)).strftime("%Y-%m-%d")

    # 1. Users
    users = [
        ("Dr. Aarav Sharma", "admin", "admin@medistock.in", generate_password_hash("Admin@123"), "admin"),
        ("Priya Nair", "pharmacist", "pharmacist@medistock.in", generate_password_hash("Pharma@123"), "pharmacist"),
        ("Rohan Verma", "staff", "staff@medistock.in", generate_password_hash("Staff@123"), "staff"),
    ]
    user_ids = []
    for full_name, username, email, pw_hash, role in users:
        uid = db.insert(
            """
            INSERT INTO users (full_name, username, email, password_hash, role, is_active, created_at)
            VALUES (?, ?, ?, ?, ?, 1, ?)
            """,
            (full_name, username, email, pw_hash, role, now),
        )
        user_ids.append(uid)
    admin_id = user_ids[0]
    pharma_id = user_ids[1]

    # 2. Suppliers
    suppliers = [
        ("MedLife Pharma Distributors", "Rajesh Kulkarni", "orders@medlifepharma.in", "+91-9820112233", "Plot 42, MIDC Pharma Park, Mumbai", "DL-MH-44210"),
        ("Apollo Healthcare Wholesale", "Sneha Deshmukh", "supply@apollowholesale.in", "+91-9845099887", "18 MG Road, Bengaluru", "DL-KA-88312"),
        ("SunBio Medical Logistics", "Vikram Malhotra", "dispatch@sunbiomed.in", "+91-9811234567", "Okhla Industrial Phase II, New Delhi", "DL-DL-19044"),
        ("Cipla Care Partners", "Ananya Iyer", "care@ciplapartners.in", "+91-9444123789", "Guindy Industrial Estate, Chennai", "DL-TN-77401"),
    ]
    sup_ids = []
    for s in suppliers:
        sid = db.insert(
            """
            INSERT INTO suppliers (name, contact_person, email, phone, address, license_number, status, created_at)
            VALUES (?, ?, ?, ?, ?, ?, 'ACTIVE', ?)
            """,
            (*s, now),
        )
        sup_ids.append(sid)

    # 3. Medicines
    medicines = [
        ("Amoxicillin 500mg", "Amoxicillin Trihydrate", "Antibiotics", "Cipla Ltd", "Capsule", "Strip (10s)", 85.00, 30, 80, "Cool & Dry (<25°C)", "Broad-spectrum penicillin antibiotic.", 1),
        ("Paracetamol 650mg", "Acetaminophen", "Analgesics", "GSK Pharma", "Tablet", "Strip (15s)", 34.00, 50, 150, "Room Temperature", "Antipyretic and analgesic tablets.", 0),
        ("Metformin 500mg SR", "Metformin Hydrochloride", "Antidiabetics", "Sun Pharma", "Tablet", "Strip (10s)", 48.00, 40, 100, "Room Temperature", "Sustained release oral hypoglycemic.", 1),
        ("Atorvastatin 20mg", "Atorvastatin Calcium", "Cardiovascular", "Dr. Reddy's", "Tablet", "Strip (10s)", 115.00, 25, 60, "Room Temperature", "Lipid-lowering statin medication.", 1),
        ("Azithromycin 500mg", "Azithromycin", "Antibiotics", "Alembic Pharma", "Tablet", "Strip (5s)", 120.00, 20, 50, "Cool & Dry (<25°C)", "Macrolide antibiotic course.", 1),
        ("Insulin Glargine 100IU", "Insulin Glargine", "Antidiabetics", "Sanofi India", "Injection", "Vial (3ml)", 680.00, 10, 25, "Refrigerated (2-8°C)", "Long-acting basal insulin pen/vial.", 1),
        ("Cetirizine 10mg", "Cetirizine Hydrochloride", "Antihistamines", "UCB India", "Tablet", "Strip (10s)", 22.00, 35, 100, "Room Temperature", "Non-drowsy allergy relief.", 0),
        ("Pantoprazole 40mg", "Pantoprazole Sodium", "Gastrointestinal", "Alkem Labs", "Tablet", "Strip (15s)", 92.00, 30, 80, "Room Temperature", "Proton pump inhibitor for acid reflux.", 0),
        ("Salbutamol Inhaler", "Salbutamol Sulphate", "Respiratory", "Cipla Ltd", "Inhaler", "Canister", 165.00, 15, 40, "Below 30°C", "Bronchodilator for acute asthma relief.", 1),
        ("Vitamin D3 60000 IU", "Cholecalciferol", "Vitamins", "Abbott India", "Softgel", "Strip (4s)", 135.00, 25, 60, "Cool & Dry", "Weekly Vitamin D supplementation.", 0),
    ]
    med_ids = []
    for m in medicines:
        mid = db.insert(
            """
            INSERT INTO medicines (
                name, generic_name, category, manufacturer, dosage_form, unit,
                unit_price, min_stock_level, reorder_quantity, storage_condition,
                description, requires_prescription, is_active, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
            """,
            (*m, now, now),
        )
        med_ids.append(mid)

    # 4. Purchase #1 (creates initial batch inventory cleanly)
    purchase_id = db.insert(
        """
        INSERT INTO purchases (
            invoice_number, supplier_id, purchased_by, purchase_date,
            total_amount, payment_status, notes, created_at
        ) VALUES (?, ?, ?, ?, ?, 'PAID', ?, ?)
        """,
        ("PO-2026-1001", sup_ids[0], admin_id, offset_date(-20), 28750.00, "Initial warehouse stock replenishment", now),
    )

    # Batches designed to showcase Healthy, Low Stock, Out of Stock, Expiring Soon, and Expired!
    batch_specs = [
        # med_idx, sup_idx, batch_no, mfg_offset, exp_offset, qty, cost, sell, rack
        (0, 0, "AMX-26A", -180, 240, 120, 62.00, 85.00, "A-01"),
        (0, 0, "AMX-25Z", -340, 12, 18, 60.00, 85.00, "A-02"),     # Expiring soon (12 days)
        (1, 1, "PCM-26B", -120, 360, 240, 22.00, 34.00, "B-01"),
        (2, 2, "MET-26C", -90, 280, 28, 34.00, 48.00, "C-04"),      # Low stock (28 <= 40)
        (3, 1, "ATV-26D", -100, 300, 75, 85.00, 115.00, "D-02"),
        (4, 0, "AZM-25X", -400, -9, 14, 90.00, 120.00, "A-05"),     # Expired (-9 days)!
        (5, 3, "INS-26E", -45, 22, 16, 520.00, 680.00, "COLD-01"),  # Expiring soon (22 days)
        (6, 1, "CTZ-26F", -60, 400, 95, 14.00, 22.00, "E-01"),
        (7, 2, "PAN-26G", -75, 310, 12, 65.00, 92.00, "F-03"),      # Low stock (12 <= 30)
        (8, 3, "SAL-26H", -150, 200, 0, 125.00, 165.00, "G-02"),    # Out of stock (0)!
        (9, 2, "VD3-26J", -30, 500, 80, 98.00, 135.00, "H-01"),
    ]

    inv_ids = {}
    for med_idx, sup_idx, batch_no, mfg_off, exp_off, qty, cost, sell, rack in batch_specs:
        mid = med_ids[med_idx]
        sid = sup_ids[sup_idx]
        inv_id = db.insert(
            """
            INSERT INTO inventory (
                medicine_id, supplier_id, batch_number, manufacture_date, expiry_date,
                quantity, cost_price, selling_price, rack_location, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?)
            """,
            (mid, sid, batch_no, offset_date(mfg_off), offset_date(exp_off), qty, cost, sell, rack, now, now),
        )
        inv_ids[batch_no] = (inv_id, mid, cost, sell)

        logged_qty = qty if qty > 0 else 20
        db.insert(
            """
            INSERT INTO purchase_items (
                purchase_id, medicine_id, inventory_id, batch_number, expiry_date,
                quantity, unit_cost, subtotal
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (purchase_id, mid, inv_id, batch_no, offset_date(exp_off), logged_qty, cost, round(logged_qty * cost, 2)),
        )
        db.insert(
            """
            INSERT INTO stock_transactions (
                medicine_id, inventory_id, transaction_type, quantity_change,
                balance_after, reference_type, reference_id, remarks, performed_by, created_at
            ) VALUES (?, ?, 'PURCHASE', ?, ?, 'PURCHASE', ?, ?, ?, ?)
            """,
            (mid, inv_id, logged_qty, logged_qty, purchase_id, f"Opening stock batch {batch_no}", admin_id, now),
        )

    # 5. Sample Sale (to populate Sales & Stock Transactions history)
    sale_id = db.insert(
        """
        INSERT INTO sales (
            invoice_number, customer_name, customer_phone, prescription_ref,
            sold_by, sale_date, total_amount, payment_method, notes, created_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, 'UPI', ?, ?)
        """,
        ("INV-2026-5001", "Kiran Deshpande", "+91-9765432100", "RX-8842", pharma_id, today_str(), 440.00, "Outpatient prescription billing", now),
    )

    sample_sale_lines = [
        ("PCM-26B", 5, 34.00, 240),
        ("CTZ-26F", 5, 22.00, 95),
        ("PAN-26G", 2, 92.00, 12),
    ]
    # Include a write-off/sale entry for SAL-26H so its 0 balance matches history
    for batch_no, sqty, sprice, bal in sample_sale_lines:
        inv_id, mid, _, _ = inv_ids[batch_no]
        db.insert(
            """
            INSERT INTO sale_items (sale_id, medicine_id, inventory_id, batch_number, quantity, unit_price, subtotal)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (sale_id, mid, inv_id, batch_no, sqty, sprice, round(sqty * sprice, 2)),
        )
        db.insert(
            """
            INSERT INTO stock_transactions (
                medicine_id, inventory_id, transaction_type, quantity_change,
                balance_after, reference_type, reference_id, remarks, performed_by, created_at
            ) VALUES (?, ?, 'SALE', ?, ?, 'SALE', ?, ?, ?, ?)
            """,
            (mid, inv_id, -sqty, bal, sale_id, f"Sold on invoice INV-2026-5001", pharma_id, now),
        )

    # Depleted Salbutamol batch history
    sal_inv_id, sal_mid, _, _ = inv_ids["SAL-26H"]
    db.insert(
        """
        INSERT INTO stock_transactions (
            medicine_id, inventory_id, transaction_type, quantity_change,
            balance_after, reference_type, reference_id, remarks, performed_by, created_at
        ) VALUES (?, ?, 'SALE', -20, 0, 'SALE', ?, 'All units dispensed to pulmonology ward', ?, ?)
        """,
        (sal_mid, sal_inv_id, sale_id, pharma_id, now),
    )

    db.commit()
    run_automated_monitoring(db, triggered_by=admin_id)


# ==============================================================================
# 7. FRONTEND STATIC & PAGE ROUTES
# ==============================================================================

PAGE_ROUTES = {
    "/": "index.html",
    "/index.html": "index.html",
    "/login": "login.html",
    "/login.html": "login.html",
    "/dashboard": "dashboard.html",
    "/dashboard.html": "dashboard.html",
    "/medicines": "medicines.html",
    "/medicines.html": "medicines.html",
    "/add_medicine": "add_medicine.html",
    "/add_medicine.html": "add_medicine.html",
    "/edit_medicine": "edit_medicine.html",
    "/edit_medicine.html": "edit_medicine.html",
    "/inventory": "inventory.html",
    "/inventory.html": "inventory.html",
    "/purchases": "purchases.html",
    "/purchases.html": "purchases.html",
    "/sales": "sales.html",
    "/sales.html": "sales.html",
    "/suppliers": "suppliers.html",
    "/suppliers.html": "suppliers.html",
    "/alerts": "alerts.html",
    "/alerts.html": "alerts.html",
    "/reports": "reports.html",
    "/reports.html": "reports.html",
}


@app.route("/css/<path:filename>")
def serve_css(filename):
    return send_from_directory(CSS_DIR, filename)


@app.route("/js/<path:filename>")
def serve_js(filename):
    return send_from_directory(JS_DIR, filename)


@app.route("/frontend/<path:filename>")
def serve_frontend_prefixed(filename):
    return send_from_directory(FRONTEND_DIR, filename)


for _route, _html_file in PAGE_ROUTES.items():
    def _make_view(target_file):
        def view_func():
            return send_from_directory(FRONTEND_DIR, target_file)
        return view_func

    app.add_url_rule(_route, endpoint=f"page_{_route}", view_func=_make_view(_html_file))


@app.route("/edit_medicine/<int:med_id>")
def serve_edit_medicine_with_id(med_id):
    return redirect(f"/edit_medicine.html?id={med_id}")


# ==============================================================================
# 8. AUTHENTICATION API ROUTES
# ==============================================================================


@app.route("/api/health", methods=["GET"])
def api_health():
    db = get_db()
    db.fetchone("SELECT 1 AS ok")
    return jsonify(
        {
            "status": "healthy",
            "app": "MediStock",
            "db_engine": DB_ENGINE,
            "aws_enabled": AWS_ENABLED,
            "timestamp": now_str(),
        }
    )


@app.route("/api/auth/csrf", methods=["GET"])
def api_csrf():
    return jsonify({"csrf_token": get_csrf_token()})


@app.route("/api/auth/me", methods=["GET"])
def api_me():
    token = get_csrf_token()
    user_id = session.get("user_id")
    if not user_id:
        return jsonify({"authenticated": False, "user": None, "csrf_token": token})

    db = get_db()
    user = db.fetchone(
        "SELECT id, full_name, username, email, role, is_active, last_login FROM users WHERE id = ?",
        (user_id,),
    )
    if not user or not user["is_active"]:
        session.clear()
        return jsonify({"authenticated": False, "user": None, "csrf_token": token})

    return jsonify({"authenticated": True, "user": user, "csrf_token": token})


@app.route("/api/auth/login", methods=["POST"])
@csrf_protect
def api_login():
    data = request.get_json(silent=True) or {}
    try:
        identifier = validate_str(data, "username", "Username or Email", max_len=150)
        password = validate_str(data, "password", "Password", max_len=150)
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    db = get_db()
    user = db.fetchone(
        """
        SELECT id, full_name, username, email, password_hash, role, is_active
        FROM users
        WHERE LOWER(username) = LOWER(?) OR LOWER(email) = LOWER(?)
        """,
        (identifier, identifier),
    )

    if not user or not check_password_hash(user["password_hash"], password):
        return jsonify({"error": "Invalid username/email or password."}), 401

    if not user["is_active"]:
        return jsonify({"error": "This account has been deactivated."}), 403

    session.permanent = True
    session["user_id"] = user["id"]
    session["role"] = user["role"]
    new_csrf = secrets.token_urlsafe(32)
    session["csrf_token"] = new_csrf

    db.execute("UPDATE users SET last_login = ? WHERE id = ?", (now_str(), user["id"])).close()
    db.commit()

    return jsonify(
        {
            "message": "Login successful.",
            "csrf_token": new_csrf,
            "user": {
                "id": user["id"],
                "full_name": user["full_name"],
                "username": user["username"],
                "email": user["email"],
                "role": user["role"],
            },
        }
    )


@app.route("/api/auth/register", methods=["POST"])
@csrf_protect
def api_register():
    data = request.get_json(silent=True) or {}
    try:
        full_name = validate_str(data, "full_name", "Full Name", max_len=120)
        username = validate_str(data, "username", "Username", max_len=60)
        email = validate_str(data, "email", "Email", max_len=150)
        password = validate_str(data, "password", "Password", max_len=150)
        if not re.match(r"^[A-Za-z0-9_.-]{3,60}$", username):
            raise ValueError("Username must be 3-60 characters (letters, numbers, _, ., -).")
        if "@" not in email or "." not in email:
            raise ValueError("Please enter a valid email address.")
        if len(password) < 6:
            raise ValueError("Password must be at least 6 characters.")
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    db = get_db()
    dup = db.fetchone(
        "SELECT id FROM users WHERE LOWER(username) = LOWER(?) OR LOWER(email) = LOWER(?)",
        (username, email),
    )
    if dup:
        return jsonify({"error": "Username or email is already registered."}), 409

    uid = db.insert(
        """
        INSERT INTO users (full_name, username, email, password_hash, role, is_active, created_at)
        VALUES (?, ?, ?, ?, 'staff', 1, ?)
        """,
        (full_name, username, email, generate_password_hash(password), now_str()),
    )
    db.commit()

    return jsonify({"message": "Account registered successfully. You can now sign in.", "user_id": uid}), 201


@app.route("/api/auth/logout", methods=["POST"])
@csrf_protect
def api_logout():
    session.clear()
    new_token = get_csrf_token()
    return jsonify({"message": "Logged out successfully.", "csrf_token": new_token})


# ==============================================================================
# 9. DASHBOARD API ROUTE
# ==============================================================================


@app.route("/api/dashboard", methods=["GET"])
@login_required
def api_dashboard():
    db = get_db()
    today_iso = today_str()
    exp_limit_iso = (datetime.date.today() + datetime.timedelta(days=EXPIRY_WARNING_DAYS)).strftime("%Y-%m-%d")

    total_medicines = db.fetchone("SELECT COUNT(*) AS cnt FROM medicines WHERE is_active = 1")["cnt"]
    total_suppliers = db.fetchone("SELECT COUNT(*) AS cnt FROM suppliers WHERE status = 'ACTIVE'")["cnt"]

    stock_summary = db.fetchone(
        """
        SELECT
            COALESCE(SUM(CASE WHEN quantity > 0 AND status NOT IN ('EXPIRED', 'QUARANTINE') AND expiry_date > ? THEN quantity ELSE 0 END), 0) AS usable_units,
            COALESCE(SUM(CASE WHEN quantity > 0 AND status NOT IN ('EXPIRED', 'QUARANTINE') AND expiry_date > ? THEN quantity * selling_price ELSE 0 END), 0) AS inventory_value,
            COALESCE(SUM(CASE WHEN quantity > 0 AND (expiry_date <= ? OR status = 'EXPIRED') THEN 1 ELSE 0 END), 0) AS expired_batches,
            COALESCE(SUM(CASE WHEN quantity > 0 AND expiry_date > ? AND expiry_date <= ? THEN 1 ELSE 0 END), 0) AS expiring_soon_batches
        FROM inventory
        """,
        (today_iso, today_iso, today_iso, today_iso, exp_limit_iso),
    )

    med_health = db.fetchall(
        """
        SELECT m.id, m.min_stock_level,
               COALESCE(SUM(CASE WHEN i.quantity > 0 AND i.status NOT IN ('EXPIRED', 'QUARANTINE') AND i.expiry_date > ? THEN i.quantity ELSE 0 END), 0) AS avail
        FROM medicines m
        LEFT JOIN inventory i ON i.medicine_id = m.id
        WHERE m.is_active = 1
        GROUP BY m.id, m.min_stock_level
        """,
        (today_iso,),
    )

    healthy_count = 0
    low_stock_count = 0
    out_of_stock_count = 0
    for row in med_health:
        avail = int(row["avail"] or 0)
        min_lvl = int(row["min_stock_level"] or 0)
        if avail == 0:
            out_of_stock_count += 1
        elif avail <= min_lvl:
            low_stock_count += 1
        else:
            healthy_count += 1

    active_alerts_count = db.fetchone(
        "SELECT COUNT(*) AS cnt FROM alerts WHERE status IN ('ACTIVE', 'ACKNOWLEDGED')"
    )["cnt"]

    sales_today = db.fetchone(
        "SELECT COALESCE(SUM(total_amount), 0) AS total, COUNT(*) AS cnt FROM sales WHERE sale_date = ?",
        (today_iso,),
    )
    purchases_month = db.fetchone(
        "SELECT COALESCE(SUM(total_amount), 0) AS total, COUNT(*) AS cnt FROM purchases WHERE purchase_date >= ?",
        (today_iso[:7] + "-01",),
    )

    category_breakdown = db.fetchall(
        """
        SELECT m.category,
               COALESCE(SUM(CASE WHEN i.quantity > 0 AND i.status NOT IN ('EXPIRED', 'QUARANTINE') AND i.expiry_date > ? THEN i.quantity ELSE 0 END), 0) AS total_qty
        FROM medicines m
        LEFT JOIN inventory i ON i.medicine_id = m.id
        WHERE m.is_active = 1
        GROUP BY m.category
        ORDER BY total_qty DESC
        """,
        (today_iso,),
    )

    recent_alerts = db.fetchall(
        """
        SELECT a.id, a.alert_type, a.severity, a.title, a.message, a.status, a.created_at,
               m.name AS medicine_name
        FROM alerts a
        JOIN medicines m ON m.id = a.medicine_id
        WHERE a.status IN ('ACTIVE', 'ACKNOWLEDGED')
        ORDER BY CASE a.severity WHEN 'CRITICAL' THEN 1 WHEN 'HIGH' THEN 2 WHEN 'MEDIUM' THEN 3 ELSE 4 END,
                 a.id DESC
        LIMIT 6
        """
    )

    recent_transactions = db.fetchall(
        """
        SELECT st.id, st.transaction_type, st.quantity_change, st.balance_after, st.remarks, st.created_at,
               m.name AS medicine_name, i.batch_number, u.full_name AS performed_by_name
        FROM stock_transactions st
        JOIN medicines m ON m.id = st.medicine_id
        JOIN inventory i ON i.id = st.inventory_id
        JOIN users u ON u.id = st.performed_by
        ORDER BY st.id DESC
        LIMIT 8
        """
    )

    return jsonify(
        {
            "kpis": {
                "total_medicines": total_medicines,
                "total_suppliers": total_suppliers,
                "usable_units": int(stock_summary["usable_units"] or 0),
                "inventory_value": round(float(stock_summary["inventory_value"] or 0), 2),
                "low_stock_count": low_stock_count,
                "out_of_stock_count": out_of_stock_count,
                "healthy_count": healthy_count,
                "expiring_soon_batches": int(stock_summary["expiring_soon_batches"] or 0),
                "expired_batches": int(stock_summary["expired_batches"] or 0),
                "active_alerts": active_alerts_count,
                "today_sales_amount": round(float(sales_today["total"] or 0), 2),
                "today_sales_count": int(sales_today["cnt"] or 0),
                "month_purchases_amount": round(float(purchases_month["total"] or 0), 2),
            },
            "charts": {
                "stock_health": {
                    "healthy": healthy_count,
                    "low_stock": low_stock_count,
                    "out_of_stock": out_of_stock_count,
                },
                "category_breakdown": category_breakdown,
            },
            "recent_alerts": recent_alerts,
            "recent_transactions": recent_transactions,
            "aws": {
                "db_engine": "AWS RDS (MySQL)" if DB_ENGINE == "mysql" else "SQLite (Local Dev)",
                "aws_enabled": AWS_ENABLED,
                "s3_bucket": AWS_S3_BUCKET,
                "sns_configured": bool(AWS_SNS_TOPIC_ARN),
            },
        }
    )


# ==============================================================================
# 10. MEDICINE MANAGEMENT API ROUTES
# ==============================================================================


@app.route("/api/medicines", methods=["GET"])
@login_required
def api_list_medicines():
    db = get_db()
    today_iso = today_str()
    search = request.args.get("search", "").strip()
    category = request.args.get("category", "").strip()
    stock_filter = request.args.get("status", "").strip().upper()

    sql = """
        SELECT m.*,
               COALESCE(SUM(CASE WHEN i.quantity > 0 AND i.status NOT IN ('EXPIRED', 'QUARANTINE') AND i.expiry_date > ? THEN i.quantity ELSE 0 END), 0) AS available_stock,
               COALESCE(SUM(CASE WHEN i.quantity > 0 THEN i.quantity ELSE 0 END), 0) AS physical_stock,
               MIN(CASE WHEN i.quantity > 0 AND i.expiry_date > ? THEN i.expiry_date ELSE NULL END) AS nearest_expiry,
               COUNT(CASE WHEN i.quantity > 0 THEN 1 ELSE NULL END) AS active_batches
        FROM medicines m
        LEFT JOIN inventory i ON i.medicine_id = m.id
        WHERE m.is_active = 1
    """
    params = [today_iso, today_iso]

    if search:
        sql += " AND (LOWER(m.name) LIKE LOWER(?) OR LOWER(m.generic_name) LIKE LOWER(?) OR LOWER(m.manufacturer) LIKE LOWER(?))"
        like = f"%{search}%"
        params.extend([like, like, like])

    if category and category.lower() != "all":
        sql += " AND m.category = ?"
        params.append(category)

    sql += """
        GROUP BY m.id, m.name, m.generic_name, m.category, m.manufacturer, m.dosage_form,
                 m.unit, m.unit_price, m.min_stock_level, m.reorder_quantity, m.storage_condition,
                 m.description, m.requires_prescription, m.is_active, m.created_at, m.updated_at
        ORDER BY m.name ASC
    """

    rows = db.fetchall(sql, tuple(params))
    result = []
    for r in rows:
        avail = int(r["available_stock"] or 0)
        min_lvl = int(r["min_stock_level"] or 0)
        if avail == 0:
            stock_status = "OUT_OF_STOCK"
        elif avail <= min_lvl:
            stock_status = "LOW_STOCK"
        else:
            stock_status = "IN_STOCK"

        if stock_filter and stock_filter != "ALL" and stock_status != stock_filter:
            continue

        r["available_stock"] = avail
        r["physical_stock"] = int(r["physical_stock"] or 0)
        r["unit_price"] = round(float(r["unit_price"] or 0), 2)
        r["stock_status"] = stock_status
        result.append(r)

    categories = [
        c["category"]
        for c in db.fetchall("SELECT DISTINCT category FROM medicines WHERE is_active = 1 ORDER BY category ASC")
    ]
    return jsonify({"medicines": result, "categories": categories})


@app.route("/api/medicines/<int:med_id>", methods=["GET"])
@login_required
def api_get_medicine(med_id):
    db = get_db()
    med = db.fetchone("SELECT * FROM medicines WHERE id = ? AND is_active = 1", (med_id,))
    if not med:
        return jsonify({"error": "Medicine not found."}), 404

    batches = db.fetchall(
        """
        SELECT i.*, s.name AS supplier_name
        FROM inventory i
        LEFT JOIN suppliers s ON s.id = i.supplier_id
        WHERE i.medicine_id = ?
        ORDER BY i.expiry_date ASC
        """,
        (med_id,),
    )
    med["unit_price"] = round(float(med["unit_price"] or 0), 2)
    return jsonify({"medicine": med, "batches": batches})


@app.route("/api/medicines", methods=["POST"])
@login_required
@csrf_protect
@role_required("admin", "pharmacist")
def api_create_medicine():
    data = request.get_json(silent=True) or {}
    try:
        name = validate_str(data, "name", "Medicine Name", max_len=160)
        generic_name = validate_str(data, "generic_name", "Generic Name", max_len=160)
        category = validate_str(data, "category", "Category", max_len=80)
        manufacturer = validate_str(data, "manufacturer", "Manufacturer", max_len=140)
        dosage_form = validate_str(data, "dosage_form", "Dosage Form", required=False, max_len=60) or "Tablet"
        unit = validate_str(data, "unit", "Unit", required=False, max_len=40) or "Strip"
        unit_price = validate_float(data, "unit_price", "Unit Price", min_val=0.01)
        min_stock_level = validate_int(data, "min_stock_level", "Minimum Stock Level", min_val=0)
        reorder_quantity = validate_int(data, "reorder_quantity", "Reorder Quantity", min_val=1)
        storage_condition = validate_str(data, "storage_condition", "Storage Condition", required=False, max_len=120) or "Room Temperature"
        description = validate_str(data, "description", "Description", required=False, max_len=1000)
        requires_prescription = 1 if data.get("requires_prescription") else 0

        # Optional initial batch
        init_batch = str(data.get("initial_batch_number", "")).strip()
        init_qty = 0
        init_expiry = ""
        init_supplier_id = data.get("initial_supplier_id") or None
        if init_batch:
            init_qty = validate_int(data, "initial_quantity", "Initial Batch Quantity", min_val=1)
            init_expiry = validate_date(data, "initial_expiry_date", "Initial Expiry Date")
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    db = get_db()
    now = now_str()

    dup = db.fetchone(
        "SELECT id FROM medicines WHERE LOWER(name) = LOWER(?) AND LOWER(manufacturer) = LOWER(?) AND is_active = 1",
        (name, manufacturer),
    )
    if dup:
        return jsonify({"error": "A medicine with this name and manufacturer already exists."}), 409

    med_id = db.insert(
        """
        INSERT INTO medicines (
            name, generic_name, category, manufacturer, dosage_form, unit,
            unit_price, min_stock_level, reorder_quantity, storage_condition,
            description, requires_prescription, is_active, created_at, updated_at
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
        """,
        (
            name,
            generic_name,
            category,
            manufacturer,
            dosage_form,
            unit,
            unit_price,
            min_stock_level,
            reorder_quantity,
            storage_condition,
            description,
            requires_prescription,
            now,
            now,
        ),
    )

    if init_batch:
        cost_price = round(unit_price * 0.75, 2)
        if data.get("initial_cost_price") not in (None, ""):
            try:
                cost_price = validate_float(data, "initial_cost_price", "Cost Price", min_val=0.0)
            except ValueError as err:
                db.rollback()
                return jsonify({"error": str(err)}), 400

        inv_id = db.insert(
            """
            INSERT INTO inventory (
                medicine_id, supplier_id, batch_number, manufacture_date, expiry_date,
                quantity, cost_price, selling_price, rack_location, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?)
            """,
            (
                med_id,
                int(init_supplier_id) if init_supplier_id else None,
                init_batch,
                str(data.get("initial_manufacture_date", "")).strip() or None,
                init_expiry,
                init_qty,
                cost_price,
                unit_price,
                str(data.get("rack_location", "A1")).strip() or "A1",
                now,
                now,
            ),
        )
        db.insert(
            """
            INSERT INTO stock_transactions (
                medicine_id, inventory_id, transaction_type, quantity_change,
                balance_after, reference_type, reference_id, remarks, performed_by, created_at
            ) VALUES (?, ?, 'ADJUSTMENT_IN', ?, ?, 'INITIAL_BATCH', ?, ?, ?, ?)
            """,
            (med_id, inv_id, init_qty, init_qty, inv_id, f"Initial batch {init_batch}", g.current_user["id"], now),
        )

    db.commit()
    monitor = run_automated_monitoring(db, triggered_by=g.current_user["id"])
    return jsonify({"message": "Medicine added successfully.", "id": med_id, "monitoring": monitor}), 201


@app.route("/api/medicines/<int:med_id>", methods=["PUT"])
@login_required
@csrf_protect
@role_required("admin", "pharmacist")
def api_update_medicine(med_id):
    db = get_db()
    existing = db.fetchone("SELECT id FROM medicines WHERE id = ? AND is_active = 1", (med_id,))
    if not existing:
        return jsonify({"error": "Medicine not found."}), 404

    data = request.get_json(silent=True) or {}
    try:
        name = validate_str(data, "name", "Medicine Name", max_len=160)
        generic_name = validate_str(data, "generic_name", "Generic Name", max_len=160)
        category = validate_str(data, "category", "Category", max_len=80)
        manufacturer = validate_str(data, "manufacturer", "Manufacturer", max_len=140)
        dosage_form = validate_str(data, "dosage_form", "Dosage Form", required=False, max_len=60) or "Tablet"
        unit = validate_str(data, "unit", "Unit", required=False, max_len=40) or "Strip"
        unit_price = validate_float(data, "unit_price", "Unit Price", min_val=0.01)
        min_stock_level = validate_int(data, "min_stock_level", "Minimum Stock Level", min_val=0)
        reorder_quantity = validate_int(data, "reorder_quantity", "Reorder Quantity", min_val=1)
        storage_condition = validate_str(data, "storage_condition", "Storage Condition", required=False, max_len=120) or "Room Temperature"
        description = validate_str(data, "description", "Description", required=False, max_len=1000)
        requires_prescription = 1 if data.get("requires_prescription") else 0
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    db.execute(
        """
        UPDATE medicines
        SET name = ?, generic_name = ?, category = ?, manufacturer = ?, dosage_form = ?,
            unit = ?, unit_price = ?, min_stock_level = ?, reorder_quantity = ?,
            storage_condition = ?, description = ?, requires_prescription = ?, updated_at = ?
        WHERE id = ?
        """,
        (
            name,
            generic_name,
            category,
            manufacturer,
            dosage_form,
            unit,
            unit_price,
            min_stock_level,
            reorder_quantity,
            storage_condition,
            description,
            requires_prescription,
            now_str(),
            med_id,
        ),
    ).close()
    db.commit()
    monitor = run_automated_monitoring(db, triggered_by=g.current_user["id"])
    return jsonify({"message": "Medicine updated successfully.", "monitoring": monitor})


@app.route("/api/medicines/<int:med_id>", methods=["DELETE"])
@login_required
@csrf_protect
@role_required("admin")
def api_delete_medicine(med_id):
    db = get_db()
    existing = db.fetchone("SELECT id, name FROM medicines WHERE id = ? AND is_active = 1", (med_id,))
    if not existing:
        return jsonify({"error": "Medicine not found."}), 404

    now = now_str()
    db.execute("UPDATE medicines SET is_active = 0, updated_at = ? WHERE id = ?", (now, med_id)).close()
    db.execute(
        """
        UPDATE alerts
        SET status = 'RESOLVED', resolved_at = ?, resolved_by = ?, updated_at = ?
        WHERE medicine_id = ? AND status IN ('ACTIVE', 'ACKNOWLEDGED')
        """,
        (now, g.current_user["id"], now, med_id),
    ).close()
    db.commit()
    return jsonify({"message": f"Medicine '{existing['name']}' archived successfully."})


# ==============================================================================
# 11. SUPPLIER MANAGEMENT API ROUTES
# ==============================================================================


@app.route("/api/suppliers", methods=["GET"])
@login_required
def api_list_suppliers():
    db = get_db()
    search = request.args.get("search", "").strip()
    sql = """
        SELECT s.*, COUNT(p.id) AS total_orders, COALESCE(SUM(p.total_amount), 0) AS total_purchased
        FROM suppliers s
        LEFT JOIN purchases p ON p.supplier_id = s.id
        WHERE 1=1
    """
    params = []
    if search:
        sql += " AND (LOWER(s.name) LIKE LOWER(?) OR LOWER(s.contact_person) LIKE LOWER(?) OR LOWER(s.phone) LIKE LOWER(?))"
        like = f"%{search}%"
        params.extend([like, like, like])
    sql += " GROUP BY s.id, s.name, s.contact_person, s.email, s.phone, s.address, s.license_number, s.status, s.created_at ORDER BY s.name ASC"
    rows = db.fetchall(sql, tuple(params))
    for r in rows:
        r["total_purchased"] = round(float(r["total_purchased"] or 0), 2)
    return jsonify({"suppliers": rows})


@app.route("/api/suppliers", methods=["POST"])
@login_required
@csrf_protect
@role_required("admin", "pharmacist")
def api_create_supplier():
    data = request.get_json(silent=True) or {}
    try:
        name = validate_str(data, "name", "Supplier Name", max_len=150)
        contact_person = validate_str(data, "contact_person", "Contact Person", max_len=120)
        phone = validate_str(data, "phone", "Phone", max_len=40)
        email = validate_str(data, "email", "Email", required=False, max_len=150)
        address = validate_str(data, "address", "Address", required=False, max_len=500)
        license_number = validate_str(data, "license_number", "Drug License Number", required=False, max_len=80)
        status = validate_str(data, "status", "Status", required=False, max_len=20).upper() or "ACTIVE"
        if status not in ("ACTIVE", "INACTIVE"):
            status = "ACTIVE"
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    db = get_db()
    sid = db.insert(
        """
        INSERT INTO suppliers (name, contact_person, email, phone, address, license_number, status, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (name, contact_person, email, phone, address, license_number, status, now_str()),
    )
    db.commit()
    return jsonify({"message": "Supplier created successfully.", "id": sid}), 201


@app.route("/api/suppliers/<int:sup_id>", methods=["PUT"])
@login_required
@csrf_protect
@role_required("admin", "pharmacist")
def api_update_supplier(sup_id):
    db = get_db()
    if not db.fetchone("SELECT id FROM suppliers WHERE id = ?", (sup_id,)):
        return jsonify({"error": "Supplier not found."}), 404

    data = request.get_json(silent=True) or {}
    try:
        name = validate_str(data, "name", "Supplier Name", max_len=150)
        contact_person = validate_str(data, "contact_person", "Contact Person", max_len=120)
        phone = validate_str(data, "phone", "Phone", max_len=40)
        email = validate_str(data, "email", "Email", required=False, max_len=150)
        address = validate_str(data, "address", "Address", required=False, max_len=500)
        license_number = validate_str(data, "license_number", "Drug License Number", required=False, max_len=80)
        status = validate_str(data, "status", "Status", required=False, max_len=20).upper() or "ACTIVE"
        if status not in ("ACTIVE", "INACTIVE"):
            status = "ACTIVE"
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    db.execute(
        """
        UPDATE suppliers
        SET name = ?, contact_person = ?, email = ?, phone = ?, address = ?, license_number = ?, status = ?
        WHERE id = ?
        """,
        (name, contact_person, email, phone, address, license_number, status, sup_id),
    ).close()
    db.commit()
    return jsonify({"message": "Supplier updated successfully."})


@app.route("/api/suppliers/<int:sup_id>", methods=["DELETE"])
@login_required
@csrf_protect
@role_required("admin")
def api_delete_supplier(sup_id):
    db = get_db()
    if not db.fetchone("SELECT id FROM suppliers WHERE id = ?", (sup_id,)):
        return jsonify({"error": "Supplier not found."}), 404

    has_purchases = db.fetchone("SELECT COUNT(*) AS cnt FROM purchases WHERE supplier_id = ?", (sup_id,))["cnt"]
    if has_purchases > 0:
        db.execute("UPDATE suppliers SET status = 'INACTIVE' WHERE id = ?", (sup_id,)).close()
        db.commit()
        return jsonify({"message": "Supplier has purchase history and was marked INACTIVE instead of deleting."})

    db.execute("DELETE FROM suppliers WHERE id = ?", (sup_id,)).close()
    db.commit()
    return jsonify({"message": "Supplier deleted successfully."})


# ==============================================================================
# 12. BATCH-WISE INVENTORY MANAGEMENT API ROUTES
# ==============================================================================


@app.route("/api/inventory", methods=["GET"])
@login_required
def api_list_inventory():
    db = get_db()
    search = request.args.get("search", "").strip()
    filter_type = request.args.get("filter", "ALL").strip().upper()
    today = datetime.date.today()

    sql = """
        SELECT i.*, m.name AS medicine_name, m.generic_name, m.category, m.unit,
               m.min_stock_level, s.name AS supplier_name
        FROM inventory i
        JOIN medicines m ON m.id = i.medicine_id
        LEFT JOIN suppliers s ON s.id = i.supplier_id
        WHERE m.is_active = 1
    """
    params = []
    if search:
        sql += " AND (LOWER(m.name) LIKE LOWER(?) OR LOWER(i.batch_number) LIKE LOWER(?) OR LOWER(m.category) LIKE LOWER(?))"
        like = f"%{search}%"
        params.extend([like, like, like])
    sql += " ORDER BY i.expiry_date ASC, m.name ASC"

    rows = db.fetchall(sql, tuple(params))

    # Pre-compute usable medicine totals for low-stock indicator
    today_iso = today.strftime("%Y-%m-%d")
    med_totals = {}
    for t in db.fetchall(
        """
        SELECT medicine_id,
               COALESCE(SUM(CASE WHEN quantity > 0 AND status NOT IN ('EXPIRED', 'QUARANTINE') AND expiry_date > ? THEN quantity ELSE 0 END), 0) AS avail
        FROM inventory GROUP BY medicine_id
        """,
        (today_iso,),
    ):
        med_totals[t["medicine_id"]] = int(t["avail"] or 0)

    items = []
    for r in rows:
        exp = datetime.datetime.strptime(r["expiry_date"], "%Y-%m-%d").date()
        days_left = (exp - today).days
        qty = int(r["quantity"])
        med_avail = med_totals.get(r["medicine_id"], 0)
        min_lvl = int(r["min_stock_level"] or 0)

        if qty <= 0:
            health = "DEPLETED"
        elif days_left <= 0 or r["status"] == "EXPIRED":
            health = "EXPIRED"
        elif days_left <= EXPIRY_WARNING_DAYS:
            health = "EXPIRING_SOON"
        elif med_avail <= min_lvl:
            health = "LOW_STOCK"
        else:
            health = "HEALTHY"

        if filter_type != "ALL" and health != filter_type:
            continue

        r["days_to_expiry"] = days_left
        r["health_status"] = health
        r["medicine_total_usable"] = med_avail
        r["cost_price"] = round(float(r["cost_price"] or 0), 2)
        r["selling_price"] = round(float(r["selling_price"] or 0), 2)
        items.append(r)

    return jsonify({"inventory": items})


@app.route("/api/inventory/batches", methods=["POST"])
@login_required
@csrf_protect
@role_required("admin", "pharmacist")
def api_add_inventory_batch():
    data = request.get_json(silent=True) or {}
    try:
        medicine_id = validate_int(data, "medicine_id", "Medicine", min_val=1)
        batch_number = validate_str(data, "batch_number", "Batch Number", max_len=80)
        expiry_date = validate_date(data, "expiry_date", "Expiry Date")
        manufacture_date = validate_date(data, "manufacture_date", "Manufacture Date", required=False)
        quantity = validate_int(data, "quantity", "Quantity", min_val=1)
        cost_price = validate_float(data, "cost_price", "Cost Price", min_val=0.0)
        selling_price = validate_float(data, "selling_price", "Selling Price", min_val=0.01)
        rack_location = validate_str(data, "rack_location", "Rack Location", required=False, max_len=60) or "A1"
        supplier_id = int(data["supplier_id"]) if data.get("supplier_id") else None
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    db = get_db()
    if not db.fetchone("SELECT id FROM medicines WHERE id = ? AND is_active = 1", (medicine_id,)):
        return jsonify({"error": "Selected medicine not found."}), 404

    now = now_str()
    existing = db.fetchone(
        "SELECT id, quantity FROM inventory WHERE medicine_id = ? AND batch_number = ?",
        (medicine_id, batch_number),
    )

    if existing:
        new_qty = int(existing["quantity"]) + quantity
        db.execute(
            """
            UPDATE inventory
            SET quantity = ?, expiry_date = ?, cost_price = ?, selling_price = ?,
                rack_location = ?, status = 'ACTIVE', updated_at = ?
            WHERE id = ?
            """,
            (new_qty, expiry_date, cost_price, selling_price, rack_location, now, existing["id"]),
        ).close()
        inv_id = existing["id"]
    else:
        inv_id = db.insert(
            """
            INSERT INTO inventory (
                medicine_id, supplier_id, batch_number, manufacture_date, expiry_date,
                quantity, cost_price, selling_price, rack_location, status, created_at, updated_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?)
            """,
            (
                medicine_id,
                supplier_id,
                batch_number,
                manufacture_date or None,
                expiry_date,
                quantity,
                cost_price,
                selling_price,
                rack_location,
                now,
                now,
            ),
        )
        new_qty = quantity

    db.insert(
        """
        INSERT INTO stock_transactions (
            medicine_id, inventory_id, transaction_type, quantity_change,
            balance_after, reference_type, reference_id, remarks, performed_by, created_at
        ) VALUES (?, ?, 'ADJUSTMENT_IN', ?, ?, 'MANUAL_BATCH', ?, ?, ?, ?)
        """,
        (medicine_id, inv_id, quantity, new_qty, inv_id, f"Added batch {batch_number}", g.current_user["id"], now),
    )
    db.commit()
    monitor = run_automated_monitoring(db, triggered_by=g.current_user["id"])
    return jsonify({"message": "Inventory batch saved successfully.", "id": inv_id, "monitoring": monitor}), 201


@app.route("/api/inventory/<int:inv_id>/adjust", methods=["POST"])
@login_required
@csrf_protect
@role_required("admin", "pharmacist")
def api_adjust_inventory(inv_id):
    db = get_db()
    batch = db.fetchone("SELECT * FROM inventory WHERE id = ?", (inv_id,))
    if not batch:
        return jsonify({"error": "Inventory batch not found."}), 404

    data = request.get_json(silent=True) or {}
    try:
        action = validate_str(data, "action", "Adjustment Action", max_len=30).upper()
        remarks = validate_str(data, "remarks", "Remarks", required=False, max_len=300) or "Manual stock adjustment"
        qty = validate_int(data, "quantity", "Quantity", min_val=1)
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    current_qty = int(batch["quantity"])
    now = now_str()

    if action == "ADD":
        new_qty = current_qty + qty
        delta = qty
        tx_type = "ADJUSTMENT_IN"
        new_status = "ACTIVE"
    elif action == "DEDUCT":
        if qty > current_qty:
            return jsonify({"error": f"Cannot deduct {qty}; only {current_qty} available in batch."}), 400
        new_qty = current_qty - qty
        delta = -qty
        tx_type = "ADJUSTMENT_OUT"
        new_status = "DEPLETED" if new_qty == 0 else batch["status"]
    elif action == "WRITE_OFF":
        if qty > current_qty:
            return jsonify({"error": f"Cannot write off {qty}; only {current_qty} available in batch."}), 400
        new_qty = current_qty - qty
        delta = -qty
        tx_type = "EXPIRED_WRITE_OFF"
        new_status = "DEPLETED" if new_qty == 0 else "QUARANTINE"
    else:
        return jsonify({"error": "Action must be ADD, DEDUCT, or WRITE_OFF."}), 400

    db.execute(
        "UPDATE inventory SET quantity = ?, status = ?, updated_at = ? WHERE id = ?",
        (new_qty, new_status, now, inv_id),
    ).close()
    db.insert(
        """
        INSERT INTO stock_transactions (
            medicine_id, inventory_id, transaction_type, quantity_change,
            balance_after, reference_type, reference_id, remarks, performed_by, created_at
        ) VALUES (?, ?, ?, ?, ?, 'ADJUSTMENT', ?, ?, ?, ?)
        """,
        (batch["medicine_id"], inv_id, tx_type, delta, new_qty, inv_id, remarks, g.current_user["id"], now),
    )
    db.commit()
    monitor = run_automated_monitoring(db, triggered_by=g.current_user["id"])
    return jsonify({"message": "Stock adjustment recorded.", "new_quantity": new_qty, "monitoring": monitor})


@app.route("/api/transactions", methods=["GET"])
@login_required
def api_list_transactions():
    db = get_db()
    rows = db.fetchall(
        """
        SELECT st.*, m.name AS medicine_name, i.batch_number, u.full_name AS performed_by_name
        FROM stock_transactions st
        JOIN medicines m ON m.id = st.medicine_id
        JOIN inventory i ON i.id = st.inventory_id
        JOIN users u ON u.id = st.performed_by
        ORDER BY st.id DESC
        LIMIT 100
        """
    )
    return jsonify({"transactions": rows})


# ==============================================================================
# 13. PURCHASE MANAGEMENT API ROUTES
# ==============================================================================


@app.route("/api/purchases", methods=["GET"])
@login_required
def api_list_purchases():
    db = get_db()
    purchases = db.fetchall(
        """
        SELECT p.*, s.name AS supplier_name, u.full_name AS purchased_by_name,
               COUNT(pi.id) AS items_count
        FROM purchases p
        JOIN suppliers s ON s.id = p.supplier_id
        JOIN users u ON u.id = p.purchased_by
        LEFT JOIN purchase_items pi ON pi.purchase_id = p.id
        GROUP BY p.id, p.invoice_number, p.supplier_id, p.purchased_by, p.purchase_date,
                 p.total_amount, p.payment_status, p.notes, p.created_at, s.name, u.full_name
        ORDER BY p.id DESC
        """
    )
    for p in purchases:
        p["total_amount"] = round(float(p["total_amount"] or 0), 2)
    return jsonify({"purchases": purchases})


@app.route("/api/purchases/<int:purchase_id>", methods=["GET"])
@login_required
def api_get_purchase(purchase_id):
    db = get_db()
    purchase = db.fetchone(
        """
        SELECT p.*, s.name AS supplier_name, u.full_name AS purchased_by_name
        FROM purchases p
        JOIN suppliers s ON s.id = p.supplier_id
        JOIN users u ON u.id = p.purchased_by
        WHERE p.id = ?
        """,
        (purchase_id,),
    )
    if not purchase:
        return jsonify({"error": "Purchase order not found."}), 404

    items = db.fetchall(
        """
        SELECT pi.*, m.name AS medicine_name, m.unit
        FROM purchase_items pi
        JOIN medicines m ON m.id = pi.medicine_id
        WHERE pi.purchase_id = ?
        """,
        (purchase_id,),
    )
    purchase["total_amount"] = round(float(purchase["total_amount"] or 0), 2)
    for it in items:
        it["unit_cost"] = round(float(it["unit_cost"]), 2)
        it["subtotal"] = round(float(it["subtotal"]), 2)
    return jsonify({"purchase": purchase, "items": items})


@app.route("/api/purchases", methods=["POST"])
@login_required
@csrf_protect
@role_required("admin", "pharmacist")
def api_create_purchase():
    data = request.get_json(silent=True) or {}
    items = data.get("items") or []
    if not isinstance(items, list) or len(items) == 0:
        return jsonify({"error": "At least one purchase item is required."}), 400

    try:
        supplier_id = validate_int(data, "supplier_id", "Supplier", min_val=1)
        invoice_number = validate_str(data, "invoice_number", "Invoice Number", max_len=80)
        purchase_date = validate_date(data, "purchase_date", "Purchase Date")
        payment_status = validate_str(data, "payment_status", "Payment Status", required=False, max_len=30).upper() or "PAID"
        notes = validate_str(data, "notes", "Notes", required=False, max_len=500)
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    db = get_db()
    if not db.fetchone("SELECT id FROM suppliers WHERE id = ?", (supplier_id,)):
        return jsonify({"error": "Selected supplier not found."}), 404
    if db.fetchone("SELECT id FROM purchases WHERE invoice_number = ?", (invoice_number,)):
        return jsonify({"error": f"Purchase invoice '{invoice_number}' already exists."}), 409

    now = now_str()
    try:
        validated_lines = []
        total_amount = 0.0
        for idx, line in enumerate(items, start=1):
            med_id = validate_int(line, "medicine_id", f"Item #{idx} Medicine", min_val=1)
            batch_no = validate_str(line, "batch_number", f"Item #{idx} Batch Number", max_len=80)
            exp_date = validate_date(line, "expiry_date", f"Item #{idx} Expiry Date")
            mfg_date = validate_date(line, "manufacture_date", f"Item #{idx} Manufacture Date", required=False)
            qty = validate_int(line, "quantity", f"Item #{idx} Quantity", min_val=1)
            unit_cost = validate_float(line, "unit_cost", f"Item #{idx} Unit Cost", min_val=0.01)
            rack = validate_str(line, "rack_location", f"Item #{idx} Rack", required=False, max_len=60) or "A1"

            med = db.fetchone("SELECT id, unit_price FROM medicines WHERE id = ? AND is_active = 1", (med_id,))
            if not med:
                raise ValueError(f"Item #{idx}: Medicine not found.")

            selling_price = float(med["unit_price"])
            if line.get("selling_price") not in (None, ""):
                selling_price = validate_float(line, "selling_price", f"Item #{idx} Selling Price", min_val=0.01)

            subtotal = round(qty * unit_cost, 2)
            total_amount = round(total_amount + subtotal, 2)
            validated_lines.append(
                {
                    "medicine_id": med_id,
                    "batch_number": batch_no,
                    "expiry_date": exp_date,
                    "manufacture_date": mfg_date or None,
                    "quantity": qty,
                    "unit_cost": unit_cost,
                    "selling_price": selling_price,
                    "rack_location": rack,
                    "subtotal": subtotal,
                }
            )

        purchase_id = db.insert(
            """
            INSERT INTO purchases (
                invoice_number, supplier_id, purchased_by, purchase_date,
                total_amount, payment_status, notes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (invoice_number, supplier_id, g.current_user["id"], purchase_date, total_amount, payment_status, notes, now),
        )

        for line in validated_lines:
            existing_batch = db.fetchone(
                "SELECT id, quantity FROM inventory WHERE medicine_id = ? AND batch_number = ?",
                (line["medicine_id"], line["batch_number"]),
            )
            if existing_batch:
                new_qty = int(existing_batch["quantity"]) + line["quantity"]
                inv_id = existing_batch["id"]
                db.execute(
                    """
                    UPDATE inventory
                    SET quantity = ?, supplier_id = ?, expiry_date = ?, cost_price = ?,
                        selling_price = ?, rack_location = ?, status = 'ACTIVE', updated_at = ?
                    WHERE id = ?
                    """,
                    (
                        new_qty,
                        supplier_id,
                        line["expiry_date"],
                        line["unit_cost"],
                        line["selling_price"],
                        line["rack_location"],
                        now,
                        inv_id,
                    ),
                ).close()
            else:
                new_qty = line["quantity"]
                inv_id = db.insert(
                    """
                    INSERT INTO inventory (
                        medicine_id, supplier_id, batch_number, manufacture_date, expiry_date,
                        quantity, cost_price, selling_price, rack_location, status, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 'ACTIVE', ?, ?)
                    """,
                    (
                        line["medicine_id"],
                        supplier_id,
                        line["batch_number"],
                        line["manufacture_date"],
                        line["expiry_date"],
                        new_qty,
                        line["unit_cost"],
                        line["selling_price"],
                        line["rack_location"],
                        now,
                        now,
                    ),
                )

            db.insert(
                """
                INSERT INTO purchase_items (
                    purchase_id, medicine_id, inventory_id, batch_number, expiry_date,
                    quantity, unit_cost, subtotal
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    purchase_id,
                    line["medicine_id"],
                    inv_id,
                    line["batch_number"],
                    line["expiry_date"],
                    line["quantity"],
                    line["unit_cost"],
                    line["subtotal"],
                ),
            )

            db.insert(
                """
                INSERT INTO stock_transactions (
                    medicine_id, inventory_id, transaction_type, quantity_change,
                    balance_after, reference_type, reference_id, remarks, performed_by, created_at
                ) VALUES (?, ?, 'PURCHASE', ?, ?, 'PURCHASE', ?, ?, ?, ?)
                """,
                (
                    line["medicine_id"],
                    inv_id,
                    line["quantity"],
                    new_qty,
                    purchase_id,
                    f"Purchase {invoice_number} (Batch {line['batch_number']})",
                    g.current_user["id"],
                    now,
                ),
            )

        db.commit()
    except ValueError as err:
        db.rollback()
        return jsonify({"error": str(err)}), 400
    except Exception as exc:
        db.rollback()
        return jsonify({"error": f"Failed to record purchase: {exc}"}), 500

    monitor = run_automated_monitoring(db, triggered_by=g.current_user["id"])
    return jsonify(
        {
            "message": "Purchase recorded and inventory updated.",
            "purchase_id": purchase_id,
            "total_amount": total_amount,
            "monitoring": monitor,
        }
    ), 201


# ==============================================================================
# 14. SALES & DISPENSING API ROUTES (FEFO + BATCH-WISE DEDUCTION)
# ==============================================================================


@app.route("/api/sales", methods=["GET"])
@login_required
def api_list_sales():
    db = get_db()
    sales = db.fetchall(
        """
        SELECT s.*, u.full_name AS sold_by_name, COUNT(si.id) AS items_count
        FROM sales s
        JOIN users u ON u.id = s.sold_by
        LEFT JOIN sale_items si ON si.sale_id = s.id
        GROUP BY s.id, s.invoice_number, s.customer_name, s.customer_phone, s.prescription_ref,
                 s.sold_by, s.sale_date, s.total_amount, s.payment_method, s.notes, s.created_at, u.full_name
        ORDER BY s.id DESC
        """
    )
    for s in sales:
        s["total_amount"] = round(float(s["total_amount"] or 0), 2)
    return jsonify({"sales": sales})


@app.route("/api/sales/<int:sale_id>", methods=["GET"])
@login_required
def api_get_sale(sale_id):
    db = get_db()
    sale = db.fetchone(
        """
        SELECT s.*, u.full_name AS sold_by_name
        FROM sales s
        JOIN users u ON u.id = s.sold_by
        WHERE s.id = ?
        """,
        (sale_id,),
    )
    if not sale:
        return jsonify({"error": "Sale invoice not found."}), 404

    items = db.fetchall(
        """
        SELECT si.*, m.name AS medicine_name, m.unit
        FROM sale_items si
        JOIN medicines m ON m.id = si.medicine_id
        WHERE si.sale_id = ?
        """,
        (sale_id,),
    )
    sale["total_amount"] = round(float(sale["total_amount"] or 0), 2)
    for it in items:
        it["unit_price"] = round(float(it["unit_price"]), 2)
        it["subtotal"] = round(float(it["subtotal"]), 2)
    return jsonify({"sale": sale, "items": items})


@app.route("/api/sales", methods=["POST"])
@login_required
@csrf_protect
def api_create_sale():
    data = request.get_json(silent=True) or {}
    items = data.get("items") or []
    if not isinstance(items, list) or len(items) == 0:
        return jsonify({"error": "At least one medicine item is required for a sale."}), 400

    try:
        customer_name = validate_str(data, "customer_name", "Customer / Patient Name", max_len=150)
        customer_phone = validate_str(data, "customer_phone", "Phone", required=False, max_len=40)
        prescription_ref = validate_str(data, "prescription_ref", "Prescription Ref", required=False, max_len=80)
        sale_date = validate_date(data, "sale_date", "Sale Date", required=False) or today_str()
        payment_method = validate_str(data, "payment_method", "Payment Method", required=False, max_len=30).upper() or "CASH"
        notes = validate_str(data, "notes", "Notes", required=False, max_len=500)
        invoice_number = (
            validate_str(data, "invoice_number", "Invoice Number", required=False, max_len=80)
            or f"INV-{datetime.datetime.now().strftime('%Y%m%d-%H%M%S')}"
        )
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    db = get_db()
    if db.fetchone("SELECT id FROM sales WHERE invoice_number = ?", (invoice_number,)):
        return jsonify({"error": f"Invoice '{invoice_number}' already exists."}), 409

    now = now_str()
    today_iso = today_str()

    try:
        deductions = []
        total_amount = 0.0

        # Track in-transaction remaining quantities per batch in case same medicine appears twice
        batch_remaining_cache = {}

        for idx, line in enumerate(items, start=1):
            med_id = validate_int(line, "medicine_id", f"Item #{idx} Medicine", min_val=1)
            req_qty = validate_int(line, "quantity", f"Item #{idx} Quantity", min_val=1)
            requested_inv_id = int(line["inventory_id"]) if line.get("inventory_id") else None

            med = db.fetchone("SELECT id, name, unit_price FROM medicines WHERE id = ? AND is_active = 1", (med_id,))
            if not med:
                raise ValueError(f"Item #{idx}: Medicine not found.")

            if requested_inv_id:
                batches = db.fetchall(
                    """
                    SELECT id, batch_number, quantity, selling_price, expiry_date, status
                    FROM inventory
                    WHERE id = ? AND medicine_id = ?
                    """,
                    (requested_inv_id, med_id),
                )
                if not batches:
                    raise ValueError(f"Item #{idx}: Selected batch does not belong to {med['name']}.")
                if batches[0]["expiry_date"] <= today_iso or batches[0]["status"] in ("EXPIRED", "QUARANTINE"):
                    raise ValueError(f"Item #{idx}: Batch {batches[0]['batch_number']} is expired or quarantined and cannot be sold.")
            else:
                # FEFO: First-Expired, First-Out among non-expired active batches
                batches = db.fetchall(
                    """
                    SELECT id, batch_number, quantity, selling_price, expiry_date, status
                    FROM inventory
                    WHERE medicine_id = ? AND quantity > 0
                      AND status NOT IN ('EXPIRED', 'QUARANTINE')
                      AND expiry_date > ?
                    ORDER BY expiry_date ASC, id ASC
                    """,
                    (med_id, today_iso),
                )

            available_total = 0
            for b in batches:
                rem = batch_remaining_cache.get(b["id"], int(b["quantity"]))
                available_total += rem

            if available_total < req_qty:
                raise ValueError(
                    f"Insufficient usable non-expired stock for {med['name']}: requested {req_qty}, available {available_total}."
                )

            qty_left_to_allocate = req_qty
            for b in batches:
                if qty_left_to_allocate <= 0:
                    break
                cur_rem = batch_remaining_cache.get(b["id"], int(b["quantity"]))
                if cur_rem <= 0:
                    continue
                take = min(cur_rem, qty_left_to_allocate)
                batch_remaining_cache[b["id"]] = cur_rem - take
                qty_left_to_allocate -= take

                unit_price = float(b["selling_price"] or med["unit_price"])
                if line.get("unit_price") not in (None, ""):
                    unit_price = validate_float(line, "unit_price", f"Item #{idx} Unit Price", min_val=0.01)
                sub = round(take * unit_price, 2)
                total_amount = round(total_amount + sub, 2)
                deductions.append(
                    {
                        "medicine_id": med_id,
                        "inventory_id": b["id"],
                        "batch_number": b["batch_number"],
                        "quantity": take,
                        "unit_price": unit_price,
                        "subtotal": sub,
                        "balance_after": batch_remaining_cache[b["id"]],
                    }
                )

        sale_id = db.insert(
            """
            INSERT INTO sales (
                invoice_number, customer_name, customer_phone, prescription_ref,
                sold_by, sale_date, total_amount, payment_method, notes, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                invoice_number,
                customer_name,
                customer_phone,
                prescription_ref,
                g.current_user["id"],
                sale_date,
                total_amount,
                payment_method,
                notes,
                now,
            ),
        )

        for d in deductions:
            new_status = "DEPLETED" if d["balance_after"] == 0 else "ACTIVE"
            db.execute(
                "UPDATE inventory SET quantity = ?, status = ?, updated_at = ? WHERE id = ?",
                (d["balance_after"], new_status, now, d["inventory_id"]),
            ).close()
            db.insert(
                """
                INSERT INTO sale_items (
                    sale_id, medicine_id, inventory_id, batch_number, quantity, unit_price, subtotal
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    sale_id,
                    d["medicine_id"],
                    d["inventory_id"],
                    d["batch_number"],
                    d["quantity"],
                    d["unit_price"],
                    d["subtotal"],
                ),
            )
            db.insert(
                """
                INSERT INTO stock_transactions (
                    medicine_id, inventory_id, transaction_type, quantity_change,
                    balance_after, reference_type, reference_id, remarks, performed_by, created_at
                ) VALUES (?, ?, 'SALE', ?, ?, 'SALE', ?, ?, ?, ?)
                """,
                (
                    d["medicine_id"],
                    d["inventory_id"],
                    -d["quantity"],
                    d["balance_after"],
                    sale_id,
                    f"Sale {invoice_number} (Batch {d['batch_number']})",
                    g.current_user["id"],
                    now,
                ),
            )

        db.commit()
    except ValueError as err:
        db.rollback()
        return jsonify({"error": str(err)}), 400
    except Exception as exc:
        db.rollback()
        return jsonify({"error": f"Failed to process sale: {exc}"}), 500

    monitor = run_automated_monitoring(db, triggered_by=g.current_user["id"])
    return jsonify(
        {
            "message": "Sale completed and stock updated.",
            "sale_id": sale_id,
            "invoice_number": invoice_number,
            "total_amount": total_amount,
            "monitoring": monitor,
        }
    ), 201


# ==============================================================================
# 15. ALERTS & AUTOMATED MONITORING API ROUTES
# ==============================================================================


@app.route("/api/alerts", methods=["GET"])
@login_required
def api_list_alerts():
    db = get_db()
    status_filter = request.args.get("status", "ACTIVE_ALL").strip().upper()
    alert_type = request.args.get("type", "ALL").strip().upper()

    sql = """
        SELECT a.*, m.name AS medicine_name, m.category, m.unit,
               i.batch_number, i.expiry_date, i.quantity AS batch_quantity,
               u.full_name AS resolved_by_name
        FROM alerts a
        JOIN medicines m ON m.id = a.medicine_id
        LEFT JOIN inventory i ON i.id = a.inventory_id
        LEFT JOIN users u ON u.id = a.resolved_by
        WHERE 1=1
    """
    params = []

    if status_filter == "ACTIVE_ALL":
        sql += " AND a.status IN ('ACTIVE', 'ACKNOWLEDGED')"
    elif status_filter in ("ACTIVE", "ACKNOWLEDGED", "RESOLVED"):
        sql += " AND a.status = ?"
        params.append(status_filter)

    if alert_type != "ALL":
        sql += " AND a.alert_type = ?"
        params.append(alert_type)

    sql += """
        ORDER BY CASE a.status WHEN 'ACTIVE' THEN 1 WHEN 'ACKNOWLEDGED' THEN 2 ELSE 3 END,
                 CASE a.severity WHEN 'CRITICAL' THEN 1 WHEN 'HIGH' THEN 2 WHEN 'MEDIUM' THEN 3 ELSE 4 END,
                 a.id DESC
    """
    alerts = db.fetchall(sql, tuple(params))

    counts = db.fetchone(
        """
        SELECT
            SUM(CASE WHEN status IN ('ACTIVE', 'ACKNOWLEDGED') THEN 1 ELSE 0 END) AS active_count,
            SUM(CASE WHEN status IN ('ACTIVE', 'ACKNOWLEDGED') AND severity = 'CRITICAL' THEN 1 ELSE 0 END) AS critical_count,
            SUM(CASE WHEN status IN ('ACTIVE', 'ACKNOWLEDGED') AND alert_type IN ('LOW_STOCK', 'OUT_OF_STOCK') THEN 1 ELSE 0 END) AS stock_alert_count,
            SUM(CASE WHEN status IN ('ACTIVE', 'ACKNOWLEDGED') AND alert_type IN ('EXPIRING_SOON', 'EXPIRED') THEN 1 ELSE 0 END) AS expiry_alert_count,
            SUM(CASE WHEN status = 'RESOLVED' THEN 1 ELSE 0 END) AS resolved_count
        FROM alerts
        """
    )

    return jsonify(
        {
            "alerts": alerts,
            "summary": {
                "active_count": int(counts["active_count"] or 0),
                "critical_count": int(counts["critical_count"] or 0),
                "stock_alert_count": int(counts["stock_alert_count"] or 0),
                "expiry_alert_count": int(counts["expiry_alert_count"] or 0),
                "resolved_count": int(counts["resolved_count"] or 0),
            },
        }
    )


@app.route("/api/alerts/scan", methods=["POST"])
@login_required
@csrf_protect
def api_scan_alerts():
    db = get_db()
    summary = run_automated_monitoring(db, triggered_by=g.current_user["id"])
    return jsonify({"message": "Automated stock & expiry monitoring scan completed.", "summary": summary})


@app.route("/api/alerts/<int:alert_id>/acknowledge", methods=["POST"])
@login_required
@csrf_protect
def api_acknowledge_alert(alert_id):
    db = get_db()
    alert = db.fetchone("SELECT id, status FROM alerts WHERE id = ?", (alert_id,))
    if not alert:
        return jsonify({"error": "Alert not found."}), 404
    if alert["status"] == "RESOLVED":
        return jsonify({"error": "Resolved alerts cannot be acknowledged."}), 400

    db.execute(
        "UPDATE alerts SET status = 'ACKNOWLEDGED', updated_at = ? WHERE id = ?",
        (now_str(), alert_id),
    ).close()
    db.commit()
    return jsonify({"message": "Alert acknowledged."})


@app.route("/api/alerts/<int:alert_id>/resolve", methods=["POST"])
@login_required
@csrf_protect
def api_resolve_alert(alert_id):
    db = get_db()
    alert = db.fetchone("SELECT id FROM alerts WHERE id = ?", (alert_id,))
    if not alert:
        return jsonify({"error": "Alert not found."}), 404

    now = now_str()
    db.execute(
        "UPDATE alerts SET status = 'RESOLVED', resolved_at = ?, resolved_by = ?, updated_at = ? WHERE id = ?",
        (now, g.current_user["id"], now, alert_id),
    ).close()
    db.commit()
    return jsonify({"message": "Alert marked as resolved."})


@app.route("/api/alerts/<int:alert_id>/notify", methods=["POST"])
@login_required
@csrf_protect
def api_notify_alert_sns(alert_id):
    db = get_db()
    alert = db.fetchone(
        """
        SELECT a.*, m.name AS medicine_name
        FROM alerts a JOIN medicines m ON m.id = a.medicine_id
        WHERE a.id = ?
        """,
        (alert_id,),
    )
    if not alert:
        return jsonify({"error": "Alert not found."}), 404

    res = publish_sns_alert(
        f"[MediStock {alert['severity']}] {alert['title']}",
        f"Alert Type: {alert['alert_type']}\nMedicine: {alert['medicine_name']}\nDetails: {alert['message']}\nGenerated: {alert['created_at']}",
    )
    if res.get("delivered"):
        db.execute("UPDATE alerts SET sns_notified = 1, updated_at = ? WHERE id = ?", (now_str(), alert_id)).close()
        db.commit()

    return jsonify({"message": "AWS SNS notification processed.", "sns": res})


# ==============================================================================
# 16. INVENTORY REPORTS & AWS CLOUD INTEGRATION ROUTES
# ==============================================================================


def _build_report_data(db: DBWrapper, report_type: str) -> dict:
    today = datetime.date.today()
    today_iso = today.strftime("%Y-%m-%d")
    exp_limit_iso = (today + datetime.timedelta(days=EXPIRY_WARNING_DAYS)).strftime("%Y-%m-%d")

    if report_type == "low_stock":
        rows = db.fetchall(
            """
            SELECT m.id, m.name, m.generic_name, m.category, m.unit, m.min_stock_level,
                   m.reorder_quantity, m.unit_price,
                   COALESCE(SUM(CASE WHEN i.quantity > 0 AND i.status NOT IN ('EXPIRED', 'QUARANTINE') AND i.expiry_date > ? THEN i.quantity ELSE 0 END), 0) AS available_stock
            FROM medicines m
            LEFT JOIN inventory i ON i.medicine_id = m.id
            WHERE m.is_active = 1
            GROUP BY m.id, m.name, m.generic_name, m.category, m.unit, m.min_stock_level, m.reorder_quantity, m.unit_price
            HAVING available_stock <= m.min_stock_level
            ORDER BY available_stock ASC, m.name ASC
            """,
            (today_iso,),
        )
        for r in rows:
            r["available_stock"] = int(r["available_stock"] or 0)
            r["estimated_reorder_cost"] = round(float(r["unit_price"] or 0) * int(r["reorder_quantity"]), 2)
        return {"report_type": "low_stock", "title": "Low Stock & Reorder Report", "rows": rows}

    if report_type == "expiry":
        rows = db.fetchall(
            """
            SELECT i.id, m.name AS medicine_name, m.category, m.unit, i.batch_number,
                   i.expiry_date, i.quantity, i.cost_price, i.selling_price, i.rack_location,
                   s.name AS supplier_name
            FROM inventory i
            JOIN medicines m ON m.id = i.medicine_id
            LEFT JOIN suppliers s ON s.id = i.supplier_id
            WHERE m.is_active = 1 AND i.quantity > 0 AND i.expiry_date <= ?
            ORDER BY i.expiry_date ASC
            """,
            (exp_limit_iso,),
        )
        for r in rows:
            exp_d = datetime.datetime.strptime(r["expiry_date"], "%Y-%m-%d").date()
            days_left = (exp_d - today).days
            r["days_to_expiry"] = days_left
            r["risk_status"] = "EXPIRED" if days_left <= 0 else "EXPIRING_SOON"
            r["at_risk_value"] = round(int(r["quantity"]) * float(r["cost_price"] or 0), 2)
        return {"report_type": "expiry", "title": "Expiry & Dead-Stock Risk Report", "rows": rows}

    if report_type == "transactions":
        rows = db.fetchall(
            """
            SELECT st.id, st.created_at, st.transaction_type, m.name AS medicine_name,
                   i.batch_number, st.quantity_change, st.balance_after, st.remarks,
                   u.full_name AS performed_by
            FROM stock_transactions st
            JOIN medicines m ON m.id = st.medicine_id
            JOIN inventory i ON i.id = st.inventory_id
            JOIN users u ON u.id = st.performed_by
            ORDER BY st.id DESC
            LIMIT 200
            """
        )
        return {"report_type": "transactions", "title": "Stock Movement & Audit Ledger", "rows": rows}

    # Default: stock_valuation
    rows = db.fetchall(
        """
        SELECT m.id, m.name, m.category, m.manufacturer, m.unit, m.min_stock_level,
               COALESCE(SUM(CASE WHEN i.quantity > 0 AND i.status NOT IN ('EXPIRED', 'QUARANTINE') AND i.expiry_date > ? THEN i.quantity ELSE 0 END), 0) AS usable_qty,
               COALESCE(SUM(CASE WHEN i.quantity > 0 AND i.status NOT IN ('EXPIRED', 'QUARANTINE') AND i.expiry_date > ? THEN i.quantity * i.cost_price ELSE 0 END), 0) AS cost_value,
               COALESCE(SUM(CASE WHEN i.quantity > 0 AND i.status NOT IN ('EXPIRED', 'QUARANTINE') AND i.expiry_date > ? THEN i.quantity * i.selling_price ELSE 0 END), 0) AS retail_value
        FROM medicines m
        LEFT JOIN inventory i ON i.medicine_id = m.id
        WHERE m.is_active = 1
        GROUP BY m.id, m.name, m.category, m.manufacturer, m.unit, m.min_stock_level
        ORDER BY retail_value DESC, m.name ASC
        """,
        (today_iso, today_iso, today_iso),
    )
    for r in rows:
        r["usable_qty"] = int(r["usable_qty"] or 0)
        r["cost_value"] = round(float(r["cost_value"] or 0), 2)
        r["retail_value"] = round(float(r["retail_value"] or 0), 2)
        r["potential_margin"] = round(r["retail_value"] - r["cost_value"], 2)
    return {"report_type": "valuation", "title": "Inventory Valuation Report", "rows": rows}


@app.route("/api/reports", methods=["GET"])
@login_required
def api_get_reports():
    report_type = request.args.get("type", "valuation").strip().lower()
    db = get_db()
    report = _build_report_data(db, report_type)
    report["generated_at"] = now_str()
    return jsonify(report)


@app.route("/api/reports/export", methods=["GET"])
@login_required
def api_export_report_csv():
    report_type = request.args.get("type", "valuation").strip().lower()
    db = get_db()
    report = _build_report_data(db, report_type)
    rows = report["rows"]

    output = io.StringIO()
    if rows:
        writer = csv.DictWriter(output, fieldnames=list(rows[0].keys()))
        writer.writeheader()
        writer.writerows(rows)
    else:
        output.write("No records available\n")

    filename = f"medistock_{report_type}_{today_str()}.csv"
    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": f"attachment; filename={filename}"},
    )


@app.route("/api/aws/status", methods=["GET"])
@login_required
def api_aws_status():
    return jsonify(
        {
            "db_engine": DB_ENGINE,
            "rds_host": RDS_CONFIG["host"] if DB_ENGINE == "mysql" else "Local SQLite",
            "aws_enabled": AWS_ENABLED,
            "aws_region": AWS_REGION,
            "s3_bucket": AWS_S3_BUCKET,
            "sns_topic_arn": AWS_SNS_TOPIC_ARN or "Not configured (simulation active)",
            "boto3_installed": boto3 is not None,
            "recent_cloud_events": CLOUD_ACTIVITY_LOG,
        }
    )


@app.route("/api/aws/s3/backup-report", methods=["POST"])
@login_required
@csrf_protect
def api_aws_s3_backup():
    data = request.get_json(silent=True) or {}
    report_type = str(data.get("type", "valuation")).strip().lower()
    db = get_db()
    report = _build_report_data(db, report_type)
    report["generated_at"] = now_str()
    report["generated_by"] = g.current_user["username"]

    payload_bytes = json.dumps(report, indent=2, default=str).encode("utf-8")
    filename = f"medistock_{report_type}_{datetime.datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    result = upload_report_to_s3(filename, payload_bytes, content_type="application/json")
    return jsonify({"message": "Report backup to AWS S3 processed.", "s3": result})


# ==============================================================================
# 17. ERROR HANDLERS & ENTRYPOINT
# ==============================================================================


@app.errorhandler(404)
def handle_404(err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "API endpoint not found."}), 404
    return send_from_directory(FRONTEND_DIR, "index.html"), 404


@app.errorhandler(500)
def handle_500(err):
    if request.path.startswith("/api/"):
        return jsonify({"error": "Internal server error occurred."}), 500
    return jsonify({"error": "Internal server error."}), 500


def bootstrap_database():
    with app.app_context():
        db = get_db()
        init_schema(db)
        seed_initial_data(db)


if __name__ == "__main__":
    bootstrap_database()
    host = os.getenv("FLASK_HOST", "127.0.0.1")
    port = _env_int("FLASK_PORT", 5000)
    debug = _env_bool("FLASK_DEBUG", True)
    app.run(host=host, port=port, debug=debug)
