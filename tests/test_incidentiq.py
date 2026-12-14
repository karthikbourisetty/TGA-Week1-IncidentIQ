import base64
import io
import json
import os
import unittest
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import httpx
import numpy as np
import pandas as pd
from openai import APIConnectionError, APITimeoutError
from openpyxl import Workbook
from streamlit.testing.v1 import AppTest

from analytics import (
    COLUMNS,
    Filters,
    busiest_week,
    calculate_mttr,
    csv_export,
    dashboard_kpis,
    filter_incidents,
    markdown_report,
    read_incidents,
    recorded_causes,
    timeline_start,
    top_applications,
    weekly_volume,
)
from routing import SUMMARY_QUESTION, SUMMARY_TOOL, answer_question


PROJECT = Path(__file__).resolve().parents[1]
SAMPLE = PROJECT / "synthetic_production_incidents.csv"
HEADER = ",".join(COLUMNS) + "\n"


def sample_workbook(*rows):
    workbook = Workbook()
    workbook.active.append(["incident_id", "date", "application", "Priority", "root_cause", "recovery_minutes"])
    for row in rows:
        workbook.active.append(row)
    workbook.create_sheet("Other worksheet").append(["Ignore this worksheet"])
    with io.BytesIO() as target:
        workbook.save(target)
        return target.getvalue()


class ValidationTests(unittest.TestCase):
    def test_validates_and_reports_original_csv_lines(self):
        content = (
            HEADER
            + 'A,2026-11-09,Kafka,P1,"First line\nsecond line",0\n'
            + "B,2026-02-30,,P5,,-1\n"
            + "D,2026-11-09,Kafka,P4,Other,12\n"
            + "D,2026-11-09,Kafka,P3,Other,13\n"
            + ",2026-1-09,Kafka,P2,Other,inf\n"
            + "F,2026-11-09,Kafka,P1,Other,nan\n"
            + "G,2026-11-09,Kafka,P1\n"
            + "H,2026-11-10,Kafka,P4,Other,1.5\n"
        )
        result = read_incidents(content.encode("utf-8-sig"))
        self.assertEqual(result.error, "")
        self.assertEqual(result.rows["incident_id"].tolist(), ["A", "H"])
        self.assertEqual(result.rows["recovery_minutes"].tolist(), [0, 1.5])
        self.assertEqual([row["CSV row"] for row in result.rejected], [4, 5, 6, 7, 8, 9])
        reasons = [row["Reason"] for row in result.rejected]
        for fragment in ["date", "application", "severity", "root_cause", "recovery_minutes"]:
            self.assertIn(fragment, reasons[0])
        self.assertIn("duplicated", reasons[1])
        self.assertIn("duplicated", reasons[2])
        self.assertIn("incident_id is empty", reasons[3])
        self.assertIn("recovery_minutes", reasons[4])
        self.assertIn("Expected 6 fields", reasons[5])

    def test_excel_uses_first_sheet_and_validates_priority_and_dates(self):
        content = sample_workbook(
            ["0001", date(2026, 11, 9), "Kafka", "P2", "Other", 33],
            ["0002", "2026-02-30", "Airflow", "P5", "Other", 10],
        )
        result = read_incidents(content, "incidents.XLSX")
        self.assertFalse(result.error)
        self.assertEqual(result.rows["incident_id"].tolist(), ["0001"])
        self.assertEqual(result.rows["date"].tolist(), [date(2026, 11, 9)])
        self.assertEqual(result.rows["severity"].tolist(), ["P2"])
        self.assertEqual(result.rejected[0]["Excel row"], 3)
        self.assertIn("date", result.rejected[0]["Reason"])
        self.assertIn("severity", result.rejected[0]["Reason"])
        self.assertIn("Could not read", read_incidents(b"bad workbook", "bad.xlsx").error)

    def test_errors_explain_how_to_fix_file(self):
        for content, expected in [
            (b"\xff", "UTF-8"),
            (b"incident_id,date\n", "recovery_minutes"),
            ((HEADER + 'A,"never closed\n').encode(), "quoting"),
            (HEADER.encode(), "No valid incident rows"),
            ((HEADER + "A,2026-11-09,Kafka,P1,Other,-1e-999\n").encode(), "No valid incident rows"),
        ]:
            with self.subTest(expected=expected):
                result = read_incidents(content)
                self.assertTrue(result.rows.empty)
                self.assertIn(expected, result.error)


class SampleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.validation = read_incidents(SAMPLE.read_bytes())
        cls.rows = cls.validation.rows
        cls.applications = sorted(cls.rows["application"].unique())

    def test_unfiltered_sample_matches_all_expected_results(self):
        self.assertEqual(self.validation.rejected, [])
        self.assertEqual(self.validation.error, "")
        self.assertEqual(dashboard_kpis(self.rows), {
            "Total incidents": "48", "MTTR": "42.23 min",
            "P1 incidents": "15", "Top application": "Airflow (12)",
        })
        kafka = self.rows[self.rows["application"] == "Kafka"]
        self.assertEqual(len(kafka), 7)
        self.assertAlmostEqual(calculate_mttr(kafka), 56.14, places=2)
        self.assertEqual(busiest_week(self.rows), ([date(2026, 11, 9)], 10))
        self.assertEqual(recorded_causes(self.rows).iloc[0], 9)
        self.assertEqual(recorded_causes(self.rows).index[0], "DAG dependency")

    def test_filters_are_inclusive_and_exports_match_selected_rows(self):
        selected = Filters(("Kafka",), ("P1", "P2"), date(2026, 10, 5), date(2026, 11, 15))
        rows = filter_incidents(self.rows, selected)
        expected = self.rows[
            (self.rows["application"] == "Kafka")
            & self.rows["severity"].isin(["P1", "P2"])
            & (self.rows["date"] <= selected.end)
        ]
        pd.testing.assert_frame_equal(rows, expected)
        exact = Filters(("Kafka",), ("P1", "P2"), rows["date"].min(), rows["date"].min())
        self.assertGreater(len(filter_incidents(self.rows, exact)), 0)
        self.assertEqual(weekly_volume(rows).sum(), len(rows))
        self.assertEqual(pd.read_csv(io.BytesIO(csv_export(rows)))["incident_id"].tolist(), rows["incident_id"].tolist())
        report = markdown_report(rows, selected)
        self.assertIn("Applications: Kafka", report)
        self.assertIn("Severities: P1, P2", report)
        self.assertIn("2026-10-05 through 2026-11-15", report)
        self.assertIn(f"Total incidents: {len(rows)}", report)
        self.assertIn("MTTR: " + dashboard_kpis(rows)["MTTR"], report)
        self.assertIn("Suggested follow-up", report)
        self.assertNotIn("Airflow", report)

    def test_ties_and_empty_selection(self):
        rows = self.rows.groupby("application").head(1)
        apps, count = top_applications(rows)
        self.assertEqual(apps, self.applications)
        self.assertEqual(count, 1)
        self.assertIn("tie", dashboard_kpis(rows)["Top application"])
        none = Filters((), ("P1",), date(2026, 10, 5), date(2026, 11, 30))
        empty = filter_incidents(rows, none)
        self.assertIsNone(calculate_mttr(empty))
        self.assertEqual(dashboard_kpis(empty)["MTTR"], "Unavailable")
        self.assertEqual(pd.read_csv(io.BytesIO(csv_export(empty))).columns.tolist(), COLUMNS)
        self.assertIn("No incidents match", markdown_report(empty, none))

    def test_rolling_dates_cover_month_ends_and_clamp_to_available_data(self):
        first, last = date(2025, 12, 15), date(2026, 3, 31)
        self.assertEqual(timeline_start(first, last, 1), date(2026, 3, 1))
        self.assertEqual(timeline_start(first, last, 2), date(2026, 2, 1))
        self.assertEqual(timeline_start(first, last, 3), date(2026, 1, 1))
        self.assertEqual(timeline_start(first, last, None), first)
        self.assertEqual(timeline_start(date(2026, 3, 20), last, 1), date(2026, 3, 20))

    @patch.dict(os.environ, {"OPENROUTER_API_KEY": ""})
    @patch("routing.OpenAI")
    def test_local_fallback_answers_supported_questions_without_network(self, client):
        questions = [
            ("What was Kafka’s MTTR?", "56.14 minutes"),
            ("Which app had the most incidents?", "Airflow led with 12"),
            ("What was the busiest week?", "2026-11-09 had 10"),
            ("What were the top recorded causes?", "DAG dependency (9)"),
            ("How many P1 incidents were there?", "15 matching"),
        ]
        for question, expected in questions:
            answer = answer_question(question, self.rows, self.applications)
            self.assertIn("Local answer", answer.notice)
            self.assertIn(expected, answer.text)
        unsupported = answer_question("Why was Kafka down?", self.rows, self.applications)
        self.assertIn("Try a question", unsupported.text)
        client.assert_not_called()

    @patch.dict(os.environ, {"OPENROUTER_API_KEY": "fake-test-key"})
    @patch("routing.OpenAI")
    def test_chat_uses_one_request_and_can_only_narrow_rows(self, client):
        create = client.return_value.__enter__.return_value.chat.completions.create
        create.return_value = mock_call("calculate_mttr", '{"application":"Kafka"}')
        question = "What was Kafka’s MTTR?"
        airflow = self.rows[self.rows["application"] == "Airflow"]
        answer = answer_question(question, airflow, self.applications)
        self.assertFalse(answer.notice)
        self.assertIn("No incidents match", answer.text)
        self.assertIn("Analyzed 0 of 12", answer.evidence)
        create.assert_called_once()
        request = create.call_args.kwargs
        self.assertEqual(request["model"], "openai/gpt-4o-mini")
        self.assertEqual(request["messages"], [{"role": "user", "content": question}])
        self.assertNotIn("DAG dependency", json.dumps(request))
        self.assertEqual(len(request["tools"]), 6)
        self.assertEqual(client.call_args.kwargs["base_url"], "https://openrouter.ai/api/v1")

    @patch("routing.OpenAI")
    def test_chat_uses_project_env_file(self, client):
        create = client.return_value.__enter__.return_value.chat.completions.create
        create.return_value = mock_call("calculate_mttr", '{"application":"Kafka"}')
        question = "What was Kafka’s MTTR?"
        with TemporaryDirectory() as folder, patch.dict(os.environ, {"PYTHON_DOTENV_DISABLED": "0"}):
            env_file = Path(folder) / ".env"
            env_file.write_text("OPENROUTER_API_KEY=fake-project-key\n", encoding="utf-8")
            os.environ.pop("OPENROUTER_API_KEY", None)
            with patch("routing.ENV_FILE", env_file):
                answer = answer_question(question, self.rows, self.applications)
        self.assertFalse(answer.notice)
        self.assertEqual(client.call_args.kwargs["api_key"], "fake-project-key")
        create.assert_called_once()

    @patch.dict(os.environ, {"OPENROUTER_API_KEY": "fake-test-key"})
    @patch("routing.OpenAI")
    def test_invalid_tool_calls_fall_back(self, client):
        create = client.return_value.__enter__.return_value.chat.completions.create
        for name, args in [
            ("run_code", "{}"), ("calculate_mttr", "not JSON"),
            ("calculate_mttr", "[]"), ("calculate_mttr", '{"application":2}'),
            ("calculate_mttr", '{"application":"unknown"}'),
            ("calculate_mttr", '{"severity":"P5"}'), ("calculate_mttr", '{"extra":"x"}'),
        ]:
            with self.subTest(name=name, args=args):
                create.return_value = mock_call(name, args)
                answer = answer_question("What was Kafka’s MTTR?", self.rows, self.applications)
                self.assertIn("Local answer", answer.notice)
                self.assertIn("could not route", answer.notice)
                self.assertIn("56.14 minutes", answer.text)
        create.return_value = SimpleNamespace(choices=[])
        answer = answer_question("Why was Kafka down?", self.rows, self.applications)
        self.assertIn("Try a question", answer.text)

    @patch.dict(os.environ, {"OPENROUTER_API_KEY": "fake-test-key"})
    @patch("routing.OpenAI")
    def test_api_failure_timeout_and_missing_key_fall_back(self, client):
        question = "How many P1 incidents were there?"
        request = httpx.Request("POST", "https://openrouter.ai/api/v1/chat/completions")
        create = client.return_value.__enter__.return_value.chat.completions.create
        for error, reason in [
            (APIConnectionError(request=request), "could not complete"),
            (APITimeoutError(request=request), "timed out"),
        ]:
            with self.subTest(reason=reason):
                create.side_effect = error
                answer = answer_question(question, self.rows, self.applications)
                self.assertIn("Local answer", answer.notice)
                self.assertIn(reason, answer.notice)
                self.assertIn("15 matching", answer.text)
        client.reset_mock()
        with patch.dict(os.environ, {"OPENROUTER_API_KEY": ""}):
            answer = answer_question(question, self.rows, self.applications)
        client.assert_not_called()
        self.assertIn("need an API key", answer.notice)


def mock_call(name, arguments):
    function = SimpleNamespace(name=name, arguments=arguments)
    call = SimpleNamespace(type="function", function=function)
    return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[call]))])


class DashboardTests(unittest.TestCase):
    @patch("routing.OpenAI")
    def test_four_tabs_and_shared_filters(self, client):
        app = AppTest.from_file(str(PROJECT / "app.py")).run()
        self.assertFalse(app.exception)
        self.assertEqual(app.title[0].value, "IncidentIQ - AI Incident Analyzer")
        self.assertEqual([tab.label for tab in app.tabs], ["Upload", "✨ AI Insights", "Dashboard", "AI Chat"])
        self.assertEqual(len(app.metric), 0)
        app.file_uploader[0].set_value((SAMPLE.name, SAMPLE.read_bytes(), "text/csv")).run()
        dashboard = app.tabs[2]
        self.assertEqual([card.label for card in dashboard.metric], ["Total", "P1", "P2", "P3", "P4"])
        self.assertEqual(dashboard.metric[0].value, "48")
        self.assertEqual(dashboard.metric[1].value, "15")
        self.assertEqual(sum(int(card.value) for card in dashboard.metric[1:]), 48)
        self.assertFalse(dashboard.get("html"))
        self.assertFalse(dashboard.button)
        self.assertEqual(len(dashboard.get("plotly_chart")), 2)
        self.assertEqual(len(dashboard.get("download_button")), 2)

        dashboard.selectbox[0].set_value("Last 1 month").run()
        rows = app.tabs[2].dataframe[0].value
        self.assertTrue(0 < len(rows) < 48)
        for timeline in ["Last 2 months", "Last 3 months"]:
            app.tabs[2].selectbox[0].set_value(timeline).run()
            self.assertEqual(app.tabs[2].metric[0].value, "48")
        app.tabs[2].multiselect[0].set_value(["Kafka"]).run()
        self.assertFalse(app.exception)
        self.assertEqual(app.tabs[2].metric[0].value, "7")
        self.assertIn("56.14 minutes", app.tabs[1].get("html")[0].proto.body)
        self.assertEqual(set(app.tabs[2].dataframe[0].value["application"]), {"Kafka"})
        weekly_chart = json.loads(app.tabs[2].get("plotly_chart")[0].proto.spec)
        values = weekly_chart["data"][0]["y"]
        if isinstance(values, dict):
            values = np.frombuffer(base64.b64decode(values["bdata"]), dtype=values["dtype"])
        self.assertEqual(sum(values), 7)
        app.tabs[2].multiselect[0].set_value([]).run()
        self.assertFalse(app.exception)
        self.assertTrue(all(card.value == "0" for card in app.tabs[2].metric))
        self.assertFalse(app.get("plotly_chart"))
        client.assert_not_called()

    @patch.dict(os.environ, {"OPENROUTER_API_KEY": "fake-test-key"})
    @patch("routing.OpenAI")
    def test_chat_submits_once_and_resets_for_new_filters(self, client):
        create = client.return_value.__enter__.return_value.chat.completions.create
        create.return_value = mock_call("calculate_mttr", '{"application":"Kafka"}')
        app = AppTest.from_file(str(PROJECT / "app.py")).run()
        upload = ("custom.csv", (HEADER + "A,2026-11-09,Kafka,P1,Other,33\n").encode(), "text/csv")
        app.file_uploader[0].set_value(upload).run()
        self.assertFalse(app.exception)
        self.assertEqual(app.tabs[2].metric[0].value, "1")
        client.assert_not_called()

        app.tabs[3].chat_input[0].set_value("What was Kafka’s MTTR?").run()
        create.assert_called_once()
        self.assertEqual(app.chat_message[-2].text[0].value, "What was Kafka’s MTTR?")
        self.assertEqual(app.chat_message[-1].text[0].value, "MTTR was 33.00 minutes.")
        self.assertIn("Analyzed 1 of 1", app.chat_message[-1].caption[0].value)
        app.run()
        self.assertEqual(app.chat_message[-1].text[0].value, "MTTR was 33.00 minutes.")
        create.assert_called_once()
        app.tabs[2].multiselect[1].set_value(["P2"]).run()
        self.assertFalse(app.exception)
        self.assertEqual(app.tabs[2].metric[0].value, "0")
        self.assertFalse(any("MTTR was 33.00 minutes." == item.value for item in app.text))
        create.assert_called_once()

    @patch.dict(os.environ, {"OPENROUTER_API_KEY": "fake-test-key"})
    @patch("routing.OpenAI")
    def test_excel_insights_tab_uses_scoped_bullets(self, client):
        create = client.return_value.__enter__.return_value.chat.completions.create
        create.return_value = mock_call(SUMMARY_TOOL, '{"focus":"recovery"}')
        app = AppTest.from_file(str(PROJECT / "app.py")).run()
        content = sample_workbook(
            ["T-1", date(2026, 11, 9), "Kafka", "P1", "Private recorded cause", 33],
            ["T-2", date(2026, 11, 10), "Airflow", "P2", "Other", 12],
        )
        app.file_uploader[0].set_value(("tickets.xlsx", content, "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")).run()
        client.assert_not_called()
        app.tabs[2].multiselect[1].set_value(["P1"]).run()
        dashboard = app.tabs[2]
        self.assertEqual([card.value for card in dashboard.metric], ["1", "1", "0", "0", "0"])
        app.tabs[1].button(key="generate_insights").click().run()
        insights = app.tabs[1]
        self.assertIn("AI-assisted summary", [caption.value for caption in insights.caption])
        summary = insights.get("html")[0].proto.body
        self.assertTrue(summary.startswith("<ul><li>Average recovery: 33.00 minutes."))
        self.assertEqual(summary.count("<li>"), 5)
        self.assertNotIn("Airflow", summary)
        create.assert_called_once()
        request = create.call_args.kwargs
        self.assertEqual(request["messages"], [{"role": "user", "content": SUMMARY_QUESTION}])
        self.assertNotIn("Private recorded cause", json.dumps(request))
        self.assertEqual([tool["function"]["name"] for tool in request["tools"]], [SUMMARY_TOOL])

        app.tabs[2].multiselect[1].set_value(["P2"]).run()
        self.assertNotIn("AI-assisted summary", [caption.value for caption in app.tabs[1].caption])
        self.assertIn("12.00 minutes", app.tabs[1].get("html")[0].proto.body)
        create.assert_called_once()
