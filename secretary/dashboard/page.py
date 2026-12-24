"""The dashboard page: `static/index.html` with `app.css` and `js/*.js` put into it, sent as one document.

It stays one document on purpose: the content security policy allows no script or style address at all, so the page
cannot load code from anywhere. The js files share one function scope and are joined in name order (01_, 02_, ...).
"""
from __future__ import annotations

from pathlib import Path

STATIC_DIR = Path(__file__).parent / "static"
_CSS_MARK = "/* app.css goes here */\n"
_JS_MARK = "/* js/*.js go here, in name order */\n"


def page_html(static_dir: Path = STATIC_DIR) -> str | None:
    """The whole page as text, or None when index.html is missing."""
    shell = static_dir / "index.html"
    if not shell.is_file():
        return None
    css = (static_dir / "app.css").read_text(encoding="utf-8")
    js = "".join(p.read_text(encoding="utf-8") for p in sorted((static_dir / "js").glob("*.js")))
    before, after = shell.read_text(encoding="utf-8").split(_CSS_MARK)
    middle, end = after.split(_JS_MARK)
    return before + css + middle + js + end
