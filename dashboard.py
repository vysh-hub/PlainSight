import os
import re
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

import pandas as pd
import requests
import streamlit as st
from dotenv import load_dotenv

# ---------------- CONFIG ----------------
load_dotenv(Path(__file__).resolve().parent / ".env")
PAGE_SIZE = 50
# A sleeping Render service takes about a minute to answer its first request.
CONNECT_TIMEOUT, READ_TIMEOUT = 10, 90

st.set_page_config(
    page_title="PlainSight Dashboard",
    layout="wide",
)

def setting(name, default=""):
    """Read from Streamlit Secrets, or else from the environment or .env."""
    try:
        value = st.secrets[name]
    except (KeyError, FileNotFoundError):  # not set, or no secrets file at all
        value = os.getenv(name)
    return str(value or default).strip()

API_URL = setting("PLAINSIGHT_API_URL", "http://127.0.0.1:8000").rstrip("/")

# ---------------- HELPERS ----------------
def api_get(path, **params):
    token = setting("PLAINSIGHT_API_TOKEN")
    response = requests.get(
        API_URL + path,
        params=params,
        headers={"Authorization": f"Bearer {token}".encode()} if token else {},
        timeout=(CONNECT_TIMEOUT, READ_TIMEOUT),
    )
    response.raise_for_status()
    return response.json()

def risk_emoji(level):
    return {
        "Low": "🟢",
        "Medium": "🟡",
        "High": "🔴"
    }.get(level, "⚪")

def plain(text):
    """Escape Markdown: summaries come from websites and must not add links or images."""
    return re.sub(r"([\\`*_{}\[\]()<>#+\-.!|~$:&@])", r"\\\1", str(text))

def when(timestamp):
    return datetime.fromisoformat(timestamp).strftime("%d %b %Y, %H:%M UTC")

def change_label(changed):
    return {True: "Changed", False: "Unchanged"}.get(changed, "First save")

def score(item):
    return f'{item["policy_risk_score"]}/10' if item["type"] == "policy" else "—"

# ---------------- HEADER ----------------
st.title("PlainSight")
st.caption("Your Privacy Risk Dashboard")

st.markdown("---")

# ---------------- FILTERS ----------------
f1, f2, f3, f4 = st.columns([2, 2, 1, 1], vertical_alignment="bottom")
kind = f1.selectbox("Type", ["All", "Policy", "Cookie"])
risk = f2.selectbox("Risk", ["All", "High", "Medium", "Low"])
page = f3.number_input("Page", min_value=1, max_value=200, value=1)
f4.button("Refresh", width="stretch")  # any click reruns the page and reloads the data

filters = {}
if kind != "All":
    filters["type"] = kind.lower()
if risk != "All":
    filters["risk_level"] = risk

# ---------------- DATA ----------------
if urlsplit(API_URL).scheme != "https" and urlsplit(API_URL).hostname not in {"localhost", "127.0.0.1"}:
    st.error("PLAINSIGHT_API_URL must start with https://, so the token and your history stay private.")
    st.stop()

try:
    with st.spinner("Loading your history. A sleeping backend can take about a minute to wake up."):
        stats = api_get("/stats")
        history = api_get("/analyses", limit=PAGE_SIZE, offset=(page - 1) * PAGE_SIZE, **filters)
except requests.HTTPError as err:
    if err.response.status_code == 401:
        st.error("The backend rejected this dashboard's token. Check PLAINSIGHT_API_TOKEN in its settings.")
    elif err.response.status_code == 503 and "Database unavailable" in err.response.text:
        st.error("Your history is unavailable because the database is down. Analysis in the extension still works.")
    elif err.response.status_code in {502, 503, 504}:
        st.warning("The backend is starting up. Wait a moment, then press Refresh.")
    else:
        st.error(f"The PlainSight backend returned an error ({err.response.status_code}).")
    st.stop()
except requests.Timeout:
    st.warning("The backend took too long to answer. It may still be waking up: press Refresh.")
    st.stop()
except requests.RequestException:
    st.error(f"Cannot reach the PlainSight backend at {API_URL}. Start it, then press Refresh.")
    st.stop()

items = history["items"]

# ---------------- OVERVIEW CARDS ----------------
def both(level):
    return stats["policy"][level] + stats["cookie"][level]

def split(level):
    return f'Policy: {stats["policy"][level]}, cookie: {stats["cookie"][level]}'

c1, c2, c3, c4 = st.columns(4)

c1.metric("Sites Analyzed", stats["sites"])
c2.metric("High Risk", both("High"), help=split("High"))
c3.metric("Medium Risk", both("Medium"), help=split("Medium"))
c4.metric("Low Risk", both("Low"), help=split("Low"))

if stats["last_saved_at"]:
    st.caption(f'Last saved: {when(stats["last_saved_at"])}')

st.markdown("---")

# ---------------- ACTIVITY / HISTORY ----------------
st.subheader("Privacy Activity")

if items:
    df = pd.DataFrame([
        {
            "Website": h["site_domain"],
            "Type": h["type"].capitalize(),
            "Risk": f'{risk_emoji(h["risk_level"])} {h["risk_level"]}',
            "Score": score(h),
            "Since last save": change_label(h["content_changed"]),
            "Saved": when(h["created_at"]),
        }
        for h in items
    ])

    st.dataframe(df, width="stretch", hide_index=True)
    first = history["offset"] + 1
    st.caption(f'Showing {first}–{first + len(items) - 1} of {history["total"]}')

    st.markdown("### Details")

    for h in items:
        with st.expander(
            f'{risk_emoji(h["risk_level"])} {plain(h["site_domain"])} — {h["type"].capitalize()}, '
            f'{h["risk_level"]} ({when(h["created_at"])})'
        ):
            if h["type"] == "policy":
                st.markdown(f'**Policy:** {plain(h["url"])}')
                st.markdown(f'**Summary:** {plain(h["summary_simple"])}')
                sections = [
                    ("Key Takeaways", h["key_takeaways"]), ("Risks", h["risks"]), ("Red Flags", h["red_flags"]),
                ]
            else:
                st.markdown(f'**Summary:** {plain(h["summary"])}')
                sections = [
                    ("Flags", [f.replace("_", " ").capitalize() for f in h["flags"]]),
                    ("Third-party Domains", h["facts"]["third_party_domains"]),
                ]
            for title, lines in sections:
                if lines:
                    st.markdown(f"**{title}:**")
                    st.markdown("\n".join(f"- {plain(line)}" for line in lines))
elif history["total"]:
    st.info("There is nothing on this page. Go back to page 1.")
elif filters:
    st.info("No saved analyses match these filters.")
else:
    st.info('Nothing saved yet. In the extension, tick "Save to History" and press "Analyze This Page".')

st.markdown("---")

# ---------------- AWARENESS ----------------
st.subheader("Privacy Awareness")

st.markdown("""
**Why does privacy risk matter?**  
Every website you sign up for collects data. Some collect more than necessary, share it with third parties, or retain it indefinitely.

**What does a High risk score mean?**
- Extensive tracking
- Third-party data sharing
- Unclear user rights

**How PlainSight helps**
- Reads privacy policies for you
- Flags risky practices
- Shows *why* a site is risky in plain English
""")

st.markdown("---")
st.caption("PlainSight • Privacy made understandable")
