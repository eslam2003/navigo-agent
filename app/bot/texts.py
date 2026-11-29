"""All user-facing bot text. Arabic is Egyptian colloquial — never MSA ("عذراً، كيف يمكنني")."""

from datetime import date

from app.agent.catalog import SITES, find_service
from app.agent.intent import BookingIntent

_WEEKDAYS_AR = ["الاتنين", "التلات", "الأربع", "الخميس", "الجمعة", "السبت", "الحد"]
_TIME_AR = {"morning": "الصبح", "afternoon": "بعد الضهر", "evening": "بالليل"}

T = {
    "ar": {
        "help": (
            "أهلاً بيك! أنا NaviGo 👋\n"
            "قولّي عايز تحجز إيه بكلامك العادي، مثلاً:\n"
            "• «احجزلي أقرب ميعاد تجديد جواز سفر، ولو مفيش راقب وبلّغني»\n"
            "• «عايز كشف أسنان الأسبوع الجاي الصبح»\n\n"
            "مش هحجز ولا هدفع أي حاجة غير لما تدوس «تأكيد» بنفسك.\n"
            "الأوامر: /help /status /reset\n\nالخدمات المتاحة:\n{services}"
        ),
        "processing": "جاري المعالجة… ⏳",
        "ask_service": "تمام 👌 بس قولّي الأول عايز تحجز في أنهي خدمة؟\n{services}",
        "ask_date": "حلو، {service}. تحب ميعاد في يوم معيّن، ولا أقرب ميعاد متاح وخلاص؟",
        "summary_head": "تمام، فهمت إنك عايز:",
        "f_service": "• الخدمة: {v}",
        "f_date": "• الميعاد: {v}",
        "f_time": "• الوقت: {v}",
        "f_monitor": "• لو مفيش مواعيد: هراقبلك وأبلّغك",
        "nearest": "أقرب ميعاد متاح",
        "confirm_q": "مظبوط كده؟ (اكتب «اه» أو قولّي أغيّر إيه)",
        "next_step": (
            "الخطوة الجاية: هدخل موقع الحجز بحسابك، وأدوّر على المواعيد المتاحة، "
            "وأبعتلك أنسب ميعاد تأكّده بنفسك قبل ما أحجز أي حاجة.\n"
            "⏳ الحجز الأوتوماتيك لسه بيتجهّز وهيشتغل قريب جداً."
        ),
        "offer_monitor": ("تحب أسجّلك في المراقبة؟ أول ما ميعاد يفضى هبلّغك على طول. (اه / لا)"),
        "monitor_noted": "وسجّلت إنك عايز مراقبة لو مفيش مواعيد 👍",
        "monitor_saved": (
            "تمام، سجّلتك في المراقبة 👍 أول ما خاصية المراقبة تتفعّل هتشتغل على طلبك "
            "وهبلّغك أول ما ميعاد يظهر."
        ),
        "no_monitor": "ماشي، مش هراقب. لو احتجت حاجة قولّي.",
        "what_to_change": "ماشي، قولّي أغيّر إيه بالظبط؟ (الخدمة، اليوم، ولا الوقت)",
        "availability_not_yet": (
            "لسه مقدرش أشوف المواعيد المتاحة على الموقع بنفسي، الخاصية دي هتشتغل قريب."
        ),
        "unknown": ("معلش مش فاهم قصدك 😅 قولّي عايز تحجز إيه، مثلاً: «احجزلي أقرب ميعاد كشف أسنان»"),
        "status_empty": "مفيش طلبات شغالة دلوقتي.",
        "status_pending": "طلبك الحالي:\n{summary}",
        "cancelled": "تمام، لغيت الطلب. لو عايز حاجة تانية قولّي.",
        "reset": "تمام، بدأنا من الأول 👌",
        "heuristic_note": "(الذكاء الاصطناعي عليه ضغط دلوقتي، ففهمت طلبك بطريقة مبسطة.)",
    },
    "en": {
        "help": (
            "Hi! I'm NaviGo 👋\n"
            "Tell me what you want to book in plain words, e.g.:\n"
            '• "Book the nearest passport renewal slot; if none, monitor and notify me"\n'
            '• "Dental check-up next week, mornings"\n\n'
            "I never book or pay without you pressing Confirm.\n"
            "Commands: /help /status /reset\n\nAvailable services:\n{services}"
        ),
        "processing": "Processing… ⏳",
        "ask_service": "Sure 👌 Which service do you want to book?\n{services}",
        "ask_date": "Got it, {service}. Any specific day, or just the nearest available slot?",
        "summary_head": "Here's what I understood:",
        "f_service": "• Service: {v}",
        "f_date": "• Date: {v}",
        "f_time": "• Time: {v}",
        "f_monitor": "• If nothing is free: I'll monitor and notify you",
        "nearest": "nearest available",
        "confirm_q": 'Is that right? (reply "yes" or tell me what to change)',
        "next_step": (
            "Next step: I'll log in to the booking site with your account, look for free slots, "
            "and send you the best one to confirm yourself before anything is booked.\n"
            "⏳ Automatic booking is being finished and will be available very soon."
        ),
        "offer_monitor": "Want me to monitor and notify you as soon as a slot opens? (yes / no)",
        "monitor_noted": "I've noted that you want monitoring if nothing is free 👍",
        "monitor_saved": (
            "Done, you're on the monitoring list 👍 As soon as monitoring goes live it will run "
            "for your request and notify you when a slot appears."
        ),
        "no_monitor": "OK, no monitoring. Just tell me if you need anything.",
        "what_to_change": "OK, what should I change? (service, day, or time)",
        "availability_not_yet": (
            "I can't check live availability on the site yet; that's coming soon."
        ),
        "unknown": (
            'Sorry, I didn\'t get that 😅 Tell me what to book, e.g. "nearest dental check-up".'
        ),
        "status_empty": "You have no active requests.",
        "status_pending": "Your current request:\n{summary}",
        "cancelled": "OK, request cancelled.",
        "reset": "OK, starting over 👌",
        "heuristic_note": "(The AI is busy right now, so I used a simpler parser.)",
    },
}


def t(lang: str, key: str, **kw) -> str:
    return T.get(lang, T["en"])[key].format(**kw)


def services_list(lang: str) -> str:
    return "\n".join(f"• {s.display(lang)}" for site in SITES.values() for s in site.services)


def fmt_date(d: date, lang: str) -> str:
    if lang == "ar":
        return f"{_WEEKDAYS_AR[d.weekday()]} {d.day}/{d.month}"
    return d.strftime("%a %d %b")


def date_text(i: BookingIntent) -> str:
    lang = i.language
    if i.earliest and i.latest:
        if i.earliest == i.latest:
            return fmt_date(i.earliest, lang)
        sep = " لـ " if lang == "ar" else " to "
        pre = "من " if lang == "ar" else ""
        return pre + fmt_date(i.earliest, lang) + sep + fmt_date(i.latest, lang)
    if i.earliest:
        return ("من " if lang == "ar" else "from ") + fmt_date(i.earliest, lang)
    if i.latest:
        return ("قبل " if lang == "ar" else "before ") + fmt_date(i.latest, lang)
    return t(lang, "nearest")


def service_text(i: BookingIntent) -> str:
    svc = find_service(i.service, i.site)
    return svc.display(i.language) if svc else (i.service_text or "—")


def summary(i: BookingIntent) -> str:
    lang = i.language
    lines = [t(lang, "f_service", v=service_text(i)), t(lang, "f_date", v=date_text(i))]
    if i.time_of_day != "any":
        v = _TIME_AR[i.time_of_day] if lang == "ar" else i.time_of_day
        lines.append(t(lang, "f_time", v=v))
    if i.monitor_if_none:
        lines.append(t(lang, "f_monitor"))
    return "\n".join(lines)
