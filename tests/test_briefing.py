"""The model-written opening line of the digest: built from facts, checked, and optional."""
from datetime import timedelta

from helpers import NOW, TZ
from secretary.bot import commands
from secretary.config import Settings
from secretary.pipeline import briefing
from secretary.pipeline.briefing import Brief


class ReplyLLM:
    def __init__(self, text=None, fail=False):
        self.text, self.fail, self.users = text, fail, []

    def complete_json(self, *, user, schema, step, **kw):
        self.users.append(user)
        if self.fail:
            raise TimeoutError
        return Brief(summary=self.text)


def test_no_urgent_or_changed_item_means_no_facts_and_no_call(conn, add_item):
    add_item(title="Far away essay", due=NOW + timedelta(days=10))
    assert briefing.collect_facts(conn, now=NOW, tz=TZ) == []
    llm = ReplyLLM("anything")
    assert briefing.write_summary(llm, []) is None and llm.users == []


def test_facts_list_due_soon_deadlines_and_are_sent_as_untrusted(conn, add_item):
    add_item(title="Lab report", course="ABCT2326", due=NOW + timedelta(days=2))
    facts = briefing.collect_facts(conn, now=NOW, tz=TZ)
    assert any("Lab report (ABCT2326)" in f and "Fri 20 Nov" in f for f in facts)
    llm = ReplyLLM("Your ABCT2326 lab report is due Fri 20 Nov.")
    assert briefing.write_summary(llm, facts) == "Your ABCT2326 lab report is due Fri 20 Nov."
    assert "<<<UNTRUSTED-" in llm.users[0]


def test_a_made_up_number_or_a_link_rejects_the_summary(conn, add_item):
    add_item(title="Lab report", due=NOW + timedelta(days=2))
    facts = briefing.collect_facts(conn, now=NOW, tz=TZ)
    assert briefing.write_summary(ReplyLLM("Lab report is due Sat 21 Nov."), facts) is None
    assert briefing.write_summary(ReplyLLM("Lab report, see https://x.y"), facts) is None
    assert briefing.write_summary(ReplyLLM("Ping @everyone"), facts) is None
    assert briefing.write_summary(ReplyLLM("x" * 500), facts) is None
    assert briefing.write_summary(ReplyLLM(fail=True), facts) is None


def test_digest_shows_the_summary_only_with_a_model_and_the_setting_on(conn, add_item):
    add_item(title="Lab report", due=NOW + timedelta(days=2))
    s = Settings(_env_file=None)
    llm = ReplyLLM("Lab report is due Fri 20 Nov.")
    assert "🧠 Lab report is due Fri 20 Nov." in commands.cmd_digest(conn, s, now=NOW, llm=llm)
    assert "🧠" not in commands.cmd_digest(conn, s, now=NOW)
    off = Settings(_env_file=None, llm_digest_summary=False)
    assert "🧠" not in commands.cmd_digest(conn, off, now=NOW, llm=llm)


def test_a_rejected_summary_still_sends_the_digest(conn, add_item):
    add_item(title="Lab report", due=NOW + timedelta(days=2))
    text = commands.cmd_digest(conn, Settings(_env_file=None), now=NOW, llm=ReplyLLM("Due 99 Dec."))
    assert "Daily digest" in text and "🧠" not in text and "Lab report" in text
