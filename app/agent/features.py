"""Feature registry: the bot's top-level capabilities as DATA, not hard-coded special cases.

Each feature is one row here; the command menu (``app/bot/main.py``) and the help listing are built
from this tuple, so adding a capability (restaurants) means adding a row, not editing several
places. ``command`` is the Telegram slash command (empty for the conversational booking flow).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class Feature:
    key: str  # stable id: "booking" | "flights" | "rawdah" | "restaurants"
    command: str  # slash command without the leading "/", or "" if conversational only
    name_ar: str
    name_en: str
    desc_ar: str
    desc_en: str

    def name(self, lang: str) -> str:
        return self.name_ar if lang == "ar" else self.name_en

    def desc(self, lang: str) -> str:
        return self.desc_ar if lang == "ar" else self.desc_en


FEATURES: tuple[Feature, ...] = (
    Feature(
        "booking", "", "الحجوزات", "Bookings",
        "احجزلك مواعيد (جواز/فيزا/أسنان) على موقع الاختبار", "Book slots (passport/visa/dental)",
    ),
    Feature(
        "flights", "flight", "الطيران", "Flights",
        "ابحث واحجز رحلات طيران (تجريبي)", "Search and book flights (test)",
    ),
    Feature(
        "restaurants", "restaurants", "المطاعم", "Restaurants",
        "دوّرلك على مطاعم وأفكّرك تحجز", "Find restaurants and remind you to book",
    ),
    Feature(
        "rawdah", "rawdah", "الروضة", "Al-Rawdah",
        "مساعد حجز الروضة وتذكيرات", "Rawdah booking helper and reminders",
    ),
)  # fmt: skip

FEATURES_BY_KEY: dict[str, Feature] = {f.key: f for f in FEATURES}
