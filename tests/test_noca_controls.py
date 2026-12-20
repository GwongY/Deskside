"""Tests for the 3 NVIDIA/NOCA-inspired safety controls added to portal and T2S email."""
from __future__ import annotations

from datetime import datetime

from secretary.collectors.portal.chooser import choose_links, snapshot_hash, verify_choice_snapshot
from secretary.collectors.portal.links import Candidate
from secretary.collectors.portal.teach import has_valid_evidence, record_observation
from secretary.pipeline.send_mail import OutgoingEmail, deliver


def _cand(n: int, text: str, path: str) -> Candidate:
    return Candidate(n=n, text=text, url=f"https://lms.polyu.edu.hk{path}", path=path, role="link")


def test_chooser_binds_snapshot_hash_and_rejects_stale_page():
    cands = [_cand(1, "Course announcements", "/ann"), _cand(2, "Deadlines", "/due")]
    choice = choose_links(None, cands, page_title="Home", page_text="hi", source="blackboard",
                          page_url="https://lms.polyu.edu.hk/home")
    assert choice.snapshot_hash == snapshot_hash("https://lms.polyu.edu.hk/home", cands)
    assert verify_choice_snapshot(choice, current_url="https://lms.polyu.edu.hk/home", current_candidates=cands)
    # Navigated URL or mutated link list invalidates the choice
    assert not verify_choice_snapshot(choice, current_url="https://lms.polyu.edu.hk/other", current_candidates=cands)
    assert not verify_choice_snapshot(choice, current_url="https://lms.polyu.edu.hk/home",
                                      current_candidates=[_cand(1, "Submit assignment", "/submit")])


def test_teach_observation_evidence_validation():
    ev = record_observation("https://lms.polyu.edu.hk/course/1", "Lab report due Fri", extracted_count=1,
                            now=datetime(2026, 12, 20, 17, 0))
    assert has_valid_evidence(ev)
    assert not has_valid_evidence(None)
    assert not has_valid_evidence({**ev, "content_sha256": "not-a-hash"})
    assert not has_valid_evidence({**ev, "url": ""})
    assert not has_valid_evidence({**ev, "extracted_count": -1})


class _ReconcilingClient:
    def __init__(self, state: str):
        self.state = state
        self.drafts = 0

    def send(self, msg: OutgoingEmail) -> None:
        raise TimeoutError("COM disconnected")

    def save_draft(self, msg: OutgoingEmail) -> None:
        self.drafts += 1

    def reconcile(self, msg: OutgoingEmail) -> str:
        return self.state


def _msg() -> OutgoingEmail:
    return OutgoingEmail(
        from_account="student@connect.polyu.hk",
        to=("prof@polyu.edu.hk",),
        cc=(),
        subject="Question about Lab 3",
        body="Could you clarify the deadline?",
    )


def test_deliver_reconciles_before_saving_draft():
    # Already sent -> report sent, no duplicate draft
    c_sent = _ReconcilingClient("sent")
    res_sent = deliver(_msg(), mode="send", client=c_sent)
    assert res_sent.status == "sent" and res_sent.error_type == "TimeoutError" and c_sent.drafts == 0

    # Unknown -> report uncertain, no duplicate draft
    c_unk = _ReconcilingClient("unknown")
    res_unk = deliver(_msg(), mode="send", client=c_unk)
    assert res_unk.status == "uncertain" and res_unk.error_type == "TimeoutError" and c_unk.drafts == 0

    # Confirmed not sent -> safe fallback to Drafts
    c_no = _ReconcilingClient("not_sent")
    res_no = deliver(_msg(), mode="send", client=c_no)
    assert res_no.status == "saved_to_drafts" and res_no.error_type == "TimeoutError" and c_no.drafts == 1
