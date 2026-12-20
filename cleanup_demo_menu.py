"""Remove only the confirmed legacy demo menu rows.

This script is deliberately conservative: it removes named legacy demo items,
does not touch manager-created items, and leaves order history unchanged.
"""
import os
import shutil
import sqlite3
from datetime import datetime

DB_PATH = os.environ.get("DB_PATH", "restaurant.db")

# Exact names that are known legacy demo rows. Do not broaden this list.
CONFIRMED_DEMO_ITEMS = ("Paneer Tikka",)


def backup_database(path):
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = f"{path}.backup-{stamp}"
    shutil.copy2(path, backup)
    return backup


def main(apply=False):
    if not os.path.exists(DB_PATH):
        print(f"Database not found: {DB_PATH}")
        return

    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    placeholders = ",".join("?" for _ in CONFIRMED_DEMO_ITEMS)
    rows = con.execute(
        f"SELECT id,name,image FROM items WHERE name IN ({placeholders})",
        CONFIRMED_DEMO_ITEMS,
    ).fetchall()
    print(f"Confirmed demo items found: {len(rows)}")
    for row in rows:
        print(f"- {row['name']} (id {row['id']})")

    if not apply:
        print("Dry run: no changes made.")
        con.close()
        return

    backup = backup_database(DB_PATH)
    print(f"Backup created: {backup}")

    for row in rows:
        con.execute("DELETE FROM items WHERE id=?", (row["id"],))
    con.commit()
    con.close()
    print("Cleanup complete.")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="Apply cleanup")
    args = parser.parse_args()
    main(apply=args.apply)
