# Mishti Cafe - QR Table Ordering & Restaurant Management

Customers can order at a table using its QR code or place an online pickup/delivery order.
Customer accounts are optional and provide an order-history dashboard; registration is customer-only.
Kitchen and service staff have separate role-based work areas, while managers administer the menu,
tables, staff accounts, orders and recorded payments. Dine-in table QR ordering needs no login; online
orders require a customer login (browsing and filling the cart do not).

**Stack:** Python, Flask, SQLite, Pillow, qrcode. No build step.

## Run it (2 minutes)

```bash
python -m venv venv
# Windows PowerShell: .\venv\Scripts\Activate.ps1
# macOS/Linux: source venv/bin/activate
pip install -r requirements.txt
python seed_demo.py               # optional: creates 8 empty tables only (no menu, no sample food)
python app.py                     # http://localhost:5000
```

Tests: `python -m unittest discover -s tests -v`

### Demo logins (change before going live!)

| Username | Password   | Role                                   |
|----------|------------|----------------------------------------|
| `admin`  | `admin123` | Owner: everything                      |
| `staff`  | `staff123` | Legacy combined kitchen/service access |

Managers can create separate kitchen, waiter and delivery-boy accounts under **Staff**. Delivery boys
sign in using the **Staff** account type and only see orders assigned to them. Demo passwords must
be changed before deployment.

## The flow

```
CUSTOMER (phone)                      KITCHEN / WAITER                    OWNER (admin)
----------------                      ----------------                    -------------
Scan table QR  -> /t/<token>
Browse menu (search, category tabs, grid/list layouts)
Add to cart, add a note
Place order  ------------------->     /kitchen  new order appears
                                      Accept -> Preparing -> Ready
Live status page  <----------------  /floor service staff marks served
 Received > Accepted > Preparing > Ready > Served
Call waiter / Ask bill  ---------->   /floor  table card turns red
                                      Bill / Pay: merged bill for the table,
                                      Cash / UPI / Card, print                Dashboard: today's sales,
                                      Mark paid -> table is free              top dishes, 7-day chart
                                                                              Menu: items, prices, photos,
                                                                              sold-out toggle
                                                                              Tables: add, print QR codes
                                                                              Orders: history + CSV export
Order online: pickup or delivery ->   Kitchen + service feed
                                      Ready delivery -> assign courier
                                      Picked up -> Out for delivery -> Delivered
                                      COD is recorded as cash when delivered
```

### Pages

| URL | Who | What |
|-----|-----|------|
| `/` | everyone | Welcome page with customer login and registration |
| `/login` | customer, staff, admin | Role-selected sign in; redirects to the matching dashboard |
| `/register` | public | Customer-only account registration |
| `/customer` | customer | Account order history and tracking links |
| `/t/<token>` | customer | Menu, cart, call waiter, ask bill (the QR opens this) |
| `/online` | customer | Menu and checkout without a dine-in table |
| `/online/order` | signed-in customer | Validated pickup/delivery order creation (401 + login redirect otherwise) |
| `/welcome-qr.png` | everyone | Real QR for the welcome page (`?t=<table token>` for a table) |
| `/scan/validate` | everyone | Checks a pasted/scanned table QR link |
| `/o/<id>` | customer | Live order status, cancel while still "New" |
| `/kitchen` | kitchen, admin | Live dine-in and online order board |
| `/floor` | waiter, admin | Ready orders, tables, waiter/bill calls |
| `/delivery` | delivery boy | Assigned deliveries, pickup/delivery updates, and today's completed orders |
| `/bill/<table>` | waiter, admin | Printable bill, record table payment |
| `/admin` | admin | Dashboard |
| `/admin/menu` | admin | Categories and dishes (photo upload, sold-out toggle) |
| `/admin/tables` | admin | Tables, QR codes, print sheet |
| `/admin/orders` | admin | Order history, filters, CSV |
| `/admin/payments` | admin | Recorded payment history |
| `/admin/staff` | admin | Create, disable and assign kitchen, waiter, staff and delivery-boy roles |

## Set up your real restaurant

1. Log in as `admin`, open **Menu**, create your categories (name, description, image, visible/hidden) and dishes
   (name, description, price, veg/non-veg, photo, availability). The menu is 100% manager-controlled: there is no
   sample data, and a dish without a photo shows a neutral placeholder, never a stock food photo.
   Coming from an older version that had the sample menu? Run `python cleanup_demo_menu.py` (dry run) and then
   `python cleanup_demo_menu.py --apply` to remove only the confirmed sample rows (a backup is made first).
2. Open **Tables**, add your tables, click **Print all QR codes** and stick one on each table.
3. For QR codes that work on customers' phones, set the public address first, otherwise
   they point to `localhost`:
   ```bash
   export BASE_URL="https://order.yourrestaurant.com"
   ```
4. Keep `/kitchen` open on a tablet in the kitchen and click **Enable sound** once.
5. Online pickup orders are payable at pickup; delivery orders support cash on delivery.
   The app does not claim online card/UPI payments without a configured payment gateway.
6. The welcome page scanner uses the browser's `BarcodeDetector` API where supported.
   Customers can always use their phone camera to scan the printed per-table QR.

Settings (environment variables): `REQUIRE_LOGIN_TABLE_ORDERS` (set `1` to also require login for table QR orders), `RESTAURANT_NAME`, `TAX_PERCENT` (GST, default 5),
`BASE_URL`, `SECRET_KEY`, `DB_PATH`, `UPLOAD_DIR`, `PORT`, `ORDER_LIMIT`.

## Built-in safety

- Prices and totals are calculated on the server from the database. The browser cannot change them.
- Sold-out or deleted items are rejected at checkout.
- Each QR token is random, order links are unguessable, and customers only see their own order.
- CSRF protection, hashed passwords, role checks (delivery boys cannot open admin, kitchen or floor pages),
  delivery assignment ownership checks, and role-specific login redirects.
- Image upload validation and re-encoding, upload size cap, per-table order limit (stops spam).
- CSV export neutralises spreadsheet-formula text typed by customers.
- Table IDs are resolved server-side from random QR tokens; online orders have no table ID.

## Before real deployment

1. Set `SECRET_KEY`, change both demo passwords, set `BASE_URL`.
2. Run behind HTTPS: `gunicorn -w 3 -b 0.0.0.0:8000 app:app` (nginx/Caddy in front).
3. Back up `restaurant.db` and the `uploads/` folder regularly.
4. Restrict the Wi-Fi / network so only the restaurant can open staff pages if you prefer.

## Ideas for later

Online payment (Razorpay/UPI intent), WhatsApp/SMS order updates, Marathi/Hindi menu,
per-item customisation (spice level, add-ons), discounts/coupons, inventory,
multi-branch support.