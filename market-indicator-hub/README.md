# MarketPulse (`CC0308`)

A **Multi-Source Market Indicator Aggregation & Trend Forecasting Hub** that pulls public market data into SQLite, converts prices to **INR (`₹`)**, displays timestamps in **IST**, and delivers forecasts, correlations, and paper trading through a Flask web terminal.

## What It Tracks (14 Indicators)
- **Indices & Commodities:** `NIFTY50`, `GOLD`, `CRUDE_OIL`, `USD_INR`
- **NSE Stocks:** `HDFCBANK`, `ICICIBANK`, `RELIANCE`, `BHARTIARTL`, `LT`, `SBIN`, `INFY`, `AXISBANK`, `KOTAKBANK`, `M&M`
- **Sources:** `yfinance`, Finnhub API (live Gold quote), and Frankfurter API (`USD_INR`). USD assets are automatically converted to **INR (`₹`)**.

## Key Features
- **Terminal:** Interactive 1M / 3M / 6M / 1Y / ALL charts with 14-day Holt-Winters forecasts and 95% confidence bands.
- **Trade Desk:** Dedicated Buy/Sell paper trading dashboard with live order preview and quick quantity buttons.
- **Orders & Profile:** Real-time holdings value (`Qty × LTP`), P&L tracking, uploaded profile photos (stored in SQLite), and activity history.
- **Analytics & Governance:** Rolling correlations (30d/90d), Z-score outlier detection (`|z| > 3`), Markdown executive briefs, and Admin audit logs.
- **Exports:** One-click **CSV export** for trades and **`.md` download** for executive briefs.

## Folder Structure
```text
market-indicator-hub/
├── server.py            # Flask API & SQLite backend
├── web/index.html       # Web terminal UI (Chart.js)
├── src/
│   ├── ingest.py        # Fetch data from public APIs
│   ├── clean.py         # UTC alignment, imputation & outlier flags
│   ├── analyze.py       # Rolling correlations
│   ├── forecast.py      # 14-day Holt-Winters forecasts & briefs
│   └── aws_sync.py      # Optional AWS S3/DynamoDB sync
├── db/local_metrics.db  # SQLite database (auto-created)
└── requirements.txt