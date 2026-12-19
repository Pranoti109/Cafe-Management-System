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
    "served": "Served", "cancelled": "Cancelled",
}
CUSTOMER_LABEL = {
    "placed": "Order received", "accepted": "Order accepted", "preparing": "Being prepared", "ready": "Ready!",
    "served": "Served", "cancelled": "Cancelled",
}
NEXT_STATUS = {"placed": "accepted", "accepted": "preparing", "preparing": "ready", "ready": "served"}
NEXT_LABEL = {"placed": "Accept order", "accepted": "Start preparing", "preparing": "Mark ready", "ready": "Mark served"}
FLOW = ["placed", "accepted", "preparing", "ready", "served"]
ACTIVE = ("placed", "accepted", "preparing", "ready")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL, full_name TEXT NOT NULL, phone TEXT,
  role TEXT NOT NULL CHECK (role IN ('admin','staff','kitchen','waiter','customer')),
  active INTEGER NOT NULL DEFAULT 1);
CREATE TABLE IF NOT EXISTS categories (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, emoji TEXT NOT NULL DEFAULT '🍽️',
  sort INTEGER NOT NULL DEFAULT 0);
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
  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, paid_at TEXT);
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

    user_columns = {r[1] for r in db.execute("PRAGMA table_info(users)")}
    user_sql = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()[0]
    if "active" not in user_columns or "phone" not in user_columns or "'customer'" not in user_sql:
        db.execute(
            "CREATE TABLE users_new (id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL, "
            "password_hash TEXT NOT NULL, full_name TEXT NOT NULL, phone TEXT, "
            "role TEXT NOT NULL CHECK (role IN ('admin','staff','kitchen','waiter','customer')), "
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
        "FLOW": FLOW, "me": session.get("full_name"), "role": session.get("role"),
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


def save_photo(fs):
    try:
        img = ImageOps.exif_transpose(Image.open(fs.stream)).convert("RGB")
    except Exception:
        raise ValueError("That file is not a valid image (use JPG or PNG).")
    img.thumbnail((900, 900))
    name = f"{secrets.token_hex(10)}.jpg"
    img.save(os.path.join(UPLOAD_DIR, name), "JPEG", quality=82, optimize=True)
    return name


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
    cats = db.execute("SELECT * FROM categories ORDER BY sort, id").fetchall()
    items = db.execute("SELECT * FROM items ORDER BY sort, name").fetchall()
    grouped = []
    for category in cats:
        category_items = [item for item in items if item["category_id"] == category["id"]]
        if category_items:
            grouped.append((category, category_items))
    return grouped


def menu_fallback_photo(category_name, item_name):
    category = (category_name or "").casefold()
    item = (item_name or "").casefold()

    def contains(text, words):
        return any(word in text for word in words)

    if contains(item, ("dessert", "sweet", "cake", "brownie", "gulab", "ice cream")):
        return "menu-desserts.jpg"
    if contains(item, ("drink", "coffee", "juice", "soda", "lassi", "chaas")):
        return "menu-drinks.jpg"
    if contains(item, ("pizza", "pasta")):
        return "menu-pizza.jpg"
    if contains(item, ("burger",)):
        return "menu-burger.jpg"
    if contains(item, ("sandwich",)):
        return "menu-sandwich.jpg"
    if contains(item, ("naan", "roti", "bread", "rice", "biryani", "pulao")):
        return "menu-rice.jpg"
    if contains(category, ("dessert", "sweet")):
        return "menu-desserts.jpg"
    if contains(category, ("drink", "beverage")):
        return "menu-drinks.jpg"
    if contains(category, ("pizza", "pasta")):
        return "menu-pizza.jpg"
    if contains(category, ("burger",)):
        return "menu-burger.jpg"
    if contains(category, ("sandwich",)):
        return "menu-sandwich.jpg"
    if contains(category, ("bread", "rice")):
        return "menu-rice.jpg"
    if contains(category, ("starter", "snack", "appetizer")):
        return "menu-starters.jpg"
    return "menu-curry.jpg"


app.jinja_env.globals["menu_fallback_photo"] = menu_fallback_photo


@app.route("/")
def index():
    return render_template("index.html")


@app.route("/t/<token>")
def menu(token):
    table = get_table(token)
    return render_template("menu.html", table=table, grouped=catalogue(), order_mode="dine_in")


@app.route("/online")
def online_menu():
    return render_template("menu.html", table=None, grouped=catalogue(), order_mode="online")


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
                return redirect(url_for("customer_dashboard"))
        return render_template("register.html"), 400
    return render_template("register.html")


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
    account = None
    if session.get("role") == "customer":
        account = db.execute(
            "SELECT id,full_name,phone FROM users WHERE id=? AND role='customer' AND active=1",
            (session.get("uid"),)
        ).fetchone()
    customer_id = account["id"] if account else None
    name = str(data.get("name") or (account["full_name"] if account else "")).strip()[:60]
    phone, address = None, None
    fulfillment, payment_method = "table", None
    if order_type == "online":
        phone = str(data.get("phone") or (account["phone"] if account else ""))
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
    rows = {r["id"]: r for r in db.execute(f"SELECT * FROM items WHERE id IN ({q})", list(wanted))}
    missing = [i for i in wanted if i not in rows]
    gone = [rows[i]["name"] for i in wanted if i in rows and not rows[i]["available"]]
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
    t = get_db().execute("SELECT token FROM tables WHERE id=?", (o["table_id"],)).fetchone() \
        if o["table_id"] else None
    history = get_db().execute(
        "SELECT status,changed_at FROM order_status_history WHERE order_id=? ORDER BY id",
        (o["id"],)).fetchall()
    return render_template("order_status.html", o=o, lines=items_for([o["id"]]).get(o["id"], []),
                           token=t["token"] if t else None, history=history)


@app.route("/o/<pid>/json")
def order_json(pid):
    o = order_by_pid(pid)
    return jsonify(status=o["status"], label=CUSTOMER_LABEL[o["status"]], paid=o["payment_status"] == "paid")


@app.route("/o/<pid>/cancel", methods=["POST"])
def order_cancel(pid):
    o = order_by_pid(pid)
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
        user = get_db().execute("SELECT * FROM users WHERE username=?",
                                (request.form.get("username", "").strip(),)).fetchone()
        login_type = request.form.get("login_type", "")
        role_matches = (
            (login_type == "customer" and user and user["role"] == "customer")
            or (login_type == "staff" and user and user["role"] in ("staff", "kitchen", "waiter"))
            or (login_type == "admin" and user and user["role"] == "admin")
        )
        if (user and user["active"] and role_matches
                and check_password_hash(user["password_hash"], request.form.get("password", ""))):
            session.clear()
            session.update(uid=user["id"], full_name=user["full_name"], role=user["role"])
            destination = {
                "customer": "customer_dashboard", "admin": "admin_home",
                "waiter": "floor",
            }.get(user["role"], "kitchen")
            return redirect(url_for(destination))
        flash("Wrong username, password, or account type.", "error")
        return render_template("login.html", login_type=login_type), 401
    return render_template("login.html", login_type="customer")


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
    if role in ("admin", "staff"):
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
        "LEFT JOIN tables t ON t.id=o.table_id WHERE o.status='ready' ORDER BY o.updated_at"
    ).fetchall()
    ready_lines = items_for([o["id"] for o in ready])
    return tables, open_by, calls, ready, ready_lines


@app.route("/floor")
@login_required("admin", "staff", "waiter")
def floor():
    tables, open_by, calls, ready, ready_lines = floor_data()
    return render_template("floor.html", tables=tables, open_by=open_by, calls=calls,
                           ready=ready, ready_lines=ready_lines)


@app.route("/floor/feed")
@login_required("admin", "staff", "waiter")
def floor_feed():
    tables, open_by, calls, ready, ready_lines = floor_data()
    return render_template("_floor_tables.html", tables=tables, open_by=open_by, calls=calls,
                           ready=ready, ready_lines=ready_lines)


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
            password = request.form.get("password", "")
            role = request.form.get("role", "")
            if not re.fullmatch(r"[A-Za-z0-9_.-]{3,32}", username):
                flash("Username must be 3–32 letters, numbers, dots, underscores or hyphens.", "error")
            elif not full_name:
                flash("Enter the staff member's name.", "error")
            elif len(password) < 10:
                flash("Use a password with at least 10 characters.", "error")
            elif role not in ("admin", "staff", "kitchen", "waiter"):
                flash("Choose a valid staff role.", "error")
            else:
                try:
                    db.execute(
                        "INSERT INTO users (username,password_hash,full_name,role) VALUES (?,?,?,?)",
                        (username, generate_password_hash(password), full_name, role))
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
            elif new_role not in ("admin", "staff", "kitchen", "waiter"):
                flash("Choose a valid staff role.", "error")
            else:
                db.execute("UPDATE users SET role=? WHERE id=?", (new_role, uid))
                db.commit()
                flash("Staff role updated.", "ok")
        return redirect(url_for("admin_staff"))
    users = db.execute(
        "SELECT id,username,full_name,role,active FROM users "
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
    action, cid = request.form.get("action"), request.form.get("id")
    name = request.form.get("name", "").strip()[:40]
    emoji = request.form.get("emoji", "").strip()[:4] or "🍽️"
    if action == "add":
        if not name:
            flash("Category name is required.", "error")
        else:
            db.execute("INSERT INTO categories (name, emoji, sort) VALUES (?,?,"
                       "(SELECT COALESCE(MAX(sort),0)+1 FROM categories))", (name, emoji))
            flash("Category added.", "ok")
    elif action == "rename" and cid and name:
        db.execute("UPDATE categories SET name=?, emoji=? WHERE id=?", (name, emoji, cid))
        flash("Category updated.", "ok")
    elif action == "delete" and cid:
        if db.execute("SELECT 1 FROM items WHERE category_id=?", (cid,)).fetchone():
            flash("Move or delete the items in this category first.", "error")
        else:
            db.execute("DELETE FROM categories WHERE id=?", (cid,))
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
    data["image"] = existing["image"] if existing else None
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
            return render_template("admin_item.html", item=request.form, cats=cats, iid=iid, price_text=request.form.get("price", "")), 400
        if item:
            db.execute("UPDATE items SET category_id=?, name=?, description=?, price=?, veg=?, available=?, image=? "
                       "WHERE id=?", (data["category_id"], data["name"], data["description"], data["price"],
                                      data["veg"], data["available"], data["image"], iid))
        else:
            db.execute("INSERT INTO items (category_id,name,description,price,veg,available,image) VALUES (?,?,?,?,?,?,?)",
                       (data["category_id"], data["name"], data["description"], data["price"],
                        data["veg"], data["available"], data["image"]))
        db.commit()
        flash("Item saved.", "ok")
        return redirect(url_for("admin_menu"))
    defaults = item or {"name": "", "description": "", "veg": 1, "available": 1, "category_id": None}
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
    db.execute("DELETE FROM items WHERE id=?", (iid,))   # order history keeps its own name/price copy
    db.commit()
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
    img = qrcode.make(table_url(t["token"]), box_size=10, border=2)
    buf = io.BytesIO()
    img.save(buf, "PNG")
    buf.seek(0)
    return send_file(buf, mimetype="image/png", max_age=0)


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
           "(SELECT GROUP_CONCAT(qty || '× ' || name, ', ') FROM order_items WHERE order_id=o.id) AS summary "
           "FROM orders o LEFT JOIN tables t ON t.id=o.table_id "
           + ("WHERE " + " AND ".join(where) if where else "") + " ORDER BY o.id DESC LIMIT 500")
    return get_db().execute(sql, args).fetchall(), day, status


@app.route("/admin/orders")
@login_required("admin")
def admin_orders():
    rows, day, status = orders_query()
    return render_template("admin_orders.html", rows=rows, day=day, f_status=status)


@app.route("/admin/orders.csv")
@login_required("admin")
def admin_orders_csv():
    rows, _, _ = orders_query()
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Order", "Created", "Type", "Table/Fulfillment", "Customer", "Phone",
                "Status", "Payment", "Method", "Subtotal", "Tax", "Total", "Items", "Note"])
    for r in rows:
        def safe(v):  # stop spreadsheet formula injection from customer-typed text
            v = "" if v is None else str(v)
            return "'" + v if v[:1] in "=+-@" else v
        location = r["table_name"] if r["order_type"] == "dine_in" else r["fulfillment"]
        w.writerow([f"#{r['number']}", r["created_at"], r["order_type"], location,
                    safe(r["customer_name"]), safe(r["customer_phone"]),
                    r["status"], r["payment_status"], r["payment_method"] or "",
                    r["subtotal"] / 100, r["tax"] / 100, r["total"] / 100, safe(r["summary"]), safe(r["note"])])
    return Response(buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=orders.csv"})


@app.route("/admin/payments")
@login_required("admin")
def admin_payments():
    rows = get_db().execute(
        "SELECT p.*,o.number,o.order_type,o.fulfillment,o.customer_name,"
        "COALESCE(t.name,'Online') AS table_name "
        "FROM payment_records p JOIN orders o ON o.id=p.order_id "
        "LEFT JOIN tables t ON t.id=o.table_id ORDER BY p.id DESC LIMIT 500"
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
