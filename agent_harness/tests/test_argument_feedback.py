"""Safe correction hints from the advertised contract, independent of tool names."""
import json

import pytest

from agent_harness.errors import HarnessError
from agent_harness.runtime.compaction import tool_preview
from agent_harness.runtime.feature_delivery import PROPERTIES
from agent_harness.runtime.tools import ToolRegistry


def registry(properties, required=(), *, kind="read"):
    tools = object.__new__(ToolRegistry)
    tools.entries, tools.live_source, tools.team_tools = {}, False, None
    tools.add_runtime_tool("measure", "", properties, list(required), lambda **_: True, kind=kind)
    return tools


def rejected(tools, args):
    with pytest.raises(HarnessError) as caught:
        tools.validate("measure", args)
    error = caught.value.as_dict()
    assert error["code"] == "invalid_tool_arguments" and not error["retryable"]
    assert str(caught.value) == error["message"]
    assert len(error["fields"]) == len(set(error["fields"])) <= 5
    assert len(error["message"]) <= 320 and len(json.dumps(error)) <= 1024
    assert "PRIVATE" not in json.dumps(error)
    return error


def test_three_missing_fields_and_unknown_key_keep_public_contract():
    tools = registry(PROPERTIES, [name for name in PROPERTIES if name != "amendment"])
    error = rejected(tools, {"owner": "PRIVATE", "reason": "PRIVATE", "impact": "shared", "PRIVATE": "value"})
    assert set(error["fields"]) >= {"targets", "scenario", "protected"}
    assert all(token in error["message"] for token in ("targets", "array", "scenario", "object", "protected"))
    assert "undeclared" in error["message"].lower()
    assert "(root)" not in error["message"]
    body = json.dumps({"ok": False, "error": error})
    assert json.loads(tool_preview(body, 0))["error"]["message"] == error["message"]


@pytest.mark.parametrize("width", [1, 300])
@pytest.mark.parametrize("mapping", ["patternProperties", "additionalProperties"])
def test_private_mapping_names_never_become_locations(mapping, width):
    item = {"type": "array", "maxItems": 2}
    entry = {mapping: {"^PRIVATE": item} if mapping == "patternProperties" else item}
    error = rejected(registry({"batches": entry}), {"batches": {f"PRIVATE{i}": [1, 2, 3] for i in range(width)}})
    assert error["fields"] == ["batches"]
    assert "a list under batches" in error["message"] and "at most 2 items" in error["message"]
    assert error["message"].count("at most") == 1


def test_dynamic_type_applies_to_a_child_and_keeps_parent_location():
    tools = registry({"levels": {"type": "object", "additionalProperties": {"type": "integer"}}})
    error = rejected(tools, {"levels": {"PRIVATE": "PRIVATE"}})
    assert error["fields"] == ["levels"]
    assert "integer for a value under levels" in error["message"]


def test_nested_noise_cannot_bury_a_missing_public_requirement():
    tools = registry({"key": {"type": "string"}, "rows": {"items": {"type": "integer"}}}, ["key"])
    error = rejected(tools, {"rows": ["PRIVATE"] * 500})
    assert "Missing key (string)" in error["message"] and "rows[0]" in error["message"]


def test_corrected_proposal_still_requires_team_authority():
    class Restricted:
        def check_operation(self):
            raise HarnessError("team_locked", "Review only.", "team")

    tools = registry({"size": {"type": "integer"}}, ["size"], kind="write")
    tools.team_tools = Restricted()
    rejected(tools, {"size": "PRIVATE"})
    with pytest.raises(HarnessError) as denied:
        tools.validate("measure", {"size": 12})
    assert denied.value.code == "team_locked"


def test_nested_location_type_and_bounds_in_compact_message():
    record = {"type": "object", "required": ["units"], "properties": {
        "units": {"type": "array", "items": {"type": "string"}},
        "tag": {"type": "string", "maxLength": 5}, "mass": {"type": "number"}}}
    tools = registry({"samples": {"type": "array", "items": record}})
    error = rejected(tools, {"samples": [{"tag": "PRIVATE", "mass": "PRIVATE"}]})
    assert all(key in error["message"] for key in ("samples", "0", "units", "array", "tag", "5", "mass", "number"))
    assert "units" in rejected(tools, {"samples": ["PRIVATE"]})["message"]
    assert tools.validate("measure", {"samples": [{"tag": "ok", "units": ["kg"], "mass": 1.5}]})


def test_hidden_names_and_values_are_omitted_even_when_required():
    tools = registry({"public": {"type": "integer"}, "PRIVATE": {"type": "string"}}, ["public", "PRIVATE"])
    tools.entries["measure"]["model_schema"] = {"properties": {"public": {"type": "integer"}}}
    assert "public" in rejected(tools, {"public": "PRIVATE"})["message"]
    error = rejected(registry({"kind": {"enum": ["PRIVATE"]}, "ident": {"pattern": "PRIVATE"}}),
                     {"kind": "PRIVATE-other", "ident": "bad"})
    assert "kind" in error["message"] and "ident" in error["message"]


def test_local_ref_alternatives_and_bounded_wide_contract():
    tools = registry({"reading": {"$ref": "#/$defs/row"}, "mode": {"anyOf": [
        {"type": "integer"}, {"type": "boolean"}]}})
    tools.entries["measure"]["schema"]["$defs"] = {
        "row": {"properties": {"amount": {"type": "number"}}, "required": ["amount"]}}
    msg = rejected(tools, {"reading": {}, "mode": "PRIVATE"})["message"]
    assert all(term in msg for term in ("reading", "amount", "number", "mode", "integer", "boolean"))
    fields = {f"field_{i}": {"type": "string"} for i in range(500)}
    assert "field_0" in rejected(registry(fields, list(fields)), {})["message"]


@pytest.mark.parametrize("schema, value, expected", [
    ({"type": "array", "minItems": 3}, [], "at least 3"),
    ({"type": "string", "minLength": 8}, "x", "at least 8"),
    ({"type": "integer", "maximum": 6}, 732, "at most 6"),
    ({"type": "array", "uniqueItems": True}, ["PRIVATE", "PRIVATE"], "unique"),
    ({"type": "array", "items": {"type": "integer"}}, ["PRIVATE"], "integer"),
])
def test_generic_constraints(schema, value, expected):
    message = rejected(registry({"data": schema}), {"data": value})["message"]
    assert expected in message and "data" in message and "732" not in message


def test_root_type_and_preflight_order():
    tools = registry({"source": {"type": "string"}}, ["source"], kind="write")
    attempted = []
    tools.entries["measure"]["preflight"] = attempted.append
    error = rejected(tools, ["PRIVATE"])
    assert "object" in error["message"] and "source" in error["message"] and not attempted
    tools.live_source = True
    with pytest.raises(HarnessError) as caught:
        tools.development_context = "Workspace is read only."
        tools.validate("measure", {"source": "ok"})
    assert caught.value.code == "path_denied" and not attempted
