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
    for html, own, shared in ((en, "Faults in this app", "General problems"),
                              (ar, "خلل في هذا التطبيق", "مشكلات عامة")):
        own_part = html[html.index(f"<h2>{own}</h2>"):html.index(f"<h2>{shared}</h2>")]
        shared_part = html[html.index(f"<h2>{shared}</h2>"):]
        assert "<h3>C1. " in own_part and "B6" not in own_part and "G3" not in own_part
        assert "<h3>B6. " in shared_part and re.search(r"<h3>G3(, |، )G4(, |، )G6\. ", shared_part)
    assert "4 of them are general problems" in en


def test_restore_advice_is_given_once():
    assert build([DOC], "en").count("Resend every event since the backup time") == 1


def rows_after_restore(lang: str) -> dict[str, list[str]]:
    html = build([DOC], lang)
    table = html[html.index("After a backup is restored</h2>\n<table><tr><th>Case"):]
    cells = re.findall(r"<tr><td>(G\d)\..*?</td><td>(.*?)</td><td>(.*?)</td><td>(.*?)</td></tr>", table)
    return {c[0]: list(c[1:]) for c in cells}


def test_restore_table_says_who_lost_and_who_gained():
    rows = rows_after_restore("en")
    assert rows["G1"][:2] == ["1 of 1", "nobody"]          # the new payment is gone
    assert rows["G3"][:2] == ["nobody", "1 of 1"]          # used credits came back
    assert rows["G4"][:2] == ["1 of 1", "nobody"]          # the new account is gone
    assert rows["G6"][:2] == ["1 of 3", "1 of 3"]
    assert set(rows["G2"]) == {"depends on your decision"}  # no refund policy was written


def test_fonts_travel_inside_the_report():
    css = style(build([DOC], "ar"))
    assert css.count("@font-face") == 4 and css.count("data:font/woff2;base64,") == 4
    assert "http" not in css  # nothing is loaded from the internet


def test_technical_details_keep_their_own_direction():
    ar = build([DOC], "ar")
    assert '<td class="small" dir="ltr">' in ar  # English event logs
    assert '<td class="small" dir="rtl">' in ar  # the Arabic stop-point line of C1


def test_every_case_has_its_own_explanation_in_both_languages():
    from paid_access_review.cases import CASES
    from paid_access_review.report import ADVICE, RESTORE
    for c in CASES:
        words = ADVICE["G" if c.id in RESTORE else c.id]
        assert all(len(words[lang]) == 2 and all(words[lang]) for lang in ("ar", "en")), c.id


def test_refund_after_restore_is_a_fault_of_the_app_not_a_general_problem():
    doc = json.loads(json.dumps(DOC))
    g2 = next(c for c in doc["cases"] if c["id"] == "G2")
    g2["verdict"] = "bug"
    for k in g2["checks"]:
        k["verdict"], k["expected"]["credits"] = "bug", [3]
    html = build([doc], "en")
    own = html[html.index("<h2>Faults in this app</h2>"):html.index("<h2>General problems</h2>")]
    assert "<h3>G2. " in own
