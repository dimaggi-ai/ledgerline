"""Dependency-free JSON Schema (Draft 2020-12 subset) validation for billing reports.

Ledgerline's runtime depends only on NumPy, so this validator implements the keywords the
billing schemas use: type, const, enum, required, properties, additionalProperties, items,
minimum, maximum, minLength, $ref (local #/$defs only). Tests cross-check it against the
``jsonschema`` package when that package is installed.
"""

from __future__ import annotations

import json
import pathlib
from typing import Any

SCHEMA_DIR = pathlib.Path(__file__).resolve().parent.parent / "schemas"
REPORT_SCHEMA = SCHEMA_DIR / "billing_decision_report.schema.json"

_TYPES = {
    "object": dict,
    "array": list,
    "string": str,
    "boolean": bool,
    "null": type(None),
}


class SchemaValidationError(ValueError):
    pass


def _is_type(value: Any, name: str) -> bool:
    if name == "number":
        return isinstance(value, (int, float)) and not isinstance(value, bool)
    if name == "integer":
        return isinstance(value, int) and not isinstance(value, bool)
    return isinstance(value, _TYPES[name])


SUPPORTED_KEYWORDS = frozenset({
    "type", "const", "enum", "required", "properties", "additionalProperties", "items", "minimum", "maximum",
    "minLength", "$ref", "$defs", "$schema", "$id", "title", "description",
})


def _validate(value: Any, schema: dict[str, Any], root: dict[str, Any], path: str, errors: list[str]) -> None:
    unsupported = set(schema) - SUPPORTED_KEYWORDS
    if unsupported:
        raise SchemaValidationError(f"{path}: schema uses unsupported keywords {sorted(unsupported)}")
    if "$ref" in schema:
        ref = schema["$ref"]
        if not ref.startswith("#/$defs/"):
            raise SchemaValidationError(f"Unsupported $ref {ref}")
        siblings = {k: v for k, v in schema.items() if k != "$ref"}
        _validate(value, root["$defs"][ref.split("/")[-1]], root, path, errors)
        if not siblings:
            return
        schema = siblings
    if "type" in schema:
        types = schema["type"] if isinstance(schema["type"], list) else [schema["type"]]
        if not any(_is_type(value, t) for t in types):
            errors.append(f"{path}: expected {types}, got {type(value).__name__}")
            return
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: expected const {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        errors.append(f"{path}: {value!r} not in {schema['enum']}")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if value != value or value in (float("inf"), float("-inf")):
            errors.append(f"{path}: non-finite number")
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: {value} < minimum {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: {value} > maximum {schema['maximum']}")
    if isinstance(value, str) and "minLength" in schema and len(value) < schema["minLength"]:
        errors.append(f"{path}: shorter than {schema['minLength']}")
    if isinstance(value, dict):
        for key in schema.get("required", []):
            if key not in value:
                errors.append(f"{path}: missing required {key!r}")
        props = schema.get("properties", {})
        extra = schema.get("additionalProperties", True)
        for key, sub in value.items():
            if key in props:
                _validate(sub, props[key], root, f"{path}.{key}", errors)
            elif extra is False:
                errors.append(f"{path}: unexpected property {key!r}")
            elif isinstance(extra, dict):
                _validate(sub, extra, root, f"{path}.{key}", errors)
    if isinstance(value, list) and "items" in schema:
        for i, item in enumerate(value):
            _validate(item, schema["items"], root, f"{path}[{i}]", errors)


def load_report_schema() -> dict[str, Any]:
    return json.loads(REPORT_SCHEMA.read_text())


def validate(instance: Any, schema: dict[str, Any] | None = None) -> None:
    """Raise SchemaValidationError listing every violation, or return None."""
    schema = schema or load_report_schema()
    errors: list[str] = []
    _validate(instance, schema, schema, "$", errors)
    if errors:
        raise SchemaValidationError("; ".join(errors[:20]))
