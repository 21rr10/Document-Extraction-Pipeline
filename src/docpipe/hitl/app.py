"""Thin Streamlit presentation layer for Human-in-the-Loop (HITL) review.

Communicates strictly with the FastAPI service layer (zero direct SQL/LLM calls).
Launch with: ``streamlit run src/docpipe/hitl/app.py``
"""

from __future__ import annotations

import json
import os
import urllib.request


def _fetch_json(url: str) -> object:
    with urllib.request.urlopen(url, timeout=5) as resp:  # noqa: S310 — local configured API
        return json.loads(resp.read().decode("utf-8"))


def main() -> None:
    import streamlit as st

    api_base = os.environ.get("DOCPIPE_API_URL", "http://127.0.0.1:8000").rstrip("/")
    st.set_page_config(page_title="DocPipe HITL Workbench", layout="wide")
    st.title("DocPipe HITL Review Workbench")

    reviewer_id = st.sidebar.text_input("Reviewer ID", value="reviewer-1")
    st.sidebar.caption(f"Connected API: {api_base}")

    try:
        queue = _fetch_json(f"{api_base}/queue?status=PENDING")
    except Exception as exc:  # noqa: BLE001 — display connection status cleanly in UI
        st.error(f"Could not reach HITL API at {api_base}: {exc}")
        return

    if not isinstance(queue, list) or not queue:
        st.success("Review queue is empty.")
        return

    st.subheader(f"Pending Reviews ({len(queue)})")
    st.dataframe(queue, use_container_width=True)
    st.info(
        f"Use POST {api_base}/queue/claim?reviewer_id={reviewer_id} "
        "to lock the highest-priority item and submit validated corrections."
    )


if __name__ == "__main__":
    main()
