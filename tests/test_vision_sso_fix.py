"""PolyU sign-in resume: which Login controls may become a card or run by themselves."""
from __future__ import annotations

from secretary.collectors.portal.agent_actions import (
    SSO_REASON,
    InteractiveControl,
    PageObservation,
    allow_sso_resume_control,
)


def _obs(url: str, *, has_password: bool = False, extra_controls: list[InteractiveControl] | None = None,
         text: str = "Welcome to PolyU eStudent") -> PageObservation:
    return PageObservation(
        url=url,
        title="eStudent",
        text=text,
        controls=list(extra_controls or []),
        has_password=has_password,
    )


def test_allow_sso_resume_control_polyu_no_password():
    ctrl = InteractiveControl(n=1, kind="button", label="Login", url="https://www38.polyu.edu.hk/eStudent/login", tier="T3")
    obs = _obs("https://www38.polyu.edu.hk/eStudent/", has_password=False)

    got_card = allow_sso_resume_control(ctrl, obs, auto=False)
    assert got_card.tier == "T2"
    assert got_card.block_reason == SSO_REASON

    got_auto = allow_sso_resume_control(ctrl, obs, auto=True)
    assert got_auto.tier == "T0"
    assert got_auto.block_reason == SSO_REASON


def test_allow_sso_resume_control_keeps_t3_on_password_non_polyu_and_signout():
    login_btn = InteractiveControl(n=1, kind="button", label="Login", tier="T3")
    # Password box on page -> stays T3
    assert allow_sso_resume_control(login_btn, _obs("https://www38.polyu.edu.hk/", has_password=True), auto=True).tier == "T3"
    # OTP/PIN box on page -> stays T3
    otp_box = InteractiveControl(n=2, kind="input", label="OTP code", tier="T3")
    assert allow_sso_resume_control(login_btn, _obs("https://www38.polyu.edu.hk/", extra_controls=[otp_box]), auto=True).tier == "T3"
    # Non-PolyU host -> stays T3
    assert allow_sso_resume_control(login_btn, _obs("https://evil.example/"), auto=True).tier == "T3"
    # Off-PolyU link target -> stays T3
    evil_link = InteractiveControl(n=3, kind="link", label="Sign in", url="https://phish.example/login", tier="T3")
    assert allow_sso_resume_control(evil_link, _obs("https://www38.polyu.edu.hk/"), auto=True).tier == "T3"
    # Sign out -> stays T3
    logout_btn = InteractiveControl(n=4, kind="button", label="Sign out", tier="T3")
    assert allow_sso_resume_control(logout_btn, _obs("https://www38.polyu.edu.hk/"), auto=True).tier == "T3"
