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


def title_level(title):
    signals = [level for level, pattern in LEVEL_PATTERNS.items() if re.search(pattern, title, re.I)]
    if set(signals) <= {"entry", "junior"} and signals:
        return signals[0]
    return signals[0] if len(signals) == 1 else None


def match_listing(job, targets):
    """Resolve matches at read time so a profile change affects saved jobs as well."""
    title = job.get("title") or ""
    normalized = title.casefold()
    terms = targets.get("titles") or []
    blocked = targets.get("exclude_titles") or []
    relevance = job.get("relevance", "Relevant")
    level = job.get("verified_level") or title_level(title)
    if any(term.casefold() in normalized for term in blocked):
        relevance = "Excluded"
    elif job.get("_adapter") == "alerts" and not job.get("verified_at"):
        relevance = "Needs review"
    elif terms:
        relevance = "Relevant" if any(term.casefold() in normalized for term in terms) else "Excluded"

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
        **job, "relevance": relevance, "priority": priority, "experience_level": level,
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
