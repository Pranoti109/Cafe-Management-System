"""Optional: load a sample Mishti Cafe menu, 8 tables and a few orders.
Run once:  python seed_demo.py
"""
import secrets

import app as portal

MENU = [
    ("Coffee & Tea", "☕", [
        ("Cappuccino", "Espresso topped with steamed milk and a soft foam layer", 149, 1),
        ("Cafe Latte", "Smooth espresso with steamed milk", 159, 1),
        ("Cold Coffee", "Chilled coffee blended with milk and ice cream", 179, 1),
        ("Masala Chai", "Indian tea simmered with aromatic spices", 69, 1),
    ]),
    ("Cold Beverages", "🥤", [
        ("Chocolate Shake", "Rich chocolate blended with chilled milk", 189, 1),
        ("Oreo Shake", "Creamy cookie shake topped with chocolate", 199, 1),
        ("Lemon Iced Tea", "Refreshing black tea with lemon", 119, 1),
        ("Fresh Lime Soda", "Fresh lime with sweet or salted soda", 99, 1),
    ]),
    ("Sandwiches", "🥪", [
        ("Veg Grilled Sandwich", "Grilled vegetables, chutney and cheese", 169, 1),
        ("Cheese Corn Sandwich", "Sweet corn and melted cheese in toasted bread", 179, 1),
        ("Paneer Tikka Sandwich", "Spiced paneer tikka with fresh vegetables", 219, 1),
    ]),
    ("Burgers", "🍔", [
        ("Classic Veg Burger", "Crispy vegetable patty with lettuce and house sauce", 189, 1),
        ("Cheese Burger", "Vegetable patty with melted cheese", 219, 1),
    ]),
    ("Pizza & Pasta", "🍕", [
        ("Margherita Pizza", "Classic tomato, mozzarella and basil", 279, 1),
        ("Farmhouse Pizza", "Garden vegetables and mozzarella", 329, 1),
        ("Paneer Tikka Pizza", "Tandoori paneer, peppers and cheese", 349, 1),
        ("White Sauce Pasta", "Creamy white sauce with herbs", 279, 1),
        ("Red Sauce Pasta", "Tomato sauce pasta with Italian herbs", 259, 1),
    ]),
    ("Quick Bites", "🍟", [
        ("French Fries", "Golden crisp fries", 129, 1),
        ("Peri Peri Fries", "Crispy fries tossed in peri peri spice", 149, 1),
        ("Cheese Garlic Bread", "Toasted garlic bread with melted cheese", 169, 1),
        ("Veg Momos", "Steamed vegetable dumplings with chutney", 159, 1),
    ]),
    ("Indian Specials", "🍛", [
        ("Paneer Butter Masala", "Rich tomato-butter gravy with soft paneer", 289, 1),
        ("Veg Biryani", "Fragrant basmati rice with vegetables and raita", 239, 1),
        ("Dal Khichdi", "Comforting rice and lentils tempered with spices", 189, 1),
        ("Chole Bhature", "Spiced chickpeas with fluffy fried bread", 229, 1),
        ("Mini Veg Thali", "A homestyle selection of Indian favourites", 279, 1),
    ]),
    ("Desserts", "🍰", [
        ("Chocolate Brownie", "Warm, rich chocolate brownie", 149, 1),
        ("Brownie with Ice Cream", "Warm brownie served with vanilla ice cream", 199, 1),
        ("Chocolate Pastry", "Soft chocolate cake layered with ganache", 119, 1),
        ("Cheesecake", "Creamy baked cheesecake", 219, 1),
        ("Gulab Jamun", "Warm milk dumplings in sugar syrup", 99, 1),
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
        db.execute("UPDATE items SET available=0 WHERE name='Oreo Shake'")  # shows the 'Sold out' state
        for n in range(1, 9):
            db.execute("INSERT INTO tables (name, token) VALUES (?,?)",
                       (f"Table {n}", secrets.token_urlsafe(24)))

        # a few sample orders so the kitchen / floor / dashboard are not empty
        items = {r["name"]: r for r in db.execute("SELECT * FROM items")}
        samples = [
            (1, "preparing", [("Paneer Tikka Pizza", 1), ("Cheese Garlic Bread", 1), ("Paneer Butter Masala", 1)], "Less spicy please"),
            (2, "placed", [("Classic Veg Burger", 2), ("Masala Chai", 2)], ""),
            (3, "ready", [("Veg Biryani", 1), ("Brownie with Ice Cream", 1)], ""),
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
            db.execute("INSERT INTO order_status_history(order_id,status,changed_at) VALUES (?,?,?)",
                       (oid, status, ts))
        db.execute("INSERT INTO calls (table_id, kind, created_at) VALUES (3,'bill',?)", (portal.now(),))
        db.commit()
        tok = db.execute("SELECT token FROM tables WHERE id=1").fetchone()[0]
        print(f"Seeded menu, 8 tables and 3 sample orders.\nTry the customer view: http://localhost:5000/t/{tok}")


if __name__ == "__main__":
    main()
