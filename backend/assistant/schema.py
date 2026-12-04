"""A small JSON Schema validator for the subset the assistant's tools use.

The schema is enforced here, so arguments the model produces are checked by the server whatever the model server
did. The model is sent a relaxed copy (relax()): the same structure, types, enums and required fields, without the
bounded constraints (lengths, patterns, item counts, uniqueness). In CP1 those made constrained decoding about three
times slower on the local server (final answers at 14-18 instead of ~47 tokens/s); the server still enforces them.

Supported: type (a name or a list including "null"), enum, const, pattern, minLength, maxLength, format "date",
minimum, maximum, minItems, maxItems, uniqueItems, items, properties, required, additionalProperties: false.

Errors name the field path and the rule, never echo long values back.
"""

from __future__ import annotations

import re
from datetime import date

_TYPES = {
    "object": lambda v: isinstance(v, dict),
    "array": lambda v: isinstance(v, list),
    "string": lambda v: isinstance(v, str),
    "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
    "number": lambda v: isinstance(v, int | float) and not isinstance(v, bool),
    "boolean": lambda v: isinstance(v, bool),
    "null": lambda v: v is None,
}


_EXPENSIVE = ("maxLength", "minLength", "pattern", "maxItems", "minItems", "uniqueItems", "format")


def relax(schema):
    """The model-facing copy of a schema: everything except the constraints that are slow to decode."""
    if isinstance(schema, dict):
        return {k: relax(v) for k, v in schema.items() if k not in _EXPENSIVE}
    if isinstance(schema, list):
        return [relax(v) for v in schema]
    return schema


def _short(value) -> str:
    text = repr(value)
    return text if len(text) <= 40 else text[:37] + "..."


def validate(schema: dict, value, path: str = "$") -> list[str]:
    types = schema.get("type")
    if types is not None:
        names = types if isinstance(types, list) else [types]
        if not any(_TYPES[n](value) for n in names):
            return [f"{path}: must be {' or '.join(names)}"]
        if value is None:
            return []
    errors: list[str] = []
    if "const" in schema and value != schema["const"]:
        errors.append(f"{path}: must be {_short(schema['const'])}")
    if "enum" in schema and value not in schema["enum"]:
        options = schema["enum"]
        shown = ", ".join(str(o) for o in options[:12]) + (", ..." if len(options) > 12 else "")
        errors.append(f"{path}: must be one of: {shown}")
    if isinstance(value, str):
        if len(value) < schema.get("minLength", 0):
            errors.append(f"{path}: at least {schema['minLength']} characters")
        if "maxLength" in schema and len(value) > schema["maxLength"]:
            errors.append(f"{path}: at most {schema['maxLength']} characters")
        if "pattern" in schema and not re.search(schema["pattern"], value):
            errors.append(f"{path}: invalid format")
        if schema.get("format") == "date":
            try:
                if len(value) != 10:
                    raise ValueError
                date.fromisoformat(value)
            except ValueError:
                errors.append(f"{path}: must be a date like 2026-12-31")
    if isinstance(value, int | float) and not isinstance(value, bool):
        if "minimum" in schema and value < schema["minimum"]:
            errors.append(f"{path}: at least {schema['minimum']}")
        if "maximum" in schema and value > schema["maximum"]:
            errors.append(f"{path}: at most {schema['maximum']}")
    if isinstance(value, list):
        if len(value) < schema.get("minItems", 0):
            errors.append(f"{path}: at least {schema['minItems']} items")
        if "maxItems" in schema and len(value) > schema["maxItems"]:
            errors.append(f"{path}: at most {schema['maxItems']} items")
        if schema.get("uniqueItems") and len({repr(v) for v in value}) != len(value):
            errors.append(f"{path}: items must be unique")
        if "items" in schema:
            for i, item in enumerate(value[:100]):
                errors += validate(schema["items"], item, f"{path}[{i}]")
    if isinstance(value, dict):
        props = schema.get("properties", {})
        for name in schema.get("required", []):
            if name not in value:
                errors.append(f"{path}.{name}: required")
        for name, item in value.items():
            if name in props:
                errors += validate(props[name], item, f"{path}.{name}")
            elif schema.get("additionalProperties") is False:
                errors.append(f"{path}.{name[:40]}: not allowed")
    return errors[:20]
