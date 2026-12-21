"""Tests for Section 5b fix: Fara vision click point classification with PolyU SSO resume."""
from __future__ import annotations

from secretary.collectors.portal.agent_actions import (
    SSO_REASON,
    InteractiveControl,
    PageObservation,
    allow_sso_resume_control,
)
from secretary.collectors.portal.vision_cua import VisionAction, run_hybrid_goal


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


class _FakeSurface:
    def __init__(self, obs: PageObservation, real_ctrl: InteractiveControl | None, *, sso_auto: bool = False):
        self._obs = obs
        self._real = real_ctrl
        self._sso_auto = sso_auto
        self.clicked: list[tuple[int, int]] = []

    def observe(self) -> PageObservation:
        return self._obs

    def element_at(self, x: int, y: int) -> InteractiveControl | None:
        return self._real

    def click_at(self, x: int, y: int, *, approved: bool = False) -> None:
        self.clicked.append((x, y))

    def type_at(self, x: int, y: int, text: str, *, approved: bool = False) -> None:
        raise AssertionError("should not type")

    def scroll(self, direction: str) -> None:
        pass

    def back(self) -> None:
        pass


def test_vision_click_polyu_login_becomes_t2_card_and_blocks_password_page():
    # No password page (empty DOM text so DOM loop hands off to vision): clicking "Login" emits T2 card
    obs_ok = _obs("https://www38.polyu.edu.hk/eStudent/", has_password=False, text="")
    real_login = InteractiveControl(n=1, kind="button", label="Login", tier="T3")
    surf_ok = _FakeSurface(obs_ok, real_login, sso_auto=False)

    res = run_hybrid_goal(
        "read timetable",
        surface=surf_ok,
        allowed_hosts=("www38.polyu.edu.hk",),
        max_steps=1,
        screenshot_fn=lambda: b"png",
        vision_fn=lambda g, p, u: VisionAction(kind="click", x=500, y=300, label="Login", reason="click Login"),
        vision_steps=1,
    )
    assert res.status == "needs_approval"
    assert res.approval_request is not None
    assert res.approval_request.reason == SSO_REASON

    # auto=True on no-password PolyU page clicks Login cleanly
    surf_auto = _FakeSurface(obs_ok, real_login, sso_auto=True)
    run_hybrid_goal(
        "read timetable",
        surface=surf_auto,
        allowed_hosts=("www38.polyu.edu.hk",),
        max_steps=1,
        screenshot_fn=lambda: b"png",
        vision_fn=lambda g, p, u: VisionAction(kind="click", x=500, y=300, label="Login", reason="click Login"),
        vision_steps=1,
    )
    assert surf_auto.clicked == [(500, 300)]

    # Password page: stays T3 blocked
    obs_pw = _obs("https://www38.polyu.edu.hk/eStudent/", has_password=True, text="")
    surf_pw = _FakeSurface(obs_pw, real_login, sso_auto=True)
    res_pw = run_hybrid_goal(
        "read timetable",
        surface=surf_pw,
        allowed_hosts=("www38.polyu.edu.hk",),
        max_steps=1,
        screenshot_fn=lambda: b"png",
        vision_fn=lambda g, p, u: VisionAction(kind="click", x=500, y=300, label="Login", reason="click Login"),
        vision_steps=1,
    )
    assert res_pw.status in ("signed_out", "blocked")
    assert surf_pw.clicked == []
