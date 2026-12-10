"""GamingGearZA Flask storefront.

DEMO-SAFE DEFAULTS:
- PAYMENT_MODE=demo (no money moves)
- PAXI_MODE=demo (DEMO tracking references only; no parcel is booked)
- LIVE_CHECKOUT_ENABLED=false

A real PAXI booking requires PAXI's approved API access and their private
request/response specification. Never change PAXI_MODE to "live" until the
adapter below has been implemented against that specification and tested.
"""
from __future__ import annotations

import hashlib
import hmac
import ipaddress
import logging
import os
import re
import secrets
import smtplib
import sqlite3
import uuid
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from email.message import EmailMessage
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import requests
from dotenv import load_dotenv
from flask import (
    Flask, abort, jsonify, redirect, render_template, request,
    session, url_for,
)
from werkzeug.security import check_password_hash

load_dotenv()

BASE_DIR = Path(__file__).resolve().parent
DB_PATH = Path(os.getenv("DATABASE_PATH", str(BASE_DIR / "gaminggearza.sqlite3")))

app = Flask(__name__)
app.config.update(
    SECRET_KEY=os.getenv("FLASK_SECRET_KEY") or secrets.token_hex(32),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "false").lower() == "true",
    MAX_CONTENT_LENGTH=1 * 1024 * 1024,
)

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("gaminggearza")

PRODUCTS = [
    {"id": 1, "name": "RGB Strip Lights 2m", "price": 199, "description": "Add colour to your gaming setup with flexible RGB lighting.", "image": "rgb-strip.svg", "tag": "SETUP UPGRADE"},
    {"id": 2, "name": "Phone / Controller Stand", "price": 149, "description": "Keep your phone or controller neatly on display.", "image": "controller-stand.svg", "tag": "DESK ESSENTIAL"},
    {"id": 3, "name": "Cable Management Clips 10pc", "price": 99, "description": "Tidy loose cables and keep your desk organised.", "image": "cable-clips.svg", "tag": "CLEAN SETUP"},
    {"id": 4, "name": "LED Desk Lamp", "price": 249, "description": "A clean desk lamp for late study and gaming sessions.", "image": "led-lamp.svg", "tag": "DESK LIGHTING"},
]
PRODUCT_BY_ID = {p["id"]: p for p in PRODUCTS}
SHIPPING = {
    "PAXI Pep": {"price": 60, "eta": "3–5 working days"},
    "Takealot Delivery": {"price": 80, "eta": "2–4 working days"},
}

PAYMENT_MODE = os.getenv("PAYMENT_MODE", "demo").strip().lower()
PAXI_MODE = os.getenv("PAXI_MODE", "demo").strip().lower()
LIVE_CHECKOUT_ENABLED = os.getenv("LIVE_CHECKOUT_ENABLED", "false").lower() == "true"
SUPPLIER_FULFILMENT_ENABLED = os.getenv("SUPPLIER_FULFILMENT_ENABLED", "false").lower() == "true"
# Intentionally false: PAXI has not supplied its private booking API contract.
PAXI_LIVE_ADAPTER_IMPLEMENTED = False


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def db_connect() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with db_connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS orders (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                reference TEXT NOT NULL UNIQUE,
                customer_name TEXT NOT NULL,
                customer_phone TEXT NOT NULL,
                customer_email TEXT NOT NULL,
                product_id INTEGER NOT NULL,
                product_name TEXT NOT NULL,
                unit_price INTEGER NOT NULL,
                quantity INTEGER NOT NULL,
                delivery_method TEXT NOT NULL,
                shipping_price INTEGER NOT NULL,
                shipping_eta TEXT NOT NULL,
                pep_store TEXT NOT NULL DEFAULT '',
                total_amount INTEGER NOT NULL,
                payment_mode TEXT NOT NULL,
                payment_status TEXT NOT NULL DEFAULT 'pending',
                payfast_payment_id TEXT NOT NULL DEFAULT '',
                paxi_tracking TEXT NOT NULL DEFAULT '',
                fulfilment_status TEXT NOT NULL DEFAULT 'awaiting_payment',
                fulfilment_note TEXT NOT NULL DEFAULT '',
                created_at TEXT NOT NULL,
                paid_at TEXT NOT NULL DEFAULT ''
            );
            CREATE TABLE IF NOT EXISTS chat_questions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                message TEXT NOT NULL,
                created_at TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_orders_created ON orders(created_at DESC);
            CREATE INDEX IF NOT EXISTS idx_orders_payment ON orders(payment_status);
            """
        )


init_db()


def get_csrf_token() -> str:
    token = session.get("csrf_token")
    if not token:
        token = secrets.token_urlsafe(32)
        session["csrf_token"] = token
    return token


@app.context_processor
def inject_globals() -> dict[str, Any]:
    return {"csrf_token": get_csrf_token(), "year": datetime.now().year}


def csrf_valid() -> bool:
    sent = request.headers.get("X-CSRFToken") or request.form.get("csrf_token", "")
    stored = session.get("csrf_token", "")
    return bool(sent and stored and hmac.compare_digest(sent, stored))


def get_product(product_id: Any) -> dict[str, Any] | None:
    try:
        return PRODUCT_BY_ID.get(int(product_id))
    except (TypeError, ValueError):
        return None


def normalise_phone(value: str) -> str:
    return re.sub(r"[\s()-]", "", value or "")


def email_looks_valid(value: str) -> bool:
    return bool(re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", value or ""))


def payfast_host() -> str:
    return "sandbox.payfast.co.za" if os.getenv("PAYFAST_SANDBOX", "true").lower() == "true" else "www.payfast.co.za"


def payfast_base_url() -> str:
    return f"https://{payfast_host()}"


def payfast_signature(fields: dict[str, str], passphrase: str = "") -> str:
    """Generate the PayFast custom-integration MD5 signature in field order."""
    clean = [(key, str(value).strip()) for key, value in fields.items() if str(value).strip()]
    query = urlencode(clean)
    if passphrase:
        query = f"{query}&passphrase={urlencode({'p': passphrase})[2:]}"
    return hashlib.md5(query.encode("utf-8")).hexdigest()


def make_payfast_fields(order: sqlite3.Row) -> dict[str, str]:
    merchant_id = os.getenv("PAYFAST_MERCHANT_ID", "").strip()
    merchant_key = os.getenv("PAYFAST_MERCHANT_KEY", "").strip()
    if not merchant_id or not merchant_key:
        raise RuntimeError("PayFast merchant credentials are not configured.")

    parts = order["customer_name"].strip().split(maxsplit=1)
    first_name = parts[0]
    last_name = parts[1] if len(parts) > 1 else "GamingGearZA customer"
    base = os.getenv("PUBLIC_BASE_URL", request.url_root.rstrip("/"))
    fields = {
        "merchant_id": merchant_id,
        "merchant_key": merchant_key,
        "return_url": f"{base}/payment/return/{order['reference']}",
        "cancel_url": f"{base}/payment/cancel/{order['reference']}",
        "notify_url": f"{base}/payfast/notify",
        "name_first": first_name[:100],
        "name_last": last_name[:100],
        "email_address": order["customer_email"][:100],
        "cell_number": order["customer_phone"][:32],
        "m_payment_id": order["reference"],
        "amount": f"{Decimal(order['total_amount']):.2f}",
        "item_name": f"GamingGearZA order {order['reference']}"[:100],
        "item_description": f"{order['product_name']} x {order['quantity']} plus delivery"[:255],
    }
    fields["signature"] = payfast_signature(fields, os.getenv("PAYFAST_PASSPHRASE", ""))
    return fields


class PaxiIntegrationNotReady(RuntimeError):
    pass


def create_paxi_parcel(order: dict[str, Any]) -> dict[str, str]:
    """Create a demo-only PAXI reference or call the future approved adapter.

    The public PAXI site says API integration is subject to qualification and
    contacting PAXI. It does not publish the parcel-booking request schema.
    Therefore this function deliberately refuses live booking until the
    private partner specification has been implemented and verified.
    """
    if PAXI_MODE == "demo":
        demo_ref = f"DEMO-PAXI-{secrets.token_hex(5).upper()}"
        return {
            "tracking": demo_ref,
            "status": "DEMO ONLY — no parcel was booked with PAXI",
            "mode": "demo",
        }

    if PAXI_MODE == "live":
        raise PaxiIntegrationNotReady(
            "Live PAXI booking is not enabled: obtain PAXI's approved API access "
            "and private booking specification, then implement the adapter."
        )

    raise PaxiIntegrationNotReady("PAXI_MODE must be 'demo' or 'live'.")


def send_email(to_address: str, subject: str, body: str) -> bool:
    """Send email when SMTP is configured; otherwise log the notification."""
    host = os.getenv("SMTP_HOST", "").strip()
    if not host:
        logger.info("EMAIL NOT SENT (SMTP not configured) to=%s subject=%s body=%s", to_address, subject, body)
        return False

    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = os.getenv("SMTP_FROM", os.getenv("SMTP_USERNAME", ""))
    message["To"] = to_address
    message.set_content(body)
    port = int(os.getenv("SMTP_PORT", "587"))
    username = os.getenv("SMTP_USERNAME", "")
    password = os.getenv("SMTP_PASSWORD", "")
    try:
        with smtplib.SMTP(host, port, timeout=15) as server:
            server.starttls()
            if username:
                server.login(username, password)
            server.send_message(message)
        return True
    except Exception:
        logger.exception("Email delivery failed to %s", to_address)
        return False


def notify_owner(subject: str, body: str) -> None:
    owner_email = os.getenv("OWNER_NOTIFICATION_EMAIL", "").strip()
    if owner_email:
        send_email(owner_email, subject, body)
    else:
        logger.info("OWNER NOTIFICATION (configure OWNER_NOTIFICATION_EMAIL + SMTP): %s | %s", subject, body)


def process_paid_order(reference: str) -> None:
    """Idempotently update fulfilment after a trusted paid event."""
    with db_connect() as conn:
        row = conn.execute("SELECT * FROM orders WHERE reference = ?", (reference,)).fetchone()
        if not row or row["payment_status"] != "paid":
            return
        if row["fulfilment_status"] not in ("awaiting_payment", "payment_received"):
            return
        order = dict(row)

    if order["delivery_method"] == "PAXI Pep":
        try:
            paxi = create_paxi_parcel(order)
            status = "demo_parcel_reference_created" if paxi["mode"] == "demo" else "parcel_booked"
            note = paxi["status"]
            with db_connect() as conn:
                conn.execute(
                    "UPDATE orders SET paxi_tracking=?, fulfilment_status=?, fulfilment_note=? WHERE reference=?",
                    (paxi["tracking"], status, note, reference),
                )
            customer_message = (
                f"Thanks for your GamingGearZA order {reference}. Your {paxi['mode'].upper()} PAXI reference is "
                f"{paxi['tracking']}. {paxi['status']}"
            )
            send_email(order["customer_email"], f"GamingGearZA order {reference}", customer_message)
            notify_owner(
                f"New Order - {order['product_name']} - PAXI {paxi['tracking']}",
                f"Order {reference}\nCustomer: {order['customer_name']}\nPhone: {order['customer_phone']}\n"
                f"Product: {order['product_name']} x {order['quantity']}\nTotal: R{order['total_amount']}\n"
                f"PAXI status: {paxi['status']}",
            )
        except PaxiIntegrationNotReady as exc:
            with db_connect() as conn:
                conn.execute(
                    "UPDATE orders SET fulfilment_status='paxi_api_setup_required', fulfilment_note=? WHERE reference=?",
                    (str(exc), reference),
                )
            notify_owner(
                f"Payment received — PAXI setup required for {reference}",
                f"Order {reference} is paid, but no real PAXI parcel was booked. {exc}",
            )
    else:
        note = "Takealot/supplier delivery is not API-connected; this is a demo or needs an approved fulfilment partner."
        with db_connect() as conn:
            conn.execute(
                "UPDATE orders SET fulfilment_status='external_fulfilment_not_connected', fulfilment_note=? WHERE reference=?",
                (note, reference),
            )
        notify_owner(f"Order needs delivery integration — {reference}", note)


def payfast_signature_is_valid(posted: dict[str, str]) -> bool:
    received = posted.get("signature", "")
    if not received:
        return False
    ordered = {key: value for key, value in posted.items() if key != "signature"}
    calculated = payfast_signature(ordered, os.getenv("PAYFAST_PASSPHRASE", ""))
    return hmac.compare_digest(received.lower(), calculated.lower())


PAYFAST_IP_RANGES = [
    "197.97.145.144/28",
    "41.74.179.192/27",
    "102.216.36.0/28",
    "102.216.36.128/28",
    "144.126.193.139/32",
]


def payfast_source_ip_valid(remote_addr: str | None) -> bool:
    if not remote_addr:
        return False
    try:
        source = ipaddress.ip_address(remote_addr)
        return any(source in ipaddress.ip_network(network) for network in PAYFAST_IP_RANGES)
    except ValueError:
        return False


def payfast_server_validate(posted: dict[str, str]) -> bool:
    # PayFast's ITN validation endpoint must echo VALID for the POSTed payload.
    payload = {key: value for key, value in posted.items() if key != "signature"}
    try:
        response = requests.post(
            f"{payfast_base_url()}/eng/query/validate",
            data=payload,
            timeout=15,
        )
        return response.status_code == 200 and response.text.strip() == "VALID"
    except requests.RequestException:
        logger.exception("Could not validate PayFast ITN with PayFast")
        return False


def verify_payfast_itn(posted: dict[str, str]) -> tuple[bool, str]:
    if not payfast_signature_is_valid(posted):
        return False, "Invalid PayFast signature"
    if os.getenv("PAYFAST_VERIFY_IPS", "true").lower() == "true":
        if not payfast_source_ip_valid(request.remote_addr):
            return False, "PayFast source IP not recognised; check proxy/IP configuration"
    expected_merchant = os.getenv("PAYFAST_MERCHANT_ID", "").strip()
    if not expected_merchant or posted.get("merchant_id") != expected_merchant:
        return False, "Merchant ID mismatch"
    if posted.get("payment_status", "").upper() != "COMPLETE":
        return False, "Payment is not COMPLETE"
    if not payfast_server_validate(posted):
        return False, "PayFast server validation did not return VALID"
    return True, "Verified"


@app.after_request
def security_headers(response):
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "SAMEORIGIN")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    return response


@app.get("/")
def home():
    return render_template("index.html", products=PRODUCTS, shipping=SHIPPING, demo=(PAYMENT_MODE == "demo"))


@app.get("/checkout")
def checkout():
    product = get_product(request.args.get("product"))
    if not product:
        return redirect(url_for("home"))
    return render_template("checkout.html", product=product, shipping=SHIPPING, demo=(PAYMENT_MODE == "demo"))


@app.post("/api/checkout")
def api_checkout():
    if not csrf_valid():
        return jsonify(success=False, error="Your session expired. Refresh the page and try again."), 400

    data = request.get_json(silent=True) or {}
    product = get_product(data.get("product_id"))
    if not product:
        return jsonify(success=False, error="Please select a valid product."), 400

    name = " ".join(str(data.get("customer_name", "")).split())[:100]
    phone = normalise_phone(str(data.get("customer_phone", "")))[:20]
    email = str(data.get("customer_email", "")).strip().lower()[:120]
    delivery = str(data.get("delivery_method", ""))
    pep_store = str(data.get("pep_store", "")).strip()[:160]
    try:
        quantity = int(data.get("quantity", 1))
    except (TypeError, ValueError):
        quantity = 0

    if len(name) < 2:
        return jsonify(success=False, error="Enter your full name."), 400
    if not re.fullmatch(r"\+?\d{9,15}", phone):
        return jsonify(success=False, error="Enter a valid phone number, including the area code."), 400
    if not email_looks_valid(email):
        return jsonify(success=False, error="Enter a valid email address for order updates."), 400
    if delivery not in SHIPPING:
        return jsonify(success=False, error="Choose a delivery method."), 400
    if delivery == "PAXI Pep" and len(pep_store) < 3:
        return jsonify(success=False, error="Enter the PAXI Pep collection point you want to use."), 400
    if quantity < 1 or quantity > 5:
        return jsonify(success=False, error="Quantity must be between 1 and 5."), 400

    # Live selling is deliberately locked until an adult-owned merchant
    # account, supplier dispatch agreement, and real courier connector exist.
    if PAYMENT_MODE not in ("demo", "payfast"):
        return jsonify(success=False, error="PAYMENT_MODE must be demo or payfast."), 503
    if PAYMENT_MODE != "demo":
        if not LIVE_CHECKOUT_ENABLED:
            return jsonify(success=False, error="Live checkout is locked. Complete the adult-owned merchant and fulfilment setup first."), 503
        is_payfast_sandbox = os.getenv("PAYFAST_SANDBOX", "true").lower() == "true"
        if not is_payfast_sandbox and not SUPPLIER_FULFILMENT_ENABLED:
            return jsonify(success=False, error="Live orders are locked until a supplier agrees to dispatch each product directly to your customer."), 503
        if delivery == "Takealot Delivery":
            return jsonify(success=False, error="Takealot delivery is not connected to an approved supplier/courier integration in this build."), 503
        if not is_payfast_sandbox and not PAXI_LIVE_ADAPTER_IMPLEMENTED:
            return jsonify(success=False, error="Real PAXI booking is not connected yet. This checkout cannot accept live money until PAXI approves access and its API adapter is implemented."), 503

    shipping = SHIPPING[delivery]
    total = product["price"] * quantity + shipping["price"]
    reference = uuid.uuid4().hex[:14].upper()
    with db_connect() as conn:
        conn.execute(
            """INSERT INTO orders (
                reference, customer_name, customer_phone, customer_email,
                product_id, product_name, unit_price, quantity, delivery_method,
                shipping_price, shipping_eta, pep_store, total_amount,
                payment_mode, payment_status, fulfilment_status, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', 'awaiting_payment', ?)""",
            (
                reference, name, phone, email, product["id"], product["name"],
                product["price"], quantity, delivery, shipping["price"],
                shipping["eta"], pep_store, total, PAYMENT_MODE, utc_now(),
            ),
        )
        order = conn.execute("SELECT * FROM orders WHERE reference=?", (reference,)).fetchone()

    if PAYMENT_MODE == "demo":
        return jsonify(
            success=True,
            mode="demo",
            reference=reference,
            total=total,
            payment_url=url_for("demo_payment", reference=reference),
            message="Demo order created. No real payment will be taken.",
        )

    try:
        fields = make_payfast_fields(order)
    except RuntimeError as exc:
        with db_connect() as conn:
            conn.execute("DELETE FROM orders WHERE reference=? AND payment_status='pending'", (reference,))
        return jsonify(success=False, error=str(exc)), 503

    return jsonify(
        success=True,
        mode="payfast",
        action=f"{payfast_base_url()}/eng/process",
        fields=fields,
        reference=reference,
    )


@app.get("/demo/pay/<reference>")
def demo_payment(reference: str):
    if PAYMENT_MODE != "demo":
        abort(404)
    with db_connect() as conn:
        order = conn.execute("SELECT * FROM orders WHERE reference=?", (reference,)).fetchone()
    if not order:
        abort(404)
    return render_template("demo_payment.html", order=order)


@app.post("/demo/pay/<reference>")
def complete_demo_payment(reference: str):
    if PAYMENT_MODE != "demo":
        abort(404)
    if not csrf_valid():
        abort(400)
    with db_connect() as conn:
        order = conn.execute("SELECT * FROM orders WHERE reference=?", (reference,)).fetchone()
        if not order:
            abort(404)
        if order["payment_status"] == "pending":
            conn.execute(
                "UPDATE orders SET payment_status='paid', paid_at=?, fulfilment_status='payment_received' WHERE reference=?",
                (utc_now(), reference),
            )
    process_paid_order(reference)
    return redirect(url_for("order_status", reference=reference))


@app.post("/payfast/notify")
def payfast_notify():
    if PAYMENT_MODE != "payfast":
        return "PayFast notifications are disabled", 404
    posted = {key: value for key, value in request.form.items()}
    valid, reason = verify_payfast_itn(posted)
    if not valid:
        logger.warning("Rejected PayFast ITN: %s", reason)
        return "Invalid ITN", 400

    reference = posted.get("m_payment_id", "")
    with db_connect() as conn:
        order = conn.execute("SELECT * FROM orders WHERE reference=?", (reference,)).fetchone()
        if not order:
            return "Unknown order", 404
        try:
            received_amount = Decimal(posted.get("amount_gross", "0")).quantize(Decimal("0.01"))
            expected_amount = Decimal(order["total_amount"]).quantize(Decimal("0.01"))
        except InvalidOperation:
            return "Invalid amount", 400
        if received_amount != expected_amount:
            logger.error("PayFast amount mismatch for %s: %s != %s", reference, received_amount, expected_amount)
            return "Amount mismatch", 400
        if order["payment_status"] != "paid":
            conn.execute(
                "UPDATE orders SET payment_status='paid', payfast_payment_id=?, paid_at=?, fulfilment_status='payment_received' WHERE reference=?",
                (posted.get("pf_payment_id", ""), utc_now(), reference),
            )
    process_paid_order(reference)
    return "OK", 200


@app.get("/payment/return/<reference>")
def payment_return(reference: str):
    return redirect(url_for("order_status", reference=reference))


@app.get("/payment/cancel/<reference>")
def payment_cancel(reference: str):
    with db_connect() as conn:
        conn.execute(
            "UPDATE orders SET payment_status='cancelled' WHERE reference=? AND payment_status='pending'",
            (reference,),
        )
    return redirect(url_for("order_status", reference=reference))


@app.get("/order/<reference>")
def order_status(reference: str):
    with db_connect() as conn:
        order = conn.execute("SELECT * FROM orders WHERE reference=?", (reference,)).fetchone()
    if not order:
        abort(404)
    return render_template("order_status.html", order=order)


@app.post("/chat")
def chat():
    if not csrf_valid():
        return jsonify(reply="Your session expired. Refresh the page and try again."), 400
    data = request.get_json(silent=True) or {}
    message = " ".join(str(data.get("message", "")).split())[:500]
    msg = message.lower()
    if not msg:
        reply = "Send me a question about products, prices, ordering or delivery."
    elif any(word in msg for word in ("price", "how much", "cost")):
        reply = "Current listed prices: RGB Strip Lights 2m R199; Phone / Controller Stand R149; Cable Management Clips 10pc R99; LED Desk Lamp R249. Delivery is R60 for PAXI or R80 for the Takealot option shown at checkout. This site is in demo mode until live fulfilment is approved."
    elif any(word in msg for word in ("delivery", "deliver", "shipping", "how long")):
        reply = "The listed estimates are PAXI Pep: 3–5 working days (R60), and Takealot delivery: 2–4 working days (R80). These are display estimates only until a real courier/supplier arrangement is connected."
    elif any(word in msg for word in ("order", "buy", "checkout", "how do i")):
        reply = "Choose a product, tap Buy Now, enter your details, choose delivery and continue. Demo checkout does not charge money or create a real parcel."
    elif any(word in msg for word in ("legit", "real", "safe", "trust")):
        reply = "GamingGearZA is a new storefront prototype. Payments and real parcel bookings are not live in this demo. Only pay when the site clearly shows a verified live PayFast checkout and a confirmed fulfilment arrangement."
    elif any(word in msg for word in ("paxi", "tracking", "parcel")):
        reply = "Real PAXI booking requires approved PAXI API access. A reference starting with DEMO-PAXI is only a test reference, not a valid PAXI tracking number."
    else:
        with db_connect() as conn:
            conn.execute("INSERT INTO chat_questions(message, created_at) VALUES (?, ?)", (message, utc_now()))
        reply = "Let me check that for you. I don't have a confirmed answer yet, so I've saved the question for the shop owner to review."
    return jsonify(reply=reply)


def admin_authenticated() -> bool:
    return session.get("admin_logged_in") is True


@app.route("/admin/login", methods=["GET", "POST"])
def admin_login():
    configured = os.getenv("ADMIN_PASSWORD", "").strip()
    if not configured:
        return render_template("admin_login.html", setup_error="Set ADMIN_PASSWORD in your .env file before using the dashboard."), 503
    error = ""
    if request.method == "POST":
        if not csrf_valid():
            error = "Session expired. Refresh and try again."
        else:
            supplied = request.form.get("password", "")
            # A werkzeug hash is supported, but plain env value is accepted for
            # simple local setup. Store secrets only in .env, never in source.
            matched = check_password_hash(configured, supplied) if configured.startswith(("scrypt:", "pbkdf2:")) else hmac.compare_digest(configured, supplied)
            if matched:
                session.clear()
                session["admin_logged_in"] = True
                get_csrf_token()
                return redirect(url_for("admin"))
            error = "Incorrect password."
    return render_template("admin_login.html", error=error, setup_error="")


@app.get("/admin/logout")
def admin_logout():
    session.clear()
    return redirect(url_for("admin_login"))


@app.get("/admin")
def admin():
    if not admin_authenticated():
        return redirect(url_for("admin_login"))
    with db_connect() as conn:
        orders = conn.execute("SELECT * FROM orders ORDER BY id DESC LIMIT 200").fetchall()
        stats = conn.execute(
            """SELECT
                COUNT(*) AS order_count,
                COALESCE(SUM(CASE WHEN payment_status='paid' AND payment_mode='payfast' THEN total_amount ELSE 0 END),0) AS live_revenue,
                COALESCE(SUM(CASE WHEN payment_status='paid' AND payment_mode='demo' THEN total_amount ELSE 0 END),0) AS demo_total,
                COALESCE(SUM(CASE WHEN payment_status='paid' THEN 1 ELSE 0 END),0) AS paid_count
               FROM orders"""
        ).fetchone()
        questions = conn.execute("SELECT * FROM chat_questions ORDER BY id DESC LIMIT 12").fetchall()
    return render_template(
        "admin.html", orders=orders, stats=stats, questions=questions,
        demo_mode=(PAYMENT_MODE == "demo"), paxi_mode=PAXI_MODE,
    )


@app.get("/health")
def health():
    return jsonify(status="ok", payment_mode=PAYMENT_MODE, paxi_mode=PAXI_MODE)


if __name__ == "__main__":
    # For local development only. Use a production WSGI server for deployment.
    app.run(host="127.0.0.1", port=int(os.getenv("PORT", "5000")), debug=False)
