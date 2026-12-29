"""Write the result tables in README.md and README.ar.md from the results files.

Every number in the READMEs comes from here. tests/test_readme.py fails if a
README block differs from what this script would write.

    uv run python scripts/update_readme.py
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
V = {"en": {"ok": "OK", "bug": "Fault", "not_tested": "Not tested", "needs_decision": "Needs decision"},
     "ar": {"ok": "سليم", "bug": "خلل", "not_tested": "لم يُفحص", "needs_decision": "يحتاج قرار"}}


COMMA = {"en": ", ", "ar": "، "}


def _of(points: str, lang: str) -> str:
    return points if lang == "en" else points.replace(" of ", " من ")


def load(rel: str) -> dict:
    return json.loads((ROOT / rel).read_text())


def gate(lang: str) -> str:
    g = load("results/open-saas/gate.json")
    if lang == "en":
        head = "| Issue | Before | Result (3 runs) | After | Result (3 runs) | Tells apart |\n|---|---|---|---|---|---|"
    else:
        head = "| البلاغ | قبل | النتيجة (3 تشغيلات) | بعد | النتيجة (3 تشغيلات) | يفرق |\n|---|---|---|---|---|---|"
    rows = []
    for i in g["issues"]:
        def cell(runs):
            out = []
            for r in runs:
                if not r:
                    out.append("—")
                    continue
                parts = []
                for cid, v in r.items():
                    p = f" {_of(v['points'], lang)}" if v.get("points") and v["verdict"] == "bug" else ""
                    parts.append(f"{cid} {V[lang][v['verdict']]}{p}")
                out.append(COMMA[lang].join(parts))
            return " / ".join(out) if len(set(out)) > 1 else f"{out[0]} ×{len(out)}"
        after = i["after"] + (" (PR #802)" if "proposed" in i["after_kind"] else "")
        yes = ("yes" if lang == "en" else "نعم") if i["tells_apart"] else ("no" if lang == "en" else "لا")
        rows.append(f"| [#{i['issue']}]({i['url']}) | `{i['before']}` | {cell(i['before_runs'])} | "
                    f"`{after}` | {cell(i['after_runs'])} | {yes} |")
    return head + "\n" + "\n".join(rows)


def full(lang: str, rel: str) -> str:
    d = load(rel)
    counts = {k: 0 for k in V[lang]}
    for c in d["cases"]:
        counts[c["verdict"]] += 1
    summary = COMMA[lang].join(f"{V[lang][k]}: {counts[k]}" for k in ("bug", "needs_decision", "not_tested", "ok"))
    head = ("| Case | Result |\n|---|---|" if lang == "en" else "| الحالة | النتيجة |\n|---|---|")
    rows = []
    for c in d["cases"]:
        title = c["title_en"] if lang == "en" else c["title_ar"]
        extra = ""
        if c["points_total"]:
            extra = (f" ({c['points_bug']} of {c['points_total']} stop points)" if lang == "en"
                     else f" ({c['points_bug']} من {c['points_total']} نقطة توقف)")
        rows.append(f"| {c['id']} {title} | {V[lang][c['verdict']]}{extra} |")
    commit = d.get("commit", "")[:7]
    src = f"`{rel}`" + (f"{COMMA[lang]}commit `{commit}`" if commit else "")
    note = f"{summary}. Source: {src}." if lang == "en" else f"{summary}. المصدر: {src}."
    more = f"All {len(rows)} cases" if lang == "en" else f"كل الحالات ({len(rows)})"
    return (f"{note}\n\n<details>\n<summary>{more}</summary>\n\n{head}\n" + "\n".join(rows)
            + "\n\n</details>")


BLOCKS = {
    "gate": gate,
    "opensaas": lambda lang: full(lang, "results/open-saas/754e3fb/full.json"),
    "speedpy": lambda lang: full(lang, "results/speedpy/c3df646/full.json"),
}


def render(text: str, lang: str) -> str:
    for name, fn in BLOCKS.items():
        pattern = re.compile(rf"(<!-- par:{name} -->\n)(?:.*?\n)?(<!-- /par:{name} -->)", re.S)
        if not pattern.search(text):
            raise SystemExit(f"marker par:{name} not found")
        text = pattern.sub(lambda m: m.group(1) + fn(lang) + "\n" + m.group(2), text)
    return text


def main(check: bool = False) -> int:
    bad = 0
    for path, lang in ((ROOT / "README.md", "en"), (ROOT / "README.ar.md", "ar")):
        old = path.read_text()
        new = render(old, lang)
        if check and new != old:
            print(f"{path.name} is out of date: run scripts/update_readme.py")
            bad = 1
        elif not check:
            path.write_text(new)
    return bad


if __name__ == "__main__":
    sys.exit(main(check="--check" in sys.argv))
