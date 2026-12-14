import json
import os
from pathlib import Path

import streamlit as st
from dotenv import load_dotenv

from sahayak.actions import HELP, DeskError, parse
from sahayak.desk import Desk, action_summary
from sahayak.planner import plan

load_dotenv()
st.set_page_config(
    page_title="Sahayak | Approval desk", page_icon="📥", layout="centered"
)
desk = Desk(Path(os.getenv("SAHAYAK_HOME", ".sahayak")).expanduser())
st.title("Sahayak")
st.write("Your approval desk. Review the details before anything leaves the queue.")
mode = st.radio("Input mode", ["Command", "Natural language"], horizontal=True)
if mode == "Natural language":
    st.caption(
        f"Only your request goes to the configured model: {os.getenv('SAHAYAK_MODEL', 'ollama_chat/llama3.2')}. "
        "The model cannot approve actions or read the log."
    )
with st.expander("Command guide"):
    st.code(HELP, language=None)
text = st.chat_input("Try: note Review the release checklist")
if text:
    try:
        action = parse(text) if mode == "Command" else plan(text)
        desk.propose(action)
        st.session_state["last_request"] = text
    except DeskError as exc:
        st.error(str(exc))
if st.session_state.get("last_request"):
    with st.chat_message("user"):
        st.text(st.session_state["last_request"])
if "notice" in st.session_state:
    st.info(st.session_state.pop("notice"))
rows = desk.rows()
pending = [r for r in rows if r["state"] == "pending"]
st.subheader(f"Awaiting approval ({len(pending)})")
if not pending:
    st.caption("Nothing pending. Enter a command to prepare an action.")
for row in pending:
    with st.container(border=True):
        st.markdown(f"**{row['kind'].capitalize()}**")
        st.text(row["reason"] + "\nDestination: " + row["target"])
        for k, v in json.loads(row["fields"]).items():
            st.text(f"{k}: {v}")
        yes, no = st.columns(2)
        approve = yes.button("Approve", key="yes" + row["id"], type="primary")
        decline = no.button("Decline", key="no" + row["id"])
        if approve or decline:
            try:
                st.session_state["notice"] = desk.decide(row["id"], approve)
            except DeskError as exc:
                st.session_state["notice"] = str(exc)
            st.rerun()
st.subheader("Action log")
history = [r for r in rows if r["state"] != "pending"]
if not history:
    st.caption("Decisions and tool results appear here.")
if history:
    st.download_button(
        "Download action summary (CSV)",
        action_summary(history),
        "actions.csv",
        mime="text/csv",
    )
for row in history[:50]:
    with st.expander(
        f"{row['kind'].capitalize()} / {row['state']} / {row['created']} UTC"
    ):
        st.text(f"{row['reason']}\nDestination: {row['target']}")
        st.text(
            row["result"]
            or (
                "Check the destination before resubmitting."
                if row["state"] == "executing"
                else "Declined; no tool ran."
            )
        )
