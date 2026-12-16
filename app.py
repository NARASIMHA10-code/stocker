import os
import uuid
import sqlite3
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation

import boto3
from botocore.exceptions import ClientError
from flask import Flask, render_template, request, redirect, url_for, session, flash, abort
from werkzeug.security import generate_password_hash, check_password_hash
from dotenv import load_dotenv

load_dotenv()

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "change-this-secret-before-deployment")
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.getenv("COOKIE_SECURE", "false").lower() == "true",
)

DB_PATH = os.getenv("SQLITE_PATH", "stocker_local.db")
AWS_REGION = os.getenv("AWS_REGION", "ap-south-1")
USE_DYNAMODB = os.getenv("DYNAMODB_ENABLED", "false").lower() == "true"
SNS_TOPIC_ARN = os.getenv("SNS_TOPIC_ARN", "")

# Demo market data only. Prices are simulated and are not live exchange quotes.
STARTER_STOCKS = [
    {"symbol": "TCS", "name": "Tata Consultancy Services", "price": 3825.50, "change": 1.25, "sector": "IT"},
    {"symbol": "INFY", "name": "Infosys Limited", "price": 1642.20, "change": -0.48, "sector": "IT"},
    {"symbol": "RELIANCE", "name": "Reliance Industries", "price": 2910.75, "change": 0.82, "sector": "Energy"},
    {"symbol": "HDFCBANK", "name": "HDFC Bank", "price": 1734.10, "change": 0.34, "sector": "Banking"},
    {"symbol": "ICICIBANK", "name": "ICICI Bank", "price": 1288.65, "change": -0.22, "sector": "Banking"},
    {"symbol": "WIPRO", "name": "Wipro Limited", "price": 512.40, "change": 1.06, "sector": "IT"},
    {"symbol": "ITC", "name": "ITC Limited", "price": 468.30, "change": -0.15, "sector": "FMCG"},
    {"symbol": "BHARTIARTL", "name": "Bharti Airtel", "price": 1590.00, "change": 0.67, "sector": "Telecom"},
]

def local_connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn

def init_local_db():
    with local_connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS users (
            email TEXT PRIMARY KEY, name TEXT NOT NULL, password_hash TEXT NOT NULL,
            cash REAL NOT NULL DEFAULT 100000.0, created_at TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS stocks (
            symbol TEXT PRIMARY KEY, name TEXT NOT NULL, price REAL NOT NULL,
            change REAL NOT NULL, sector TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS portfolio (
            user_email TEXT NOT NULL, symbol TEXT NOT NULL, quantity INTEGER NOT NULL,
            PRIMARY KEY(user_email, symbol)
        );
        CREATE TABLE IF NOT EXISTS orders (
            order_id TEXT PRIMARY KEY, user_email TEXT NOT NULL, symbol TEXT NOT NULL,
            side TEXT NOT NULL, quantity INTEGER NOT NULL, price REAL NOT NULL,
            total REAL NOT NULL, created_at TEXT NOT NULL
        );
        """)
        count = conn.execute("SELECT COUNT(*) FROM stocks").fetchone()[0]
        if count == 0:
            conn.executemany(
                "INSERT INTO stocks VALUES (?, ?, ?, ?, ?)",
                [(s["symbol"], s["name"], s["price"], s["change"], s["sector"]) for s in STARTER_STOCKS],
            )

def dynamodb_tables():
    resource = boto3.resource("dynamodb", region_name=AWS_REGION)
    return {
        "users": resource.Table(os.getenv("USERS_TABLE", "StockerUsers")),
        "stocks": resource.Table(os.getenv("STOCKS_TABLE", "StockerStocks")),
        "portfolio": resource.Table(os.getenv("PORTFOLIO_TABLE", "StockerPortfolio")),
        "orders": resource.Table(os.getenv("ORDERS_TABLE", "StockerOrders")),
    }

def init_aws_data():
    tables = dynamodb_tables()
    for stock in STARTER_STOCKS:
        try:
            tables["stocks"].put_item(
                Item={**stock, "price": Decimal(str(stock["price"])), "change": Decimal(str(stock["change"]))},
                ConditionExpression="attribute_not_exists(symbol)"
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise

def notify_user(subject, message):
    if not SNS_TOPIC_ARN:
        return
    try:
        boto3.client("sns", region_name=AWS_REGION).publish(
            TopicArn=SNS_TOPIC_ARN, Subject=subject[:100], Message=message
        )
    except ClientError as exc:
        app.logger.warning("SNS notification failed: %s", exc)

def get_stocks():
    if USE_DYNAMODB:
        items = dynamodb_tables()["stocks"].scan().get("Items", [])
        return sorted(items, key=lambda x: x["symbol"])
    with local_connect() as conn:
        return [dict(r) for r in conn.execute("SELECT * FROM stocks ORDER BY symbol").fetchall()]

def get_stock(symbol):
    if USE_DYNAMODB:
        item = dynamodb_tables()["stocks"].get_item(Key={"symbol": symbol}).get("Item")
        return item
    with local_connect() as conn:
        row = conn.execute("SELECT * FROM stocks WHERE symbol=?", (symbol,)).fetchone()
        return dict(row) if row else None

def get_user(email):
    if USE_DYNAMODB:
        return dynamodb_tables()["users"].get_item(Key={"email": email}).get("Item")
    with local_connect() as conn:
        row = conn.execute("SELECT * FROM users WHERE email=?", (email,)).fetchone()
        return dict(row) if row else None

def create_user(name, email, password_hash):
    if USE_DYNAMODB:
        dynamodb_tables()["users"].put_item(
            Item={"email": email, "name": name, "password_hash": password_hash,
                  "cash": Decimal("100000"), "created_at": datetime.now(timezone.utc).isoformat()},
            ConditionExpression="attribute_not_exists(email)"
        )
    else:
        with local_connect() as conn:
            conn.execute(
                "INSERT INTO users(email,name,password_hash,cash,created_at) VALUES(?,?,?,?,?)",
                (email, name, password_hash, 100000.0, datetime.now(timezone.utc).isoformat())
            )

def get_cash(email):
    user = get_user(email)
    return float(user.get("cash", 0)) if user else 0.0

def update_cash(email, amount):
    if USE_DYNAMODB:
        tables = dynamodb_tables()
        tables["users"].update_item(
            Key={"email": email},
            UpdateExpression="SET cash = :cash",
            ExpressionAttributeValues={":cash": Decimal(str(round(amount, 2)))}
        )
    else:
        with local_connect() as conn:
            conn.execute("UPDATE users SET cash=? WHERE email=?", (round(amount, 2), email))

def get_portfolio(email):
    if USE_DYNAMODB:
        items = dynamodb_tables()["portfolio"].scan(
            FilterExpression="user_email = :email",
            ExpressionAttributeValues={":email": email}
        ).get("Items", [])
        return items
    with local_connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT user_email, symbol, quantity FROM portfolio WHERE user_email=? AND quantity > 0",
            (email,)
        ).fetchall()]

def get_quantity(email, symbol):
    if USE_DYNAMODB:
        item = dynamodb_tables()["portfolio"].get_item(Key={"user_email": email, "symbol": symbol}).get("Item")
        return int(item["quantity"]) if item else 0
    with local_connect() as conn:
        row = conn.execute("SELECT quantity FROM portfolio WHERE user_email=? AND symbol=?", (email, symbol)).fetchone()
        return int(row["quantity"]) if row else 0

def set_quantity(email, symbol, quantity):
    if USE_DYNAMODB:
        table = dynamodb_tables()["portfolio"]
        if quantity <= 0:
            table.delete_item(Key={"user_email": email, "symbol": symbol})
        else:
            table.put_item(Item={"user_email": email, "symbol": symbol, "quantity": quantity})
    else:
        with local_connect() as conn:
            if quantity <= 0:
                conn.execute("DELETE FROM portfolio WHERE user_email=? AND symbol=?", (email, symbol))
            else:
                conn.execute(
                    "INSERT INTO portfolio(user_email,symbol,quantity) VALUES(?,?,?) "
                    "ON CONFLICT(user_email,symbol) DO UPDATE SET quantity=excluded.quantity",
                    (email, symbol, quantity)
                )

def save_order(email, symbol, side, quantity, price):
    order = {
        "order_id": str(uuid.uuid4())[:12].upper(), "user_email": email,
        "symbol": symbol, "side": side, "quantity": quantity,
        "price": round(price, 2), "total": round(price * quantity, 2),
        "created_at": datetime.now(timezone.utc).isoformat()
    }
    if USE_DYNAMODB:
        item = {**order, "price": Decimal(str(order["price"])), "total": Decimal(str(order["total"]))}
        dynamodb_tables()["orders"].put_item(Item=item)
    else:
        with local_connect() as conn:
            conn.execute(
                "INSERT INTO orders VALUES(?,?,?,?,?,?,?,?)",
                (order["order_id"], email, symbol, side, quantity, order["price"],
                 order["total"], order["created_at"])
            )
    return order

def get_orders(email):
    if USE_DYNAMODB:
        items = dynamodb_tables()["orders"].scan(
            FilterExpression="user_email = :email",
            ExpressionAttributeValues={":email": email}
        ).get("Items", [])
        return sorted(items, key=lambda x: x["created_at"], reverse=True)
    with local_connect() as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM orders WHERE user_email=? ORDER BY created_at DESC", (email,)
        ).fetchall()]

def login_required(view):
    from functools import wraps
    @wraps(view)
    def wrapped(*args, **kwargs):
        if "email" not in session:
            flash("Please log in to continue.", "warning")
            return redirect(url_for("login"))
        return view(*args, **kwargs)
    return wrapped

@app.context_processor
def inject_globals():
    return {"current_user": get_user(session["email"]) if session.get("email") else None}

@app.route("/")
def index():
    if session.get("email"):
        return redirect(url_for("dashboard"))
    return render_template("landing.html")

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if not name or not email or len(password) < 8:
            flash("Enter your name, a valid email, and a password with at least 8 characters.", "danger")
            return render_template("register.html")
        if get_user(email):
            flash("An account with that email already exists.", "danger")
            return render_template("register.html")
        try:
            create_user(name, email, generate_password_hash(password))
        except (sqlite3.IntegrityError, ClientError):
            flash("Could not create account. Please try again.", "danger")
            return render_template("register.html")
        session.clear()
        session["email"] = email
        notify_user("Welcome to Stocker", f"Welcome {name}! Your Stocker demo account is ready.")
        flash("Account created. You have ₹1,00,000 in demo cash to practise with.", "success")
        return redirect(url_for("dashboard"))
    return render_template("register.html")

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = get_user(email)
        if not user or not check_password_hash(user["password_hash"], password):
            flash("Invalid email or password.", "danger")
            return render_template("login.html")
        session.clear()
        session["email"] = email
        return redirect(url_for("dashboard"))
    return render_template("login.html")

@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("index"))

@app.route("/dashboard")
@login_required
def dashboard():
    stocks = get_stocks()
    positions = get_portfolio(session["email"])
    enriched = []
    market_value = 0
    for p in positions:
        stock = get_stock(p["symbol"])
        if stock:
            value = float(stock["price"]) * int(p["quantity"])
            market_value += value
            enriched.append({**p, "stock": stock, "market_value": value})
    return render_template("dashboard.html", stocks=stocks[:5], positions=enriched,
                           cash=get_cash(session["email"]), market_value=market_value)

@app.route("/market")
@login_required
def market():
    q = request.args.get("q", "").strip().lower()
    stocks = get_stocks()
    if q:
        stocks = [s for s in stocks if q in s["symbol"].lower() or q in s["name"].lower() or q in s["sector"].lower()]
    return render_template("market.html", stocks=stocks, query=q)

@app.route("/trade/<symbol>", methods=["GET", "POST"])
@login_required
def trade(symbol):
    stock = get_stock(symbol.upper())
    if not stock:
        abort(404)
    if request.method == "POST":
        side = request.form.get("side", "").upper()
        try:
            quantity = int(request.form.get("quantity", "0"))
        except ValueError:
            quantity = 0
        price = float(stock["price"])
        if side not in ("BUY", "SELL") or quantity < 1 or quantity > 100000:
            flash("Choose BUY or SELL and enter a valid quantity.", "danger")
        elif side == "BUY":
            total = price * quantity
            cash = get_cash(session["email"])
            if total > cash:
                flash("Insufficient demo cash for this order.", "danger")
            else:
                update_cash(session["email"], cash - total)
                set_quantity(session["email"], symbol.upper(), get_quantity(session["email"], symbol.upper()) + quantity)
                order = save_order(session["email"], symbol.upper(), side, quantity, price)
                notify_user("Stocker order placed", f"{side} {quantity} {symbol.upper()} at ₹{price:.2f}. Order {order['order_id']}.")
                flash(f"Buy order placed: {quantity} shares of {symbol.upper()}.", "success")
                return redirect(url_for("orders"))
        else:
            held = get_quantity(session["email"], symbol.upper())
            if quantity > held:
                flash(f"You only own {held} shares of {symbol.upper()}.", "danger")
            else:
                update_cash(session["email"], get_cash(session["email"]) + price * quantity)
                set_quantity(session["email"], symbol.upper(), held - quantity)
                order = save_order(session["email"], symbol.upper(), side, quantity, price)
                notify_user("Stocker order placed", f"{side} {quantity} {symbol.upper()} at ₹{price:.2f}. Order {order['order_id']}.")
                flash(f"Sell order placed: {quantity} shares of {symbol.upper()}.", "success")
                return redirect(url_for("orders"))
    return render_template("trade.html", stock=stock, cash=get_cash(session["email"]),
                           owned=get_quantity(session["email"], symbol.upper()))

@app.route("/portfolio")
@login_required
def portfolio():
    positions = []
    total_value = 0
    for p in get_portfolio(session["email"]):
        stock = get_stock(p["symbol"])
        if stock:
            value = float(stock["price"]) * int(p["quantity"])
            total_value += value
            positions.append({"stock": stock, "quantity": int(p["quantity"]), "value": value})
    return render_template("portfolio.html", positions=positions, total_value=total_value,
                           cash=get_cash(session["email"]))

@app.route("/orders")
@login_required
def orders():
    return render_template("orders.html", orders=get_orders(session["email"]))

@app.errorhandler(404)
def not_found(_error):
    return render_template("404.html"), 404

@app.errorhandler(500)
def server_error(_error):
    return render_template("500.html"), 500

if USE_DYNAMODB:
    # DynamoDB tables must be created before starting the app. See README.md.
    init_aws_data()
else:
    init_local_db()

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.getenv("PORT", "5000")), debug=False)
