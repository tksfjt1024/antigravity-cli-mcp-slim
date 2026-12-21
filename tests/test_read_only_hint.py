"""The opt-in `readOnlyHint` declaration on the listed tool.

Claude Code runs adjacent MCP tool calls concurrently only when each tool declares
`readOnlyHint: true`. The declaration is stronger than what `consult_agy` does, so the
server makes it only when `$ANTIGRAVITY_CLI_MCP_SLIM_READ_ONLY_HINT` asks for it, and
otherwise lists exactly the tool it always has.
"""

import pytest
from conftest import list_tools_over_stdio, start_over_stdio_without_input

from antigravity_cli_mcp_slim import server

ENV = "ANTIGRAVITY_CLI_MCP_SLIM_READ_ONLY_HINT"


def _wire(tool):
    return tool.model_dump(by_alias=True, exclude_none=True)


async def test_unset_lists_the_tool_without_annotations(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    listed = await server.on_list_tools(None, None)
    assert [tool.name for tool in listed.tools] == ["consult_agy"]
    assert "annotations" not in _wire(listed.tools[0])


@pytest.mark.parametrize("value", ["1", "true", "TRUE"])
async def test_enabled_declares_read_only_on_consult_agy(monkeypatch, value):
    monkeypatch.setenv(ENV, value)
    listed = await server.on_list_tools(None, None)
    assert [tool.name for tool in listed.tools] == ["consult_agy"]
    # Only readOnlyHint is declared: destructiveHint and idempotentHint mean nothing next to
    # it, and openWorldHint is about something else.
    assert _wire(listed.tools[0])["annotations"] == {"readOnlyHint": True}


@pytest.mark.parametrize("value", ["", "0", "false"])
async def test_disabled_values_list_the_tool_without_annotations(monkeypatch, value):
    monkeypatch.setenv(ENV, value)
    listed = await server.on_list_tools(None, None)
    assert listed.tools[0].annotations is None


async def test_enabled_changes_nothing_but_the_annotation(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    before = (await server.on_list_tools(None, None)).tools[0]
    monkeypatch.setenv(ENV, "1")
    listed = await server.on_list_tools(None, None)
    assert {k: v for k, v in _wire(listed.tools[0]).items() if k != "annotations"} == _wire(before)


@pytest.mark.parametrize("value", ["yes", "2", "on", "tru"])
def test_an_unrecognised_value_is_an_error_not_off(monkeypatch, value):
    monkeypatch.setenv(ENV, value)
    with pytest.raises(ValueError, match=ENV):
        server._read_only_hint_enabled()


def test_over_stdio_the_hint_reaches_the_client_only_when_asked_for():
    asked = list_tools_over_stdio({ENV: "1"})
    assert {t["name"]: t["annotations"] for t in asked} == {"consult_agy": {"readOnlyHint": True}}
    default = list_tools_over_stdio()
    assert [t["name"] for t in default] == ["consult_agy"]
    assert all("annotations" not in t for t in default)


def test_over_stdio_an_unrecognised_value_stops_the_server_at_startup():
    # The documented failure is that the process exits, not that tools/list fails later.
    done = start_over_stdio_without_input({ENV: "yes"})
    assert done.returncode != 0
    assert ENV in done.stderr
