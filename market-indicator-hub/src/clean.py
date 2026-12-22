from pathlib import Path
import sqlite3
import numpy as np
import pandas as pd

BASE_DIR = Path(__file__).resolve().parent.parent
RAW_DIR = BASE_DIR / "data" / "raw"
CLEAN_DIR = BASE_DIR / "data" / "cleaned"
DB_PATH = BASE_DIR / "db" / "local_metrics.db"

CLEAN_DIR.mkdir(parents=True, exist_ok=True)
DB_PATH.parent.mkdir(parents=True, exist_ok=True)


def init_timeseries_table():
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS market_timeseries (
            indicator_id TEXT NOT NULL,
            timestamp_utc TEXT NOT NULL,
            raw_value REAL,
            cleaned_value REAL,
            is_imputed INTEGER DEFAULT 0,
            is_outlier INTEGER DEFAULT 0,
            PRIMARY KEY (indicator_id, timestamp_utc)
        )
        """
    )
    conn.commit()
    conn.close()


def clean_indicator_csv(csv_path: Path, conn: sqlite3.Connection):
    df = pd.read_csv(csv_path)
    if df.empty or "raw_value" not in df.columns or "timestamp_utc" not in df.columns:
        print(f"[SKIP] {csv_path.name}: missing required columns or empty.")
        return

    indicator_id = str(df["indicator_id"].iloc[0]).strip()
    df["timestamp_utc"] = pd.to_datetime(df["timestamp_utc"], errors="coerce")
    df["raw_value"] = pd.to_numeric(df["raw_value"], errors="coerce")
    df = df.dropna(subset=["timestamp_utc", "raw_value"]).sort_values("timestamp_utc")

    if df.empty:
        print(f"[SKIP] {indicator_id}: no valid numeric rows.")
        return

    # Deduplicate by date keeping last close
    df = df.drop_duplicates(subset=["timestamp_utc"], keep="last").set_index("timestamp_utc")

    # Align to daily UTC calendar frequency and forward-fill missing days (weekends/holidays)
    full_idx = pd.date_range(start=df.index.min(), end=df.index.max(), freq="D")
    df = df.reindex(full_idx)
    df.index.name = "timestamp_utc"
    df["indicator_id"] = indicator_id
    df["is_imputed"] = df["raw_value"].isna().astype(int)
    df["cleaned_value"] = df["raw_value"].ffill().bfill().astype(float)

    # Rolling 30-day Z-score outlier flagging (|z| > 3)
    rolling_mean = df["cleaned_value"].rolling(window=30, min_periods=5).mean()
    rolling_std = df["cleaned_value"].rolling(window=30, min_periods=5).std().replace(0, np.nan)
    z_scores = ((df["cleaned_value"] - rolling_mean) / rolling_std).abs()
    df["is_outlier"] = (z_scores > 3.0).fillna(False).astype(int)

    # Fill raw_value for imputed rows with cleaned_value for storage consistency if needed
    out = df.reset_index()
    out["timestamp_utc"] = out["timestamp_utc"].dt.strftime("%Y-%m-%d")
    out["raw_value"] = pd.to_numeric(out["raw_value"], errors="coerce").fillna(out["cleaned_value"]).round(4)
    out["cleaned_value"] = out["cleaned_value"].round(4)

    # Save cleaned CSV
    safe_name = indicator_id.replace("&", "_")
    clean_csv = CLEAN_DIR / f"{safe_name}_cleaned.csv"
    out[["timestamp_utc", "indicator_id", "raw_value", "cleaned_value", "is_imputed", "is_outlier"]].to_csv(
        clean_csv, index=False
    )

    # Save to SQLite
    rows = [
        (
            r.indicator_id,
            r.timestamp_utc,
            float(r.raw_value),
            float(r.cleaned_value),
            int(r.is_imputed),
            int(r.is_outlier),
        )
        for r in out.itertuples(index=False)
    ]
    conn.executemany(
        """
        INSERT OR REPLACE INTO market_timeseries
        (indicator_id, timestamp_utc, raw_value, cleaned_value, is_imputed, is_outlier)
        VALUES (?, ?, ?, ?, ?, ?)
        """,
        rows,
    )
    print(
        f"[OK] {indicator_id}: {len(out)} daily rows | "
        f"imputed={int(out['is_imputed'].sum())}, outliers={int(out['is_outlier'].sum())} -> {clean_csv.name}"
    )


if __name__ == "__main__":
    print("Cleaning and harmonising indicators to UTC daily frequency...")
    init_timeseries_table()
    conn = sqlite3.connect(DB_PATH)
    csv_files = sorted(RAW_DIR.glob("*_raw.csv"))
    for csv_path in csv_files:
        try:
            clean_indicator_csv(csv_path, conn)
        except Exception as exc:
            print(f"[ERROR] Failed cleaning {csv_path.name}: {exc}")
    conn.commit()
    conn.close()
    print("Cleaning complete. Data saved to SQLite (market_timeseries).")