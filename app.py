"""Mishti Cafe - QR and online ordering + restaurant management (Flask + SQLite).

Customer : scans a table QR or orders online -> menu -> checkout -> live status
Kitchen  : accepts and prepares dine-in and online orders
Service  : ready orders, tables, waiter / bill calls and payments
Manager  : menu, tables + QR codes, staff, payments and sales dashboard
"""
import csv
import io
import os
import re
import secrets
import sqlite3
import time
from datetime import datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import wraps
from urllib.parse import urlsplit

import qrcode
from flask import (Flask, Response, abort, flash, g, jsonify, redirect,
                   render_template, request, send_file, send_from_directory,
                   session, url_for)
from PIL import Image, ImageOps
from werkzeug.security import check_password_hash, generate_password_hash

BASE_DIR = os.path.abspath(os.path.dirname(__file__))
DB_PATH = os.environ.get("DB_PATH", os.path.join(BASE_DIR, "restaurant.db"))
UPLOAD_DIR = os.environ.get("UPLOAD_DIR", os.path.join(BASE_DIR, "uploads"))
RESTAURANT_NAME = os.environ.get("RESTAURANT_NAME", "Mishti Cafe")
TAX_PERCENT = Decimal(os.environ.get("TAX_PERCENT", "5"))  # GST %
ORDER_LIMIT = int(os.environ.get("ORDER_LIMIT", "20"))      # orders / table / hour
BASE_URL = os.environ.get("BASE_URL", "").rstrip("/")       # used inside QR codes
# Online orders always need a customer login. Set REQUIRE_LOGIN_TABLE_ORDERS=1 to also
# require it for dine-in (table QR) orders.
REQUIRE_LOGIN_TABLE_ORDERS = os.environ.get("REQUIRE_LOGIN_TABLE_ORDERS", "0") == "1"
LOGIN_REQUIRED_MESSAGE = "Please login to your account before placing an order."
IST = timezone(timedelta(hours=5, minutes=30))

Image.MAX_IMAGE_PIXELS = 50_000_000

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "dev-secret-change-me")
app.config["MAX_CONTENT_LENGTH"] = 10 * 1024 * 1024
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
os.makedirs(UPLOAD_DIR, exist_ok=True)

# order lifecycle ----------------------------------------------------------
STATUS_LABEL = {
    "placed": "New order", "accepted": "Accepted", "preparing": "Preparing", "ready": "Ready to serve",
    "served": "Served", "out_for_delivery": "Out for delivery", "delivered": "Delivered",
    "cancelled": "Cancelled",
}
CUSTOMER_LABEL = {
    "placed": "Order received", "accepted": "Order accepted", "preparing": "Being prepared", "ready": "Ready!",
    "served": "Served", "out_for_delivery": "Out for delivery", "delivered": "Delivered",
    "cancelled": "Cancelled",
}
NEXT_STATUS = {"placed": "accepted", "accepted": "preparing", "preparing": "ready", "ready": "served"}
NEXT_LABEL = {"placed": "Accept order", "accepted": "Start preparing", "preparing": "Mark ready", "ready": "Mark served"}
FLOW = ["placed", "accepted", "preparing", "ready", "served"]
DELIVERY_FLOW = ["placed", "accepted", "preparing", "ready", "out_for_delivery", "delivered"]
ACTIVE = ("placed", "accepted", "preparing", "ready")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL, full_name TEXT NOT NULL, phone TEXT,
  role TEXT NOT NULL CHECK (role IN ('admin','staff','kitchen','waiter','customer','delivery')),
  active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS categories (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, emoji TEXT NOT NULL DEFAULT '🍽️',
  sort INTEGER NOT NULL DEFAULT 0, description TEXT NOT NULL DEFAULT '', image TEXT,
  active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY AUTOINCREMENT, category_id INTEGER NOT NULL REFERENCES categories(id),
  name TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', price INTEGER NOT NULL,
  veg INTEGER NOT NULL DEFAULT 1, available INTEGER NOT NULL DEFAULT 1,
  image TEXT, sort INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS tables (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, token TEXT UNIQUE NOT NULL,
  active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS orders (
  id INTEGER PRIMARY KEY AUTOINCREMENT, public_id TEXT UNIQUE NOT NULL, number INTEGER NOT NULL,
  table_id INTEGER REFERENCES tables(id), customer_id INTEGER REFERENCES users(id) ON DELETE SET NULL,
  order_type TEXT NOT NULL DEFAULT 'dine_in'
    CHECK (order_type IN ('dine_in','online')),
  fulfillment TEXT NOT NULL DEFAULT 'table' CHECK (fulfillment IN ('table','pickup','delivery')),
  customer_name TEXT, customer_phone TEXT, delivery_address TEXT, note TEXT,
  status TEXT NOT NULL DEFAULT 'placed', payment_status TEXT NOT NULL DEFAULT 'unpaid',
  payment_method TEXT, subtotal INTEGER NOT NULL, tax INTEGER NOT NULL, total INTEGER NOT NULL,
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, paid_at TEXT,
  delivery_boy_id INTEGER REFERENCES users(id), assigned_at TEXT, picked_up_at TEXT, delivered_at TEXT);
CREATE TABLE IF NOT EXISTS order_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL REFERENCES orders(id),
  item_id INTEGER, name TEXT NOT NULL, price INTEGER NOT NULL, qty INTEGER NOT NULL, veg INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS calls (
  id INTEGER PRIMARY KEY AUTOINCREMENT, table_id INTEGER NOT NULL REFERENCES tables(id),
  kind TEXT NOT NULL CHECK (kind IN ('waiter','bill')), status TEXT NOT NULL DEFAULT 'open',
  created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS order_status_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
  status TEXT NOT NULL, changed_at TEXT NOT NULL,
  changed_by INTEGER REFERENCES users(id) ON DELETE SET NULL);
CREATE TABLE IF NOT EXISTS payment_records (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  order_id INTEGER NOT NULL REFERENCES orders(id) ON DELETE CASCADE,
  method TEXT NOT NULL, amount INTEGER NOT NULL,
  status TEXT NOT NULL DEFAULT 'paid', received_at TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS idx_o_status ON orders(status);
CREATE INDEX IF NOT EXISTS idx_o_table ON orders(table_id, payment_status);
CREATE INDEX IF NOT EXISTS idx_o_created ON orders(created_at);
CREATE INDEX IF NOT EXISTS idx_oi_order ON order_items(order_id);
CREATE INDEX IF NOT EXISTS idx_history_order ON order_status_history(order_id, id);
"""

DEFAULT_USERS = [
    ("admin", "admin123", "Owner", "admin"),
    ("staff", "staff123", "Kitchen / Waiter", "staff"),
]


# ---------------------------------------------------------------- database
def now():
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


@app.teardown_appcontext
def close_db(_exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    db = sqlite3.connect(DB_PATH)
    db.execute("PRAGMA foreign_keys = OFF")
    db.executescript(SCHEMA)

    # additive migration: category description / image / status (existing rows are kept as they are)
    category_columns = {r[1] for r in db.execute("PRAGMA table_info(categories)")}
    for column, ddl in (("description", "TEXT NOT NULL DEFAULT ''"), ("image", "TEXT"),
                        ("active", "INTEGER NOT NULL DEFAULT 1")):
        if column not in category_columns:
            db.execute(f"ALTER TABLE categories ADD COLUMN {column} {ddl}")

    user_columns = {r[1] for r in db.execute("PRAGMA table_info(users)")}
    user_sql = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()[0]
    if ("active" not in user_columns or "phone" not in user_columns or
            "'customer'" not in user_sql or "'delivery'" not in user_sql):
        db.execute(
            "CREATE TABLE users_new (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL, "
            "password_hash TEXT NOT NULL, full_name TEXT NOT NULL, phone TEXT, "
            "role TEXT NOT NULL CHECK (role IN ('admin','staff','kitchen','waiter','customer','delivery')), "
            "active INTEGER NOT NULL DEFAULT 1)"
        )
        phone_expr = "phone" if "phone" in user_columns else "NULL"
        active_expr = "active" if "active" in user_columns else "1"
        db.execute(
            "INSERT INTO users_new (id,username,password_hash,full_name,phone,role,active) "
            f"SELECT id,username,password_hash,full_name,{phone_expr},role,{active_expr} FROM users"
        )
        db.execute("DROP TABLE users")
        db.execute("ALTER TABLE users_new RENAME TO users")

    order_columns = {r[1]: r for r in db.execute("PRAGMA table_info(orders)")}
    table_required = order_columns["table_id"][3] == 1
    expected_order_columns = {
        "customer_id", "order_type", "fulfillment", "customer_phone", "delivery_address"
    }
    if table_required or not expected_order_columns.issubset(order_columns):
        db.execute(
            "CREATE TABLE orders_new ("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, public_id TEXT UNIQUE NOT NULL, number INTEGER NOT NULL, "
            "table_id INTEGER REFERENCES tables(id), "
            "customer_id INTEGER REFERENCES users(id) ON DELETE SET NULL, "
            "order_type TEXT NOT NULL DEFAULT 'dine_in' CHECK (order_type IN ('dine_in','online')), "
            "fulfillment TEXT NOT NULL DEFAULT 'table' CHECK (fulfillment IN ('table','pickup','delivery')), "
            "customer_name TEXT, customer_phone TEXT, delivery_address TEXT, note TEXT, "
            "status TEXT NOT NULL DEFAULT 'placed', payment_status TEXT NOT NULL DEFAULT 'unpaid', "
            "payment_method TEXT, subtotal INTEGER NOT NULL, tax INTEGER NOT NULL, total INTEGER NOT NULL, "
            "created_at TEXT NOT NULL, updated_at TEXT NOT NULL, paid_at TEXT)"
        )
        old_columns = set(order_columns)
        expressions = {
            "customer_id": "customer_id" if "customer_id" in old_columns else "NULL",
            "order_type": "order_type" if "order_type" in old_columns else "'dine_in'",
            "fulfillment": "fulfillment" if "fulfillment" in old_columns else "'table'",
            "customer_phone": "customer_phone" if "customer_phone" in old_columns else "NULL",
            "delivery_address": "delivery_address" if "delivery_address" in old_columns else "NULL",
        }
        db.execute(
            "INSERT INTO orders_new (id,public_id,number,table_id,customer_id,order_type,fulfillment,customer_name,"
            "customer_phone,delivery_address,note,status,payment_status,payment_method,subtotal,tax,total,"
            "created_at,updated_at,paid_at) "
            "SELECT id,public_id,number,table_id,{customer_id},{order_type},{fulfillment},customer_name,"
            "{customer_phone},{delivery_address},note,status,payment_status,payment_method,subtotal,tax,total,"
            "created_at,updated_at,paid_at FROM orders".format(**expressions)
        )
        db.execute("DROP TABLE orders")
        db.execute("ALTER TABLE orders_new RENAME TO orders")

    order_columns = {r[1] for r in db.execute("PRAGMA table_info(orders)")}
    for column, ddl in (
            ("delivery_boy_id", "INTEGER REFERENCES users(id)"),
            ("assigned_at", "TEXT"), ("picked_up_at", "TEXT"), ("delivered_at", "TEXT")):
        if column not in order_columns:
            db.execute(f"ALTER TABLE orders ADD COLUMN {column} {ddl}")

    db.executescript(
        "CREATE INDEX IF NOT EXISTS idx_o_status ON orders(status);"
        "CREATE INDEX IF NOT EXISTS idx_o_table ON orders(table_id,payment_status);"
        "CREATE INDEX IF NOT EXISTS idx_o_created ON orders(created_at);"
        "CREATE INDEX IF NOT EXISTS idx_o_customer ON orders(customer_id,id);"
        "CREATE INDEX IF NOT EXISTS idx_oi_order ON order_items(order_id);"
        "CREATE INDEX IF NOT EXISTS idx_o_mode_status ON orders(order_type,status);"
        "CREATE INDEX IF NOT EXISTS idx_history_order ON order_status_history(order_id,id);"
    )
    db.execute(
        "INSERT INTO order_status_history(order_id,status,changed_at) "
        "SELECT o.id,o.status,o.created_at FROM orders o "
        "WHERE NOT EXISTS (SELECT 1 FROM order_status_history h WHERE h.order_id=o.id)"
    )
    db.execute(
        "INSERT INTO payment_records(order_id,method,amount,status,received_at) "
        "SELECT o.id,COALESCE(o.payment_method,'unknown'),o.total,'paid',o.paid_at "
        "FROM orders o WHERE o.payment_status='paid' AND o.paid_at IS NOT NULL "
        "AND NOT EXISTS (SELECT 1 FROM payment_records p WHERE p.order_id=o.id)"
    )
    if db.execute("SELECT COUNT(*) FROM users").fetchone()[0] == 0:
        for u, p, n, r in DEFAULT_USERS:
            db.execute("INSERT INTO users (username,password_hash,full_name,role) VALUES (?,?,?,?)",
                       (u, generate_password_hash(p), n, r))
    db.commit()
    db.execute("PRAGMA foreign_keys = ON")
    db.close()


init_db()


# ----------------------------------------------------------------- helpers
def csrf_token():
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_hex(16)
    return session["_csrf"]


@app.before_request
def csrf_protect():
    if request.method == "POST":
        sent = request.form.get("_csrf") or request.headers.get("X-CSRF-Token", "")
        good = session.get("_csrf", "")
        if not sent or not good or not secrets.compare_digest(sent.encode(), good.encode()):
            if request.headers.get("X-CSRF-Token") is not None or request.is_json:
                return jsonify(ok=False, error="Session expired. Please refresh the page."), 400
            abort(400, "Invalid or missing form token. Please go back, refresh and retry.")


@app.context_processor
def inject_globals():
    return {
        "csrf_token": csrf_token, "RESTAURANT_NAME": RESTAURANT_NAME,
        "TAX_PERCENT": TAX_PERCENT.normalize(), "STATUS_LABEL": STATUS_LABEL,
        "CUSTOMER_LABEL": CUSTOMER_LABEL, "NEXT_LABEL": NEXT_LABEL,
        "FLOW": FLOW, "DELIVERY_FLOW": DELIVERY_FLOW,
        "me": session.get("full_name"), "role": session.get("role"),
    }


def money(p):
    p = int(p or 0)
    return f"₹{p // 100:,}" if p % 100 == 0 else f"₹{p / 100:,.2f}"


app.jinja_env.filters["inr"] = money


@app.template_filter("ago")
def ago(ts):
    try:
        t = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
    except (TypeError, ValueError):
        return ""
    mins = int((datetime.now(IST) - t).total_seconds() // 60)
    if mins < 1:
        return "just now"
    return f"{mins} min ago" if mins < 60 else f"{mins // 60}h {mins % 60}m ago"


@app.template_filter("mins")
def mins_since(ts):
    try:
        t = datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST)
        return int((datetime.now(IST) - t).total_seconds() // 60)
    except (TypeError, ValueError):
        return 0


@app.template_filter("when")
def when(ts):
    try:
        return datetime.strptime(ts, "%Y-%m-%d %H:%M:%S").strftime("%d %b %Y, %I:%M %p")
    except (TypeError, ValueError):
        return ts or ""


def parse_price(text):
    try:
        d = Decimal(str(text).strip())
    except (InvalidOperation, ValueError):
        return None
    if not d.is_finite() or d <= 0 or d > 100000:
        return None
    return int((d * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


def calc_tax(subtotal):
    return int((Decimal(subtotal) * TAX_PERCENT / 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))


ALLOWED_IMAGE_FORMATS = {"JPEG", "PNG", "WEBP", "GIF"}
IMAGE_ERROR = "That file is not a supported image. Upload a JPG, PNG, WEBP or GIF photo."
_PHOTO_NAME = re.compile(r"[0-9a-f]{20}\.jpg")


def save_photo(fs):
    """Validate an uploaded image, re-encode it as JPEG and return the stored file name."""
    try:
        raw = Image.open(fs.stream)
        if raw.format not in ALLOWED_IMAGE_FORMATS:
            raise ValueError(IMAGE_ERROR)
        img = ImageOps.exif_transpose(raw)
        if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
            img = img.convert("RGBA")
            flat = Image.new("RGB", img.size, (255, 255, 255))   # transparent PNG -> white, not black
            flat.paste(img, mask=img.getchannel("A"))
            img = flat
        else:
            img = img.convert("RGB")
    except ValueError:
        raise
    except Exception:
        raise ValueError(IMAGE_ERROR)
    img.thumbnail((900, 900))
    name = f"{secrets.token_hex(10)}.jpg"
    img.save(os.path.join(UPLOAD_DIR, name), "JPEG", quality=82, optimize=True)
    return name


def remove_photo_file(name):
    """Delete an uploaded photo, but only if no item or category still points at it."""
    if not name or not _PHOTO_NAME.fullmatch(name):
        return
    if get_db().execute("SELECT 1 FROM items WHERE image=? UNION ALL SELECT 1 FROM categories WHERE image=?",
                        (name, name)).fetchone():
        return
    try:
        os.remove(os.path.join(UPLOAD_DIR, name))
    except OSError:
        pass


_hits = {}


def rate_limited(key):
    t = time.time()
    recent = [x for x in _hits.get(key, []) if t - x < 3600]
    if len(recent) >= ORDER_LIMIT:
        _hits[key] = recent
        return True
    recent.append(t)
    _hits[key] = recent
    return False


def current_customer():
    """The signed-in, active customer account for this session, verified against the database.
    Admin / staff / kitchen / waiter sessions never count as a customer."""
    uid = session.get("uid")
    if not uid or session.get("role") != "customer":
        return None
    return get_db().execute(
        "SELECT id,full_name,phone FROM users WHERE id=? AND role='customer' AND active=1", (uid,)
    ).fetchone()


SAFE_NEXT = re.compile(r"/(?:online|t/[A-Za-z0-9_-]{8,128})(?:\?checkout=1)?")


def safe_next(value):
    """Only allow returning to the customer ordering pages (prevents open redirects)."""
    value = (value or "").strip()
    return value if SAFE_NEXT.fullmatch(value) else None


def login_required(*roles):
    def deco(fn):
        @wraps(fn)
        def wrapper(*a, **kw):
            uid = session.get("uid")
            if not uid:
                return redirect(url_for("login"))
            user = get_db().execute(
                "SELECT role,full_name,active FROM users WHERE id=?", (uid,)
            ).fetchone()
            if not user or not user["active"]:
                session.clear()
                return redirect(url_for("login", next=request.path))
            session["role"], session["full_name"] = user["role"], user["full_name"]
            if roles and session.get("role") not in roles:
                abort(403)
            return fn(*a, **kw)
        return wrapper
    return deco


def get_table(token):
    t = get_db().execute("SELECT * FROM tables WHERE token=? AND active=1", (token,)).fetchone()
    if not t:
        abort(404, "This table QR code is not valid. Please ask the staff for help.")
    return t


def order_by_pid(pid):
    o = get_db().execute(
        "SELECT o.*, COALESCE(t.name,'Online order') AS table_name "
        "FROM orders o LEFT JOIN tables t ON t.id=o.table_id "
        "WHERE o.public_id=?", (pid,)).fetchone()
    if not o:
        abort(404, "Order not found.")
    return o


def restrict_delivery_order_access(order):
    if session.get("role") == "delivery":
        courier = get_db().execute(
            "SELECT 1 FROM users WHERE id=? AND role='delivery' AND active=1", (session.get("uid"),)
        ).fetchone()
        if not courier or order["delivery_boy_id"] != session.get("uid"):
            abort(404)


def items_for(order_ids):
    if not order_ids:
        return {}
    q = ",".join("?" * len(order_ids))
    out = {}
    for r in get_db().execute(
            f"SELECT * FROM order_items WHERE order_id IN ({q}) ORDER BY id", list(order_ids)):
        out.setdefault(r["order_id"], []).append(r)
    return out


def safe_back(default="kitchen"):
    return url_for("floor" if request.form.get("back") == "floor" else default)


# -------------------------------------------------------------- customer
def catalogue():
    db = get_db()
    cats = db.execute("SELECT * FROM categories WHERE active=1 ORDER BY sort, id").fetchall()
    items = db.execute("SELECT * FROM items ORDER BY sort, name").fetchall()
    grouped = []
    for category in cats:
        category_items = [item for item in items if item["category_id"] == category["id"]]
        if category_items:
            grouped.append((category, category_items))
    return grouped


def public_base():
    return BASE_URL or request.url_root.rstrip("/")


def qr_png_response(url):
    img = qrcode.make(url, box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return send_file(buf, mimetype="image/png", max_age=0)


def active_table_by_token(token):
    if not token:
        return None
    return get_db().execute("SELECT * FROM tables WHERE token=? AND active=1", (token,)).fetchone()


@app.route("/")
def index():
    # The welcome QR is generated server-side. It opens the table's menu when the page is
    # opened with a valid ?t=<table token>, otherwise it opens online ordering.
    table = active_table_by_token(request.args.get("t", "").strip())
    return render_template("index.html", qr_token=table["token"] if table else None,
                           qr_table=table)


@app.route("/welcome-qr.png")
def welcome_qr():
    token = request.args.get("t", "").strip()
    if token:
        if not active_table_by_token(token):
            abort(404, "This table QR code is not valid.")
        return qr_png_response(f"{public_base()}/t/{token}")
    return qr_png_response(f"{public_base()}/online")


SCAN_PATH = re.compile(r"/t/([A-Za-z0-9_-]{8,128})/?")


def table_link_error(value):
    """Return (token, None) for a supported table QR link, otherwise (None, message)."""
    value = (value or "").strip()
    if not value:
        return None, "Table QR link is required."
    if len(value) > 500 or re.search(r"\s", value):
        return None, "Enter a valid table QR link."
    try:
        parts = urlsplit(value)
    except ValueError:
        return None, "Enter a valid table QR link."
    if parts.scheme or parts.netloc:
        if parts.scheme not in ("http", "https") or not parts.netloc:
            return None, "Enter a valid table QR link."
        hosts = {request.host.lower()}
        if BASE_URL:
            hosts.add(urlsplit(BASE_URL).netloc.lower())
        if parts.netloc.lower() not in hosts:
            return None, "That link is not a valid table QR for this restaurant."
    match = SCAN_PATH.fullmatch(parts.path)
    if not match:
        return None, "That link is not a valid table QR for this restaurant."
    if not active_table_by_token(match.group(1)):
        return None, "This table QR code is not valid or is no longer active."
    return match.group(1), None


@app.route("/scan/validate", methods=["POST"])
def scan_validate():
    data = request.get_json(silent=True)
    token, error = table_link_error(data.get("link") if isinstance(data, dict) else "")
    if error:
        return jsonify(ok=False, error=error), 400
    return jsonify(ok=True, url=url_for("menu", token=token))


def checkout_login_url(table=None):
    back = f"/t/{table['token']}?checkout=1" if table else "/online?checkout=1"
    return url_for("login", next=back)


def menu_context(table):
    customer = current_customer()
    require_login = table is None or REQUIRE_LOGIN_TABLE_ORDERS
    return dict(table=table, grouped=catalogue(), order_mode="dine_in" if table else "online",
                customer=customer, require_login=require_login,
                login_url=checkout_login_url(table))


@app.route("/t/<token>")
def menu(token):
    return render_template("menu.html", **menu_context(get_table(token)))


@app.route("/online")
def online_menu():
    return render_template("menu.html", **menu_context(None))


def mobile_number_error(value):
    if not value:
        return "Mobile number is required."
    if not re.fullmatch(r"[0-9]{10}", value):
        if len(value) > 10 or not re.fullmatch(r"[0-9]*", value):
            return "Only 10 numeric digits are allowed."
        return "Please enter a valid 10-digit mobile number."
    return None


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        full_name = request.form.get("full_name", "").strip()[:80]
        phone = request.form.get("phone", "")
        password = request.form.get("password", "")
        confirmation = request.form.get("confirm_password", "")
        phone_error = mobile_number_error(phone)
        nxt = safe_next(request.form.get("next"))
        if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
            flash("Username must be 3–32 letters, numbers, dots, underscores or hyphens.", "error")
        elif not full_name:
            flash("Full name is required.", "error")
        elif phone_error:
            flash(phone_error, "error")
        elif len(password) < 10:
            flash("Use a password with at least 10 characters.", "error")
        elif password != confirmation:
            flash("The passwords do not match.", "error")
        else:
            db = get_db()
            try:
                cur = db.execute(
                    "INSERT INTO users (username,password_hash,full_name,phone,role) "
                    "VALUES (?,?,?,?, 'customer')",
                    (username, generate_password_hash(password), full_name, phone))
                db.commit()
            except sqlite3.IntegrityError:
                flash("That username is already in use.", "error")
            else:
                session.clear()
                session.update(uid=cur.lastrowid, full_name=full_name, role="customer")
                return redirect(nxt or url_for("customer_dashboard"))
        return render_template("register.html", next=nxt), 400
    return render_template("register.html", next=safe_next(request.args.get("next")))


@app.route("/customer")
@login_required("customer")
def customer_dashboard():
    orders = get_db().execute(
        "SELECT o.id,o.public_id,o.number,o.order_type,o.fulfillment,o.status,o.total,o.created_at,"
        "COALESCE(t.name,'Online') AS order_location "
        "FROM orders o LEFT JOIN tables t ON t.id=o.table_id "
        "WHERE o.customer_id=? ORDER BY o.id DESC LIMIT 100",
        (session["uid"],)
    ).fetchall()
    return render_template("customer_dashboard.html", orders=orders)


def create_order(order_type, table, data):
    # Authentication is enforced here on the server (not just in the browser): this function is the
    # only place orders are written, and both order routes go through it.
    account = current_customer()
    if account is None and (order_type == "online" or REQUIRE_LOGIN_TABLE_ORDERS):
        flash(LOGIN_REQUIRED_MESSAGE, "info")
        return {"ok": False, "error": LOGIN_REQUIRED_MESSAGE, "login_required": True,
                "login_url": checkout_login_url(table)}, 401

    raw = data.get("items")
    if not isinstance(raw, list) or not raw or len(raw) > 40:
        return {"ok": False, "error": "Your cart is empty."}, 400

    wanted = {}
    for line in raw:
        try:
            iid, qty = int(line["id"]), int(line["qty"])
        except (KeyError, TypeError, ValueError):
            return {"ok": False, "error": "Invalid cart. Please refresh and try again."}, 400
        if not 1 <= qty <= 20:
            return {"ok": False, "error": "Quantity must be between 1 and 20."}, 400
        wanted[iid] = min(20, wanted.get(iid, 0) + qty)

    db = get_db()
    customer_id = account["id"] if account else None
    name = str(data.get("name") or (account["full_name"] if account else "")).strip()[:60]
    phone, address = None, None
    fulfillment, payment_method = "table", None
    if order_type == "online":
        phone = str(data.get("phone") or (account["phone"] if account and account["phone"] else ""))
        fulfillment = str(data.get("fulfillment") or "")
        payment_method = str(data.get("payment_method") or "")
        address = str(data.get("address") or "").strip()[:300] or None
        if not name:
            return {"ok": False, "error": "Enter your name to continue."}, 400
        phone_error = mobile_number_error(phone)
        if phone_error:
            return {"ok": False, "error": phone_error}, 400
        if fulfillment not in ("pickup", "delivery"):
            return {"ok": False, "error": "Choose pickup or delivery."}, 400
        if fulfillment == "delivery" and not address:
            return {"ok": False, "error": "Enter a delivery address."}, 400
        if payment_method not in ("counter", "cod"):
            return {"ok": False, "error": "Choose a supported payment method."}, 400
        if fulfillment == "pickup" and payment_method == "cod":
            return {"ok": False, "error": "Cash on delivery is only available for delivery orders."}, 400
        if fulfillment == "delivery" and payment_method != "cod":
            return {"ok": False, "error": "Choose cash on delivery for a delivery order."}, 400

    q = ",".join("?" * len(wanted))
    rows = {r["id"]: r for r in db.execute(
        f"SELECT i.*, c.active AS category_active FROM items i JOIN categories c ON c.id=i.category_id "
        f"WHERE i.id IN ({q})", list(wanted))}
    missing = [i for i in wanted if i not in rows]
    gone = [rows[i]["name"] for i in wanted
            if i in rows and not (rows[i]["available"] and rows[i]["category_active"])]
    if missing or gone:
        msg = "Sorry, not available right now: " + ", ".join(gone) if gone else \
            "Some items were removed from the menu. Please refresh."
        return {"ok": False, "error": msg}, 409

    limit_key = f"table{table['id']}" if table else f"online:{request.remote_addr or 'unknown'}"
    if rate_limited(limit_key):
        message = "Too many orders from this table. Please call the staff." if table else \
            "Too many online orders from this connection. Please try again later."
        return {"ok": False, "error": message}, 429

    note = str(data.get("note") or "").strip()[:300]
    subtotal = sum(rows[i]["price"] * n for i, n in wanted.items())   # prices come from DB only
    tax = calc_tax(subtotal)
    ts, pid = now(), secrets.token_urlsafe(9)

    # Duplicate protection (double click, retry after a slow response): serialise writers, then
    # return the order this customer just created if the same basket arrives again within seconds.
    db.execute("BEGIN IMMEDIATE")
    cutoff = (datetime.now(IST) - timedelta(seconds=15)).strftime("%Y-%m-%d %H:%M:%S")
    basket = sorted(wanted.items())
    for prev in db.execute(
            "SELECT id,public_id,number FROM orders WHERE customer_id=? AND order_type=? "
            "AND COALESCE(table_id,0)=? AND status!='cancelled' AND created_at>=? ORDER BY id DESC",
            (customer_id, order_type, table["id"] if table else 0, cutoff)).fetchall():
        prev_lines = sorted((r["item_id"], r["qty"]) for r in db.execute(
            "SELECT item_id,qty FROM order_items WHERE order_id=?", (prev["id"],)))
        if prev_lines == basket:
            db.rollback()
            return {"ok": True, "pid": prev["public_id"], "number": prev["number"], "duplicate": True,
                    "url": url_for("order_status", pid=prev["public_id"])}, 200
    cur = db.execute(
        "INSERT INTO orders (public_id, number, table_id, customer_id, order_type, fulfillment, customer_name, customer_phone, "
        "delivery_address, note, status, payment_status, payment_method, subtotal, tax, total, created_at, updated_at) "
        "VALUES (?, "
        "(SELECT COALESCE(MAX(number),0)+1 FROM orders WHERE substr(created_at,1,10)=?),"
        " ?,?,?,?,?,?,?,?,'placed','unpaid',?,?,?,?,?,?)",
        (pid, ts[:10], table["id"] if table else None, customer_id, order_type, fulfillment, name, phone, address,
         note, payment_method, subtotal, tax, subtotal + tax, ts, ts))
    for i, n in wanted.items():
        r = rows[i]
        db.execute("INSERT INTO order_items (order_id,item_id,name,price,qty,veg) VALUES (?,?,?,?,?,?)",
                   (cur.lastrowid, i, r["name"], r["price"], n, r["veg"]))
    db.execute("INSERT INTO order_status_history(order_id,status,changed_at) VALUES (?, 'placed', ?)",
               (cur.lastrowid, ts))
    number = db.execute("SELECT number FROM orders WHERE id=?", (cur.lastrowid,)).fetchone()[0]
    db.commit()
    return {"ok": True, "pid": pid, "number": number, "url": url_for("order_status", pid=pid)}, 200


@app.route("/t/<token>/order", methods=["POST"])
def place_order(token):
    table = get_table(token)
    data = request.get_json(silent=True)
    result, status = create_order("dine_in", table, data if isinstance(data, dict) else {})
    return jsonify(result), status


@app.route("/online/order", methods=["POST"])
def place_online_order():
    data = request.get_json(silent=True)
    result, status = create_order("online", None, data if isinstance(data, dict) else {})
    return jsonify(result), status


@app.route("/t/<token>/call", methods=["POST"])
def call_staff(token):
    table = get_table(token)
    kind = (request.get_json(silent=True) or {}).get("kind")
    if kind not in ("waiter", "bill"):
        return jsonify(ok=False, error="Unknown request."), 400
    db = get_db()
    if not db.execute("SELECT 1 FROM calls WHERE table_id=? AND kind=? AND status='open'",
                      (table["id"], kind)).fetchone():
        db.execute("INSERT INTO calls (table_id, kind, created_at) VALUES (?,?,?)",
                   (table["id"], kind, now()))
        db.commit()
    return jsonify(ok=True, message="Waiter is on the way." if kind == "waiter"
                   else "We'll bring the bill shortly.")


@app.route("/o/<pid>")
def order_status(pid):
    o = order_by_pid(pid)
    restrict_delivery_order_access(o)
    t = get_db().execute("SELECT token FROM tables WHERE id=?", (o["table_id"],)).fetchone() \
        if o["table_id"] else None
    delivery_boy = None
    if o["fulfillment"] == "delivery" and o["status"] in ("out_for_delivery", "delivered"):
        delivery_boy = get_db().execute(
            "SELECT full_name,phone FROM users WHERE id=?", (o["delivery_boy_id"],)
        ).fetchone() if o["delivery_boy_id"] else None
    history = get_db().execute(
        "SELECT status,changed_at FROM order_status_history WHERE order_id=? ORDER BY id",
        (o["id"],)).fetchall()
    return render_template("order_status.html", o=o, lines=items_for([o["id"]]).get(o["id"], []),
                           token=t["token"] if t else None, history=history,
                           flow=DELIVERY_FLOW if o["fulfillment"] == "delivery" else FLOW,
                           delivery_boy=delivery_boy)


@app.route("/o/<pid>/json")
def order_json(pid):
    o = order_by_pid(pid)
    restrict_delivery_order_access(o)
    response = {"status": o["status"], "label": CUSTOMER_LABEL[o["status"]],
                "paid": o["payment_status"] == "paid"}
    if o["fulfillment"] == "delivery":
        response["flow"] = [{"status": status, "label": CUSTOMER_LABEL[status]}
                            for status in DELIVERY_FLOW]
        if o["status"] in ("out_for_delivery", "delivered") and o["delivery_boy_id"]:
            boy = get_db().execute(
                "SELECT full_name,phone FROM users WHERE id=?", (o["delivery_boy_id"],)
            ).fetchone()
            if boy:
                response["delivery_boy_name"] = boy["full_name"]
                response["delivery_boy_phone"] = boy["phone"]
    return jsonify(response)


@app.route("/o/<pid>/cancel", methods=["POST"])
def order_cancel(pid):
    o = order_by_pid(pid)
    restrict_delivery_order_access(o)
    if o["status"] != "placed":
        flash("The kitchen has already started this order, so it can't be cancelled here. "
              "Please ask the staff.", "error")
    else:
        db = get_db()
        ts = now()
        db.execute("UPDATE orders SET status='cancelled', updated_at=? WHERE id=?", (ts, o["id"]))
        db.execute("INSERT INTO order_status_history(order_id,status,changed_at,changed_by) VALUES (?,?,?,?)",
                   (o["id"], "cancelled", ts, session.get("uid")))
        db.commit()
        flash("Order cancelled.", "ok")
    return redirect(url_for("order_status", pid=pid))


@app.route("/uploads/<path:filename>")
def uploaded(filename):
    return send_from_directory(UPLOAD_DIR, filename, max_age=86400)


# ----------------------------------------------------------------- staff
@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        nxt = safe_next(request.form.get("next"))
        user = get_db().execute("SELECT * FROM users WHERE username=?",
                                (request.form.get("username", "").strip(),)).fetchone()
        login_type = request.form.get("login_type", "")
        role_matches = (
            (login_type == "customer" and user and user["role"] == "customer")
            or (login_type == "staff" and user and user["role"] in ("staff", "kitchen", "waiter", "delivery"))
            or (login_type == "admin" and user and user["role"] == "admin")
        )
        if (user and user["active"] and role_matches
                and check_password_hash(user["password_hash"], request.form.get("password", ""))):
            session.clear()
            session.update(uid=user["id"], full_name=user["full_name"], role=user["role"])
            if user["role"] == "customer" and nxt:      # back to the pending checkout
                return redirect(nxt)
            destination = {
                "customer": "customer_dashboard", "admin": "admin_home",
                "waiter": "floor", "delivery": "delivery",
            }.get(user["role"], "kitchen")
            return redirect(url_for(destination))
        flash("Wrong username, password, or account type.", "error")
        return render_template("login.html", login_type=login_type, next=nxt), 401
    if request.args.get("reason") == "order":
        flash(LOGIN_REQUIRED_MESSAGE, "info")
    return render_template("login.html", login_type="customer", next=safe_next(request.args.get("next")))


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("index"))


def active_orders():
    db = get_db()
    orders = db.execute(
        "SELECT o.*, COALESCE(t.name,'Online') AS table_name FROM orders o "
        "LEFT JOIN tables t ON t.id=o.table_id "
        "WHERE o.status IN ('placed','accepted','preparing','ready') ORDER BY o.id").fetchall()
    return orders, items_for([o["id"] for o in orders])


@app.route("/kitchen")
@login_required("admin", "staff", "kitchen")
def kitchen():
    orders, lines = active_orders()
    return render_template("kitchen.html", orders=orders, lines=lines,
                           can_serve=session.get("role") in ("admin", "staff"))


@app.route("/kitchen/feed")
@login_required("admin", "staff", "kitchen")
def kitchen_feed():
    orders, lines = active_orders()
    return render_template("_kitchen_orders.html", orders=orders, lines=lines, back="kitchen",
                           can_serve=session.get("role") in ("admin", "staff"))


@app.route("/order/<int:oid>/status", methods=["POST"])
@login_required("admin", "staff", "kitchen", "waiter")
def set_status(oid):
    db = get_db()
    o = db.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
    if not o:
        abort(404)
    new = request.form.get("status", "")
    role = session.get("role")
    if o["fulfillment"] == "delivery":
        if role in ("admin", "staff"):
            ok = (o["status"] != "ready" and NEXT_STATUS.get(o["status"]) == new) or \
                (o["status"] == "placed" and new == "preparing") or \
                (new == "cancelled" and o["status"] in ("placed", "accepted", "preparing"))
        elif role == "kitchen":
            ok = (o["status"] == "placed" and new in ("accepted", "preparing")) or \
                (o["status"] == "accepted" and new == "preparing") or \
                (o["status"] == "preparing" and new == "ready")
        else:
            ok = False
    elif role in ("admin", "staff"):
        ok = NEXT_STATUS.get(o["status"]) == new or \
            (o["status"] == "placed" and new == "preparing") or \
            (new == "cancelled" and o["status"] in ("placed", "accepted", "preparing"))
    elif role == "kitchen":
        ok = (o["status"] == "placed" and new in ("accepted", "preparing")) or \
            (o["status"] == "accepted" and new == "preparing") or \
            (o["status"] == "preparing" and new == "ready")
    else:
        ok = o["status"] == "ready" and new == "served"
    if not ok:
        flash("That change is not allowed for this order.", "error")
    else:
        ts = now()
        db.execute("UPDATE orders SET status=?, updated_at=? WHERE id=?", (new, ts, oid))
        db.execute("INSERT INTO order_status_history(order_id,status,changed_at,changed_by) VALUES (?,?,?,?)",
                   (oid, new, ts, session.get("uid")))
        db.commit()
    return redirect(safe_back())


def floor_data():
    db = get_db()
    tables = db.execute("SELECT * FROM tables WHERE active=1 ORDER BY id").fetchall()
    open_by = {r["table_id"]: r for r in db.execute(
        "SELECT table_id, COUNT(*) n, SUM(total) amt FROM orders "
        "WHERE table_id IS NOT NULL AND payment_status='unpaid' AND status!='cancelled' GROUP BY table_id")}
    calls = {}
    for c in db.execute("SELECT * FROM calls WHERE status='open' ORDER BY id"):
        calls.setdefault(c["table_id"], []).append(c)
    ready = db.execute(
        "SELECT o.*, COALESCE(t.name,'Online') AS table_name FROM orders o "
        "LEFT JOIN tables t ON t.id=o.table_id "
        "WHERE o.status='ready' AND o.fulfillment!='delivery' ORDER BY o.updated_at"
    ).fetchall()
    ready_lines = items_for([o["id"] for o in ready])
    delivery_ready = ready_delivery_orders()
    return tables, open_by, calls, ready, ready_lines, delivery_ready


def ready_delivery_orders():
    return get_db().execute(
        "SELECT o.*, COALESCE(u.full_name,'') AS delivery_boy_name, "
        "(SELECT GROUP_CONCAT(qty || '× ' || name, ', ') FROM order_items WHERE order_id=o.id) AS summary "
        "FROM orders o LEFT JOIN users u ON u.id=o.delivery_boy_id "
        "WHERE o.order_type='online' AND o.fulfillment='delivery' AND o.status='ready' "
        "ORDER BY o.updated_at,o.id"
    ).fetchall()


def active_delivery_boys():
    return get_db().execute(
        "SELECT id,full_name,phone FROM users WHERE role='delivery' AND active=1 ORDER BY full_name"
    ).fetchall()


@app.route("/floor")
@login_required("admin", "staff", "waiter")
def floor():
    tables, open_by, calls, ready, ready_lines, delivery_ready = floor_data()
    return render_template("floor.html", tables=tables, open_by=open_by, calls=calls,
                           ready=ready, ready_lines=ready_lines, delivery_ready=delivery_ready,
                           delivery_boys=active_delivery_boys())


@app.route("/floor/feed")
@login_required("admin", "staff", "waiter")
def floor_feed():
    tables, open_by, calls, ready, ready_lines, delivery_ready = floor_data()
    return render_template("_floor_tables.html", tables=tables, open_by=open_by, calls=calls,
                           ready=ready, ready_lines=ready_lines, delivery_ready=delivery_ready,
                           delivery_boys=active_delivery_boys())


@app.route("/delivery")
@login_required("delivery")
def delivery():
    orders, lines = delivery_orders_for(session["uid"])
    return render_template("delivery.html", orders=orders, lines=lines)


def delivery_orders_for(uid):
    today = now()[:10]
    orders = get_db().execute(
        "SELECT o.* FROM orders o WHERE o.delivery_boy_id=? AND o.fulfillment='delivery' "
        "AND ((o.status IN ('ready','out_for_delivery')) OR "
        "(o.status='delivered' AND substr(o.delivered_at,1,10)=?)) "
        "ORDER BY CASE WHEN o.status='delivered' THEN 1 ELSE 0 END,o.id DESC",
        (uid, today)).fetchall()
    return orders, items_for([order["id"] for order in orders])


@app.route("/delivery/feed")
@login_required("delivery")
def delivery_feed():
    orders, lines = delivery_orders_for(session["uid"])
    return render_template("_delivery_orders.html", orders=orders, lines=lines)


@app.route("/delivery/order/<int:oid>/status", methods=["POST"])
@login_required("delivery")
def delivery_order_status(oid):
    db = get_db()
    db.execute("BEGIN IMMEDIATE")
    order = db.execute(
        "SELECT * FROM orders WHERE id=? AND fulfillment='delivery' AND delivery_boy_id=?",
        (oid, session["uid"])).fetchone()
    if not order:
        db.rollback()
        abort(404)
    new_status = request.form.get("status", "")
    if order["status"] == "ready" and new_status == "out_for_delivery":
        ts = now()
        db.execute(
            "UPDATE orders SET status='out_for_delivery',picked_up_at=?,updated_at=? WHERE id=?",
            (ts, ts, oid))
    elif order["status"] == "out_for_delivery" and new_status == "delivered":
        ts = now()
        db.execute(
            "UPDATE orders SET status='delivered',delivered_at=?,updated_at=? WHERE id=?",
            (ts, ts, oid))
        if order["payment_method"] == "cod" and order["payment_status"] != "paid":
            db.execute(
                "UPDATE orders SET payment_status='paid',payment_method='cash',paid_at=? WHERE id=? "
                "AND payment_status!='paid'", (ts, oid))
            if db.execute("SELECT changes()").fetchone()[0]:
                db.execute(
                    "INSERT INTO payment_records(order_id,method,amount,status,received_at) "
                    "VALUES (?,'cash',?,'paid',?)", (oid, order["total"], ts))
    else:
        db.rollback()
        flash("That delivery status change is not allowed.", "error")
        return redirect(url_for("delivery"))
    db.execute(
        "INSERT INTO order_status_history(order_id,status,changed_at,changed_by) VALUES (?,?,?,?)",
        (oid, new_status, ts, session["uid"]))
    db.commit()
    flash("Order status updated.", "ok")
    return redirect(url_for("delivery"))


@app.route("/order/<int:oid>/assign-delivery", methods=["POST"])
@login_required("admin", "staff", "waiter")
def assign_delivery(oid):
    db = get_db()
    try:
        delivery_boy_id = int(request.form.get("delivery_boy_id", ""))
    except ValueError:
        flash("Choose an active delivery boy.", "error")
        return redirect(url_for("admin_orders" if request.form.get("back") == "admin_orders" else "floor"))
    db.execute("BEGIN IMMEDIATE")
    order = db.execute(
        "SELECT id,status,fulfillment FROM orders WHERE id=?", (oid,)
    ).fetchone()
    boy = db.execute(
        "SELECT id FROM users WHERE id=? AND role='delivery' AND active=1", (delivery_boy_id,)
    ).fetchone()
    if not order or order["fulfillment"] != "delivery" or order["status"] != "ready" or not boy:
        db.rollback()
        flash("That order or delivery boy is not available for assignment.", "error")
        return redirect(url_for("admin_orders" if request.form.get("back") == "admin_orders" else "floor"))
    ts = now()
    db.execute(
        "UPDATE orders SET delivery_boy_id=?,assigned_at=?,updated_at=? WHERE id=?",
        (delivery_boy_id, ts, ts, oid))
    db.execute(
        "INSERT INTO order_status_history(order_id,status,changed_at,changed_by) VALUES (?, 'ready', ?, ?)",
        (oid, ts, session["uid"]))
    db.commit()
    flash("Delivery boy assigned.", "ok")
    return redirect(url_for("admin_orders" if request.form.get("back") == "admin_orders" else "floor"))


@app.route("/call/<int:cid>/done", methods=["POST"])
@login_required("admin", "staff", "waiter")
def call_done(cid):
    db = get_db()
    call = db.execute("SELECT * FROM calls WHERE id=?", (cid,)).fetchone()
    if not call:
        abort(404)
    db.execute("UPDATE calls SET status='done' WHERE id=?", (cid,))
    db.commit()
    return redirect(url_for("floor"))


def unpaid_orders(table_id):
    return get_db().execute(
        "SELECT * FROM orders WHERE table_id=? AND payment_status='unpaid' AND status!='cancelled' ORDER BY id",
        (table_id,)).fetchall()


@app.route("/bill/<int:table_id>")
@login_required("admin", "staff", "waiter")
def bill(table_id):
    table = get_db().execute("SELECT * FROM tables WHERE id=?", (table_id,)).fetchone()
    if not table:
        abort(404)
    orders = unpaid_orders(table_id)
    lines = items_for([o["id"] for o in orders])
    merged = {}
    for o in orders:
        for l in lines.get(o["id"], []):
            k = (l["name"], l["price"])
            merged[k] = merged.get(k, 0) + l["qty"]
    rows = [(n, p, q) for (n, p), q in merged.items()]
    totals = {"subtotal": sum(o["subtotal"] for o in orders), "tax": sum(o["tax"] for o in orders),
              "total": sum(o["total"] for o in orders)}
    pending = [o for o in orders if o["status"] != "served"]
    return render_template("bill.html", table=table, orders=orders, rows=rows, totals=totals,
                           pending=pending, printed_at=now())


@app.route("/bill/<int:table_id>/pay", methods=["POST"])
@login_required("admin", "staff", "waiter")
def bill_pay(table_id):
    method = request.form.get("method", "")
    if method not in ("cash", "upi", "card"):
        abort(400, "Choose a payment method.")
    db = get_db()
    orders = unpaid_orders(table_id)
    if not orders:
        flash("Nothing to pay for this table.", "error")
        return redirect(url_for("floor"))
    ts = now()
    for order in orders:
        db.execute("UPDATE orders SET payment_status='paid', payment_method=?, paid_at=? WHERE id=?",
                   (method, ts, order["id"]))
        db.execute("INSERT INTO payment_records(order_id,method,amount,status,received_at) "
                   "VALUES (?,?,?,'paid',?)", (order["id"], method, order["total"], ts))
    db.execute("UPDATE calls SET status='done' WHERE table_id=? AND kind='bill'", (table_id,))
    db.commit()
    flash(f"Payment received ({method.upper()}) - {money(sum(o['total'] for o in orders))}.", "ok")
    return redirect(url_for("floor"))


@app.route("/admin/orders/<int:oid>/payment", methods=["POST"])
@login_required("admin")
def admin_order_payment(oid):
    method = request.form.get("method", "")
    if method not in ("cash", "upi", "card"):
        abort(400, "Choose a valid received payment method.")
    db = get_db()
    order = db.execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
    if not order:
        abort(404)
    if order["status"] == "cancelled":
        flash("Cancelled orders cannot be marked paid.", "error")
    elif order["payment_status"] == "paid":
        flash("This order is already paid.", "error")
    else:
        ts = now()
        db.execute("UPDATE orders SET payment_status='paid',payment_method=?,paid_at=? WHERE id=?",
                   (method, ts, oid))
        db.execute(
            "INSERT INTO payment_records(order_id,method,amount,status,received_at) VALUES (?,?,?,'paid',?)",
            (oid, method, order["total"], ts))
        db.commit()
        flash(f"Payment marked received ({method.upper()}).", "ok")
    return redirect(url_for("admin_orders"))


# ----------------------------------------------------------------- admin
@app.route("/admin")
@login_required("admin")
def admin_home():
    db = get_db()
    today = now()[:10]
    one = lambda sql, *a: db.execute(sql, a).fetchone()[0]
    stats = {
        "orders": one("SELECT COUNT(*) FROM orders WHERE substr(created_at,1,10)=? AND status!='cancelled'", today),
        "revenue": one("SELECT COALESCE(SUM(total),0) FROM orders WHERE substr(paid_at,1,10)=? AND payment_status='paid'", today),
        "unpaid": one("SELECT COALESCE(SUM(total),0) FROM orders WHERE payment_status='unpaid' AND status!='cancelled'"),
        "active": one("SELECT COUNT(*) FROM orders WHERE status IN ('placed','accepted','preparing','ready')"),
        "out_for_delivery": one("SELECT COUNT(*) FROM orders WHERE status='out_for_delivery'"),
    }
    top = db.execute(
        "SELECT oi.name, SUM(oi.qty) q, SUM(oi.qty*oi.price) amt FROM order_items oi "
        "JOIN orders o ON o.id=oi.order_id WHERE substr(o.created_at,1,10)>=? AND o.status!='cancelled' "
        "GROUP BY oi.name ORDER BY q DESC LIMIT 6",
        ((datetime.now(IST) - timedelta(days=6)).strftime("%Y-%m-%d"),)).fetchall()
    days = []
    for n in range(6, -1, -1):
        d = (datetime.now(IST) - timedelta(days=n)).strftime("%Y-%m-%d")
        rev = one("SELECT COALESCE(SUM(total),0) FROM orders WHERE substr(paid_at,1,10)=? AND payment_status='paid'", d)
        days.append((d[5:], rev))
    peak = max([r for _, r in days] + [1])
    return render_template("admin_home.html", stats=stats, top=top, days=days, peak=peak)


@app.route("/admin/staff", methods=["GET", "POST"])
@login_required("admin")
def admin_staff():
    db = get_db()
    if request.method == "POST":
        action = request.form.get("action")
        if action == "add":
            username = request.form.get("username", "").strip()
            full_name = request.form.get("full_name", "").strip()[:80]
            phone = request.form.get("phone", "").strip()
            password = request.form.get("password", "")
            role = request.form.get("role", "")
            if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
                flash("Username must be 3–32 letters, numbers, dots, underscores or hyphens.", "error")
            elif not full_name:
                flash("Enter the staff member's name.", "error")
            elif role == "delivery" and mobile_number_error(phone):
                flash("Enter a valid 10-digit phone number for the delivery boy.", "error")
            elif len(password) < 10:
                flash("Use a password with at least 10 characters.", "error")
            elif role not in ("admin", "staff", "kitchen", "waiter", "delivery"):
                flash("Choose a valid staff role.", "error")
            else:
                try:
                    db.execute(
                        "INSERT INTO users (username,password_hash,full_name,phone,role) VALUES (?,?,?,?,?)",
                        (username, generate_password_hash(password), full_name, phone or None, role))
                    db.commit()
                    flash("Staff account created.", "ok")
                except sqlite3.IntegrityError:
                    flash("That username is already in use.", "error")
        elif action in ("toggle", "role"):
            try:
                uid = int(request.form.get("id", ""))
            except ValueError:
                abort(400, "Invalid staff account.")
            user = db.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
            if not user:
                abort(404, "Staff account not found.")
            new_role = request.form.get("role", user["role"])
            phone = request.form.get("phone", user["phone"] or "").strip()
            disabling = action == "toggle" and user["active"]
            changing_admin = user["role"] == "admin" and (
                disabling or (action == "role" and new_role != "admin"))
            if uid == session.get("uid") and (disabling or new_role != "admin"):
                flash("You cannot deactivate or demote your own account.", "error")
            elif changing_admin and db.execute(
                    "SELECT COUNT(*) FROM users WHERE role='admin' AND active=1").fetchone()[0] <= 1:
                flash("Keep at least one active manager account.", "error")
            elif action == "toggle":
                db.execute("UPDATE users SET active=1-active WHERE id=?", (uid,))
                db.commit()
                flash("Staff account status updated.", "ok")
            elif new_role == "delivery" and mobile_number_error(phone):
                flash("Enter a valid 10-digit phone number for the delivery boy.", "error")
            elif phone and mobile_number_error(phone):
                flash("Enter a valid 10-digit phone number.", "error")
            elif new_role not in ("admin", "staff", "kitchen", "waiter", "delivery"):
                flash("Choose a valid staff role.", "error")
            else:
                db.execute("UPDATE users SET role=?,phone=? WHERE id=?", (new_role, phone or None, uid))
                db.commit()
                flash("Staff role updated.", "ok")
        return redirect(url_for("admin_staff"))
    users = db.execute(
        "SELECT id,username,full_name,phone,role,active FROM users "
        "WHERE role!='customer' ORDER BY full_name,username"
    ).fetchall()
    return render_template("admin_staff.html", users=users)


@app.route("/admin/menu")
@login_required("admin")
def admin_menu():
    db = get_db()
    cats = db.execute("SELECT * FROM categories ORDER BY sort, id").fetchall()
    items = db.execute("SELECT * FROM items ORDER BY sort, name").fetchall()
    return render_template("admin_menu.html", cats=cats, items=items)


@app.route("/admin/category", methods=["POST"])
@login_required("admin")
def admin_category():
    db = get_db()
    f = request.form
    action, cid = f.get("action"), f.get("id")
    name = f.get("name", "").strip()[:40]
    emoji = f.get("emoji", "").strip()[:4] or "🍽️"
    description = f.get("description", "").strip()[:200]
    photo = request.files.get("photo")
    wants_photo = bool(photo and photo.filename)

    def new_photo():
        """(file name or None, error or None) for the uploaded category image."""
        if not wants_photo:
            return None, None
        try:
            return save_photo(photo), None
        except ValueError as exc:
            return None, str(exc)

    if action == "add":
        if not name:
            flash("Category name is required.", "error")
        else:
            image, error = new_photo()
            if error:
                flash(error, "error")
            else:
                db.execute("INSERT INTO categories (name, emoji, description, image, active, sort) VALUES (?,?,?,?,?,"
                           "(SELECT COALESCE(MAX(sort),0)+1 FROM categories))",
                           (name, emoji, description, image, 0 if f.get("active") == "0" else 1))
                flash("Category added.", "ok")
    elif action == "rename" and cid and name:
        cat = db.execute("SELECT * FROM categories WHERE id=?", (cid,)).fetchone()
        if not cat:
            abort(404, "Category not found.")
        image, error = new_photo()
        if error:
            flash(error, "error")
        else:
            final = image or (None if f.get("remove_photo") == "1" else cat["image"])
            active = cat["active"] if f.get("active") is None else (0 if f.get("active") == "0" else 1)
            db.execute("UPDATE categories SET name=?, emoji=?, description=?, image=?, active=? WHERE id=?",
                       (name, emoji, description, final, active, cid))
            db.commit()
            if final != cat["image"]:
                remove_photo_file(cat["image"])
            flash("Category updated.", "ok")
    elif action == "delete" and cid:
        cat = db.execute("SELECT * FROM categories WHERE id=?", (cid,)).fetchone()
        if db.execute("SELECT 1 FROM items WHERE category_id=?", (cid,)).fetchone():
            flash("Move or delete the items in this category first.", "error")
        elif cat:
            db.execute("DELETE FROM categories WHERE id=?", (cid,))
            db.commit()
            remove_photo_file(cat["image"])
            flash("Category deleted.", "ok")
    db.commit()
    return redirect(url_for("admin_menu"))


def read_item_form(existing=None):
    f = request.form
    errors, data = [], {}
    data["name"] = f.get("name", "").strip()[:80]
    data["description"] = f.get("description", "").strip()[:300]
    data["price"] = parse_price(f.get("price", ""))
    data["veg"] = 1 if f.get("veg") == "1" else 0
    data["available"] = 1 if f.get("available") == "1" else 0
    cat = get_db().execute("SELECT id FROM categories WHERE id=?", (f.get("category_id"),)).fetchone()
    data["category_id"] = cat["id"] if cat else None
    if not data["name"]:
        errors.append("Item name is required.")
    if data["price"] is None:
        errors.append("Enter a valid price (for example 149 or 149.50).")
    if data["category_id"] is None:
        errors.append("Choose a category (add one first if the list is empty).")
    # The image reference always belongs to this item: keep its own, replace it with the new upload,
    # or clear it. Nothing is ever picked from a category name or a default.
    data["image"] = existing["image"] if existing else None
    if existing and f.get("remove_photo") == "1":
        data["image"] = None
    photo = request.files.get("photo")
    if photo and photo.filename and not errors:
        try:
            data["image"] = save_photo(photo)
        except ValueError as exc:
            errors.append(str(exc))
    return data, errors


@app.route("/admin/item/new", methods=["GET", "POST"])
@app.route("/admin/item/<int:iid>/edit", methods=["GET", "POST"])
@login_required("admin")
def admin_item(iid=None):
    db = get_db()
    item = None
    if iid is not None:
        item = db.execute("SELECT * FROM items WHERE id=?", (iid,)).fetchone()
        if not item:
            abort(404)
    cats = db.execute("SELECT * FROM categories ORDER BY sort, id").fetchall()
    if request.method == "POST":
        data, errors = read_item_form(item)
        if errors:
            for e in errors:
                flash(e, "error")
            shown = request.form.to_dict()
            shown["image"] = item["image"] if item else None
            return render_template("admin_item.html", item=shown, cats=cats, iid=iid,
                                   price_text=request.form.get("price", "")), 400
        if item:
            db.execute("UPDATE items SET category_id=?, name=?, description=?, price=?, veg=?, available=?, image=? "
                       "WHERE id=?", (data["category_id"], data["name"], data["description"], data["price"],
                                      data["veg"], data["available"], data["image"], iid))
        else:
            db.execute("INSERT INTO items (category_id,name,description,price,veg,available,image) VALUES (?,?,?,?,?,?,?)",
                       (data["category_id"], data["name"], data["description"], data["price"],
                        data["veg"], data["available"], data["image"]))
        db.commit()
        if item and item["image"] != data["image"]:
            remove_photo_file(item["image"])        # replaced / removed photo of THIS item only
        flash("Item saved.", "ok")
        return redirect(url_for("admin_menu"))
    defaults = item or {"name": "", "description": "", "veg": 1, "available": 1, "category_id": None, "image": None}
    price_text = f"{item['price'] / 100:g}" if item else ""
    return render_template("admin_item.html", item=defaults, cats=cats, iid=iid, price_text=price_text)


@app.route("/admin/item/<int:iid>/toggle", methods=["POST"])
@login_required("admin")
def admin_item_toggle(iid):
    db = get_db()
    db.execute("UPDATE items SET available = 1 - available WHERE id=?", (iid,))
    db.commit()
    return redirect(url_for("admin_menu") + f"#i{iid}")


@app.route("/admin/item/<int:iid>/delete", methods=["POST"])
@login_required("admin")
def admin_item_delete(iid):
    db = get_db()
    item = db.execute("SELECT image FROM items WHERE id=?", (iid,)).fetchone()
    db.execute("DELETE FROM items WHERE id=?", (iid,))   # order history keeps its own name/price copy
    db.commit()
    if item:
        remove_photo_file(item["image"])                  # only if no other item/category uses that file
    flash("Item deleted.", "ok")
    return redirect(url_for("admin_menu"))


def table_url(token):
    return f"{BASE_URL or request.url_root.rstrip('/')}/t/{token}"


@app.route("/admin/tables", methods=["GET", "POST"])
@login_required("admin")
def admin_tables():
    db = get_db()
    if request.method == "POST":
        action, tid = request.form.get("action"), request.form.get("id")
        if action == "add":
            name = request.form.get("name", "").strip()[:30]
            if name:
                db.execute("INSERT INTO tables (name, token) VALUES (?,?)", (name, secrets.token_urlsafe(24)))
                flash("Table added.", "ok")
            else:
                flash("Table name is required.", "error")
        elif action == "toggle" and tid:
            db.execute("UPDATE tables SET active = 1 - active WHERE id=?", (tid,))
        elif action == "delete" and tid:
            if db.execute("SELECT 1 FROM orders WHERE table_id=?", (tid,)).fetchone():
                flash("This table has order history, so it can't be deleted. Deactivate it instead.", "error")
            else:
                db.execute("DELETE FROM calls WHERE table_id=?", (tid,))
                db.execute("DELETE FROM tables WHERE id=?", (tid,))
                flash("Table deleted.", "ok")
        db.commit()
        return redirect(url_for("admin_tables"))
    tables = db.execute("SELECT * FROM tables ORDER BY id").fetchall()
    return render_template("admin_tables.html", tables=tables, urls={t["id"]: table_url(t["token"]) for t in tables})


@app.route("/admin/tables/<int:tid>/qr.png")
@login_required("admin")
def admin_qr(tid):
    t = get_db().execute("SELECT * FROM tables WHERE id=?", (tid,)).fetchone()
    if not t:
        abort(404)
    return qr_png_response(table_url(t["token"]))


@app.route("/admin/tables/print")
@login_required("admin")
def admin_tables_print():
    tables = get_db().execute("SELECT * FROM tables WHERE active=1 ORDER BY id").fetchall()
    return render_template("tables_print.html", tables=tables)


def orders_query():
    day = request.args.get("date", "").strip()
    status = request.args.get("status", "")
    where, args = [], []
    if len(day) == 10:
        where.append("substr(o.created_at,1,10)=?")
        args.append(day)
    if status in STATUS_LABEL:
        where.append("o.status=?")
        args.append(status)
    sql = ("SELECT o.*, COALESCE(t.name,'Online') AS table_name, "
           "COALESCE(u.full_name,'') AS delivery_boy_name, "
           "(SELECT GROUP_CONCAT(qty || '× ' || name, ', ') FROM order_items WHERE order_id=o.id) AS summary "
           "FROM orders o LEFT JOIN tables t ON t.id=o.table_id "
           "LEFT JOIN users u ON u.id=o.delivery_boy_id "
           + ("WHERE " + " AND ".join(where) if where else "") + " ORDER BY o.id DESC LIMIT 500")
    return get_db().execute(sql, args).fetchall(), day, status


@app.route("/admin/orders")
@login_required("admin")
def admin_orders():
    rows, day, status = orders_query()
    return render_template("admin_orders.html", rows=rows, day=day, f_status=status,
                           delivery_ready=ready_delivery_orders(), delivery_boys=active_delivery_boys())


@app.route("/admin/orders.csv")
@login_required("admin")
def admin_orders_csv():
    rows, _, _ = orders_query()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Order", "Created", "Type", "Table/Fulfillment", "Customer", "Phone",
                "Status", "Delivery boy", "Assigned at", "Picked up at", "Delivered at",
                "Payment", "Method", "Subtotal", "Tax", "Total", "Items", "Note"])
    for r in rows:
        def safe(v):  # stop spreadsheet formula injection from customer-typed text
            v = "" if v is None else str(v)
            return "'" + v if v[:1] in "=+-@" else v
        location = r["table_name"] if r["order_type"] == "dine_in" else r["fulfillment"]
        w.writerow([f"#{r['number']}", r["created_at"], r["order_type"], location,
                    safe(r["customer_name"]), safe(r["customer_phone"]),
                    r["status"], safe(r["delivery_boy_name"]), r["assigned_at"] or "",
                    r["picked_up_at"] or "", r["delivered_at"] or "",
                    r["payment_status"], r["payment_method"] or "",
                    r["subtotal"] / 100, r["tax"] / 100, r["total"] / 100, safe(r["summary"]), safe(r["note"])])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=orders.csv"})


@app.route("/admin/payments")
@login_required("admin")
def admin_payments():
    rows = get_db().execute(
        "SELECT p.*,o.number,o.status AS order_status,o.order_type,o.fulfillment,o.customer_name,"
        "COALESCE(t.name,'Online') AS table_name,COALESCE(u.full_name,'') AS delivery_boy_name "
        "FROM payment_records p JOIN orders o ON o.id=p.order_id "
        "LEFT JOIN tables t ON t.id=o.table_id "
        "LEFT JOIN users u ON u.id=o.delivery_boy_id ORDER BY p.id DESC LIMIT 500"
    ).fetchall()
    return render_template("admin_payments.html", rows=rows)


@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(413)
def http_error(err):
    code = getattr(err, "code", 500)
    msg = {413: "That file is too large (max 10 MB)."}.get(code, getattr(err, "description", ""))
    return render_template("error.html", code=code, msg=msg), code


if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "5000")),
            debug=os.environ.get("FLASK_DEBUG") == "1")