"""What a run as a whole says: a run that checked nothing, or not everything, is never a clean one."""

import copy
import json
import re
from pathlib import Path

import pytest

from paid_access_review.reasons import SAY, in_arabic, say
from paid_access_review.report import build
from paid_access_review.runner import outcome

ROOT = Path(__file__).resolve().parents[1]
DOC = json.loads((ROOT / "results/open-saas/754e3fb/full.json").read_text())


def doc(**change):
    """The real results of Open SaaS, with every fault and missing case set right."""
    d = copy.deepcopy(DOC)
    for c in d["cases"]:
        if c["verdict"] in ("bug", "not_tested"):
            c["verdict"] = "ok"
    return {**d, **change}


def first(d, **change):
    d["cases"][0].update(change)
    return d


def headline(d, lang="en"):
    return re.sub(r"<[^>]+>", " ", re.search(r'<div class="answer">(.*?)</div>', build([d], lang), re.S).group(1)).strip()


def test_four_outcomes():
    assert outcome(doc()) == "clean"
    assert outcome(DOC) == "fault"
    assert outcome(first(doc(), verdict="not_tested", could_not_run=True)) == "incomplete"
    assert outcome(first(doc(), verdict="not_tested")) == "clean"                                # left out in the settings file
    assert outcome(doc(cases=[])) == outcome(doc(stopped={"reason": "x", "log": ""})) == "nothing"
    assert outcome(first(doc(), verdict="bug", could_not_run=True)) == "fault"


def test_accepted_faults_are_shown_and_do_not_count():
    faults = {c["id"]: "we know" for c in DOC["cases"] if c["verdict"] == "bug"}
    d = {**DOC, "accepted": faults}
    assert outcome(d) == "clean"
    assert outcome({**DOC, "accepted": dict(list(faults.items())[1:])}) == "fault"
    assert "All of them are accepted by the owner" in headline(d)
    assert "B6: we know" in build([d], "en")


def test_the_title_never_calls_an_unfinished_run_clean():
    stopped = doc(cases=[], stopped={"reason": say("path", code=404, path="/hook"), "log": "line <one>"})
    assert headline(stopped).startswith("Nothing was checked") and "404 at /hook" in headline(stopped)
    assert "line &lt;one&gt;" in build([stopped], "en")
    assert "line" not in re.sub(r"<style>.*?</style>", "", build([stopped], "en", anonymize=True), flags=re.S).split("<pre")[0].split("answer")[0]
    assert headline(stopped, "ar").startswith("لم يُفحص شيء") and "ليس مسار" in headline(stopped, "ar")
    unfinished = first(doc(), verdict="not_tested", could_not_run=True)
    assert f"1 of {len(DOC['cases'])} cases could not run" in headline(unfinished) and "no fault" not in headline(unfinished)
    assert headline(doc()) == "We found no fault in what was checked."


def test_nothing_left_out_of_every_case_is_nothing_checked():
    d = doc()
    for c in d["cases"]:
        c["verdict"] = "not_tested"
    assert headline(d).startswith("Nothing was checked")


@pytest.mark.parametrize("key", SAY)
def test_every_reason_has_its_arabic(key):
    values = {k: f"v{i}" for i, k in enumerate(re.findall(r"\{(\w+)\}", SAY[key][0]))}
    arabic = in_arabic(say(key, **values))
    assert re.search("[\u0600-\u06ff]", arabic)
    assert all(v in arabic for v in values.values())


def test_a_reason_inside_a_reason_is_arabic_too():
    text = in_arabic(say("control_failed", why=say("no_2xx", type="invoice.paid", codes="404, 404")))
    assert "لم يقبل التطبيق الحدث invoice.paid" in text and "never" not in text
    assert in_arabic("something else") == "something else"
