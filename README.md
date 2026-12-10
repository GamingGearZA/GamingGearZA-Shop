# GamingGearZA — Flask storefront

A mobile-first dark gaming storefront built from your supplied Flask/Python idea. It includes:

- Four product cards with original local SVG product illustrations and the prices you supplied.
- Checkout with product quantity, customer name, phone, email, and the two displayed delivery choices.
- A demo payment simulator that stores orders in SQLite.
- A demo-only parcel reference for testing the PAXI order flow. It is clearly marked as a demo and is **not** a real PAXI tracking number.
- A rule-based shop assistant on every page, with fallback questions saved for the admin dashboard.
- A password-protected `/admin` dashboard with paid totals, orders, PAXI/demo references, and customer questions.
- PayFast custom-checkout form generation and a server-side ITN handler with signature, source-IP, merchant, amount, and PayFast server-validation checks.
- Optional owner/customer email notifications through SMTP.

## Important: what is and is not live

**The app starts in demo mode. It does not take money or create real courier parcels by default.**

PAXI's public business page says stores can integrate its APIs, but merchants must contact PAXI and meet a minimum monthly parcel-volume requirement. The public page does not publish the parcel-booking API's private endpoint, authentication format, or request/response schema. This project therefore does not invent one. The `create_paxi_parcel()` function makes an explicitly labelled demo reference, and deliberately refuses live booking until the PAXI-approved integration specification is available and an adapter is implemented.

The Takealot delivery choice is displayed as requested but is not connected to Takealot or a supplier dispatch API. Do not accept live orders using that choice.

The chat assistant is a small, deterministic FAQ helper based on the rules in `ai_reply` from your supplied project, not a hosted generative AI model. Unknown questions are saved for the shop owner to review. Email notifications work only after SMTP details have been configured. SMS/WhatsApp notifications are not connected.

Since you are 14, ask a parent or guardian to supervise the business setup and be the responsible adult for any merchant, bank, supplier, courier, domain, or customer-data accounts where the provider requires an adult account holder. Do not put an adult's ID, bank credentials, or passwords into source code or send them in chat. A supplier must agree to dispatch products directly to customers before you accept live payment; affiliate links alone do not create a right to resell or dispatch stock.

## 1. Run it locally

Use Python 3.10 or newer.

### Windows PowerShell

```powershell
cd GamingGearZA
py -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Open `.env` and set at least:

- `FLASK_SECRET_KEY` to a long random secret.
- `ADMIN_PASSWORD` to a private dashboard password.

Then start the site:

```powershell
python app.py
```

Open `http://127.0.0.1:5000` in your browser. The owner dashboard is at `http://127.0.0.1:5000/admin`.

### macOS / Linux

```bash
cd GamingGearZA
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env
python app.py
```

The database file `gaminggearza.sqlite3` is created automatically in the project folder.

## 2. Test the full demo order flow

1. Open the homepage and choose **Buy Now** on a product.
2. Enter test contact details and choose **PAXI Pep**.
3. Enter a sample collection point, for example `Demo Pep Point`.
4. Continue to the demo payment screen and press **Simulate Payment Success**.
5. The order appears in `/admin` and the order status page. Its reference starts with `DEMO-PAXI-` to make it clear that no real parcel was booked.

A demo total is not money earned. The admin dashboard separates demo totals from verified live PayFast revenue.

## 3. PayFast sandbox setup

1. A parent/guardian should manage the merchant account and credentials.
2. Create/configure a PayFast sandbox merchant and add its merchant ID, merchant key, and passphrase to `.env`.
3. Set `PAYMENT_MODE=payfast`, `PAYFAST_SANDBOX=true`, `LIVE_CHECKOUT_ENABLED=true` and keep `PAXI_MODE=demo`.
4. Set `PUBLIC_BASE_URL` to a publicly reachable HTTPS URL for ITN testing. PayFast cannot call a `127.0.0.1` callback on your computer.
5. Complete a sandbox payment. The app only marks payment paid after a valid ITN has passed the server checks. Sandbox payments do not transfer real money.

For local development you can continue using the default demo simulator. Do not use real PayFast credentials on an untrusted computer.

## 4. What is needed before real customer orders

Do not set live mode just because the PayFast form works. All of these must be completed first:

- A responsible adult has arranged the merchant account, bank settlement details, customer terms, refund handling, and privacy process.
- Your supplier agrees in writing to dispatch each item to the buyer (or you have stock/another lawful fulfilment arrangement).
- PAXI confirms that the business qualifies for API integration and provides the private booking API specification and credentials.
- The PAXI adapter in `create_paxi_parcel()` has been implemented against that exact specification and tested with PAXI.
- Real delivery selection, customer notifications, and order-failure/refund handling have been tested end to end.

When this code was prepared, the PAXI API request/response contract was not publicly documented, so **there is intentionally no working live PAXI API connector in this download**. `PAXI_MODE=live` will return a safe setup error instead of fabricating a tracking number.

The `SUPPLIER_FULFILMENT_ENABLED` setting is an additional safety gate. Keep it false until a supplier can reliably fulfil paid orders. The live checkout gate is intentionally closed by default.

## 5. Email notifications

To send order and customer messages by email, configure `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, `SMTP_FROM`, and `OWNER_NOTIFICATION_EMAIL` in `.env`. If SMTP is blank, notifications are written to the server log instead. Phone/SMS notifications require a separate SMS provider and have not been implemented.

## 6. Deploying

For a production deployment, use a WSGI server such as Gunicorn behind HTTPS. Example:

```bash
gunicorn --bind 0.0.0.0:8000 app:app
```

Set a strong `FLASK_SECRET_KEY`, `COOKIE_SECURE=true`, a unique `ADMIN_PASSWORD`, a persistent `DATABASE_PATH`, and the correct `PUBLIC_BASE_URL`. Keep `.env`, the SQLite database, and customer data private. Never commit `.env` to Git.

## Project files

```text
GamingGearZA/
├── app.py
├── requirements.txt
├── .env.example
├── README.md
├── gaminggearza.sqlite3       # created on first run
├── templates/
│   ├── base.html
│   ├── index.html
│   ├── checkout.html
│   ├── demo_payment.html
│   ├── order_status.html
│   ├── admin_login.html
│   └── admin.html
└── static/
    ├── app.js
    ├── style.css
    └── images/
        ├── rgb-strip.svg
        ├── controller-stand.svg
        ├── cable-clips.svg
        └── led-lamp.svg
```
