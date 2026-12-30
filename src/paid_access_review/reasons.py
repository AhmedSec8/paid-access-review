"""Every sentence that says why something was not checked, in English and Arabic.

results.json holds the English sentence; the Arabic report finds the same
sentence here. A sentence that is not listed is shown as it is.
"""

from __future__ import annotations

import re

SAY: dict[str, tuple[str, str]] = {
    "control_failed": ("the normal purchase before this case did not work: {why}",
                       "عملية الشراء العادية قبل هذه الحالة لم تنجح: {why}"),
    "no_2xx": ("{type} was never accepted; the app answered {codes}",
               "لم يقبل التطبيق الحدث {type} أبدًا، وكان جوابه {codes}"),
    "credits": ("credits: expected {e}, found {f}", "الرصيد: المفروض {e}، الموجود {f}"),
    "subscription": ("subscription access: expected {e}, found {f}", "الاشتراك: المفروض {e}، الموجود {f}"),
    "plan": ("plan: expected {e}, found {f}", "الخطة: المفروض {e}، الموجودة {f}"),
    "policy": ("policy not written: {q}", "لا يوجد قرار مكتوب عن {q}"),
    "not_set": ("{key} is not set in the settings file", "{key} غير موجود في ملف الإعداد"),
    "no_credits": ("no product with `credits` in products", "لا يوجد في products منتج فيه credits"),
    "no_subscriptions": ("not enough products with `subscription` in products", "لا يكفي عدد المنتجات التي فيها subscription في products"),
    "not_reached": ("the step was not reached; the event got HTTP {code}", "لم تُنفّذ هذه الخطوة، وكان جواب الحدث {code}"),
    "not_stopped": ("the app did not stop as asked, or the step state is not what was asked",
                    "لم يتوقف التطبيق كما طُلب، أو لم تكن الخطوة في الوضع المطلوب"),
    "stripe": ("the app asked Stripe for something the stand-in does not know ({what}), so this result may come from the stand-in and not from the app",
               "طلب التطبيق من Stripe شيئًا لا يعرفه البديل المحلي ({what})، فقد يكون سبب النتيجة هو البديل وليس التطبيق"),
    "tool": ("tool error: {error}", "خطأ في الأداة: {error}"),
    "disagreed": ("runs disagreed: {verdicts}", "اختلفت النتيجة بين التشغيلات: {verdicts}"),
    # notes on a run
    "left_out": ("not started: {names}. If one of them works on payments or webhooks, name it under `app.workers`",
                 "لم تُشغّل هذه الخدمات: {names}. إذا كانت إحداها تعمل على المدفوعات أو webhooks فاكتب اسمها تحت app.workers"),
    "ready_404": ("`app.ready` {path} answers 404. The app counts as started, but a path that exists says more",
                  "يجيب app.ready بالرمز 404 على {path}. نعدّ التطبيق جاهزًا، لكن مسارًا موجودًا يدل أكثر"),
    # why nothing at all was checked
    "query": ("access.query does not work: {error}", "الاستعلام access.query لا يعمل: {error}"),
    "columns": ("access.query does not return the column {missing}; it returns: {have}",
                "الاستعلام access.query لا يرجع العمود {missing}، والأعمدة التي يرجعها: {have}"),
    "create": ("customers.create does not work: {error}", "الأمر customers.create لا يعمل: {error}"),
    "no_row": ("customers.create ran, but access.query finds no row for the new customer",
               "نُفّذ customers.create، لكن access.query لا يجد العميل الجديد"),
    "not_a_number": ("the column {column} holds {value}, not a number", "في العمود {column} القيمة {value} وليست رقمًا"),
    "path": ("the app answers {code} at {path}, so app.webhook is probably not the path of the webhook",
             "يجيب التطبيق بالرمز {code} على {path}، فالأرجح أن app.webhook ليس مسار الـ webhook"),
    "signature": ("the app refuses a correctly signed event with {code}; check stripe.webhook_secret_env, and the app's log",
                  "يرفض التطبيق حدثًا توقيعه صحيح بالرمز {code}. راجع stripe.webhook_secret_env وسجل التطبيق"),
    "success_page": ("the page after a normal payment, app.success_path {path}, does not open: {way}",
                     "الصفحة التي بعد عملية دفع عادية لا تفتح، وهي {path} في app.success_path: {way}"),
    "fails": ("the app fails with {code} on {type} of a normal purchase; see the app's log",
              "يفشل التطبيق بالرمز {code} عند الحدث {type} في عملية شراء عادية. انظر سجل التطبيق"),
    "no_answer": ("the app does not answer {type} of a normal purchase ({code}); see the app's log",
                  "لا يجيب التطبيق على الحدث {type} في عملية شراء عادية ({code}). انظر سجل التطبيق"),
    "nothing_given": ("a normal purchase is accepted and the customer does not have what it buys ({why}). Either the settings do not match the "
                      "app (price ids in products, access.query, customers.create), or the app gives nothing for a normal payment",
                      "يقبل التطبيق عملية شراء عادية ولا يأخذ العميل ما اشتراه ({why}). إما أن الإعدادات لا تطابق التطبيق (أرقام الأسعار في products، "
                      "أو access.query، أو customers.create)، أو أن التطبيق لا يعطي شيئًا مقابل دفعة عادية"),
}


def say(key: str, /, **values: object) -> str:
    return SAY[key][0].format(**values)


def _pattern(template: str) -> re.Pattern[str]:
    parts = re.split(r"\{(\w+)\}", template)
    return re.compile("".join(re.escape(p) if i % 2 == 0 else f"(?P<{p}>.*)" for i, p in enumerate(parts)), re.S)


_KNOWN = [(_pattern(en), ar) for en, ar in SAY.values()]
_VALUES = {"True": "يعمل", "False": "متوقف", "None": "لا يوجد حساب"}


def in_arabic(text: str) -> str:
    """The Arabic for a sentence of this module, also for one inside another. Codes and names stay as they are."""
    for pattern, ar in _KNOWN:
        if m := pattern.fullmatch(text):
            values = {k: in_arabic(v) for k, v in m.groupdict().items()}
            if ar.startswith("الاشتراك"):
                values = {k: re.sub(r"True|False|None", lambda x: _VALUES[x.group(0)], v) for k, v in values.items()}
            return ar.format(**values)
    return text
