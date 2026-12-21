# AGENTS.md — antigravity-cli-mcp-slim

This file gives AI coding agents (Claude Code, Codex, Cursor, and other tools
that speak MCP) the project-specific context required to work on this
repository. Claude Code reads it via `CLAUDE.md`, which is a one-line
`@AGENTS.md` import shim.

## What this project is

A **thin bridge** that exposes the Antigravity CLI (`agy`) to MCP clients
(Claude Code, Codex MCP, Cursor MCP, and other MCP-speaking tools).

- **Input**: one MCP tool, `consult_agy`. Which parameters it offers is chosen by
  whoever starts the server (see "A small tool surface" below).
- **Output**: an argv-list subprocess invocation of the `agy` CLI in
  non-interactive print mode (`agy --print <query> ...`), followed by the
  server's own command line. The binary path is configurable via `$AGY_CMD`.

`agy` is an agentic coding assistant: given a workspace it autonomously reads
files and performs the requested task, printing the response to stdout. History
management, caching, and streaming are **deliberately not provided**. The
killer feature is cross-repository analysis via `directory` (cwd) + `add_dir`.

## Architectural decisions (load-bearing principles)

This project starts from "**don't blindly route your prompts and code through
someone else's wrapper**." Recent supply-chain incidents (`xz-utils` backdoor,
`postmark-mcp` typosquat, npm `chalk`/`debug` compromise) inform every design
choice; **default toward auditability**.

- **Auditable**: the core implementation is a single file
  (`src/antigravity_cli_mcp_slim/server.py`) that anyone can read end-to-end in
  one sitting. If a feature would meaningfully grow this size, prefer
  **dropping or omitting** the feature over splitting the file.
- **Minimum dependencies**: `[project].dependencies` in `pyproject.toml` is
  **`mcp` only**, bounded to `>=2.0.0,<3`. Adding a direct dependency expands
  supply-chain surface; always check whether the standard library can do the job
  first. The upper bound is load-bearing rather than cautious: MCP Python SDK
  2.0.0 dropped the low-level `Server.list_tools()` / `Server.call_tool()`
  decorators this server had been built on, so the unbounded `>=1.0.0` it shipped
  with let a fresh install resolve to 2.x and die at import. Raise it only in the
  same change that migrates to the next major API.
  Moving to 2.0.0 pulled `mcp-types`, `httpx2`, `opentelemetry-api` and
  `truststore` into the transitive set and dropped `httpx-sse`,
  `pydantic-settings` and `python-dotenv` (measured with `uv lock`).
  `jsonschema` stays a required dependency of `mcp` itself, which is why the
  argument checking in `server.py` is hand-written: declaring `jsonschema`
  directly would install nothing new, but it would spend the "direct
  dependencies are `mcp` only" rule on a job the standard library can do.
- **`agy >= 1.1.8`**: the server always passes `--output-format json`. 1.1.8 is the
  release that documents and supports the flag; 1.1.7 accepts it too but does not list
  it in `--help` (measured), and this server does not lean on undocumented behaviour.
  The envelope is not a nicety — it carries the `status` and `error` that separate
  "agy had nothing to report" from "agy could not do its work", and the
  `conversation_id` a caller needs in order to use the `conversation` parameter the
  tool already advertised.
- **A small tool surface, written for the calling model**: an MCP client sends the
  tool definition to its model with every request, and the model uses whatever it
  is offered. So the definition says what a parameter means to the caller ("Directory agy works in"),
  not which flag it becomes, and by default the tool offers only what a caller
  decides call by call (`_DEFAULT_PARAMS`: `directory`, `add_dir`, `conversation`,
  `timeout_seconds`, plus `query`). The parameters that decide what `agy` may do and
  how it runs (`dangerously_skip_permissions`, `sandbox`, `extra_args`, `env`), and
  `continue`, which races other calls for "the most recent conversation", belong to
  whoever starts the server: on its command line, or offered per call through
  `$ANTIGRAVITY_CLI_MCP_SLIM_PARAMETERS` (`_enabled_params`). Keep a new parameter
  out of `_DEFAULT_PARAMS` unless a caller decides it per call, and keep each
  description to what the caller needs; the README holds the flag mapping.
- **Parameters named after flags**: each parameter that sets a flag is named after
  it (`add_dir` → `--add-dir`, `dangerously_skip_permissions` →
  `--dangerously-skip-permissions`, `continue` → `--continue`, `conversation` →
  `--conversation`, `sandbox` → `--sandbox`), so the logged argv reads straight
  from the call. Do **not** rename one to something friendlier: clients and their
  hooks are written against these names. The `dangerously_` prefix is kept
  precisely because the danger should be visible.
- **Server-level flags**: everything on the server's own command line is appended
  to every invocation, after the per-call flags (`SERVER_ARGS`). agy keeps the last
  value of a flag given twice (observed on 1.6.1: `--output-format text ...
  --output-format json` printed JSON), so a server-level flag wins over the same
  flag set per call. This is where an operator pins `--model`, `--effort` or
  session-only `--settings`, and puts what the tool does not offer by default.
  `extra_args`, when offered, is the exception: if it ends with a flag that takes a
  value, that flag captures the first server-level token. codex's server avoids the
  same capture by ending argv with `--json -`; here nothing can follow the
  server-level flags without becoming the value they protect, so the README says
  `extra_args` can undo them.
  `codex-cli-mcp-slim` has the same, placed right after `codex exec`, because codex
  refuses a repeated single-use flag and its server hides the parameter instead.
- **Forward-compatible**: unknown / rare flags go on the server's command line, or
  flow through `extra_args: string[]` verbatim when the operator offers it. The
  server should not need to be re-released every time the upstream `agy` CLI grows
  a new flag.
- **Transparent**: every subprocess invocation logs its full argv to stderr
  (`logger.info("exec %s ...")`).
- **No shell**: always use `asyncio.create_subprocess_exec` with an argv list.
  `shell=True` and string-concatenated commands are forbidden.
- **Configurable binary**: keep `$AGY_CMD` working so users can swap or wrap the
  `agy` binary.

## Build / test / lint

`uv` is the local development driver (with `.venv/`); Docker is not used. CI
(`.github/workflows/ci.yml`) installs the same `optional-dependencies` groups
via `pip`.

```bash
uv sync --extra test --extra dev
.venv/bin/pytest tests/ -v
.venv/bin/ruff check .
.venv/bin/ruff format .
```

**Required before commit**: `pytest`, `ruff check` and `ruff format --check`
all green. A type checker
(`mypy` / `pyright`) is intentionally not configured at this size — if you want
to add one, first verify it does not conflict with the "minimum dependencies"
principle.

## Release flow

Pushing a `v*` tag runs `.github/workflows/publish.yml`, which uploads to PyPI
via Trusted Publishing and then creates the GitHub release. Both are driven by
the tag; neither is done by hand.

- The single source of truth for the version is `pyproject.toml`'s
  `[project].version`. Bump it in the same commit as the change.
- `src/antigravity_cli_mcp_slim/__init__.py` exposes `__version__` via
  `importlib.metadata`, so it follows `pyproject.toml` automatically.
- `CHANGELOG.md` follows Keep a Changelog: add a `## [X.Y.Z]` entry per release,
  plus the matching `[X.Y.Z]: .../compare/vA.B.C...vX.Y.Z` link at the bottom.
- Once the bump and its CHANGELOG entry are on `main`:
  `git tag vX.Y.Z && git push origin vX.Y.Z`. The workflow picks it up.

### `CHANGELOG.md` is the release body, not only documentation

Both jobs run `.github/scripts/changelog-section.sh`, which prints the section headed
exactly `## [X.Y.Z]` — the tag with its leading `v` stripped — and exits non-zero when
that section is missing or empty. `github-release` turns its output into the release
body (plus a `**Full Changelog**` line pointing at the previous tag); `publish` runs it
purely as a gate, before it uploads anything.

One script rather than two transcriptions of the same rule is the point. PyPI refuses a
second upload of a version it already holds, so a gate that merely resembled the builder
could pass while the builder later failed — and that failure is the unrecoverable one:
the version would be live on PyPI with no way to release it short of a version bump.

## Common gotchas

### v2 dropped two jobs the `@server.call_tool()` decorator used to do

In v1 the decorator was not just registration. Outside the handler it ran
`jsonschema.validate` against the advertised `inputSchema`, and it converted any
handler exception into a `CallToolResult(isError=True)`. The low-level `Server`
in v2 does neither: the schema is advertised and never applied, and an escaping
exception becomes a JSON-RPC error, which clients treat as a transport failure
rather than as something to show the model.

Both are re-implemented in `server.py` (`_validate_args`, and the `except
Exception` in `on_call_tool`). Do not thin them out on the grounds that the
schema already says so — the schema is documentation to the SDK now. Checking
only that the required keys are present is specifically not enough: every value
reaches argv, `bool("false")` is `True`, and a string where a list belongs
iterates character by character.

The `except Exception` is deliberately not `except BaseException`:
`CancelledError` has to keep propagating so peer cancellation still reaches
`_run_agy`'s process-group kill.

### The exit code is not the whole verdict on an agy run

`_run_failed` consults the envelope's `error` on top of the exit code, and `is_error`
follows it. agy fills that field with its own reason when a run did not work — before
1.4.11 a `--print-timeout` hit returned `status=ERROR` with `error="timeout waiting for
response"` — so a wrapper that trusted the exit code alone would hand such a run back
as a successful tool call whose failure is legible only to a human reading the text.
The trailer carries `error` for the same reason: otherwise it survives only inside the
raw stdout dump that the non-zero-exit branch happens to print.

Starting in agy 1.4.11, a turn that stops early reports why in `finished_reason`
(`print_timeout`, `interrupted`, or `error`; omitted when the turn finishes normally).
On 1.4.12 a `--print-timeout` hit and a mid-turn error both exit 0: a `--print-timeout`
hit comes back as `status=SUCCESS` with no `error` at all, and a turn cut short can
carry a partial `response` (observed). Starting in 1.5.0 a `--print-timeout` hit exits 3
instead, with `status=ERROR` and the reason in `error` (observed); how a mid-turn error
or an interruption exits on 1.5.0 is not known. `_run_failed` therefore fails any run
whose envelope has `finished_reason`, regardless of `response` or the exit code. On the
exit-0 path `_format_result` keeps the partial text under `partial response:` rather
than dropping it; on a non-zero exit it stays in the raw stdout dump. The 0.2.1 rule in
`_run_failed` that lets a non-empty `response` override a lingering `error` (a recovered
mid-run tool error agy leaves behind) applies only when `finished_reason` is absent.

### Unknown parameters are refused, not ignored

`_validate_args` rejects any key the tool does not offer (`_offered_params`), and
says why: the parameter is not enabled (naming `$ANTIGRAVITY_CLI_MCP_SLIM_PARAMETERS`),
it was removed (`print_timeout`, with what to pass instead), or the tool does not take
it at all. A call that ran without a value it passed would look like one that used it.
The listing and the check both read `_offered_params`, so what the tool lists is
exactly what it accepts. `$ANTIGRAVITY_CLI_MCP_SLIM_PARAMETERS` is a variable and not a
server flag because everything on the server's command line goes to `agy`. Regression
tests: `tests/test_offered_parameters.py`.

### `--print-timeout` always goes in, a little under `timeout_seconds`

Starting in agy 1.5.0, `--print-timeout` defaults to `0s`, which waits until the turn
completes. A run that outlasts `timeout_seconds` is then killed by the wrapper, and
everything agy had written is lost. `_build_argv` therefore always passes
`--print-timeout`, shortened from `timeout_seconds` by a quarter or 60 seconds,
whichever is less (`_print_timeout`), so agy stops on its own first and returns what it
has (see the next section for how such a run is reported). The caller sets one time
limit, `timeout_seconds`; earlier releases also took `print_timeout`, and left the two
for the caller to keep in order. A server-level `--print-timeout` comes later in argv
and overrides the derived one.

### `readOnlyHint` is opt-in

`$ANTIGRAVITY_CLI_MCP_SLIM_READ_ONLY_HINT` (`_read_only_hint_enabled`) makes
`on_list_tools` list `consult_agy` with `annotations.readOnlyHint = true`. It is off by
default because the declaration is stronger than the behaviour: MCP defines it as "does
not modify its environment", and, depending on its own permission settings, `agy`
edits files and runs commands in print mode.
Claude Code (2.1.326) runs adjacent calls concurrently only when each declares the hint,
and runs a call without it on its own, which is the one reason to turn it on; it may also
use the same declaration for permission decisions, which this project has not checked. Do
not make it the default. Only `readOnlyHint` is set: the MCP specification says
`destructiveHint` and `idempotentHint` are meaningful only when `readOnlyHint` is false,
so they add nothing next to it, and `openWorldHint` (default true) says whether the tool
reaches an open world, which this setting is not about. An unrecognised value raises at
startup rather than reading as off. If a second tool is ever added, give it the hint
too: adjacent calls run concurrently only when each of them declares it. Regression
tests: `tests/test_read_only_hint.py`, including ones that start the server over stdio.

### Keep the prompt as the token right after `--print`

`agy` treats `--print` / `--prompt` / `-p` as a string flag that takes the
prompt as its value. If a flag is placed between `--print` and the prompt, that
flag is swallowed as the prompt text. `_build_argv` therefore always emits
`[AGY_CMD, "--print", query, ...]` with `query` first and every other flag
after it, the server-level ones included. The regression test is in
`tests/test_basic.py`.

### `--add-dir` is repeatable, not comma-joined

Each extra directory is passed as its own `--add-dir <dir>`. Do not join paths
with commas. `tests/test_basic.py` guards this.

### Never let the subprocess inherit the parent's stdin

When the server runs over the **MCP stdio transport**, the parent process's
stdin is the **JSON-RPC channel**. A child that reads from or sets ioctl flags
on a shared stdin file description can corrupt that channel and silently kill
the server. `agy` (a Go binary) was not observed to do this, but `_run_agy`
always passes `asyncio.subprocess.DEVNULL` when no stdin payload is provided.
DEVNULL also prevents `agy` from blocking on an interactive auth/permission
prompt that can never be answered in headless `--print` mode. Regression test:
`tests/test_subprocess_stdin_isolation.py`.

### Don't swallow `FileNotFoundError`

If `$AGY_CMD` points to an empty string or a non-existent path, return an error
dict (`ok: False`) that **includes the argv** so users can diagnose what was
attempted. Silently masking the exception removes any signal about why the tool
isn't working.

### `agy` must be authenticated

`agy` runs against an authenticated account. This wrapper does not manage auth;
it surfaces `agy`'s own error output on failure. Ensure `agy` is logged in
before relying on the tool.

### Treat "add a direct dependency" as a re-think trigger

Per the "minimum dependencies" principle above, anything beyond `mcp` should be
weighed against a few dozen lines of standard-library code first.

### Process-group kill uses `proc.pid` directly, not `os.getpgid(proc.pid)`

`start_new_session=True` makes the subprocess both the session and
process-group leader, so `proc.pid` **is** the pgid. `_kill_process_group`
calls `os.killpg(proc.pid, ...)` directly; calling `os.getpgid(proc.pid)`
first fails with `ProcessLookupError` once the leader has already
exited/been reaped, even if descendants in the same group are still alive
holding the stdout/stderr pipes open. A descendant that calls
`setsid()`/`setpgid()` to leave the group is out of reach either way — a
known limitation, not a bug to fix by walking the process tree.

### Don't delete the `communicate_task.done()` narrow-race check in `_run_agy`

If the subprocess finishes at (almost) the exact moment the first
`wait_for`'s timeout fires, `communicate_task` may already be done by the
time the `except asyncio.TimeoutError` handler runs. `_run_agy` checks this
before killing anything and reports the real result instead of a false
timeout. Regression test:
`test_narrow_race_reports_success_when_process_finishes_at_timeout_edge`.

## References

- Public docs: `README.md`
- License: `LICENSE` (MIT)
