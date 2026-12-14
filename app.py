"""IncidentIQ's Streamlit interface. Run this file with Streamlit."""

import hashlib
from html import escape

import pandas as pd
import plotly.express as px
import streamlit as st

from analytics import (
    COLUMNS,
    SEVERITIES,
    Filters,
    counts_by,
    csv_export,
    filter_incidents,
    incident_summary,
    markdown_report,
    priority_counts,
    read_incidents,
    timeline_start,
    weekly_volume,
)
from routing import SUMMARY_QUESTION, answer_question


TIMELINES = {"All dates": None, "Last 1 month": 1, "Last 2 months": 2, "Last 3 months": 3, "Custom": None}


def upload_incidents():
    st.header("Upload incident tickets")
    st.write("Upload an Excel workbook (.xlsx) or a CSV. Excel imports use the first worksheet.")
    upload = st.file_uploader("Incident ticket file", type=["xlsx", "csv"], key="incident_upload")
    with st.expander("Required columns"):
        st.code(",".join(COLUMNS), language="text")
        st.write("Use unique incident IDs, YYYY-MM-DD dates or Excel date cells, and non-negative recovery minutes. "
                 "Use P1–P4 in the severity column, which can also be named priority.")

    if upload is None:
        return None, None

    content = upload.getvalue()
    validation = read_incidents(content, upload.name)
    if validation.rejected is not None:
        summary = f"{upload.name} · {len(validation.rows)} passed · {len(validation.rejected)} failed"
        if validation.rejected:
            st.warning(summary)
            with st.expander("Rejected rows", expanded=True):
                st.dataframe(pd.DataFrame(validation.rejected), hide_index=True)
        elif not validation.error:
            st.success(summary)
        else:
            st.caption(summary)
    if validation.error:
        st.error(validation.error)
        return None, None

    st.caption("Open Dashboard to explore the validated incidents.")
    return validation.rows, hashlib.sha256(content).hexdigest()


def select_filters(rows, dataset_key):
    applications = sorted(rows["application"].unique(), key=str.casefold)
    first, last = rows["date"].min(), rows["date"].max()
    time_column, app_column, severity_column = st.columns([1, 2, 1])
    timeline = time_column.selectbox("Timeline", TIMELINES, key=f"timeline_{dataset_key}")
    selected_apps = app_column.multiselect(
        "Application", applications, default=applications, key=f"apps_{dataset_key}"
    )
    selected_severities = severity_column.multiselect(
        "Priority", SEVERITIES, default=SEVERITIES, key=f"severity_{dataset_key}"
    )

    if timeline == "Custom":
        dates = st.date_input(
            "Date range", value=(first, last), min_value=first, max_value=last, key=f"dates_{dataset_key}"
        )
        if len(dates) != 2:
            st.info("Select a start and end date.")
            return None
        start, end = dates
    else:
        start, end = timeline_start(first, last, TIMELINES[timeline]), last

    return Filters(tuple(selected_apps), tuple(selected_severities), start, end)


def show_dashboard(rows, selected):
    st.caption(f"{selected.start:%b %d, %Y} to {selected.end:%b %d, %Y}")
    stats = {"Total": len(rows), **priority_counts(rows).to_dict()}
    for card, (label, count) in zip(st.columns(5), stats.items()):
        card.metric(label, count, border=True)
    if rows.empty:
        st.info("No incidents match these filters.")
        return

    weekly = weekly_volume(rows).rename_axis("Week starting").reset_index(name="Incidents")
    weekly["Week starting"] = weekly["Week starting"].astype(str)
    weekly_chart = px.bar(
        weekly, x="Week starting", y="Incidents", title="Weekly incident volume",
        color_discrete_sequence=["#147D74"],
    )
    weekly_chart.update_xaxes(type="date", title="Week starting Monday")

    by_app = counts_by(rows, "application").rename_axis("Application").reset_index(name="Incidents")
    app_chart = px.bar(
        by_app, x="Incidents", y="Application", orientation="h", title="Incidents by application",
        color_discrete_sequence=["#4265A9"],
    )
    app_chart.update_yaxes(autorange="reversed")

    left, right = st.columns([3, 2])
    left.plotly_chart(weekly_chart)
    right.plotly_chart(app_chart)
    st.subheader("Incident tickets")
    st.dataframe(rows.sort_values("date", ascending=False, kind="stable"), hide_index=True)


def show_bullets(points):
    items = "".join(f"<li>{escape(point)}</li>" for point in points)
    st.html(f"<ul>{items}</ul>")


def show_insights(rows, applications, context):
    with st.container(border=True):
        st.subheader("Incident insights")
        if st.session_state.get("summary_context") != context:
            st.session_state.summary_context = context
            st.session_state.summary_result = None

        if rows.empty:
            st.caption("Select matching incident tickets to see a summary.")
            return

        if st.button("Generate AI insights", key="generate_insights"):
            with st.spinner("Preparing insights…"):
                st.session_state.summary_result = answer_question(SUMMARY_QUESTION, rows, applications)

        result = st.session_state.summary_result
        if result is None:
            st.caption("Summary of the current selection")
            show_bullets(incident_summary(rows))
        else:
            st.caption(result.notice or "AI-assisted summary")
            show_bullets(result.bullets)


def show_downloads(rows, selected):
    st.subheader("Export")
    csv_column, report_column = st.columns(2)
    csv_column.download_button(
        "Download filtered CSV", csv_export(rows), "incidentiq-filtered.csv", "text/csv", on_click="ignore"
    )
    report_column.download_button(
        "Download Markdown report", markdown_report(rows, selected), "incidentiq-report.md", "text/markdown",
        on_click="ignore",
    )


def show_chat(rows, applications, context):
    st.header("Ask about your incidents")
    if st.session_state.get("chat_context") != context:
        st.session_state.chat_context = context
        st.session_state.chat_history = []

    st.caption(f"Using {len(rows)} incidents from Dashboard. Changing filters starts a new chat.")
    thread = st.container()
    question = st.chat_input("Ask about the filtered incidents", max_chars=500, disabled=rows.empty)
    question = question.strip() if question else ""
    history = st.session_state.chat_history
    if not history and not question:
        greeting = (
            "Adjust the Dashboard filters to select incidents."
            if rows.empty else "Try asking: Which application had the most incidents?"
        )
        thread.caption(greeting)
        return

    messages = thread.container(height=220, border=True, autoscroll=True)
    for asked, answer in history:
        messages.chat_message("user").text(asked)
        show_chat_answer(messages, answer)

    if question:
        messages.chat_message("user").text(question)
        with messages:
            with st.spinner("Analyzing your question…"):
                answer = answer_question(question, rows, applications)
        history.append((question, answer))
        show_chat_answer(messages, answer)


def show_chat_answer(messages, answer):
    with messages.chat_message("assistant"):
        if answer.bullets:
            show_bullets(answer.bullets)
        else:
            st.text(answer.text)
        if answer.notice:
            st.caption(answer.notice)
        if answer.evidence:
            st.caption(answer.evidence)


def main():
    title = "IncidentIQ - AI Incident Analyzer"
    st.set_page_config(page_title=title, layout="wide")
    st.title(title)
    upload, insights, dashboard, chat = st.tabs(["Upload", "✨ AI Insights", "Dashboard", "AI Chat"])
    with upload:
        tickets, dataset_key = upload_incidents()

    if tickets is None:
        st.session_state.pop("chat_context", None)
        st.session_state.pop("summary_context", None)
        for tab in (insights, dashboard, chat):
            tab.info("Upload an Excel or CSV file in the Upload tab to get started.")
        return

    applications = tickets["application"].unique().tolist()
    with dashboard:
        st.header("Incident dashboard")
        selected = select_filters(tickets, dataset_key)
        if selected:
            rows = filter_incidents(tickets, selected)
            context = (dataset_key, selected)
            show_dashboard(rows, selected)
            show_downloads(rows, selected)

    if selected is None:
        st.session_state.pop("chat_context", None)
        st.session_state.pop("summary_context", None)
        for tab in (insights, chat):
            tab.info("Finish selecting the date range in Dashboard.")
        return

    with insights:
        show_insights(rows, applications, context)
    with chat:
        show_chat(rows, applications, context)


if __name__ == "__main__":
    main()
