"""Read incident files and compute results from the selected rows."""

import csv
import io
import math
import re
from calendar import monthrange
from collections import Counter
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from statistics import mean
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

import pandas as pd
from openpyxl import load_workbook
from openpyxl.utils.exceptions import InvalidFileException


COLUMNS = ["incident_id", "date", "application", "severity", "root_cause", "recovery_minutes"]
SEVERITIES = ["P1", "P2", "P3", "P4"]


@dataclass
class Validation:
    rows: pd.DataFrame
    rejected: list[dict] | None
    error: str = ""


def invalid_file(message):
    return Validation(pd.DataFrame(columns=COLUMNS), None, message)


def read_incidents(content: bytes, filename="incidents.csv") -> Validation:
    if filename.lower().endswith(".xlsx"):
        return read_workbook(content)

    try:
        reader = csv.reader(io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True)
        header = next(reader, [])
        records = []
        while True:
            line = reader.line_num + 1
            values = next(reader, None)
            if values is None:
                break
            records.append((line, values))
    except UnicodeDecodeError:
        return invalid_file("Save the file as a UTF-8 CSV and try again.")
    except csv.Error:
        return invalid_file(f"Check the CSV quoting near line {reader.line_num} and try again.")
    return validate_records(header, records, "CSV row")


def read_workbook(content: bytes) -> Validation:
    try:
        workbook = load_workbook(io.BytesIO(content), read_only=True, data_only=True, keep_links=False)
        try:
            if not workbook.worksheets:
                return invalid_file("Add a worksheet with incident tickets and try again.")
            sheet = workbook.worksheets[0].values
            header = ["" if cell is None else str(cell).strip().lower() for cell in next(sheet, ())]
            while header and not header[-1]:
                header.pop()
            records = []
            for line, cells in enumerate(sheet, start=2):
                values = []
                for index, cell in enumerate(cells):
                    if index < len(header) or cell is not None:
                        if index < len(header) and header[index] == "date" and isinstance(cell, datetime):
                            cell = cell.date()
                        values.append("" if cell is None else str(cell))
                records.append((line, values))
        finally:
            workbook.close()
    except (BadZipFile, InvalidFileException, OSError, ValueError, ParseError, KeyError):
        return invalid_file("Could not read this Excel workbook. Save it as a new .xlsx file and try again.")
    return validate_records(header, records, "Excel row")


def validate_records(header, records, row_label):
    if "severity" not in header and "priority" in header:
        header = ["severity" if name == "priority" else name for name in header]
    missing = [name for name in COLUMNS if name not in header]
    if missing:
        return invalid_file(f"Add the required columns and try again: {', '.join(missing)}.")
    if len(set(header)) != len(header):
        return invalid_file("Give each column a unique name and try again.")

    id_column = header.index("incident_id")
    ids = Counter(values[id_column].strip() for _, values in records if len(values) > id_column)
    valid, rejected = [], []
    for line, values in records:
        if len(values) != len(header):
            rejected.append({row_label: line, "Reason": f"Expected {len(header)} fields, found {len(values)}."})
            continue

        fields = dict(zip(header, (value.strip() for value in values)))
        reasons = []
        if not fields["incident_id"]:
            reasons.append("incident_id is empty")
        elif ids[fields["incident_id"]] > 1:
            reasons.append("incident_id is duplicated")
        for column in ("application", "root_cause"):
            if not fields[column]:
                reasons.append(f"{column} is empty")
        if fields["severity"] not in SEVERITIES:
            reasons.append("severity must be P1, P2, P3, or P4")
        try:
            if not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", fields["date"]):
                raise ValueError
            fields["date"] = date.fromisoformat(fields["date"])
        except ValueError:
            reasons.append("date must be a valid YYYY-MM-DD date")
        try:
            minutes = Decimal(fields["recovery_minutes"])
            if not minutes.is_finite() or minutes < 0 or not math.isfinite(float(minutes)):
                raise ValueError
            fields["recovery_minutes"] = float(minutes)
        except (ValueError, InvalidOperation, OverflowError):
            reasons.append("recovery_minutes must be finite and non-negative")

        if reasons:
            rejected.append({row_label: line, "Reason": " | ".join(reasons)})
        else:
            valid.append(fields)

    error = "" if valid else "No valid incident rows remain. Add an incident or fix the rejected rows and try again."
    return Validation(pd.DataFrame(valid, columns=COLUMNS), rejected, error)


@dataclass(frozen=True)
class Filters:
    applications: tuple[str, ...]
    severities: tuple[str, ...]
    start: date
    end: date


def timeline_start(first: date, last: date, months: int | None):
    if months is None:
        return first
    year, month = divmod(last.year * 12 + last.month - 1 - months, 12)
    if year < 1:
        return first
    month += 1
    day = min(last.day, monthrange(year, month)[1])
    return max(first, date(year, month, day) + timedelta(days=1))


def filter_incidents(rows, selected: Filters):
    return rows[
        rows["application"].isin(selected.applications)
        & rows["severity"].isin(selected.severities)
        & rows["date"].between(selected.start, selected.end)
    ]


def incident_count(rows):
    return len(rows)


def priority_counts(rows):
    return rows["severity"].value_counts().reindex(SEVERITIES, fill_value=0)


def calculate_mttr(rows):
    return None if rows.empty else mean(rows["recovery_minutes"])


def counts_by(rows, column):
    # Sorting by name before a stable count sort makes ties deterministic.
    return rows[column].value_counts().sort_index().sort_values(ascending=False, kind="stable")


def leaders(counts):
    if counts.empty:
        return [], 0
    highest = counts.max()
    return counts[counts == highest].index.tolist(), int(highest)


def top_applications(rows):
    return leaders(counts_by(rows, "application"))


def weekly_volume(rows):
    mondays = rows["date"].map(lambda day: day - timedelta(days=day.weekday()))
    return mondays.value_counts().sort_index()


def busiest_week(rows):
    return leaders(weekly_volume(rows))


def recorded_causes(rows):
    return counts_by(rows, "root_cause")


def dashboard_kpis(rows):
    apps, count = top_applications(rows)
    app_label = "Unavailable"
    if apps:
        app_label = f"{', '.join(apps)} ({count} each, tie)" if len(apps) > 1 else f"{apps[0]} ({count})"
    mttr = calculate_mttr(rows)
    return {
        "Total incidents": str(incident_count(rows)),
        "MTTR": "Unavailable" if mttr is None else f"{mttr:.2f} min",
        "P1 incidents": str(priority_counts(rows)["P1"]),
        "Top application": app_label,
    }


def rule_based_insights(rows):
    """Return finding and follow-up pairs for the dashboard and report."""
    if rows.empty:
        return []

    findings = []
    causes, cause_count = leaders(recorded_causes(rows))
    if cause_count > 1:
        findings.append((
            f"Most frequent recorded causes: {', '.join(causes)} ({cause_count} incidents per cause).",
            "Review the matching postmortems for common contributing factors and prevention opportunities.",
        ))
    else:
        findings.append((
            f"Each recorded cause appears once across {len(rows)} incidents.",
            "Review cause labels for consistency before looking for recurring patterns.",
        ))

    apps, app_count = top_applications(rows)
    findings.append((
        f"Highest incident volume: {', '.join(apps)} ({app_count} incidents per application).",
        "Review incident trends with the application owners and identify candidates for reliability work.",
    ))

    slowest = rows["recovery_minutes"].max()
    slow_rows = rows[rows["recovery_minutes"] == slowest]
    examples = ", ".join(slow_rows["incident_id"].head(3))
    findings.append((
        f"Longest recovery: {slowest:g} minutes across {len(slow_rows)} incident(s), including {examples}.",
        "Review recovery timelines for delays in detection, escalation, and mitigation.",
    ))
    return findings


def incident_summary(rows, focus="volume"):
    """Summarize the selected rows, putting the requested focus first."""
    if rows.empty:
        return ["No incidents match the current filters."]

    findings = rule_based_insights(rows)
    weeks, busiest_count = busiest_week(rows)
    week_dates = ", ".join(week.isoformat() for week in weeks)
    observations = {
        "volume": f"Peak week: {week_dates} ({busiest_count} incidents per week).",
        "applications": findings[1][0],
        "causes": findings[0][0],
        "recovery": f"Average recovery: {calculate_mttr(rows):.2f} minutes. {findings[2][0]}",
    }
    follow_ups = {
        "volume": "Review the busiest week for changes or repeated failure patterns.",
        "applications": findings[1][1],
        "causes": findings[0][1],
        "recovery": findings[2][1],
    }
    ordered = [observations[focus], *(text for name, text in observations.items() if name != focus)]
    ordered.append(f"Suggested follow-up: {follow_ups[focus]}")
    return ordered


def csv_export(rows):
    return rows.to_csv(index=False).encode("utf-8")


def markdown_report(rows, selected: Filters):
    applications = ", ".join(selected.applications) or "None selected"
    severities = ", ".join(selected.severities) or "None selected"
    lines = [
        "# IncidentIQ report",
        "",
        "## Active filters",
        "",
        f"- Applications: {applications}",
        f"- Severities: {severities}",
        f"- Date range: {selected.start} through {selected.end} (inclusive)",
        "",
        "## Key metrics",
        "",
    ]
    lines.extend(f"- {name}: {value}" for name, value in dashboard_kpis(rows).items())
    lines.extend(["", "## Rule-based insights", ""])
    for finding, follow_up in rule_based_insights(rows):
        lines.extend([f"- {finding}", f"  Suggested follow-up: {follow_up}"])
    if rows.empty:
        lines.append("No incidents match the active filters.")
    return "\n".join(lines) + "\n"
