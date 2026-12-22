from pathlib import Path
import sqlite3
import subprocess
import sys
import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

# Add src/ to Python path so we can import auth and storage
sys.path.append(str(Path(__file__).parent / "src"))
from auth import authenticate, create_user, init_auth_tables, log_action
from storage import init_db

DB_PATH = Path("db/local_metrics.db")
BRIEF_DIR = Path("data/briefs")

st.set_page_config(
    page_title="Market Indicator Intelligence Hub",
    page_icon="📊",
    layout="wide",
    initial_sidebar_state="expanded",
)

# Subtle professional styling
st.markdown(
    """
    <style>
    .block-container { padding-top: 1.5rem; }
    div[data-testid="stMetric"] {
        background-color: rgba(128, 128, 128, 0.08);
        border: 1px solid rgba(128, 128, 128, 0.2);
        padding: 14px 16px;
        border-radius: 10px;
    }
    </style>
    """,
    unsafe_allow_html=True,
)


def load_table(query: str) -> pd.DataFrame:
  conn = sqlite3.connect(DB_PATH)
  df = pd.read_sql_query(query, conn)
  conn.close()
  return df


def run_pipeline_script(script_name: str) -> tuple[bool, str]:
  result = subprocess.run(
      [sys.executable, f"src/{script_name}"],
      capture_output=True,
      text=True,
  )
  return result.returncode == 0, (result.stdout + "\n" + result.stderr).strip()


def show_login_page():
  col_l, col_mid, col_r = st.columns([1, 1.4, 1])
  with col_mid:
    st.markdown("## 📊 Market Indicator Intelligence Hub")
    st.caption(
        "Multi-Source Aggregation, Correlation & Trend Forecasting Platform"
    )
    st.divider()

    tab_login, tab_register = st.tabs(["🔐 Sign In", "📝 Create Account"])

    with tab_login:
      with st.form("login_form"):
        username = st.text_input("Username", placeholder="e.g. admin")
        password = st.text_input("Password", type="password")
        submitted = st.form_submit_button("Sign In", width="stretch")
        if submitted:
          user = authenticate(username, password)
          if user:
            st.session_state["user"] = user
            st.rerun()
          else:
            st.error("Invalid username or password.")

      st.info(
          "**Demo Admin Account:** username `admin` | password `admin123`"
      )

    with tab_register:
      with st.form("register_form"):
        new_name = st.text_input(
            "Full Name", placeholder="e.g. Akubathini Karthik"
        )
        new_user = st.text_input("Username", placeholder="choose a username")
        new_pwd = st.text_input("Password", type="password")
        reg_sub = st.form_submit_button(
            "Create Analyst Account", width="stretch"
        )
        if reg_sub:
          ok, msg = create_user(new_user, new_name, new_pwd, role="analyst")
          if ok:
            st.success(msg)
          else:
            st.error(msg)


def show_dashboard(user: dict):
  # Sidebar Navigation
  st.sidebar.markdown(f"### 👤 {user['full_name']}")
  st.sidebar.caption(
      f"Role: **{user['role'].upper()}** | User: `{user['username']}`"
  )
  st.sidebar.divider()

  pages = [
      "🏠 Executive Overview",
      "📈 Cleaned Trends & Outliers",
      "🔗 Correlations & Lag Effects",
      "🔮 Forecasts & Reports",
      "🚨 Alerts & Data Quality",
  ]
  if user["role"] == "admin":
    pages.append("⚙️ Admin & Pipeline Control")

  page = st.sidebar.radio("Navigation", pages)
  st.sidebar.divider()
  if st.sidebar.button("🚪 Sign Out", width="stretch"):
    log_action(user["username"], "LOGOUT", "User signed out")
    del st.session_state["user"]
    st.rerun()

  # Load data
  indicators_df = load_table("SELECT * FROM indicators ORDER BY indicator_id")
  ts_df = load_table(
      "SELECT * FROM market_timeseries ORDER BY timestamp_utc ASC"
  )
  corr_df = load_table(
      "SELECT * FROM correlations WHERE run_id = (SELECT MAX(run_id) FROM correlations)"
  )
  fc_df = load_table(
      "SELECT * FROM forecasts WHERE run_id = (SELECT MAX(run_id) FROM forecasts) ORDER BY forecast_date_utc ASC"
  )

  ts_df["timestamp_utc"] = pd.to_datetime(ts_df["timestamp_utc"])
  if not fc_df.empty:
    fc_df["forecast_date_utc"] = pd.to_datetime(fc_df["forecast_date_utc"])

  # --- PAGE 1: EXECUTIVE OVERVIEW ---
  if page == "🏠 Executive Overview":
    st.title("Executive Market Overview")
    st.caption(
        "Localhost SQLite Engine · Ready for AWS EC2 / S3 / DynamoDB / IAM"
    )

    cols = st.columns(len(indicators_df))
    for i, row in enumerate(indicators_df.itertuples(index=False)):
      sub = ts_df[ts_df["indicator_id"] == row.indicator_id].sort_values(
          "timestamp_utc"
      )
      latest = sub["cleaned_value"].iloc[-1]
      prev_30 = (
          sub["cleaned_value"].iloc[-31]
          if len(sub) >= 31
          else sub["cleaned_value"].iloc[0]
      )
      pct = ((latest - prev_30) / prev_30) * 100
      cols[i].metric(
          label=f"{row.indicator_id} ({row.unit})",
          value=f"{latest:,.2f}",
          delta=f"{pct:+.2f}% (30d)",
      )

    st.divider()
    st.subheader("Normalised Comparison (Base = 100, Last 90 Days)")
    pivot = (
        ts_df.pivot(
            index="timestamp_utc", columns="indicator_id", values="cleaned_value"
        )
        .tail(90)
        .ffill()
    )
    norm_pivot = (pivot / pivot.iloc[0]) * 100
    fig_comp = px.line(
        norm_pivot,
        labels={
            "value": "Indexed Value (Start = 100)",
            "timestamp_utc": "Date (UTC)",
        },
    )
    fig_comp.update_layout(height=420, hovermode="x unified")
    st.plotly_chart(fig_comp, width="stretch")

  # --- PAGE 2: CLEANED TRENDS & OUTLIERS ---
  elif page == "📈 Cleaned Trends & Outliers":
    st.title("Cleaned & Harmonised Time-Series")
    selected_ind = st.selectbox(
        "Select Indicator", indicators_df["indicator_id"].tolist()
    )
    sub = ts_df[ts_df["indicator_id"] == selected_ind].copy()
    sub["MA_30"] = sub["cleaned_value"].rolling(30).mean()

    c1, c2 = st.columns(2)
    show_outliers = c1.checkbox("Highlight Outliers (|z| > 3)", True)
    show_imputed = c2.checkbox(
        "Highlight Imputed Points (Weekends/Holidays)", False
    )

    fig = go.Figure()
    fig.add_trace(
        go.Scatter(
            x=sub["timestamp_utc"],
            y=sub["cleaned_value"],
            name="Cleaned Value",
            line=dict(color="#1f77b4", width=2),
        )
    )
    fig.add_trace(
        go.Scatter(
            x=sub["timestamp_utc"],
            y=sub["MA_30"],
            name="30-Day Moving Avg",
            line=dict(color="#ff7f0e", width=1.8, dash="dash"),
        )
    )
    if show_outliers:
      out_pts = sub[sub["is_outlier"] == 1]
      fig.add_trace(
          go.Scatter(
              x=out_pts["timestamp_utc"],
              y=out_pts["cleaned_value"],
              mode="markers",
              name="Outliers",
              marker=dict(color="red", size=8, symbol="x"),
          )
      )
    if show_imputed:
      imp_pts = sub[sub["is_imputed"] == 1]
      fig.add_trace(
          go.Scatter(
              x=imp_pts["timestamp_utc"],
              y=imp_pts["cleaned_value"],
              mode="markers",
              name="Imputed",
              marker=dict(color="gray", size=4, opacity=0.6),
          )
      )
    fig.update_layout(height=460, hovermode="x unified")
    st.plotly_chart(fig, width="stretch")

    csv_data = sub.to_csv(index=False).encode("utf-8")
    if st.download_button(
        "⬇️ Download Cleaned CSV",
        csv_data,
        file_name=f"{selected_ind}_cleaned.csv",
        mime="text/csv",
    ):
      log_action(user["username"], "EXPORT_CSV", f"Downloaded {selected_ind}")

  # --- PAGE 3: CORRELATIONS & LAG ---
  elif page == "🔗 Correlations & Lag Effects":
    st.title("Cross-Indicator Correlations & Lag Analysis")
    window = st.radio("Rolling Window (Days)", [30, 90], horizontal=True)

    w_df = corr_df[(corr_df["window_days"] == window) & (corr_df["lag_days"] == 0)]
    inds = sorted(indicators_df["indicator_id"].tolist())
    matrix = pd.DataFrame(1.0, index=inds, columns=inds)
    for row in w_df.itertuples(index=False):
      matrix.loc[row.indicator_a, row.indicator_b] = row.pearson_corr
      matrix.loc[row.indicator_b, row.indicator_a] = row.pearson_corr

    fig_hm = px.imshow(
        matrix,
        text_auto=".2f",
        color_continuous_scale="RdBu_r",
        zmin=-1,
        zmax=1,
        title=f"{window}-Day Pearson Correlation Matrix (Lag = 0)",
    )
    st.plotly_chart(fig_hm, width="stretch")

    st.divider()
    pairs = (
        corr_df[corr_df["window_days"] == window][["indicator_a", "indicator_b"]]
        .drop_duplicates()
        .apply(lambda r: f"{r['indicator_a']} vs {r['indicator_b']}", axis=1)
        .tolist()
    )
    selected_pair = st.selectbox("Select Pair for Lag Analysis", pairs)
    ind_a, ind_b = selected_pair.split(" vs ")
    lag_df = corr_df[
        (corr_df["window_days"] == window)
        & (corr_df["indicator_a"] == ind_a)
        & (corr_df["indicator_b"] == ind_b)
    ].sort_values("lag_days")

    fig_lag = px.bar(
        lag_df,
        x="lag_days",
        y="pearson_corr",
        text="pearson_corr",
        title=f"Lag Effect: {ind_a} leading {ind_b} ({window}-day window)",
    )
    fig_lag.update_yaxes(range=[-1.05, 1.05])
    st.plotly_chart(fig_lag, width="stretch")

  # --- PAGE 4: FORECASTS & REPORTS ---
  elif page == "🔮 Forecasts & Reports":
    st.title("14-Day Baseline Forecasts & Executive Brief")
    fc_ind = st.selectbox(
        "Select Indicator", indicators_df["indicator_id"].tolist()
    )
    hist = ts_df[ts_df["indicator_id"] == fc_ind].tail(90)
    pred = fc_df[fc_df["indicator_id"] == fc_ind].copy()

    fig_fc = go.Figure()
    fig_fc.add_trace(
        go.Scatter(
            x=hist["timestamp_utc"],
            y=hist["cleaned_value"],
            name="Historical (90d)",
            line=dict(color="#1f77b4", width=2),
        )
    )
    fig_fc.add_trace(
        go.Scatter(
            x=pred["forecast_date_utc"],
            y=pred["upper_bound"],
            mode="lines",
            line=dict(width=0),
            showlegend=False,
        )
    )
    fig_fc.add_trace(
        go.Scatter(
            x=pred["forecast_date_utc"],
            y=pred["lower_bound"],
            mode="lines",
            line=dict(width=0),
            fill="tonexty",
            fillcolor="rgba(255, 127, 14, 0.2)",
            name="95% Confidence Band",
        )
    )
    fig_fc.add_trace(
        go.Scatter(
            x=pred["forecast_date_utc"],
            y=pred["predicted_value"],
            name="Forecast",
            line=dict(color="#ff7f0e", width=2.5, dash="dash"),
        )
    )
    fig_fc.update_layout(height=440, hovermode="x unified")
    st.plotly_chart(fig_fc, width="stretch")

    st.divider()
    briefs = sorted(BRIEF_DIR.glob("brief_*.md"), reverse=True)
    if briefs:
      brief_text = briefs[0].read_text(encoding="utf-8")
      st.download_button(
          "⬇️ Download Executive Brief (.md)",
          brief_text.encode("utf-8"),
          file_name=briefs[0].name,
          mime="text/markdown",
      )
      st.markdown(brief_text)

  # --- PAGE 5: ALERTS & DATA QUALITY ---
  elif page == "🚨 Alerts & Data Quality":
    st.title("Anomaly Alerts & Source Reliability")
    outliers = ts_df[ts_df["is_outlier"] == 1].sort_values(
        "timestamp_utc", ascending=False
    )
    st.warning(
        f"Detected **{len(outliers)}** statistical outlier events (|z| > 3)."
    )
    st.dataframe(
        outliers[
            ["indicator_id", "timestamp_utc", "raw_value", "cleaned_value"]
        ],
        width="stretch",
        hide_index=True,
    )

    st.divider()
    st.subheader("Registered Sources & Governance Notes")
    st.dataframe(indicators_df, width="stretch", hide_index=True)

  # --- PAGE 6: ADMIN & PIPELINE CONTROL ---
  elif page == "⚙️ Admin & Pipeline Control" and user["role"] == "admin":
    st.title("Admin Control Centre")
    st.subheader("One-Click Data Pipeline Runner")
    if st.button(
        "🚀 Refresh Full Pipeline (Ingest → Clean → Analyze → Forecast)"
    ):
      log_action(user["username"], "RUN_PIPELINE", "Triggered full refresh")
      with st.status("Running pipeline...", expanded=True) as status:
        for step in ["ingest.py", "clean.py", "analyze.py", "forecast.py"]:
          st.write(f"Running `src/{step}`...")
          ok, out = run_pipeline_script(step)
          if not ok:
            st.error(f"Failed at {step}:\n{out}")
            status.update(label="Pipeline failed", state="error")
            break
          st.success(f"`{step}` completed.")
        else:
          status.update(label="All pipeline stages completed!", state="complete")
          st.cache_data.clear()

    st.divider()
    col_u, col_a = st.columns(2)
    with col_u:
      st.subheader("Registered Users")
      users_df = load_table(
          "SELECT username, full_name, role, created_at_utc FROM users"
      )
      st.dataframe(users_df, width="stretch", hide_index=True)
    with col_a:
      st.subheader("Recent Audit Logs")
      logs_df = load_table(
          "SELECT timestamp_utc, username, action, details FROM audit_logs ORDER BY log_id DESC LIMIT 25"
      )
      st.dataframe(logs_df, width="stretch", hide_index=True)


def main():
  init_db()
  init_auth_tables()

  if "user" not in st.session_state:
    show_login_page()
  else:
    show_dashboard(st.session_state["user"])


if __name__ == "__main__":
  main()