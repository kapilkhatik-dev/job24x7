"""Evaluate eligibility separately from match ranking using candidate and employer evidence."""

import re

from .geography import (
    EU_COUNTRIES,
    EU_SCOPE,
    UNHANDLED_SCOPE,
    WORLDWIDE,
    codes,
    country_code,
    country_records,
    location_codes,
)

EXISTING_AUTH = re.compile(
    r"\b(?:already (?:be )?authorized to work|must (?:already )?(?:be (?:legally )?authorized to work"
    r"|have (?:a (?:valid )?work (?:permit|authorization)|(?:existing|current|valid) (?:work authorization|right to work)))"
    r"|(?:existing|current) work authorization (?:is )?required)\b", re.IGNORECASE
)
INTERNATIONAL = re.compile(r"\b(?:open to|welcome|accept)\s+international (?:applicants|candidates)\b", re.IGNORECASE)
TERRITORY = re.compile(
    r"\b(?:must (?:currently )?(?:reside|be based|live)|candidates based|hiring|remote)\s+(?:only\s+)?"
    r"(?:in|within|from)\s+([^.;:\n]{1,100})", re.IGNORECASE
)
WORLDWIDE_HIRING = re.compile(
    r"\b(?:hiring|accepting applicants|recruiting) worldwide\b"
    r"|\b(?:work|employment) from anywhere in the world\b|\bworldwide remote (?:role|position|job)\b",
    re.IGNORECASE,
)
COUNTRY_EXCEPTIONS = re.compile(r"\b(?:except|excluding|not available in|cannot hire in|unable to hire in)\b", re.IGNORECASE)
TIMEZONE_MENTION = re.compile(r"\b(?:time[ -]?zone|working hours overlap|overlap with .{1,30} hours)\b", re.IGNORECASE)

# Retained phrases let older SQLite snapshots supply conservative evidence.
NO_SPONSORSHIP = re.compile(
    r"\b(?:(?:no|without|unavailable)\s+(?:(?:employment|work|visa)\s+){0,2}sponsorship"
    r"|(?:cannot|can.t|unable to|will not|do not|does not|don.t|won.t)\s+(?:(?:provide|offer)\s+)?(?:any\s+)?(?:visa\s+|work permit\s+)?sponsor\w*"
    r"|(?:visa\s+)?sponsorship\s+(?:is\s+)?(?:not available|not provided|not offered|unavailable)"
    r"|not\s+(?:provide|offer)\s+(?:any\s+)?(?:visa\s+)?sponsorship)\b", re.IGNORECASE
)
SPONSORSHIP = re.compile(
    r"\b(?:(?:visa|work permit)\s+(?:sponsorship|support|assistance)\s+(?:is\s+)?(?:available|provided|offered)"
    r"|(?:provide|offer|provides|offers|providing)\s+(?:full\s+)?(?:support with visa|visa sponsorship|visa support|visa assistance)"
    r"|(?:can|will|do)\s+sponsor\s+(?:a\s+|your\s+)?(?:work\s+)?visa|sponsor\s+(?:work\s+)?visas)\b", re.IGNORECASE
)
NO_RELOCATION = re.compile(
    r"\b(?:no\s+relocation|relocation\s+(?:assistance\s+|support\s+)?(?:is\s+)?"
    r"(?:not available|not provided|not offered|unavailable)|(?:do not|does not|cannot|will not)\s+(?:provide|offer)\s+relocation)\b", re.IGNORECASE
)
RELOCATION = re.compile(
    r"\b(?:relocation\s+(?:assistance|support|package|provided)|(?:provide|offer|provides|offers)\s+(?:comprehensive\s+)?relocation)\b", re.IGNORECASE
)


def availability(text, kind, previous=None):
    negative, positive = (NO_SPONSORSHIP, SPONSORSHIP) if kind == "visa" else (NO_RELOCATION, RELOCATION)
    deny, offer = negative.search(text), positive.search(text)
    if deny:
        if offer and (deny.end() <= offer.start() or offer.end() <= deny.start()):
            return "unknown", f"{deny[0]}; {offer[0]}"
        return "not_available", deny[0]
    if offer:
        return "available", offer[0]
    if previous == "No":
        return "not_available", "Saved employer listing evidence"
    if isinstance(previous, str) and previous.startswith("Yes"):
        return "available", "Saved employer listing evidence"
    return "unknown", None


def work_mode(value):
    text = (value or "").casefold()
    if re.search(r"\bon[- ]?site\s*/\s*hybrid\b", text):
        return None
    if re.search(r"\bhybrid\b", text):
        return "hybrid"
    if re.search(r"\bon[- ]?site\b|\bin[- ]office\b", text):
        return "on_site"
    if re.search(r"\bremote\b|home[- ]based|worldwide", text):
        return "remote"
    return None


def employer_geography(job, description=""):
    """Use structured country restrictions or explicit geography in the posting."""
    location = job.get("location") or ""
    mode = work_mode(job.get("work_mode")) or work_mode(location)
    reported = job.get("_feed_countries")
    if reported is None and job.get("_adapter") in {"himalayas", "remotive"}:
        legacy = job.get("country_restrictions") or ""
        if legacy not in {"Not stated", "Worldwide (feed field)", ""}:
            reported = [item.strip() for item in legacy.split(";")]
    listed = codes(reported or [])
    incomplete_territory = bool(reported and any(UNHANDLED_SCOPE.fullmatch(str(value)) for value in reported))
    has_worldwide_field = job.get("_worldwide_feed") is True or (
        "_worldwide_feed" not in job and job.get("_adapter") == "himalayas"
        and job.get("country_restrictions") == "Worldwide (feed field)"
    )
    territories = [match[1] for match in TERRITORY.finditer(description[:16000])]
    phrase = next((text for text in territories if location_codes(text) or EU_SCOPE.search(text)), "")
    scope_text = phrase or location
    parsed = location_codes(scope_text)
    if not listed and EU_SCOPE.search(scope_text) and not UNHANDLED_SCOPE.search(scope_text):
        listed = sorted(EU_COUNTRIES | set(parsed))
    if not listed:
        listed = parsed
    if reported and not listed and not has_worldwide_field:
        return mode, [], "unknown", "; ".join(map(str, reported))[:180]
    if incomplete_territory:
        return mode, [], "unknown", "; ".join(map(str, reported))[:180]
    if listed:
        scope = "countries" if mode == "remote" else "not_remote" if mode else "unknown"
        return mode, listed, scope, "; ".join(map(str, reported)) if reported else scope_text[:180]
    if mode == "remote" and (has_worldwide_field or WORLDWIDE.search(scope_text) or WORLDWIDE_HIRING.search(description[:16000])):
        restricted = any(UNHANDLED_SCOPE.search(territory) or EU_SCOPE.search(territory) for territory in territories)
        if not restricted and not COUNTRY_EXCEPTIONS.search(scope_text) and not COUNTRY_EXCEPTIONS.search(description[:16000]):
            evidence = "Employer feed indicates worldwide" if has_worldwide_field else "Worldwide stated in employer listing"
            return mode, [], "worldwide", evidence
    return mode, [], "not_remote" if mode in {"hybrid", "on_site"} else "unknown", scope_text[:180] or None


def candidate_geography(profile):
    contact = profile.get("contact") or {}
    return {
        "residence": country_code(contact.get("country") or ""),
        "utc_offset": contact.get("utc_offset_hours"),
        "preferences": profile.get("preferences") or {},
        "authorizations": {
            code: facts for code, facts in country_records(profile.get("work_authorization") or {}).items()
            if isinstance(facts, dict) and country_code(code)
        },
    }


def check(status, reason, evidence=None, **details):
    return {"status": status, "reason": reason, "evidence": evidence, **details}


def overall(checks):
    states = {value["status"] for value in checks.values()}
    if "ineligible" in states:
        return "ineligible"
    return "unknown" if "unknown" in states else "eligible"


def timezone_check(job, description, candidate_offset):
    allowed = list(job.get("_feed_utc_offsets") or [])
    if not allowed and "_feed_utc_offsets" not in job:
        text = job.get("timezone_restrictions") or ""
        for sign, hours, minutes in re.findall(r"UTC([+-])(\d\d):(\d\d)", text):
            allowed.append((-1 if sign == "-" else 1) * (int(hours) + int(minutes) / 60))
    if allowed:
        observation = job.get("timezone_restrictions")
        if candidate_offset is None:
            return check("unknown", "Candidate UTC offset is unknown", observation, allowed_utc_offsets=allowed)
        fits = any(abs(offset - candidate_offset) < .01 for offset in allowed)
        if not fits and job.get("_unparsed_timezone_restrictions"):
            return check("unknown", "Some employer timezone restrictions could not be interpreted", observation,
                         allowed_utc_offsets=allowed, candidate_utc_offset=candidate_offset)
        return check("eligible" if fits else "ineligible",
                     "UTC offset is in the allowed set" if fits else "UTC offset is outside the allowed set",
                     observation, allowed_utc_offsets=allowed, candidate_utc_offset=candidate_offset)
    mention = TIMEZONE_MENTION.search(description)
    if mention or job.get("_unparsed_timezone_restrictions"):
        return check("unknown", "Confirm the stated timezone or working-hours requirement with the employer",
                     mention[0] if mention else job.get("timezone_restrictions"))
    return check("not_applicable", "No timezone restriction is stated")


def authorization_checks(country, context, existing, visa, visa_evidence):
    facts = context.get("authorizations", {}).get(country, {})
    allowed = facts.get("authorized")
    needs = facts.get("requires_sponsorship")
    if allowed is False and existing:
        authorization = check("ineligible", "Employer requires existing authorization for this country", existing[0])
    elif allowed is True:
        authorization = check("eligible", "Candidate confirmed existing work authorization")
    else:
        authorization = check("unknown", "Work authorization for the hiring country is unconfirmed",
                              existing[0] if existing else None)
    if needs is True or (allowed is False and needs is not False):
        if visa == "not_available":
            sponsorship = check("ineligible", "Employer rules out sponsorship and the candidate needs authorization", visa_evidence)
        elif visa == "available":
            sponsorship = check("eligible", "Employer states a sponsorship route is available", visa_evidence)
        else:
            sponsorship = check("unknown", "Confirm whether the employer sponsors applicants", visa_evidence)
    elif needs is False or allowed is True:
        sponsorship = check("not_applicable", "Candidate profile indicates no sponsorship is needed", visa_evidence)
    else:
        sponsorship = check("unknown", "Candidate sponsorship need is unconfirmed", visa_evidence)
    authorization.update(country=country, already_authorized=allowed, employer_requires_existing=bool(existing) or None)
    sponsorship.update(country=country, availability=visa, required=needs)
    return authorization, sponsorship


def evaluate_eligibility(job, targets):
    description = (job.get("_description") or "")[:16000]
    mode, countries, scope, place_evidence = employer_geography(job, description)
    context = targets.get("eligibility_context") or {}
    residence = context.get("residence")
    requested = codes(targets.get("location_countries") or [])
    preferences = context.get("preferences") or {}
    existing = EXISTING_AUTH.search(description)
    visa, visa_proof = availability(description, "visa", job.get("visa_sponsorship"))
    moving, moving_proof = availability(description, "relocation", job.get("relocation"))
    timezone = timezone_check(job, description, context.get("utc_offset"))
    modes = {key: preferences.get(key) for key in ("remote", "hybrid", "on_site")}
    mode_evidence = job.get("work_mode") if work_mode(job.get("work_mode")) else job.get("location")
    if mode is None and any(type(value) is bool for value in modes.values()):
        mode_check = check("unknown", "Employer work mode is unclear", mode_evidence)
    elif mode and modes[mode] is False:
        mode_check = check("ineligible", "Candidate explicitly excluded this work mode", mode_evidence)
    elif mode and modes[mode] is None and any(value is True for value in modes.values()):
        mode_check = check("unknown", "Candidate preference for this work mode is unconfirmed", mode_evidence)
    else:
        mode_check = check("eligible" if mode else "not_applicable", "No confirmed work-mode conflict", mode_evidence)
    mode_check["mode"] = mode

    allowed = sorted(set(countries) & set(requested)) if countries and requested else countries
    location_conflict = bool(countries and requested and not allowed)
    possible = allowed or ([residence] if scope == "worldwide" and residence else requested if scope == "worldwide" else []) or [None]
    paths = []
    for country in possible:
        if location_conflict:
            location = check("ineligible", "Employer hiring countries are outside the selected locations", place_evidence)
        elif not countries and scope != "worldwide":
            location = check("unknown", "Employer hiring country or remote territory is unclear", place_evidence)
        elif residence and country and residence != country and scope != "worldwide":
            if preferences.get("relocation") is False or (mode == "remote" and preferences.get("relocation") is not True):
                location = check("ineligible", "Current work country is outside the allowed territory", place_evidence)
            else:
                location = check("unknown", "A move to the hiring country needs confirmation", place_evidence)
        else:
            location = check("eligible", "Employer geography fits the selected country or worldwide scope", place_evidence)
        location.update(hiring_countries=countries, selected_countries=requested, candidate_country=residence)
        auth, sponsorship = authorization_checks(country, context, existing, visa, visa_proof)
        checks = {
            "location": location, "work_mode": mode_check, "work_authorization": auth,
            "sponsorship": sponsorship, "timezone": timezone,
        }
        paths.append((overall(checks), country, checks))

    rank = {"eligible": 2, "unknown": 1, "ineligible": 0}
    status, country, checks = max(paths, key=lambda path: (rank[path[0]], bool(residence and path[1] == residence)))
    international = INTERNATIONAL.search(description)
    return status, {
        **checks,
        "remote_scope": {"scope": scope, "countries": countries, "evidence": place_evidence},
        "relocation": {"availability": moving, "evidence": moving_proof, "candidate_open": preferences.get("relocation")},
        "international_candidates": {"availability": "available" if international else "unknown",
                                     "evidence": international[0] if international else None},
        "evaluated_country": country,
    }
