import sqlite3
from pathlib import Path

DB_PATH = Path("db/local_metrics.db")


def get_connection():
  DB_PATH.parent.mkdir(parents=True, exist_ok=True)
  conn = sqlite3.connect(DB_PATH)
  conn.row_factory = sqlite3.Row
  return conn


def init_db():
  conn = get_connection()
  cursor = conn.cursor()

  # 1. Metadata & Source Registry
  cursor.execute("""
        CREATE TABLE IF NOT EXISTS indicators (
            indicator_id TEXT PRIMARY KEY,
            name TEXT NOT NULL,
            source_name TEXT NOT NULL,
            original_frequency TEXT,
            unit TEXT,
            reliability_note TEXT,
            last_updated_utc TEXT
        )
    """)

  # 2. Cleaned & Harmonised UTC Time-Series
  cursor.execute("""
        CREATE TABLE IF NOT EXISTS market_timeseries (
            indicator_id TEXT NOT NULL,
            timestamp_utc TEXT NOT NULL,
            raw_value REAL,
            cleaned_value REAL NOT NULL,
            is_imputed INTEGER DEFAULT 0,
            is_outlier INTEGER DEFAULT 0,
            PRIMARY KEY (indicator_id, timestamp_utc),
            FOREIGN KEY (indicator_id) REFERENCES indicators(indicator_id)
        )
    """)

  # 3. Cross-Indicator Correlations & Lag Effects
  cursor.execute("""
        CREATE TABLE IF NOT EXISTS correlations (
            run_id TEXT NOT NULL,
            indicator_a TEXT NOT NULL,
            indicator_b TEXT NOT NULL,
            window_days INTEGER NOT NULL,
            lag_days INTEGER DEFAULT 0,
            pearson_corr REAL,
            computed_at_utc TEXT,
            PRIMARY KEY (run_id, indicator_a, indicator_b, window_days, lag_days)
        )
    """)

  # 4. Baseline Trend Forecasts & Uncertainty Bounds
  cursor.execute("""
        CREATE TABLE IF NOT EXISTS forecasts (
            run_id TEXT NOT NULL,
            indicator_id TEXT NOT NULL,
            forecast_date_utc TEXT NOT NULL,
            predicted_value REAL NOT NULL,
            lower_bound REAL,
            upper_bound REAL,
            model_name TEXT,
            created_at_utc TEXT,
            PRIMARY KEY (run_id, indicator_id, forecast_date_utc)
        )
    """)

  conn.commit()
  conn.close()
  print(f"Database initialised successfully at {DB_PATH}")


if __name__ == "__main__":
  init_db()