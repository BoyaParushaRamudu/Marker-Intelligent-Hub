from pathlib import Path
import sqlite3
import pandas as pd
import requests
import yfinance as yf

BASE_DIR = Path(__file__).resolve().parent.parent
RAW_DIR = BASE_DIR / "data" / "raw"
DB_PATH = BASE_DIR / "db" / "local_metrics.db"

RAW_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH.parent.mkdir(parents=True, exist_ok=True)

# Yahoo Finance tickers (original 3 + Top 10 NSE Nifty 50 stocks)
YF_INDICATORS = [
    ("NIFTY50", "^NSEI", "Nifty 50 Index", "Points", "Yahoo Finance", "NSE benchmark index daily close via yfinance"),
    ("CRUDE_OIL", "CL=F", "WTI Crude Oil Futures", "USD/bbl", "Yahoo Finance", "NYMEX futures daily close via yfinance"),
    ("GOLD", "GC=F", "Gold Futures", "USD/oz", "Yahoo Finance", "COMEX futures daily close via yfinance"),
    ("HDFCBANK", "HDFCBANK.NS", "HDFC Bank Ltd", "INR", "Yahoo Finance", "NSE daily close via yfinance"),
    ("ICICIBANK", "ICICIBANK.NS", "ICICI Bank Ltd", "INR", "Yahoo Finance", "NSE daily close via yfinance"),
    ("RELIANCE", "RELIANCE.NS", "Reliance Industries Ltd", "INR", "Yahoo Finance", "NSE daily close via yfinance"),
    ("BHARTIARTL", "BHARTIARTL.NS", "Bharti Airtel Ltd", "INR", "Yahoo Finance", "NSE daily close via yfinance"),
    ("LT", "LT.NS", "Larsen & Toubro Ltd", "INR", "Yahoo Finance", "NSE daily close via yfinance"),
    ("SBIN", "SBIN.NS", "State Bank of India", "INR", "Yahoo Finance", "NSE daily close via yfinance"),
    ("INFY", "INFY.NS", "Infosys Ltd", "INR", "Yahoo Finance", "NSE daily close via yfinance"),
    ("AXISBANK", "AXISBANK.NS", "Axis Bank Ltd", "INR", "Yahoo Finance", "NSE daily close via yfinance"),
    ("KOTAKBANK", "KOTAKBANK.NS", "Kotak Mahindra Bank Ltd", "INR", "Yahoo Finance", "NSE daily close via yfinance"),
    ("M&M", "M&M.NS", "Mahindra & Mahindra Ltd", "INR", "Yahoo Finance", "NSE daily close via yfinance"),
]

# Frankfurter API indicator
FX_INDICATOR = ("USD_INR", "USD/INR Exchange Rate", "INR", "Frankfurter API v2", "Central bank reference rate via api.frankfurter.dev")


def init_indicators_table():
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS indicators (
            indicator_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            unit TEXT NOT NULL,
            source_name TEXT NOT NULL,
            reliability_note TEXT
        )
        """
    )
    for ind_id, _, name, unit, source, note in YF_INDICATORS:
        conn.execute(
            """
            INSERT OR REPLACE INTO indicators (indicator_id, name, unit, source_name, reliability_note)
            VALUES (?, ?, ?, ?, ?)
            """,
            (ind_id, name, unit, source, note),
        )
    ind_id, name, unit, source, note = FX_INDICATOR
    conn.execute(
        """
        INSERT OR REPLACE INTO indicators (indicator_id, name, unit, source_name, reliability_note)
        VALUES (?, ?, ?, ?, ?)
        """,
        (ind_id, name, unit, source, note),
    )
    conn.commit()
    conn.close()


def fetch_yfinance_history(period: str = "2y"):
    for ind_id, ticker, *_ in YF_INDICATORS:
        try:
            df = yf.download(ticker, period=period, interval="1d", progress=False)
            if df.empty:
                print(f"[WARN] No data returned for {ind_id} ({ticker})")
                continue
            if isinstance(df.columns, pd.MultiIndex):
                df.columns = df.columns.get_level_values(0)
            out = pd.DataFrame({
                "timestamp_utc": pd.to_datetime(df.index).tz_localize(None).strftime("%Y-%m-%d"),
                "indicator_id": ind_id,
                "raw_value": df["Close"].astype(float).round(4),
            }).dropna()
            csv_path = RAW_DIR / f"{ind_id.replace('&', '_')}_raw.csv"
            out.to_csv(csv_path, index=False)
            print(f"[OK] {ind_id} ({ticker}) -> {len(out)} rows saved to {csv_path.name}")
        except Exception as exc:
            print(f"[ERROR] Failed {ind_id} ({ticker}): {exc}")


def fetch_frankfurter_usd_inr():
    try:
        url = "https://api.frankfurter.dev/v1/2024-01-01..?base=USD&symbols=INR"
        resp = requests.get(url, timeout=15)
        resp.raise_for_status()
        rates = resp.json().get("rates", {})
        rows = [
            {"timestamp_utc": dt, "indicator_id": "USD_INR", "raw_value": float(val["INR"])}
            for dt, val in sorted(rates.items())
            if "INR" in val
        ]
        out = pd.DataFrame(rows)
        csv_path = RAW_DIR / "USD_INR_raw.csv"
        out.to_csv(csv_path, index=False)
        print(f"[OK] USD_INR (Frankfurter) -> {len(out)} rows saved to {csv_path.name}")
    except Exception as exc:
        print(f"[ERROR] Failed USD_INR: {exc}")


if __name__ == "__main__":
    print("Initializing indicators metadata...")
    init_indicators_table()
    print("Fetching Yahoo Finance data for 13 indicators...")
    fetch_yfinance_history(period="2y")
    print("Fetching USD/INR from Frankfurter API...")
    fetch_frankfurter_usd_inr()
    print("Ingestion complete!")