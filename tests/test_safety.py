"""Tests for permission tiers and domain allowlist."""
import pytest
from secretary.safety.tiers import can_execute_tier, PermissionTierError
from secretary.safety.allowlist import is_allowed_url


def test_permission_tiers():
    # T0 and T1 are automatic
    assert can_execute_tier("T0") == (True, "auto")
    assert can_execute_tier("T1") == (True, "auto")

    # T2 requires approval
    allowed, reason = can_execute_tier("T2", approved=False)
    assert allowed is False
    assert "approval required" in reason

    allowed, reason = can_execute_tier("T2", approved=True)
    assert allowed is True
    assert "approved" in reason

    # T3 is always blocked
    allowed, reason = can_execute_tier("T3", approved=False)
    assert allowed is False
    assert "forbidden" in reason

    allowed, reason = can_execute_tier("T3", approved=True)
    assert allowed is False
    assert "forbidden" in reason


def test_domain_allowlist():
    # University and LMS domains
    assert is_allowed_url("https://learn.polyu.edu.hk/ultra/stream") is True
    assert is_allowed_url("https://canvas.polyu.edu.hk/courses/5284") is True
    assert is_allowed_url("https://adfs.polyu.edu.hk/adfs/ls") is True
    assert is_allowed_url("https://login.microsoftonline.com/oauth") is True

    # Official student opportunity domains
    assert is_allowed_url("https://www.cyberport.hk/en/aiagent_contest") is True
    assert is_allowed_url("https://www.hkstp.org/programmes/techathon") is True
    assert is_allowed_url("https://www.gov.hk/en/students") is True

    # Blocked untrusted external domains
    assert is_allowed_url("https://evil-phishing-login.com/polyu") is False
    assert is_allowed_url("https://malicious-site.ru/steal-credentials") is False
    assert is_allowed_url("http://192.168.1.1/admin") is False
