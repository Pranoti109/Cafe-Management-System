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
    r = c.post("/login", data={"_csrf": csrf(c, "/login"), "username": user, "password": pwd})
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
        self.assertEqual(c.get("/").status_code, 200)
        page = c.get(f"/t/{self.token}")
        self.assertEqual(page.status_code, 200)
        self.assertIn(b"Paneer Masala", page.data)
        self.assertIn(b"Sold out", page.data)
        self.assertEqual(c.get("/t/doesnotexist").status_code, 404)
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
        tok = csrf(c, "/login")
        bad = c.post("/login", data={"_csrf": tok, "username": "admin", "password": "wrong"})
        self.assertEqual(bad.status_code, 401)
        r = c.post("/login?next=//evil.com", data={"_csrf": tok, "username": "admin", "password": "admin123"})
        self.assertNotIn("evil.com", r.headers["Location"])
        self.assertEqual(portal.app.test_client().post("/login", data={"username": "admin"}).status_code, 400)


if __name__ == "__main__":
    unittest.main()
