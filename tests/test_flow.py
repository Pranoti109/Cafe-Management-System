"""End-to-end tests:  python -m unittest discover -s tests -v"""
import io
import os
import sqlite3
import sys
import tempfile
import unittest

_tmp = tempfile.mkdtemp()
os.environ["DB_PATH"] = os.path.join(_tmp, "test.db")
os.environ["UPLOAD_DIR"] = os.path.join(_tmp, "uploads")
os.environ["ORDER_LIMIT"] = "1000"
os.environ["TAX_PERCENT"] = "5"
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from PIL import Image  # noqa: E402

import app as portal  # noqa: E402


def sql(query, *args):
    con = sqlite3.connect(portal.DB_PATH)
    con.row_factory = sqlite3.Row
    rows = con.execute(query, args).fetchall()
    con.commit()
    con.close()
    return rows


def png():
    b = io.BytesIO()
    Image.new("RGB", (400, 300), (200, 120, 60)).save(b, "PNG")
    b.seek(0)
    return b


def csrf(client, path="/"):
    client.get(path)
    with client.session_transaction() as s:
        return s["_csrf"]


def staff(user="admin", pwd="admin123"):
    c = portal.app.test_client()
    login_type = "admin" if user == "admin" else "staff"
    r = c.post("/login", data={"_csrf": csrf(c, "/login"), "username": user, "password": pwd,
                               "login_type": login_type})
    assert r.status_code == 302, r.data[:200]
    c.get("/kitchen")  # make sure a fresh token exists after login
    return c


def post_form(c, url, **data):
    with c.session_transaction() as s:
        data["_csrf"] = s["_csrf"]
    return c.post(url, data=data, content_type="multipart/form-data")


class RestaurantTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        portal.app.config["TESTING"] = True
        admin = staff()
        post_form(admin, "/admin/category", action="add", name="Mains", emoji="🍛")
        cat = sql("SELECT id FROM categories")[0]["id"]
        for name, price, veg in (("Paneer Masala", "200", "1"), ("Butter Chicken", "249.50", "")):
            post_form(admin, "/admin/item/new", category_id=str(cat), name=name, price=price,
                      veg=veg, available="1", description="tasty")
        post_form(admin, "/admin/item/new", category_id=str(cat), name="Sold Dish", price="99", veg="1")  # unavailable
        post_form(admin, "/admin/tables", action="add", name="Table 1")
        cls.token = sql("SELECT token FROM tables")[0]["token"]
        cls.ids = {r["name"]: r["id"] for r in sql("SELECT id, name FROM items")}

    def order(self, lines, token=None, **extra):
        c = portal.app.test_client()
        tok = csrf(c, f"/t/{token or self.token}")
        body = {"items": lines, "name": "Asha", "note": "less spicy"}
        body.update(extra)
        return c, c.post(f"/t/{token or self.token}/order", json=body, headers={"X-CSRF-Token": tok})

    # ------------------------------------------------------------------
    def test_public_pages_and_menu(self):
        c = portal.app.test_client()
        welcome = c.get("/")
        self.assertEqual(welcome.status_code, 200)
        self.assertIn(b"Login", welcome.data)
        self.assertIn(b"Register", welcome.data)
        self.assertIn(b"Taste of Togetherness", welcome.data)
        page = c.get(f"/t/{self.token}")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Paneer Masala", page.data)
        self.assertIn(b"Sold out", page.data)
        self.assertEqual(c.get("/t/doesnotexist").status_code, 404)
        online = c.get("/online")
        self.assertEqual(online.status_code, 200)
        self.assertIn(b"Explore Our Menu", online.data)
        self.assertIn(b"All Items", online.data)
        self.assertIn(b"Grid view", online.data)
        self.assertIn(b"List view", online.data)
        self.assertIn(b"Add to Cart", online.data)
        self.assertNotIn(b"Veg only", online.data)
        self.assertNotIn(b">Home</a>", online.data)
        self.assertIn(b"menu-curry.jpg", online.data)
        self.assertEqual(c.get("/kitchen").status_code, 302)       # login required
        self.assertEqual(c.get("/admin").status_code, 302)

    def test_order_prices_come_from_server(self):
        c, r = self.order([{"id": self.ids["Paneer Masala"], "qty": 2},
                           {"id": self.ids["Butter Chicken"], "qty": 1, "price": 1}])  # client price ignored
        self.assertEqual(r.status_code, 200, r.data)
        pid = r.get_json()["pid"]
        o = sql("SELECT * FROM orders WHERE public_id=?", pid)[0]
        paneer = sql("SELECT price FROM items WHERE id=?", self.ids["Paneer Masala"])[0]["price"]
        expected = 2 * paneer + 24950          # real DB prices, never the client's "price": 1
        self.assertEqual(o["subtotal"], expected)
        self.assertEqual(o["tax"], round(expected * 0.05))
        self.assertEqual(o["total"], o["subtotal"] + o["tax"])
        self.assertIn(b"Paneer Masala", c.get(f"/o/{pid}").data)
        self.assertEqual(c.get(f"/o/{pid}/json").get_json()["status"], "placed")
        self.assertEqual(c.get("/o/not-a-real-id").status_code, 404)

    def test_online_checkout_creates_unassigned_order_and_tracks_it(self):
        c = portal.app.test_client()
        token = csrf(c, "/online")
        self.assertEqual(c.get("/online").status_code, 200)
        body = {
            "items": [{"id": self.ids["Paneer Masala"], "qty": 2}],
            "name": "Asha", "phone": "9876543210", "fulfillment": "pickup",
            "address": "", "payment_method": "counter", "note": "No onion",
        }
        response = c.post("/online/order", json=body, headers={"X-CSRF-Token": token})
        self.assertEqual(response.status_code, 200, response.data)
        pid = response.get_json()["pid"]
        order = sql("SELECT * FROM orders WHERE public_id=?", pid)[0]
        self.assertIsNone(order["table_id"])
        self.assertEqual(order["order_type"], "online")
        self.assertEqual(order["fulfillment"], "pickup")
        self.assertEqual(order["customer_phone"], "9876543210")
        self.assertEqual(order["payment_status"], "unpaid")
        self.assertEqual(order["payment_method"], "counter")
        status = c.get(f"/o/{pid}")
        self.assertEqual(status.status_code, 200)
        self.assertIn(b"Online", status.data)
        self.assertIn(b"Order status history", status.data)
        admin = staff()
        self.assertIn(b"Online", admin.get("/kitchen/feed").data)
        self.assertIn(b"Online", admin.get("/admin/orders").data)

        invalid = dict(body, fulfillment="delivery", address="")
        rejected = c.post("/online/order", json=invalid, headers={"X-CSRF-Token": token})
        self.assertEqual(rejected.status_code, 400)
        self.assertEqual(sql("SELECT COUNT(*) n FROM orders WHERE public_id=?", pid)[0]["n"], 1)

    def test_online_payment_requires_manager_confirmation(self):
        c = portal.app.test_client()
        token = csrf(c, "/online")
        response = c.post("/online/order", json={
            "items": [{"id": self.ids["Paneer Masala"], "qty": 1}],
            "name": "Asha", "phone": "9876543210", "fulfillment": "delivery",
            "address": "12 Market Road", "payment_method": "cod",
        }, headers={"X-CSRF-Token": token})
        self.assertEqual(response.status_code, 200, response.data)
        pid = response.get_json()["pid"]
        oid = sql("SELECT id FROM orders WHERE public_id=?", pid)[0]["id"]
        admin = staff()
        bad = post_form(admin, f"/admin/orders/{oid}/payment", method="bitcoin")
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(sql("SELECT payment_status FROM orders WHERE id=?", oid)[0]["payment_status"], "unpaid")
        paid = post_form(admin, f"/admin/orders/{oid}/payment", method="cash")
        self.assertEqual(paid.status_code, 302)
        self.assertEqual(sql("SELECT payment_status FROM orders WHERE id=?", oid)[0]["payment_status"], "paid")
        self.assertEqual(sql("SELECT COUNT(*) n FROM payment_records WHERE order_id=?", oid)[0]["n"], 1)
        self.assertIn(b"Online", admin.get("/admin/payments").data)

    def test_online_checkout_requires_exactly_ten_ascii_digits(self):
        cases = [
            ("", "Mobile number is required."),
            ("987654321", "Please enter a valid 10-digit mobile number."),
            ("98765432101", "Only 10 numeric digits are allowed."),
            ("98765abcde", "Only 10 numeric digits are allowed."),
            ("98765 43210", "Only 10 numeric digits are allowed."),
            ("+9198765432", "Only 10 numeric digits are allowed."),
            ("٠١٢٣٤٥٦٧٨٩", "Only 10 numeric digits are allowed."),
        ]
        c = portal.app.test_client()
        token = csrf(c, "/online")
        previous_orders = sql("SELECT COUNT(*) n FROM orders WHERE order_type='online'")[0]["n"]
        for phone, message in cases:
            response = c.post("/online/order", json={
                "items": [{"id": self.ids["Paneer Masala"], "qty": 1}],
                "name": "Asha", "phone": phone, "fulfillment": "pickup",
                "address": "", "payment_method": "counter",
            }, headers={"X-CSRF-Token": token})
            self.assertEqual(response.status_code, 400, phone)
            self.assertEqual(response.get_json()["error"], message)
        self.assertEqual(sql("SELECT COUNT(*) n FROM orders WHERE order_type='online'")[0]["n"], previous_orders)

    def test_kitchen_and_waiter_roles_are_separated(self):
        admin = staff()
        post_form(admin, "/admin/staff", action="add", full_name="Kitchen Cook",
                  username="cook1", password="KitchenPass123", role="kitchen")
        post_form(admin, "/admin/staff", action="add", full_name="Floor Waiter",
                  username="waiter1", password="WaiterPass123", role="waiter")
        self.assertEqual(admin.get("/admin/staff").status_code, 200)
        kitchen_login = portal.app.test_client()
        kitchen_response = kitchen_login.post("/login", data={
            "_csrf": csrf(kitchen_login, "/login"), "login_type": "staff",
            "username": "cook1", "password": "KitchenPass123",
        })
        self.assertTrue(kitchen_response.headers["Location"].endswith("/kitchen"))
        waiter_login = portal.app.test_client()
        waiter_response = waiter_login.post("/login", data={
            "_csrf": csrf(waiter_login, "/login"), "login_type": "staff",
            "username": "waiter1", "password": "WaiterPass123",
        })
        self.assertTrue(waiter_response.headers["Location"].endswith("/floor"))
        c, response = self.order([{"id": self.ids["Paneer Masala"], "qty": 1}])
        self.assertEqual(response.status_code, 200)
        oid = sql("SELECT id FROM orders WHERE public_id=?", response.get_json()["pid"])[0]["id"]

        kitchen = staff("cook1", "KitchenPass123")
        self.assertEqual(kitchen.get("/floor").status_code, 403)
        for path in ("/admin", "/admin/menu", "/admin/staff", "/admin/payments"):
            self.assertEqual(kitchen.get(path).status_code, 403, path)
        post_form(kitchen, f"/order/{oid}/status", status="accepted", back="kitchen")
        post_form(kitchen, f"/order/{oid}/status", status="served", back="kitchen")
        self.assertEqual(sql("SELECT status FROM orders WHERE id=?", oid)[0]["status"], "accepted")
        post_form(kitchen, f"/order/{oid}/status", status="preparing", back="kitchen")
        post_form(kitchen, f"/order/{oid}/status", status="ready", back="kitchen")

        waiter = staff("waiter1", "WaiterPass123")
        self.assertEqual(waiter.get("/kitchen").status_code, 403)
        self.assertEqual(waiter.get("/admin/staff").status_code, 403)
        floor = waiter.get("/floor")
        self.assertEqual(floor.status_code, 200)
        self.assertIn(b"Mark served", floor.data)
        post_form(waiter, f"/order/{oid}/status", status="served", back="floor")
        self.assertEqual(sql("SELECT status FROM orders WHERE id=?", oid)[0]["status"], "served")
        statuses = [r["status"] for r in sql(
            "SELECT status FROM order_status_history WHERE order_id=? ORDER BY id", oid)]
        self.assertEqual(statuses, ["placed", "accepted", "preparing", "ready", "served"])

    def test_bad_orders_rejected(self):
        i = self.ids["Paneer Masala"]
        self.assertEqual(self.order([])[1].status_code, 400)
        self.assertEqual(self.order([{"id": i, "qty": 0}])[1].status_code, 400)
        self.assertEqual(self.order([{"id": i, "qty": 99}])[1].status_code, 400)
        self.assertEqual(self.order([{"id": "x", "qty": 1}])[1].status_code, 400)
        self.assertEqual(self.order([{"id": 99999, "qty": 1}])[1].status_code, 409)
        r = self.order([{"id": self.ids["Sold Dish"], "qty": 1}])[1]
        self.assertEqual(r.status_code, 409)
        self.assertIn("Sold Dish", r.get_json()["error"])
        c = portal.app.test_client()           # no CSRF header
        c.get(f"/t/{self.token}")
        self.assertEqual(c.post(f"/t/{self.token}/order", json={"items": []}).status_code, 400)

    def test_kitchen_workflow_and_permissions(self):
        c, r = self.order([{"id": self.ids["Paneer Masala"], "qty": 1}])
        pid = r.get_json()["pid"]
        oid = sql("SELECT id FROM orders WHERE public_id=?", pid)[0]["id"]
        kitchen = staff("staff", "staff123")
        feed = kitchen.get("/kitchen/feed")
        self.assertEqual(feed.status_code, 200)
        self.assertIn(b"Paneer Masala", feed.data)
        self.assertIn(b"less spicy", feed.data)

        # must go in order: cannot jump placed -> served
        post_form(kitchen, f"/order/{oid}/status", status="served", back="kitchen")
        self.assertEqual(sql("SELECT status FROM orders WHERE id=?", oid)[0]["status"], "placed")
        for step in ("preparing", "ready", "served"):
            post_form(kitchen, f"/order/{oid}/status", status=step, back="kitchen")
            self.assertEqual(sql("SELECT status FROM orders WHERE id=?", oid)[0]["status"], step)
        self.assertEqual(c.get(f"/o/{pid}/json").get_json()["label"], "Served")

        # staff cannot reach admin pages
        for url in ("/admin", "/admin/menu", "/admin/tables", "/admin/orders", "/admin/orders.csv"):
            self.assertEqual(kitchen.get(url).status_code, 403, url)

    def test_customer_cancel_only_before_kitchen_starts(self):
        c, r = self.order([{"id": self.ids["Paneer Masala"], "qty": 1}])
        pid = r.get_json()["pid"]
        post_form(c, f"/o/{pid}/cancel")
        self.assertEqual(sql("SELECT status FROM orders WHERE public_id=?", pid)[0]["status"], "cancelled")
        c2, r2 = self.order([{"id": self.ids["Paneer Masala"], "qty": 1}])
        pid2 = r2.get_json()["pid"]
        oid2 = sql("SELECT id FROM orders WHERE public_id=?", pid2)[0]["id"]
        post_form(staff("staff", "staff123"), f"/order/{oid2}/status", status="preparing", back="kitchen")
        post_form(c2, f"/o/{pid2}/cancel")
        self.assertEqual(sql("SELECT status FROM orders WHERE id=?", oid2)[0]["status"], "preparing")

    def test_calls_bill_and_payment(self):
        c = portal.app.test_client()
        tok = csrf(c, f"/t/{self.token}")
        for _ in range(2):  # duplicate presses create only one open call
            self.assertTrue(c.post(f"/t/{self.token}/call", json={"kind": "waiter"},
                                   headers={"X-CSRF-Token": tok}).get_json()["ok"])
        self.assertEqual(c.post(f"/t/{self.token}/call", json={"kind": "dance"},
                                headers={"X-CSRF-Token": tok}).status_code, 400)
        c.post(f"/t/{self.token}/call", json={"kind": "bill"}, headers={"X-CSRF-Token": tok})
        self.assertEqual(len(sql("SELECT * FROM calls WHERE kind='waiter' AND status='open'")), 1)

        self.order([{"id": self.ids["Paneer Masala"], "qty": 1}])
        admin = staff()
        table_id = sql("SELECT id FROM tables")[0]["id"]
        self.assertIn(b"Wants bill", admin.get("/floor/feed").data)
        bill = admin.get(f"/bill/{table_id}")
        self.assertEqual(bill.status_code, 200)
        self.assertIn(b"Paneer Masala", bill.data)
        unpaid = sum(r["total"] for r in sql(
            "SELECT total FROM orders WHERE table_id=? AND payment_status='unpaid' AND status!='cancelled'", table_id))
        self.assertGreater(unpaid, 0)
        paid_before = len(sql("SELECT 1 FROM orders WHERE payment_status='paid'"))
        self.assertEqual(post_form(admin, f"/bill/{table_id}/pay", method="bitcoin").status_code, 400)
        self.assertEqual(len(sql("SELECT 1 FROM orders WHERE payment_status='paid'")), paid_before)
        r = post_form(admin, f"/bill/{table_id}/pay", method="upi")
        self.assertEqual(r.status_code, 302)
        self.assertEqual(sql("SELECT COUNT(*) n FROM orders WHERE payment_status='unpaid' AND status!='cancelled'")[0]["n"], 0)
        self.assertEqual(sql("SELECT COUNT(*) n FROM calls WHERE kind='bill' AND status='open'")[0]["n"], 0)

    def test_admin_tools(self):
        admin = staff()
        for url in ("/admin", "/admin/menu", "/admin/tables", "/admin/tables/print", "/admin/orders", "/floor", "/kitchen"):
            self.assertEqual(admin.get(url).status_code, 200, url)
        qr = admin.get("/admin/tables/1/qr.png")
        self.assertEqual(qr.status_code, 200)
        self.assertTrue(qr.data.startswith(b"\x89PNG"))
        csv_resp = admin.get("/admin/orders.csv")
        self.assertEqual(csv_resp.mimetype, "text/csv")
        # image upload + edit + toggle
        iid = self.ids["Paneer Masala"]
        cat = sql("SELECT category_id FROM items WHERE id=?", iid)[0]["category_id"]
        admin.get("/admin/menu")
        r = admin.post(f"/admin/item/{iid}/edit", data={
            "_csrf": self._tok(admin), "category_id": str(cat), "name": "Paneer Masala",
            "price": "210", "veg": "1", "available": "1", "photo": (png(), "p.png")},
            content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        row = sql("SELECT price, image FROM items WHERE id=?", iid)[0]
        self.assertEqual(row["price"], 21000)
        self.assertTrue(row["image"].endswith(".jpg"))
        bad = admin.post(f"/admin/item/{iid}/edit", data={
            "_csrf": self._tok(admin), "category_id": str(cat), "name": "X", "price": "abc"},
            content_type="multipart/form-data")
        self.assertEqual(bad.status_code, 400)
        post_form(admin, f"/admin/item/{iid}/toggle")
        self.assertEqual(sql("SELECT available FROM items WHERE id=?", iid)[0]["available"], 0)
        post_form(admin, f"/admin/item/{iid}/toggle")

    def _tok(self, client):
        with client.session_transaction() as s:
            return s["_csrf"]

    def test_login_security(self):
        c = portal.app.test_client()
        page = c.get("/login")
        self.assertIn(b"Customer", page.data)
        self.assertIn(b"Staff", page.data)
        self.assertIn(b"Admin", page.data)
        tok = csrf(c, "/login")
        bad = c.post("/login", data={"_csrf": tok, "username": "admin", "password": "wrong",
                                     "login_type": "admin"})
        self.assertEqual(bad.status_code, 401)
        r = c.post("/login?next=//evil.com", data={"_csrf": tok, "username": "admin",
                                                   "password": "admin123", "login_type": "admin"})
        self.assertNotIn("evil.com", r.headers["Location"])
        self.assertTrue(r.headers["Location"].endswith("/admin"))
        mismatch = c.post("/login", data={"_csrf": csrf(c, "/login"), "username": "admin",
                                          "password": "admin123", "login_type": "customer"})
        self.assertEqual(mismatch.status_code, 401)
        self.assertEqual(portal.app.test_client().post("/login", data={"username": "admin"}).status_code, 400)

    def test_customer_registration_order_history_and_role_boundaries(self):
        c = portal.app.test_client()
        token = csrf(c, "/register")
        response = c.post("/register", data={
            "_csrf": token, "full_name": "Asha Customer", "username": "asha_customer",
            "phone": "9876543210", "password": "CustomerPass123",
            "confirm_password": "CustomerPass123", "role": "admin",
        })
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.headers["Location"].endswith("/customer"))
        user = sql("SELECT * FROM users WHERE username='asha_customer'")[0]
        self.assertEqual(user["role"], "customer")
        self.assertEqual(user["phone"], "9876543210")
        self.assertEqual(c.get("/customer").status_code, 200)
        self.assertEqual(c.get("/admin").status_code, 403)
        self.assertEqual(c.get("/kitchen").status_code, 403)

        with c.session_transaction() as session:
            csrf_token = session["_csrf"]
        placed = c.post("/online/order", json={
            "items": [{"id": self.ids["Paneer Masala"], "qty": 1}],
            "name": "Asha Customer", "phone": "9876543210",
            "fulfillment": "pickup", "address": "", "payment_method": "counter",
        }, headers={"X-CSRF-Token": csrf_token})
        self.assertEqual(placed.status_code, 200, placed.data)
        order = sql("SELECT customer_id FROM orders WHERE public_id=?",
                    placed.get_json()["pid"])[0]
        self.assertEqual(order["customer_id"], user["id"])
        self.assertIn(b"Track order", c.get("/customer").data)

        other = portal.app.test_client()
        other.post("/register", data={
            "_csrf": csrf(other, "/register"), "full_name": "Other Customer",
            "username": "other_customer", "phone": "9876543211",
            "password": "OtherCustomer123", "confirm_password": "OtherCustomer123",
        })
        self.assertNotIn(b"Track order", other.get("/customer").data)

        duplicate_client = portal.app.test_client()
        duplicate = duplicate_client.post("/register", data={
            "_csrf": csrf(duplicate_client, "/register"),
            "full_name": "Duplicate", "username": "asha_customer",
            "phone": "9876543210", "password": "CustomerPass123",
            "confirm_password": "CustomerPass123",
        })
        self.assertEqual(duplicate.status_code, 400)

        login = portal.app.test_client()
        login_token = csrf(login, "/login")
        customer_login = login.post("/login", data={
            "_csrf": login_token, "login_type": "customer",
            "username": "asha_customer", "password": "CustomerPass123",
        })
        self.assertEqual(customer_login.status_code, 302)
        self.assertTrue(customer_login.headers["Location"].endswith("/customer"))

    def test_registration_requires_exactly_ten_ascii_digits(self):
        cases = [
            ("", "Mobile number is required."),
            ("987654321", "Please enter a valid 10-digit mobile number."),
            ("98765432101", "Only 10 numeric digits are allowed."),
            ("98765abcde", "Only 10 numeric digits are allowed."),
            ("98765 43210", "Only 10 numeric digits are allowed."),
        ]
        for index, (phone, message) in enumerate(cases):
            c = portal.app.test_client()
            page = c.get("/register")
            self.assertIn(b'maxlength="10"', page.data)
            response = c.post("/register", data={
                "_csrf": csrf(c, "/register"), "full_name": "Asha Customer",
                "username": "mobile_test_" + str(index), "phone": phone,
                "password": "CustomerPass123", "confirm_password": "CustomerPass123",
            })
            self.assertEqual(response.status_code, 400, phone)
            self.assertIn(message.encode(), response.data)

    def test_existing_database_migrates_without_losing_orders(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "legacy.db")
            db = sqlite3.connect(path)
            db.executescript("""
                CREATE TABLE users (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
                  password_hash TEXT NOT NULL, full_name TEXT NOT NULL,
                  role TEXT NOT NULL CHECK (role IN ('admin','staff')));
                CREATE TABLE tables (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
                  token TEXT UNIQUE NOT NULL, active INTEGER NOT NULL DEFAULT 1);
                CREATE TABLE orders (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, public_id TEXT UNIQUE NOT NULL,
                  number INTEGER NOT NULL, table_id INTEGER NOT NULL REFERENCES tables(id),
                  customer_name TEXT, note TEXT, status TEXT NOT NULL DEFAULT 'placed',
                  payment_status TEXT NOT NULL DEFAULT 'unpaid', payment_method TEXT,
                  subtotal INTEGER NOT NULL, tax INTEGER NOT NULL, total INTEGER NOT NULL,
                  created_at TEXT NOT NULL, updated_at TEXT NOT NULL, paid_at TEXT);
                CREATE TABLE order_items (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, order_id INTEGER NOT NULL REFERENCES orders(id),
                  item_id INTEGER, name TEXT NOT NULL, price INTEGER NOT NULL,
                  qty INTEGER NOT NULL, veg INTEGER NOT NULL DEFAULT 1);
                CREATE TABLE calls (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, table_id INTEGER NOT NULL REFERENCES tables(id),
                  kind TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'open', created_at TEXT NOT NULL);
                INSERT INTO users VALUES (1,'legacy','hash','Legacy Manager','admin');
                INSERT INTO tables VALUES (1,'Table 1','old-token',1);
                INSERT INTO orders VALUES (1,'old-public-id',1,1,'Asha','', 'placed','unpaid',NULL,
                  5000,250,5250,'2026-12-19 10:00:00','2026-12-19 10:00:00',NULL);
                INSERT INTO order_items VALUES (1,1,NULL,'Tea',5000,1,1);
            """)
            db.commit()
            db.close()
            previous_path = portal.DB_PATH
            try:
                portal.DB_PATH = path
                portal.init_db()
            finally:
                portal.DB_PATH = previous_path

            migrated = sqlite3.connect(path)
            migrated.row_factory = sqlite3.Row
            order = migrated.execute(
                "SELECT * FROM orders WHERE public_id='old-public-id'").fetchone()
            self.assertEqual(order["order_type"], "dine_in")
            self.assertEqual(order["table_id"], 1)
            self.assertEqual(order["total"], 5250)
            self.assertIsNone(order["customer_id"])
            self.assertEqual(migrated.execute("SELECT COUNT(*) FROM order_items").fetchone()[0], 1)
            self.assertEqual(migrated.execute("SELECT role FROM users WHERE id=1").fetchone()[0], "admin")
            self.assertIn("customer", migrated.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()[0])
            self.assertEqual(migrated.execute("SELECT COUNT(*) FROM order_status_history").fetchone()[0], 1)
            self.assertEqual(migrated.execute("PRAGMA foreign_key_check").fetchall(), [])
            migrated.close()

    def test_migration_preserves_online_order_details(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "online-legacy.db")
            db = sqlite3.connect(path)
            db.executescript("""
                CREATE TABLE users (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, username TEXT UNIQUE NOT NULL,
                  password_hash TEXT NOT NULL, full_name TEXT NOT NULL,
                  role TEXT NOT NULL CHECK (role IN ('admin','staff','kitchen','waiter')),
                  active INTEGER NOT NULL DEFAULT 1);
                CREATE TABLE tables (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
                  token TEXT UNIQUE NOT NULL, active INTEGER NOT NULL DEFAULT 1);
                CREATE TABLE orders (
                  id INTEGER PRIMARY KEY AUTOINCREMENT, public_id TEXT UNIQUE NOT NULL,
                  number INTEGER NOT NULL, table_id INTEGER REFERENCES tables(id),
                  order_type TEXT NOT NULL DEFAULT 'dine_in',
                  fulfillment TEXT NOT NULL DEFAULT 'table',
                  customer_name TEXT, customer_phone TEXT, delivery_address TEXT, note TEXT,
                  status TEXT NOT NULL DEFAULT 'placed', payment_status TEXT NOT NULL DEFAULT 'unpaid',
                  payment_method TEXT, subtotal INTEGER NOT NULL, tax INTEGER NOT NULL,
                  total INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL, paid_at TEXT);
                INSERT INTO users VALUES (1,'legacy','hash','Legacy Manager','admin',1);
                INSERT INTO orders VALUES (1,'online-order',1,NULL,'online','delivery','Asha',
                  '9876543210','12 Market Road','Ring bell','placed','unpaid','cod',
                  5000,250,5250,'2026-12-19 10:00:00','2026-12-19 10:00:00',NULL);
            """)
            db.commit()
            db.close()
            previous_path = portal.DB_PATH
            try:
                portal.DB_PATH = path
                portal.init_db()
            finally:
                portal.DB_PATH = previous_path

            migrated = sqlite3.connect(path)
            migrated.row_factory = sqlite3.Row
            order = migrated.execute(
                "SELECT * FROM orders WHERE public_id='online-order'").fetchone()
            self.assertEqual(order["order_type"], "online")
            self.assertEqual(order["fulfillment"], "delivery")
            self.assertEqual(order["customer_phone"], "9876543210")
            self.assertEqual(order["delivery_address"], "12 Market Road")
            self.assertEqual(order["payment_method"], "cod")
            self.assertIsNone(order["customer_id"])
            self.assertEqual(migrated.execute("PRAGMA foreign_key_check").fetchall(), [])
            migrated.close()


if __name__ == "__main__":
    unittest.main()
