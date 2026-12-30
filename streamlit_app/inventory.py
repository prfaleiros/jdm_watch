"""The one inventory query behind the App tab and Financials (see metrics.py for the math)."""
from concurrent.futures import ThreadPoolExecutor

import streamlit as st

import api


@st.cache_data(ttl=30)
def load_watches() -> list:
    """Every record in full, business and personal."""
    return api.export_watches()


@st.cache_data(ttl=600, show_spinner="Loading status history…")
def load_transitions(watch_versions: tuple) -> dict:
    """{watch_id: transitions, or None if it couldn't be read}.

    Takes (watch_id, updated_at) pairs, so a changed watch is fetched again. The API has no
    bulk call for history, hence one request per watch.
    """
    def fetch(watch_id):
        try:
            return api.get_watch(watch_id).get("transitions") or []
        except Exception:
            return None

    ids = [watch_id for watch_id, _ in watch_versions]
    with ThreadPoolExecutor(max_workers=6) as pool:
        return dict(zip(ids, pool.map(fetch, ids)))
