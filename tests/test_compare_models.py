"""The model comparison's agreement maths (offline; never touches the local LLM server or real data)."""
from eval.compare_models import agreement


def test_agreement_counts_same_lists_and_dated_overlap():
    base = {"per_mail": {
        "1": {"items": [["deadline", "2026-11-30 23:59", True]]},
        "2": {"items": [["event", "2026-11-25 15:00", True], ["opportunity", None, False]]},
        "3": {"items": []},
        "4": {"error": "ConnectError"},
    }}
    other = {"per_mail": {
        "1": {"items": [["deadline", "2026-11-30 23:59", True]]},           # identical
        "2": {"items": [["event", "2026-11-25 00:00", False]]},             # wrong time, missed opportunity
        "3": {"items": [["deadline", "2026-12-01 00:00", False]]},          # extra dated item
        "4": {"items": []},                                                 # base failed: not compared
    }}
    a = agreement(base, other)
    assert a == {"compared": 3, "same_mail": 1, "dated_base": 2, "dated_other": 3, "dated_hit": 1}
