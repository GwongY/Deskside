"""Tests for CDP client and session expiry detection."""
from secretary.collectors.cdp import is_session_expired, CDPConnectionError


def test_session_expired_on_login_redirect_urls():
    assert is_session_expired("https://login.microsoftonline.com/common/oauth2/authorize") is True
    assert is_session_expired("https://adfs.polyu.edu.hk/adfs/ls/") is True
    assert is_session_expired("https://learn.polyu.edu.hk/webapps/login/") is True
    assert is_session_expired("https://canvas.polyu.edu.hk/login/saml") is True


def test_session_expired_on_login_titles():
    assert is_session_expired("https://canvas.polyu.edu.hk/", title="Sign in to your account") is True
    assert is_session_expired("https://learn.polyu.edu.hk/", title="PolyU NetID Login") is True


def test_session_not_expired_on_valid_pages():
    assert is_session_expired("https://learn.polyu.edu.hk/ultra/institution-page", title="Institution Page") is False
    assert is_session_expired("https://canvas.polyu.edu.hk/", title="Canvas LMS") is False
    assert is_session_expired("https://canvas.polyu.edu.hk/courses/4252", title="Machine Learning") is False
