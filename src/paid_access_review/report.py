"""The report: one HTML file in Arabic and one in English, from results.json.

The verdicts come from the results file only. The report adds words, never
findings.
"""

from __future__ import annotations

import base64
import re
from functools import cache
from pathlib import Path

from jinja2 import Environment

from .reasons import in_arabic, say

T = {
    "ar": {
        "dir": "rtl", "title": "مراجعة الوصول المدفوع", "generated": "تاريخ التشغيل",
        "app": "التطبيق", "tool": "الأداة", "runs": "عدد التشغيلات",
        "answer_bug": "ظهر خلل في {n} من {total} حالة.",
        "answer_general": "منها {n} مشكلات عامة تحدث لأي تطبيق يعمل بالطريقة نفسها، وليست عيبًا خاصًا بهذا التطبيق.",
        "answer_only_general": "وكلها مشكلات عامة تحدث لأي تطبيق يعمل بالطريقة نفسها، وليست عيبًا خاصًا بهذا التطبيق.",
        "answer_ok": "لم نجد خللًا في ما فُحص.",
        "answer_nothing": "لم يُفحص شيء، فهذا التقرير لا يقول شيئًا عن التطبيق.",
        "answer_incomplete": "النتيجة غير مكتملة: تعذّر تشغيل {n} من {total} حالة.",
        "answer_accepted": "منها {n} قبلها صاحب المشروع، وسببه مكتوب عند كل حالة.",
        "answer_only_accepted": "وكلها قبلها صاحب المشروع، وسببه مكتوب عند كل حالة.",
        "accepted": "مقبول من صاحب المشروع", "log": "آخر ما كتبه التطبيق في سجله", "warnings": "ملاحظات عن هذا التشغيل",
        "could_not": "تعذّر تشغيلها", "left_out": "لم تُضبط في ملف الإعداد",
        "stops": "عميل دفع ولم يأخذ شيئًا عند {bug} من أصل {total} نقطة توقف.",
        "summary": "الملخص", "findings": "خلل في هذا التطبيق", "general": "مشكلات عامة",
        "of": "{a} من {b}", "or": " أو ", "depends": "يعتمد على قرارك", "customers": "عدد العملاء",
        "credits": "الرصيد: المفروض {e}، الموجود {f}", "sub": "الاشتراك: المفروض {e}، الموجود {f}",
        "plan": "الخطة: المفروض {e}، الموجودة {f}", "has": {True: "يعمل", False: "متوقف", None: "لا يوجد حساب"},
        "no_account": "لا يوجد حساب", "comma": "، ", "semicolon": "؛ ", "backup": "بعد رجوع نسخة احتياطية",
        "not_tested": "ما لم يُفحص", "questions": "أسئلة تحتاج قرارك", "all": "كل الحالات",
        "what": "ماذا حدث للعميل", "times": "كم مرة", "repro": "كيف يعيده المطور",
        "fix": "الإصلاح المقترح", "case": "الحالة", "verdict": "النتيجة", "detail": "التفصيل التقني",
        "lost": "نقص حقهم", "gained": "رجع لهم ما ليس لهم", "repair": "الإصلاح الذي نجح في التجربة",
        "none": "لا أحد",
        "verdicts": {"ok": "سليم", "bug": "خلل", "not_tested": "لم يُفحص", "needs_decision": "يحتاج قرارك"},
        "how_read": "كيف تُقرأ النتائج: كل حالة نتيجتها واحدة من أربع. ما لم يعمل لا يُكتب سليمًا أبدًا. "
                    "المفروض يُحسب من المال الذي دفعه العميل، ولا يؤخذ من التطبيق.",
        "control": "قبل كل حالة دفعة عادية ناجحة، للتأكد من أن البيئة نفسها سليمة.",
        "q": {
            "refund_full": "إذا استرجع العميل كل المبلغ، هل يُسحب منه ما اشتراه أم يبقى له؟",
            "refund_partial": "إذا استرجع العميل جزءًا من المبلغ، هل يُسحب منه ما اشتراه أم يبقى له؟",
            "dispute_open": "إذا فتح البنك اعتراضًا وسحب المال، هل يبقى للعميل ما اشتراه حتى يُحسم الاعتراض؟",
            "dispute_lost": "إذا خسرت الاعتراض البنكي، هل يُسحب من العميل ما اشتراه؟",
            "bank_debit_pending": "أثناء انتظار الخصم البنكي (أيام)، هل يأخذ العميل ما اشتراه أم ينتظر وصول المال؟",
            "subscription_past_due": "إذا فشل تجديد الاشتراك وStripe ما زال يحاول، هل يبقى الوصول للعميل؟",
            "subscription_canceled_now": "إذا أُلغي الاشتراك فورًا قبل نهاية المدة المدفوعة، هل يبقى الوصول حتى نهايتها أم يُقطع الآن؟",
        },
        "q_hint": "اكتب جوابك في ملف الإعداد تحت policy، وستُحكم الحالة عليه في التشغيل القادم.",
    },
    "en": {
        "dir": "ltr", "title": "Paid Access Review", "generated": "Run date",
        "app": "App", "tool": "Tool", "runs": "Runs",
        "answer_bug": "{n} of {total} cases show a fault.",
        "answer_general": "{n} of them are general problems of any app that works this way, not defects of this app.",
        "answer_only_general": "All of them are general problems of any app that works this way, not defects of this app.",
        "answer_ok": "We found no fault in what was checked.",
        "answer_nothing": "Nothing was checked, so this report says nothing about the app.",
        "answer_incomplete": "The result is incomplete: {n} of {total} cases could not run.",
        "answer_accepted": "{n} of them are accepted by the owner; the reason is with each case.",
        "answer_only_accepted": "All of them are accepted by the owner; the reason is with each case.",
        "accepted": "Accepted by the owner", "log": "The end of the app's log", "warnings": "Notes on this run",
        "could_not": "Could not run", "left_out": "Left out in the settings file",
        "stops": "A customer paid and got nothing at {bug} of {total} stop points.",
        "summary": "Summary", "findings": "Faults in this app", "general": "General problems",
        "of": "{a} of {b}", "or": " or ", "depends": "depends on your decision", "customers": "customers",
        "credits": "Credits: expected {e}, found {f}", "sub": "Subscription access: expected {e}, found {f}",
        "plan": "Plan: expected {e}, found {f}", "has": {True: "on", False: "off", None: "no account"},
        "no_account": "no account", "comma": ", ", "semicolon": "; ", "backup": "After a backup is restored",
        "not_tested": "Not tested", "questions": "Questions for you", "all": "All cases",
        "what": "What happened to the customer", "times": "How often", "repro": "How a developer reproduces it",
        "fix": "Suggested fix", "case": "Case", "verdict": "Result", "detail": "Detail",
        "lost": "Customers who lost something they paid for", "gained": "Customers who got back something no longer theirs",
        "repair": "Repair that worked in the test", "none": "nobody",
        "verdicts": {"ok": "OK", "bug": "Fault", "not_tested": "Not tested", "needs_decision": "Needs your decision"},
        "how_read": "How to read this: every case has one of four results. Anything that did not run is never "
                    "marked OK. What a customer should have is worked out from the money, never from the app.",
        "control": "Each case starts with a normal successful payment, to show the environment works.",
        "q": {
            "refund_full": "When a customer is refunded in full, do they lose what they bought, or keep it?",
            "refund_partial": "When a customer is refunded in part, do they lose what they bought, or keep it?",
            "dispute_open": "While a bank dispute is open and the money is withdrawn, does the customer keep what they bought?",
            "dispute_lost": "When you lose a bank dispute, does the customer lose what they bought?",
            "bank_debit_pending": "While a bank debit is pending (days), does the customer get what they bought, or wait for the money?",
            "subscription_past_due": "When a renewal fails and Stripe is still retrying, does the customer keep access?",
            "subscription_canceled_now": "When a subscription is canceled at once, before the paid period ends, does access last until the period ends or stop now?",
        },
        "q_hint": "Write your answer under `policy` in the settings file; the next run judges the case against it.",
    },
}

# What happened and how to fix it, by case. Written per language, not translated word for word.
ADVICE = {
    "A1": {"ar": ("دفع العميل بشكل عادي ولم يطابق ما أخذه ما دفع مقابله.",
                  "راجع معالج checkout.session.completed وinvoice.paid، وتأكد أن معرّف السعر في الإعدادات هو نفسه في التطبيق."),
           "en": ("A normal payment went through and the customer does not have what it buys.",
                  "Check the handlers for checkout.session.completed and invoice.paid, and that the price ids in the "
                  "settings file are the ones the app knows.")},
    "A2": {"ar": ("لم يدفع العميل، ومع ذلك أخذ ما لم يدفع ثمنه.",
                  "امنح الوصول فقط عندما تكون payment_status في الجلسة paid."),
           "en": ("The customer did not pay and still got access.",
                  "Grant access only when the session's payment_status is paid.")},
    "A3": {"ar": ("وصل جزء من المبلغ فقط، ومع ذلك أخذ العميل ما اشتراه كاملًا.",
                  "امنح الوصول عندما يُدفع المبلغ كاملًا، وليس عند وصول أي مبلغ."),
           "en": ("Only part of the amount arrived and the customer got the whole purchase.",
                  "Grant access when the full amount is paid, not when any money arrives.")},
    "A4": {"ar": ("قبل التطبيق حدثًا مزورًا، فأخذ عميل ما لم يدفع ثمنه.",
                  "تحقق من توقيع Stripe-Signature على نص الطلب الأصلي قبل أي خطوة أخرى، وارفض الطلب إذا لم يكن صحيحًا."),
           "en": ("The app accepted a forged event and gave access nobody paid for.",
                  "Verify Stripe-Signature on the raw request body before anything else, and reject the request when "
                  "it does not match.")},
    "A5": {"ar": ("فتح العميل صفحة النجاح بدون أن يدفع، فأخذ الوصول.",
                  "اقرأ الجلسة من Stripe عند فتح الصفحة، ولا تمنح شيئًا إلا إذا كانت مدفوعة."),
           "en": ("Opening the success page without paying gave the customer access.",
                  "Read the session from Stripe when the page opens, and grant nothing unless it is paid.")},
    "A6": {"ar": ("غيّر دفع عميل ما يملكه عميل آخر.",
                  "حدد صاحب الدفعة من معرّف العميل في Stripe، وليس من قيمة يرسلها المتصفح."),
           "en": ("One customer's payment changed what another customer has.",
                  "Find the payer by the Stripe customer id, never by a value the browser sends.")},
    "A7": {"ar": ("دفع عميل لأول مرة وأغلق المتصفح قبل أن يرجع إلى الموقع. وصلت كل الأحداث، ولم يأخذ شيئًا.",
                  "عالج checkout.session.completed في الـ webhook كما تعالجه صفحة النجاح، واعرف صاحب الدفعة من client_reference_id أو metadata."),
           "en": ("A customer paid for the first time and closed the browser before it came back. Every event arrived, and they have nothing.",
                  "Handle checkout.session.completed in the webhook as the success page does, and find the payer by client_reference_id or metadata.")},
    "B3": {"ar": ("يصف حدثان مختلفان الدفعة نفسها، فحُسبت مرتين.",
                  "امنح الرصيد عند نوع واحد من الأحداث، أو اربط المنح برقم الفاتورة وليس برقم الحدث."),
           "en": ("Two different events describe one payment, and it was counted twice.",
                  "Grant on one event type only, or tie the grant to the invoice id instead of the event id.")},
    "B4": {"ar": ("وصلت أحداث شراء قديم بعد شراء أحدث منه، فضاع أحدهما.",
                  "لا تتجاهل حدثًا لأن حدثًا أحدث منه وصل قبله. اربط كل منح بدفعته."),
           "en": ("The events of an earlier purchase arrived after a later one, and one of them was lost.",
                  "Do not skip an event because a newer one came first; tie each grant to its own payment.")},
    "D1": {"ar": ("الخصم البنكي لم يصل بعد، ووصول العميل لا يطابق سياستك المكتوبة.",
                  "افحص payment_status عند checkout.session.completed: إذا كانت unpaid فطبّق سياستك، وانتظر حدث وصول المال."),
           "en": ("The bank debit has not arrived yet, and the customer's access does not follow your written policy.",
                  "Check payment_status on checkout.session.completed: while it is unpaid, apply your policy and wait "
                  "for the event that says the money arrived.")},
    "D2": {"ar": ("نجح الخصم البنكي بعد أيام، ولم يأخذ العميل ما دفع مقابله.",
                  "عالج checkout.session.async_payment_succeeded كما تعالج أي دفعة ناجحة."),
           "en": ("The bank debit succeeded days later and the customer does not have what they paid for.",
                  "Handle checkout.session.async_payment_succeeded like any other successful payment.")},
    "D3": {"ar": ("فشل الخصم البنكي بعد أيام، وبقي للعميل ما لم يصل ثمنه.",
                  "عالج checkout.session.async_payment_failed واسحب ما أُعطي أثناء الانتظار."),
           "en": ("The bank debit failed days later and the customer kept what was never paid for.",
                  "Handle checkout.session.async_payment_failed and take back what was given while waiting.")},
    "E1": {"ar": ("رجع المال للعميل، وما بقي عنده لا يطابق سياستك المكتوبة في الاسترجاع.",
                  "عالج charge.refunded وطبّق سياستك. إذا كان التطبيق لا يستقبل هذا الحدث، فأضفه في إعدادات Stripe أيضًا."),
           "en": ("The money went back to the customer, and what they still have does not follow your written refund policy.",
                  "Handle charge.refunded and apply your policy. If the app does not receive that event, also enable "
                  "it in your Stripe webhook settings.")},
    "E3": {"ar": ("سحب البنك المال بسبب اعتراض، وما بقي عند العميل لا يطابق سياستك المكتوبة.",
                  "عالج charge.dispute.created وcharge.dispute.closed وطبّق سياستك عند كل منهما."),
           "en": ("The bank took the money back in a dispute, and what the customer has does not follow your written policy.",
                  "Handle charge.dispute.created and charge.dispute.closed, and apply your policy at each.")},
    "F1": {"ar": ("ألغى العميل اشتراكه بنهاية المدة، ولم يستمر وصوله حتى نهايتها، أو لم يتوقف بعدها.",
                  "أبقِ الوصول ما دام الاشتراك active مع cancel_at_period_end، وأوقفه عند customer.subscription.deleted."),
           "en": ("The customer canceled for the end of the period, and access did not last until then or did not stop after it.",
                  "Keep access while the subscription is active with cancel_at_period_end, and end it on "
                  "customer.subscription.deleted.")},
    "F2": {"ar": ("أُلغي الاشتراك فورًا، ووصول العميل لا يطابق سياستك المكتوبة.",
                  "عالج customer.subscription.deleted، وقرر من سياستك هل يتوقف الوصول الآن أم بنهاية المدة المدفوعة."),
           "en": ("The subscription was canceled at once, and the customer's access does not follow your written policy.",
                  "Handle customer.subscription.deleted, and let your policy decide whether access stops now or at "
                  "the end of the paid period.")},
    "F3": {"ar": ("فشل تجديد الاشتراك، ووصول العميل بعدها غير صحيح.",
                  "طبّق سياستك عندما تصبح الحالة past_due، وأوقف الوصول عند customer.subscription.deleted."),
           "en": ("The renewal failed, and the customer's access afterwards is wrong.",
                  "Apply your policy when the status becomes past_due, and end access on customer.subscription.deleted.")},
    "F4": {"ar": ("فشل التجديد ثم نجح الدفع، ولم يرجع الوصول للعميل.",
                  "عند customer.subscription.updated وinvoice.paid اقرأ الاشتراك من Stripe، وأعد الوصول إذا رجع active."),
           "en": ("The renewal failed, a later attempt was paid, and the customer did not get access back.",
                  "On customer.subscription.updated and invoice.paid, read the subscription from Stripe and restore "
                  "access when it is active again.")},
    "F5": {"ar": ("غيّر العميل خطته، وبقي على الخطة القديمة أو فقد وصوله.",
                  "عند customer.subscription.updated اقرأ السعر من عناصر الاشتراك، واحفظ الخطة التي يقابلها."),
           "en": ("The customer changed plan and stayed on the old one or lost access.",
                  "On customer.subscription.updated, read the price from the subscription's items and store the plan it maps to.")},
    "G1": {"ar": ("رجعت نسخة احتياطية أقدم من دفعة، ولم تُرجع إعادة إرسال الأحداث حق العميل.",
                  "احفظ أرقام الأحداث المعالجة في قاعدة البيانات نفسها مع الرصيد، حتى ترجع معه ولا تُتجاهل الأحداث المعادة."),
           "en": ("A backup older than a payment was restored, and resending the events did not give the customer their due.",
                  "Keep the ids of handled events in the same database as the credits, so both go back together and "
                  "resent events are not skipped.")},
    "G2": {"ar": ("رجعت نسخة احتياطية أقدم من استرجاع، فعاد للعميل ما استرد ثمنه، ولم تصلحه إعادة الإرسال.",
                  "عالج charge.refunded (انظر E1)، ثم أعد إرسال كل الأحداث بعد وقت النسخة بترتيبها، وليس المدفوعات وحدها."),
           "en": ("A backup older than a refund was restored: the customer got back what they were refunded for, and "
                  "resending did not repair it.",
                  "Handle charge.refunded (see E1), then resend every event since the backup in order, not only payments.")},
    "B1": {"ar": ("وصل الحدث نفسه مرتين فأخذ العميل الرصيد مرتين.",
                  "احفظ رقم الحدث (evt_...) قبل منح الرصيد، وتجاهل أي حدث رقمه محفوظ."),
           "en": ("The same event arrived twice and the customer was credited twice.",
                  "Record the event id (evt_...) and skip any event whose id is already recorded.")},
    "B2": {"ar": ("وصلت نسختان من الحدث في اللحظة نفسها فأخذ العميل الرصيد مرتين.",
                  "اجعل حفظ رقم الحدث قيدًا فريدًا في قاعدة البيانات، حتى تفشل النسخة الثانية ولا تمنح شيئًا."),
           "en": ("Two copies of the event arrived at once and the customer was credited twice.",
                  "Make the stored event id a unique key, so the second copy fails instead of granting again.")},
    "B5": {"ar": ("وصل حدث قديم بعد حدث أحدث منه، فرجع للعميل اشتراك ملغى.",
                  "لا تبنِ حالة الاشتراك من محتوى الحدث. اقرأ الاشتراك من Stripe عند كل حدث واكتب ما تقرؤه."),
           "en": ("An older event arrived after a newer one and brought a canceled subscription back.",
                  "Do not build subscription state from event payloads; fetch the subscription from Stripe on every event.")},
    "B6": {"ar": ("دفع العميل ولم يصل أي إشعار، فلم يأخذ شيئًا ولا يوجد طريق آخر يعطيه حقه. "
                  "هذه مشكلة عامة في كل تطبيق يمنح الوصول من الإشعارات وحدها، وليست عيبًا خاصًا بهذا التطبيق.",
                  "امنح الوصول أيضًا من صفحة النجاح بعد التحقق من الجلسة في Stripe، أو شغّل مطابقة دورية مع Stripe."),
           "en": ("The customer paid and no webhook arrived, so they got nothing and nothing else grants it. "
                  "This is a general problem of any app that grants access only from webhooks, not a defect "
                  "specific to this app.",
                  "Also fulfil from the success page after checking the session with Stripe, or reconcile with Stripe on a schedule.")},
    "C1": {"ar": ("توقف التطبيق بين خطوتين في قاعدة البيانات. سُجل الحدث على أنه عولج، ولم يُضف الرصيد، "
                  "وكل إعادة إرسال بعد ذلك تُتجاهل.",
                  "اجمع تسجيل الحدث ومنح الرصيد في معاملة واحدة (transaction)، حتى يحدثا معًا أو لا يحدث أيهما."),
           "en": ("The app stopped between two database steps. The event was recorded as handled, the credits were "
                  "never added, and every later redelivery was skipped.",
                  "Record the event and grant the credits in one database transaction, so both happen or neither does.")},
    "C2": {"ar": ("انقطعت قاعدة البيانات أثناء معالجة الحدث، ولم يُصلح ذلك إعادة الإرسال.",
                  "أرجع خطأ 5xx عند فشل قاعدة البيانات حتى يعيد Stripe الإرسال، ولا تسجل الحدث قبل نجاح المنح."),
           "en": ("The database dropped during processing and redelivery did not repair it.",
                  "Answer 5xx when the database fails so Stripe retries, and do not record the event before the grant succeeds.")},
    "G": {"ar": ("بعد رجوع النسخة الاحتياطية بقي العميل على حالة خاطئة حتى بعد إعادة إرسال الأحداث. "
                 "هذه مشكلة عامة في استعادة أي نسخة احتياطية، وليست عيبًا خاصًا بهذا التطبيق: ما حدث بعد وقت "
                 "النسخة ولا يعرفه Stripe (استعمال الرصيد، أو حساب سُجّل بعدها) لا يرجع بإعادة الإرسال.",
                 "أعد إرسال كل الأحداث التي وقعت بعد وقت النسخة، بترتيبها، وليس المدفوعات وحدها. "
                 "واحفظ ما لا يعرفه Stripe (استعمال الرصيد والحسابات الجديدة) في سجل خاص بك خارج قاعدة البيانات "
                 "حتى تعيد تطبيقه بعد الاستعادة."),
          "en": ("After the backup was restored the customer stayed wrong even after events were resent. "
                 "This is a general problem of restoring any backup, not a defect specific to this app: what "
                 "happened after the backup and Stripe does not know (credit usage, an account created since) "
                 "does not come back by resending events.",
                 "Resend every event since the backup time, in order, not only payments. Keep what Stripe does "
                 "not know (credit usage, new accounts) in your own log outside the database, so you can apply "
                 "it again after a restore.")},
}
ADVICE["E2"], ADVICE["G5"] = ADVICE["E1"], ADVICE["G2"]

# Faults that come from the way an app is built around webhooks, or from restoring
# any backup. The report lists them apart from faults of the app itself.
RESTORE = ("G3", "G4", "G6")  # usage and new accounts, which Stripe does not know
GENERAL = {"B6", "G"}

@cache
def _fonts() -> str:
    """The fonts travel inside the file, so a report looks the same on every device."""
    out = []
    for family, stem in (("Arimo", "arimo-latin"), ("Noto Naskh Arabic", "noto-naskh-arabic-arabic")):
        for weight in (400, 700):
            data = (Path(__file__).parent / "fonts" / f"{stem}-{weight}-normal.woff2").read_bytes()
            out.append(f'@font-face {{ font-family: "{family}"; font-weight: {weight}; '
                       f'src: url(data:font/woff2;base64,{base64.b64encode(data).decode()}) format("woff2"); }}')
    return "\n".join(out)


CSS = """
@page { size: A4; margin: 16mm 14mm; }
* { box-sizing: border-box; }
body { font-family: "Arimo", "Noto Naskh Arabic", Arial, "Liberation Sans", sans-serif;
       font-size: 11pt; line-height: 1.55; color: #1d1d1f; max-width: 190mm; margin: 0 auto; padding: 8mm 0; }
body[dir=rtl] { font-family: "Noto Naskh Arabic", "Arimo", "Traditional Arabic", serif; font-size: 12pt; }
h1 { font-size: 18pt; margin: 0 0 2mm; }
h2 { font-size: 13pt; margin: 8mm 0 2mm; padding-bottom: 1mm; border-bottom: 1px solid #c8c8c8; }
h3 { font-size: 11.5pt; margin: 5mm 0 1mm; }
.meta { color: #555; font-size: 9.5pt; }
.answer { font-size: 13pt; margin: 5mm 0; padding: 3mm 4mm; border: 1px solid #999; }
.answer b { display: block; }
table { width: 100%; border-collapse: collapse; margin: 2mm 0; font-size: 9.5pt; page-break-inside: auto; }
th, td { border: 1px solid #c8c8c8; padding: 1.2mm 2mm; vertical-align: top; text-align: start; }
th { background: #f0f0f0; }
tr { page-break-inside: avoid; }
pre { font-family: "DejaVu Sans Mono", Consolas, monospace; font-size: 8.5pt; white-space: pre-wrap; overflow-wrap: anywhere;
      border: 1px solid #c8c8c8; padding: 2mm 3mm; text-align: left; }
code { font-family: "DejaVu Sans Mono", Consolas, monospace; font-size: 8.5pt; direction: ltr; unicode-bidi: embed; }
.v-bug { font-weight: bold; } .v-not_tested { color: #555; }
h2, h3 { page-break-after: avoid; }
table.finding { page-break-inside: avoid; } table.finding th { width: 34mm; }
.small { font-size: 9pt; color: #444; }
ul { margin: 1mm 0; padding-inline-start: 6mm; }
@media screen and (max-width: 680px) {
  body { padding: 20px 16px; overflow-wrap: anywhere; }
  table.finding, table.finding tbody, table.finding tr, table.finding th, table.finding td { display: block; width: auto; }
  table.finding th { border-bottom: 0; } table.finding td { border-bottom: 0; }
  table.finding tr:last-child td { border-bottom: 1px solid #c8c8c8; }
  table.all { table-layout: fixed; } table.all th:nth-child(1) { width: 34%; } table.all th:nth-child(2) { width: 19%; }
  th, td { padding: 6px 7px; overflow-wrap: break-word; }
}
"""

TEMPLATE = """<!DOCTYPE html>
<html lang="{{ lang }}"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>{{ t.title }}</title><style>{{ css | safe }}</style></head>
<body dir="{{ t.dir }}">
<h1>{{ t.title }}</h1>
<div class="meta">{{ t.app }}: <bdi>{{ app }}</bdi> · {{ t.generated }}: <bdi dir="ltr">{{ date }}</bdi> · {{ t.tool }}: <bdi dir="ltr">paid-access-review {{ version }}</bdi>{% if runs > 1 %} · {{ t.runs }}: {{ runs }}{% endif %}</div>
<div class="answer">{% for a in answer %}{% if loop.first %}<b>{{ a }}</b>{% else %}{{ a }} {% endif %}{% endfor %}</div>
{% if log %}<h2>{{ t.log }}</h2><pre dir="ltr">{{ log }}</pre>{% endif %}
<p class="small">{{ t.how_read }} {{ t.control }}</p>
{% if warnings %}<h2>{{ t.warnings }}</h2><ul>{% for w in warnings %}<li>{{ w }}</li>{% endfor %}</ul>{% endif %}

{% if cases %}<h2>{{ t.summary }}</h2>
<table><tr>{% for v in ["bug","needs_decision","not_tested","ok"] %}<th>{{ t.verdicts[v] }}</th>{% endfor %}</tr>
<tr>{% for v in ["bug","needs_decision","not_tested","ok"] %}<td>{{ counts[v] }}</td>{% endfor %}</tr></table>

{% for heading, items in [(t.findings, findings), (t.general, general)] %}{% if items %}<h2>{{ heading }}</h2>
{% for f in items %}<h3>{{ f.ids | join(t.comma) }}. {{ f.title }}</h3>
<table class="finding">
<tr><th>{{ t.what }}</th><td>{{ f.what }}</td></tr>
<tr><th>{{ t.times }}</th><td>{{ f.times }}</td></tr>
<tr><th>{{ t.repro }}</th><td><code dir="ltr">par run {{ config_file }} --cases {{ f.ids | join(' ') }}</code></td></tr>
<tr><th>{{ t.fix }}</th><td>{{ f.fix }}</td></tr>
{% if f.accepted %}<tr><th>{{ t.accepted }}</th><td>{% for a in f.accepted %}<bdi>{{ a }}</bdi>{% if not loop.last %}<br>{% endif %}{% endfor %}</td></tr>{% endif %}
<tr><th>{{ t.detail }}</th><td><ul>{% for d in f.details %}<li>{% if d.label %}<bdi dir="ltr">{{ d.label }}</bdi><br>{% endif %}{{ d.text }}</li>{% endfor %}</ul></td></tr>
</table>{% endfor %}{% endif %}{% endfor %}

{% if backup %}<h2>{{ t.backup }}</h2>
<table><tr><th>{{ t.case }}</th><th>{{ t.lost }}</th><th>{{ t.gained }}</th><th>{{ t.repair }}</th></tr>
{% for b in backup %}<tr><td>{{ b.id }}. {{ b.title }}</td><td>{{ b.lost }}</td><td>{{ b.gained }}</td><td>{{ b.repair }}</td></tr>{% endfor %}
</table>{% endif %}

{% if not_tested %}<h2>{{ t.not_tested }}</h2>
{% for heading, bad in [(t.could_not, true), (t.left_out, false)] %}{% set some = not_tested | selectattr("bad", "equalto", bad) | list %}{% if some %}<h3>{{ heading }}</h3><ul>
{% for n in some %}<li>{{ n.head }}: <bdi dir="{{ n.dir }}">{{ n.why }}</bdi></li>{% endfor %}</ul>{% endif %}{% endfor %}{% endif %}

{% if questions %}<h2>{{ t.questions }}</h2><ul>
{% for q in questions %}<li>{{ q }}</li>{% endfor %}</ul><p class="small">{{ t.q_hint }}</p>{% endif %}

<h2>{{ t.all }}</h2>
<table class="all"><tr><th>{{ t.case }}</th><th>{{ t.verdict }}</th><th>{{ t.detail }}</th></tr>
{% for c in cases %}<tr><td>{{ c.id }}. {{ c.title }}</td><td class="v-{{ c.verdict }}">{{ t.verdicts[c.verdict] }}</td><td class="small" dir="{{ c.dir }}">{{ c.detail }}</td></tr>{% endfor %}
</table>{% endif %}
</body></html>
"""


def _anon(text: str, secrets_: dict[str, str]) -> str:
    def sub(pattern, prefix):
        nonlocal text
        for m in sorted(set(re.findall(pattern, text))):
            if m not in secrets_:
                secrets_[m] = f"{prefix}{len(secrets_) + 1}"
            text = text.replace(m, secrets_[m])
    sub(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+", "customer-")
    sub(r"\b(?:cus|evt|in|pi|ch|cs|sub|re|dp|il|li)_par[0-9a-f]{20}\b", "id-")
    return text


def _dir(text: str) -> str:
    """Writing direction of a detail line: technical logs are in English."""
    return "rtl" if re.search("[\u0600-\u06ff]", text or "") else "ltr"


def _difference(check: dict, t: dict) -> str:
    """What the customer should have and what they have, in the report's language."""
    exp, act, parts = check["expected"], check["actual"], []
    any_of = (lambda values: t["or"].join(str(v) for v in values))
    if act.get("credits") not in exp["credits"]:
        found = act.get("credits")
        parts.append(t["credits"].format(e=any_of(exp["credits"]), f=t["no_account"] if found is None else found))
    if act.get("subscribed") is not None and act["subscribed"] not in exp["subscribed"]:
        parts.append(t["sub"].format(e=any_of(t["has"][v] for v in exp["subscribed"]), f=t["has"][act["subscribed"]]))
    elif exp.get("plan") and act.get("plan") and act["plan"] != exp["plan"]:
        parts.append(t["plan"].format(e=exp["plan"], f=act["plan"]))
    return "; ".join(parts)


def _backup_row(c: dict, title: str, t: dict, lang: str) -> dict:
    after = [k for k in c["checks"] if k["label"].startswith("after restore")]
    repair = {n: [k for k in c["checks"] if k["label"].startswith(f"repair {n}")] for n in (1, 2)}
    if c["verdict"] == "needs_decision":  # nobody said what a refund takes away, so nothing here is right or wrong yet
        return {"id": c["id"], "title": title, "lost": t["depends"], "gained": t["depends"], "repair": t["depends"]}
    lost = gained = 0
    for k in after:
        if k["verdict"] != "bug":
            continue
        found, least = k["actual"].get("credits"), min(k["expected"]["credits"] or [0])
        no_access = k["actual"].get("subscribed") is False and k["expected"]["subscribed"] == [True]
        if found is None or found < least or no_access:
            lost += 1
        else:
            gained += 1
    ok = {n: bool(ks) and all(k["verdict"] in ("ok", "needs_decision") for k in ks) for n, ks in repair.items()}
    words = {"ar": {(True, True): "إعادة الإرسال بالطريقتين", (True, False): "إعادة كل الأحداث بالترتيب",
                    (False, True): "إعادة المدفوعات وحدها", (False, False): "لم ينجح أي إصلاح بإعادة الإرسال"},
             "en": {(True, True): "both ways of resending", (True, False): "resending every event, in order",
                    (False, True): "resending payments only", (False, False): "no resending repaired it"}}
    count = (lambda n: t["of"].format(a=n, b=len(after)) if n else t["none"])
    return {"id": c["id"], "title": title, "lost": count(lost), "gained": count(gained),
            "repair": words[lang][(ok[1], ok[2])]}


def _verdict_counts(cases):
    out = {"ok": 0, "bug": 0, "not_tested": 0, "needs_decision": 0}
    for c in cases:
        out[c["verdict"]] += 1
    return out


def _merge(docs: list[dict]) -> list[dict]:
    """Several runs of the same cases: keep a case's result only if every run agrees."""
    by_id: dict[str, list[dict]] = {}
    for d in docs:
        for c in d["cases"]:
            by_id.setdefault(c["id"], []).append(c)
    merged = []
    for cid, runs in by_id.items():
        c = dict(runs[0])
        verdicts = {r["verdict"] for r in runs}
        c["runs"] = len(runs)
        if len(verdicts) > 1:
            c["verdict"], c["could_not_run"], c["points_total"] = "not_tested", True, 0
            c["checks"] = [{"label": "", "reasons": [say("disagreed", verdicts=", ".join(sorted(verdicts)))], "questions": [], "verdict": "not_tested"}]
        c["could_not_run"] = any(r.get("could_not_run") for r in runs) or c.get("could_not_run", False)
        merged.append(c)
    return merged


def build(docs: list[dict], lang: str, anonymize: bool = False) -> str:
    t = T[lang]
    words = in_arabic if lang == "ar" else str
    cases = _merge(docs)
    accepted = docs[0].get("accepted") or {}
    stopped = next((d["stopped"] for d in docs if d.get("stopped")), None)
    counts = _verdict_counts(cases)
    app = "—" if anonymize else docs[0].get("label") or docs[0]["config"]
    title = (lambda c: c["title_ar"] if lang == "ar" else c["title_en"])

    findings, general, backup, not_tested, questions = [], [], [], [], []
    stop_bug = stop_total = 0
    for c in cases:
        checks = [k for k in c["checks"] if not k.get("info")]
        if c["points_total"]:
            stop_bug += c["points_bug"]
            stop_total += c["points_total"]
        if c["verdict"] == "bug":
            key = "G" if c["id"] in RESTORE else c["id"]
            what, fix = ADVICE[key][lang]
            bad = [k for k in checks if k["verdict"] == "bug"]
            times = (t["stops"].format(bug=c["points_bug"], total=c["points_total"]) if c["points_total"]
                     else t["of"].format(a=len(bad), b=len(checks)))
            details = [{"label": k["label"], "text": _difference(k, t)} for k in bad][:6]
            if len(bad) > 6:
                details.append({"label": "", "text": f"+{len(bad) - 6}"})
            same = next((f for f in general if key == "G" and f["key"] == "G"), None)
            if same:  # one restore problem, one piece of advice, however many cases show it
                same["ids"].append(c["id"])
                same["accepted"] += [f"{c['id']}: {accepted[c['id']]}"] if c["id"] in accepted else []
                same["bad"], same["checked"] = same["bad"] + len(bad), same["checked"] + len(checks)
                same["times"] = t["of"].format(a=same["bad"], b=same["checked"])
                same["details"] += [dict(d, label=f"{c['id']}, {d['label']}") for d in details]
            else:
                one = {"key": key, "ids": [c["id"]], "title": t["backup"] if key == "G" else title(c),
                       "what": what, "fix": fix, "times": times, "details": details,
                       "accepted": [f"{c['id']}: {accepted[c['id']]}"] if c["id"] in accepted else [],
                       "bad": len(bad), "checked": len(checks)}
                if key == "G":
                    one["details"] = [dict(d, label=f"{c['id']}, {d['label']}") for d in details]
                (general if key in GENERAL else findings).append(one)
        if c["group"] == "G" and c["verdict"] != "not_tested":
            backup.append(_backup_row(c, title(c), t, lang))
        if c["verdict"] == "not_tested":
            why = t["semicolon"].join(words(r) for r in dict.fromkeys(r for k in checks for r in k.get("reasons", []))) or "; ".join(c.get("notes", []))
            not_tested.append({"head": f"{c['id']}. {title(c)}", "why": why, "dir": _dir(why), "bad": bool(c.get("could_not_run"))})
        for k in checks:
            for q in k.get("questions", []):
                text = t["q"].get(q, q)
                if text not in questions:
                    questions.append(text)

    n_bug = counts["bug"]
    answer = [t["stops"].format(bug=stop_bug, total=stop_total)] if stop_bug else []
    if n_bug:
        answer.append(t["answer_bug"].format(n=n_bug, total=len(cases)))
        if general:
            answer.append(t["answer_general"].format(n=sum(len(f["ids"]) for f in general))
                          if findings else t["answer_only_general"])
        n_accepted = sum(c["verdict"] == "bug" and c["id"] in accepted for c in cases)
        if n_accepted:
            answer.append(t["answer_only_accepted"] if n_accepted == n_bug else t["answer_accepted"].format(n=n_accepted))
    n_missing = sum(bool(c.get("could_not_run")) for c in cases)
    if stopped or not any(counts[v] for v in ("ok", "bug", "needs_decision")):
        answer = [t["answer_nothing"], words(stopped["reason"]) if stopped else ""]
    elif n_missing:
        answer.append(t["answer_incomplete"].format(n=n_missing, total=len(cases)))
    elif not n_bug:
        answer = [t["answer_ok"]]

    rows = []
    for c in cases:
        checks = [k for k in c["checks"] if not k.get("info")]
        if c["points_total"]:
            detail = t["stops"].format(bug=c["points_bug"], total=c["points_total"])
        elif c["verdict"] == "bug":
            detail = "; ".join(dict.fromkeys(_difference(k, t) for k in checks if k["verdict"] == "bug"))
        elif c["verdict"] == "not_tested":
            detail = t["semicolon"].join(words(r) for r in dict.fromkeys(r for k in checks for r in k["reasons"]))[:300]
        elif c["evidence"]:
            detail = c["evidence"][0][:300]
        else:
            detail = ""
        rows.append({"id": c["id"], "title": title(c), "verdict": c["verdict"], "detail": detail, "dir": _dir(detail)})

    out = Environment(autoescape=True).from_string(TEMPLATE).render(
        lang=lang, t=t, css=_fonts() + CSS, app=app, date=docs[0]["started"][:10], version=docs[0]["version"],
        runs=len(docs), answer=answer, counts=counts, findings=findings, general=general, backup=backup,
        not_tested=not_tested, questions=questions, cases=rows, log="" if anonymize or not stopped else stopped["log"],
        warnings=[words(w) for w in dict.fromkeys(w for d in docs for w in d.get("warnings", []))],
        config_file="paid-access-review.yaml")
    if anonymize:
        out = _anon(out, {})
    return out


def write_report(docs: list[dict], out: Path, anonymize: bool = False) -> list[Path]:
    out = Path(out)
    stem = out.with_suffix("")
    stem.parent.mkdir(parents=True, exist_ok=True)
    paths = []
    for lang in ("ar", "en"):
        p = stem.parent / f"{stem.name}.{lang}.html"
        p.write_text(build(docs, lang, anonymize))
        paths.append(p)
    return paths
