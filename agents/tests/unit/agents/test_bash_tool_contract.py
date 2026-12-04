from __future__ import annotations

from pantaray_agents.agents.action_agent.tools import (
    BASH_TOOL,
    GLOB_TOOL,
    GREP_TOOL,
    LIST_TOOL,
    SUPERVISOR_SINGLE_REACT_TOOL_IDS,
    TOOL_REGISTRY,
)


def _tool_field_description(tool_id: str, field_name: str) -> str:
    properties = TOOL_REGISTRY[tool_id].build_validation_input_schema()["properties"]
    assert isinstance(properties, dict)
    field = properties[field_name]
    assert isinstance(field, dict)
    return str(field["description"])


def _field_description(field_name: str) -> str:
    return _tool_field_description(BASH_TOOL.tool_id, field_name)


def _field_names(tool_id: str) -> list[str]:
    properties = TOOL_REGISTRY[tool_id].build_validation_input_schema()["properties"]
    assert isinstance(properties, dict)
    return sorted(properties)


def test_discovery_tool_contracts_explain_read_scope_path_semantics() -> None:
    assert _field_names("list") == ["limit", "max_depth", "path"]
    assert _field_names("glob") == ["base_path", "limit", "pattern"]
    assert _field_names("grep") == [
        "base_path",
        "include_glob",
        "max_matches",
        "pattern",
    ]


def test_discovery_tools_are_local_parent_tools() -> None:
    for tool in (LIST_TOOL, GLOB_TOOL, GREP_TOOL):
        assert TOOL_REGISTRY[tool.tool_id] is tool
        assert tool.tool_id in SUPERVISOR_SINGLE_REACT_TOOL_IDS


def test_command_tools_ask_for_outside_write_folders_with_a_user_facing_reason() -> (
    None
):
    justification = _field_description("justification")
    assert _tool_field_description("run_python", "justification") == justification


def test_only_the_action_bash_can_ask_to_run_outside_the_sandbox() -> None:
    assert "run_outside_sandbox" in _field_names("bash")
    assert "run_outside_sandbox" not in _field_names("run_python")
