"""Match employer role and seniority evidence against the candidate's approved search."""

import re

from .eligibility import candidate_geography, evaluate_eligibility
from .fit import explain_fit, overall_minimum
from .profile import CAREER_LEVELS
from .publication import has_original_evidence

LEVEL_PATTERNS = {
    "internship": r"\b(intern(?:ship)?|co[\s-]?op)\b",
    "entry": r"\b(new[\s-]?grad(?:uate)?|graduate|fresher|entry[\s-]?level|trainee|apprentice(?:ship)?)\b",
    "junior": r"\b(junior|jr\.?|associate|early[\s-]?career)\b",
    "mid": r"\b(mid[\s-]?(?:level|career)|intermediate)\b",
    "senior": r"\b(senior|sr\.?)\b",
    "lead": r"\b(staff|principal|lead|director|head of|engineering manager)\b",
}


AI_TITLE_FAMILY = (
    "Applied AI Engineer", "Applied AI Developer", "Generative AI Engineer", "GenAI Engineer",
    "Gen AI Engineer", "LLM Engineer", "Large Language Model Engineer", "Agentic AI Engineer",
    "AI Software Engineer", "AI Application Engineer", "AI Engineer",
)
AI_SCOPE_WORDS = {"ai", "genai", "llm", "agentic"}


def title_words(text):
    return " ".join(re.findall(r"[\w+#]+", text.casefold()))


def contains_title(title, phrase):
    words = title_words(phrase)
    return bool(words) and f" {words} " in f" {title} "


def discovery_targets(profile):
    targets = dict(profile.get("targets", {}))
    primary = targets.get("titles") or []
    ai_target = any(
        contains_title(title_words(title), phrase)
        for title in primary for phrase in AI_TITLE_FAMILY
    )
    automatic = targets.get("related_titles") is None and ai_target
    suggestions = list(AI_TITLE_FAMILY) if automatic else []
    if automatic:
        skills = {title_words(skill) for skill in profile.get("employment", {}).get("skills") or []}
        if skills & {"mlops", "llmops", "docker", "kubernetes", "fastapi", "model serving"}:
            suggestions.append("AI Platform Engineer")
    primary_words = {title_words(term) for term in primary}
    targets["suggested_titles"] = [term for term in suggestions if title_words(term) not in primary_words]
    targets["suggest_ai_engineering"] = automatic
    targets["eligibility_context"] = candidate_geography(profile)
    employment = profile.get("employment") or {}
    targets["fit_profile"] = {key: employment.get(key) or [] for key in ("skills", "responsibilities")}
    return targets


def title_level(title):
    signals = [level for level, pattern in LEVEL_PATTERNS.items() if re.search(pattern, title, re.IGNORECASE)]
    if set(signals) <= {"entry", "junior"} and signals:
        return signals[0]
    return signals[0] if len(signals) == 1 else None


def match_listing(job, targets):
    """Resolve matches at read time so a profile change affects saved jobs as well."""
    title = job.get("title") or ""
    normalized = title_words(title)
    primary = targets.get("titles") or []
    related = targets.get("related_titles") or []
    suggestions = targets.get("suggested_titles") or []
    blocked = targets.get("exclude_titles") or []
    relevance = job.get("relevance", "Relevant")
    level = job.get("verified_level") or title_level(title)
    title_match = "unfiltered"
    preference = next((term for term in blocked if contains_title(normalized, term)), None)
    if preference:
        relevance, title_match = "Excluded", "excluded"
    elif job.get("_adapter") == "alerts" and not job.get("verified_at"):
        relevance, title_match = "Needs review", "unverified"
    elif primary or related or suggestions:
        for kind, terms in (("primary", primary), ("related", related), ("suggested", suggestions)):
            preference = next((term for term in terms if contains_title(normalized, term)), None)
            if preference:
                relevance, title_match = "Relevant", kind
                break
        else:
            if (targets.get("suggest_ai_engineering") and AI_SCOPE_WORDS.intersection(normalized.split())
                    and any(contains_title(normalized, term) for term in ("Software Engineer", "Backend Engineer"))):
                relevance, title_match = "Relevant", "suggested"
                preference = primary[0] if primary else None
            else:
                relevance, title_match = "Excluded", "outside_target"

    levels = targets.get("levels") or CAREER_LEVELS.get(targets.get("career_stage"))
    minimum = job.get("minimum_relevant_years")
    minimum_evidence = job.get("verification_evidence")
    if minimum is None:
        minimum, minimum_evidence = overall_minimum(job.get("_description") or "")
    elif not minimum_evidence:
        minimum_evidence = f"Employer minimum recorded as {minimum} years"
    relevant_years = targets.get("relevant_experience_years")
    if levels and level and level not in levels:
        fit, reason = "outside_target", "Employer level is outside the chosen levels"
    elif minimum is not None and relevant_years is not None and relevant_years < minimum:
        fit, reason = "outside_target", "Employer minimum exceeds confirmed relevant experience"
    elif levels and not level:
        fit, reason = "review", "Employer level needs verification"
    elif minimum and relevant_years is None and levels:
        fit, reason = "review", "Relevant years need confirmation against the employer minimum"
    elif levels:
        fit, reason = "match", "Employer level matches the chosen levels"
    else:
        fit, reason = "unspecified", "Candidate levels have not been set"

    status, checks = evaluate_eligibility(job, targets)
    priority = job.get("priority")
    if relevance == "Excluded" or fit == "outside_target" or status == "ineligible":
        priority = "Excluded"
    elif priority == "Excluded" or fit == "review":
        priority = "Review"
    result = {
        **job, "relevance": relevance, "priority": priority, "title_match": title_match, "experience_level": level,
        "experience_fit": fit, "experience_reason": reason, "minimum_relevant_years": minimum,
        "eligibility_status": status, "eligibility_checks": checks,
    }
    score, coverage, evidence = explain_fit(result, targets, preference, levels, minimum_evidence)
    return {**result, "match_score": score, "match_coverage": coverage, "match_evidence": evidence}


def visible_for_discovery(job, attempts, now):
    expiry = job.get("_expiry_date")
    return (job["job_id"] not in attempts and job.get("open") is not False
            and (not expiry or expiry >= now.date().isoformat()))


def shortlist_match(job):
    return (job["relevance"] == "Relevant" and job["experience_fit"] in {"match", "unspecified"}
            and job.get("eligibility_status") != "ineligible")


def review_match(job, in_window):
    if (job["relevance"] == "Excluded" or job["experience_fit"] == "outside_target"
            or job.get("eligibility_status") == "ineligible"):
        return False
    if has_original_evidence(job):
        return in_window and not shortlist_match(job)
    return True
