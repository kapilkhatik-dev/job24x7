"""Score observable candidate fit and show the evidence for each dimension."""

import re

WEIGHTS = {"role": 30, "skills": 30, "responsibilities": 15, "experience": 15, "seniority": 10}
SKILL_ALIASES = {
    "rag": ("rag", "retrieval augmented generation"),
    "llm": ("llm", "llms", "large language model", "large language models"),
    "genai": ("genai", "gen ai", "generative ai"),
    "postgresql": ("postgresql", "postgres"),
    "kubernetes": ("kubernetes", "k8s"),
    "javascript": ("javascript", "js"),
    "amazon web services": ("amazon web services", "aws"),
    "google cloud": ("google cloud", "google cloud platform", "gcp"),
    "continuous integration": ("continuous integration", "ci cd", "cicd"),
}
SKILL_NAMES = {alias: canonical for canonical, names in SKILL_ALIASES.items() for alias in names}
KNOWN_SKILLS = set(SKILL_ALIASES) | {
    "python", "fastapi", "docker", "terraform", "sql", "redis", "typescript", "java",
    "spark", "pytorch", "tensorflow", "react", "rust", "salesforce", "excel", "tableau",
}
REQUIRED = re.compile(r"\b(?:required skills?|requirements?|must have|must know|proficiency in|required experience with)\b[\s:\u2013-]*", re.IGNORECASE)
OPTIONAL = re.compile(r"\b(?:preferred|nice to have|desirable|bonus|optional|a plus|not required|no minimum)\b", re.IGNORECASE)
MINIMUM = re.compile(
    r"\b(?:at least\s+|(?:a\s+)?minimum(?:\s+of)?\s+)?"
    r"(?P<years>[0-9]{1,2})(?:\s*(?P<plus>\+))?\s+years?\s+of\s+"
    r"(?:(?:relevant|professional|industry|overall)\s+){1,3}experience\b",
    re.IGNORECASE,
)
REQUIREMENT_WORD = re.compile(r"\b(?:required|must|minimum|at least)\b", re.IGNORECASE)
WORDS = re.compile(r"[\w+#]+")
DUTY_WORDS = {
    "built": "build", "building": "build", "builds": "build", "developed": "build", "developing": "build",
    "services": "service", "apis": "api", "pipelines": "pipeline", "deploying": "deploy", "deployed": "deploy",
    "designed": "design", "designing": "design", "models": "model", "evaluating": "evaluate", "evaluated": "evaluate",
}
STOP = {
    "a", "an", "and", "are", "as", "at", "be", "by", "can", "for", "from", "has", "have", "in", "is", "it", "of",
    "on", "or", "that", "the", "to", "using", "we", "with", "will", "you", "your",
}


class ListingText:
    def __init__(self, title, description):
        self.title = title
        self.description = description[:16000]
        self.text = f"{title}\n{self.description}"
        matched = list(WORDS.finditer(self.text))
        self.words = [match[0].casefold() for match in matched]
        self.positions = [match.start() for match in matched]

    def evidence(self, phrases):
        for phrase in phrases:
            tokens = WORDS.findall(phrase.casefold())
            if not tokens:
                continue
            for index, token in enumerate(self.words):
                if token == tokens[0] and self.words[index:index + len(tokens)] == tokens:
                    start = max(0, self.positions[index] - 55)
                    end = min(len(self.text), self.positions[index + len(tokens) - 1] + len(tokens[-1]) + 65)
                    return self.text[start:end].strip()
        return None


def overall_minimum(description):
    """Read explicit general experience requirements, leaving skill-specific years alone."""
    for sentence in re.split(r"[.;\n]", description[:16000]):
        match = MINIMUM.search(sentence)
        # A trailing "with Kubernetes" qualifies the experience requirement.
        if (match and not OPTIONAL.search(sentence) and (match["plus"] or REQUIREMENT_WORD.search(sentence))
                and not re.match(r"\s+(?:with|in|using|working)\b", sentence[match.end():], re.IGNORECASE)):
            return int(match["years"]), sentence.strip()[:220]
    return None, None


def required_skill_text(description):
    in_required_section = False
    for sentence in re.split(r"[.;\n]", description):
        sentence = sentence.strip()
        if not sentence:
            continue
        marker = REQUIRED.search(sentence)
        if OPTIONAL.search(sentence) or re.match(r"^(?:benefits|responsibilities|about|what you.ll do)\b", sentence, re.IGNORECASE):
            in_required_section = False
        if marker:
            segment = OPTIONAL.split(sentence[marker.end():], maxsplit=1)[0].strip()
            if not segment and not OPTIONAL.search(sentence):
                in_required_section = True
        else:
            segment = sentence if in_required_section else ""
        if (segment and not OPTIONAL.search(sentence[:marker.end()] if marker else sentence)
                and not re.search(r"\b(?:or|either)\b", segment, re.IGNORECASE)):
            yield segment[:300]


def skill_results(listing, candidate):
    known = {}
    for value in candidate:
        term = " ".join(WORDS.findall(value.casefold()))
        if term:
            known.setdefault(SKILL_NAMES.get(term, term), value)
    matches = []
    for key, label in known.items():
        snippet = listing.evidence(SKILL_ALIASES.get(key, (key,)))
        if snippet:
            matches.append({"candidate": label, "listing": snippet})
    gap_evidence = {}
    for segment in required_skill_text(listing.description):
        requirement = ListingText("", segment)
        for key in sorted(KNOWN_SKILLS - known.keys() - gap_evidence.keys()):
            if requirement.evidence(SKILL_ALIASES.get(key, (key,))):
                gap_evidence[key] = segment[:180]
    gaps = [{"skill": key, "listing": text} for key, text in gap_evidence.items()]
    if gaps and known:
        score = round(100 * len(matches) / (len(matches) + len(gaps)))
    elif matches:
        score = min(100, 55 + 15 * len(matches))
    else:
        score = None
    return score, matches[:8], gaps[:8]


def duty_terms(text):
    tokens = text.casefold().replace("retrieval-augmented generation", "rag").replace("retrieval augmented generation", "rag")
    return {DUTY_WORDS.get(word, word) for word in WORDS.findall(tokens) if word not in STOP and len(word) > 1}


def responsibility_results(description, duties):
    segments = [(sentence.strip(), duty_terms(sentence)) for sentence in re.split(r"[.;\n]", description) if sentence.strip()]
    matched = []
    for duty in duties:
        terms = duty_terms(duty)
        evidence = [
            (len(terms & terms_in_segment), text) for text, terms_in_segment in segments
            if len(terms & terms_in_segment) >= max(2, (len(terms) * 3 + 4) // 5)
        ]
        if evidence:
            _, text = max(evidence, key=lambda item: item[0])
            matched.append({"candidate": duty[:220], "listing": text[:220]})
    score = round(100 * len(matched) / len(duties)) if matched else None
    return score, matched[:6]


def dimension(name, score, reason, evidence=None, **details):
    return {"score": score, "weight": WEIGHTS[name], "reason": reason, "evidence": evidence or [], **details}


def explain_fit(job, targets, title_preference, levels, minimum_evidence):
    title_match, level = job["title_match"], job["experience_level"]
    minimum = job["minimum_relevant_years"]
    listing = ListingText(job.get("title") or "", job.get("_description") or "")
    employment = targets.get("fit_profile") or {}
    skills_score, skills, gaps = skill_results(listing, employment.get("skills") or [])
    duties_score, duties = responsibility_results(listing.description, employment.get("responsibilities") or [])
    years = targets.get("relevant_experience_years")
    experience_score = None if years is None or minimum is None else 100 if years >= minimum else 0
    role_score = {"primary": 100, "related": 85, "suggested": 65, "excluded": 0, "outside_target": 0}.get(title_match)
    role_reasons = {
        "primary": "Title matches a primary search role",
        "related": "Title matches a candidate-approved related role",
        "suggested": "Title matches a built-in related role pattern",
        "excluded": "Title matches a candidate exclusion",
        "outside_target": "Title is outside the selected search roles",
        "unverified": "Open the employer listing to confirm the job title",
        "unfiltered": "Candidate has no title filter for this search",
    }
    evidence = {
        "role": dimension("role", role_score, role_reasons[title_match],
                          [{"listing": listing.title, "candidate": title_preference}] if title_preference else []),
        "skills": dimension("skills", skills_score,
                            "Compare listing skill mentions with confirmed candidate skills" if skills or gaps
                            else "No corroborated skill match is available",
                            skills, unconfirmed_required=gaps),
        "responsibilities": dimension("responsibilities", duties_score,
                                      "Candidate duties overlap the employer description" if duties
                                      else "No comparable responsibilities are established", duties),
        "experience": dimension("experience", experience_score,
                                "Compared confirmed relevant years with the employer minimum" if experience_score is not None
                                else "A relevant-years figure or an explicit employer minimum is missing",
                                [{"listing": minimum_evidence, "candidate": f"{years} relevant years confirmed" if years is not None else None}]
                                if minimum is not None else [],
                                required_years=minimum, confirmed_years=years),
        "seniority": dimension("seniority", None if not levels or not level else 100 if level in levels else 0,
                               "Compared selected and advertised levels" if levels and level
                               else "Level evidence or candidate preferences are missing",
                               [{"listing": level, "candidate": list(levels)}] if levels and level else []),
    }
    known = [part for part in evidence.values() if part["score"] is not None]
    coverage = sum(part["weight"] for part in known)
    score = round(sum(part["score"] * part["weight"] for part in known) / 100) if known else None
    return score, coverage, evidence
