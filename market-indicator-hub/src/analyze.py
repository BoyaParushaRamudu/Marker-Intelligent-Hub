from datetime import datetime, timezone
from itertools import combinations
import pandas as pd
from storage import get_connection, init_db

WINDOWS = [30, 90]
LAGS = [0, 1, 3, 5, 7]


def load_timeseries_matrix() -> pd.DataFrame:
  conn = get_connection()
  df = pd.read_sql_query(
      """
        SELECT indicator_id, timestamp_utc, cleaned_value
        FROM market_timeseries
        ORDER BY timestamp_utc ASC
        """,
      conn,
  )
  conn.close()

  pivot = df.pivot(
      index="timestamp_utc", columns="indicator_id", values="cleaned_value"
  )
  pivot.index = pd.to_datetime(pivot.index, utc=True)
  pivot = pivot.sort_index().ffill().dropna()
  return pivot


def compute_and_store_correlations(pivot: pd.DataFrame):
  now_utc = datetime.now(timezone.utc).isoformat()
  run_id = datetime.now(timezone.utc).strftime("run_%Y%m%d_%H%M%S")
  indicators = list(pivot.columns)
  rows = []

  for window in WINDOWS:
    sub = pivot.tail(window)
    for ind_a, ind_b in combinations(indicators, 2):
      for lag in LAGS:
        shifted_b = sub[ind_b].shift(-lag)
        valid = pd.concat([sub[ind_a], shifted_b], axis=1).dropna()
        if len(valid) < 5:
          continue
        corr = valid.iloc[:, 0].corr(valid.iloc[:, 1])
        if pd.isna(corr):
          continue
        rows.append(
            (run_id, ind_a, ind_b, window, lag, round(float(corr), 4), now_utc)
        )

  conn = get_connection()
  conn.executemany(
      """
        INSERT INTO correlations (
            run_id, indicator_a, indicator_b, window_days,
            lag_days, pearson_corr, computed_at_utc
        ) VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
      rows,
  )
  conn.commit()
  conn.close()
  return run_id, rows


def print_summary(pivot: pd.DataFrame, rows: list):
  print("\n--- 30-Day Relative Changes (%) ---")
  for col in pivot.columns:
    if len(pivot) >= 31:
      latest = pivot[col].iloc[-1]
      prev_30 = pivot[col].iloc[-31]
      pct = ((latest - prev_30) / prev_30) * 100
      print(f"  {col:10s}: latest={latest:,.2f}  |  30d change={pct:+.2f}%")

  print("\n--- Sample 90-Day Correlations (Lag = 0) ---")
  for r in rows:
    _, ind_a, ind_b, window, lag, corr, _ = r
    if window == 90 and lag == 0:
      print(f"  {ind_a:10s} vs {ind_b:10s}: r = {corr:+.4f}")


def main():
  init_db()
  print("Loading cleaned time-series from SQLite...")
  pivot = load_timeseries_matrix()
  print(f"Aligned matrix: {len(pivot)} days x {len(pivot.columns)} indicators")

  run_id, rows = compute_and_store_correlations(pivot)
  print(
      f"[OK] Saved {len(rows)} correlation records to SQLite (run_id={run_id})"
  )
  print_summary(pivot, rows)


if __name__ == "__main__":
  main()