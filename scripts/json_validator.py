"""
JSON Validator for synthesis API responses.
Validates, auto-fixes, and schema-checks Claude API JSON output.
"""
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger("intel-feed.validator")

ERRORS_DIR = Path("errors")

# Load schema
_SCHEMA_PATH = Path(__file__).parent.parent / "config" / "synthesis_schema.json"


def _load_schema() -> dict:
    """Load the synthesis schema definition."""
    try:
        with open(_SCHEMA_PATH, "r") as f:
            return json.load(f)
    except Exception:
        logger.warning("Could not load synthesis schema, using defaults")
        return {
            "required_top_level": ["executive_summary", "items", "regions",
                                   "source_divergences", "flagged_items", "collection_gaps"],
            "valid_priorities": ["critical", "important", "notable", "routine"],
            "item_required_fields": ["id", "headline", "priority", "primary_region",
                                     "sources", "assessment", "assessment_short"],
        }


def clean_json_response(raw: str) -> str:
    """
    Strip common non-JSON artifacts from API responses:
    - Markdown code fences (```json ... ```)
    - Leading preamble text before the first { or [
    - Trailing text after the last } or ]
    - BOM and whitespace
    """
    if not raw:
        return ""

    text = raw.strip()

    # Remove BOM
    text = text.lstrip("\ufeff")

    # Strip markdown code fences
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
    if text.endswith("```"):
        text = text.rsplit("```", 1)[0]
    text = text.strip()

    # Strip leading preamble before first { or [
    first_brace = text.find("{")
    first_bracket = text.find("[")
    starts = [i for i in [first_brace, first_bracket] if i >= 0]
    if starts:
        text = text[min(starts):]

    # Strip trailing content after last matching } or ]
    last_brace = text.rfind("}")
    last_bracket = text.rfind("]")
    ends = [i for i in [last_brace, last_bracket] if i >= 0]
    if ends:
        text = text[:max(ends) + 1]

    return text


def try_parse_json(raw: str) -> dict | None:
    """Attempt to parse JSON, with auto-fix for common issues."""
    if not raw or not raw.strip():
        return None

    cleaned = clean_json_response(raw)
    if not cleaned:
        return None

    # Attempt 1: direct parse
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    # Attempt 2: try to fix truncated JSON by closing open braces/brackets
    try:
        fixed = _fix_truncated_json(cleaned)
        return json.loads(fixed)
    except (json.JSONDecodeError, Exception):
        pass

    return None


def _fix_truncated_json(text: str) -> str:
    """Try to fix truncated JSON by closing unclosed braces/brackets."""
    open_braces = text.count("{") - text.count("}")
    open_brackets = text.count("[") - text.count("]")

    # If we're inside a string (odd number of unescaped quotes), close it
    in_string = False
    escaped = False
    for c in text:
        if escaped:
            escaped = False
            continue
        if c == "\\":
            escaped = True
            continue
        if c == '"':
            in_string = not in_string

    if in_string:
        text += '"'

    # Close open structures
    text += "]" * max(0, open_brackets)
    text += "}" * max(0, open_braces)

    return text


def log_error_response(raw: str, context: str = "synthesis"):
    """Save failed API response to errors/ directory for debugging."""
    ERRORS_DIR.mkdir(exist_ok=True)
    timestamp = datetime.now(timezone.utc).strftime("%Y-%m-%d_%H%M")
    filepath = ERRORS_DIR / f"{context}_error_{timestamp}.txt"
    try:
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(f"Context: {context}\n")
            f.write(f"Timestamp: {timestamp}\n")
            f.write(f"Raw response length: {len(raw) if raw else 0}\n")
            f.write("=" * 60 + "\n")
            f.write(raw or "(empty response)")
        logger.info(f"Error response saved to {filepath}")
    except Exception as e:
        logger.warning(f"Could not save error response: {e}")


def validate_schema(data: dict) -> tuple[bool, list[str]]:
    """
    Validate parsed JSON against the synthesis schema.
    Returns (is_valid, list_of_warnings).
    Warnings are logged but don't block rendering.
    """
    schema = _load_schema()
    warnings = []

    # Check required top-level keys
    for key in schema.get("required_top_level", []):
        if key not in data:
            warnings.append(f"Missing required top-level key: {key}")

    # Validate items array
    items = data.get("items", [])
    if not isinstance(items, list):
        warnings.append(f"'items' is not a list (got {type(items).__name__})")
        items = []

    item_required = schema.get("item_required_fields", [])
    valid_priorities = schema.get("valid_priorities", [])

    for i, item in enumerate(items):
        if not isinstance(item, dict):
            warnings.append(f"items[{i}] is not a dict")
            continue
        for field in item_required:
            if field not in item:
                warnings.append(f"items[{i}] missing required field: {field}")
        priority = item.get("priority", "")
        if priority and priority not in valid_priorities:
            warnings.append(f"items[{i}] invalid priority '{priority}', expected one of {valid_priorities}")

    # Validate regions
    regions = data.get("regions", [])
    if isinstance(regions, list):
        for i, region in enumerate(regions):
            if isinstance(region, dict):
                for field in schema.get("region_required_fields", []):
                    if field not in region:
                        warnings.append(f"regions[{i}] missing field: {field}")

    # Log warnings
    for w in warnings:
        logger.warning(f"[Schema] {w}")

    # Consider it valid if we at least have executive_summary and items
    is_valid = "executive_summary" in data and isinstance(data.get("items"), list)
    return is_valid, warnings


def validate_synthesis_response(raw: str) -> dict | None:
    """
    Main entry point: clean, parse, validate.
    Returns validated dict or None if unrecoverable.
    """
    parsed = try_parse_json(raw)

    if parsed is None:
        log_error_response(raw, "synthesis_parse_failure")
        return None

    is_valid, warnings = validate_schema(parsed)

    if not is_valid:
        log_error_response(raw, "synthesis_schema_failure")
        logger.error(f"Schema validation failed with {len(warnings)} issues")
        return None

    if warnings:
        logger.info(f"Schema validation passed with {len(warnings)} warnings")

    return parsed
