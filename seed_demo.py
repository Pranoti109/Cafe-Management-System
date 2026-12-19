"""Optional: load a sample Indian restaurant menu, 8 tables and a few orders.
Run once:  python seed_demo.py
"""
import secrets

import app as portal

MENU = [
    ("Starters", "🥗", [
        ("Paneer Tikka", "Char-grilled cottage cheese with spices and mint chutney", 249, 1),
        ("Veg Spring Roll", "Crispy rolls stuffed with vegetables", 179, 1),
        ("Chicken 65", "Spicy, crunchy South Indian fried chicken", 279, 0),
        ("Tomato Soup", "Creamy tomato soup with croutons", 129, 1),
    ]),
    ("Main Course", "🍛", [
        ("Paneer Butter Masala", "Rich tomato-butter gravy with soft paneer", 289, 1),
        ("Dal Tadka", "Yellow lentils tempered with garlic and ghee", 189, 1),
        ("Butter Chicken", "Tandoori chicken in creamy tomato gravy", 329, 0),
        ("Mutton Rogan Josh", "Slow-cooked Kashmiri style mutton curry", 399, 0),
        ("Veg Biryani", "Fragrant basmati rice with vegetables and raita", 239, 1),
        ("Chicken Biryani", "Dum biryani with tender chicken and raita", 299, 0),
    ]),
    ("Breads & Rice", "🫓", [
        ("Butter Naan", "Soft tandoor bread brushed with butter", 49, 1),
        ("Garlic Naan", "Naan topped with garlic and coriander", 59, 1),
        ("Tandoori Roti", "Whole wheat roti from the tandoor", 25, 1),
        ("Jeera Rice", "Basmati rice tempered with cumin", 149, 1),
    ]),
    ("Drinks", "🥤", [
        ("Masala Chaas", "Spiced buttermilk", 59, 1),
        ("Fresh Lime Soda", "Sweet or salted", 79, 1),
        ("Mango Lassi", "Thick yoghurt and mango shake", 99, 1),
        ("Cold Coffee", "With a scoop of ice cream", 129, 1),
    ]),
    ("Desserts", "🍨", [
        ("Gulab Jamun (2 pcs)", "Warm milk dumplings in sugar syrup", 89, 1),
        ("Brownie with Ice Cream", "Hot chocolate brownie, vanilla ice cream", 169, 1),
    ]),
]


def main():
    with portal.app.app_context():
        db = portal.get_db()
        if db.execute("SELECT COUNT(*) FROM categories").fetchone()[0]:
            print("Menu already exists - skipping demo seed.")
            return
        for n, (cat, emoji, rows) in enumerate(MENU, 1):
            cid = db.execute("INSERT INTO categories (name, emoji, sort) VALUES (?,?,?)",
                             (cat, emoji, n)).lastrowid
            for name, desc, price, veg in rows:
                db.execute("INSERT INTO items (category_id,name,description,price,veg) VALUES (?,?,?,?,?)",
                           (cid, name, desc, price * 100, veg))
        db.execute("UPDATE items SET available=0 WHERE name='Mutton Rogan Josh'")  # shows the 'Sold out' state
        for n in range(1, 9):
            db.execute("INSERT INTO tables (name, token) VALUES (?,?)", (f"Table {n}", secrets.token_hex(5)))

        # a few sample orders so the kitchen / floor / dashboard are not empty
        items = {r["name"]: r for r in db.execute("SELECT * FROM items")}
        samples = [
            (1, "preparing", [("Paneer Tikka", 1), ("Butter Naan", 3), ("Paneer Butter Masala", 1)], "Less spicy please"),
            (2, "placed", [("Chicken Biryani", 2), ("Masala Chaas", 2)], ""),
            (3, "ready", [("Veg Biryani", 1), ("Mango Lassi", 1)], ""),
        ]
        for table_id, status, lines, note in samples:
            ts = portal.now()
            sub = sum(items[n]["price"] * q for n, q in lines)
            tax = portal.calc_tax(sub)
            oid = db.execute(
                "INSERT INTO orders (public_id, number, table_id, customer_name, note, status, payment_status,"
                " subtotal, tax, total, created_at, updated_at) VALUES (?,"
                "(SELECT COALESCE(MAX(number),0)+1 FROM orders WHERE substr(created_at,1,10)=?),?,?,?,?, 'unpaid',?,?,?,?,?)",
                (secrets.token_urlsafe(9), ts[:10], table_id, "", note, status, sub, tax, sub + tax, ts, ts)).lastrowid
            for n, q in lines:
                db.execute("INSERT INTO order_items (order_id,item_id,name,price,qty,veg) VALUES (?,?,?,?,?,?)",
                           (oid, items[n]["id"], n, items[n]["price"], q, items[n]["veg"]))
        db.execute("INSERT INTO calls (table_id, kind, created_at) VALUES (3,'bill',?)", (portal.now(),))
        db.commit()
        tok = db.execute("SELECT token FROM tables WHERE id=1").fetchone()[0]
        print(f"Seeded menu, 8 tables and 3 sample orders.\nTry the customer view: http://localhost:5000/t/{tok}")


if __name__ == "__main__":
    main()
