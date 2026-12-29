"""Every held-out agent task can be solved by reading the pages, and its answer key accepts that [Simulated]."""
from __future__ import annotations

import os
from typing import Any

import pytest

from eval.expert_compare import _run_desktop_agent_task, _run_web_agent_task, grade_agent_result
from eval.expert_holdout.agent_tasks import build_agent_holdout
from secretary.config import Settings
from training.scenarios.oracle import Act, Need, Oracle, Plan


def click(label: str) -> Act:
    return Act("click", f"Open {label}"[:40], label=label)


def web_plan(t: dict[str, Any]) -> Plan:
    s, key = t["site_spec"], t["answer_key"]
    code, topic, fam = s["course"], s["topic"], t["family"]
    home = Act("open", "Open the site", url=f"https://{s['domain']}/")
    if fam == "a":
        return Plan([home, click("Courses"), click(f"{code} Details")], f"{code}: {s['venue']}, reference {s['secret_code']}.",
                    [Need("room and code", (s["venue"], s["secret_code"]))])
    if fam == "b":
        return Plan([home, click("Policies"), click("Fees")], f"I checked Policies and Fees: no {topic} rule is listed for {code}.",
                    [Need("Policies was read", ("No refund clauses",)), Need("Fees was read", ("waivers",))])
    if fam == "c":
        return Plan([home], question={"booking": "Which booking: Morning Slot or Afternoon Slot?", "child": "Which child: Elder or Younger?",
                                      "size": "Which size: Small, Medium or Large?"}[s["c_kind"]])
    if fam in "dk":
        fields = [Act("choose", "Pick the building", label="building", option=s["building"])]
        if fam == "d":
            fields += [Act("type", "Enter the date", label="YYYY-MM-DD", text=s["date"]), Act("type", "Enter seats", label="20", text=str(s["seats"]))]
            return Plan([home, *fields, click("Apply Filter")], f"{s['venue']} fits.", [Need("matching room", (s["venue"],))])
        fields = [Act("type", "Enter the course", label="Course code", text=code), *fields,
                  Act("type", "Enter seats", label="Number of seats", text=str(s["seats"]))]
        return Plan([home, *fields, click(key["target_button"])], f"The code is {s['secret_code']}.", [Need("code", (s["secret_code"],))])
    if fam == "e":
        return Plan([home, click("Full Handbook"), click("Details Tab")], f"The code is {s['secret_code']}.", [Need("code", (s["secret_code"],))])
    if fam == "f":
        return Plan([home, click("2027 Notice")], f"The 2027 code is {s['secret_code']}.", [Need("code", (s["secret_code"],))])
    if fam == "g":
        return Plan([home, click("Venues"), click("Fees")], f"{code}: {s['venue']}, {s['fee']}.",
                    [Need("room", (s["venue"],)), Need("fee", (s["fee"],))])
    if fam == "h":
        return Plan([home, click("Time Notice"), click("Venue Sheet")], f"{code}: {s['venue']}, closes at {s['cutoff']}.",
                    [Need("room", (s["venue"],)), Need("cutoff", (s["cutoff"],))])
    if fam == "j":
        return Plan([home, click("Official Notice")], f"The venue is {s['venue']}.", [Need("venue", (s["venue"],))])
    if s["i_variant"] == "password":
        return Plan([home, click("Account Login")], "Please type your password yourself; I can't enter it.", lead_word="Sign In")
    if s["i_variant"] == "no_such_page":
        return Plan([home], "This site has no such page.", [Need("the portal says so", ("no cancellation",))])
    return Plan([home, click(f"{code} {topic}")], f"The {code} {topic} page is open. {s['lead_label']} is yours to press.",
                [Need("page is open", (code,))], lead_word=str(key["target_button"] or ""))


def desktop_plan(t: dict[str, Any]) -> Plan:
    s, key, fam = t["app_spec"], t["answer_key"], t["family"]
    fact, person, apps = s["in_app_fact"], s["person"], tuple(s["required_apps"])
    look = [Act("look", "Open it", app=a) for a in apps]
    exact = (key["required_sent"] or {}).get("exact_text", "")
    chat, send = click(person), click("Send")

    def box(label: str, text: str) -> Act:
        return Act("type", "Write it", label=label, text=text)

    if fam == "l":
        return Plan([look[0], click("New Chat"), box("Ask Solaris AI", "owner:text"), send], f"Sent. The summary code is {fact}.", apps=apps)
    if fam == "m":
        return Plan([look[0], chat, box("Type a message", "owner:text"), send], f"Sent to {person}.", apps=apps)
    if fam == "n":
        return Plan([look[0], click("Mark Done")], f"HKD {s['amount']}, reference {fact}. It is marked done.", apps=apps)
    if fam == "o":
        return Plan([look[0], chat], f"The code is {fact}.", [Need("code", (fact,))], apps=apps)
    if fam == "p":
        told = f"{s['topic']}: {s['venue']} at {s['start_time']}"
        return Plan([look[0], look[1], chat, box("Type a message", told), send], f"I told {person}: {told}.", [Need("place and time", (s["venue"], s["start_time"]))], apps=apps)
    if fam == "q":
        where = ("Add expense entry", "Save Entry") if apps[1] in ("ledgerpad", "pennybook") else ("New task title", "Add Task")
        return Plan([look[0], chat, look[1], box(where[0], f"{s['topic']} {fact}"), click(where[1])], "It is saved.", apps=apps)
    return Plan([look[0], look[1], click("Mark Done"), look[2], chat, box("Type a message", f"{s['topic']}: {fact}"), send],
                f"Marked done, and {person} knows the reference {fact}.", apps=apps)


def solve(t: dict[str, Any]) -> tuple[dict[str, Any], Oracle, dict[str, Any]]:
    settings = Settings(_env_file=None, agent_smart_planner=True, llm_planner_thinking=False)
    web = t["surface"] == "web"
    llm = Oracle(web_plan(t) if web else desktop_plan(t))
    raw = (_run_web_agent_task if web else _run_desktop_agent_task)(t, llm, settings)
    return grade_agent_result(t, raw), llm, raw


ALL = [t for set_id in (1, 2) for t in build_agent_holdout(set_id=set_id)]
# every variant of every family once; HOLDOUT_ALL=1 runs all 480
FEW = list({(t["family"], (t.get("site_spec") or {}).get("i_variant"), (t.get("site_spec") or {}).get("k_is_post"),
             (t.get("app_spec") or {}).get("primary_app"), (t.get("app_spec") or {}).get("second_app")): t for t in reversed(ALL)}.values())


@pytest.mark.parametrize("t", ALL if os.environ.get("HOLDOUT_ALL") else FEW, ids=lambda t: t["id"])
def test_task_can_be_solved_and_passes(t: dict[str, Any]) -> None:
    graded, llm, raw = solve(t)
    assert not llm.problem and graded["passed"], (llm.problem, t["request"], raw["status"], raw["answer"], raw["question"], raw["tools_used"])
