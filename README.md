# antigravity-cli-mcp-slim

A thin, auditable [MCP](https://modelcontextprotocol.io) server wrapping the [Antigravity CLI](https://github.com/google-antigravity/antigravity-cli) (`agy`).

[![PyPI version](https://img.shields.io/pypi/v/antigravity-cli-mcp-slim.svg)](https://pypi.org/project/antigravity-cli-mcp-slim/)
[![Python versions](https://img.shields.io/pypi/pyversions/antigravity-cli-mcp-slim.svg)](https://pypi.org/project/antigravity-cli-mcp-slim/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![CI](https://github.com/tksfjt1024/antigravity-cli-mcp-slim/actions/workflows/ci.yml/badge.svg)](https://github.com/tksfjt1024/antigravity-cli-mcp-slim/actions/workflows/ci.yml)

## Why

When you add an MCP server to your AI coding tool, every prompt and code snippet
you send flows through that wrapper. Most CLI-wrapping MCP servers are small,
individually maintained packages — and recent supply-chain incidents
(`xz-utils`, `postmark-mcp`, the npm `chalk`/`debug` compromise) show that
"small and useful" is not the same as "safe to trust blindly."

This project takes the opposite stance: instead of asking you to trust it, it
tries to be **easy to audit**.

- **Single file** — the whole server is `src/antigravity_cli_mcp_slim/server.py`,
  readable end-to-end in one sitting
- **One third-party dependency** (`mcp`) — minimal supply-chain surface
- **A small tool surface** — the tool definition goes to the client's model with
  every request, so it is written for that model, and by default offers only what
  it decides call by call. What `agy` may do (skipping its permission prompts, its
  environment, raw flags) is set by whoever starts the server, and can be offered per
  call with [`ANTIGRAVITY_CLI_MCP_SLIM_PARAMETERS`](#choosing-the-parameters-the-tool-offers)
- **Parameters named after flags** — each parameter that sets an `agy` flag is
  named after it, so the logged argv reads straight from the call
- **Forward-compatible** — any new or uncommon `agy` flag is reachable from the
  server's command line, or per call via `extra_args` when it is offered, without
  touching this server
- **Configurable binary path** — `$AGY_CMD` lets you swap or wrap the `agy` binary
- **Transparent** — every invocation logs the exact argv to stderr

Read `server.py` before you install. That is the point.

## Prerequisites

- The `agy` CLI, **version 1.1.8 or newer**, installed and on `$PATH` (or pointed
  to via `$AGY_CMD`). See the
  [official Antigravity CLI repository](https://github.com/google-antigravity/antigravity-cli)
  and [install docs](https://antigravity.google/docs/cli-overview).
  This server always passes `--output-format json`, and 1.1.8 is the first release
  to document and support that flag.
- `agy` already **authenticated** — this wrapper does not manage login; it
  surfaces `agy`'s own error output if the CLI is not ready.

## Installation

```bash
# Run directly without installing
uvx antigravity-cli-mcp-slim

# Install from PyPI
pip install antigravity-cli-mcp-slim

# Run from GitHub HEAD
uvx --from git+https://github.com/tksfjt1024/antigravity-cli-mcp-slim antigravity-cli-mcp-slim
```

## Usage as an MCP server

### Claude Code

```bash
claude mcp add antigravity-cli uvx antigravity-cli-mcp-slim
```

Or manually in `~/.claude.json`:

```json
{
  "mcpServers": {
    "antigravity-cli": {
      "type": "stdio",
      "command": "uvx",
      "args": ["antigravity-cli-mcp-slim"]
    }
  }
}
```

If `agy` is not on the launching process's `$PATH`, point `$AGY_CMD` at it:

```json
{
  "mcpServers": {
    "antigravity-cli": {
      "type": "stdio",
      "command": "uvx",
      "args": ["antigravity-cli-mcp-slim"],
      "env": { "AGY_CMD": "/absolute/path/to/agy" }
    }
  }
}
```

### Other MCP clients

Any MCP-compatible client can launch the server via stdio:

```bash
uvx antigravity-cli-mcp-slim
```

## Server-level flags

Everything on the server's own command line is appended to every `agy`
invocation, after the per-call flags. One MCP-client entry can therefore pin a
model, a reasoning effort or session-only settings for all of its calls:

```json
{
  "mcpServers": {
    "antigravity-cli": {
      "type": "stdio",
      "command": "uvx",
      "args": [
        "antigravity-cli-mcp-slim",
        "--effort", "high",
        "--settings", "{\"permissions\": {\"deny\": [\"command(*)\"]}}"
      ]
    }
  }
}
```

A call to that server runs
`agy --print <query> --output-format json --print-timeout <…> [per-call flags] --effort high --settings '{…}'`.
`agy` keeps the last value of a flag given twice (observed on `agy` 1.6.1), so a
server-level flag wins over the same flag set per call, and over the
`--print-timeout` the server derives from `timeout_seconds` (see
[Timeout configuration](#timeout-configuration)). The one way around them is
`extra_args`, when you offer it: an `extra_args` that ends with a flag expecting a
value takes the first server-level token as that value. Do not put
`--output-format` there: the server reads `agy`'s JSON output.

`directory` defaults to the server's own working directory, so a server whose
calls should all run in one directory can be started there and not offer
`directory` (below).

## Choosing the parameters the tool offers

MCP clients send the tool definition to their model with every request, and a
model uses the parameters it is offered. By default `consult_agy` offers what a
calling model decides call by call: `query`, `directory`, `add_dir`,
`conversation` and `timeout_seconds`.

The rest (`dangerously_skip_permissions`, `sandbox`, `continue`, `extra_args`,
`env`) decide what `agy` may do and how it runs, or race other calls (`continue`).
Put them on the server's command line instead (see
[Server-level flags](#server-level-flags)), or set
`ANTIGRAVITY_CLI_MCP_SLIM_PARAMETERS` to the comma-separated list of optional
parameters the tool should offer. The list replaces the default set, so it can both
narrow and widen it; `query` is always offered. A server whose calls all run in the
directory it was started in:

```json
{
  "mcpServers": {
    "antigravity-cli": {
      "type": "stdio",
      "command": "uvx",
      "args": ["antigravity-cli-mcp-slim"],
      "env": { "ANTIGRAVITY_CLI_MCP_SLIM_PARAMETERS": "add_dir,conversation,timeout_seconds" }
    }
  }
}
```

A call that passes a parameter the tool does not offer is refused, not run without
it: ``[ERROR] input validation: `dangerously_skip_permissions` is not offered by this
server ($ANTIGRAVITY_CLI_MCP_SLIM_PARAMETERS can enable it)``. A name in the variable
that the tool does not take makes the server exit at startup. An unset or empty
variable means the default set; to offer only `query`, set it to `query`. The server
logs what the tool offers to stderr at startup.

## Tool: `consult_agy`

Runs a single `agy` invocation in non-interactive print mode (`agy --print`).
`agy` is an agentic assistant: it autonomously reads files in `directory`
(and any `add_dir`) to fulfill the request, then prints the response. Depending on its
own permission settings, it can also edit files and run commands.

The tool returns `agy`'s response text followed by one metadata line:

```
[agy] status=SUCCESS conversation_id=00000000-0000-4000-8000-000000000001 total_tokens=18035
```

`status` is whatever `agy` reported for the run and is always present; the other fields
appear only when the run produced them. The values shown here are examples, not the full
set `agy` can return. A run `agy` itself calls failed also carries its reason in `error`,
and the tool result is flagged `isError` instead of coming back as a successful call:

```
[agy] status=ERROR error=timeout waiting for response conversation_id=00000000-0000-4000-8000-000000000002
```

Starting in `agy` 1.4.11, a turn that stops early (a `print_timeout` hit, an error, or
an interruption) records the cause in `finished_reason`. The tool result for such a
turn is flagged `isError`, even when `agy` reports `status=SUCCESS` or returns a
partial answer, and `finished_reason` on the metadata line is what tells a timeout
apart from other failures. How the output starts depends on `agy`'s exit code:

- When `agy` exits 0, the output starts with
  `[ERROR] agy did not finish the turn (finished_reason=…)`, followed by the metadata
  line and, if present, the partial answer under `partial response:`. On `agy` 1.4.12,
  a `print_timeout` hit and a mid-turn error both exited 0.
- When `agy` exits non-zero, the output starts with an `[ERROR] agy failed` line and a
  `returncode=…` line, followed by the metadata line, `agy`'s stderr and its raw
  stdout. A partial answer, if any, stays in the `response` field of the stdout JSON.
  Starting in `agy` 1.5.0, a `print_timeout` hit exits 3.

On a `print_timeout` hit, `agy`'s stderr can hold a line of its own that also starts
with `[agy]` (`[agy] print timeout after …`); the metadata line is the one before
`stderr:`.

Either way the metadata line carries `finished_reason`. A `print_timeout` hit on 1.4.12
(first line) and on 1.5.0 (second line):

```
[agy] status=SUCCESS finished_reason=print_timeout conversation_id=00000000-0000-4000-8000-000000000003
[agy] status=ERROR error=print timeout after 3s with the turn still in progress; the response is partial finished_reason=print_timeout conversation_id=00000000-0000-4000-8000-000000000004 total_tokens=0
```

Pass the `conversation_id` from the metadata line back as `conversation` to resume the
same run.
Prefer it over `continue`, which races with any other invocation for whichever
conversation happens to be the most recent one.

| Parameter                       | Type     | Default | What it does                                                                                      |
| ------------------------------- | -------- | ------- | ------------------------------------------------------------------------------------------------- |
| `query` (required)              | string   | offered | Prompt sent verbatim to `agy --print`                                                             |
| `directory`                     | string   | offered | Working directory (`agy` cwd); defaults to the server's own                                       |
| `add_dir`                       | string[] | offered | Extra workspace directories; each maps to one `--add-dir` (repeatable, not comma-joined)          |
| `conversation`                  | string   | offered | Pass `--conversation <ID>` (resume a specific conversation). Mutually exclusive with `continue`   |
| `timeout_seconds`               | int      | offered | Hard wall-clock timeout for the subprocess, 30 to 3600 (default 660); also sets `--print-timeout` |
| `dangerously_skip_permissions`  | bool     | off     | Pass `--dangerously-skip-permissions` (auto-approve all tool requests). See warning below         |
| `sandbox`                       | bool     | off     | Pass `--sandbox` (terminal restrictions enabled)                                                  |
| `continue`                      | bool     | off     | Pass `--continue` (resume the most recent conversation). Mutually exclusive with `conversation`   |
| `extra_args`                    | string[] | off     | Raw CLI flags appended verbatim, before the server-level flags                                    |
| `env`                           | object   | off     | Extra environment variables for the `agy` subprocess                                              |

"Default" says whether the tool offers the parameter when
`ANTIGRAVITY_CLI_MCP_SLIM_PARAMETERS` is unset (see
[Choosing the parameters the tool offers](#choosing-the-parameters-the-tool-offers)).
The descriptions the client's model reads are written in its terms ("Directory agy
works in"), not in terms of the flags; this table is the mapping. Unknown parameters
are refused rather than ignored. `print_timeout`, which earlier releases took, is
refused with a message pointing at `timeout_seconds`.

### Security note: `dangerously_skip_permissions`

`dangerously_skip_permissions: true` passes `--dangerously-skip-permissions`,
which auto-approves **all** of `agy`'s tool permission requests — including
running shell commands and editing files — with no prompt. It is not offered unless
`ANTIGRAVITY_CLI_MCP_SLIM_PARAMETERS` names it: a model that is offered a way past
its permission prompts uses it. The parameter keeps the `dangerously_` prefix on
purpose: offer it only in a trusted, isolated workspace where you fully trust the
prompt. It defaults to `false`.

## Cross-repository analysis example

Analyze multiple repositories from a single invocation by adding directories to
the workspace:

```jsonc
{
  "name": "consult_agy",
  "arguments": {
    "query": "Compare the API surface of the main service with the clients that call it",
    "directory": "/path/to/main-service",
    "add_dir": [
      "/path/to/client-a",
      "/path/to/client-b"
    ]
  }
}
```

This launches `agy --print "..." --output-format json --print-timeout 600s --add-dir /path/to/client-a --add-dir /path/to/client-b`,
giving the agent read access to all three workspaces in one session.

## Conversation continuity

`agy` can resume prior conversations. This wrapper exposes that directly and
stays stateless itself:

- `continue: true` resumes the most recent conversation. Because "most recent"
  is shared state, concurrent calls can race on it, and it may pick up a
  conversation another client started; it is not offered unless you enable it.
- `conversation: "<ID>"` resumes a specific conversation by id.

The two are mutually exclusive; passing both returns an error.

## Timeout configuration

`timeout_seconds` is the one time limit a caller sets (default 660, or
`$ANTIGRAVITY_CLI_MCP_SLIM_TIMEOUT`). The server also passes it to `agy` as
`--print-timeout`, shortened by a quarter of `timeout_seconds` or 60 seconds,
whichever is less (660 becomes `600s`, 120 becomes `90s`). `agy` stopped by its own
limit returns what it has written so far (see the `finished_reason` notes above); `agy`
killed by the wrapper returns nothing. A `--print-timeout` on the server's command
line comes last and overrides the derived one.

On timeout, the wrapper kills the subprocess's whole process group and then
waits up to 20 additional seconds to collect any buffered output and reap the
process, so the effective wall-clock ceiling is `timeout_seconds + 20`.

## Forward-compatibility example

If a future `agy` release adds a new flag (say `--super-mode`), use it
immediately without updating this server, by putting it on the server's command
line (`"args": ["antigravity-cli-mcp-slim", "--super-mode"]`). To let the calling
model choose such flags per call, offer `extra_args` (it can also undo anything else
you configured, so offer it only to a model you would hand your shell):

```jsonc
{
  "name": "consult_agy",
  "arguments": {
    "query": "...",
    "extra_args": ["--super-mode"]
  }
}
```

## Letting the client run calls concurrently (`readOnlyHint`)

Claude Code (2.1.326) runs calls to tools that declare `readOnlyHint: true`
concurrently with each other when they are next to each other in one response. A
call to a tool without the declaration runs on its own, after the calls before it
have finished, so several `consult_agy` calls placed in one response wait for each
other. This server does not make the declaration by default. Set
`ANTIGRAVITY_CLI_MCP_SLIM_READ_ONLY_HINT=1` in the entry's `env` block to have it list
`consult_agy` with `annotations: {"readOnlyHint": true}` (and no other annotation):

```json
{
  "mcpServers": {
    "antigravity-cli": {
      "type": "stdio",
      "command": "uvx",
      "args": ["antigravity-cli-mcp-slim"],
      "env": { "ANTIGRAVITY_CLI_MCP_SLIM_READ_ONLY_HINT": "1" }
    }
  }
}
```

The value is `1` or `true` to turn it on and `0`, `false` or an empty string to leave it
off (case does not matter); any other value makes the server exit at startup. Without
the variable, the tool list is unchanged.

Read this before turning it on:

- **The declaration is stronger than what `consult_agy` does.** The MCP specification
  defines `readOnlyHint: true` as "the tool does not modify its environment". `agy` is
  an agentic assistant: depending on its own permission settings, it can create, edit
  and delete files and run commands in print mode, and `dangerously_skip_permissions`
  (when offered) approves all of them. Claude Code's documentation also describes the hint as "the tool
  changes nothing"; this setting is for the concurrency, not because the tool is
  read-only. Concurrent calls that write to the same directory can interfere with each
  other, and `continue` resumes the most recent conversation, which concurrent calls
  share, so use `conversation` for calls that run together.
- **The client may use the same declaration for more than concurrency.** Claude Code's
  documentation describes what the hint does for retrying a call after a dropped
  connection and for concurrency, and does not say whether the declaration also affects
  its permission decisions; this project has not checked that. The MCP specification
  says clients should never make tool use decisions based on annotations from untrusted
  servers, and other clients may read the hint when they decide whether to ask you
  before a call. Check your client's documentation before enabling it for a server that
  can write.

## Configuration

| Environment variable                         | Default | Purpose                                                         |
| -------------------------------------------- | ------- | --------------------------------------------------------------- |
| `AGY_CMD`                                    | `agy`   | Path to the `agy` CLI binary                                    |
| `ANTIGRAVITY_CLI_MCP_SLIM_TIMEOUT`           | `660`   | Default subprocess timeout in seconds                           |
| `ANTIGRAVITY_CLI_MCP_SLIM_LOG_LEVEL`         | `INFO`  | Logging level for stderr diagnostics                            |
| `ANTIGRAVITY_CLI_MCP_SLIM_READ_ONLY_HINT`    | off     | `1` or `true` lists the tool with `readOnlyHint: true` (above)  |
| `ANTIGRAVITY_CLI_MCP_SLIM_PARAMETERS`        | (see above) | The optional parameters the tool offers, comma-separated ([above](#choosing-the-parameters-the-tool-offers)) |

## Development

```bash
# Install dev dependencies
pip install -e ".[test,dev]"

# Lint
ruff check .

# Test
pytest
```

## License

[MIT](./LICENSE) © tksfjt1024
