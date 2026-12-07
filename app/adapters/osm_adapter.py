"""OpenStreetMap restaurant discovery — NO API key, NO billing account, NO credit card.

DISCOVERY ONLY: the bot never books. Two public, keyless OSM services:

- **Nominatim** (geocoding) turns a city/area name into coordinates.
  Usage policy: https://operations.osmfoundation.org/policies/nominatim/ — absolute max 1 request
  per second, a descriptive ``User-Agent`` is REQUIRED (stock library agents are rejected), no
  autocomplete, no bulk. We send at most one geocode request per search.
- **Overpass API** queries OSM for ``amenity=restaurant`` around a point.
  Fair use (https://wiki.openstreetmap.org/wiki/Overpass_API): roughly 10k queries/day, HTTP 429
  when throttled; callers should cache and rate-limit. One Overpass request per search.

What we LOSE vs a commercial provider: OSM has **no ratings** and **no price level**. Opening
hours exist only where a mapper filled them in, and we show the raw ``opening_hours`` string
rather than computing "open now" (reliable open/closed needs a full opening_hours parser and is
often wrong on sparse data). We show name, cuisine, address, hours (when present) and a map link.

This is a plain HTTP client, not a ``SiteAdapter``: no login, no session, no booking. There is no
secret to configure or log — both endpoints are keyless.
"""

import logging
from dataclasses import dataclass

import httpx

from app.adapters.base import AdapterError
from app.core.config import get_settings

log = logging.getLogger(__name__)


class OsmError(AdapterError):
    """An OpenStreetMap (Overpass/Nominatim) call failed or returned something unusable."""


class OsmRateLimited(OsmError):
    """A public OSM endpoint throttled us (HTTP 429). Back off and try later."""


class OsmGeocodeError(OsmError):
    """Nominatim could not resolve the place name to coordinates."""


class OsmUnreachable(OsmError):
    """Could not reach the OSM endpoint at all (DNS failure, connection refused/timed out)."""


# HTTP statuses that mean "the public server is overloaded / at capacity", not a real error.
# Overpass returns 429 (rate limit), or 502/503/504 ("currently at capacity") under load.
_BUSY_STATUSES = frozenset({429, 502, 503, 504})


@dataclass(frozen=True)
class OsmQuery:
    """A restaurant search. Either coordinates (``latitude``/``longitude``) or an ``area`` name to
    geocode must be present. ``cuisine`` is an OSM ``cuisine`` tag value (e.g. ``"italian"``)."""

    area: str = ""
    cuisine: str | None = None
    latitude: float | None = None
    longitude: float | None = None
    radius_m: float = 4000.0

    @property
    def has_point(self) -> bool:
        return self.latitude is not None and self.longitude is not None


@dataclass(frozen=True)
class Restaurant:
    """A parsed OSM place, ready for the bot to display. No raw tag reaches the user unparsed."""

    id: str
    name: str
    cuisine: str  # prettified cuisine tag, e.g. "italian, pizza"; may be ""
    address: str
    hours: str  # raw OSM opening_hours string; may be ""
    maps_url: str
    website: str = ""


def _prettify_cuisine(value: str) -> str:
    return value.replace("_", " ").replace(";", ", ").strip()


def _address(tags: dict) -> str:
    street = " ".join(x for x in (tags.get("addr:street"), tags.get("addr:housenumber")) if x)
    parts = [street, tags.get("addr:suburb") or tags.get("addr:district"), tags.get("addr:city")]
    return "، ".join(x for x in parts if x)


def _name(tags: dict) -> str:
    return tags.get("name") or tags.get("name:ar") or tags.get("name:en") or ""


def _maps_url(lat: float, lon: float) -> str:
    # A plain Google Maps *search URL* (opens the app/site at the coordinates). This is just a
    # link — no Google API, no key, nothing billed. The data itself is from OpenStreetMap.
    return f"https://www.google.com/maps/search/?api=1&query={lat}%2C{lon}"


def parse_restaurants(data: dict) -> list[Restaurant]:
    out: list[Restaurant] = []
    for el in data.get("elements") or []:
        tags = el.get("tags") or {}
        name = _name(tags)
        if not name:
            continue
        lat = el.get("lat")
        lon = el.get("lon")
        if lat is None or lon is None:  # ways carry their point under "center"
            center = el.get("center") or {}
            lat, lon = center.get("lat"), center.get("lon")
        out.append(
            Restaurant(
                id=f"{el.get('type', 'node')}/{el.get('id', '')}",
                name=name,
                cuisine=_prettify_cuisine(tags.get("cuisine", "")),
                address=_address(tags),
                hours=tags.get("opening_hours", ""),
                maps_url=_maps_url(lat, lon) if lat is not None and lon is not None else "",
                website=tags.get("website") or tags.get("contact:website") or "",
            )
        )
    return out


class OsmAdapter:
    """Search restaurants via OpenStreetMap (Overpass + Nominatim). Discovery only — no booking."""

    site_key = "osm"

    def __init__(
        self,
        *,
        overpass_url: str | None = None,
        overpass_fallback_url: str | None = None,
        nominatim_url: str | None = None,
        user_agent: str | None = None,
        language: str | None = None,
        max_results: int | None = None,
        client: httpx.AsyncClient | None = None,
    ):
        s = get_settings()
        primary = overpass_url or s.osm_overpass_url
        # Primary first, then the configured fallback. Deduped, order preserved. The fallback is
        # only consulted when the primary is busy/unreachable (never on a real 4xx or empty result).
        urls = [primary]
        fb = overpass_fallback_url
        fallback = (fb if fb is not None else s.osm_overpass_fallback_url).strip()
        if fallback and fallback != primary:
            urls.append(fallback)
        self._overpass_urls = urls
        self._nominatim_url = (nominatim_url or s.osm_nominatim_url).rstrip("/")
        # A descriptive User-Agent is required by the Nominatim policy (and polite for Overpass).
        # It names the app only — no personal data.
        self._ua = user_agent or s.osm_user_agent
        self._language = language if language is not None else s.osm_language
        self._max_results = max_results if max_results is not None else s.osm_max_results
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(timeout=s.osm_timeout_seconds)

    def _headers(self) -> dict:
        return {"User-Agent": self._ua, "Accept-Language": self._language}

    async def geocode(self, area: str) -> tuple[float, float]:
        """Resolve a city/area name to coordinates via Nominatim. Raises OsmGeocodeError on miss."""
        try:
            resp = await self._client.get(
                f"{self._nominatim_url}/search",
                params={"q": area, "format": "jsonv2", "limit": 1},
                headers=self._headers(),
            )
        except httpx.ConnectError as e:
            raise OsmUnreachable(f"cannot reach Nominatim: {type(e).__name__}") from e
        except httpx.TimeoutException as e:
            raise OsmRateLimited("Nominatim timed out (busy)") from e
        except httpx.HTTPError as e:
            raise OsmError(f"Nominatim request failed: {type(e).__name__}") from e
        if resp.status_code in _BUSY_STATUSES:
            raise OsmRateLimited(f"Nominatim busy (HTTP {resp.status_code})")
        if resp.status_code >= 400:
            raise OsmError(f"Nominatim returned HTTP {resp.status_code}")
        try:
            rows = resp.json()
        except ValueError as e:
            raise OsmError("Nominatim returned non-JSON") from e
        if not rows:
            raise OsmGeocodeError(f"no match for area: {area!r}")
        return float(rows[0]["lat"]), float(rows[0]["lon"])

    def _overpass_ql(self, lat: float, lon: float, radius_m: float, cuisine: str | None) -> str:
        cuisine_f = f'["cuisine"~"{cuisine}",i]' if cuisine else ""
        around = f"(around:{int(radius_m)},{lat},{lon})"
        # Only named restaurants; include ways (buildings) with their center point.
        body = (
            f'node["amenity"="restaurant"]["name"]{cuisine_f}{around};'
            f'way["amenity"="restaurant"]["name"]{cuisine_f}{around};'
        )
        return f"[out:json][timeout:25];({body});out center {self._max_results * 3} tags;"

    async def search(self, query: OsmQuery) -> list[Restaurant]:
        lat, lon = query.latitude, query.longitude
        if lat is None or lon is None:
            if not query.area.strip():
                return []
            lat, lon = await self.geocode(query.area.strip())
        ql = self._overpass_ql(lat, lon, query.radius_m, query.cuisine)
        data = await self._overpass_post(ql)
        return parse_restaurants(data)[: self._max_results]

    async def _overpass_post(self, ql: str) -> dict:
        """POST a QL query, trying each configured Overpass instance in turn. A busy/unreachable
        primary (429/5xx/timeout/connect error) falls over to the next URL; a real 4xx or bad JSON
        fails immediately (it would fail the same way everywhere)."""
        last_busy: OsmError | None = None
        for i, url in enumerate(self._overpass_urls):
            try:
                resp = await self._client.post(url, data={"data": ql}, headers=self._headers())
            except httpx.ConnectError as e:
                last_busy = OsmUnreachable(f"cannot reach Overpass: {type(e).__name__}")
            except httpx.TimeoutException:
                last_busy = OsmRateLimited("Overpass timed out (busy)")
            except httpx.HTTPError as e:
                raise OsmError(f"Overpass request failed: {type(e).__name__}") from e
            else:
                if resp.status_code in _BUSY_STATUSES:  # "at capacity" (5xx) or rate limit (429)
                    last_busy = OsmRateLimited(f"Overpass busy (HTTP {resp.status_code})")
                elif resp.status_code >= 400:
                    log.warning("overpass error: status=%s", resp.status_code)
                    raise OsmError(f"Overpass returned HTTP {resp.status_code}")
                else:
                    try:
                        return resp.json()
                    except ValueError as e:
                        raise OsmError("Overpass returned non-JSON") from e
            if i + 1 < len(self._overpass_urls):
                log.warning("overpass instance busy, trying fallback: %s", last_busy)
        raise last_busy or OsmError("no Overpass instance configured")

    async def check_session(self) -> bool:
        """Cheap liveness probe: geocode a well-known city. Keyless, so this just checks reach."""
        try:
            await self.geocode("Dubai")
        except OsmError:
            return False
        return True

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()
