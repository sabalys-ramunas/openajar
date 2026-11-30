"""Where a browser proxy's exit is, as a browser there would show it: its timezone, its position and the
languages a browser in that country is set to (openajar.environments.browserproxy, and an account lane's first launch
through its proxy, openajar.node.camoufox.engine).

Pure functions over the exit-info answer (Host.proxy_exit_info: ip, country, region, city, timezone, loc) and
exitplaces.json, which ships with openajar so a node needs neither Camoufox nor a GeoIP database:

- "languages": each country's language, from CLDR's territoryInfo (the table Camoufox's own GeoIP draws a
  language from by speaker share): the official language most people speak, or English where English is an
  official language at least 15% of the people use (India, Pakistan, Nigeria, the Philippines...), since the
  browsers there are mostly English. A few countries follow the region (LANGUAGE_BY_REGION): Quebec is French,
  Wallonia and Brussels French, Romandy French, Ticino Italian.
- "zones": each country's IANA zones with their coordinates (tzdata's zone.tab), its most populous zone first:
  the timezone and position when the answer left them out.

The languages themselves are the ones the Firefox a person there installs shows, to the letter: the build of
that language (FIREFOX_LOCALES, the locales Firefox ships in), and that build's own default list
(firefox_languages, Firefox's locale_service_default_accept_languages). A Lithuanian Firefox says
`lt, en-US, en, ru, pl`, a German one `de, en-US, en`, a Spanish one `es-ES, es, en-US, en`: the first tag has
a country only where the build's name has one, and Intl's default locale is that first tag. Measured against
Mozilla's own Firefox 158.0.1 builds (lt and es-ES, 2026-11-29): navigator.languages, Intl's locale and the
Accept-Language header (`lt,en-US;q=0.9,en;q=0.8,ru;q=0.7,pl;q=0.6`: q falls by 0.1 a language).
"""

from __future__ import annotations

import functools
import hashlib
import json
import math
import re
import zoneinfo
from pathlib import Path
from typing import Any

PLACES_FILE = Path(__file__).with_name("exitplaces.json")
EXIT_LANGUAGE = "exit"  # environments.toml browser_language: follow the exit's country
TAG_RE = re.compile(r"[a-z]{2,3}(-[A-Z]{2}|-\d{3})?")  # language, or language-country (no script: Camoufox drops it)
COUNTRY_RE = re.compile(r"[A-Z]{2}")
CITY_ACCURACY_M = (1500, 6000)    # an IP-based position of a city: a few km, as a network location answers
COUNTRY_ACCURACY_M = 50_000       # only the country is known: its main zone's city, far less sure

# (country, words in ipinfo's region name) -> language: where the country's language follows the region
LANGUAGE_BY_REGION: dict[str, tuple[tuple[tuple[str, ...], str], ...]] = {
    "CA": ((("quebec", "québec"), "fr"),),
    "BE": ((("wallon", "wallonia", "brussels", "bruxelles"), "fr"),),
    "CH": ((("geneva", "genève", "geneve", "vaud", "neuch", "jura", "valais", "fribourg"), "fr"),
           (("ticino",), "it")),
}


@functools.cache
def places() -> dict[str, Any]:
    return dict(json.loads(PLACES_FILE.read_text()))


def country_of(info: dict[str, Any]) -> str | None:
    cc = str(info.get("country") or "").strip().upper()
    return cc if COUNTRY_RE.fullmatch(cc) else None


def country_language(country: str | None, region: str | None = None) -> str | None:
    """The language a browser in `country` (and its `region`, as ipinfo names it) is most likely set to."""
    if not country:
        return None
    where = (region or "").lower()
    for words, lang in LANGUAGE_BY_REGION.get(country, ()):
        if any(w in where for w in words):
            return lang
    got = places()["languages"].get(country)
    return str(got) if got else None


# The locales Firefox ships in (its shipped-locales; read from the 158 build's own chrome/<locale> folders).
FIREFOX_LOCALES = frozenset({
    "ach", "af", "an", "ar", "ast", "az", "be", "bg", "bn", "br", "bs", "ca", "cak", "cs", "cy", "da", "de", "dsb",
    "el", "en-CA", "en-GB", "en-US", "eo", "es-AR", "es-CL", "es-ES", "es-MX", "et", "eu", "fa", "ff", "fi", "fr",
    "fur", "fy-NL", "ga-IE", "gd", "gl", "gn", "gu-IN", "he", "hi-IN", "hr", "hsb", "hu", "hy-AM", "ia", "id", "is",
    "it", "ja", "ka", "kab", "kk", "km", "kn", "ko", "lij", "lt", "lv", "mk", "mr", "ms", "my", "nb-NO", "ne-NP",
    "nl", "nn-NO", "oc", "pa-IN", "pl", "pt-BR", "pt-PT", "rm", "ro", "ru", "sat", "sc", "sco", "si", "sk", "skr",
    "sl", "son", "sq", "sr", "sv-SE", "szl", "ta", "te", "tg", "th", "tl", "tr", "trs", "uk", "ur", "uz", "vi",
    "xh", "zh-CN", "zh-TW"})
# A language whose builds all carry a country: the build of a country that has none of its own.
_BUILD_ELSEWHERE = {"sv": "sv-SE", "nb": "nb-NO", "no": "nb-NO", "nn": "nn-NO", "hi": "hi-IN", "gu": "gu-IN",
                    "pa": "pa-IN", "ne": "ne-NP", "fy": "fy-NL", "ga": "ga-IE", "hy": "hy-AM", "pt": "pt-PT"}
_SPANISH_AMERICA = frozenset({"MX", "US", "GT", "SV", "HN", "NI", "CR", "PA", "CU", "DO", "PR", "CO", "VE", "EC", "PE",
                              "BO", "PY", "UY"})  # es-MX is theirs
_CHINESE_TRADITIONAL = frozenset({"TW", "HK", "MO"})
# Firefox's own default for each build (intl/locale/rust/locale_service_glue, locale_service_default_accept_
# languages, release 158): the build's language -> its list, and whether "en-US, en" follows. A language not
# here gets "<lang>[-<REGION>, <lang>], en-US, en".
_FIREFOX_LISTS: dict[str, tuple[str, bool]] = {
    "ach": ("ach, en-GB", True), "af": ("af, en-ZA, en-GB", True), "an": ("an, es-ES, es, ca", True),
    "ast": ("ast, es-ES, es", True), "az": ("az-AZ, az", True), "br": ("br, fr-FR, fr", True),
    "bs": ("bs-BA, bs", True), "cak": ("cak, kaq, es", True), "cs": ("cs, sk", True), "cy": ("cy-GB, cy", True),
    "dsb": ("dsb, hsb, de", True), "el": ("el-GR, el", True), "et": ("et, et-EE", True), "fa": ("fa-IR, fa", True),
    "ff": ("ff, fr-FR, fr, en-GB", True), "fi": ("fi-FI, fi", True), "fr": ("fr, fr-FR", True),
    "fur": ("fur-IT, fur, it-IT, it", True), "fy": ("fy-NL, fy, nl", True), "ga": ("ga-IE, ga, en-IE, en-GB", True),
    "gd": ("gd-GB, gd, en-GB", True), "gl": ("gl-ES, gl", True), "gn": ("gn, es", True), "he": ("he, he-IL", True),
    "hr": ("hr, hr-HR", True), "hsb": ("hsb, dsb, de", True), "hu": ("hu-HU, hu", True), "it": ("it-IT, it", True),
    "ja": ("ja", True), "ka": ("ka-GE, ka", True), "kab": ("kab-DZ, kab, fr-FR, fr", True),
    "kk": ("kk, ru, ru-RU", True), "kn": ("kn-IN, kn", True), "ko": ("ko-KR, ko", True), "lij": ("lij, it", True),
    "lt": ("lt, en-US, en, ru, pl", False), "mk": ("mk-MK, mk", True), "mr": ("mr-IN, mr", True),
    "my": ("my, en-GB, en", False), "nb": ("nb-NO, nb, no-NO, no, nn-NO, nn", True),
    "nn": ("nn-NO, nn, no-NO, no, nb-NO, nb", True), "oc": ("oc, ca, fr, es, it", True), "pa": ("pa, pa-IN", True),
    "rm": ("rm, rm-CH, de-CH, de", True), "ro": ("ro-RO, ro-GB, en", False), "ru": ("ru-RU, ru", True),
    "sc": ("sc, it-IT, it", True), "sco": ("sco, en-GB, en", False), "si": ("si-LK, si", True), "sk": ("sk, cs", True),
    "sl": ("sl, en-GB, en", False), "son": ("son, son-ML, fr", True), "sq": ("sq, sq-AL", True),
    "sr": ("sr-RS, sr", True), "szl": ("szl, pl-PL, pl, en, de", False), "ta": ("ta-IN, ta", True),
    "te": ("te-IN, te", True), "tl": ("tl-PH, tl", True), "tr": ("tr-TR, tr", True), "trs": ("trs, es-MX, es", True),
    "uk": ("uk-UA, uk", True), "ur": ("ur-PK, ur", True), "uz": ("uz, ru", True), "vi": ("vi-VN, vi", True),
    "xh": ("xh-ZA, xh", True),
}
_ENGLISH_LISTS = {"CA": "en-CA, en-US, en", "GB": "en-GB, en", "ZA": "en-ZA, en-GB, en-US, en"}


def firefox_build(lang: str | None, country: str | None) -> str:
    """The Firefox build (its locale code) of a person who speaks `lang` in `country`: the language's build for
    that country (es-ES, pt-BR, en-GB), else the language's one build (lt, de, fr), else its build of another
    country (sv-SE, es-MX in Spanish America, zh-TW for traditional script). A language Firefox does not ship
    in: en-US, the build people there use."""
    lang, country = (lang or "").lower(), (country or "").upper()
    if f"{lang}-{country}" in FIREFOX_LOCALES:
        return f"{lang}-{country}"
    if lang in FIREFOX_LOCALES:
        return lang
    if lang == "es":
        return "es-MX" if country in _SPANISH_AMERICA else "es-ES"
    if lang == "zh":
        return "zh-TW" if country in _CHINESE_TRADITIONAL else "zh-CN"
    return _BUILD_ELSEWHERE.get(lang, "en-US")  # English outside the US, Britain and Canada is the en-US build


def firefox_languages(build: str) -> list[str]:
    """navigator.languages of an untouched Firefox of this build (Firefox's own table and rule, see above)."""
    lang, _, region = build.partition("-")
    if lang == "en":
        return _ENGLISH_LISTS.get(region, "en-US, en").split(", ")
    if build == "zh-CN":
        tags, more = "zh-CN, zh, zh-TW, zh-HK", True
    elif lang in _FIREFOX_LISTS:
        tags, more = _FIREFOX_LISTS[lang]
    else:
        tags, more = (f"{lang}-{region}, {lang}" if region else lang), True
    return tags.split(", ") + (["en-US", "en"] if more else [])


def exit_build(info: dict[str, Any]) -> str | None:
    """The Firefox build a person at the exit installs (lt, de, es-ES, en-US); None when the answer has no
    country this knows."""
    country = country_of(info)
    lang = country_language(country, str(info.get("region") or ""))
    return firefox_build(lang, country) if country and lang else None


def exit_languages(info: dict[str, Any]) -> list[str] | None:
    """navigator.languages for a browser at the exit: the list of the Firefox build a person in that country
    installs (`lt, en-US, en, ru, pl` in Lithuania, `de, en-US, en` in Germany, `es-ES, es, en-US, en` in
    Spain, `en-US, en` where the language has no build). None when the answer has no country this knows."""
    build = exit_build(info)
    return firefox_languages(build) if build else None


def launcher_locale(tags: list[str], country: str | None = None) -> str:
    """The one locale Camoufox's launcher is given (it takes only a language with a country: en-US, lt-LT): the
    first tag, with the exit's country when it has none of its own. It decides the browser's own language and
    its voices; what a page reads is locale_config's, which the machine sets after it (vmbrowser_ctl SERVE)."""
    first = tags[0]
    if "-" in first:
        return first
    cc = (country or "").upper()
    return f"{first}-{cc}" if COUNTRY_RE.fullmatch(cc) else f"{first}-{first.upper()}"


def parse_languages(value: str) -> list[str]:
    """environments.toml browser_language: "exit", or language tags in order, the first with its country
    ("en-US" or "de-DE, de, en"). Raises ValueError."""
    text = str(value).strip()
    if text == EXIT_LANGUAGE:
        return []
    tags = [t.strip() for t in text.split(",") if t.strip()]
    bad = [t for t in tags if not TAG_RE.fullmatch(t)]
    if not tags or bad:
        raise ValueError(f'browser_language is "exit" or language tags like "en-US" or "de-DE, de, en": {value!r}')
    if "-" not in tags[0] or not re.search(r"-([A-Z]{2}|\d{3})$", tags[0]):
        raise ValueError(f"browser_language's first tag names its country too (en-US, not en): {value!r}")
    return list(dict.fromkeys(tags))


def accept_language(tags: list[str]) -> str:
    """The Accept-Language header Firefox sends for these languages: q falls by 0.1 a language, never under
    0.1. Measured on Mozilla's Firefox 158.0.1: `lt,en-US;q=0.9,en;q=0.8,ru;q=0.7,pl;q=0.6` and
    `es-ES,es;q=0.9,en-US;q=0.8,en;q=0.7`. The browser makes it itself from its languages (locale:all); this is
    for checking what a server got. (Firefox before 2026 used steps of 1/n: `en-US,en;q=0.5`.)"""
    return ",".join(tag if i == 0 else f"{tag};q=0.{max(1, 10 - i)}" for i, tag in enumerate(tags))


def with_language(tags: list[str]) -> list[str]:
    """One tag with its country (en-US): Firefox also lists its language (en-US, en), as it does by itself."""
    if len(tags) == 1 and "-" in tags[0]:
        return [tags[0], tags[0].split("-")[0]]
    return tags


def locale_config(tags: list[str], build: str | None = None) -> dict[str, str]:
    """The locale:* config keys for these languages, as the browser must end up with them. Intl's default
    locale is the Firefox build's own name (`build`: `lt` in a Lithuanian Firefox, `ru` in a Russian one whose
    languages begin `ru-RU`, `es-ES` in a Spanish one), so locale:language and, only when the name has one,
    locale:region are its parts; without a build (the owner's fixed browser_language) they are the first tag's.
    locale:script is the language's Suppress-Script when it has one, and locale:all is all of the tags, joined:
    navigator.languages, and what the browser makes its Accept-Language header from. Camoufox's launcher writes
    its own (always with a country, and no more languages than it is given), so the machine puts these in after
    it (vmbrowser_ctl SERVE), and they win over a pinned fingerprint's (vmpin)."""
    lang, _, rest = (build or tags[0]).partition("-")
    out = {"locale:language": lang}
    if rest:
        out["locale:region"] = rest.rsplit("-", 1)[-1]
    script = places()["scripts"].get(lang)
    if script:
        out["locale:script"] = str(script)
    out["locale:all"] = ", ".join(tags)
    return out


def intl_locale(config: dict[str, Any]) -> str | None:
    """Intl's default locale as locale_config set it (`lt`, `es-ES`), or None when the config names none."""
    lang = config.get("locale:language")
    return f"{lang}-{config['locale:region']}" if lang and config.get("locale:region") else (str(lang) if lang else None)


def known_zone(name: str) -> bool:
    """A real IANA zone name: one this computer knows, or one of zone.tab (a node's tz database may be older)."""
    if not name or len(name) > 64 or not re.fullmatch(r"[A-Za-z0-9_+\-/]+", name):
        return False
    if any(name == z[0] for zones in places()["zones"].values() for z in zones):
        return True
    try:
        zoneinfo.ZoneInfo(name)
    except (ValueError, zoneinfo.ZoneInfoNotFoundError):
        return False
    return "/" in name  # zoneinfo also knows "UTC", "EST5EDT"...: none is where a person is


def parse_loc(info: dict[str, Any]) -> tuple[float, float] | None:
    lat, _, lon = str(info.get("loc") or "").partition(",")
    try:
        latitude, longitude = float(lat), float(lon)
    except ValueError:
        return None
    if not (math.isfinite(latitude) and math.isfinite(longitude)):
        return None
    if -90 <= latitude <= 90 and -180 <= longitude <= 180 and (latitude, longitude) != (0.0, 0.0):
        return latitude, longitude
    return None


def km_between(a: tuple[float, float], b: tuple[float, float]) -> float:
    (la1, lo1), (la2, lo2) = (tuple(map(math.radians, p)) for p in (a, b))
    h = math.sin((la2 - la1) / 2) ** 2 + math.cos(la1) * math.cos(la2) * math.sin((lo2 - lo1) / 2) ** 2
    return 2 * 6371.0 * math.asin(min(1.0, math.sqrt(h)))


def _country_zones(country: str | None) -> list[list[Any]]:
    return list(places()["zones"].get(country or "", []))


def exit_timezone(info: dict[str, Any]) -> tuple[str | None, str]:
    """The exit's timezone and where it came from: "probe" (the answer's own), "nearest" (the country's zone
    nearest the answer's position), "country" (the country's main zone) or "none"."""
    tz = str(info.get("timezone") or "").strip()
    if known_zone(tz):
        return tz, "probe"
    zones = _country_zones(country_of(info))
    if not zones:
        return None, "none"
    here = parse_loc(info)
    if here is not None and len(zones) > 1:
        return str(min(zones, key=lambda z: km_between(here, (z[1], z[2])))[0]), "nearest"
    return str(zones[0][0]), "country"


def exit_position(info: dict[str, Any]) -> tuple[float, float, float] | None:
    """(latitude, longitude, accuracy in metres): the answer's position, a city's accuracy drawn from the exit
    IP (the same every launch on that IP); without one the main zone's city of its country, far less sure."""
    here = parse_loc(info)
    if here is not None:
        low, high = CITY_ACCURACY_M
        seed = int.from_bytes(hashlib.sha256(str(info.get("ip") or "").encode()).digest()[:4], "big")
        return here[0], here[1], float(low + seed % (high - low))
    zones = _country_zones(country_of(info))
    if not zones:
        return None
    return float(zones[0][1]), float(zones[0][2]), float(COUNTRY_ACCURACY_M)


def clock_mismatches(seen: dict[str, Any], tz: str | None) -> list[str]:
    """The page's timezone and its clock's offset against the exit's zone."""
    out: list[str] = []
    if not tz:
        return out
    got = seen.get("timezone")
    if got is not None and got != tz:
        out.append(f"the page's timezone is {got}, the exit's is {tz}")
    offset = seen.get("offset_minutes")
    if offset is not None:
        from datetime import datetime

        now = datetime.now(zoneinfo.ZoneInfo(tz)).utcoffset()
        want = -int(now.total_seconds() // 60) if now is not None else 0
        if int(offset) != want:
            out.append(f"the page's clock is {-int(offset)} minutes off UTC, {tz} is {-want} now")
    return out


def accept_tags(header: str) -> list[str]:
    """The language tags of an Accept-Language header, in its order (q values dropped)."""
    return [part.split(";")[0].strip() for part in str(header).split(",") if part.split(";")[0].strip()]


def language_mismatches(seen: dict[str, Any], langs: list[str] | None, intl: str | None = None) -> list[str]:
    """navigator.languages, the Accept-Language header and Intl's default locale against the languages the
    launch gave (`intl`: its Intl locale, by default its first language), and against each other."""
    out: list[str] = []
    page = [str(x) for x in seen.get("languages") or []]
    if langs and page and page[:len(langs)] != langs:  # one tag ("en-US"): Firefox adds its language (en)
        out.append(f"the page's languages are {', '.join(page)}, the exit's are {', '.join(langs)}")
    header = seen.get("accept_language")
    if header is not None and page and accept_tags(header) != page:
        out.append(f"the Accept-Language header ({header}) does not list the page's languages ({', '.join(page)})")
    elif header is not None and langs and accept_tags(header) != langs:
        out.append(f"the Accept-Language header ({header}) is not the exit's languages ({', '.join(langs)})")
    elif header is not None and page and header.replace(" ", "") != accept_language(page):
        out.append(f"the Accept-Language header ({header}) is not the one Firefox sends ({accept_language(page)})")
    got = seen.get("intl_locale")
    first = intl or (langs[0] if langs else (page[0] if page else None))
    if got is not None and first and str(got).lower() != first.lower():
        out.append(f"Intl's locale is {got}, the browser's own is {first}")
    return out


def place_mismatches(seen: dict[str, Any], config: dict[str, Any], exit_ip: str) -> list[str]:
    """The page's geolocation against the exit's position, and the public addresses WebRTC shows."""
    import ipaddress

    out: list[str] = []
    lat, lon = seen.get("latitude"), seen.get("longitude")
    if lat is not None and lon is not None and "geolocation:latitude" in config:
        want = (float(config["geolocation:latitude"]), float(config["geolocation:longitude"]))
        far = km_between((float(lat), float(lon)), want)
        if far > max(50.0, float(config.get("geolocation:accuracy") or 0) / 500):
            out.append(f"the page's position is {far:.0f} km from the exit's")
    for addr in seen.get("ips") or []:
        try:
            ip = ipaddress.ip_address(str(addr))
        except ValueError:
            continue  # an mDNS name (...local) hides the address, as Firefox does
        if ip.is_global and str(ip) != exit_ip:
            out.append(f"WebRTC shows {ip}, not the exit {exit_ip}")
    return out
