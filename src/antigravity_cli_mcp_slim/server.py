"""antigravity_cli_mcp_slim: Thin, auditable MCP server wrapping the Antigravity CLI (agy).

Design goals:
  * Auditable: a single file with only one third-party dependency (`mcp`),
    readable end-to-end in one sitting.
  * Written for the calling model: the tool offers the parameters a model decides call by
    call, described in its terms. Whoever starts the server decides the rest, on the
    server's command line, and chooses what the tool offers with
    $ANTIGRAVITY_CLI_MCP_SLIM_PARAMETERS.
  * Forward-compatible: any new agy CLI flag is reachable from the server's command line
    (or per call via `extra_args`, when it is offered) without server changes; the binary
    itself can be swapped via $AGY_CMD.
  * Safe: subprocess uses argv-list form (no shell), explicit cwd, hard timeout,
    explicit env merge. Each invocation logs the exact argv to stderr.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import signal
import sys
from importlib.metadata import version as _pkg_version
from pathlib import Path
from typing import Any

from mcp.server import Server, ServerRequestContext
from mcp.server.stdio import stdio_server
from mcp.types import (
    CallToolRequestParams,
    CallToolResult,
    ListToolsResult,
    PaginatedRequestParams,
    TextContent,
    Tool,
    ToolAnnotations,
)

logger = logging.getLogger("antigravity_cli_mcp_slim")

AGY_CMD = os.environ.get("AGY_CMD", "agy")
DEFAULT_TIMEOUT = int(os.environ.get("ANTIGRAVITY_CLI_MCP_SLIM_TIMEOUT", "660"))

_READ_ONLY_HINT_ENV = "ANTIGRAVITY_CLI_MCP_SLIM_READ_ONLY_HINT"

_PKG_NAME = "antigravity-cli-mcp-slim"

# Flags appended to every agy invocation, after the per-call ones. main() fills this from the
# server's own command line, so one MCP-client entry can pin a model, a reasoning effort or
# session-only settings for every call it makes:
#
#     uvx antigravity-cli-mcp-slim --model <MODEL> --settings '{"permissions": {...}}'
#
# agy keeps the last value of a flag given twice (observed on 1.6.1 with --output-format), so
# coming last, these win over the same flag set per call.
SERVER_ARGS: list[str] = []

# How much sooner than timeout_seconds agy is told to stop on its own (--print-timeout): a
# quarter of timeout_seconds, at most this many seconds. agy cut short by its own limit
# returns what it has; agy killed by the wrapper's returns nothing.
_PRINT_TIMEOUT_MARGIN = 60
# The Server is built at the bottom of this file: v2 takes the handlers as constructor
# arguments, so they must already be defined by the time it is constructed.


def _print_timeout(timeout: int) -> str:
    """agy's own time limit for a run the wrapper kills after `timeout` seconds."""
    return f"{timeout - min(_PRINT_TIMEOUT_MARGIN, timeout // 4)}s"


def _build_argv(
    *,
    query: str,
    timeout: int,
    add_dir: list[str] | None = None,
    dangerously_skip_permissions: bool = False,
    sandbox: bool = False,
    continue_: bool = False,
    conversation: str | None = None,
    extra_args: list[str] | None = None,
    server_args: list[str] | None = None,
) -> list[str]:
    # The prompt must be the token immediately after --print. agy treats
    # --print as a string flag, so anything placed between --print and the
    # prompt would be swallowed as the prompt text. Keep `query` first; every
    # other flag follows it. Getting this wrong fails silently: `agy --print
    # --output-format json "<prompt>"` exits 0 having answered the question
    # "what is --output-format" in plain text.
    #
    # --output-format json (agy >= 1.1.8) is what lets this server tell "agy had
    # nothing to report" from "agy could not do its work" via the envelope's
    # `status`, and hand the caller a `conversation_id` it can pass back as
    # `conversation`. extra_args and the server-level flags come later, so they can still
    # override it.
    #
    # --print-timeout always goes in, a little under the wrapper's own timeout: without it
    # agy waits until the turn completes (its default on 1.5.0 and later), the wrapper kills
    # it at `timeout`, and whatever agy had written is lost.
    argv: list[str] = [AGY_CMD, "--print", query, "--output-format", "json"]
    argv += ["--print-timeout", _print_timeout(timeout)]
    for d in add_dir or []:
        argv += ["--add-dir", d]  # repeatable flag: one --add-dir per directory
    if dangerously_skip_permissions:
        argv.append("--dangerously-skip-permissions")
    if sandbox:
        argv.append("--sandbox")
    if conversation:
        argv += ["--conversation", conversation]
    elif continue_:
        argv.append("--continue")
    if extra_args:
        argv += list(extra_args)
    argv += SERVER_ARGS if server_args is None else server_args
    return argv


async def _run_agy(
    *,
    cwd: str | None,
    argv: list[str],
    timeout: int,
    env_overrides: dict[str, str] | None = None,
    stdin_text: str | None = None,
) -> dict[str, Any]:
    # No directory means the server's own working directory, as for any child process.
    cwd_path = Path(cwd or ".").expanduser().resolve()
    if not cwd_path.is_dir():
        return {
            "ok": False,
            "error": f"directory does not exist: {cwd_path}",
            "argv": argv,
        }

    env = os.environ.copy()
    if env_overrides:
        env.update({k: str(v) for k, v in env_overrides.items()})

    logger.info("exec %s (cwd=%s, timeout=%ss)", argv, cwd_path, timeout)

    # stdin must NOT inherit the parent's stdin: when this server runs over the
    # stdio MCP transport, the parent's stdin is the JSON-RPC channel from the
    # MCP client. A child that reads from (or sets ioctl flags on) a shared
    # stdin file description can corrupt that channel. agy is a Go binary and
    # was not observed to do this, but DEVNULL is the safe default and also
    # stops agy from blocking on an interactive auth/permission prompt that can
    # never be answered in headless --print mode.
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(cwd_path),
            stdin=asyncio.subprocess.PIPE if stdin_text is not None else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=env,
            # own session, so timeout cleanup can kill the group (POSIX only, no-op elsewhere)
            start_new_session=True,
        )
    except OSError as exc:
        return {
            "ok": False,
            "error": f"failed to launch agy binary: {exc} (check $AGY_CMD)",
            "argv": argv,
        }

    # shield the task so a first-wait timeout doesn't cancel the second wait below
    communicate_task = asyncio.ensure_future(
        proc.communicate(stdin_text.encode() if stdin_text else None)
    )
    try:
        try:
            stdout, stderr = await asyncio.wait_for(
                asyncio.shield(communicate_task), timeout=timeout
            )
        except asyncio.TimeoutError:
            if communicate_task.done():
                # narrow race: the process finished at the exact moment wait_for's timeout fired
                stdout, stderr = await communicate_task
                return {
                    "ok": proc.returncode == 0,
                    "returncode": proc.returncode,
                    "stdout": stdout.decode("utf-8", errors="replace"),
                    "stderr": stderr.decode("utf-8", errors="replace"),
                    "argv": argv,
                    "cwd": str(cwd_path),
                }
            _kill_process_group(proc)
            stdout, stderr = b"", b""
            with contextlib.suppress(asyncio.TimeoutError):
                # kill above closes the pipes, so communicate() reaches EOF with the buffered output
                stdout, stderr = await asyncio.wait_for(
                    asyncio.shield(communicate_task), timeout=10
                )
            # bounded backstop: a D-state descendant can't be force-killed, so don't block forever
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(proc.wait(), timeout=10)
            return {
                "ok": False,
                "error": f"timeout after {timeout}s",
                "argv": argv,
                "returncode": proc.returncode,
                "stdout": stdout.decode("utf-8", errors="replace"),
                "stderr": stderr.decode("utf-8", errors="replace"),
                "cwd": str(cwd_path),
            }
    except asyncio.CancelledError:
        _kill_process_group(proc)
        raise
    finally:
        if not communicate_task.done():
            communicate_task.cancel()
            with contextlib.suppress(Exception, asyncio.CancelledError):
                await communicate_task

    return {
        "ok": proc.returncode == 0,
        "returncode": proc.returncode,
        "stdout": stdout.decode("utf-8", errors="replace"),
        "stderr": stderr.decode("utf-8", errors="replace"),
        "argv": argv,
        "cwd": str(cwd_path),
    }


def _kill_process_group(proc: asyncio.subprocess.Process) -> None:
    """Kill agy's process group; a descendant that setsid/setpgid away from it is out of reach."""
    if sys.platform != "win32":
        # start_new_session=True makes agy pid==pgid, so killpg(proc.pid) works after agy exits too
        with contextlib.suppress(OSError):
            os.killpg(proc.pid, signal.SIGKILL)
    # any killpg failure (not just the two anticipated OSError subclasses) must still fall back here
    with contextlib.suppress(OSError):
        proc.kill()


def _parse_agy_json(stdout: str) -> dict[str, Any] | None:
    """Return agy's --output-format json envelope, or None when stdout is not one.

    Returning None instead of raising keeps the plain-text path working for a caller that
    overrides --output-format through extra_args.
    """
    text = stdout.strip()
    if not text:
        return None
    try:
        envelope = json.loads(text)
    except ValueError:
        return None
    return envelope if isinstance(envelope, dict) and "response" in envelope else None


def _agy_trailer(envelope: dict[str, Any]) -> str:
    """One line of run metadata, appended under agy's own text.

    `conversation_id` is here because the tool advertises `conversation` as the reliable
    way to resume a run, yet before agy grew --output-format json a caller had no way to
    learn the id it was supposed to pass back.

    `error` is agy's own reason for a run that did not work — before agy 1.4.11 a
    `--print-timeout` hit returned `status=ERROR` with `error="timeout waiting for
    response"` (observed). Without it here the reason would survive only inside the raw
    stdout dump of the failure branch.

    `finished_reason` is how agy 1.4.11 and later say a turn did not run to its end
    (`print_timeout`, `interrupted` or `error`; absent when the turn finished normally).
    """
    bits = [f"status={envelope.get('status') or 'UNKNOWN'}"]
    error = envelope.get("error")
    if error:
        bits.append(f"error={error}")
    finished_reason = envelope.get("finished_reason")
    if finished_reason:
        bits.append(f"finished_reason={finished_reason}")
    conversation_id = envelope.get("conversation_id")
    if conversation_id:
        bits.append(f"conversation_id={conversation_id}")
    usage = envelope.get("usage")
    if isinstance(usage, dict) and usage.get("total_tokens") is not None:
        bits.append(f"total_tokens={usage['total_tokens']}")
    return "[agy] " + " ".join(bits)


def _run_failed(result: dict[str, Any]) -> bool:
    """Whether the client should see this as a failed tool call.

    A non-zero exit is always a failure. The envelope's `error` is consulted on top of
    that because it is agy's own verdict on the run rather than the shell's: a
    `--print-timeout` hit filled it before agy 1.4.11 (exiting 1) and fills it again on
    1.5.0 (exiting 3), so an exit-0 path that still carries an `error` would otherwise be
    handed back as a successful call whose failure shows up only in the text a human
    reads.

    The envelope's `error` counts only when `response` is empty. agy (observed on
    1.1.17) lets a mid-run tool error the model already recovered from linger in the
    envelope even though the agent loop ran to completion: the model misused
    `view_file`'s ContentOffset continuation, got "ContentOffset 70000 exceeds line
    range size 15820", recovered, and produced its full final answer — which the
    envelope carried in `response` next to that stale `error`. Marking such a run
    isError makes clients discard the answer; the trailer still shows `status` and
    `error`, so the lingering error stays visible without costing the response.

    `finished_reason` (added in agy 1.4.11) settles that ambiguity on agy 1.4.12, which
    exits 0 and returns whatever the model had written when a `--print-timeout` hit or a
    mid-turn error stops a turn early (observed: a `--print-timeout` hit comes back as
    `status=SUCCESS`, no `error`, an empty or partial `response` and
    `finished_reason=print_timeout`; a mid-turn safety-filter stop as `status=ERROR` with a
    3,680-character partial `response` and `finished_reason=error`). agy sets the field only
    for a turn that did not finish, so its presence fails the call regardless of
    `response`; the partial text still goes back in the result. agy 1.5.0 exits 3 on a
    `--print-timeout` hit instead (observed), which the exit-code check fails before the
    envelope is read. How a mid-turn error or an interruption exits on 1.5.0 is not
    known, so the `finished_reason` check stays.
    """
    if not result["ok"]:
        return True
    envelope = _parse_agy_json(result.get("stdout", ""))
    if envelope and envelope.get("finished_reason"):
        return True
    if not envelope or not envelope.get("error"):
        return False
    return not str(envelope.get("response") or "").strip()


def _format_result(result: dict[str, Any]) -> str:
    if result["ok"]:
        stdout = result.get("stdout", "")
        envelope = _parse_agy_json(stdout)
        if envelope is None:
            if stdout.strip():
                return stdout
            parts = [
                "[WARNING] agy exited successfully (returncode 0) but produced no stdout output."
            ]
        else:
            response = str(envelope.get("response") or "")
            finished_reason = envelope.get("finished_reason")
            if finished_reason:
                # _run_failed fails this call, so the text opens with [ERROR] like every
                # other failure; the partial answer stays below rather than being dropped.
                parts = [
                    f"[ERROR] agy did not finish the turn (finished_reason={finished_reason}).",
                    _agy_trailer(envelope),
                ]
                if response.strip():
                    parts.append(f"partial response:\n{response.rstrip()}")
            elif response.strip():
                return f"{response.rstrip()}\n\n{_agy_trailer(envelope)}"
            else:
                # agy exited 0 with an empty response. Without the envelope this was
                # indistinguishable from a run that could not work: a headless run that hits
                # an unapproved tool permission (no allow-rule in settings.json) gets
                # auto-denied and the agent loop ends with nothing to print, while the process
                # still exits 0. `status` in the trailer is what tells those two apart now.
                #
                # The marker follows the same envelope field _run_failed reads, so the text
                # does not open with [WARNING] on a result the client is being handed as
                # isError.
                marker = "[ERROR]" if envelope.get("error") else "[WARNING]"
                parts = [f"{marker} agy returned no response text.", _agy_trailer(envelope)]
        if result.get("stderr"):
            parts.append(f"stderr:\n{result['stderr']}")
        parts.append(f"argv: {result.get('argv')}")
        if result.get("cwd"):
            parts.append(f"cwd: {result['cwd']}")
        return "\n\n".join(parts)
    parts = [f"[ERROR] {result.get('error', 'agy failed')}"]
    if "returncode" in result:
        parts.append(f"returncode={result['returncode']}")
    failed_envelope = _parse_agy_json(result.get("stdout", ""))
    if failed_envelope is not None:
        parts.append(_agy_trailer(failed_envelope))
    if result.get("stderr"):
        parts.append(f"stderr:\n{result['stderr']}")
    if result.get("stdout"):
        parts.append(f"stdout:\n{result['stdout']}")
    parts.append(f"argv: {result.get('argv')}")
    if "cwd" in result:
        parts.append(f"cwd: {result['cwd']}")
    return "\n\n".join(parts)


# Every per-call parameter, as the tool lists it. The descriptions are written for the model
# that calls the tool: what a parameter means to it, and what happens when it is left out.
# Which agy flag a parameter becomes is for _build_argv and the README; the caller does not
# need it, and a client sends this definition with every request to its model.
_PARAMS: dict[str, dict[str, Any]] = {
    "query": {
        "type": "string",
        "minLength": 1,
        "description": "The task or question for agy.",
    },
    "directory": {
        "type": "string",
        # _offered_params adds the directory it defaults to.
        "description": "Directory agy works in.",
    },
    "add_dir": {
        "type": "array",
        "items": {"type": "string"},
        "description": "More directories to add to agy's workspace, besides the one it works in.",
    },
    "conversation": {
        "type": "string",
        "description": (
            "The conversation_id on the [agy] line of an earlier result, to continue it."
        ),
    },
    "continue": {
        "type": "boolean",
        "description": (
            "Continue agy's most recent conversation, whichever call started it. "
            "Prefer `conversation`."
        ),
    },
    "sandbox": {
        "type": "boolean",
        "description": "Run agy's terminal commands with restrictions.",
    },
    "dangerously_skip_permissions": {
        "type": "boolean",
        "description": "Let agy edit files and run commands without asking for permission.",
    },
    "extra_args": {
        "type": "array",
        "items": {"type": "string"},
        "description": "More agy command-line arguments, one per element.",
    },
    "env": {
        "type": "object",
        "additionalProperties": {"type": "string"},
        "description": "More environment variables for agy.",
    },
    "timeout_seconds": {
        "type": "integer",
        "minimum": 30,
        "maximum": 3600,
        "description": (
            f"Stop agy after this many seconds (default {DEFAULT_TIMEOUT}). agy is told to "
            "stop a little earlier, so a cut-short run still returns what it has."
        ),
    },
}

_REQUIRED = ("query",)

_DESCRIPTION = (
    "Hand a task to agy (the Antigravity CLI), Google's coding agent, and get back its answer. "
    "agy works on its own in a directory: it reads files and, as its permission settings "
    "allow, edits files and runs commands. It does not see this conversation, so put what it "
    "needs in the query. The answer ends with an [agy] line whose conversation_id continues "
    "the conversation."
)

_PARAMS_ENV = "ANTIGRAVITY_CLI_MCP_SLIM_PARAMETERS"

# The optional parameters the tool offers when $ANTIGRAVITY_CLI_MCP_SLIM_PARAMETERS is
# unset: what the calling model decides call by call. The others decide what agy may do and
# how it runs (`dangerously_skip_permissions`, and `env` and `extra_args`, which can undo any
# other setting), or race other calls (`continue`), and that is for whoever starts the
# server: a model that is offered such a parameter uses it.
_DEFAULT_PARAMS = ("directory", "add_dir", "conversation", "timeout_seconds")

# Parameters earlier releases took, with what the caller should pass instead.
_REMOVED = {
    "print_timeout": (
        "pass `timeout_seconds`; the server sets agy's own time limit a little under it"
    ),
}


def _enabled_params() -> frozenset[str]:
    """The optional parameters $ANTIGRAVITY_CLI_MCP_SLIM_PARAMETERS turns on, else the default.

    The value is a comma-separated list of parameter names, and replaces _DEFAULT_PARAMS
    rather than adding to it, so what it says is what the tool offers. Spaces around a name
    are ignored, and an unset or empty value means the default; to offer only `query`, name
    it. A name the tool does not take raises, so a typo does not silently hide a parameter.
    _amain() calls this before serving, so the error appears at startup rather than on the
    first tool listing.
    """
    names = [n.strip() for n in os.environ.get(_PARAMS_ENV, "").split(",") if n.strip()]
    if not names:
        return frozenset(_DEFAULT_PARAMS)
    unknown = [n for n in names if n not in _PARAMS]
    if unknown:
        raise ValueError(
            f"${_PARAMS_ENV} names parameters the tool does not take: {', '.join(unknown)} "
            f"(the parameters are {', '.join(_PARAMS)})"
        )
    return frozenset(names)


def _offered_params() -> dict[str, dict[str, Any]]:
    """The parameters `consult_agy` lists and accepts: `query`, and the enabled ones."""
    enabled = _enabled_params()
    offered = {name: spec for name, spec in _PARAMS.items() if name in _REQUIRED or name in enabled}
    if "directory" in offered:
        # The caller cannot see where the server runs, so "the server's working directory"
        # would tell it nothing.
        description = f"{offered['directory']['description']} Defaults to {os.getcwd()}."
        offered["directory"] = {**offered["directory"], "description": description}
    return offered


def _tool() -> Tool:
    return Tool(
        name="consult_agy",
        description=_DESCRIPTION,
        inputSchema={
            "type": "object",
            "properties": _offered_params(),
            "required": list(_REQUIRED),
        },
    )


_BOOL_FIELDS = ("dangerously_skip_permissions", "sandbox", "continue")
_STR_FIELDS = ("query", "directory", "conversation")
_STR_ARRAY_FIELDS = ("add_dir", "extra_args")


def _validate_args(args: dict[str, Any]) -> str | None:
    """Return the first schema violation, or None when the arguments are usable.

    v1 ran jsonschema against `inputSchema` before the handler saw the arguments. v2's
    low-level Server advertises the schema and never applies it, so this walks the
    properties by hand. Checking only that the required keys are present is not enough:
    every value here reaches argv. A parameter the tool takes but does not offer on this
    server is refused with the reason, so the caller does not take the call for one that ran
    with the value it passed.
    """
    offered = _offered_params()
    for key in args:
        if key in offered:
            continue
        if key in _PARAMS:
            return f"`{key}` is not offered by this server (${_PARAMS_ENV} can enable it)"
        if key in _REMOVED:
            return f"`{key}` is no longer taken: {_REMOVED[key]}"
        return f"unknown parameter `{key}`"
    # `is None`, not `not in`: an explicit null passes the presence check but then reaches
    # argv as the string "None".
    if args.get("query") is None:
        return "`query` is required"
    for key in _STR_FIELDS:
        value = args.get(key)
        if value is not None and not isinstance(value, str):
            return f"`{key}` must be a string, got {type(value).__name__}"
    if not args["query"]:
        return "`query` must not be empty"
    for key in _BOOL_FIELDS:
        value = args.get(key)
        # An exact type check rather than truthiness: `bool("false")` is True, and for
        # dangerously_skip_permissions that would silently auto-approve every tool
        # permission request agy makes.
        if value is not None and not isinstance(value, bool):
            return f"`{key}` must be a boolean, got {type(value).__name__}"
    for key in _STR_ARRAY_FIELDS:
        value = args.get(key)
        if value is None:
            continue
        # A bare string satisfies `for d in add_dir` and `list(extra_args)` but iterates
        # character by character, so "docs" would expand into four --add-dir flags.
        if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
            return f"`{key}` must be an array of strings"
    env = args.get("env")
    if env is not None and (
        not isinstance(env, dict)
        or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items())
    ):
        return "`env` must be an object mapping strings to strings"
    timeout = args.get("timeout_seconds")
    if timeout is not None:
        # bool subclasses int, so it has to be excluded before isinstance would accept it
        if isinstance(timeout, bool) or not isinstance(timeout, int):
            return f"`timeout_seconds` must be an integer, got {type(timeout).__name__}"
        if not 30 <= timeout <= 3600:
            return f"`timeout_seconds` must be between 30 and 3600, got {timeout}"
    return None


def _error_result(text: str) -> CallToolResult:
    return CallToolResult(content=[TextContent(type="text", text=f"[ERROR] {text}")], is_error=True)


async def consult_agy(arguments: dict[str, Any] | None) -> CallToolResult:
    """The tool body, taking a plain dict so callers need no SDK request object."""
    # v1's decorator normalised a missing `arguments` key to {}; v2 hands the None through.
    args = dict(arguments or {})

    invalid = _validate_args(args)
    if invalid is not None:
        return _error_result(f"input validation: {invalid}")

    continue_ = bool(args.get("continue", False))
    conversation = args.get("conversation")
    if continue_ and conversation:
        return _error_result("`continue` and `conversation` are mutually exclusive; pass only one")

    timeout = int(args.get("timeout_seconds") or DEFAULT_TIMEOUT)
    argv = _build_argv(
        query=args["query"],
        timeout=timeout,
        add_dir=args.get("add_dir"),
        dangerously_skip_permissions=bool(args.get("dangerously_skip_permissions", False)),
        sandbox=bool(args.get("sandbox", False)),
        continue_=continue_,
        conversation=conversation,
        extra_args=args.get("extra_args"),
    )

    result = await _run_agy(
        cwd=args.get("directory"),
        argv=argv,
        timeout=timeout,
        env_overrides=args.get("env"),
    )
    # v1 reported an agy failure as a successful tool call whose text merely started with
    # [ERROR]. is_error makes the failure legible to the client as a failed tool call.
    return CallToolResult(
        content=[TextContent(type="text", text=_format_result(result))],
        is_error=_run_failed(result),
    )


def _read_only_hint_enabled() -> bool:
    """Whether $ANTIGRAVITY_CLI_MCP_SLIM_READ_ONLY_HINT asks for `readOnlyHint: true`.

    `1` or `true` turns it on; unset, empty, `0` or `false` leaves it off. Anything else
    raises, so a typo does not silently leave the declaration off. _amain() calls this before
    serving, so the error appears at startup rather than on the first tool listing.

    Claude Code runs adjacent tool calls concurrently only when each declares
    `readOnlyHint: true`, and the hint is off by default because it is stronger than what
    `consult_agy` does: agy can edit files and run commands.
    """
    raw = os.environ.get(_READ_ONLY_HINT_ENV, "").strip().lower()
    if raw in ("", "0", "false"):
        return False
    if raw in ("1", "true"):
        return True
    raise ValueError(f"${_READ_ONLY_HINT_ENV} must be 1, true, 0 or false, not {raw!r}")


async def on_list_tools(
    ctx: ServerRequestContext, params: PaginatedRequestParams | None
) -> ListToolsResult:
    tool = _tool()
    if _read_only_hint_enabled():
        tool = tool.model_copy(update={"annotations": ToolAnnotations(read_only_hint=True)})
    return ListToolsResult(tools=[tool])


async def on_call_tool(ctx: ServerRequestContext, params: CallToolRequestParams) -> CallToolResult:
    # v1's decorator turned handler exceptions into isError results. v2 has no such layer,
    # and an escaping exception becomes a JSON-RPC error, which clients treat as a transport
    # failure rather than as something to show the model. CancelledError derives from
    # BaseException, so peer cancellation still propagates and _run_agy's killpg still runs.
    try:
        if params.name != "consult_agy":
            return _error_result(f"unknown tool: {params.name}")
        return await consult_agy(params.arguments)
    except Exception as exc:
        logger.exception("consult_agy failed")
        return _error_result(f"{type(exc).__name__}: {exc}")


server: Server = Server(
    _PKG_NAME,
    version=_pkg_version(_PKG_NAME),
    on_list_tools=on_list_tools,
    on_call_tool=on_call_tool,
)
# v2 attaches an OpenTelemetryMiddleware by default. It is a no-op without an exporter, but
# it puts a tracing layer on the path of every request and reads OTEL_* environment
# variables in-process. This file is meant to be the whole story, so the layer is dropped
# rather than left implicit; delete this line to get the SDK default back.
server.middleware.clear()


async def _amain() -> None:
    logging.basicConfig(
        level=os.environ.get("ANTIGRAVITY_CLI_MCP_SLIM_LOG_LEVEL", "INFO"),
        format="[antigravity-cli-mcp-slim] %(levelname)s %(message)s",
    )
    if SERVER_ARGS:
        logger.info("server-level agy flags: %s", SERVER_ARGS)
    logger.info("consult_agy offers: %s", ", ".join(_offered_params()))
    if _read_only_hint_enabled():
        logger.info("declaring readOnlyHint=true on consult_agy (%s)", _READ_ONLY_HINT_ENV)
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


_USAGE = """\
usage: antigravity-cli-mcp-slim [AGY_FLAGS...]

Start the MCP server on stdio. Every argument is appended to every agy invocation,
after the per-call flags (for example: --model <MODEL> --settings '{...}').
$ANTIGRAVITY_CLI_MCP_SLIM_PARAMETERS chooses the parameters the tool offers (see the README).
"""


def main() -> None:
    global SERVER_ARGS
    # Everything on the server's own command line is handed to agy, verbatim, on every call.
    # The two exceptions exist only so that a person who runs the command by hand to see
    # what it is does not start a stdio server waiting on a terminal.
    if sys.argv[1:] in (["--help"], ["-h"]):
        print(_USAGE, end="")
        return
    if sys.argv[1:] == ["--version"]:
        print(f"{_PKG_NAME} {_pkg_version(_PKG_NAME)}")
        return
    SERVER_ARGS = sys.argv[1:]
    asyncio.run(_amain())


if __name__ == "__main__":
    main()
