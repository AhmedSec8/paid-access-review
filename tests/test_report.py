"""The HTML report: its fonts reach the browser, and it explains general problems."""
import json
import re
from pathlib import Path

from paid_access_review.report import build

ROOT = Path(__file__).resolve().parents[1]
DOC = json.loads((ROOT / "results/open-saas/754e3fb/full.json").read_text())


def style(html: str) -> str:
    return re.search(r"<style>(.*?)</style>", html, re.S).group(1)


def test_css_is_not_html_escaped():
    for lang in ("ar", "en"):
        css = style(build([DOC], lang))
        assert "&#34;" not in css and "&quot;" not in css
        assert '"Arimo"' in css and '"Noto Naskh Arabic"' in css
        assert "@page" in css and "A4" in css


def test_arabic_report_is_right_to_left():
    assert 'dir="rtl"' in build([DOC], "ar")


def test_b6_g3_g4_are_called_general_problems():
    en, ar = build([DOC], "en"), build([DOC], "ar")
    assert en.count("not a defect specific to this app") >= 3
    assert ar.count("وليست عيبًا خاصًا بهذا التطبيق") >= 3


def test_technical_details_keep_their_own_direction():
    ar = build([DOC], "ar")
    assert '<td class="small" dir="ltr">' in ar  # English event logs
    assert '<td class="small" dir="rtl">' in ar  # the Arabic stop-point line of C1
