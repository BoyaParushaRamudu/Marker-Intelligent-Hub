from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
import warnings

import numpy as np
import pandas as pd
from statsmodels.tsa.holtwinters import ExponentialSmoothing

warnings.filterwarnings("ignore")

BASE_DIR = Path(__file__).resolve().parent.parent
DB_PATH = BASE_DIR / "db" / "local_metrics.db"
BRIEF_DIR = BASE_DIR / "data" / "briefs"
BRIEF_DIR.mkdir(parents=True, exist_ok=True)

FORECAST_DAYS = 14


def init_forecasts_table():
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS forecasts (
            indicator_id TEXT NOT NULL,
            forecast_date_utc TEXT NOT NULL,
            predicted_value REAL NOT NULL,
            lower_bound REAL NOT NULL,
            upper_bound REAL NOT NULL,
            model_name TEXT DEFAULT 'Holt-Winters',
            run_id TEXT,
            PRIMARY KEY (indicator_id, forecast_date_utc)
        )
        """
    )
    conn.commit()
    conn.close()


def run_forecasts():
    init_forecasts_table()
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row

    indicators = [r["indicator_id"] for r in conn.execute("SELECT indicator_id FROM indicators").fetchall()]
    run_id = f"fc_{datetime.now(timezone.utc).strftime('%Y%m%d_%H%M%S')}"
    brief_lines = [
        f"# MarketPulse Executive Brief ({datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M UTC')})",
        "",
        f"Run ID: `{run_id}` | Horizon: **{FORECAST_DAYS} days** | Model: **Holt-Winters (Additive Trend)**",
        "",
        "| Indicator | Latest | Day 14 Forecast | 95% Lower | 95% Upper |",
        "| :--- | ---: | ---: | ---: | ---: |",
    ]

    print(f"Generating {FORECAST_DAYS}-day forecasts using Holt-Winters (Additive Trend)...")

    for ind_id in indicators:
        rows = conn.execute(
            """
            SELECT timestamp_utc, cleaned_value
            FROM market_timeseries
            WHERE indicator_id = ?
            ORDER BY timestamp_utc ASC
            """,
            (ind_id,),
        ).fetchall()

        if not rows:
            print(f"[SKIP] {ind_id}: no cleaned rows found.")
            continue

        df = pd.DataFrame([dict(r) for r in rows])
        df["timestamp_utc"] = pd.to_datetime(df["timestamp_utc"], errors="coerce")
        df["cleaned_value"] = pd.to_numeric(df["cleaned_value"], errors="coerce")
        df = df.dropna(subset=["timestamp_utc", "cleaned_value"]).sort_values("timestamp_utc")

        # Strict float64 numpy array prevents statsmodels object-dtype ValueError
        y = df["cleaned_value"].to_numpy(dtype=np.float64)
        if len(y) < 20:
            print(f"[SKIP] {ind_id}: not enough numeric points ({len(y)}).")
            continue

        try:
            model = ExponentialSmoothing(
                y,
                trend="add",
                seasonal=None,
                initialization_method="estimated",
            ).fit(optimized=True)

            fc = np.asarray(model.forecast(FORECAST_DAYS), dtype=np.float64)
            residuals = y - np.asarray(model.fittedvalues, dtype=np.float64)
            sigma = float(np.nanstd(residuals)) if np.nanstd(residuals) > 0 else float(np.nanstd(y) * 0.02)

            last_date = df["timestamp_utc"].iloc[-1]
            fc_rows = []
            for h in range(1, FORECAST_DAYS + 1):
                fc_date = (last_date + timedelta(days=h)).strftime("%Y-%m-%d")
                pred = float(fc[h - 1])
                margin = 1.96 * sigma * np.sqrt(h)
                low = pred - margin
                high = pred + margin
                fc_rows.append((ind_id, fc_date, round(pred, 4), round(low, 4), round(high, 4), "Holt-Winters", run_id))

            conn.executemany(
                """
                INSERT OR REPLACE INTO forecasts
                (indicator_id, forecast_date_utc, predicted_value, lower_bound, upper_bound, model_name, run_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                fc_rows,
            )

            latest_val = float(y[-1])
            d14_pred, d14_low, d14_high = fc_rows[-1][2], fc_rows[-1][3], fc_rows[-1][4]
            print(f"[OK] {ind_id:<10}: Day 14 = {d14_pred:,.2f} (95% band: {d14_low:,.2f} to {d14_high:,.2f})")
            brief_lines.append(
                f"| **{ind_id}** | {latest_val:,.2f} | {d14_pred:,.2f} | {d14_low:,.2f} | {d14_high:,.2f} |"
            )
        except Exception as exc:
            print(f"[ERROR] {ind_id} forecast failed: {exc}")

    conn.commit()
    conn.close()

    brief_path = BRIEF_DIR / f"brief_{run_id}.md"
    brief_path.write_text("\n".join(brief_lines), encoding="utf-8")
    print(f"[OK] Executive brief saved -> {brief_path}")
    print("Forecasting complete.")


if __name__ == "__main__":
    run_forecasts()