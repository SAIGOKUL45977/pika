# Pika — Activity Dashboard
#
# A read-only view over Pika's own memory/ files. Run it locally with:
#   streamlit run dashboard/app.py
# from the repo root, or deploy it to Streamlit Community Cloud
# pointed at this file — it only ever reads memory/*.json, never
# writes, and never touches your API keys or profile_config.py.

import sys
from pathlib import Path

import pandas as pd
import plotly.express as px
import streamlit as st

REPO_ROOT = Path(__file__).resolve().parent.parent
MEMORY_DIR = REPO_ROOT / "memory"
sys.path.insert(0, str(REPO_ROOT))
from dashboard.data import load_dashboard_collection

st.set_page_config(
    page_title="Pika Activity Dashboard",
    page_icon="⚡",
    layout="wide",
)


@st.cache_data(ttl=300)
def load_json(memory_directory, filename, key):
    return load_dashboard_collection(memory_directory, filename, key)


activity_runs, activity_error = load_json(MEMORY_DIR, 'activity_log.json', 'runs')
project_weeks, project_error = load_json(MEMORY_DIR, 'project_history.json', 'weeks')
seen_internships, seen_error = load_json(MEMORY_DIR, 'seen_internships.json', 'links')
for error in (activity_error, project_error, seen_error):
    if error:
        st.error(error)


st.title("⚡ Pika Activity Dashboard")
st.caption('A cached, read-only view of recorded Pika runs and confirmed deliveries. '
           'It does not measure applications submitted or projects completed.')

if not activity_runs:
    st.info(
        "No activity history yet. This dashboard reads `memory/activity_log.json`, "
        "which Pika starts writing from its next real Sunday run onward. "
        "Check back after that, or see the sections below for what data "
        "already exists."
    )
else:
    # ── Flatten activity_log.json into one row per (run, feature) ──
    rows = []
    for run in activity_runs:
        ts = run.get("timestamp")
        trigger = run.get("trigger", "unknown")
        for feature, result in run.get("features", {}).items():
            rows.append({
                "timestamp": ts,
                "trigger": trigger,
                "feature": feature,
                "found": result.get("found"),
                "new": result.get("new"),
                "delivered": result.get("delivered"),
                "channel": result.get("channel"),
                "status": result.get("status", "unknown"),
                "attempts": result.get("attempts", 1),
                "retry_count": result.get("retry_count", 0),
                "retry_reason": result.get("retry_reason", ""),
                "failure_reason": result.get("failure_reason", ""),
            })
    if not rows:
        st.info('Recorded runs contain no feature outcomes yet.')
    else:
        df = pd.DataFrame(rows)
        df["timestamp"] = pd.to_datetime(df["timestamp"], errors="coerce")

        # ── Top-line metrics ──
        total_runs = df["timestamp"].nunique()
        total_found = int(df["found"].fillna(0).sum())
        delivery_rate = df["delivered"].mean() * 100 if len(df) else 0
        last_run = df["timestamp"].max()

        c1, c2, c3, c4 = st.columns(4)
        c1.metric("Total runs logged", total_runs)
        c2.metric("Items found (all-time)", total_found)
        c3.metric("Delivery success rate", f"{delivery_rate:.0f}%")
        c4.metric("Last run", last_run.strftime("%d %b %Y") if pd.notna(last_run) else "—")

        st.divider()

        # ── Items found per feature over time ──
        st.subheader("What Pika found, per feature, over time")
        trend_df = df.dropna(subset=["found"])
        if not trend_df.empty:
            fig = px.line(
                trend_df.sort_values("timestamp"),
                x="timestamp", y="found", color="feature",
                markers=True,
                labels={"timestamp": "Run date", "found": "Items found"},
            )
            fig.update_layout(legend_title_text="Feature", height=420)
            st.plotly_chart(fig, use_container_width=True)
        else:
            st.caption("Not enough data yet to chart a trend.")

        # ── Delivery reliability ──
        st.subheader("Delivery reliability")
        col1, col2 = st.columns(2)
        with col1:
            channel_counts = df[df["delivered"] == True]["channel"].value_counts()
            if not channel_counts.empty:
                fig2 = px.pie(
                    names=channel_counts.index, values=channel_counts.values,
                    title="Successful deliveries by channel",
                    color=channel_counts.index,
                    color_discrete_map={"slack": "#4A154B", "telegram": "#229ED9"},
                )
                st.plotly_chart(fig2, use_container_width=True)
            else:
                st.caption("No successful deliveries logged yet.")
        with col2:
            by_feature_delivery = (
                df.groupby("feature")["delivered"].mean().mul(100).sort_values()
            )
            if not by_feature_delivery.empty:
                fig3 = px.bar(
                    x=by_feature_delivery.values, y=by_feature_delivery.index,
                    orientation="h",
                    labels={"x": "Delivery success rate (%)", "y": ""},
                    title="Delivery success rate by feature",
                )
                st.plotly_chart(fig3, use_container_width=True)

        st.divider()

        # ── Recent runs table ──
        st.subheader("Recent runs")
        recent = (
            df.sort_values("timestamp", ascending=False)
            .pivot_table(index=["timestamp", "trigger"], columns="feature", values="found", aggfunc="first")
            .reset_index()
            .head(10)
        )
        st.dataframe(recent, use_container_width=True, hide_index=True)

        st.subheader("Recent feature outcomes")
        outcomes = (
            df.sort_values("timestamp", ascending=False)[
                ["timestamp", "feature", "status", "attempts", "retry_count",
                 "retry_reason", "failure_reason"]
            ]
            .head(30)
        )
        st.dataframe(outcomes, use_container_width=True, hide_index=True)

st.divider()

# ── Project Generator history (independent of activity_log.json —
#    this file has existed since Feature 6 launched) ──
st.subheader("🧠 Weekly Project Generator history")
if project_weeks:
    pdf = pd.DataFrame(project_weeks)
    col1, col2 = st.columns(2)
    with col1:
        domain_counts = pdf["domain"].value_counts()
        fig4 = px.bar(
            x=domain_counts.values, y=domain_counts.index, orientation="h",
            labels={"x": "Weeks", "y": "Domain"},
            title="Project domains covered",
        )
        st.plotly_chart(fig4, use_container_width=True)
    with col2:
        st.dataframe(
            pdf.sort_values("week", ascending=False),
            use_container_width=True, hide_index=True,
        )
else:
    st.caption("No project history yet.")

st.divider()

# ── Internship dedup pool (seen_internships.json has no dates, so
#    this is just the current snapshot, not a trend) ──
st.subheader("🎯 Internship dedup pool")
st.metric("Internships currently tracked (last 200 max)", len(seen_internships))
st.caption(
    "This is a snapshot, not a history — `seen_internships.json` only keeps "
    "the most recent 200 links with no per-run dates. The chart above, once "
    "populated, tracks new-vs-already-seen counts per run instead."
)

st.divider()
st.caption("⚡ Pika — AI-assisted weekly reports. Recorded state from this repository.")
