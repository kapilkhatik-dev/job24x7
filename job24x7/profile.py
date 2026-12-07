"""Resolve employer form fields from candidate-confirmed local data."""

import hashlib
import json
import math
from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from .geography import country_code, country_records


class WorkflowError(ValueError):
    pass


CAREER_LEVELS = {
    "fresher": ("entry", "junior"),
    "early_career": ("entry", "junior", "mid"),
    "experienced": ("mid", "senior"),
    "career_switcher": ("entry", "junior"),
}
JOB_LEVELS = {"internship", "entry", "junior", "mid", "senior", "lead"}
PROFILE_FIELDS = {
    "name": {"first", "last", "preferred"},
    "contact": {"email", "phone", "city", "country", "utc_offset_hours", "linkedin", "github", "portfolio"},
    "documents": {"resume", "cover_letter"},
    "employment": {"notice_days", "start_date", "experience_years", "skills", "skills_years", "responsibilities"},
    "targets": {"titles", "related_titles", "exclude_titles", "location_countries", "freshness_hours",
                "career_stage", "levels", "relevant_experience_years"},
    "preferences": {"remote", "hybrid", "on_site", "relocation"},
}
DOCUMENT_EXTENSIONS = {".pdf", ".docx", ".doc", ".txt", ".rtf"}


def posting_hours(saved=None, override=None):
    hours = override if override is not None else saved
    if hours is None:
        return 24
    if type(hours) is not int or hours < 1:
        raise WorkflowError("Use a positive whole number of hours for the posting window.")
    return hours


def experience_years(value):
    return type(value) in (int, float) and 0 <= value <= 100 and math.isfinite(value)


def document_path(value, home):
    if not isinstance(value, str) or not value.strip():
        return None
    candidate = Path(value).expanduser()
    candidate = candidate if candidate.is_absolute() else home / candidate
    if candidate.suffix.casefold() not in DOCUMENT_EXTENSIONS or not candidate.is_file():
        return None
    return candidate.resolve()


def merge_candidate_profile(profile, patch, home):
    """Merge only reviewed profile fields without rewriting tracker or submission policy."""
    if not isinstance(patch, dict) or not patch:
        raise WorkflowError("Provide the confirmed candidate profile fields to save.")
    updated = dict(profile)
    for section, fields in patch.items():
        if section == "work_authorization":
            updated[section] = merge_authorizations(updated.get(section) or {}, fields)
            continue
        if section not in PROFILE_FIELDS or not isinstance(fields, dict) or fields.keys() - PROFILE_FIELDS[section]:
            raise WorkflowError("Only supported candidate profile fields can be updated during setup.")
        values = {**updated.get(section, {})}
        for field, value in fields.items():
            if value is not None:
                if section == "documents":
                    path = document_path(value, home)
                    if path is None:
                        raise WorkflowError("Use an accessible PDF, Word, plain-text, or RTF file for the selected document.")
                    value = str(path)
                elif field == "freshness_hours":
                    value = posting_hours(value)
                elif field == "career_stage":
                    if not isinstance(value, str) or value not in CAREER_LEVELS:
                        raise WorkflowError("Choose fresher, early_career, experienced, or career_switcher.")
                elif field in {"experience_years", "relevant_experience_years"}:
                    if not experience_years(value):
                        raise WorkflowError("Specify confirmed years of experience as a nonnegative number.")
                elif field in {"levels", "skills", "titles", "related_titles", "exclude_titles", "location_countries", "responsibilities"}:
                    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
                        raise WorkflowError(f"{field} must be a list of nonempty strings.")
                    value = list(dict.fromkeys(item.strip() for item in value))
                    if field == "location_countries":
                        value = [country_code(item) for item in value]
                        if any(item is None for item in value):
                            raise WorkflowError("Use an ISO country code or a country name for each selected location.")
                        value = list(dict.fromkeys(value))
                    if field == "levels" and set(value) - JOB_LEVELS:
                        raise WorkflowError("Use internship, entry, junior, mid, senior, or lead as job levels.")
                elif field == "skills_years":
                    if not isinstance(value, dict) or not all(
                        isinstance(key, str) and key.strip() and experience_years(years)
                        for key, years in value.items()
                    ):
                        raise WorkflowError("Provide only confirmed years for each skill.")
                    value = {**(values.get(field) or {}), **value}
                elif field == "utc_offset_hours":
                    if type(value) not in (int, float) or not -12 <= value <= 14:
                        raise WorkflowError("Use a numeric UTC offset from -12 to 14 hours.")
                elif field == "notice_days":
                    if type(value) is not int or value < 0:
                        raise WorkflowError("Provide the confirmed notice period in days.")
                elif section == "preferences":
                    if type(value) is not bool:
                        raise WorkflowError("Work and relocation preferences must be Boolean.")
                elif not isinstance(value, str) or not value.strip():
                    raise WorkflowError(f"{field} must be confirmed text.")
                else:
                    value = value.strip()
            values[field] = value
        updated[section] = values
    return updated


def merge_authorizations(existing, fields):
    if not isinstance(fields, dict):
        raise WorkflowError("Provide confirmed work authorization by country.")
    updated = country_records(existing)
    for key, values in fields.items():
        code = country_code(key)
        if (not code or not isinstance(values, dict) or not values
                or values.keys() - {"authorized", "requires_sponsorship"}
                or any(type(value) is not bool and value is not None for value in values.values())):
            raise WorkflowError("Use a country with authorized and requires_sponsorship set to true, false, or null.")
        updated[code] = {**(updated.get(code) or {}), **values}
    return updated


# Only stable facts belong here. The CLI provides exact-label overrides for other prompts.
KEYS = {
    "first_name": "name.first", "last_name": "name.last", "preferred_name": "name.preferred",
    "email": "contact.email", "phone": "contact.phone", "city": "contact.city",
    "country_of_residence": "contact.country", "linkedin": "contact.linkedin",
    "github": "contact.github", "portfolio": "contact.portfolio",
    "resume": "documents.resume", "cover_letter": "documents.cover_letter",
    "notice_days": "employment.notice_days", "start_date": "employment.start_date",
    "experience_years": "employment.experience_years",
    "willing_to_relocate": "preferences.relocation",
}
LABELS = {
    "first name": "first_name", "last name": "last_name", "preferred name": "preferred_name",
    "email": "email", "email address": "email", "phone": "phone", "phone number": "phone",
    "city": "city", "country of residence": "country_of_residence",
    "linkedin": "linkedin", "linkedin profile": "linkedin", "github": "github", "github profile": "github",
    "portfolio": "portfolio", "résumé": "resume", "resume": "resume", "cv": "resume",
    "resume/cv": "resume", "cover letter": "cover_letter",
}
CONTEXT_FIELDS = {
    "authorized_to_work": ("work_authorization", "authorized"),
    "requires_sponsorship": ("work_authorization", "requires_sponsorship"),
    "salary_expectation": ("compensation", "answer"),
}
REVIEW_FIELDS = {"consent", "attestation", "signature", "captcha", "otp", "password", "demographics", "sensitive"}
TYPES = {"text", "textarea", "email", "phone", "url", "file", "select", "multi_select", "boolean", "integer", "number", "date"} | REVIEW_FIELDS


def https_url(value):
    try:
        parts = urlsplit(value)
        return parts.scheme == "https" and bool(parts.hostname) and parts.username is None and parts.port in (None, 443)
    except (AttributeError, ValueError, TypeError):
        return False


def label_key(label):
    return " ".join(label.split()).rstrip("* ").casefold()


def nested(data, path):
    for key in path.split("."):
        if not isinstance(data, dict):
            return None
        data = data.get(key)
    return data


def confirmed(mapping, label):
    for prompt, answer in mapping.items():
        if label_key(prompt) == label and isinstance(answer, dict) and answer.get("confirmed") is True:
            return answer.get("value")
    return None


def answer_for(profile, job_id, field, country):
    label = label_key(field["label"])
    for overrides in (profile.get("job_answers", {}).get(job_id, {}), profile.get("question_answers", {})):
        value = confirmed(overrides, label)
        if value is not None:
            return value, "confirmed exact question"
    key = field.get("answer_key") or LABELS.get(label)
    if key in KEYS:
        return nested(profile, KEYS[key]), KEYS[key]
    if key in CONTEXT_FIELDS and country:
        section, name = CONTEXT_FIELDS[key]
        if section == "work_authorization":
            code = country_code(country) or country
            value = nested(country_records(profile.get(section) or {}), f"{code}.{name}")
            return value, f"{section}.{code}.{name}"
        return nested(profile, f"{section}.{country}.{name}"), f"{section}.{country}.{name}"
    if key == "skill_years" and field.get("skill"):
        match = label_key(field["skill"])
        for skill, years in nested(profile, "employment.skills_years").items():
            if label_key(skill) == match:
                return years, "employment.skills_years"
    return None, ""


def validate_answer(value, field, home):
    kind = field["type"]
    options = field.get("options", [])
    if kind == "boolean" and type(value) is bool:
        return value
    if kind == "integer" and type(value) is int:
        return value
    if kind == "number" and type(value) in (int, float):
        return value
    if kind == "select":
        if isinstance(value, str) and value in options:
            return value
        if type(value) is bool:
            choices = [option for option in options if label_key(option) == ("yes" if value else "no")]
            if len(choices) == 1 and {label_key(option) for option in options} >= {"yes", "no"}:
                return choices[0]
    if kind == "multi_select" and isinstance(value, list) and value and all(isinstance(item, str) and item in options for item in value):
        return list(dict.fromkeys(value))
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if kind in {"text", "textarea", "email", "phone", "url"}:
        limit = field.get("max_length")
        if limit is not None and len(text) > limit:
            return None
        if kind == "email" and ("@" not in text or " " in text):
            return None
        if kind == "url" and not https_url(text):
            return None
        return text
    if kind == "date":
        try:
            return date.fromisoformat(text).isoformat()
        except ValueError:
            return None
    if kind == "file":
        candidate = document_path(text, home)
        if candidate is None:
            return None
        with candidate.open("rb") as stream:
            return {"path": str(candidate), "sha256": hashlib.file_digest(stream, "sha256").hexdigest()}
    return None


def prepare_answers(profile, home, job_id, fields, country=None):
    if country is not None and (not isinstance(country, str) or len(country) != 2 or not country.isascii() or not country.isalpha()):
        raise WorkflowError("Use the two-letter country code that applies to the question.")
    country = country.upper() if country else None
    if not isinstance(fields, list) or not fields or len(fields) > 150:
        raise WorkflowError("Pass the actual application fields as a nonempty list of up to 150 entries.")
    answers, blocked, skipped = [], [], []
    ids = set()
    for field in fields:
        if not isinstance(field, dict) or not all(isinstance(field.get(key), str) and field[key].strip() for key in ("id", "label", "type")):
            raise WorkflowError("Each form field requires a string id, label, and type.")
        identity, kind = field["id"], field["type"]
        if identity in ids or kind not in TYPES:
            raise WorkflowError("Field IDs must be unique and field types must be supported.")
        ids.add(identity)
        if "required" in field and type(field["required"]) is not bool:
            raise WorkflowError("The required field flag must be Boolean.")
        if "max_length" in field and (type(field["max_length"]) is not int or field["max_length"] < 1):
            raise WorkflowError("The field max_length must be a positive integer.")
        if "options" in field and (not isinstance(field["options"], list) or not all(isinstance(option, str) for option in field["options"])):
            raise WorkflowError("Options must be a list of exact strings shown by the form.")
        if kind in REVIEW_FIELDS:
            reason = "Candidate action or explicit review"
        else:
            value, source = answer_for(profile, job_id, field, country)
            answer = validate_answer(value, field, home)
            if answer is not None:
                answers.append({"id": identity, "value": answer, "source": source})
                continue
            reason = "No compatible confirmed answer"
        entry = {"id": identity, "label": field["label"], "reason": reason}
        (blocked if field.get("required", True) else skipped).append(entry)
    return {"answers": answers, "blocked": blocked, "skipped": skipped, "ready": not blocked}


def read_json(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))
