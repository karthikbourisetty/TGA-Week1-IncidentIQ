"""Choose an analytics tool, validate its arguments, and format its result locally."""

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv
from openai import APITimeoutError, OpenAI, OpenAIError

from analytics import (
    SEVERITIES,
    busiest_week,
    calculate_mttr,
    incident_count,
    incident_summary,
    recorded_causes,
    top_applications,
)


ENV_FILE = Path(__file__).with_name(".env")
SUMMARY_TOOL = "summarize_incidents"
SUMMARY_QUESTION = "Summarize the current incident selection for an SRE handoff."

TOOLS = {
    "count_incidents": "Count incidents in the current dashboard selection.",
    "calculate_mttr": "Calculate mean time to recover (MTTR) in minutes.",
    "top_applications": "Find the application or tied applications with the most incidents.",
    "busiest_week": "Find the Monday-start week or tied weeks with the most incidents.",
    "recorded_causes": "List the most frequent recorded root causes.",
    SUMMARY_TOOL: "Summarize incident volume, affected applications, recorded causes, and recovery times.",
}

ARGUMENTS = {
    "application": {"type": "string", "description": "Optional exact application name from the question."},
    "severity": {"type": "string", "enum": SEVERITIES, "description": "Optional severity from the question."},
}
SUMMARY_ARGUMENTS = {
    "focus": {
        "type": "string",
        "enum": ["volume", "applications", "causes", "recovery"],
        "description": "The topic to present first in the summary.",
    },
}

TOOL_DEFINITIONS = [
    {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": SUMMARY_ARGUMENTS if name == SUMMARY_TOOL else ARGUMENTS,
                "additionalProperties": False,
            },
        },
    }
    for name, description in TOOLS.items()
]


@dataclass
class Answer:
    text: str = ""
    evidence: str = ""
    notice: str = ""
    bullets: list[str] = field(default_factory=list)


def match_local_question(question):
    """Recognize a small set of questions and common phrasings."""
    query = question.strip().rstrip("?! .").replace("’", "'").casefold()
    match = re.fullmatch(r"(?:what (?:was|is) )?(.+?)'s mttr", query)
    if not match:
        match = re.fullmatch(r"(?:what (?:was|is) )?mttr (?:for|of) (.+)", query)
    if match:
        return "calculate_mttr", {"application": match[1]}

    match = re.fullmatch(
        r"how many (?:(p[1-4]) )?incidents?(?: were there)?(?: (?:for|in) (.+))?", query
    )
    if match:
        arguments = {}
        if match[1]:
            arguments["severity"] = match[1].upper()
        if match[2]:
            arguments["application"] = match[2]
        return "count_incidents", arguments

    phrases = {
        "calculate_mttr": ("mttr", "what was the overall mttr", "what was the mttr", "what is the mttr"),
        "top_applications": ("which app had the most incidents", "which application had the most incidents"),
        "busiest_week": ("what was the busiest week", "which was the busiest week", "busiest week"),
        "recorded_causes": ("what were the top recorded causes", "top recorded causes", "top root causes"),
    }
    for name, questions in phrases.items():
        if query in questions:
            return name, {}
    return None, {}


def run_tool(name, arguments, rows, applications):
    """Validate the request and narrow the already-filtered dashboard rows."""
    if not isinstance(name, str) or name not in TOOLS:
        raise ValueError("Unknown tool.")
    allowed_arguments = SUMMARY_ARGUMENTS if name == SUMMARY_TOOL else ARGUMENTS
    if not isinstance(arguments, dict) or arguments.keys() - allowed_arguments.keys():
        raise ValueError("Unknown tool arguments.")

    dashboard_count = len(rows)
    if name == SUMMARY_TOOL:
        focus = arguments.get("focus", "volume")
        if focus not in SUMMARY_ARGUMENTS["focus"]["enum"]:
            raise ValueError("Unknown summary focus.")
        return Answer(
            evidence=f"Analyzed {dashboard_count} dashboard incidents.",
            bullets=incident_summary(rows, focus),
        )

    details = []
    for field, value in arguments.items():
        if not isinstance(value, str) or not value.strip():
            raise ValueError("Tool arguments must be non-empty strings.")
        if field == "application":
            value = value.strip()
            matches = [app for app in applications if app.casefold() == value.casefold()]
            if value not in applications:
                if len(matches) != 1:
                    raise ValueError("Unknown or ambiguous application.")
                value = matches[0]
        elif value not in SEVERITIES:
            raise ValueError("Unknown severity.")
        rows = rows[rows[field] == value]
        details.append(f"{field} = {value}")

    scope = f" ({', '.join(details)})" if details else ""
    count = incident_count(rows)
    if name == "count_incidents":
        result = f"{count} matching incident(s)."
    elif rows.empty:
        result = "No incidents match this question within the active filters."
    elif name == "calculate_mttr":
        result = f"MTTR was {calculate_mttr(rows):.2f} minutes."
    elif name == "top_applications":
        apps, volume = top_applications(rows)
        result = f"{', '.join(apps)} led with {volume} incident(s) each." if len(apps) > 1 else (
            f"{apps[0]} led with {volume} incident(s)."
        )
    elif name == "busiest_week":
        weeks, volume = busiest_week(rows)
        starts = ", ".join(week.isoformat() for week in weeks)
        label = "Tied weeks starting" if len(weeks) > 1 else "Week starting"
        result = f"{label} {starts} had {volume} incident(s) per week."
    else:
        counts = recorded_causes(rows)
        # Include ties at the cutoff for the three most frequent causes.
        cutoff = counts.iloc[min(2, len(counts) - 1)]
        details = [f"{cause} ({volume})" for cause, volume in counts.items() if volume >= cutoff]
        result = f"Top recorded causes: {', '.join(details)}."

    evidence = f"Analyzed {count} of {dashboard_count} dashboard incidents{scope}."
    return Answer(result, evidence)


def local_fallback(question, rows, applications, reason):
    if question == SUMMARY_QUESTION:
        return Answer(notice=f"Local summary · {reason}", bullets=incident_summary(rows))

    name, arguments = match_local_question(question)
    if name:
        try:
            answer = run_tool(name, arguments, rows, applications)
        except ValueError:
            return Answer("Check the application name against the dashboard.", notice=reason)
        answer.notice = f"Local answer · {reason}"
        return answer

    return Answer(
        "Try a question about incident counts, recovery time, top applications, busiest weeks, or recorded causes.",
        notice=reason,
    )


def answer_question(question, rows, applications):
    if "OPENROUTER_API_KEY" not in os.environ:
        try:
            load_dotenv(ENV_FILE, override=False, interpolate=False)
        except (OSError, UnicodeError):
            return local_fallback(question, rows, applications, "Could not read the project .env file.")
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if not key:
        explanation = "AI features need an API key. See the project README for setup."
    else:
        summary_request = question == SUMMARY_QUESTION
        tools = TOOL_DEFINITIONS
        if summary_request:
            tools = [tool for tool in TOOL_DEFINITIONS if tool["function"]["name"] == SUMMARY_TOOL]
        tool_choice = {"type": "function", "function": {"name": SUMMARY_TOOL}} if summary_request else "auto"
        try:
            with OpenAI(api_key=key, base_url="https://openrouter.ai/api/v1", timeout=15, max_retries=0) as client:
                response = client.chat.completions.create(
                    model="openai/gpt-4o-mini",
                    messages=[{"role": "user", "content": question}],
                    tools=tools,
                    tool_choice=tool_choice,
                    parallel_tool_calls=False,
                )
        except APITimeoutError:
            explanation = "The AI service timed out."
        except OpenAIError:
            explanation = "The AI service could not complete the request."
        else:
            calls = response.choices[0].message.tool_calls if response.choices else None
            try:
                if not calls or len(calls) != 1 or calls[0].type != "function":
                    raise ValueError("Expected one function call.")
                function = calls[0].function
                if summary_request and function.name != SUMMARY_TOOL:
                    raise ValueError("Expected the summary tool.")
                arguments = json.loads(function.arguments)
                return run_tool(function.name, arguments, rows, applications)
            except (TypeError, ValueError):
                explanation = "The AI service could not route this question."

    return local_fallback(question, rows, applications, explanation)
