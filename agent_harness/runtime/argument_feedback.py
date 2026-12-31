"""Bounded correction messages derived from public JSON Schema, never validator prose."""
from itertools import chain, islice
import re

from jsonschema import Draft202012Validator

from ..errors import HarnessError


_TYPES = {"object", "array", "string", "number", "integer", "boolean", "null"}
_UNITS = {"Items": "items", "Length": "characters", "Properties": "fields"}
_RULES = {
    "additionalProperties": "Remove undeclared fields from {}.",
    "unevaluatedProperties": "Remove undeclared fields from {}.",
    "uniqueItems": "Use unique items in {}.",
    "enum": "Check the public tool schema for the allowed choices for {}.",
    "const": "Use the declared constant for {}.",
    "pattern": "Match the declared string pattern for {}.",
    "propertyNames": "Check the allowed field names in {}.",
}


def _schema(node, root):
    """Follow bounded local JSON pointers only. Unknown structures reveal no further names."""
    for _ in range(8):
        if not isinstance(node, dict):
            return {}
        ref = node.get("$ref")
        if not isinstance(ref, str) or not ref.startswith("#/"):
            return node
        node = root
        for part in ref[2:].split("/"):
            node = node.get(part.replace("~1", "/").replace("~0", "~")) if isinstance(node, dict) else None
    return {}


def _field(node, key):
    return (isinstance(key, str) and re.fullmatch(r"[\w-]{1,48}", key)
            and key in node.get("properties", {}))


def _location(error, public):
    """Only declared properties and real array positions can extend a public path."""
    node, path = _schema(public, public), ""
    steps, positions = iter(list(error.schema_path)[:-1]), iter(error.path)
    for step in steps:
        if step == "properties":
            key = next(steps, None)
            if not _field(node, key) or next(positions, None) != key:
                return path, None
            part, child = ("." if path else "") + key, node["properties"][key]
        elif step in ("items", "prefixItems"):
            pos = next(positions, None)
            if type(pos) is not int or step not in node:
                return path, None
            child = node[step]
            if step == "prefixItems":
                if next(steps, None) != pos or pos >= len(child):
                    return path, None
                child = child[pos]
            part = f"[{pos}]"
        elif step == "allOf":
            index = next(steps, None)
            choices = node.get(step, [])
            if type(index) is not int or index >= len(choices):
                return path, None
            part, child = "", choices[index]
        elif step in ("then", "else"):
            part, child = "", node.get(step)
        else:
            # A mapping key, pattern, propertyNames or private branch is not a public field.
            return path, None
        if len(path) + len(part) > 76:
            return path, None
        path += part
        node = _schema(child, public)
    return path, node


def _shape(node, public, depth=0):
    kind = node.get("type")
    if isinstance(kind, list):
        return " or ".join(dict.fromkeys(k for k in kind if k in _TYPES)) or "value"
    if depth < 2:
        if kind == "array" and "items" in node:
            return "array of " + _shape(_schema(node["items"], public), public, depth + 1)
        if kind == "object" or "properties" in node:
            names = [k for k in islice(node.get("required", []), 4) if _field(node, k)]
            detail = ", ".join(names)
            return "object with " + detail if 0 < len(detail) <= 64 else "object"
        for mode in ("anyOf", "oneOf"):
            if mode in node:
                return " or ".join(dict.fromkeys(_shape(_schema(sub, public), public, depth + 1)
                                                for sub in node[mode][:3]))
    return kind if kind in _TYPES else "value matching the schema"


def _missing(required, instance, node, path, public):
    for key in required:
        if key not in instance and _field(node, key):
            field = f"{path}.{key}" if path else key
            if len(field) <= 76:
                shape = _shape(_schema(node["properties"][key], public), public)
                yield field, f"Missing {field} ({shape})."


def _hints(error, public):
    path, node = _location(error, public)
    location = path or "arguments"
    rule, bound = error.validator, error.validator_value
    label = location
    if node is None:
        kind = "list" if rule in ("minItems", "maxItems", "uniqueItems") else "value"
        label = f"a {kind} under {location}"
        node = {}
    if rule == "required":
        missing = list(islice(_missing(bound, error.instance, node, path, public), 5))
        if missing:
            yield from missing
        else:
            yield location, f"Supply the required fields in {label}."
    elif rule in ("type", "anyOf", "oneOf"):
        shape = _shape(node or ({"type": bound} if rule == "type" else {}), public)
        yield location, f"Expected {shape} for {label}."
    elif rule in _RULES:
        yield location, _RULES[rule].format(label)
    elif rule in ("minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"):
        op = {"minimum": "at least", "maximum": "at most", "exclusiveMinimum": "greater than",
              "exclusiveMaximum": "less than", "multipleOf": "a multiple of"}[rule]
        yield location, f"Use a value that is {op} {bound} for {label}."
    elif rule and rule[:3] in ("min", "max") and rule[3:] in _UNITS:
        limit = "at least" if rule.startswith("min") else "at most"
        count = f" Received {len(error.instance)}." if rule.endswith("Items") else ""
        yield location, f"Use {limit} {bound} {_UNITS[rule[3:]]} for {label}.{count}"
    else:
        yield location, f"Check the declared structure of {label}."


def validate_arguments(entry, args):
    """Deny on any violation. Limit only the feedback, including for wide invalid payloads."""
    public = entry.get("model_schema", entry["schema"])
    errors = Draft202012Validator(entry["schema"]).iter_errors(args)
    violations = list(islice(errors, 32))
    if not violations:
        return
    # Repeated nested errors can fill the inspection budget before root requirements appear.
    required = entry["schema"].get("required", ()) if isinstance(entry["schema"], dict) else ()
    first = _missing(required, args, _schema(public, public), "", public) if isinstance(args, dict) else ()
    groups = ((e.validator, _hints(e, public)) for e in sorted(violations, key=lambda e: e.validator != "required"))
    hints, fields, seen = [], [], set()
    for rule, group in chain([("required", first)], groups):
        for field, hint in islice(group, 5):
            key = (field, rule)
            if key in seen or hint in hints or len(" ".join([*hints, hint])) > 320:
                continue
            seen.add(key)
            hints.append(hint)
            if field not in fields:
                fields.append(field)
            if len(hints) == 5:
                break
        if len(hints) == 5:
            break
    message = " ".join(hints) or "Check the arguments against the declared tool schema."
    raise HarnessError("invalid_tool_arguments", message, "tool", fields=fields)
