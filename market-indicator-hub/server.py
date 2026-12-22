from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import time

from flask import Flask, jsonify, request, send_from_directory
import requests
import yfinance as yf

BASE_DIR = Path(__file__).resolve().parent
WEB_DIR = BASE_DIR / "web"
DB_PATH = BASE_DIR / "db" / "local_metrics.db"
BRIEF_DIR = BASE_DIR / "data" / "briefs"

FINNHUB_API_KEY = os.getenv("FINNHUB_API_KEY", "")
FINNHUB_BASE = "https://finnhub.io/api/v1"

FINNHUB_MAP = {
    "GOLD": "OANDA:XAU_USD",
}

YF_MAP = {
    "NIFTY50": "^NSEI",
    "CRUDE_OIL": "CL=F",
    "GOLD": "GC=F",
    "USD_INR": "INR=X",
    # Top 10 Nifty 50 Stocks (NSE)
    "HDFCBANK": "HDFCBANK.NS",
    "ICICIBANK": "ICICIBANK.NS",
    "RELIANCE": "RELIANCE.NS",
    "BHARTIARTL": "BHARTIARTL.NS",
    "LT": "LT.NS",
    "SBIN": "SBIN.NS",
    "INFY": "INFY.NS",
    "AXISBANK": "AXISBANK.NS",
    "KOTAKBANK": "KOTAKBANK.NS",
    "M&M": "M&M.NS",
}

# Assets originally quoted in USD that must be converted to INR
USD_ASSETS = {"GOLD", "CRUDE_OIL"}

_live_cache = {"ts": 0, "data": []}

app = Flask(__name__, static_folder=str(WEB_DIR), static_url_path="")


def get_connection():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def get_usd_inr_rate(conn=None) -> float:
    # Prefer live cached USD_INR quote if available
    for q in _live_cache.get("data", []):
        if q.get("indicator_id") == "USD_INR" and q.get("price"):
            return float(q["price"])

    close_after = False
    if conn is None:
        conn = get_connection()
        close_after = True

    row = conn.execute(
        "SELECT cleaned_value FROM market_timeseries WHERE indicator_id = 'USD_INR' ORDER BY timestamp_utc DESC LIMIT 1"
    ).fetchone()
    if close_after:
        conn.close()
    return float(row["cleaned_value"]) if row else 92.46


def to_inr(indicator_id: str, value: float, usd_inr: float) -> float:
    if indicator_id in USD_ASSETS:
        return value * usd_inr
    return value


def unit_in_inr(indicator_id: str, original_unit: str) -> str:
    if indicator_id == "GOLD":
        return "INR / oz"
    if indicator_id == "CRUDE_OIL":
        return "INR / bbl"
    if indicator_id == "USD_INR":
        return "INR"
    return "INR" if original_unit.upper() in {"USD", "INR", "RS"} else original_unit


def hash_password(password: str, salt: str | None = None) -> str:
    salt = salt or secrets.token_hex(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000)
    return salt + "$" + dk.hex()


def verify_password(password: str, stored: str) -> bool:
    try:
        normalized = stored.replace(chr(92) + "$", "$")
        salt, expected_hex = normalized.split("$", 1)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 100_000)
        return secrets.compare_digest(dk.hex(), expected_hex)
    except Exception:
        return False


def init_db_extras():
    conn = get_connection()
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS users (
            username TEXT PRIMARY KEY,
            full_name TEXT NOT NULL,
            password_hash TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'analyst',
            created_at_utc TEXT NOT NULL,
            avatar_data TEXT
        );
        CREATE TABLE IF NOT EXISTS audit_logs (
            timestamp_utc TEXT NOT NULL,
            username TEXT NOT NULL,
            action TEXT NOT NULL,
            details TEXT
        );
        CREATE TABLE IF NOT EXISTS paper_orders (
            order_id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            indicator_id TEXT NOT NULL,
            side TEXT NOT NULL,
            quantity REAL NOT NULL,
            price REAL NOT NULL,
            created_at_utc TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS price_alerts (
            alert_id INTEGER PRIMARY KEY AUTOINCREMENT,
            username TEXT NOT NULL,
            indicator_id TEXT NOT NULL,
            condition TEXT NOT NULL,
            target_price REAL NOT NULL,
            created_at_utc TEXT NOT NULL
        );
        """
    )
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
    if "avatar_data" not in cols:
        conn.execute("ALTER TABLE users ADD COLUMN avatar_data TEXT")

    existing = conn.execute("SELECT password_hash FROM users WHERE username = 'admin'").fetchone()
    if not existing:
        conn.execute(
            "INSERT INTO users (username, full_name, password_hash, role, created_at_utc) VALUES (?, ?, ?, ?, ?)",
            ("admin", "Admin Analyst", hash_password("admin123"), "admin", datetime.now(timezone.utc).isoformat()),
        )
    elif not verify_password("admin123", existing["password_hash"]):
        conn.execute(
            "UPDATE users SET password_hash = ?, role = 'admin' WHERE username = 'admin'",
            (hash_password("admin123"),),
        )
    conn.commit()
    conn.close()


def log_action(username: str, action: str, details: str = ""):
    conn = get_connection()
    conn.execute(
        "INSERT INTO audit_logs (timestamp_utc, username, action, details) VALUES (?, ?, ?, ?)",
        (datetime.now(timezone.utc).isoformat(), username, action, details),
    )
    conn.commit()
    conn.close()


def compute_portfolio(conn, username: str):
    usd_inr = get_usd_inr_rate(conn)
    orders = conn.execute(
        "SELECT indicator_id, side, quantity, price FROM paper_orders WHERE username = ? ORDER BY order_id ASC",
        (username,),
    ).fetchall()

    latest_prices = {}
    for r in conn.execute("SELECT indicator_id FROM indicators").fetchall():
        sym = r["indicator_id"]
        row = conn.execute(
            "SELECT cleaned_value FROM market_timeseries WHERE indicator_id = ? ORDER BY timestamp_utc DESC LIMIT 1",
            (sym,),
        ).fetchone()
        if row:
            latest_prices[sym] = to_inr(sym, float(row["cleaned_value"]), usd_inr)

    for q in _live_cache.get("data", []):
        latest_prices[q["indicator_id"]] = float(q["price"])

    holdings = {}
    for o in orders:
        sym = o["indicator_id"]
        qty = float(o["quantity"])
        price = float(o["price"])
        if sym not in holdings:
            holdings[sym] = {"qty": 0.0, "cost": 0.0}
        if o["side"] == "BUY":
            holdings[sym]["qty"] += qty
            holdings[sym]["cost"] += qty * price
        elif o["side"] == "SELL" and holdings[sym]["qty"] > 0:
            avg_cost = holdings[sym]["cost"] / holdings[sym]["qty"]
            sold = min(qty, holdings[sym]["qty"])
            holdings[sym]["qty"] -= sold
            holdings[sym]["cost"] -= sold * avg_cost

    result = []
    total_invested = 0.0
    total_current = 0.0
    for sym, h in holdings.items():
        if h["qty"] <= 0.0001:
            continue
        avg_buy = h["cost"] / h["qty"]
        ltp = latest_prices.get(sym, avg_buy)
        invested = h["cost"]
        current_val = h["qty"] * ltp
        pnl = current_val - invested
        pnl_pct = (pnl / invested) * 100 if invested else 0.0
        total_invested += invested
        total_current += current_val
        result.append({
            "indicator_id": sym,
            "qty": round(h["qty"], 2),
            "avg_buy": round(avg_buy, 2),
            "ltp": round(ltp, 2),
            "invested": round(invested, 2),
            "current_value": round(current_val, 2),
            "pnl": round(pnl, 2),
            "pnl_pct": round(pnl_pct, 2),
        })

    return result, {
        "total_invested": round(total_invested, 2),
        "total_current": round(total_current, 2),
        "total_pnl": round(total_current - total_invested, 2),
    }


# ---- Frontend ----
@app.route("/")
def serve_index():
    return send_from_directory(WEB_DIR, "index.html")


# ---- Auth ----
@app.route("/api/register", methods=["POST"])
def register():
    data = request.get_json(force=True) or {}
    username = (data.get("username") or "").strip().lower()
    password = (data.get("password") or "").strip()
    full_name = (data.get("full_name") or username).strip()
    if not username or len(password) < 4:
        return jsonify({"detail": "Username required and password must be at least 4 characters."}), 400

    conn = get_connection()
    if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone():
        conn.close()
        return jsonify({"detail": "Username already exists."}), 409

    conn.execute(
        "INSERT INTO users (username, full_name, password_hash, role, created_at_utc) VALUES (?, ?, ?, 'analyst', ?)",
        (username, full_name, hash_password(password), datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    conn.close()
    log_action(username, "REGISTER", f"Account created for {full_name}")
    return jsonify({"message": "Account created! Please sign in."})


@app.route("/api/login", methods=["POST"])
def login():
    data = request.get_json(force=True) or {}
    username = (data.get("username") or "").strip().lower()
    password = (data.get("password") or "").strip()

    conn = get_connection()
    user = conn.execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if not user:
        conn.close()
        print(f"[LOGIN FAIL] Username not found: '{username}'")
        return jsonify({"detail": "Invalid username or password."}), 401

    if not verify_password(password, user["password_hash"]):
        conn.close()
        print(f"[LOGIN FAIL] Wrong password for user: '{username}'")
        return jsonify({"detail": "Invalid username or password."}), 401

    if (chr(92) + "$") in user["password_hash"]:
        conn.execute(
            "UPDATE users SET password_hash = ? WHERE username = ?",
            (user["password_hash"].replace(chr(92) + "$", "$"), username),
        )
        conn.commit()

    avatar_data = user["avatar_data"] if "avatar_data" in user.keys() else None
    conn.close()
    log_action(username, "LOGIN", "Signed in to MarketPulse Terminal")
    return jsonify({
        "username": user["username"],
        "full_name": user["full_name"],
        "role": user["role"],
        "avatar_data": avatar_data,
    })


# ---- User Profile, Avatar & Personal History ----
@app.route("/api/profile/<username>", methods=["GET"])
def get_user_profile(username):
    uname = username.strip().lower()
    conn = get_connection()
    user = conn.execute(
        "SELECT username, full_name, role, created_at_utc, avatar_data FROM users WHERE username = ?",
        (uname,),
    ).fetchone()
    if not user:
        conn.close()
        return jsonify({"detail": "User not found."}), 404

    orders = conn.execute(
        "SELECT * FROM paper_orders WHERE username = ? ORDER BY order_id DESC",
        (uname,),
    ).fetchall()
    alerts = conn.execute(
        "SELECT * FROM price_alerts WHERE username = ? ORDER BY alert_id DESC",
        (uname,),
    ).fetchall()
    activity = conn.execute(
        "SELECT timestamp_utc, action, details FROM audit_logs WHERE username = ? ORDER BY rowid DESC LIMIT 50",
        (uname,),
    ).fetchall()
    holdings, pf_summary = compute_portfolio(conn, uname)
    conn.close()

    order_list = [dict(o) for o in orders]
    buy_orders = [o for o in order_list if o["side"] == "BUY"]
    sell_orders = [o for o in order_list if o["side"] == "SELL"]
    buy_value = sum(float(o["quantity"]) * float(o["price"]) for o in buy_orders)
    sell_value = sum(float(o["quantity"]) * float(o["price"]) for o in sell_orders)

    return jsonify({
        "user": dict(user),
        "stats": {
            "total_orders": len(order_list),
            "buy_count": len(buy_orders),
            "sell_count": len(sell_orders),
            "buy_value": round(buy_value, 2),
            "sell_value": round(sell_value, 2),
            "alert_count": len(alerts),
            "holding_value": pf_summary["total_current"],
            "holding_invested": pf_summary["total_invested"],
            "holding_pnl": pf_summary["total_pnl"],
        },
        "holdings": holdings,
        "orders": order_list,
        "alerts": [dict(a) for a in alerts],
        "activity": [dict(a) for a in activity],
    })


@app.route("/api/profile/<username>/avatar", methods=["POST"])
def update_user_avatar(username):
    uname = username.strip().lower()
    data = request.get_json(force=True) or {}
    avatar_data = data.get("avatar_data")

    if avatar_data is not None:
        if not isinstance(avatar_data, str) or not avatar_data.startswith("data:image/"):
            return jsonify({"detail": "Invalid image format."}), 400
        if len(avatar_data) > 2_000_000:
            return jsonify({"detail": "Image is too large. Please keep it under ~1.5 MB."}), 400

    conn = get_connection()
    user = conn.execute("SELECT 1 FROM users WHERE username = ?", (uname,)).fetchone()
    if not user:
        conn.close()
        return jsonify({"detail": "User not found."}), 404

    conn.execute("UPDATE users SET avatar_data = ? WHERE username = ?", (avatar_data, uname))
    conn.commit()
    conn.close()

    action_text = "Profile photo removed" if avatar_data is None else "Profile photo updated"
    log_action(uname, "AVATAR_UPDATE", action_text)
    return jsonify({"message": action_text, "avatar_data": avatar_data})


# ---- Market Data (All Converted to INR) ----
@app.route("/api/market/summary", methods=["GET"])
def market_summary():
    conn = get_connection()
    usd_inr = get_usd_inr_rate(conn)
    indicators = conn.execute("SELECT * FROM indicators").fetchall()
    result = []
    for ind in indicators:
        sym = ind["indicator_id"]
        rows = conn.execute(
            """
            SELECT timestamp_utc, cleaned_value
            FROM market_timeseries
            WHERE indicator_id = ?
            ORDER BY timestamp_utc DESC
            LIMIT 32
            """,
            (sym,),
        ).fetchall()
        if not rows:
            continue
        latest_raw = float(rows[0]["cleaned_value"])
        prev_day_raw = float(rows[1]["cleaned_value"]) if len(rows) > 1 else latest_raw
        prev_month_raw = float(rows[-1]["cleaned_value"])

        latest = to_inr(sym, latest_raw, usd_inr)
        day_chg = ((latest_raw - prev_day_raw) / prev_day_raw) * 100 if prev_day_raw else 0.0
        month_chg = ((latest_raw - prev_month_raw) / prev_month_raw) * 100 if prev_month_raw else 0.0

        result.append({
            "indicator_id": sym,
            "name": ind["name"],
            "unit": unit_in_inr(sym, ind["unit"]),
            "currency": "INR",
            "source_name": ind["source_name"],
            "reliability_note": ind["reliability_note"] + (" (Converted to INR)" if sym in USD_ASSETS else ""),
            "latest": round(latest, 2),
            "day_change_pct": round(day_chg, 2),
            "month_change_pct": round(month_chg, 2),
        })
    conn.close()
    return jsonify(result)


@app.route("/api/market/series/<path:indicator_id>", methods=["GET"])
def market_series(indicator_id):
    days = int(request.args.get("days", 90))
    conn = get_connection()
    usd_inr = get_usd_inr_rate(conn)
    history = conn.execute(
        """
        SELECT timestamp_utc, cleaned_value
        FROM market_timeseries
        WHERE indicator_id = ?
        ORDER BY timestamp_utc DESC
        LIMIT ?
        """,
        (indicator_id, days),
    ).fetchall()
    forecast = conn.execute(
        """
        SELECT forecast_date_utc, predicted_value, lower_bound, upper_bound
        FROM forecasts
        WHERE indicator_id = ?
        ORDER BY forecast_date_utc ASC
        """,
        (indicator_id,),
    ).fetchall()
    conn.close()

    hist_out = []
    for r in reversed(history):
        hist_out.append({
            "timestamp_utc": r["timestamp_utc"],
            "cleaned_value": round(to_inr(indicator_id, float(r["cleaned_value"]), usd_inr), 2),
        })

    fc_out = []
    for f in forecast:
        fc_out.append({
            "forecast_date_utc": f["forecast_date_utc"],
            "predicted_value": round(to_inr(indicator_id, float(f["predicted_value"]), usd_inr), 2),
            "lower_bound": round(to_inr(indicator_id, float(f["lower_bound"]), usd_inr), 2),
            "upper_bound": round(to_inr(indicator_id, float(f["upper_bound"]), usd_inr), 2),
        })

    return jsonify({"history": hist_out, "forecast": fc_out})


@app.route("/api/live", methods=["GET"])
def get_live_quotes():
    now = time.time()
    if now - _live_cache["ts"] < 60 and _live_cache["data"]:
        return jsonify(_live_cache["data"])

    raw_quotes = []
    yf_tickers = list(YF_MAP.values())
    try:
        df = yf.download(
            yf_tickers,
            period="2d",
            interval="1d",
            progress=False,
            group_by="ticker",
            threads=True,
        )
        for name, ticker in YF_MAP.items():
            try:
                sub = df[ticker]["Close"].dropna()
                if len(sub) >= 1:
                    price = float(sub.iloc[-1])
                    prev = float(sub.iloc[-2]) if len(sub) >= 2 else price
                    chg = ((price - prev) / prev) * 100 if prev else 0.0
                    raw_quotes.append({
                        "indicator_id": name,
                        "price": price,
                        "change_pct": round(chg, 2),
                        "source": "yfinance",
                    })
            except Exception:
                pass
    except Exception:
        pass

    if FINNHUB_API_KEY and "GOLD" in FINNHUB_MAP:
        try:
            r = requests.get(
                f"{FINNHUB_BASE}/quote",
                params={"symbol": FINNHUB_MAP["GOLD"]},
                headers={"X-Finnhub-Token": FINNHUB_API_KEY},
                timeout=3,
            )
            d = r.json()
            if r.ok and d.get("c"):
                for q in raw_quotes:
                    if q["indicator_id"] == "GOLD":
                        q["price"] = float(d["c"])
                        q["change_pct"] = round(float(d.get("dp") or 0.0), 2)
                        q["source"] = "Finnhub"
        except Exception:
            pass

    # Find USD_INR rate to convert USD assets to INR
    usd_inr = None
    for q in raw_quotes:
        if q["indicator_id"] == "USD_INR":
            usd_inr = float(q["price"])
            break
    if usd_inr is None:
        usd_inr = get_usd_inr_rate()

    quotes_inr = []
    for q in raw_quotes:
        sym = q["indicator_id"]
        quotes_inr.append({
            "indicator_id": sym,
            "price": round(to_inr(sym, float(q["price"]), usd_inr), 2),
            "currency": "INR",
            "change_pct": q["change_pct"],
            "source": q["source"],
        })

    if quotes_inr:
        _live_cache["ts"] = now
        _live_cache["data"] = quotes_inr
    return jsonify(_live_cache["data"])


@app.route("/api/finnhub/quote/<symbol>", methods=["GET"])
def get_finnhub_quote(symbol):
    if not FINNHUB_API_KEY:
        return jsonify({"error": "FINNHUB_API_KEY is not set"}), 500
    resp = requests.get(
        f"{FINNHUB_BASE}/quote",
        params={"symbol": symbol.upper()},
        headers={"X-Finnhub-Token": FINNHUB_API_KEY},
        timeout=5,
    )
    return jsonify(resp.json()), resp.status_code


# ---- Analytics, Briefs & Outliers ----
@app.route("/api/correlations", methods=["GET"])
def get_correlations():
    window = int(request.args.get("window", 90))
    conn = get_connection()
    rows = conn.execute(
        """
        SELECT indicator_a, indicator_b, window_days, lag_days, pearson_corr
        FROM correlations
        WHERE window_days = ?
        ORDER BY rowid DESC
        """,
        (window,),
    ).fetchall()
    conn.close()

    seen = set()
    unique_rows = []
    for r in rows:
        a, b, lag = r["indicator_a"], r["indicator_b"], int(r["lag_days"])
        if a == b:
            continue
        pair_key = (tuple(sorted((a, b))), lag)
        if pair_key in seen:
            continue
        seen.add(pair_key)
        unique_rows.append(dict(r))

    unique_rows.sort(key=lambda x: abs(float(x["pearson_corr"])), reverse=True)
    return jsonify(unique_rows)


@app.route("/api/brief/latest", methods=["GET"])
def get_latest_brief():
    briefs = sorted(BRIEF_DIR.glob("brief_*.md"), reverse=True)
    if not briefs:
        return jsonify({"filename": None, "content": "No executive brief generated yet."})
    return jsonify({
        "filename": briefs[0].name,
        "content": briefs[0].read_text(encoding="utf-8"),
    })


@app.route("/api/outliers", methods=["GET"])
def get_outliers():
    conn = get_connection()
    usd_inr = get_usd_inr_rate(conn)
    rows = conn.execute(
        """
        SELECT indicator_id, timestamp_utc, raw_value, cleaned_value
        FROM market_timeseries
        WHERE is_outlier = 1
        ORDER BY timestamp_utc DESC
        LIMIT 30
        """
    ).fetchall()
    conn.close()

    out = []
    for r in rows:
        sym = r["indicator_id"]
        out.append({
            "indicator_id": sym,
            "timestamp_utc": r["timestamp_utc"],
            "raw_value": round(to_inr(sym, float(r["raw_value"]), usd_inr), 2),
            "cleaned_value": round(to_inr(sym, float(r["cleaned_value"]), usd_inr), 2),
        })
    return jsonify(out)


# ---- Paper Orders, Portfolio & Alerts ----
@app.route("/api/orders", methods=["POST"])
def place_order():
    data = request.get_json(force=True) or {}
    username = (data.get("username") or "admin").strip().lower()
    indicator_id = data.get("indicator_id")
    side = (data.get("side") or "BUY").upper()
    quantity = float(data.get("quantity") or 0)
    price = float(data.get("price") or 0)
    if not indicator_id or quantity <= 0 or price <= 0:
        return jsonify({"detail": "Invalid order parameters."}), 400

    conn = get_connection()
    conn.execute(
        "INSERT INTO paper_orders (username, indicator_id, side, quantity, price, created_at_utc) VALUES (?, ?, ?, ?, ?, ?)",
        (username, indicator_id, side, quantity, price, datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    conn.close()
    log_action(username, "PAPER_ORDER", f"{side} {quantity} {indicator_id} @ INR {price:,.2f}")
    return jsonify({"message": f"{side} order placed: {quantity} {indicator_id} @ INR {price:,.2f}"})


@app.route("/api/orders/<username>", methods=["GET"])
def list_orders(username):
    uname = username.strip().lower()
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM paper_orders WHERE username = ? ORDER BY order_id DESC LIMIT 50",
        (uname,),
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route("/api/portfolio/<username>", methods=["GET"])
def get_portfolio(username):
    uname = username.strip().lower()
    conn = get_connection()
    holdings, summary = compute_portfolio(conn, uname)
    conn.close()
    return jsonify({"holdings": holdings, "summary": summary})


@app.route("/api/alerts", methods=["POST"])
def create_alert():
    data = request.get_json(force=True) or {}
    username = (data.get("username") or "admin").strip().lower()
    indicator_id = data.get("indicator_id")
    condition = data.get("condition", "ABOVE")
    target_price = float(data.get("target_price") or 0)
    conn = get_connection()
    conn.execute(
        "INSERT INTO price_alerts (username, indicator_id, condition, target_price, created_at_utc) VALUES (?, ?, ?, ?, ?)",
        (username, indicator_id, condition, target_price, datetime.now(timezone.utc).isoformat()),
    )
    conn.commit()
    conn.close()
    log_action(username, "PRICE_ALERT", f"{indicator_id} {condition} INR {target_price:,.2f}")
    return jsonify({"message": f"Alert saved: {indicator_id} {condition} INR {target_price:,.2f}"})


@app.route("/api/alerts/<username>", methods=["GET"])
def list_alerts(username):
    uname = username.strip().lower()
    conn = get_connection()
    rows = conn.execute(
        "SELECT * FROM price_alerts WHERE username = ? ORDER BY alert_id DESC LIMIT 50",
        (uname,),
    ).fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


# ---- Admin Audit & Pipeline Refresh ----
@app.route("/api/admin/audit", methods=["GET"])
def get_audit():
    conn = get_connection()
    rows = conn.execute("SELECT * FROM audit_logs ORDER BY rowid DESC LIMIT 100").fetchall()
    conn.close()
    return jsonify([dict(r) for r in rows])


@app.route("/api/admin/refresh", methods=["POST"])
def refresh_pipeline():
    data = request.get_json(force=True) or {}
    username = (data.get("username") or "admin").strip().lower()
    logs = []
    for script in ["ingest.py", "clean.py", "analyze.py", "forecast.py"]:
        res = subprocess.run([sys.executable, f"src/{script}"], capture_output=True, text=True)
        if res.returncode != 0:
            log_action(username, "PIPELINE_FAILED", f"{script}: {res.stderr[:120]}")
            return jsonify({"status": "error", "step": script, "output": res.stderr}), 500
        logs.append(f"{script}: OK")
    log_action(username, "PIPELINE_REFRESH", "Completed full data & forecast refresh")
    return jsonify({"status": "ok", "logs": logs})


if __name__ == "__main__":
    init_db_extras()
    app.run(host="127.0.0.1", port=5000, debug=True, threaded=True)