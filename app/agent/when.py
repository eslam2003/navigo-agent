"""Deterministic date/time parsing for reminders (Egyptian Arabic + English).

No LLM, no network: a small, testable grammar for the phrasings people actually use with the
Rawdah reminder assistant ("بكرة الساعة ٩ الصبح", "النهارده ٥ العصر", "بعد ساعتين",
"٢٠٢٦-١٢-١٥ ٠٩:٣٠", "tomorrow 9am", "in 2 hours"). It returns a wall-clock `datetime` (naive);
the caller localizes it with the configured reminder timezone to get an epoch.

Kept intentionally simple: if a phrasing is not understood, return None and let the bot ask the
user to rephrase, rather than guess a wrong time.
"""

import re
from datetime import datetime, timedelta

# Arabic-Indic and Eastern-Arabic digits -> ASCII
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")

_REL_UNITS = {
    "minute": 1 / 60,
    "hour": 1.0,
    "day": 24.0,
}
_AR_NUM_WORDS = {
    "دقيقة": 1,
    "دقيقتين": 2,
    "ساعة": 1,
    "ساعتين": 2,
    "يوم": 1,
    "يومين": 2,
    "اسبوع": 7 * 24,
    "أسبوع": 7 * 24,
}


def normalize(text: str) -> str:
    return text.translate(_DIGITS).strip()


# --- absolute: ISO or D/M[/Y] with optional time ------------------------------------------------
_ISO = re.compile(
    r"(?P<y>20\d{2})-(?P<mo>\d{1,2})-(?P<d>\d{1,2})(?:[ t]+(?P<h>\d{1,2}):(?P<mi>\d{2}))?"
)
_DMY = re.compile(
    r"(?<!\d)(?P<d>\d{1,2})[/.](?P<mo>\d{1,2})(?:[/.](?P<y>20\d{2}))?"
    r"(?:\s+(?P<h>\d{1,2})(?::(?P<mi>\d{2}))?)?"
)

# --- relative: "بعد N ساعة" / "in N hours" ------------------------------------------------------
_REL_EN = re.compile(r"\bin\s+(\d+)\s*(min(?:ute)?s?|hours?|hrs?|days?)\b", re.I)
_REL_AR_NUM = re.compile(r"بعد\s+(\d+)\s*(دقيقة|دقايق|ساعة|ساعات|يوم|ايام|أيام|اسبوع|أسبوع)")
_REL_AR_WORD = re.compile(r"بعد\s+(دقيقتين|ساعتين|يومين|ساعة|يوم|دقيقة|اسبوع|أسبوع)")

# --- day anchors --------------------------------------------------------------------------------
_DAY_AFTER = re.compile(r"(بعد بكرة|بعد بكره|بعد غد|day after tomorrow)", re.I)
_TOMORROW = re.compile(r"(بكرة|بكره|بكرا|tomorrow)", re.I)
_TODAY = re.compile(r"(النهارده|النهاردة|انهاردة|today)", re.I)

# --- clock time ---------------------------------------------------------------------------------
_PM = re.compile(r"(العصر|المسا|مساء|بالليل|الليل|المغرب|العشا|\bpm\b)", re.I)
_AM = re.compile(r"(الصبح|صباحا|صباحًا|الفجر|\bam\b)", re.I)
_NOON = re.compile(r"(الضهر|الظهر|noon)", re.I)
_AT_TIME = re.compile(r"(?:الساعة|الساعه|at\s+)?\s*(\d{1,2})(?::(\d{2}))?")
_HALF = re.compile(r"(ونص|and a half|:30)")
_QUARTER = re.compile(r"(وربع|quarter)")


def _apply_meridiem(text: str, hour: int) -> int:
    if _NOON.search(text) and hour == 12:
        return 12
    if _PM.search(text):
        return hour if hour >= 12 else hour + 12
    if _AM.search(text):
        return 0 if hour == 12 else hour
    return hour  # 24h or unqualified: take as written


def _clock(text: str) -> tuple[int, int] | None:
    """Return (hour, minute) if a time of day is present, else None."""
    if _NOON.search(text) and not re.search(r"\d", text):
        return 12, 0
    # prefer an explicit "الساعة N" / "at N", else the first bare 1-2 digit number
    m = re.search(r"(?:الساعة|الساعه|at)\s*(\d{1,2})(?::(\d{2}))?", text, re.I) or _AT_TIME.search(
        text
    )
    if not m:
        return None
    hour = int(m.group(1))
    if hour > 23:
        return None
    minute = int(m.group(2)) if m.lastindex and m.group(2) else 0
    if minute == 0:
        if _HALF.search(text):
            minute = 30
        elif _QUARTER.search(text):
            minute = 15
    hour = _apply_meridiem(text, hour)
    if hour > 23 or minute > 59:
        return None
    return hour, minute


def parse_when(text: str, now: datetime) -> datetime | None:
    """Parse a wall-clock datetime from Arabic/English. `now` is the current wall-clock time in
    the same timezone. Returns None if nothing concrete is found."""
    t = normalize(text)

    # 1) relative durations -> now + delta
    for rx, group_hours in (
        (_REL_EN, lambda m: int(m.group(1)) * _REL_UNITS[_en_unit(m.group(2))]),
        (_REL_AR_NUM, lambda m: int(m.group(1)) * _ar_unit_hours(m.group(2))),
        (_REL_AR_WORD, lambda m: _AR_NUM_WORDS[m.group(1)]),
    ):
        m = rx.search(t)
        if m:
            return (now + timedelta(hours=group_hours(m))).replace(second=0, microsecond=0)

    # 2) absolute date (ISO or D/M)
    for rx in (_ISO, _DMY):
        m = rx.search(t)
        if m:
            gd = m.groupdict()
            year = int(gd.get("y") or now.year)
            dt = _safe_date(year, int(gd["mo"]), int(gd["d"]))
            if dt is None:
                return None
            clock = _clock(t)
            hour, minute = clock if clock else (9, 0)
            if gd.get("h"):
                hour = _apply_meridiem(t, int(gd["h"]))
                minute = int(gd.get("mi") or 0)
            result = dt.replace(hour=hour, minute=minute)
            # D/M with no year that already passed -> next year
            if not gd.get("y") and result < now:
                result = result.replace(year=year + 1)
            return result

    # 3) day anchor + time of day
    clock = _clock(t)
    if _DAY_AFTER.search(t):
        day = now.date() + timedelta(days=2)
    elif _TOMORROW.search(t):
        day = now.date() + timedelta(days=1)
    elif _TODAY.search(t):
        day = now.date()
    elif clock:
        day = now.date()  # a bare time means today (rolled forward below if already passed)
    else:
        return None
    hour, minute = clock if clock else (9, 0)
    result = datetime(day.year, day.month, day.day, hour, minute)
    explicit_day = _TOMORROW.search(t) or _DAY_AFTER.search(t) or _TODAY.search(t)
    if result <= now and not explicit_day:
        result += timedelta(days=1)  # bare "الساعة ٨" when it's already 9pm -> tomorrow 8
    return result


def _en_unit(u: str) -> str:
    u = u.lower()
    if u.startswith("min"):
        return "minute"
    if u.startswith(("hour", "hr")):
        return "hour"
    return "day"


def _ar_unit_hours(u: str) -> float:
    if u.startswith("دق"):
        return 1 / 60
    if u.startswith("ساع"):
        return 1.0
    if u.startswith(("اسب", "أسب")):
        return 7 * 24.0
    return 24.0


def _safe_date(year: int, month: int, day: int) -> datetime | None:
    try:
        return datetime(year, month, day)
    except ValueError:
        return None
