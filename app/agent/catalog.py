"""Known sites and their services. Only approved sites may be listed here (see CLAUDE.md rule 5)."""

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ServiceDef:
    code: str
    name: str
    aliases: tuple[str, ...] = ()


@dataclass(frozen=True)
class SiteDef:
    key: str
    name: str
    adapter: str  # "playwright:<name>" for known adapters, "generic" for browser-use
    services: tuple[ServiceDef, ...] = field(default_factory=tuple)


MOCK_SITE = SiteDef(
    key="mock",
    name="MockBook",
    adapter="playwright:mock",
    services=(
        ServiceDef("passport", "Passport Renewal", ("passport", "جواز", "جواز السفر", "باسبور")),
        ServiceDef("visa", "Visa Appointment", ("visa", "فيزا", "تأشيرة", "تاشيرة")),
        ServiceDef("dental", "Dental Check-up", ("dental", "dentist", "teeth", "أسنان", "اسنان")),
    ),
)

SITES: dict[str, SiteDef] = {MOCK_SITE.key: MOCK_SITE}
DEFAULT_SITE = MOCK_SITE.key


def find_service(code: str | None, site: str = DEFAULT_SITE) -> ServiceDef | None:
    if not code:
        return None
    return next((s for s in SITES[site].services if s.code == code), None)
