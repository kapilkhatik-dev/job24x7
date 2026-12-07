"""Normalize country evidence without guessing from city names or state codes."""

import re
from functools import lru_cache

from pycountry import countries

# EU members: https://european-union.europa.eu/principles-countries-history/eu-countries_en
EU_COUNTRIES = frozenset(["AT", "BE", "BG", "HR", "CY", "CZ", "DK", "EE", "FI", "FR", "DE", "GR", "HU", "IE", "IT", "LV", "LT", "LU", "MT", "NL", "PL", "PT", "RO", "SK", "SI", "ES", "SE"])
ALIASES = {
    "uk": "GB", "u.k.": "GB", "england": "GB", "scotland": "GB", "wales": "GB", "northern ireland": "GB",
    "south korea": "KR", "north korea": "KP", "taiwan": "TW", "vietnam": "VN",
    "united arab emirates": "AE", "uae": "AE", "u.s.": "US", "u.s.a.": "US", "russia": "RU",
}
US_STATE_CODES = frozenset(["AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL", "IN", "IA", "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ", "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT", "VA", "WA", "WV", "WI", "WY", "DC"])
WORLDWIDE = re.compile(r"\b(worldwide|world.wide|anywhere in the world|global remote|remote\s*[/\u2013-]?\s*global)\b", re.IGNORECASE)
EU_SCOPE = re.compile(r"\bEuropean Union\b|(?<!\w)EU(?!\w)", re.IGNORECASE)
UNHANDLED_SCOPE = re.compile(r"\b(?:APAC|EMEA|LATAM|Americas|Asia|Europe|EEA|North America)\b", re.IGNORECASE)


@lru_cache(maxsize=1024)
def country_code(value):
    token = value.strip().casefold() if isinstance(value, str) else ""
    if not token:
        return None
    if token in ALIASES:
        return ALIASES[token]
    try:
        return countries.lookup(token).alpha_2
    except LookupError:
        return None


def codes(values):
    return sorted({code for value in values if isinstance(value, str) and (code := country_code(value))})


def location_codes(location):
    """Read named countries and unambiguous country codes from location labels."""
    pieces = re.split(r"[,;/|]|(?:\s[–—-]\s)|[()]", location)
    result = set()
    for piece in pieces:
        value = re.sub(r"^\s*(?:remote|hybrid|on[- ]site)\b[\s:-]*(?:(?:in|within)\s+(?:the\s+)?)?"
                       r"|\s+only\s*$", "", piece, flags=re.IGNORECASE).strip()
        fragments = [value] if country_code(value) else re.split(r"\s+(?:or|and)\s+", value, flags=re.IGNORECASE)
        for token in fragments:
            code = country_code(token)
            short = re.fullmatch(r"[A-Za-z]{2,3}", token)
            valid_code = token == token.upper() or token.casefold() in {"uk", "usa", "uae"}
            if code and (not short or (valid_code and token.upper() not in US_STATE_CODES)):
                result.add(code)
    return sorted(result)



def country_records(records):
    """Canonicalize supported country keys while preserving unrelated stored entries."""
    result = {}
    for key, value in records.items():
        country = country_code(key) or key
        if isinstance(value, dict) and isinstance(result.get(country), dict):
            result[country] = {**result[country], **value}
        else:
            result[country] = value
    return result
