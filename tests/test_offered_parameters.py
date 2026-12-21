"""Which parameters `consult_agy` offers, and what happens to a call that passes one it does not.

The tool lists `query`, plus the optional parameters that are enabled (`_DEFAULT_PARAMS`, or
`$ANTIGRAVITY_CLI_MCP_SLIM_PARAMETERS`). A parameter it does not list is refused by name,
never dropped: a call that ran without a value it passed would look like one that used it.
"""

import pytest
from conftest import list_tools_over_stdio, start_over_stdio_without_input

from antigravity_cli_mcp_slim import server

ENV = "ANTIGRAVITY_CLI_MCP_SLIM_PARAMETERS"


@pytest.fixture(autouse=True)
def default_server(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)


@pytest.fixture
def agy_runs(monkeypatch):
    """Replace _run_agy with a stub; the list it returns holds every argv it was handed."""
    seen = []

    async def fake_run(**kwargs):
        seen.append(kwargs["argv"])
        return {"ok": True, "returncode": 0, "stdout": "", "stderr": "", "argv": []}

    monkeypatch.setattr(server, "_run_agy", fake_run)
    return seen


async def _properties():
    listed = await server.on_list_tools(None, None)
    return list(listed.tools[0].input_schema["properties"])


async def test_by_default_the_tool_offers_what_a_caller_decides_per_call():
    listed = await server.on_list_tools(None, None)
    schema = listed.tools[0].input_schema
    assert list(schema["properties"]) == [
        *("query", "directory", "add_dir", "conversation", "timeout_seconds"),
    ]
    assert schema["required"] == ["query"]


@pytest.mark.parametrize(
    ("param", "value"),
    [
        ("dangerously_skip_permissions", True),
        ("sandbox", True),
        ("continue", True),
        ("extra_args", ["--settings", "{}"]),
        ("env", {"HOME": "/elsewhere"}),
    ],
)
async def test_by_default_a_parameter_that_changes_what_agy_may_do_is_refused(
    agy_runs, param, value
):
    result = await server.consult_agy({"query": "q", param: value})
    assert result.is_error is True
    assert result.content[0].text == (
        f"[ERROR] input validation: `{param}` is not offered by this server (${ENV} can enable it)"
    )
    assert agy_runs == []


async def test_print_timeout_is_refused_with_what_to_pass_instead(agy_runs):
    result = await server.consult_agy({"query": "q", "print_timeout": "5m0s"})
    assert result.content[0].text == (
        "[ERROR] input validation: `print_timeout` is no longer taken: pass `timeout_seconds`; "
        "the server sets agy's own time limit a little under it"
    )
    assert agy_runs == []


async def test_directory_names_the_directory_agy_runs_in_without_it(monkeypatch, tmp_path):
    # "The server's working directory" would tell the caller nothing.
    monkeypatch.chdir(tmp_path)
    listed = await server.on_list_tools(None, None)
    description = listed.tools[0].input_schema["properties"]["directory"]["description"]
    assert description.endswith(f"Defaults to {tmp_path}.")


async def test_an_empty_variable_means_the_default(monkeypatch):
    default = await _properties()
    monkeypatch.setenv(ENV, " ")
    assert await _properties() == default


async def test_the_variable_replaces_the_default_set(monkeypatch, agy_runs):
    monkeypatch.setenv(ENV, " add_dir , dangerously_skip_permissions ")
    assert await _properties() == ["query", "add_dir", "dangerously_skip_permissions"]

    refused = await server.consult_agy({"query": "q", "directory": "/repo"})
    assert "`directory` is not offered by this server" in refused.content[0].text
    ran = await server.consult_agy({"query": "q", "dangerously_skip_permissions": True})
    assert ran.is_error is False
    assert "--dangerously-skip-permissions" in agy_runs[0]


async def test_naming_query_offers_only_query(monkeypatch):
    monkeypatch.setenv(ENV, "query")
    assert await _properties() == ["query"]


def test_an_unknown_name_is_an_error_not_a_hidden_parameter(monkeypatch):
    monkeypatch.setenv(ENV, "directory,print_timeout")
    with pytest.raises(ValueError, match=r"ANTIGRAVITY_CLI_MCP_SLIM_PARAMETERS .* print_timeout"):
        server._enabled_params()


def test_over_stdio_an_unknown_name_stops_the_server_at_startup():
    done = start_over_stdio_without_input({ENV: "sandbx"})
    assert done.returncode != 0
    assert ENV in done.stderr


def test_over_stdio_the_variable_shapes_what_the_client_sees():
    tools = list_tools_over_stdio({ENV: "add_dir,conversation"}, args=["--model", "m"])
    assert [list(t["inputSchema"]["properties"]) for t in tools] == [
        ["query", "add_dir", "conversation"]
    ]


def test_main_help_and_version_do_not_start_the_server(monkeypatch, capsys):
    # A person typing the command by hand gets text back instead of a stdio server that
    # waits on the terminal; anything else on the command line is passed through to agy.
    monkeypatch.setattr(server.sys, "argv", ["antigravity-cli-mcp-slim", "--help"])
    server.main()
    assert capsys.readouterr().out.startswith("usage: antigravity-cli-mcp-slim")
    monkeypatch.setattr(server.sys, "argv", ["antigravity-cli-mcp-slim", "--version"])
    server.main()
    assert capsys.readouterr().out.startswith("antigravity-cli-mcp-slim ")
