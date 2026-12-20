"""End-to-end tests:  python -m unittest discover -s tests -v"""
import io
import os
from urllib.parse import unquote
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


_customer_counter = [0]


def customer(prefix="cust"):
    """A client signed in as a freshly registered customer (online orders need a customer login)."""
    _customer_counter[0] += 1
    n = _customer_counter[0]
    c = portal.app.test_client()
    r = c.post("/register", data={
        "_csrf": csrf(c, "/register"), "full_name": f"Test Customer {n}", "username": f"{prefix}_{n}",
        "phone": "9876543210", "password": "CustomerPass123", "confirm_password": "CustomerPass123"})
    assert r.status_code == 302, r.data[:200]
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
        self.assertIn(b"Order Online", welcome.data)
        self.assertIn(b"mw-online-btn", welcome.data)
        self.assertNotIn(b"mw-auth-order", welcome.data)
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
        self.assertNotIn(b"menu-curry.jpg", online.data)        # no stock/fallback food photos any more
        self.assertNotIn(b"/static/images/menu-", online.data.replace(b"menu-hero.jpg", b""))
        self.assertEqual(c.get("/kitchen").status_code, 302)       # login required
        self.assertEqual(c.get("/admin").status_code, 302)

    def test_welcome_header_shows_auth_actions_for_signed_in_roles(self):
        admin = staff()
        welcome = admin.get("/").data
        self.assertIn(b'href="/login">Login</a>', welcome)
        self.assertIn(b'href="/register">Register</a>', welcome)
        self.assertNotIn(b"Dashboard", welcome)
        self.assertNotIn(b"Work area", welcome)

    def test_auth_pages_hide_navigation_for_signed_in_users(self):
        admin = staff()
        for path in ("/login", "/register"):
            with self.subTest(path=path):
                page = admin.get(path).data
                self.assertNotIn(b'class="topbar"', page)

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
        c = customer()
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
        c = customer()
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

    def test_delivery_boy_assignment_fulfillment_tracking_and_cod(self):
        admin = staff()
        post_form(admin, "/admin/staff", action="add", full_name="Delivery One",
                  username="delivery_one", phone="9876543212",
                  password="DeliveryPass123", role="waiter")
        post_form(admin, "/admin/staff", action="add", full_name="Delivery Two",
                  username="delivery_two", phone="9876543213",
                  password="DeliveryPass123", role="delivery")
        boys = {row["username"]: row["id"] for row in sql(
            "SELECT id,username FROM users")}
        post_form(admin, "/admin/staff", action="role", id=str(boys["delivery_one"]),
                  phone="9876543212", role="delivery")
        boys = {row["username"]: row["id"] for row in sql(
            "SELECT id,username FROM users WHERE role='delivery'")}
        self.assertIn("delivery_one", boys)
        self.assertIn("delivery_two", boys)

        one = portal.app.test_client()
        login = one.post("/login", data={
            "_csrf": csrf(one, "/login"), "login_type": "staff",
            "username": "delivery_one", "password": "DeliveryPass123",
        })
        self.assertTrue(login.headers["Location"].endswith("/delivery"))
        for path in ("/admin", "/admin/orders", "/kitchen", "/floor"):
            self.assertEqual(one.get(path).status_code, 403, path)

        customer_client = customer("delivery_customer")
        token = csrf(customer_client, "/online")
        created = customer_client.post("/online/order", json={
            "items": [{"id": self.ids["Paneer Masala"], "qty": 1}],
            "name": "Delivery Customer", "phone": "9876543214",
            "fulfillment": "delivery", "address": "12 Market Road, Nagpur",
            "payment_method": "cod", "note": "Ring the bell",
        }, headers={"X-CSRF-Token": token})
        self.assertEqual(created.status_code, 200, created.data)
        pid = created.get_json()["pid"]
        oid = sql("SELECT id FROM orders WHERE public_id=?", pid)[0]["id"]

        kitchen = staff("staff", "staff123")
        for status in ("accepted", "preparing", "ready"):
            post_form(kitchen, f"/order/{oid}/status", status=status, back="kitchen")
        self.assertEqual(sql("SELECT status FROM orders WHERE id=?", oid)[0]["status"], "ready")
        self.assertIn(b"Ready for delivery", kitchen.get("/floor").data)
        self.assertIn(b"Ready for delivery", admin.get("/admin/orders").data)

        post_form(kitchen, f"/order/{oid}/assign-delivery",
                  delivery_boy_id=str(boys["delivery_one"]), back="floor")
        self.assertEqual(sql("SELECT delivery_boy_id FROM orders WHERE id=?", oid)[0]["delivery_boy_id"],
                         boys["delivery_one"])
        post_form(admin, f"/order/{oid}/assign-delivery",
                  delivery_boy_id=str(boys["delivery_two"]), back="admin_orders")
        order = sql("SELECT delivery_boy_id,assigned_at FROM orders WHERE id=?", oid)[0]
        self.assertEqual(order["delivery_boy_id"], boys["delivery_two"])
        self.assertTrue(order["assigned_at"])

        # A delivery account cannot view or mutate another courier's assigned order.
        self.assertNotIn(b"Delivery Customer", one.get("/delivery").data)
        self.assertEqual(one.get(f"/o/{pid}").status_code, 404)
        self.assertEqual(one.get(f"/o/{pid}/json").status_code, 404)
        self.assertEqual(post_form(one, f"/delivery/order/{oid}/status",
                                   status="out_for_delivery").status_code, 404)

        two = portal.app.test_client()
        login = two.post("/login", data={
            "_csrf": csrf(two, "/login"), "login_type": "staff",
            "username": "delivery_two", "password": "DeliveryPass123",
        })
        self.assertTrue(login.headers["Location"].endswith("/delivery"))
        delivery_page = two.get("/delivery")
        self.assertEqual(delivery_page.status_code, 200)
        self.assertIn(b"12 Market Road", delivery_page.data)
        self.assertIn(b"Ring the bell", delivery_page.data)
        self.assertIn(b"collect", delivery_page.data)
        self.assertIn(b"Picked up / Out for delivery", delivery_page.data)
        self.assertEqual(post_form(two, f"/delivery/order/{oid}/status", status="delivered").status_code, 302)
        self.assertEqual(sql("SELECT status FROM orders WHERE id=?", oid)[0]["status"], "ready")

        post_form(two, f"/delivery/order/{oid}/status", status="out_for_delivery")
        picked_up = sql("SELECT status,picked_up_at FROM orders WHERE id=?", oid)[0]
        self.assertEqual(picked_up["status"], "out_for_delivery")
        self.assertTrue(picked_up["picked_up_at"])
        tracking = customer_client.get(f"/o/{pid}")
        self.assertIn(b"Out for delivery", tracking.data)
        self.assertIn(b"Delivery Two", tracking.data)
        self.assertIn(b"9876543213", tracking.data)
        tracking_json = customer_client.get(f"/o/{pid}/json").get_json()
        self.assertEqual(tracking_json["delivery_boy_name"], "Delivery Two")
        self.assertEqual(tracking_json["delivery_boy_phone"], "9876543213")

        post_form(two, f"/delivery/order/{oid}/status", status="delivered")
        paid = sql("SELECT status,payment_status,payment_method,paid_at,delivered_at FROM orders WHERE id=?",
                   oid)[0]
        self.assertEqual((paid["status"], paid["payment_status"], paid["payment_method"]),
                         ("delivered", "paid", "cash"))
        self.assertTrue(paid["paid_at"])
        self.assertTrue(paid["delivered_at"])
        records = sql("SELECT method,amount FROM payment_records WHERE order_id=?", oid)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0]["method"], "cash")
        self.assertEqual(records[0]["amount"], sql("SELECT total FROM orders WHERE id=?", oid)[0]["total"])
        self.assertEqual(post_form(two, f"/delivery/order/{oid}/status", status="delivered").status_code, 302)
        self.assertEqual(sql("SELECT COUNT(*) n FROM payment_records WHERE order_id=?", oid)[0]["n"], 1)
        self.assertIn(b"Delivered today", two.get("/delivery").data)
        self.assertIn(b"COD collected by delivery boy", admin.get("/admin/payments").data)
        self.assertIn(b"Assigned at", admin.get("/admin/orders.csv").data)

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
        c = customer()
        with c.session_transaction() as sess:
            sql("UPDATE users SET phone=NULL WHERE id=?", sess["uid"])    # no saved number to fall back on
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
        self.assertIn(b'id="refreshFeed"', kitchen.get("/kitchen").data)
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
        self.assertIn(b'id="refreshFeed"', admin.get("/floor").data)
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

    # ---------------------------------------------------------------- 19 welcome QR
    def test_welcome_page_shows_real_scannable_qr(self):
        c = portal.app.test_client()
        page = c.get("/").data.decode()
        self.assertIn('src="/welcome-qr.png"', page)
        self.assertNotIn("mw-qr-art\" viewBox", page)               # old decorative SVG is gone
        qr = c.get("/welcome-qr.png")
        self.assertEqual(qr.status_code, 200)
        self.assertTrue(qr.data.startswith(b"\x89PNG"))
        # table specific
        tpage = c.get(f"/?t={self.token}").data.decode()
        self.assertIn(f"/welcome-qr.png?t={self.token}", tpage)
        self.assertEqual(c.get(f"/welcome-qr.png?t={self.token}").status_code, 200)
        self.assertEqual(c.get("/welcome-qr.png?t=not-a-table").status_code, 404)
        self.assertNotIn("welcome-qr.png?t=", c.get("/?t=not-a-table").data.decode())
        # admin table QR codes still work
        self.assertEqual(staff().get("/admin/tables/1/qr.png").status_code, 200)

    def test_welcome_qr_decodes_to_the_ordering_urls(self):
        try:
            import cv2
            import numpy as np
        except ImportError:
            self.skipTest("opencv not installed")
        c = portal.app.test_client()

        def decode(data):
            img = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_GRAYSCALE)
            text, _, _ = cv2.QRCodeDetector().detectAndDecode(img)
            return text
        self.assertEqual(decode(c.get("/welcome-qr.png").data), "http://localhost/online")
        self.assertEqual(decode(c.get(f"/welcome-qr.png?t={self.token}").data),
                         f"http://localhost/t/{self.token}")

    # ---------------------------------------------------------------- 20 scan me
    def test_scan_me_form_markup(self):
        page = portal.app.test_client().get("/").data.decode()
        self.assertIn("Add or Paste Table QR Link", page)
        self.assertIn('class="required-mark"', page)
        self.assertIn('id="qrLinkInput"', page)
        self.assertRegex(page, r'id="qrLinkInput"[^>]*\brequired\b')
        self.assertIn('id="qrLinkError"', page)

    def test_scan_link_validation(self):
        c = portal.app.test_client()
        tok = csrf(c, "/")

        def check(link):
            return c.post("/scan/validate", json={"link": link}, headers={"X-CSRF-Token": tok})
        r = check("")
        self.assertEqual((r.status_code, r.get_json()["error"]), (400, "Table QR link is required."))
        self.assertEqual(check("   ").get_json()["error"], "Table QR link is required.")
        for bad in ("hello world", "not a url", "javascript:alert(1)", "ftp://localhost/t/" + self.token):
            self.assertEqual(check(bad).status_code, 400, bad)
        self.assertIn("not a valid table QR", check("http://localhost/menu").get_json()["error"])
        self.assertIn("not a valid table QR", check("http://evil.example/t/" + self.token).get_json()["error"])
        self.assertIn("no longer active", check("http://localhost/t/AAAAAAAAAAAAAAAAAAAA").get_json()["error"])
        ok = check(f"http://localhost/t/{self.token}")
        self.assertEqual((ok.status_code, ok.get_json()["url"]), (200, f"/t/{self.token}"))
        self.assertEqual(check(f"  /t/{self.token}/ ").get_json()["url"], f"/t/{self.token}")
        # CSRF still required
        self.assertEqual(c.post("/scan/validate", json={"link": ""}).status_code, 400)

    # ---------------------------------------------------------------- 21 back to home
    def test_cancelled_order_shows_back_to_home(self):
        c, r = self.order([{"id": self.ids["Paneer Masala"], "qty": 1}])
        pid = r.get_json()["pid"]
        self.assertNotIn(b"Back to menu", c.get(f"/o/{pid}").data)          # only after cancelling
        resp = post_form(c, f"/o/{pid}/cancel")
        self.assertEqual(resp.status_code, 302)
        page = c.get(f"/o/{pid}").data.decode()
        self.assertIn("Back to menu", page)
        self.assertIn(f'id="backToHome" href="/t/{self.token}"', page)
        admin = staff()
        admin_page = admin.get(f"/o/{pid}").data
        self.assertNotIn(b'class="topbar"', admin_page)

    def test_order_status_has_themed_cancel_dialog(self):
        c, r = self.order([{"id": self.ids["Paneer Masala"], "qty": 1}])
        page = c.get(f"/o/{r.get_json()['pid']}").data.decode()
        self.assertIn('id="cancelOrderDialog"', page)
        self.assertIn('id="keepOrder"', page)
        self.assertIn('id="confirmCancelOrder"', page)
        self.assertIn('id="refreshStatus"', page)
        self.assertNotIn("updates by itself", page)
        self.assertNotIn("onsubmit=\"return confirm(", page)

    # ---------------------------------------------------------------- 22 authentication
    ONLINE = {"name": "Asha", "phone": "9876543210", "fulfillment": "pickup",
              "address": "", "payment_method": "counter"}

    def online_body(self, qty=1):
        return dict(self.ONLINE, items=[{"id": self.ids["Paneer Masala"], "qty": qty}])

    def test_menu_and_cart_work_without_login(self):
        c = portal.app.test_client()
        page = c.get("/online").data.decode()
        self.assertIn("Paneer Masala", page)
        self.assertIn("Add to Cart", page)
        self.assertIn('data-require-login="1"', page)
        self.assertIn('data-authed="0"', page)
        self.assertIn("/login?next=/online?checkout", unquote(page))          # where login returns to
        signed = customer().get("/online").data.decode()
        self.assertIn('data-authed="1"', signed)

    def test_anonymous_online_order_is_rejected_on_the_server(self):
        before = sql("SELECT COUNT(*) n FROM orders")[0]["n"]
        c = portal.app.test_client()
        tok = csrf(c, "/online")
        r = c.post("/online/order", json=self.online_body(), headers={"X-CSRF-Token": tok})
        self.assertEqual(r.status_code, 401)
        body = r.get_json()
        self.assertTrue(body["login_required"])
        self.assertEqual(body["error"], "Please login to your account before placing an order.")
        self.assertEqual(unquote(body["login_url"]), "/login?next=/online?checkout=1")
        self.assertEqual(sql("SELECT COUNT(*) n FROM orders")[0]["n"], before)
        # message is shown on the login page that the customer is sent to
        self.assertIn(b"Please login to your account before placing an order.", c.get(body["login_url"]).data)
        # no token at all -> still rejected (CSRF) and nothing is created
        self.assertEqual(portal.app.test_client().post("/online/order", json=self.online_body()).status_code, 400)
        self.assertEqual(sql("SELECT COUNT(*) n FROM orders")[0]["n"], before)

    def test_staff_and_admin_sessions_cannot_place_customer_orders(self):
        before = sql("SELECT COUNT(*) n FROM orders")[0]["n"]
        for who in (staff("admin", "admin123"), staff("staff", "staff123")):
            tok = csrf(who, "/online")
            r = who.post("/online/order", json=self.online_body(), headers={"X-CSRF-Token": tok})
            self.assertEqual(r.status_code, 401)
            self.assertTrue(r.get_json()["login_required"])
            self.assertIn('data-authed="0"', who.get("/online").data.decode())
        self.assertEqual(sql("SELECT COUNT(*) n FROM orders")[0]["n"], before)

    def test_signed_in_customer_can_place_order_and_double_submit_is_ignored(self):
        c = customer()
        tok = csrf(c, "/online")
        first = c.post("/online/order", json=self.online_body(2), headers={"X-CSRF-Token": tok})
        self.assertEqual(first.status_code, 200, first.data)
        again = c.post("/online/order", json=self.online_body(2), headers={"X-CSRF-Token": tok})
        self.assertEqual(again.status_code, 200)
        self.assertEqual(again.get_json()["pid"], first.get_json()["pid"])
        self.assertTrue(again.get_json()["duplicate"])
        mine = sql("SELECT COUNT(*) n FROM orders WHERE customer_id="
                   "(SELECT customer_id FROM orders WHERE public_id=?)", first.get_json()["pid"])[0]["n"]
        self.assertEqual(mine, 1)
        other = c.post("/online/order", json=self.online_body(3), headers={"X-CSRF-Token": tok})
        self.assertNotEqual(other.get_json()["pid"], first.get_json()["pid"])   # different basket = new order

    def test_expired_or_disabled_customer_session_is_rejected(self):
        c = customer()
        tok = csrf(c, "/online")
        with c.session_transaction() as s:
            uid = s["uid"]
        sql("UPDATE users SET active=0 WHERE id=?", uid)
        r = c.post("/online/order", json=self.online_body(), headers={"X-CSRF-Token": tok})
        self.assertEqual(r.status_code, 401)
        sql("UPDATE users SET active=1 WHERE id=?", uid)
        c2 = portal.app.test_client()
        tok2 = csrf(c2, "/online")
        self.assertEqual(c2.post("/online/order", json=self.online_body(),
                                 headers={"X-CSRF-Token": tok2}).status_code, 401)

    def test_table_orders_stay_open_unless_login_is_switched_on(self):
        self.assertEqual(self.order([{"id": self.ids["Paneer Masala"], "qty": 1}])[1].status_code, 200)
        portal.REQUIRE_LOGIN_TABLE_ORDERS = True
        try:
            c, r = self.order([{"id": self.ids["Paneer Masala"], "qty": 1}])
            self.assertEqual(r.status_code, 401)
            self.assertIn(f"/t/{self.token}", r.get_json()["login_url"].replace("%2F", "/"))
        finally:
            portal.REQUIRE_LOGIN_TABLE_ORDERS = False

    def test_login_returns_customer_to_checkout_and_blocks_open_redirects(self):
        user = customer("ret")
        with user.session_transaction() as s:
            uid = s["uid"]
        username = sql("SELECT username FROM users WHERE id=?", uid)[0]["username"]

        def login(nxt):
            c = portal.app.test_client()
            return c.post("/login", data={"_csrf": csrf(c, "/login"), "login_type": "customer",
                                          "username": username, "password": "CustomerPass123", "next": nxt})
        self.assertTrue(login("/online?checkout=1").headers["Location"].endswith("/online?checkout=1"))
        self.assertTrue(login(f"/t/{self.token}?checkout=1").headers["Location"].endswith(f"/t/{self.token}?checkout=1"))
        for evil in ("//evil.example", "https://evil.example/x", "/admin", "/online?x=1", "\\\\evil"):
            self.assertTrue(login(evil).headers["Location"].endswith("/customer"), evil)
        # staff login ignores next
        c = portal.app.test_client()
        r = c.post("/login", data={"_csrf": csrf(c, "/login"), "login_type": "admin", "username": "admin",
                                   "password": "admin123", "next": "/online?checkout=1"})
        self.assertTrue(r.headers["Location"].endswith("/admin"))
        # the next value is carried through the login + register pages
        page = portal.app.test_client().get("/login?next=%2Fonline%3Fcheckout%3D1").data.decode()
        self.assertIn('name="next" value="/online?checkout=1"', page)
        reg = portal.app.test_client().get("/register?next=%2Fonline%3Fcheckout%3D1").data.decode()
        self.assertIn('name="next" value="/online?checkout=1"', reg)

    def test_register_from_checkout_continues_to_checkout(self):
        c = portal.app.test_client()
        r = c.post("/register", data={
            "_csrf": csrf(c, "/register"), "full_name": "New Person", "username": "new_person_x",
            "phone": "9876543210", "password": "CustomerPass123", "confirm_password": "CustomerPass123",
            "next": "/online?checkout=1"})
        self.assertTrue(r.headers["Location"].endswith("/online?checkout=1"))

    # ---------------------------------------------------------------- 24 dynamic menu / images
    def upload(self, name, color):
        b = io.BytesIO()
        Image.new("RGB", (300, 200), color).save(b, "PNG")
        b.seek(0)
        return (b, name)

    def test_exact_uploaded_item_image_is_displayed_everywhere(self):
        admin = staff()
        cat = sql("SELECT id FROM categories")[0]["id"]
        admin.get("/admin/menu")
        r = admin.post("/admin/item/new", data={
            "_csrf": self._tok(admin), "category_id": str(cat), "name": "Idli", "price": "40", "veg": "1",
            "available": "1", "photo": self.upload("idli.png", (250, 250, 240))}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        row = sql("SELECT id,image FROM items WHERE name='Idli'")[0]
        self.assertTrue(row["image"])
        self.assertTrue(os.path.exists(os.path.join(portal.UPLOAD_DIR, row["image"])))
        src = f"/uploads/{row['image']}"
        for url in ("/online", f"/t/{self.token}", "/admin/menu", f"/admin/item/{row['id']}/edit"):
            self.assertIn(src, admin.get(url).data.decode(), url)
        self.assertEqual(admin.get(src).status_code, 200)
        # a second item with no photo never borrows another picture
        admin.get("/admin/menu")
        admin.post("/admin/item/new", data={"_csrf": self._tok(admin), "category_id": str(cat), "name": "Plain Rice",
                                            "price": "30", "veg": "1", "available": "1"}, content_type="multipart/form-data")
        page = portal.app.test_client().get("/online").data.decode()
        block = page[page.index('data-name="Plain Rice"'):]
        block = block[:block.index("</article>")]
        self.assertNotIn("<img", block)
        self.assertIn("photo-placeholder", block)
        self.assertIn('data-image=""', block)
        self.assertIn(f'data-image="{src}"', page)            # cart thumbnail source = the saved image
        # replacing the photo changes only that item, and removes only its own old file
        other_before = sql("SELECT image FROM items WHERE name='Paneer Masala'")[0]["image"]
        admin.get("/admin/menu")
        admin.post(f"/admin/item/{row['id']}/edit", data={
            "_csrf": self._tok(admin), "category_id": str(cat), "name": "Idli", "price": "40", "veg": "1",
            "available": "1", "photo": self.upload("new.png", (10, 200, 10))}, content_type="multipart/form-data")
        new = sql("SELECT image FROM items WHERE id=?", row["id"])[0]["image"]
        self.assertNotEqual(new, row["image"])
        self.assertFalse(os.path.exists(os.path.join(portal.UPLOAD_DIR, row["image"])))
        self.assertTrue(os.path.exists(os.path.join(portal.UPLOAD_DIR, new)))
        self.assertEqual(sql("SELECT image FROM items WHERE name='Paneer Masala'")[0]["image"], other_before)
        # deleting the item does not touch images belonging to other items
        post_form(admin, f"/admin/item/{row['id']}/delete")
        self.assertFalse(os.path.exists(os.path.join(portal.UPLOAD_DIR, new)))
        if other_before:
            self.assertTrue(os.path.exists(os.path.join(portal.UPLOAD_DIR, other_before)))

    def test_invalid_image_files_are_rejected(self):
        admin = staff()
        cat = sql("SELECT id FROM categories")[0]["id"]
        admin.get("/admin/menu")
        before = sql("SELECT COUNT(*) n FROM items")[0]["n"]
        for payload, name in ((io.BytesIO(b"<?php echo 1;"), "x.jpg"), (io.BytesIO(b"GIF"), "y.gif")):
            r = admin.post("/admin/item/new", data={
                "_csrf": self._tok(admin), "category_id": str(cat), "name": "Bad", "price": "10",
                "photo": (payload, name)}, content_type="multipart/form-data")
            self.assertEqual(r.status_code, 400)
        bmp = io.BytesIO()
        Image.new("RGB", (20, 20)).save(bmp, "BMP")
        bmp.seek(0)
        r = admin.post("/admin/item/new", data={
            "_csrf": self._tok(admin), "category_id": str(cat), "name": "Bad", "price": "10",
            "photo": (bmp, "z.bmp")}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(sql("SELECT COUNT(*) n FROM items")[0]["n"], before)

    def test_category_image_description_and_visibility(self):
        admin = staff()
        admin.get("/admin/menu")
        r = admin.post("/admin/category", data={
            "_csrf": self._tok(admin), "action": "add", "name": "South Indian", "emoji": "🍚",
            "description": "Fresh and steamed", "active": "1",
            "photo": self.upload("c.png", (180, 90, 30))}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 302)
        cat = sql("SELECT * FROM categories WHERE name='South Indian'")[0]
        self.assertTrue(cat["image"])
        post_form(admin, "/admin/item/new", category_id=str(cat["id"]), name="Dosa", price="60", veg="1", available="1")
        page = portal.app.test_client().get("/online").data.decode()
        self.assertIn(f"/uploads/{cat['image']}", page)
        self.assertIn("Fresh and steamed", page)
        self.assertIn(f"/uploads/{cat['image']}", admin.get("/admin/menu").data.decode())
        # hide the category: gone from the customer menu and cannot be ordered
        post_form(admin, "/admin/category", action="rename", id=str(cat["id"]), name="South Indian",
                  emoji="🍚", description="Fresh and steamed", active="0")
        self.assertNotIn(b"Dosa", portal.app.test_client().get("/online").data)
        dosa = sql("SELECT id FROM items WHERE name='Dosa'")[0]["id"]
        c, resp = self.order([{"id": dosa, "qty": 1}])
        self.assertEqual(resp.status_code, 409)
        # rename without an 'active' field keeps the status; removing the image deletes only its file
        post_form(admin, "/admin/category", action="rename", id=str(cat["id"]), name="South Indian",
                  emoji="🍚", remove_photo="1")
        row = sql("SELECT image,active FROM categories WHERE id=?", cat["id"])[0]
        self.assertIsNone(row["image"])
        self.assertEqual(row["active"], 0)
        self.assertFalse(os.path.exists(os.path.join(portal.UPLOAD_DIR, cat["image"])))
        # bad category image is rejected and nothing is created
        before = sql("SELECT COUNT(*) n FROM categories")[0]["n"]
        admin.post("/admin/category", data={"_csrf": self._tok(admin), "action": "add", "name": "Broken",
                                            "photo": (io.BytesIO(b"nope"), "n.png")}, content_type="multipart/form-data")
        self.assertEqual(sql("SELECT COUNT(*) n FROM categories")[0]["n"], before)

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
            self.assertIn("delivery", migrated.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()[0])
            migrated_order_columns = {row[1] for row in migrated.execute("PRAGMA table_info(orders)")}
            self.assertTrue({"delivery_boy_id", "assigned_at", "picked_up_at", "delivered_at"}
                            .issubset(migrated_order_columns))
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
            migrated_user_sql = migrated.execute(
                "SELECT sql FROM sqlite_master WHERE type='table' AND name='users'").fetchone()[0]
            self.assertIn("delivery", migrated_user_sql)
            self.assertTrue({"delivery_boy_id", "assigned_at", "picked_up_at", "delivered_at"}
                            .issubset({row[1] for row in migrated.execute("PRAGMA table_info(orders)")} ))
            self.assertEqual(migrated.execute("PRAGMA foreign_key_check").fetchall(), [])
            migrated.close()


class EmptyMenuTest(unittest.TestCase):
    """A brand-new database has no categories, no items and no sample images."""

    @classmethod
    def setUpClass(cls):
        cls.old = (portal.DB_PATH, portal.UPLOAD_DIR)
        cls.tmp = tempfile.mkdtemp()
        portal.DB_PATH = os.path.join(cls.tmp, "empty.db")
        portal.UPLOAD_DIR = os.path.join(cls.tmp, "uploads")
        os.makedirs(portal.UPLOAD_DIR)
        portal.init_db()
        portal.app.config["TESTING"] = True

    @classmethod
    def tearDownClass(cls):
        portal.DB_PATH, portal.UPLOAD_DIR = cls.old

    def test_new_database_has_no_demo_food(self):
        self.assertEqual(sql("SELECT COUNT(*) n FROM categories")[0]["n"], 0)
        self.assertEqual(sql("SELECT COUNT(*) n FROM items")[0]["n"], 0)

    def test_customer_sees_empty_state_and_manager_gets_first_category_prompt(self):
        c = portal.app.test_client()
        page = c.get("/online").data.decode()
        self.assertIn("No menu items available yet.", page)
        self.assertNotIn("Add to Cart", page)
        self.assertNotIn("Create your first category", page)
        self.assertNotIn("/static/images/menu-", page.replace("menu-hero.jpg", ""))
        admin = staff()
        self.assertIn("Create your first category", admin.get("/online").data.decode())
        menu = admin.get("/admin/menu").data.decode()
        self.assertIn("Create your first category", menu)
        self.assertIn("No menu items available yet.", menu)
        self.assertEqual(admin.get("/admin/item/new").status_code, 200)

    def test_empty_category_is_not_shown_to_customers(self):
        admin = staff()
        post_form(admin, "/admin/category", action="add", name="Only Category", emoji="🍽️")
        self.assertIn("No menu items available yet.", portal.app.test_client().get("/online").data.decode())
        sql("DELETE FROM categories")

    def test_seed_file_creates_tables_only(self):
        import seed_demo
        seed_demo.main()
        self.assertEqual(sql("SELECT COUNT(*) n FROM tables")[0]["n"], 8)
        self.assertEqual(sql("SELECT COUNT(*) n FROM categories")[0]["n"], 0)
        self.assertEqual(sql("SELECT COUNT(*) n FROM items")[0]["n"], 0)
        self.assertEqual(sql("SELECT COUNT(*) n FROM orders")[0]["n"], 0)
        sql("DELETE FROM tables")


class CleanupScriptTest(unittest.TestCase):
    def test_only_confirmed_demo_rows_are_removed(self):
        import contextlib
        import shutil
        import cleanup_demo_menu as cleanup
        tmp = tempfile.mkdtemp()
        path = os.path.join(tmp, "old.db")
        old_db = portal.DB_PATH
        portal.DB_PATH = path
        try:
            portal.init_db()
        finally:
            portal.DB_PATH = old_db
        con = sqlite3.connect(path)
        con.executescript("""
            INSERT INTO categories (id,name,emoji,sort) VALUES (1,'Starters','🥗',1),(2,'South India','🍽️',2),(3,'Drinks','🥤',3);
            INSERT INTO items (category_id,name,description,price,veg,available,image) VALUES
              (1,'Paneer Tikka','x',24900,1,1,NULL),            -- sample
              (1,'My Own Starter','x',9900,1,1,NULL),           -- manager item inside a sample-named category
              (2,'Idli','x',2000,1,1,NULL),                     -- manager category + item
              (3,'Cold Coffee','x',12900,1,1,'abcdef0123456789abcd.jpg');   -- has a manager photo
            INSERT INTO tables (name,token) VALUES ('Table 1','tok-1234567890');
            INSERT INTO orders (public_id,number,table_id,status,subtotal,tax,total,created_at,updated_at)
              VALUES ('p1',1,1,'placed',100,5,105,'2026-01-01 10:00:00','2026-01-01 10:00:00');
            INSERT INTO order_items (order_id,item_id,name,price,qty) VALUES (1,1,'Paneer Tikka',24900,1);
        """)
        con.commit()
        con.close()
        old_path = cleanup.DB_PATH
        cleanup.DB_PATH = path
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                cleanup.main(apply=False)
            self.assertEqual(sqlite3.connect(path).execute("SELECT COUNT(*) FROM items").fetchone()[0], 4)   # dry run
            with contextlib.redirect_stdout(io.StringIO()):
                cleanup.main(apply=True)
        finally:
            cleanup.DB_PATH = old_path
        con = sqlite3.connect(path)
        self.assertEqual(sorted(r[0] for r in con.execute("SELECT name FROM items")),
                         ["Cold Coffee", "Idli", "My Own Starter"])
        self.assertEqual(sorted(r[0] for r in con.execute("SELECT name FROM categories")),
                         ["Drinks", "South India", "Starters"])      # non-empty ones stay
        self.assertEqual(con.execute("SELECT COUNT(*) FROM orders").fetchone()[0], 1)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM order_items").fetchone()[0], 1)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM tables").fetchone()[0], 1)
        self.assertTrue([f for f in os.listdir(tmp) if f.startswith("old.db.backup-")])
        con.close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()