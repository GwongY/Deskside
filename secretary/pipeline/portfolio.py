"""Portfolio pipeline: records participation and generates Markdown export."""
from __future__ import annotations

import sqlite3
from secretary.store import repo


def export_portfolio_markdown(conn: sqlite3.Connection) -> str:
    """Generate a clean, structured Markdown portfolio report."""
    entries = repo.list_portfolio_entries(conn)
    profile = repo.get_profile(conn)

    student_name = profile.get("name", "Student")
    programme = profile.get("programme", "Undergraduate")
    institution = profile.get("institution", "The Hong Kong Polytechnic University")

    lines = [
        "# Student Opportunity & Competition Portfolio",
        f"**Candidate:** {student_name} | **Programme:** {programme} | **Institution:** {institution}",
        "",
        f"*Total logged entries: {len(entries)}*",
        "",
        "| Opportunity | Organiser | Role | Status / Outcome | Notes | Evidence |",
        "| --- | --- | --- | --- | --- | --- |",
    ]

    if not entries:
        lines.append("| *None recorded yet* | - | - | - | - | - |")
    else:
        for e in entries:
            name = e["opportunity_name"]
            url = e.get("official_url")
            opp_link = f"[{name}]({url})" if url else name
            organiser = e.get("organiser") or "-"
            role = e.get("role") or "Participant"
            outcome = e.get("outcome") or "In Progress"
            notes = e.get("notes") or "-"
            ev = f"[Link]({e['evidence_url']})" if e.get("evidence_url") else "-"
            lines.append(f"| {opp_link} | {organiser} | {role} | {outcome} | {notes} | {ev} |")

    return "\n".join(lines) + "\n"
