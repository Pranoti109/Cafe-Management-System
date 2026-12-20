"""Optional first-run helper: create 8 empty tables (each with its own QR token).

It does NOT create any categories, food items, prices, descriptions or images, and it creates no
sample orders. The manager builds the whole menu in the admin area (Menu -> category -> item).

Run once:  python seed_demo.py
"""
import secrets

import app as portal


def main():
    with portal.app.app_context():
        db = portal.get_db()
        if db.execute("SELECT COUNT(*) FROM tables").fetchone()[0]:
            print("Tables already exist - nothing to do.")
            return
        for n in range(1, 9):
            db.execute("INSERT INTO tables (name, token) VALUES (?,?)",
                       (f"Table {n}", secrets.token_urlsafe(24)))
        db.commit()
        tok = db.execute("SELECT token FROM tables ORDER BY id LIMIT 1").fetchone()[0]
        print(f"Created 8 tables. Table 1 link: http://localhost:5000/t/{tok}")
        print("Now log in as the manager and create your categories and food items under Menu.")


if __name__ == "__main__":
    main()