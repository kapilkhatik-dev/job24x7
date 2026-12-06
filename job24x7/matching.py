"""Match employer role and seniority evidence against the candidate's approved search."""

import re

from .profile import CAREER_LEVELS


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
    return targets


def title_level(title):
    signals = [level for level, pattern in LEVEL_PATTERNS.items() if re.search(pattern, title, re.I)]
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
    if any(contains_title(normalized, term) for term in blocked):
        relevance, title_match = "Excluded", "excluded"
    elif job.get("_adapter") == "alerts" and not job.get("verified_at"):
        relevance, title_match = "Needs review", "unverified"
    elif primary or related or suggestions:
        if any(contains_title(normalized, term) for term in primary):
            relevance, title_match = "Relevant", "primary"
        elif any(contains_title(normalized, term) for term in related):
            relevance, title_match = "Relevant", "related"
        elif (any(contains_title(normalized, term) for term in suggestions)
              or (targets.get("suggest_ai_engineering")
                  and AI_SCOPE_WORDS.intersection(normalized.split())
                  and any(contains_title(normalized, term) for term in ("Software Engineer", "Backend Engineer")))):
            relevance, title_match = "Relevant", "suggested"
        else:
            relevance, title_match = "Excluded", "outside_target"

    levels = targets.get("levels") or CAREER_LEVELS.get(targets.get("career_stage"))
    minimum = job.get("minimum_relevant_years")
    relevant_years = targets.get("relevant_experience_years")
    if level == "internship" and (levels is None or "internship" not in levels):
        fit, reason = "outside_target", "Internships are outside the chosen levels"
    elif levels and level and level not in levels:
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

    priority = job.get("priority")
    if relevance == "Excluded" or fit == "outside_target":
        priority = "Excluded"
    elif priority == "Excluded" or fit == "review":
        priority = "Review"
    return {
        **job, "relevance": relevance, "priority": priority, "title_match": title_match, "experience_level": level,
        "experience_fit": fit, "experience_reason": reason,
    }


def shortlist_match(job):
    return job["relevance"] == "Relevant" and job["experience_fit"] in {"match", "unspecified"}


def review_match(job, in_window):
    if job["relevance"] == "Excluded" or job["experience_fit"] == "outside_target":
        return False
    if job.get("posted_basis") == "employer_first_published":
        return in_window and not shortlist_match(job)
    return True
