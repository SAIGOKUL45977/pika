"""Load a private scholarship profile from Actions secrets or a local file."""

import json
import math
import os
from importlib import import_module


PROFILE_FIELDS = (
    "name", "degree", "branch", "year", "cgpa", "state", "category",
    "income", "gender", "marks_12th", "marks_10th", "certifications", "college",
)
REQUIRED_FIELDS = ("cgpa", "category", "income", "marks_12th", "college")
ENV_PREFIX = "PIKA_PROFILE_"


class ProfileConfigError(ValueError):
    """An incomplete or invalid profile; messages never include private values."""


def _env_name(field):
    return ENV_PREFIX + field.upper()


def _number(value, field, integer=False, minimum=0, maximum=None):
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ProfileConfigError(f"{_env_name(field)} must be a number.")
    try:
        number = int(value) if integer else float(value)
    except (ValueError, TypeError, OverflowError):
        raise ProfileConfigError(f"{_env_name(field)} must be a valid number.") from None
    if (not integer and not math.isfinite(number)) or (
        integer and isinstance(value, float) and value != number
    ):
        raise ProfileConfigError(f"{_env_name(field)} must be a finite valid number.")
    if number < minimum or (maximum is not None and number > maximum):
        raise ProfileConfigError(f"{_env_name(field)} is outside the supported range.")
    return number


def _validate(profile):
    if not isinstance(profile, dict):
        raise ProfileConfigError("The local PROFILE must be a dictionary.")
    missing = [field for field in REQUIRED_FIELDS if profile.get(field) is None or (
        isinstance(profile[field], str) and not profile[field].strip()
    )]
    if missing:
        names = ", ".join(_env_name(field) for field in missing)
        raise ProfileConfigError(f"Missing required profile settings: {names}.")

    result = dict(profile)
    for field in PROFILE_FIELDS:
        value = result.get(field)
        if value is None:
            if field == "certifications" and field in result:
                raise ProfileConfigError("PIKA_PROFILE_CERTIFICATIONS must be a JSON list of non-empty strings.")
            continue
        if field in ("cgpa", "marks_12th", "marks_10th"):
            result[field] = _number(value, field, maximum=10 if field == "cgpa" else 100)
        elif field in ("income", "year"):
            result[field] = _number(
                value, field, integer=True, minimum=1 if field == "year" else 0,
                maximum=8 if field == "year" else None,
            )
        elif field == "certifications":
            if not isinstance(value, list) or any(
                not isinstance(item, str) or not item.strip() for item in value
            ):
                raise ProfileConfigError("PIKA_PROFILE_CERTIFICATIONS must be a JSON list of non-empty strings.")
            result[field] = [item.strip() for item in value]
        else:
            if not isinstance(value, str) or not value.strip():
                raise ProfileConfigError(f"{_env_name(field)} must be non-empty text.")
            result[field] = value.strip()
    result.setdefault("certifications", [])
    return result


def _mask_for_actions(profile):
    """Also mask normalized numbers used by the existing message formatter."""
    masks = set()
    for value in profile.values():
        for item in value if isinstance(value, list) else [value]:
            if isinstance(item, (str, int, float)):
                masks.add(str(item))
                if isinstance(item, int):
                    masks.add(f"{item:,}")
    for value in sorted(masks):
        if value:
            escaped = value.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            print(f"::add-mask::{escaped}")


def load_profile():
    """Actions always uses env; locally any profile env value selects env mode."""
    in_actions = os.getenv("GITHUB_ACTIONS", "").lower() == "true"
    has_env_profile = any(_env_name(field) in os.environ for field in PROFILE_FIELDS)
    if in_actions or has_env_profile:
        profile = {}
        for field in PROFILE_FIELDS:
            raw = os.getenv(_env_name(field), "").strip()
            if not raw:
                continue
            if field == "certifications":
                try:
                    raw = json.loads(raw)
                except (ValueError, TypeError):
                    raise ProfileConfigError("PIKA_PROFILE_CERTIFICATIONS must be valid JSON.") from None
            profile[field] = raw
    else:
        try:
            module = import_module("tools.profile_config")
        except ModuleNotFoundError as error:
            if error.name != "tools.profile_config":
                raise
            raise ProfileConfigError(
                "No private profile configured. Locally, copy tools/profile_config.example.py "
                "to tools/profile_config.py and fill it in, or set PIKA_PROFILE_* environment "
                "variables. GitHub Actions requires the profile secrets listed in README.md."
            ) from None
        if not hasattr(module, "PROFILE"):
            raise ProfileConfigError("tools/profile_config.py must define PROFILE.")
        profile = module.PROFILE

    profile = _validate(profile)
    if in_actions:
        _mask_for_actions(profile)
    return profile


if __name__ == "__main__":
    try:
        load_profile()
    except ProfileConfigError as error:
        raise SystemExit(f"Profile configuration error: {error}") from None
    print("Profile configuration is valid.")
