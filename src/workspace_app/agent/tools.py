from __future__ import annotations

import asyncio
import base64
import contextlib
import csv
import dataclasses
import functools
import inspect
import io
import json
import logging
import posixpath
import re
from collections.abc import Callable, Collection, Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal, TypedDict

import magic
import yaml
from agents import FunctionTool, RunContextWrapper, ToolOutputImage, ToolOutputText, function_tool
from specstar.types import ResourceIDNotFoundError

from .. import perf_flags
from ..files import ReadOnlyPath, WorkspaceFiles, WorkspaceFull, abs_path, rel_path
from ..filestore.protocol import FileNotFound
from ..kb.doc_resolve import DocResolution
from ..quota.disk_ledger import UserDiskFull
from ..resources.kb import RetrievedPassage, SourceDoc
from ..sandbox.protocol import ExecResult, OutputSink, SandboxNotFound
from .context import AgentToolContext
from .delegation import Delegation
from .exit_codes import explain
from .output_cap import cap_tool_outputs, truncate_middle
from .shown_files import (
    PATH_OR_LAYOUT,
    SKILL_HUB_ENTRY_MARKER,
    LayoutError,
    PaneLayout,
    declare_shown_files,
    describe_for_display,
    layout_paths,
    layout_tree,
)
from .tool_authz import LEGACY_TOOL_RENAMES, TOOL_VERBS, authorize_tool

if TYPE_CHECKING:
    from ..api.events import RunError
    from ..apps.skill_hub import SkillHubEntry
    from ..apps.subagents import SubagentDef
    from ..factories import SubagentModel
    from ..resources.conversation import Citation
    from ..tooling.registry import PackageInfo

_LOGGER = logging.getLogger(__name__)


# The head+tail truncator lives with the toolset-wide ceiling now (#44 kept its
# shape; `output_cap` owns it so the backstop and the per-tool caps cut alike).
_truncate_middle = truncate_middle


def _format_exec(
    name: str,
    r: ExecResult,
    max_chars: int | None = None,
    *,
    keep_stderr: bool = False,
    can_request_env: bool = False,
) -> str:
    """Format an ExecResult. See tests/agent/test_format_exec.py for the
    contract — name prefix anchors attribution; stderr is suppressed on
    success; the body is capped head+tail at `max_chars` (issue #44 —
    `None` disables the cap, e.g. in unit tests).

    `keep_stderr` (#62) is the FE/display surface, decoupled from the
    LLM-facing result: it keeps a *successful* command's stderr so the
    error the user saw stream live doesn't vanish from the final tool
    card. The default (LLM) still drops success-stderr as noise."""
    stdout = r.stdout.decode("utf-8", errors="replace")
    # #674: some codes carry a cause the output cannot show — a limit WE set,
    # a bundle that never started, a crash that means the wrong build. The
    # number alone is unactionable, so the sentence rides on the header where
    # the model reads it before the body.
    note = explain(r.exit_code, by_exec=name == "exec", can_request_env=can_request_env)
    header = f"Tool `{name}` returned (exit_code={r.exit_code}):"
    if note:
        header = f"Tool `{name}` returned (exit_code={r.exit_code}) — {note}"
    # On failure stderr is where the error lives — always show it. On
    # success it's by convention noise (progress logs, deprecation
    # warnings) that misleads small models, so the LLM-facing form drops
    # it; the display form (`keep_stderr`) keeps it when present.
    if r.exit_code != 0 or (keep_stderr and r.stderr):
        stderr = r.stderr.decode("utf-8", errors="replace")
        body = f"{stdout}\n--- stderr ---\n{stderr}"
    else:
        body = stdout
    if max_chars is not None:
        # Cap the BODY only — the header (exit code) is tiny and must
        # always survive so the model can read the outcome.
        body = _truncate_middle(body, max_chars)
    return f"{header}\n{body}"


def _workspace(ctx: RunContextWrapper[AgentToolContext]) -> tuple[WorkspaceFiles, str]:
    """The (file facade, investigation_id) the RCA file tools require. When the
    caller didn't inject a facade, wrap the bare filestore (transitional)."""
    inv = ctx.context.investigation_id
    files = ctx.context.files
    # #538: NOT a fallback to `WorkspaceFiles(ctx.context.filestore)`. That
    # facade would carry no quota and no sandbox, so every write through it
    # would bypass the workspace cap and land straight in the durable store.
    # Every production context injects the app's one gated facade; a context
    # that reaches a file tool without it is a wiring bug, and failing here is
    # how it stays a bug instead of becoming a hole. `files` stays optional on
    # the context itself because the retrieval-only contexts (wiki chunk/merge,
    # the card drafter) legitimately have no file tools at all.
    assert files is not None
    assert inv is not None
    return files, inv


async def _exec_surviving_a_reap(
    ctx: AgentToolContext, cmd: list[str], *, on_output: OutputSink | None
) -> ExecResult:
    """Run ``cmd`` in this context's sandbox, surviving the sandbox being taken
    away underneath it.

    The host reaps on its own 30-minute idle TTL — whose docstring says it is
    for sandboxes "orphaned by an app-pod crash", but which cannot tell an
    orphan from a person who stopped typing — and a `rollout restart` kills
    every sandbox on every pod at once. Either way a turn that cached its handle
    on an earlier call is now holding a dead one.

    The FILE tools have recovered from this since #492: `_warm` probes on every
    op and rebuilds, and its own comment calls that probe "the RECOVERY
    trigger". `exec` had nothing — the exception went to the SDK, which showed
    the model `Error: <opaque base64 handle>` and told it to try again, which it
    did, against the same dead handle.

    ONE retry, and only for ``SandboxNotFound``:

    * **gone** — the sandbox does not exist any more, so whatever the command
      might have written INSIDE it is gone with it and a re-run starts from the
      same restored state. Clearing the cached handle is what makes the retry
      real: `ensure_sandbox` returns early while one is cached, so dropping it
      is what sends the wake hook back to converge on another pod's live sandbox
      or rebuild from the durable archive.

      Not free of doubt, and better said than glossed: one path that raises this
      is `stream closed before the final frame ⇒ the pod died mid-exec`, where
      the command HAD started. Its in-sandbox effects died with the sandbox, but
      one it had already pushed OUTSIDE — a git push, a POST — would happen
      twice. The alternative is what shipped before: the SDK telling the model to
      try again against a dead handle, which it does, repeatedly and with no
      rebuild in between. One controlled retry is the smaller exposure, not a
      zero one.
    * **busy** — deliberately NOT retried. The sandbox is ALIVE (`registry._alive`
      reads busy as alive on purpose) and a timed-out stream says nothing about
      what the far end did: the command may be running, or finished. Re-sending
      `rm -rf`, a `git push` or a POST would make this recovery the cause of the
      damage it exists to prevent. It propagates.
    """
    assert ctx.sandbox is not None
    handle = await ctx.ensure_sandbox()
    try:
        return await ctx.sandbox.exec(handle, cmd, on_output=on_output)
    except SandboxNotFound:
        _LOGGER.warning(
            "tools: sandbox for item %s was gone at exec — rebuilding and re-running once",
            ctx.investigation_id,
        )
        # `rebuild=True` rather than clearing the handle here: the context does
        # it inside its own wake lock, drops the "environment is prepared"
        # belief with it (the archive carries no `.venv/`), and reaches the hook
        # that makes the REGISTRY re-acquire — without which the local backend
        # hands back the same dead handle and this retry fails identically.
        fresh = await ctx.ensure_sandbox(rebuild=True)
        # Say so IN the stream before the re-run writes into it. On the
        # `stream closed mid-exec` path the sink has already received part of a
        # first run, and the retry streams a whole second one into the same
        # place — without this line the tool card shows a truncated output
        # welded to a complete one, with nothing marking where the first ended.
        # Cheap, and the alternative (a second sink, or buffering the retry) buys
        # a boundary the reader can already see once it is named.
        if on_output is not None:
            on_output(b"\n[sandbox was rebuilt; re-running the command]\n")
        return await ctx.sandbox.exec(fresh, cmd, on_output=on_output)


async def exec_impl(ctx: RunContextWrapper[AgentToolContext], cmd: list[str]) -> str:
    """Run a shell command inside the workspace sandbox.

    The command is killed if it runs too long overall, or goes too long without
    producing any output; you then get exit_code=124 along with whatever it had
    printed so far. So for anything long-running, print progress as you go, and
    prefer starting it in the background and polling over blocking on one call.

    This is also the only thing that wakes a cold sandbox: ensure_sandbox creates
    it and restores the snapshot into it, so any file writes the agent made while
    cold are present; from here on the sandbox IS the source of truth and the
    file tools route to it directly (no flush needed).

    If the workspace has a `pyproject.toml`, the packages it locks are already
    installed and importable — waking the sandbox syncs them. Add another with
    `uv add <package>`: it records the package in `pyproject.toml` and `uv.lock`,
    so it is still there the next time the environment is built.
    """
    if (denied := authorize_tool(ctx.context, "execute")) is not None:
        return denied
    assert ctx.context.sandbox is not None
    # Streams stdout live (when the runner wired a sink) so a long-running
    # command's output shows up in run history as it happens, and survives the
    # sandbox being reaped mid-turn — see `_exec_surviving_a_reap`.
    result = await _exec_surviving_a_reap(ctx.context, cmd, on_output=ctx.context.on_exec_output)
    note = _third_party_from_shell(ctx.context, cmd, result)
    return _exec_result_text(ctx.context, "exec", result, note=note)


#: Where a setting has to live to outlast the sandbox (docs/plan-host-persist-stamp.md
#: P10). What is installed is rebuilt and `~` starts empty, so
#: a setting put there works once and is gone after a restart. One constant, so
#: the live check (scripts/check_settings_survive_p10.py) measures exactly the
#: text that ships. Asked to point pnpm at a mirror "so it still applies next
#: time" (qwen3-14b, two rounds, 8 runs per arm): without it 2/8 kept it in the
#: project — 5 ran `pnpm config set`, which writes `~`, 1 set nothing; with it,
#: 8/8 wrote the project's `.npmrc`. That was the text before review rounds 2-3
#: corrected it (node_modules is not reinstalled at start; `git config` dropped):
#: on this text, one more round of 8 per arm gave 2/8 without it and 5/8 with it
#: (1 wrote `~`, 2 set nothing).
EXEC_SETTINGS_LAST = (
    "The workspace's files stay with it from one environment to the next; what "
    "is installed is rebuilt: the Python environment from the project's lock "
    "when the environment starts, `node_modules` when `pnpm install` runs, and "
    "`~` starts empty. So a setting that has to last goes in the project's own "
    "files: `.npmrc` beside `package.json`, `pyproject.toml` or `uv.toml`. "
    "Packages that have to last are added with "
    "`uv add` or `pnpm add`, which record them in the lock."
)
exec_impl.__doc__ = (exec_impl.__doc__ or "").rstrip() + "\n\n    " + EXEC_SETTINGS_LAST + "\n"


def _third_party_from_shell(
    actx: AgentToolContext, cmd: list[str], result: ExecResult
) -> str | None:
    """Why the shell could not reach a third-party tool, or None.

    The host makes those bundles readable by the tool group only
    (docs/plan-tool-identity-secrets.md), so a command that names one fails
    with the kernel's "Permission denied" — accurate, and no help: it reads
    like a broken install, and the natural next move is a retry or a chmod.
    Only a failure that names a third-party tool's mount AND was refused gets
    the sentence; anything else is the output speaking for itself."""
    if result.exit_code == 0:
        return None
    stderr = result.stderr.decode("utf-8", errors="replace")
    if "permission denied" not in stderr.lower():
        return None
    from ..tooling.registry import model_tool_name

    said = " ".join(cmd) + "\n" + stderr
    # Every bundle the host hides: the third-party tools, and anything else
    # mounted from the same store — an `{artifact: url}` view plugin is, and is
    # not in `packages` (the rule `registry._mounted_from_the_third_party_store`
    # applies to dispatch).
    calls_of = {
        p.name: [f"`{model_tool_name(p, c)}`" for c in p.commands]
        for p in actx.packages or ()
        if p.third_party
    }
    for name in [*calls_of, *(actx.sandbox_spec.tools or {})]:
        # The whole name: `.tools/erpnext` is not `erp`.
        if not re.search(rf"\.tools/{re.escape(name)}(?![\w.-])", said):
            continue
        calls = ", ".join(calls_of.get(name, ()))
        how = f" ({calls})" if calls else ""
        return (
            f"`{name}` is a third-party tool: it runs only through its tool call{how}, "
            "never from the shell — its files are not readable here, by design."
        )
    return None


def _exec_result_text(
    ctx: AgentToolContext, name: str, result: ExecResult, *, note: str | None = None
) -> str:
    """The cleaned, LLM-facing exec result — and, when it would differ,
    record the FULL display result (success-stderr kept) on the context so
    the runner can attach it to the ToolEnd (#62). Returns the cleaned form
    (what the model and `history_items` consume).

    `note` leads both forms, so the model and the tool card say the same thing
    and the display map stays keyed by what the model was given."""
    from .env_request import request_env_granted

    cap = ctx.exec_output_max_chars
    card = ctx.agent_config is not None and request_env_granted(ctx.agent_config, ctx.packages)
    cleaned = _format_exec(name, result, max_chars=cap, can_request_env=card)
    display = _format_exec(name, result, max_chars=cap, keep_stderr=True, can_request_env=card)
    if note:
        cleaned = f"{note}\n{cleaned}"
        display = f"{note}\n{display}"
    if display != cleaned:
        ctx.tool_displays[cleaned] = display
    return cleaned


@dataclasses.dataclass(frozen=True)
class _LineWindow:
    """A window of lines out of a text, `read_file`'s dialect: 1-based
    `first`/`last`, the joined `body` (char-capped), and the notices a
    truncation adds. `char_start` is where the window begins in the text — what
    a citation of the window points at."""

    body: str
    first: int
    last: int
    total: int
    char_start: int
    notices: list[str]

    def rendered(self) -> str:
        if not self.notices:
            return self.body
        return (
            f"{self.body}\n\n[truncated: {'; '.join(self.notices)} — use offset/limit to read more]"
        )


def _line_window(
    text: str, offset: int | None, limit: int | None, *, max_lines: int, max_chars: int
) -> _LineWindow:
    """ONE rule for "read a window of lines" — `read_file` (workspace files) and
    `read_lines` (knowledge-base documents) both render it, so a change to the
    windowing or the notices lands in both."""
    lines = text.split("\n")
    total = len(lines)
    start = max(0, (offset or 1) - 1)
    count = limit if limit is not None else max_lines
    window = lines[start : start + count]
    body = "\n".join(window)
    notices: list[str] = []
    end = start + len(window)
    if start > 0 or end < total:
        notices.append(f"showing lines {start + 1}-{end} of {total}")
    if len(body) > max_chars:
        body = body[:max_chars]
        notices.append(f"output capped at {max_chars} chars")
    char_start = sum(len(line) + 1 for line in lines[:start])
    return _LineWindow(body, start + 1, end, total, char_start, notices)


@dataclasses.dataclass(frozen=True)
class _KbScope:
    """What `folder` / `document` resolved to for a KB tool: the folder's doc
    ids (None = no folder) and the named document (None = no document)."""

    folder: frozenset[str] | None
    document: DocResolution | None


def _resolve_kb_scope(
    ctx: RunContextWrapper[AgentToolContext], *, folder: str | None, document: str | None
) -> _KbScope | str:
    """ONE rule for the scope arguments `kb_search` and `kb_grep` share — a
    string is a message for the model. #308 exclusions apply inside the
    resolvers, so a denied document reads as missing and an ambiguity never
    names one; an empty folder is a message, never a fallback to everything;
    a document outside the folder is refused rather than silently widened."""
    from ..kb.doc_resolve import resolve_document, resolve_folder

    if folder is None and document is None:
        return _KbScope(folder=None, document=None)  # nothing to resolve, no spec needed
    spec = ctx.context.spec
    assert spec is not None  # a KB context that scopes always wires spec
    denied = ctx.context.exclude_doc_ids
    folder_scope: frozenset[str] | None = None
    if folder is not None:
        folder_scope = resolve_folder(spec, ctx.context.collection_ids, folder, exclude=denied)
        if not folder_scope:
            return (
                f"No documents under folder {folder!r} in the current knowledge base — "
                "check the path as shown in the file tree (or search without `folder`)."
            )
    res: DocResolution | None = None
    if document is not None:
        res = resolve_document(spec, ctx.context.collection_ids, document, exclude=denied)
        if res.status == "not_found":
            return (
                f"No document matching {document!r} in the current knowledge base — "
                "check the filename (or search without a document filter first)."
            )
        if res.status == "ambiguous":
            opts = ", ".join(res.candidates)
            return f"{document!r} matches several files; pass the full path, one of: {opts}"
        if folder_scope is not None and res.doc_id not in folder_scope:
            return f"{document!r} is not under folder {folder!r} — drop one of the two."
    return _KbScope(folder=folder_scope, document=res)


async def read_file_impl(
    ctx: RunContextWrapper[AgentToolContext],
    path: str,
    offset: int | None = None,
    limit: int | None = None,
) -> str:
    """Read a file from the workspace. Returns a window of lines: `offset` is the
    1-based first line (default 1), `limit` the number of lines (default: the
    configured cap). A large file is truncated — by line count and by a total
    character budget — with a notice; page through it with `offset`/`limit`."""
    if (denied := authorize_tool(ctx.context, "read_content")) is not None:
        return denied
    fs, inv = _workspace(ctx)
    try:
        data = await fs.read(inv, path)
    except FileNotFound:
        return f"error: file not found: {rel_path(path)}"
    if limit is not None and limit < 1:
        # Same rule as read_lines: `lines[0:-1]` is not empty, so a limit below
        # 1 read n-1 lines with a notice instead of being refused.
        return f"nothing to read: limit must be at least 1 (got {limit})."

    window = _line_window(
        data.decode("utf-8", errors="replace"),
        offset,
        limit,
        max_lines=ctx.context.read_file_max_lines,
        max_chars=ctx.context.read_file_max_chars,
    )
    return window.rendered()


async def read_image_impl(
    ctx: RunContextWrapper[AgentToolContext],
    path: str,
    question: str | None = None,
) -> str | ToolOutputImage:
    """Look at an image file in the workspace (screenshot, chart, photo, or
    diagram) and reason about it.

    Use this for images — `read_file` returns raw bytes for these and is
    useless. `path` is the workspace path to the image. `question` optionally
    focuses the read (e.g. "what error is in this screenshot?"); omit it for a
    full description of everything visible.
    """
    if (denied := authorize_tool(ctx.context, "read_content")) is not None:
        return denied
    ac = ctx.context.agent_config
    # When the MAIN agent is itself a VLM, it reads the pixels directly (below);
    # a text-only main model instead needs the separate `kb.vlm_llm` describer to
    # turn the image into words — and can't read images at all without one.
    vision = ac is not None and ac.vision
    describer = ctx.context.describer
    if not vision and describer is None:
        return (
            "error: image reading is not available — this deployment has no "
            "vision model configured. Do not retry."
        )
    fs, inv = _workspace(ctx)
    try:
        data = await fs.read(inv, path)
    except FileNotFound:
        return f"error: file not found: {rel_path(path)}"

    mime = magic.from_buffer(data, mime=True)
    if not mime.startswith("image/"):
        return f"error: not an image file: {rel_path(path)} (detected {mime})"

    if vision:
        # Hand the raw image straight to the vision-capable main model: it sees
        # the pixels itself — no main→VLM→main round-trip, no lossy image→text
        # step. The SDK renders a `ToolOutputImage` as an `input_image` part in
        # the tool-result message (the LiteLLM path preserves non-text tool
        # output), and `question` is already in the model's own context.
        b64 = base64.b64encode(data).decode("ascii")
        return ToolOutputImage(image_url=f"data:{mime};base64,{b64}")

    assert describer is not None  # the text-only path is guarded above
    sink = ctx.context.on_exec_output
    on_chunk = (lambda t, _r: sink(t.encode("utf-8"))) if sink is not None else None
    # The describer is a synchronous HTTP stream. Called here directly it held
    # the event loop for the whole VLM round-trip — on a slow model and a big
    # screenshot, longer than the liveness probe's patience, and kubelet killed
    # the pod. Off the loop; the sink is thread-safe (`_tool_log_emitter`).
    if question:
        out = await asyncio.to_thread(
            describer.answer, data, mime, question=question, on_chunk=on_chunk
        )
    else:
        out = await asyncio.to_thread(describer.describe, data, mime, on_chunk=on_chunk)
    return _truncate_middle(out, ctx.context.read_file_max_chars)


async def show_file_impl(
    ctx: RunContextWrapper[AgentToolContext],
    path: str | None = None,
    caption: str | None = None,
    layout: PaneLayout | None = None,
) -> str:
    """Show a file from the workspace to the user, in the chat.

    Use this for any file the user will want to look at — a chart you plotted, a
    report you wrote, a spreadsheet, a PDF, a screenshot. An image appears in the
    conversation directly; any other file appears as a card the user can open.

    `path` is the workspace path to the file. `caption` is a short line saying
    what the user is looking at ("monthly revenue trend") — include it whenever
    the filename alone would not tell them.

    To show several files together as one arrangement, give `layout`
    instead of `path`: a `split` pane divides into `a` and `b` (`dir` `row` =
    side by side, `col` = stacked; `ratio` is `a`'s share), and each `leaf`
    pane shows one file by `path`. The user gets one card that opens them all
    in split panes.

    To show a workflow execution — its steps, their status and results — give
    `path` as its id (it starts with `workflow-run:`). The user gets a card that
    opens it.

    Call it once per file — or once per layout — as soon as the files exist,
    then carry on.
    """
    if (denied := authorize_tool(ctx.context, "read_content")) is not None:
        return denied
    fs, inv = _workspace(ctx)
    if layout is not None:
        if path is not None:
            return PATH_OR_LAYOUT
        return await _show_layout(ctx.context, fs, inv, layout, caption)
    if path is None:
        return PATH_OR_LAYOUT
    from ..workflow.run import EXECUTION_PATH_PREFIX

    if path.startswith(EXECUTION_PATH_PREFIX):
        return _show_execution(ctx.context, inv, path, caption)
    shown = await describe_for_display(fs, inv, path)
    if not shown:
        # Declare nothing on failure: the FE renders whatever is declared, so an
        # unresolvable path must not travel.
        return (
            f"error: file not found: {rel_path(path)} — nothing was shown. "
            f"Check the path (list_files) and call show_file again."
        )
    # #847/#848 P9: a view plugin checks its own view before it is shown.
    verdict = await _check_plugin_view(ctx.context, fs, inv, path)
    if verdict is not None and verdict.startswith("error:"):
        return verdict  # declares nothing, like an unresolvable path
    if caption:
        shown["caption"] = caption
    # A sentence, not JSON: this is what the model reads back, and being told the
    # file is visible is what stops it narrating the contents next.
    said = f"{rel_path(path)} is now displayed in the chat — the user can see it."
    if verdict:
        said += f" {verdict}"
    return declare_shown_files(said, [shown])


def _show_execution(actx: AgentToolContext, inv: str, path: str, caption: str | None) -> str:
    """plan-workflow-out-of-chat D8: a card for one of THIS workspace's workflow
    executions; the FE opens it as the execution's tab. Another workspace's run,
    or one that does not exist, declares nothing."""
    from ..workflow.run import EXECUTION_MIME, EXECUTION_PATH_PREFIX, WorkflowRun

    run_id = path  # an execution's path is its run's id (`workflow-run:<uuid>`)
    run = None
    if actx.spec is not None and len(run_id) > len(EXECUTION_PATH_PREFIX):
        with contextlib.suppress(ResourceIDNotFoundError):
            run = actx.spec.get_resource_manager(WorkflowRun).get(run_id).data
    if not isinstance(run, WorkflowRun) or run.item_id != inv:
        return f"error: no workflow execution {run_id!r} in this workspace — nothing was shown."
    shown: dict[str, Any] = {"path": path, "mime": EXECUTION_MIME, "size": 0}
    if caption:
        shown["caption"] = caption
    return declare_shown_files(
        "The workflow execution is now displayed in the chat — the user can see it.", [shown]
    )


def _backend_has_no_tools(sandbox: object) -> bool:
    """`sandbox.kind: docker` mounts no `/.tools`, so no plugin command can run."""
    from ..sandbox.docker import DockerSandbox

    return isinstance(sandbox, DockerSandbox)


def _parse_view_kind(text: str) -> tuple[str | None, str | None]:
    """`(kind, parse error)` of a `*.ai.yaml` — the kind from the document when it
    parses, else from its top-level `view:` line (quotes and a trailing comment
    stripped), so an unparseable file still says whose view it claims to be."""
    try:
        doc = yaml.safe_load(text)
    except Exception as e:  # noqa: BLE001 — YAMLError, and RecursionError on deep nesting
        line = next((ln for ln in text.splitlines() if ln.startswith("view:")), "")
        kind = line.partition(":")[2].split(" #")[0].strip().strip("'\"")
        return (kind or None), str(e) or type(e).__name__
    kind = doc.get("view") if isinstance(doc, dict) else None
    return (kind if isinstance(kind, str) else None), None


async def _check_plugin_view(actx: AgentToolContext, fs: Any, inv: str, path: str) -> str | None:
    """#847/#848 P9: `None` to show as-is, an `error: …` line to refuse, or a
    sentence to append (the plugin's one-line summary, or why it could not check).

    Only a `*.ai.yaml` whose `view:` is an installed plugin's kind is touched —
    built-in kinds and every other file are unchanged. Such a file must parse;
    if the plugin declares `validate`, its command runs in the item's sandbox
    first, and a non-zero exit is the refusal. When the check cannot RUN — no
    tools on this backend, an app tool owns the name, the launcher is not in
    this sandbox — the view is shown and the reply says so: that fault is the
    deployment's, and refusing would send the agent to "fix" a correct file."""
    from ..apps.shared_skills import PLUGIN_KINDS

    if not PLUGIN_KINDS or not rel_path(path).endswith(".ai.yaml"):
        return None
    try:
        text = (await fs.read(inv, path)).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 — the file was just described; showing beats a new failure
        _LOGGER.warning("show_file: could not re-read %s for its plugin check", path, exc_info=True)
        return None
    kind, parse_error = await asyncio.to_thread(_parse_view_kind, text)
    if kind is None or kind not in PLUGIN_KINDS:
        return None
    if parse_error is not None:
        return (
            f"error: {rel_path(path)} does not parse as YAML ({parse_error}) — nothing was "
            "shown. Fix the file and call show_file again."
        )
    plugin, validates = PLUGIN_KINDS[kind]
    if not validates or actx.sandbox is None:
        return None

    def cannot(why: str) -> str:
        return f"(view plugin {plugin!r} could not check this view: {why})"

    if _backend_has_no_tools(actx.sandbox):
        return cannot("this sandbox backend runs no plugin commands")
    if any(p.name == plugin for p in actx.packages or ()):
        return cannot(f"an app tool is also called {plugin!r}")
    from ..tooling.registry import PackageInfo, exec_package_command

    pkg = PackageInfo(name=plugin, install_dir=f"../.tools/{plugin}", commands=())
    args = json.dumps({"path": rel_path(path)})
    try:
        handle = await actx.ensure_sandbox(prepare_env=False)
        result = await exec_package_command(actx, handle, pkg, "validate", args)
    except Exception as e:  # noqa: BLE001 — a check that cannot RUN is not a verdict on the file
        _LOGGER.warning("show_file: plugin %s validate could not run", plugin, exc_info=True)
        return cannot(f"its sandbox could not run the check ({e})")
    out = result.stdout.decode("utf-8", "replace").strip()
    err = result.stderr.decode("utf-8", "replace").strip()
    if result.exit_code == 127 and f".tools/{plugin}/launch" in err:
        return cannot("its sandbox commands are not installed in this sandbox")
    if result.exit_code != 0:
        why = err or out or f"exit {result.exit_code}"
        return (
            f"error: view plugin {plugin!r} refused {rel_path(path)} — nothing was shown:\n"
            f"{why}\nFix the file and call show_file again."
        )
    return out.splitlines()[0] if out else None


async def _show_layout(
    actx: AgentToolContext,
    fs: WorkspaceFiles,
    workspace_id: str,
    layout: PaneLayout,
    caption: str | None,
) -> str:
    """`show_file(layout=…)`: every leaf resolved — and every plugin view
    validated (#854 P9) — the way a single `path` is, and one failure declares
    nothing: a card with an empty or broken pane is the card the single-path
    rule already refuses to draw."""
    try:
        tree = layout_tree(layout)
    except LayoutError as e:
        return f"error: layout {e} — nothing was shown."
    paths = layout_paths(tree)
    shown: list[dict[str, Any]] = []
    verdicts: list[str] = []
    for p in paths:
        entry = await describe_for_display(fs, workspace_id, p)
        if not entry:
            return (
                f"error: file not found: {rel_path(p)} — nothing was shown. "
                f"Check the path (list_files) and call show_file again."
            )
        verdict = await _check_plugin_view(actx, fs, workspace_id, p)
        if verdict is not None and verdict.startswith("error:"):
            return verdict
        if verdict:
            verdicts.append(f"{rel_path(p)}: {verdict}")
        shown.append(entry)
    listed = ", ".join(rel_path(p) for p in paths)
    said = (
        f"A layout of {len(paths)} files ({listed}) is now displayed in the chat as one "
        f"card — the user can open it."
    )
    if verdicts:
        said += " " + "; ".join(verdicts)
    return declare_shown_files(
        said,
        shown,
        layout=tree,
        caption=caption,
    )


async def make_deck_impl(
    ctx: RunContextWrapper[AgentToolContext],
    goal: str,
    audience: str | None = None,
    source: list[str] | None = None,
    notes: str | None = None,
    style: str | None = None,
    length: str | None = None,
    out_path: str = "./deck.pptx",
) -> str:
    """Build a visually designed PowerPoint deck (`.pptx`) and write it to the
    workspace. Hand off the high-level intent — a specialist sub-agent plans the
    slides, writes the layout code, renders it, looks at the result, and fixes
    any visual problems before returning. Use this for any "make slides / a deck
    / a presentation / a one-pager" request; do NOT hand-write pptx code yourself.

    - `goal`: what the deck must convey and what it's for (be specific).
    - `audience`: who it's for (e.g. "process engineers", "executives") — optional.
    - `source`: workspace file paths to base the deck on (a report `.md`, a CSV,
      chart `.png`s). Their text is read in; images are used as figures. Optional.
    - `notes` / `style` / `length`: extra guidance — key points, brand/tone,
      "one-pager" vs "full deck". All optional.
    - `out_path`: where to write it (default `deck.pptx`).

    Returns the path written plus a short note, or an `error:` line if the deck
    tool isn't configured. Building runs several render+review passes, so it
    takes a while; its progress streams as it works.
    """
    # Read from the table, not copied out of it: the impl and `TOOL_VERBS` are
    # the refusal and the ceiling for one tool, and two spellings of one rule are
    # a rule that will disagree with itself.
    for verb in TOOL_VERBS["make_deck"]:
        if (denied := authorize_tool(ctx.context, verb)) is not None:
            return denied
    from .deck.tool import run_make_deck

    fs, inv = _workspace(ctx)
    sink = ctx.context.on_exec_output

    async def write_text(path: str, content: str) -> None:
        await fs.write(inv, path, content.encode("utf-8"))

    async def read_bytes(path: str) -> bytes:
        return await fs.read(inv, path)

    async def list_dir(prefix: str) -> list[str]:
        return await fs.ls(inv, prefix)

    async def exec_run(cmd: list[str]) -> tuple[int, str]:
        # Same recovery as the exec tool: a deck build is long enough to outlive
        # the sandbox it started in.
        result = await _exec_surviving_a_reap(ctx.context, cmd, on_output=sink)
        return result.exit_code, (result.stdout + result.stderr).decode("utf-8", errors="replace")

    progress = (lambda text: sink(text.encode("utf-8"))) if sink is not None else None
    return await run_make_deck(
        vlm=ctx.context.deck_vlm,
        write_text=write_text,
        read_bytes=read_bytes,
        list_dir=list_dir,
        exec_run=exec_run,
        progress=progress,
        goal=goal,
        audience=audience,
        source=source,
        notes=notes,
        style=style,
        length=length,
        # Relative — this string is interpolated into the JS the deck sub-agent
        # writes (`pptx.writeFile({fileName: …})`) and passed to the render
        # script, both of which run as real processes whose `/` is the SYSTEM
        # root. A rooted out_path would write the deck outside the workspace.
        out_path=rel_path(out_path).removeprefix("./") or "deck.pptx",
    )


def _guard_workspace_full(impl: Callable[..., Any]) -> Callable[..., Any]:
    """Wrap a tool impl so a full workspace reaches the model as instructions.

    Applied once where tools are built rather than at each write, so it covers
    every tool that can reach the store — `write_file` and `edit_file`, but
    equally `make_deck`, `save_skill`, `infer_modules`, `create_entity`, and
    whatever is added next. Left to individual `try`/`except`s this was already
    wrong for four of them: `WorkspaceFull` reached the SDK's default handler,
    the model was told only "an error occurred", and it retried the same write.

    Not every impl is a coroutine — `kb_search`, `lookup_glossary`,
    `resolve_collection` and the context-card pair are plain functions — so the
    wrapper has to preserve each one's calling convention. Wrapping a sync impl
    in an `async def` would hand `function_tool` a coroutine where it expects a
    value and break tools that never touch the workspace at all."""
    if inspect.iscoroutinefunction(impl):

        @functools.wraps(impl)
        async def _guarded_async(*args: Any, **kwargs: Any) -> Any:
            try:
                return await impl(*args, **kwargs)
            except WorkspaceFull as exc:
                return _workspace_full_msg(exc)
            except UserDiskFull as exc:
                return _user_disk_full_msg(exc)
            except ReadOnlyPath as exc:
                return _readonly_msg(exc)

        return _guarded_async

    @functools.wraps(impl)
    def _guarded_sync(*args: Any, **kwargs: Any) -> Any:
        try:
            return impl(*args, **kwargs)
        except WorkspaceFull as exc:
            return _workspace_full_msg(exc)
        except UserDiskFull as exc:
            return _user_disk_full_msg(exc)
        except ReadOnlyPath as exc:
            return _readonly_msg(exc)

    return _guarded_sync


def _readonly_msg(exc: ReadOnlyPath) -> str:
    """docs/plan-ai-reads-docs.md P1: what the agent is told when it writes into
    a readonly skill's copy. It names why (the copy follows what the platform
    ships) and what to do instead, or a model retries the write or tries
    edit_file, delete_file and a move in turn."""
    return (
        f"error: {rel_path(exc.path)} is part of a readonly skill: reference the platform "
        "keeps in step with what it ships, so it cannot be changed. Write what you need "
        "somewhere else in the workspace."
    )


def _workspace_full_msg(exc: WorkspaceFull) -> str:
    """#538: what the agent is told when a write is refused for space. The agent
    can't make more room appear, so the message names the ONE action that helps
    and the tool that does it — otherwise a model retries the same write, or
    invents a workaround like writing somewhere else."""
    # No delta in the sentence. `attempted` is the request's own size for a blind
    # write, the growth for `ensure_room_for`, and the whole body for an upload —
    # so "N MORE bytes" was false for two of the three, and stating it as a delta
    # let the reader subtract it from what they sent to learn the size of a file
    # they may not read.
    return (
        f"error: the workspace is full ({exc.used} of {exc.quota} bytes used) and this "
        f"write does not fit. Delete files that are no longer needed with delete_file, "
        f"then retry. Tell the user what you deleted, or ask them which files they "
        f"want to keep."
    )


def _user_disk_full_msg(exc: UserDiskFull) -> str:
    """The OWNER's personal total, told without naming them.

    `UserDiskFull` is not a `WorkspaceFull`, so it escaped the guard entirely and
    reached the model through the SDK's default handler as `str(error)` — which
    is `"<owner> is out of space: <used> of <quota> bytes used across their
    workspaces"`. A collaborator holding `edit_content` and nothing else learned
    the owner's id, their cap, and their usage across items they cannot read at
    all. `api/turn_gate.py` refuses the same disclosure on the HTTP side (it
    returns the numbers and deliberately omits `owner`, because `owner` is a
    field anyone with write access can point at somebody else), so this matches
    the route rather than inventing a second policy.

    The remedy differs from a full workspace on purpose: the space may have to
    come from a different item, which this agent may not be able to reach."""
    return (
        f"error: the owner of this workspace is out of space ({exc.used} of {exc.quota} bytes "
        f"used in total) and this write does not fit. Deleting files here may not be enough: "
        f"tell the user, because the space may have to come from another of their workspaces."
    )


def _conflict_echo(ctx: RunContextWrapper[AgentToolContext], path: str, current: str) -> str | None:
    """The current content a rejected write/edit hands back so the agent can
    retry — capped like any other tool output.

    The echo exists to make the retry possible, so cutting it costs something
    real: `old_string` has to match EXACTLY, and a truncated echo can't be
    copied from. That's why the marker names the way back (`read_file` with
    offset/limit) instead of leaving the agent to guess why its next edit also
    failed. Uncapped it was the widest hole in the toolset — the size of the
    echo is whatever the user uploaded, and a missed match on a big file is an
    everyday event."""
    # `None` when the speaker may not read: the echo IS a read. `fs.create` hands
    # back the existing bytes when the path is taken, and `fs.edit` hands back the
    # whole file when `old_string` misses — writing nothing. So
    # `edit_file(path, old_string="zzz-nope", new_string="")` was a pure read
    # primitive for a speaker holding `edit_content` and NOT `read_content`, a
    # combination the share dialog's per-verb Custom mode can produce, on a tool
    # every App grants.
    #
    # It is NOT the only read channel these two had, and calling the rest
    # "one bit per call, accepted" was wrong twice over: an agent walks bits into
    # whole files (28 `edit_file(path, X, X)` calls recovered a secret digit by
    # digit), and that probe is not even non-destructive on a file that is not
    # valid UTF-8. `edit_file` is gated on `read_content` for that reason and no
    # longer reaches this branch without it. `write_file`'s "already exists" is
    # the residual, named in `tool_authz`'s docstring: it is free, but it cannot
    # be walked — the tool has nothing else to say about a file that is there.
    #
    # Gated HERE rather than by widening `TOOL_VERBS`: the verb is exercised
    # CONDITIONALLY — only on the conflict branch — so demanding `read_content`
    # up front would refuse an add-only collaborator every ordinary write, for a
    # path that leaks nothing. The rejection still happens, and still says what
    # went wrong; what it stops saying is the content.
    if authorize_tool(ctx.context, "read_content") is not None:
        return None
    return truncate_middle(
        current,
        ctx.context.exec_output_max_chars,
        hint=(
            f"this echo is partial — read_file {rel_path(path)} (offset/limit) to see the exact "
            "text you need `old_string` to match"
        ),
    )


async def write_file_impl(ctx: RunContextWrapper[AgentToolContext], path: str, content: str) -> str:
    """Create a NEW file. This never overwrites: if the file already exists it
    is rejected and the current content is returned — use `edit_file` to change
    an existing file (so you always state what you expect to replace). This is
    what stops blind writes."""
    if (denied := authorize_tool(ctx.context, "edit_content")) is not None:
        return denied
    fs, inv = _workspace(ctx)
    current = await fs.create(inv, path, content.encode("utf-8"))
    if current is None:
        # A NEW schedules file: every row in it is this turn's (plan-schedule-run-as G2).
        await _credit_schedules(ctx, inv, path, before=None, after=content)
        await _workflow_written(ctx, inv, path, content.encode("utf-8"))
    # Every confirmation and every rejection below names the file RELATIVELY
    # (#549), like `list_files` does. Echoing the argument verbatim taught the
    # opposite: an agent that guessed `/notes.md` had that guess confirmed by a
    # successful write, then took it to `exec`, where `/` is the system root.
    # Input stays permissive — this is about what the tools teach.
    if current is None:
        return f"wrote {len(content)} bytes to {rel_path(path)}"
    echo = _conflict_echo(ctx, path, current.decode("utf-8", errors="replace"))
    if echo is None:
        # No "Current content:" over a withheld echo — that reads as "the file is
        # empty" — and no "delete it first": the one recovery still open to this
        # speaker would destroy a file they are not allowed to see.
        return (
            f"error: {rel_path(path)} already exists and you do not have permission to see "
            f"its contents, so you cannot edit it either. Tell the user."
        )
    return (
        f"error: {rel_path(path)} already exists — use edit_file to modify it (or delete "
        f"it first). Current content:\n{echo}"
    )


async def edit_file_impl(
    ctx: RunContextWrapper[AgentToolContext], path: str, old_string: str, new_string: str
) -> str:
    """Edit an existing file by replacing `old_string` with `new_string`.
    `old_string` must match the current file content **exactly and uniquely**
    (include enough surrounding context). If it isn't found or matches more than
    once — including because someone else changed the file since you read it —
    the edit is rejected and the current content is returned, so re-read it and
    try again. To rewrite a whole file, pass its entire current content as
    `old_string`."""
    for verb in TOOL_VERBS["edit_file"]:
        if (denied := authorize_tool(ctx.context, verb)) is not None:
            return denied
    fs, inv = _workspace(ctx)
    before = await _schedules_before(ctx, inv, path)
    workflow_before = await _workflow_before(ctx, inv, path)
    current = await fs.edit(inv, path, old_string, new_string)
    if current is None:
        if before is not None:
            # The edit LANDED: a failed read-back only means nobody is credited.
            try:
                after = (await fs.read(inv, path)).decode("utf-8", "replace")
            except Exception:  # noqa: BLE001 — only crediting depends on it
                _LOGGER.exception("schedules: could not read back %s", path)
            else:
                await _credit_schedules(ctx, inv, path, before=before, after=after)
        # What this edit wrote, if the file still read as it did just before:
        # changed in between, the digest will not match the live file and
        # nothing moves (`workflow_written`).
        written = (
            workflow_before.replace(old_string, new_string, 1).encode("utf-8")
            if workflow_before is not None
            else None
        )
        await _workflow_written(ctx, inv, path, written)
        return f"edited {rel_path(path)}"
    # This impl required `read_content` above, so `_conflict_echo` normally
    # cannot refuse — but "normally" is not "never": `authorize_tool` re-reads
    # the item on every call, and `fs.edit` above is a real suspension, so a
    # `change_permission` landing inside it flips the answer. An `assert` would
    # then reach the model as "an error occurred" (and `python -O` strips the
    # walrus with it, leaving `echo` unbound on the everyday conflict path).
    # A revoked reader gets the refusal, not a crash.
    echo = _conflict_echo(ctx, path, current)
    if echo is None:
        return f"error: the edit to {rel_path(path)} did not apply, and you may no longer read it."
    return (
        f"error: could not apply the edit to {rel_path(path)} — `old_string` was not found "
        f"exactly once (the file may have changed). Current content:\n{echo}"
    )


async def _schedules_before(
    ctx: RunContextWrapper[AgentToolContext], inv: str, path: str
) -> str | None:
    """A schedules file as it is before this turn changes it — None when the
    path is not one, nothing will credit the change, or it cannot be read (the
    write still goes ahead; it just credits nobody — review round 2)."""
    from ..api.schedule_index import is_schedule_file

    if ctx.context.schedule_authorship is None or not is_schedule_file(abs_path(path)):
        return None
    try:
        fs, _ = _workspace(ctx)
        return (await fs.read(inv, path)).decode("utf-8", "replace")
    except FileNotFound:
        return None
    except Exception:  # noqa: BLE001 — only crediting depends on it
        _LOGGER.exception("schedules: could not read %s before changing it", path)
        return None


async def _credit_schedules(
    ctx: RunContextWrapper[AgentToolContext], inv: str, path: str, *, before: str | None, after: str
) -> None:
    """The rows a write ADDS to a schedules file run as the person this turn
    acts for — `save_schedules`, `write_file` and `edit_file` alike: the agent
    can only write a PAGE's schedules with the last two (plan-schedule-run-as
    G2; review round 1, conformance 1)."""
    from ..api.schedule_index import is_schedule_file

    authorship = ctx.context.schedule_authorship
    if authorship is None or not is_schedule_file(abs_path(path)):
        return
    await authorship.credit(
        inv, abs_path(path), before=before, after=after, author=ctx.context.acting_for
    )


async def _workflow_written(
    ctx: RunContextWrapper[AgentToolContext], inv: str, path: str, written: bytes | None
) -> None:
    """A workflow this turn just wrote as ``written`` — with `save_workflow`,
    `write_file` or `edit_file` — hands the schedules running it to the person
    the turn acts for (`plan-seam-token-refresh` W1).

    Only a CHAT turn its person just sent (`in_chat`, the ``interactive``
    lane — kept by a peer's re-run of that same message): they asked for the
    change in their own thread. A workflow step or a schedule's run acts for its
    binder with nobody there — a scheduled run rewriting its own workflow would
    otherwise renew its binder's consent to a body they never saw (review round
    1, defect F1) — and so does a goal round, a chat turn the platform starts
    on its own (round 2). Those are doors that do not know who wrote it, and the
    sweep drops the binding as before. So is a write whose bytes are unknown
    (``None``)."""
    from ..workflow.workspace_store import workflow_id_of

    authorship = ctx.context.schedule_authorship
    workflow_id = workflow_id_of(abs_path(path))
    present = ctx.context.in_chat and ctx.context.call_lane == "interactive"
    if authorship is None or workflow_id is None or written is None or not present:
        return
    await authorship.workflow_written(
        inv, workflow_id, author=ctx.context.acting_for, written=written
    )


async def _workflow_before(
    ctx: RunContextWrapper[AgentToolContext], inv: str, path: str
) -> str | None:
    """A workflow file as it is before `edit_file` changes it — what the edit's
    result is computed from, so the hook is handed the bytes THIS edit wrote.
    None when the path is not a workflow, nothing would follow it, or it cannot
    be read (the edit still goes ahead; nothing moves)."""
    from ..workflow.workspace_store import workflow_id_of

    if ctx.context.schedule_authorship is None or workflow_id_of(abs_path(path)) is None:
        return None
    try:
        fs, _ = _workspace(ctx)
        return (await fs.read(inv, path)).decode("utf-8", "replace")
    except Exception:  # noqa: BLE001 — only following the workflow depends on it
        _LOGGER.warning("workflows: could not read %s before editing it", path, exc_info=True)
        return None


def _capped_listing(entries: list[str], cap: int, *, offset: int = 1, noun: str, hint: str) -> str:
    """Render the window of `entries` starting at 1-based `offset`, one per
    line, stopping at `cap` characters and saying how many there were in total.

    A listing tool's answer is as big as whatever it is listing, so it needs a
    ceiling of its own — and a cut listing has to SAY it was cut, with the true
    count and the offset that resumes it. An agent that silently receives half
    a directory believes it has seen the whole thing and reasons from an
    absence that isn't real; an agent that is told it saw half, with no way to
    ask for the other half, is merely stuck."""
    start = max(offset, 1) - 1
    window = entries[start:]
    kept: list[str] = []
    used = 0
    for entry in window:
        used += len(entry) + 1
        # Always keep one: a notice with no entry at all teaches the agent
        # nothing and leaves it nothing to narrow with.
        if used > cap and kept:
            break
        kept.append(entry)
    if start == 0 and len(kept) == len(entries):
        return "\n".join(entries)
    shown_to = start + len(kept)
    more = (
        f"pass offset={shown_to + 1} to continue, or {hint}"
        if shown_to < len(entries)
        else "this is the end of the listing"
    )
    return "\n".join(
        [*kept, f"\n[{noun} {start + 1}-{shown_to} of {len(entries)} — {more}]"],
    )


async def list_files_impl(
    ctx: RunContextWrapper[AgentToolContext], prefix: str = "", offset: int = 1
) -> str:
    """List ONE level of the workspace — like `ls`, not like `find`. Returns the
    sub-directories there (each shown with a trailing `/`) followed by the files;
    pass a sub-directory back in to look inside it. `prefix` defaults to the
    workspace root, and also accepts a file (lists just that file) or the start
    of a name (lists what begins with it). Paths come back relative to the
    workspace root (`notes.txt`, `data/`), which is the form the other file
    tools and `exec` both take. A long listing is cut with a notice — pass
    `offset` to read on from there. Use this instead of `exec(["ls", ...])`."""
    if (denied := authorize_tool(ctx.context, "read_content")) is not None:
        return denied
    fs, inv = _workspace(ctx)
    files, dirs = await fs.list_dir(inv, prefix)
    if not files and not dirs:
        return f"no files under {_shown_prefix(prefix)}"
    # Directories first: they are how the agent gets to everything not shown, so
    # a cut that removes them turns a big directory into a dead end. And every
    # path an agent SEES is relative (#549) — the store's `/x` key is the system
    # root once it reaches `exec`, and a listing is the strongest evidence the
    # model has about what a path here looks like.
    return _capped_listing(
        [rel_path(p) for p in (*dirs, *files)],
        ctx.context.exec_output_max_chars,
        offset=offset,
        noun="entries",
        hint="list a sub-directory",
    )


def _shown_prefix(prefix: str) -> str:
    """The path `list_files` was asked about, in the form the agent should use —
    so an empty listing names something it can act on, in the one path dialect
    that works everywhere (#549)."""
    from ..files.facade import _dir_key

    key = _dir_key(prefix)
    return f"{rel_path(key)}/" if key else "the workspace root"


async def exists_impl(ctx: RunContextWrapper[AgentToolContext], path: str) -> bool | str:
    """Check whether a file exists in the workspace file store."""
    # `bool | str` so a refusal can SAY so. Returning `False` to a speaker who
    # may not read would be a lie in the direction that matters — "that file is
    # not there" is a claim about the workspace, and the agent repeats it to the
    # person as fact. It is also why this tool went ungated for so long: a
    # `-> bool` signature has nowhere to put a reason.
    if (denied := authorize_tool(ctx.context, "read_content")) is not None:
        return denied
    fs, inv = _workspace(ctx)
    return await fs.exists(inv, path)


async def delete_file_impl(ctx: RunContextWrapper[AgentToolContext], path: str) -> str:
    """Delete a file from the workspace file store."""
    if (denied := authorize_tool(ctx.context, "edit_content")) is not None:
        return denied
    fs, inv = _workspace(ctx)
    try:
        await fs.delete(inv, path)
    except FileNotFound:
        return f"error: file not found: {rel_path(path)}"
    return f"deleted {rel_path(path)}"


# ── wiki agent tools (#50) ───────────────────────────────────────────


async def search_wiki_impl(ctx: RunContextWrapper[AgentToolContext], query: str) -> str:
    """Search the wiki pages for `query` (case-insensitive substring) and
    return matching lines as ``path:line: text`` — Karpathy's grep over the
    wiki, sandbox-free (in-process over the FileStore). Use it to find which
    existing pages mention a term before updating them, or to locate the
    pages relevant to a question."""
    for verb in TOOL_VERBS["search_wiki"]:
        if (denied := authorize_tool(ctx.context, verb)) is not None:
            return denied
    from ..api.search import InvalidQuery, compile_query, search_text

    files = ctx.context.files
    if files is None:
        return "error: no wiki is available in this context."
    # #506: the collections to grep. The interactive kb_chat agent spans SEVERAL
    # collections (`collection_ids`, with no single `investigation_id`), so grep each
    # one's wiki store (WikiFileStore keys pages per collection) and merge. The wiki
    # maintainer / reader keep their single-collection scope (`investigation_id`,
    # `collection_ids` empty) — unchanged behaviour.
    inv = ctx.context.investigation_id
    scopes = list(ctx.context.collection_ids) or ([inv] if inv is not None else [])

    # #506: enforce the per-turn wiki-search budget (symmetric to kb_search's).
    # `None` ⇒ unlimited, so the wiki maintainer/reader are unaffected; a capped
    # ask_knowledge_base sub-agent stops grepping once spent and is steered to
    # answer from the wiki content it already found.
    budget = ctx.context.wiki_search_budget
    if budget.exhausted:
        if budget.max_calls == 0:
            return (
                "No wiki searches are allowed for this reply. Answer now from the "
                "wiki content and context you already have; do not call search_wiki."
            )
        cap = budget.max_calls
        return (
            f"Wiki search budget exhausted for this reply ({cap} of {cap} used). "
            "Answer now using the wiki content already found; do not call search_wiki again."
        )

    try:
        pattern = compile_query(query)
    except InvalidQuery as exc:
        return f"error: invalid search {query!r}: {exc}"
    hits: list[str] = []
    multi = len(scopes) > 1  # disambiguate hits by collection only when >1 is grepped
    for cid in scopes:
        for path in sorted(await files.ls(cid)):
            try:
                data = await files.read(cid, path)
            except FileNotFound:
                continue
            try:
                text = data.decode("utf-8")
            except UnicodeDecodeError:
                continue
            for m in search_text(text, pattern):
                # Same dialect as `list_files`: relative to the wiki root, so a
                # path the agent reads here can be passed straight to read_file.
                rel = rel_path(path)
                where = f"{cid}/{rel}" if multi else rel
                hits.append(f"{where}:{m.line}: {m.text}")

    budget.used += 1  # every completed grep costs one unit, even a no-match

    if not hits:
        result = f"no wiki pages match {query!r}"
    else:
        body = "\n".join(hits)
        cap = ctx.context.exec_output_max_chars
        result = _truncate_middle(body, cap) if len(body) > cap else body

    if budget.max_calls is not None:
        result += (
            f"\n\n(Wiki search budget: {budget.used} of {budget.max_calls} used, "
            f"{budget.remaining} left. Only search again for a genuinely different term.)"
        )
    return result


async def read_new_source_impl(ctx: RunContextWrapper[AgentToolContext]) -> str:
    """Read the source document that triggered this wiki-maintenance run —
    the new/changed material to fold into the wiki."""
    src = ctx.context.wiki_new_source
    if not src:
        return "error: no new source for this run"
    cap = ctx.context.exec_output_max_chars
    return _truncate_middle(src, cap) if len(src) > cap else src


async def list_sources_impl(
    ctx: RunContextWrapper[AgentToolContext], prefix: str = "", offset: int = 1
) -> str:
    """List the collection's raw source documents (read-only) so you can re-read
    or cross-reference any of them while maintaining the wiki. Pass `prefix` to
    list only the paths starting with it, and `offset` to read on from where a
    cut listing stopped; the listing reports the total so you can tell a
    narrowed view from the whole collection."""
    sources = ctx.context.wiki_sources
    if sources is None:
        return "no sources are attached to this run"
    # A collection's document count is not something the agent chose, so the
    # listing is capped the same way `list_files` is — with the true total, and
    # a filter the agent can actually steer.
    paths = [p for p in sources.list() if p.startswith(prefix)]
    if not paths:
        return f"no sources match {prefix!r}" if prefix else "this collection has no sources"
    return _capped_listing(
        paths,
        ctx.context.exec_output_max_chars,
        offset=offset,
        noun="sources",
        hint="pass a longer `prefix` to narrow the listing",
    )


_WIKI_SNIPPET_MAX = 1200  # citation snippet cap (the FE reference card excerpt)


def _coerce_source_path(path: str) -> str:
    """Recover a SOURCE path from a code-wiki CARD path (#281 P7). A small reader
    model often hands ``read_source`` the wiki page path (``files/<src>.md``)
    instead of the source path it documents; ``files/app/queue.py.md`` →
    ``app/queue.py``. Both the relative form the agent is shown (`list_files` /
    `search_wiki`) and the store's own ``/files/…`` key are accepted, so the
    fallback keeps firing on whichever the model copied. Used as a fallback, so
    a real source is always tried first — a genuine source that happens to live
    under ``files/`` resolves before this is ever consulted."""
    if (body := path.lstrip("/")).startswith("files/"):
        path = body[len("files/") :]
        if path.endswith(".md"):
            path = path[: -len(".md")]
    return path


async def read_source_impl(ctx: RunContextWrapper[AgentToolContext], path: str) -> str:
    """Read one raw source document's text by its path (read-only). Pass the
    SOURCE path (e.g. ``app/queue.py``); a code-wiki card path
    (``files/app/queue.py.md``) is also accepted and resolved to its source. Use
    it to verify a fact before writing it into a wiki page, to record a page's
    ``Sources:`` provenance, and (as the reader) to ground an answer in the
    real document — cite the returned [n].

    On a reader run the result is a numbered ``[n] <source path>: text``
    reference (so you cite claims with the matching [n], like kb_search); on a
    maintainer run it's a ``Source path: <source path>`` header followed by the
    plain text. Either way the full source path is shown so you know where the
    material lives (#485)."""
    from ..resources.kb import RetrievedPassage

    sources = ctx.context.wiki_sources
    if sources is None:
        return f"error: source not found: {path}"

    if not ctx.context.wiki_cite_sources:
        # Maintainer path: plain text for cross-referencing, prefixed with the
        # source's full path so the model knows WHERE the material lives (#485) —
        # mirrors the `Source path:` header the coordinator adds to
        # read_new_source. `resolved` is the path that actually read (the arg, or
        # a /files/<src>.md card path coerced to its source, #281 P7); for a
        # valid natural-key path it is the SourceDoc's own path.
        resolved = path
        text = sources.read(path)
        if text is None and (coerced := _coerce_source_path(path)) != path:
            text, resolved = sources.read(coerced), coerced
        if text is None:
            return f"error: source not found: {path}"
        cap = ctx.context.exec_output_max_chars
        body = _truncate_middle(text, cap) if len(text) > cap else text
        return f"Source path: {resolved}\n\n{body}"

    # Reader path: register the source as a citable passage (dedup by doc id,
    # whole-document granularity) and hand it back numbered so [n] resolves to
    # the underlying SourceDoc via parse_citations.
    ref = sources.ref(path)
    if ref is None and (coerced := _coerce_source_path(path)) != path:
        ref = sources.ref(coerced)  # #281 P7: tolerate a /files/<src>.md card path
    if ref is None:
        return f"error: source not found: {path}"
    registry = ctx.context.kb_passages
    seen = {p.document_id: i for i, p in enumerate(registry)}
    idx = seen.get(ref.document_id)
    if idx is None:
        idx = len(registry)
        registry.append(
            RetrievedPassage(
                collection_id=ref.collection_id,
                document_id=ref.document_id,
                filename=ref.path.rsplit("/", 1)[-1],
                start=0,
                end=len(ref.text),
                source_chunk_ids=[],
                text=ref.text[:_WIKI_SNIPPET_MAX],
                score=0.0,
            )
        )
    cap = ctx.context.exec_output_max_chars
    body = ref.text if len(ref.text) <= cap else _truncate_middle(ref.text, cap)
    # #485: show the FULL source path (folder + name), not just the basename —
    # where a doc lives is load-bearing (e.g. `2601_report.pptx/1.png`), and two
    # sources can share a basename across folders.
    return f"[{idx + 1}] {ref.path}: {body}"


# #484: how many distinct glossary cards one kb_search may inject. A generous
# sanity backstop (turn-level dedup is the real bound), sized for a large-context
# model — see the grill decision; not a per-message knob.
_GLOSSARY_INJECT_CAP = 50


def _glossary_for_passages(
    ctx: AgentToolContext, passage_texts: list[str], doc_ids: list[str]
) -> str:
    """#484: scan the passages a `kb_search` just returned for terms that have a
    glossary context card and render the authoritative definitions to append to
    the result — so the model uses the curated meaning instead of inferring one
    from the surrounding prose (the "AI just makes it up" gap).

    A card also comes along when it LINKS one of the documents this search
    returned (`reference_doc_ids`), not only when its key is spelled in the prose.
    The link is the curator's own "this document is what my term means", and
    until now it only pointed one way: `_card_anchor_doc_ids` could narrow a
    search to a matched card's documents, but a document that surfaced on its own
    could never name the card vouching for it. Text matching cannot stand in for
    the link — a document whose body is machine-written (an image caption is the
    limiting case) may never spell the key, so the curated term stayed
    unreachable for exactly the documents a human took the trouble to curate.

    Only the documents THIS search returned count, so the link cannot become a
    back door that injects the whole glossary on every search. Text hits keep
    priority under `_GLOSSARY_INJECT_CAP` and the block's own char budget: an
    explicit mention is evidence about this passage, a link is evidence about the
    document it came from.

    Deduped across the turn via `ctx.injected_card_ids`: a card already injected
    by the #106 user-message pre-scan or an earlier search is skipped, so a term
    is defined exactly once per turn — link-matched cards share that one dedup,
    not a second one of their own. Returns "" (nothing to append) when no spec/
    collections/passages are wired or nothing matched.
    """
    spec = ctx.spec
    if spec is None or not ctx.collection_ids or not passage_texts:
        return ""
    from ..kb.context_cards import (
        card_context_block,
        cards_with_ids_for_collections,
        match_with_ids,
    )

    pairs = cards_with_ids_for_collections(spec, ctx.collection_ids)
    # Match WITHOUT truncating. The cap bounds what this search adds to the prompt, so
    # it has to be applied to what will actually render — after the turn-level dedup,
    # on both arms. Capping here instead spends slots on cards the turn already
    # defined, and because `match` is deterministic the same cap-worth of cards wins
    # every time: a card the search legitimately matched is never injected in the whole
    # turn, and no later search reaches it either.
    hits = match_with_ids("\n".join(passage_texts), pairs, cap=len(pairs))
    named = {rid for rid, _ in hits}
    returned = set(doc_ids)
    linked = [
        (rid, card)
        for rid, card in pairs
        if rid not in named and returned.intersection(card.reference_doc_ids)
    ]
    # Drop what the turn has already defined BEFORE the cap is applied. The cap bounds
    # what this search adds to the prompt, so spending it on cards that will render
    # nothing is spending it on nothing: a turn that already met the cap in text hits
    # would otherwise emit an empty block and still drop the linked cards — and a link
    # is the ONLY route to a card whose document never spells its term.
    text_hits = [(rid, card) for rid, card in hits if rid not in ctx.injected_card_ids][
        :_GLOSSARY_INJECT_CAP
    ]
    linked = [(rid, card) for rid, card in linked if rid not in ctx.injected_card_ids]
    fresh = text_hits + linked[: max(0, _GLOSSARY_INJECT_CAP - len(text_hits))]
    cards = [card for _, card in fresh]
    block = card_context_block(cards)
    if not block:
        return ""
    # Mark only what the block actually carried: a card the budget dropped was
    # never defined for the model, so marking it would silence that term for the
    # whole turn — including a later search that matches it alone.
    from ..kb.context_cards import shown_card_count

    ctx.injected_card_ids.update(rid for rid, _ in fresh[: shown_card_count(cards)])
    return f"\n\n{block}"


def _card_anchor_doc_ids(ctx: AgentToolContext, query: str) -> frozenset[str]:
    """#518: the documents a card matched by THIS query says are the good ones.

    The deterministic half of the card-anchored precision path: pre-scan the query
    against the collection's card keys (the same `match_with_ids` the glossary
    injection uses, so a term can't count as a hit for one and a miss for the other),
    and union the linked documents of every card that hit. `keys` are term surface
    forms, not sentences, so matching is substring-with-word-boundary — "M4 etch
    recipe?" hits the `M4` card, `M40` does not. Several cards may hit at once (key ↔
    card is many-to-many), and the union is deliberate: a second matched term should
    widen the curated evidence, never narrow it to whichever key sorts first.

    Denied documents are dropped here rather than left to collide with #308's
    exclusion downstream — an AND of "only these" and "not that" could otherwise
    empty the scope for a reason that has nothing to do with the query.

    Empty result ⇒ no anchoring (no spec, no cards, no hit, or no links). Note this
    does NOT check the ids are live: `search` reports an empty scope by returning
    nothing, and the CALLER widens. That keeps one fallback path for every reason a
    scope can come up empty — deleted, renamed, cross-collection, denied.
    """
    spec = ctx.spec
    if spec is None or not ctx.collection_ids or not query.strip():
        return frozenset()
    from ..kb.context_cards import cards_with_ids_for_collections, match_with_ids

    pairs = cards_with_ids_for_collections(spec, ctx.collection_ids)
    linked = {
        doc_id
        for _rid, card in match_with_ids(query, pairs, cap=_GLOSSARY_INJECT_CAP)
        for doc_id in card.reference_doc_ids
    }
    return frozenset(linked - ctx.exclude_doc_ids)


def kb_search_impl(
    ctx: RunContextWrapper[AgentToolContext],
    query: str,
    expand: int | None = None,
    hyde: int | None = None,
    rerank: bool | None = None,
    document: str | None = None,
    page_from: int | None = None,
    page_to: int | None = None,
    sheet: str | None = None,
    folder: str | None = None,
) -> str:
    """Semantic search over the knowledge base; returns numbered passages to cite as [n].

    This is VECTOR retrieval — it matches on MEANING, not keywords. Pass a
    natural-language question or a short description of what you need (the way
    you'd ask a person), NOT keywords or a Google-style query. One well-phrased
    query usually returns the relevant passages; READ them before searching
    again. Only search again for GENUINELY DIFFERENT information (a new
    entity/term/sub-topic the results surfaced) — never re-run a reworded version
    of the same question (it's slow and returns the same passages). Each result
    is numbered globally across the turn; cite a claim with the matching [n].
    Numbers persist across calls, so [1] always means the same passage.

    Your kb_search calls are limited per reply; each result reports how many
    remain — spend them only on genuinely distinct information.

    The optional `expand` / `hyde` / `rerank` knobs override the operator's
    retrieval enhancement defaults for THIS call only — set them when the
    query needs more recall (raise `expand` / `hyde`) or when a quick lookup
    doesn't need the rerank LLM round-trip. The operator's `max` clamps
    whatever you pass, so requesting `expand=99` is safe.

    To fetch by EXACT location — "analyse page 30 of report.pdf", "the Summary
    sheet of Q3.xlsx", "why X failed, per pages 30-90" — pass `document` (the
    filename) together with `page_from`/`page_to` (a single page: just
    `page_from`; a range: both bounds) or `sheet`. This narrows retrieval to that
    location AND still ranks by `query`, so pair it with a real question. A
    page/sheet filter REQUIRES `document` (a page number is meaningless without a
    file). Use the filename the user gave — its folder is optional.

    To search only INSIDE one folder — "the 2024 reports", "the screenshots next
    to that file" — pass `folder` (a path as shown in the file tree, e.g.
    `2024` or `projects/alpha`). It covers the folder recursively, and the
    neighbouring context stays inside it too. Combine with `document` to name a
    file within that folder.
    """
    from ..kb.provenance import format_location
    from ..kb.retriever import Enhancements, LocationFilter

    retriever = ctx.context.retriever
    assert retriever is not None  # kb_search implies a KB context

    # #195: enforce the per-turn search budget. Once the model has used its
    # allotment, stop running the (expensive multi-query / HyDE / rerank)
    # retriever and tell it to answer from what it already retrieved — far
    # cheaper than letting a small model re-search the same thing up to
    # max_turns, and it keeps the reply focused. `None` ⇒ unlimited.
    budget = ctx.context.kb_search_budget
    if budget.exhausted:
        cap = budget.max_calls
        if cap == 0:
            # #334 Q4: the user picked "0 searches" for this reply — never run the
            # retriever, just steer the model to answer from what it already has.
            _LOGGER.info("kb_search disabled for this reply (cap=0) for query=%r", query)
            return (
                "No knowledge-base searches are allowed for this reply. Answer the "
                "user now from the conversation and any context you already have; "
                "do not call kb_search."
            )
        _LOGGER.info("kb_search budget exhausted (%d/%d) for query=%r", cap, cap, query)
        return (
            f"Search budget exhausted for this reply ({cap} of {cap} used). "
            "Answer the user now using the passages already retrieved above; "
            "do not call kb_search again."
        )

    # #263: optional structural scope. A page/sheet filter is meaningless without
    # "which file", so it requires `document`; we resolve the filename to its
    # source-doc id within the active collections (the opaque id never touches
    # the model). Resolution failures are recoverable messages the model fixes,
    # not exceptions — and they return BEFORE the budget is spent.
    # plan-rag-context P3: `folder` is a POSITIVE scope (#518 `restrict_to_doc_ids`)
    # — search, card anchoring and the neighbouring-context walk all stay inside
    # it. Resolved before the budget is spent; an empty folder is a message, never
    # a silent fallback to searching everything.
    if document is None and (page_from is not None or page_to is not None or sheet is not None):
        return (
            "To fetch by location, also pass `document` (the filename) — a page "
            "or sheet on its own doesn't say which file."
        )
    scope = _resolve_kb_scope(ctx, folder=folder, document=document)
    if isinstance(scope, str):
        return scope
    folder_scope = scope.folder
    location: LocationFilter | None = None
    if scope.document is not None:
        location = LocationFilter(
            source_doc_id=scope.document.doc_id, page_from=page_from, page_to=page_to, sheet=sheet
        )

    registry = ctx.context.kb_passages
    seen = {(p.document_id, p.start, p.end): i for i, p in enumerate(registry)}

    # Resolution cascade: caller (context) > LLM tool args > retriever
    # default (#68). When the KB-chat user picks a depth, the caller sets
    # expand/hyde/rerank explicitly — that's authoritative, so a model that
    # fills in its own deeper args can't quietly override the user's "quick".
    # The model's args only take effect for knobs the caller left unset
    # (e.g. "standard", which sends no depth payload). The retriever does
    # the last step (default + operator-max clamp).
    caller = ctx.context.kb_enhancements
    effective = Enhancements(
        expand=caller.expand if caller and caller.expand is not None else expand,
        hyde=caller.hyde if caller and caller.hyde is not None else hyde,
        rerank=caller.rerank if caller and caller.rerank is not None else rerank,
    )

    # Stream the retriever's enhancement-LLM work (multi-query / HyDE / rerank)
    # as this tool's live output, so its thinking shows in the chat (issue #10).
    sink = ctx.context.on_exec_output
    on_progress = (lambda text, _reasoning: sink(text.encode())) if sink is not None else None

    # Consume one unit of the budget for this run. We count BEFORE searching so
    # an empty-handed or erroring search still costs a unit — otherwise a model
    # that keeps matching nothing could loop forever re-searching.
    budget.used += 1

    lines: list[str] = []
    passage_texts: list[str] = []
    passage_doc_ids: list[str] = []
    try:
        # #518 card-anchored two-stage retrieval. Stage 1 searches only inside the
        # documents a card matched by this query vouches for; stage 2 is the ordinary
        # open search. We widen whenever the scoped pass yields nothing, so every way a
        # scope can be empty — a link to a deleted or renamed doc, a doc in a collection
        # this search isn't covering, one the speaker can't read — degrades to today's
        # behaviour. Curating a card can then only ever help: at worst it costs one
        # extra scoped query, never an answer the user was entitled to.
        anchor = _card_anchor_doc_ids(ctx.context, query)

        def run(restrict: frozenset[str]):
            # A folder is the outer scope: the card anchor narrows WITHIN it, and
            # the "widen" pass (`restrict` empty) widens to the folder, never past
            # it. An anchor with nothing inside the folder yields nothing here so
            # the caller widens — `restrict_to_doc_ids=frozenset()` would mean
            # UNSCOPED, i.e. a leak outside the folder.
            if folder_scope is not None:
                restrict = (restrict & folder_scope) if restrict else folder_scope
                if not restrict:
                    return []
            return retriever.search(
                query,
                ctx.context.collection_ids,
                on_progress,
                enhancements=effective,
                location=location,
                exclude_doc_ids=ctx.context.exclude_doc_ids,  # #308: per-doc override
                restrict_to_doc_ids=restrict,
                # #519: a user-attached image on this turn adds an image→image arm.
                query_image=ctx.context.query_image,
            )

        passages = list(run(anchor))
        if anchor and not passages:
            _LOGGER.info("kb_search: card-anchored scope was empty, widening to an open search")
            passages = list(run(frozenset()))
        for passage in passages:
            key = (passage.document_id, passage.start, passage.end)
            idx = seen.get(key)
            if idx is None:
                idx = len(registry)
                seen[key] = idx
                registry.append(passage)
            # Issue #254: prefix the passage's source location so the model can
            # cite "p.3 §2.1" in prose, not just an opaque filename.
            loc = format_location(passage.provenance)
            where = f"{passage.filename} ({loc})" if loc else passage.filename
            # plan-rag-context P2: the agent reads the neighbouring CONTEXT (the
            # hit widened in whole chunks, possibly into the next file, which is
            # named on a boundary line); the registered passage above keeps the
            # bare hit, so the citation snippet and highlight stay exact.
            lines.append(f"[{idx + 1}] {where}: {passage.context_text or passage.text}")
            passage_texts.append(passage.text)
            passage_doc_ids.append(passage.document_id)
    except Exception:
        # Log the real cause (with traceback) to the server log so the
        # operator sees what actually broke — connection refused,
        # LiteLLM HTTP error, retrieval LLM down, etc. Without this the
        # exception goes straight into the agents-SDK's tool-error
        # wrapper as a one-line string and the server log stays silent.
        # We re-raise so the SDK still surfaces the error to the agent
        # (which `answer_question` then captures and surfaces upstream).
        _LOGGER.exception("kb_search failed for query=%r", query)
        raise

    body = "\n\n".join(lines) if lines else "No matching passages in the knowledge base."
    body += _glossary_for_passages(ctx.context, passage_texts, passage_doc_ids)
    # Permission-disclosure: surface collections the speaker may see-exist but not
    # read whose content is a competitive match — so the answer says "there IS an
    # answer you can't access" instead of silently omitting it. The agent is told
    # ONLY the COUNT (never the names/content), which keeps it from confidently
    # claiming nothing exists without letting a small model hallucinate the withheld
    # content; the authoritative names + "request access" action ride out-of-band on
    # the persisted message (ctx.withheld_collection_ids → WithheldSource) that the
    # FE renders. Skipped entirely when nothing is discoverable, so a turn with no
    # read_meta-only collections pays nothing (and never needs the probe at all).
    if ctx.context.discoverable_collection_ids:
        disclosed = retriever.probe_withheld(
            query, ctx.context.collection_ids, ctx.context.discoverable_collection_ids
        )
        acc = ctx.context.withheld_collection_ids
        fresh = [c for c in disclosed if c not in acc]
        acc.extend(fresh)
        if fresh:
            n = len(fresh)
            body += (
                f"\n\n(Note: {n} knowledge source{'s' if n != 1 else ''} you don't have "
                "access to also appear relevant to this query. You cannot read them, but "
                "the user can see them and request access — tell the user such sources "
                "exist; do NOT guess their contents.)"
            )
    if budget.max_calls is not None:
        body += (
            f"\n\n(Search budget: {budget.used} of {budget.max_calls} used, "
            f"{budget.remaining} left. Only search again for genuinely different "
            "information.)"
        )
    return body


def kb_grep_impl(
    ctx: RunContextWrapper[AgentToolContext],
    query: str,
    document: str | None = None,
    folder: str | None = None,
) -> str:
    """Find every line in the knowledge base that contains `query` EXACTLY
    (case-insensitive) — Ctrl+F over the documents. Returns
    ``path (p.N):line: text`` in document order, NOT ranked.

    Use this, not kb_search, for a specific string: "Fig. 1", a part number,
    an error code, a section number, a name — anything where the words
    themselves matter and a semantic search comes back with look-alikes.
    kb_search matches on meaning; this matches on characters.

    Narrow it with `document` (a filename or path as shown in the file tree)
    or `folder` (a folder path; recursive), or both.

    The result LOCATES; it does not give you a passage to cite. To read what
    is there, call read_lines(document, offset=<line>) for the text, or
    read_page(document, <page>) to see the page itself, and cite from what
    you read. Long phrases work, but keep the query to the distinctive part.
    """
    retriever = ctx.context.retriever
    assert retriever is not None  # kb_grep implies a KB context

    budget = ctx.context.kb_grep_budget
    if budget.exhausted:
        cap = budget.max_calls
        if cap == 0:
            return "No exact searches are allowed for this reply; do not call kb_grep."
        return (
            f"Exact-search budget exhausted for this reply ({cap} of {cap} used). "
            "Work from the locations already found; do not call kb_grep again."
        )
    from ..kb.grep import MIN_ANCHOR_LEN, anchor_of

    if not query.strip():
        return "error: `query` is empty — pass the exact text to look for."
    if len(anchor_of(query)) < MIN_ANCHOR_LEN:
        return (
            f"{query!r} is too short to search for exactly — its longest word must be at "
            f"least {MIN_ANCHOR_LEN} characters (a one-character string matches everything)."
        )

    # Scope: the same positive scope kb_search uses (`restrict_to_doc_ids`, #518).
    # Resolved BEFORE the budget is spent, and an empty folder is a message, never
    # a fallback to searching everything.
    resolved = _resolve_kb_scope(ctx, folder=folder, document=document)
    if isinstance(resolved, str):
        return resolved
    scope: frozenset[str] = resolved.folder or frozenset()
    if resolved.document is not None:
        assert resolved.document.doc_id is not None
        scope = frozenset({resolved.document.doc_id})

    budget.used += 1  # a completed grep costs one unit, even a no-match

    result = retriever.grep(
        query,
        ctx.context.collection_ids,
        exclude_doc_ids=ctx.context.exclude_doc_ids,  # #308: per-doc override
        restrict_to_doc_ids=scope,
    )
    if not result.hits:
        body = f"No lines match {query!r}."
    else:
        lines = []
        for h in result.hits:
            where = f"{h.path} (p.{h.page})" if h.page is not None else h.path
            lines.append(f"{where}:{h.line}: {h.text}")
        head = f"{result.total} matching lines"
        if result.truncated:
            head = (
                f"at least {result.total} matching lines (the search stopped early — "
                "narrow the query or the scope)"
            )
        if result.total > len(result.hits):
            head += (
                f" (showing the first {len(result.hits)} in document order — "
                "narrow the query or the scope)"
            )
        body = head + ":\n" + "\n".join(lines)
        cap = ctx.context.exec_output_max_chars
        body = _truncate_middle(body, cap) if len(body) > cap else body

    if budget.max_calls is not None:
        body += (
            f"\n\n(Exact-search budget: {budget.used} of {budget.max_calls} used, "
            f"{budget.remaining} left.)"
        )
    return body


def _kb_document(
    ctx: RunContextWrapper[AgentToolContext], document: str
) -> tuple[str, SourceDoc] | str:
    """Resolve a filename / path the agent named to ``(doc_id, SourceDoc)`` within
    the turn's collections (plan-rag-context P4) — the read tools' shared front
    door. Blobs are NOT loaded (`read_page` restores them itself). A document
    the speaker's #308 override denies reads as "no document matching", never as
    "denied": naming it would disclose that it exists."""
    spec = ctx.context.spec
    assert spec is not None  # a KB context always wires spec
    scope = _resolve_kb_scope(ctx, folder=None, document=document)
    if isinstance(scope, str):
        return scope
    res = scope.document
    assert res is not None and res.doc_id is not None  # a document was named
    rm = spec.get_resource_manager(SourceDoc)
    try:
        doc = rm.get(res.doc_id).data
    except ResourceIDNotFoundError:
        return f"No document matching {document!r} in the current knowledge base."
    assert isinstance(doc, SourceDoc)
    return res.doc_id, doc


def _is_image_doc(doc: SourceDoc) -> bool:
    return (doc.content.content_type or "").startswith("image/")


def _register_read(
    ctx: RunContextWrapper[AgentToolContext],
    *,
    doc_id: str,
    doc: SourceDoc,
    start: int,
    end: int,
    text: str,
    provenance: dict[str, Any] | None = None,
) -> int:
    """Register what a read tool showed the model as a citable passage — the
    same registry `kb_search` fills, deduped on its `(document, span)` key plus
    the page, so a later ``[n]`` resolves through `parse_citations` to exactly
    this span. Returns the 1-based marker."""
    from ..kb.provenance import aggregate_provenance, pages_of

    registry = ctx.context.kb_passages
    # A page with no text layer registers an empty span; two such pages of one
    # document must not collapse onto one marker, so the page is part of the
    # key — read off the stored (aggregated) form on BOTH sides.
    stored = aggregate_provenance([provenance]) if provenance else {}
    key = (doc_id, start, end, pages_of(stored))
    for i, existing in enumerate(registry):
        if (
            existing.document_id,
            existing.start,
            existing.end,
            pages_of(existing.provenance),
        ) == key:
            return i + 1
    registry.append(
        RetrievedPassage(
            collection_id=doc.collection_id,
            document_id=doc_id,
            filename=posixpath.basename(doc.path),
            start=start,
            end=end,
            source_chunk_ids=[],
            text=text[:_WIKI_SNIPPET_MAX],
            score=0.0,
            provenance=stored,
        )
    )
    return len(registry)


async def read_lines_impl(
    ctx: RunContextWrapper[AgentToolContext],
    document: str,
    offset: int | None = None,
    limit: int | None = None,
) -> str:
    """Read a knowledge-base document's TEXT by line — the original, not the
    pre-cut chunks. `document` is a filename or path as shown in the file tree
    (or as a kb_grep hit names it); `offset` is the 1-based first line (default
    1), `limit` the number of lines (default: the configured cap). A long
    window is truncated with a notice; page through it with `offset`/`limit`.

    Use it after kb_search or kb_grep told you WHERE something is and you need
    more of the surrounding text than the result carried. Works on anything
    with text, a PDF included (its text layer). A screenshot has no lines — use
    read_page for it.
    """
    resolved = _kb_document(ctx, document)
    if isinstance(resolved, str):
        return resolved
    doc_id, doc = resolved
    if _is_image_doc(doc):
        return (
            f"{doc.path} is an image and has no lines — use read_page({document!r}, 1) "
            "to look at it."
        )
    if doc.text is None:
        return f"{doc.path} has no extracted text yet (indexing, or a document to reindex)."
    # Nothing read means nothing to cite: no marker, no empty span in the
    # registry (same shape as read_page's range error). A limit below 1 is
    # refused BEFORE the slice — `lines[0:-1]` is not empty, so judging by the
    # window let `-1` read n-1 lines with a truncation notice and a citation
    # while `-5` was refused.
    if limit is not None and limit < 1:
        return f"nothing to read: limit must be at least 1 (got {limit})."
    window = _line_window(
        doc.text,
        offset,
        limit,
        max_lines=ctx.context.read_file_max_lines,
        max_chars=ctx.context.read_file_max_chars,
    )
    if window.first > window.total:
        unit = "line" if window.total == 1 else "lines"
        return f"{doc.path} has {window.total} {unit}; pass an offset from 1 to {window.total}."
    marker = _register_read(
        ctx,
        doc_id=doc_id,
        doc=doc,
        start=window.char_start,
        end=window.char_start + len(window.body),
        text=window.body,
    )
    return f"[{marker}] {doc.path} (lines {window.first}-{window.last}):\n{window.rendered()}"


async def read_page_impl(
    ctx: RunContextWrapper[AgentToolContext],
    document: str,
    page: int,
) -> str | list[ToolOutputText | ToolOutputImage]:
    """Look at ONE PAGE of a knowledge-base document as it actually looks — the
    page image plus its text layer. `document` is a filename or path as shown
    in the file tree; `page` is 1-based (a kb_grep hit shows it as `(p.N)`).

    Use it for what text cannot carry: a figure, a chart, a table's layout, a
    screenshot, a slide. Works on PDFs, slide decks and image files (an image
    is its own single page). A Markdown / text / code document has no pages —
    use read_lines for it. What you read here is what you cite from.
    """
    from ..kb.pages import page_png, page_source, page_text

    # Same gate as read_image: a vision main model sees the pixels itself; a
    # text-only one needs the `kb.vlm_llm` describer; neither → not available.
    ac = ctx.context.agent_config
    vision = ac is not None and ac.vision
    describer = ctx.context.describer
    if not vision and describer is None:
        return (
            "error: page reading is not available — this deployment has no vision "
            "model configured. Use read_lines for the text layer instead. Do not retry."
        )
    resolved = _kb_document(ctx, document)
    if isinstance(resolved, str):
        return resolved
    doc_id, doc = resolved
    spec = ctx.context.spec
    assert spec is not None
    rm = spec.get_resource_manager(SourceDoc)
    doc = rm.restore_binary(doc)  # the blobs: the PDF / image, or a deck's preview PDF
    source = page_source(doc)
    if source is None:
        return f"{doc.path} has no pages (it is text) — use read_lines({document!r}) to read it."
    if page < 1 or page > source.pages:
        unit = "page" if source.pages == 1 else "pages"
        return f"{doc.path} has {source.pages} {unit}; pass a page from 1 to {source.pages}."
    png, mime = page_png(source, page)
    layer, lo, hi = page_text(spec, doc_id, doc, page)
    # Citable: the page's text layer, with its page as provenance (a page with no
    # text layer — an image file — registers an empty span so [n] still names it).
    marker = _register_read(
        ctx, doc_id=doc_id, doc=doc, start=lo, end=hi, text=layer, provenance={"page": page}
    )
    header = f"[{marker}] {doc.path} — page {page} of {source.pages}"
    text = f"{header}\n\n{layer}" if layer else header
    # The text part is bounded here, so the `[text, image]` list never trips the
    # output cap (which can only degrade a list to text, losing the image).
    text = _truncate_middle(text, ctx.context.read_file_max_chars)

    if vision:
        b64 = base64.b64encode(png).decode("ascii")
        return [
            ToolOutputText(text=text),
            ToolOutputImage(image_url=f"data:{mime};base64,{b64}"),
        ]
    assert describer is not None  # the text-only path is guarded above
    sink = ctx.context.on_exec_output
    on_chunk = (lambda t, _r: sink(t.encode("utf-8"))) if sink is not None else None
    # Off the loop, like `read_image`: the describer is a synchronous VLM stream.
    described = await asyncio.to_thread(describer.describe, png, mime, on_chunk=on_chunk)
    out = f"{text}\n\n[page image, described]\n{described}"
    return _truncate_middle(out, ctx.context.read_file_max_chars)


def _delegation(ctx: RunContextWrapper[AgentToolContext]) -> Delegation:
    """What a delegating tool hands its sub-agent run (docs/plan-friendly-errors
    .md P4): the card it writes under, the turn's status line for a hold or a
    retry, and — recorded against THIS call — the run's failure, which the card
    words while the model keeps reading the raw text."""
    c = ctx.context
    call_id = getattr(ctx, "tool_call_id", "") or ""

    def failed(error: RunError) -> None:
        if call_id:
            c.tool_failures[call_id] = {
                "kind": error.kind or "unknown",
                "params": error.params,
                "raw": error.message,
            }

    return Delegation(c.on_exec_output, status=c.on_turn_status, on_failure=failed)


async def ask_knowledge_base_impl(
    ctx: RunContextWrapper[AgentToolContext], question: str, rank: int = 0
) -> str:
    """Ask the knowledge-base agent a question about the in-house documents.

    Use this ONLY when answering needs facts, procedures, or history that live
    in the in-house knowledge base rather than in the workspace files. Returns a
    synthesized answer with a Sources list. Phrase a focused question, not just
    keywords.

    `rank` (#280) picks which **priority tier** of collections to search, when
    the knowledge base is organised into tiers. Always start at `rank=0` (the
    highest-priority tier). If that answer doesn't fully resolve your question
    and the result says more tiers exist, call this tool AGAIN with the same
    question and the next `rank` (1, 2, …). Each tier is searched on its own, so
    compare the answers you get and use the best — a higher tier is a fallback,
    not automatically better. The result tells you the tier count and when there
    are no more tiers to widen to.

    Do NOT use for: greetings, small-talk, the agent's own name or identity,
    meta-questions about this assistant, or general knowledge you already know.
    For any of those, answer directly without calling this tool.
    """
    # Citations are bucketed by TOOL NAME (the surface that produced them), not by
    # sub-agent purpose; persist() pairs the Nth bucket entry with the Nth tool
    # message of that name. Reserved UP FRONT rather than appended at each exit:
    # the sub-agent call below can RAISE (an LLM error, a timeout, a transport
    # failure — everyday events), the SDK turns that into a tool message just the
    # same, and an exit that books nothing shifts every later pairing.
    slot = _book_citations(ctx, "ask_knowledge_base")
    bucket = ctx.context.subagent_citations["ask_knowledge_base"]

    # Below the booking: this assert is one of the four exits the helper's own
    # docstring enumerates, and leaving it above kept the very shape the helper
    # exists to remove.
    run = ctx.context.run_subagent
    assert run is not None  # the API layer wires this for RCA runs

    tiers = ctx.context.collection_tiers
    n = len(tiers)
    if n == 0:
        # No priority tiers configured ⇒ search the whole KB (today's behaviour).
        if rank > 0:
            return (  # the slot booked above stays empty
                f"There is no priority tier {rank} — this knowledge base isn't "
                "organised into tiers. Call ask_knowledge_base without a rank."
            )
        scope: list[str] | None = None
        banner = ""
    elif rank < 0 or rank >= n:
        return (  # the slot booked above stays empty
            f"There is no priority tier {rank}; the lowest-priority tier is rank "
            f"{n - 1}. Answer from what you already found across the tiers."
        )
    else:
        scope = tiers[rank]
        if rank < n - 1:
            banner = (
                f"[Searched priority tier {rank} of {n}. If this doesn't fully "
                f"answer the question, call ask_knowledge_base again with "
                f"rank={rank + 1} to widen to the next tier, then compare.]\n\n"
            )
        else:
            banner = f"[Searched the lowest-priority tier (rank {rank} of {n}); no more tiers.]\n\n"

    answer, citations = await run(
        "kb_chat",
        question,
        _delegation(ctx),
        ctx.context.investigation_id,
        scope,
        # Permission-disclosure: the KB sub-agent surfaces read_meta-only sources
        # into this turn's accumulator, so the parent's assistant message can chip
        # "there IS an answer you can't read". Keyword (not positional) so it never
        # collides with the bridge's positional args.
        withheld_sink=ctx.context.withheld_collection_ids,
    )
    bucket[slot] = citations
    return banner + answer


async def run_agent_impl(
    ctx: RunContextWrapper[AgentToolContext], agent_type: str, prompt: str, model: str | None = None
) -> str:
    """Delegate a whole sub-task to a named sub-agent and get back its report.
    The ones you can call are listed in your system prompt — when none are
    listed, `save_subagent` is how you create one, and it is callable at once.

    The sub-agent starts with an EMPTY context and cannot see this conversation,
    so `prompt` must be self-contained: say what to do, what it needs to know,
    and what to report back. It runs on its own narrower tool set and answers
    once — you cannot talk to it again, so ask for everything you need in one go.

    Use this when a sub-task would otherwise fill this conversation with material
    you do not need to keep — reading through long files or logs, trying several
    approaches, surveying a directory. What comes back is the conclusion; the
    work that produced it stays out of your context.

    Do NOT use it for something you can just do yourself in a step or two, and do
    not delegate a task whose result you cannot check.
    """
    run = ctx.context.run_agent
    if run is None:
        return "error: run_agent is only available in an App workspace turn"
    # `model` (offered only when the operator curated `agents.subagent_models`):
    # resolve the picked name here — the seam below gets the ENDPOINT, never the
    # list. Re-checked despite the schema enum, because small local models
    # ignore enums; the refusal names the options, same shape as the
    # unknown-agent_type one further down.
    picked = None
    if model is not None:
        choices = ctx.context.subagent_models
        picked = next((c for c in choices if c.name == model), None)
        if picked is None:
            if offered := ", ".join(c.name for c in choices):
                return f"error: no sub-agent model named {model!r}. Available: {offered}"
            return (
                f"error: no sub-agent model named {model!r} — this deploy curates none; "
                "call run_agent without `model`."
            )
    defs = ctx.context.subagent_defs
    chosen = next((d for d in defs if d.name == agent_type), None)
    if chosen is None:
        # The index was frozen when the turn began, so one saved DURING the turn
        # is not in it. Read `.agent/` live before giving up — the same thing
        # `read_skill` does — or "create one, then use it" would need the user to
        # send a second message for no reason they could see. Costs one listing,
        # and only on the miss.
        #
        # The two lists are UNIONed, not swapped: a live read that came back
        # empty (no workspace on this turn, or a listing that failed) must not
        # erase the names the turn actually advertised, or an ordinary typo would
        # lose its suggestions.
        names = {d.name: d for d in defs}
        names.update({d.name: d for d in await _live_subagent_defs(ctx.context)})
        defs = tuple(names[n] for n in sorted(names))
        chosen = names.get(agent_type)
    if chosen is None:
        # Name the alternatives: the model picked from an index it was shown, so
        # a bare rejection leaves it guessing at what it misread.
        if known := ", ".join(d.name for d in defs):
            return f"error: no sub-agent named {agent_type!r}. Available: {known}"
        cfg = ctx.context.agent_config
        if cfg is not None and "save_subagent" in (cfg.allowed_tools or ()):
            return (
                f"error: no sub-agent named {agent_type!r} — none are defined yet. "
                "Create one with save_subagent and it is callable right away."
            )
        return f"error: no sub-agent named {agent_type!r}, and none are defined."
    if picked is None:
        return await run(ctx.context, chosen, prompt, _delegation(ctx))
    report = await run(ctx.context, chosen, prompt, _delegation(ctx), model=picked)
    # #748's rule, applied to delegation: where a report came from must be
    # visible — to the model reading it AND in the transcript. A PREFIX, not a
    # suffix: the output cap trims the tail, and a report sitting at the
    # ceiling would lose exactly this line.
    return f"[sub-agent ran on {picked.name}]\n\n{report}"


async def _live_subagent_defs(ctx: AgentToolContext) -> tuple[SubagentDef, ...]:
    """This item's sub-agents read fresh, clamped the same way the turn's frozen
    index was. Never raises: a workspace that cannot be listed simply has none,
    and delegation is a capability, not something that may break a turn."""
    from ..apps.subagents import load_subagents, workspace_subagent_defs

    files, inv = ctx.files, ctx.investigation_id
    if files is None or inv is None:
        return ()
    ceiling = _subagent_tool_ceiling(ctx)
    try:
        if ctx.app_slug is None or ctx.template_profile is None:
            # No App identity (a synthetic slug, a workflow-lean ctx): the package
            # side cannot be resolved, but the workspace side still can.
            return tuple(await workspace_subagent_defs(files, inv, ceiling=ceiling))
        return tuple(
            await load_subagents(files, inv, ctx.app_slug, ctx.template_profile, ceiling=ceiling)
        )
    except Exception:  # noqa: BLE001 — a re-read is best-effort, never a turn-breaker
        _LOGGER.warning("run_agent: live sub-agent re-read failed for %s", inv, exc_info=True)
        return ()


async def ask_wiki_impl(ctx: RunContextWrapper[AgentToolContext], question: str) -> str:
    """Ask the wiki what it knows about something.

    The wiki is this knowledge base's encyclopedia: pages that consolidate what
    many documents say about one entity or concept, cross-linked and kept current
    as documents arrive. Reach for it when the question is about **understanding**
    — what something is, how it relates to other things, the shape of a topic,
    the background you would want before opening any single document.

    A wiki reader works through it for you — the index, then the pages the index
    points at, then the source documents behind those pages — and returns a
    written answer with `[n]` markers citing the underlying documents. Ask one
    focused question in natural language; it is a reader, not a search box.

    Prefer this over `kb_search` for anything conceptual or broad: the wiki has
    already done the cross-document synthesis, so one call here often replaces
    several searches. Use `kb_search` instead when you need an exact figure, a
    specific step, or the verbatim wording of one particular document.
    """
    from ..kb.citations import parse_citations, shift_markers

    # Reserved up front, for the same reason as `ask_knowledge_base` above: the
    # reader consulted below can raise, and a call that ends without a slot shifts
    # every later pairing.
    slot = _book_citations(ctx, "ask_wiki")
    bucket = ctx.context.subagent_citations["ask_wiki"]

    consult = ctx.context.run_wiki_reader
    if consult is None:
        return (  # the slot booked above stays empty
            "There is no wiki in scope for this conversation, so there is nothing "
            "to consult. Answer from the documents and what you already have."
        )

    budget = ctx.context.wiki_search_budget
    if budget.exhausted:  # the slot booked above stays empty
        cap = budget.max_calls
        return (
            f"Wiki budget spent for this reply ({cap} of {cap} used). Answer now "
            "from what the wiki already told you; do not call ask_wiki again."
        )

    answer, passages = await consult(question, ctx.context.on_exec_output)
    budget.used += 1  # every completed consultation costs one, answer or not

    # The reader numbered its sources from [1]; move them to their slice of THIS
    # turn's registry before appending, so the caller can quote them verbatim and
    # every marker still resolves to the document it was written against.
    shifted = shift_markers(answer, len(ctx.context.kb_passages))
    ctx.context.kb_passages.extend(passages)
    bucket[slot] = parse_citations(shifted, ctx.context.kb_passages)

    if budget.max_calls is not None:
        shifted += (
            f"\n\n(Wiki budget: {budget.used} of {budget.max_calls} used, "
            f"{budget.remaining} left. Consult again only for a genuinely "
            "different question.)"
        )
    return shifted


def _read_step_names(text: str, column: str) -> list[str]:
    """Unique step names (input order) from `text`. If it parses as CSV
    whose header contains `column`, read that column; otherwise treat each
    non-empty line as one step name. ~1500 steps is normal, so the input
    is a file, not an inline list (#66)."""
    text = text.strip()
    if not text:
        return []
    rows = list(csv.reader(io.StringIO(text)))
    header = rows[0] if rows else []
    seen: dict[str, None] = {}
    if column in header:
        idx = header.index(column)
        for r in rows[1:]:
            if idx < len(r) and (v := r[idx].strip()):
                seen.setdefault(v, None)
    else:
        for line in text.splitlines():
            if v := line.strip():
                seen.setdefault(v, None)
    return list(seen)


def _parse_module_json(answer: str) -> tuple[str, str]:
    """Extract `(module, reason)` from a per-step classifier reply. The
    sub-agent is asked for a bare `{"module": ..., "reason": ...}` object;
    we tolerate prose / code fences / a trailing Sources footer by pulling
    the outermost `{...}`. Anything unparseable or an empty module →
    `("unknown", reason)` so the caller writes `unknown` rather than
    aborting the whole run."""
    match = re.search(r"\{.*\}", answer, re.DOTALL)
    if not match:
        return "unknown", ""
    try:
        obj = json.loads(match.group(0))
    except (json.JSONDecodeError, ValueError):
        return "unknown", ""
    if not isinstance(obj, dict):  # pragma: no cover — `re.search(r"\{.*\}")` only
        # matches a substring starting with `{`; valid JSON so anchored is always
        # an object, so json.loads here can never yield a non-dict (it raises first).
        return "unknown", ""
    module = obj.get("module")
    reason = obj.get("reason")
    reason = reason if isinstance(reason, str) else ""
    if not isinstance(module, str) or not module.strip():
        return "unknown", reason
    return module.strip(), reason


def _module_map_csv(rows: list[tuple[str, str, str]]) -> bytes:
    """Render `(step_name, module, reason)` rows to a pandera-validated
    module-map CSV (#66). The schema is the contract downstream `qtime-data`
    + the agent rejoin on — step_name/module never null."""
    import pandas as pd
    import pandera.pandas as pa

    df = pd.DataFrame(
        {
            "step_name": [r[0] for r in rows],
            "module": [r[1] for r in rows],
            "reason": [r[2] for r in rows],
        }
    )
    schema = pa.DataFrameSchema(
        {
            "step_name": pa.Column(str, nullable=False),
            "module": pa.Column(str, nullable=False),
            "reason": pa.Column(str, nullable=True, coerce=True),
        }
    )
    schema.validate(df)
    return df.to_csv(index=False).encode("utf-8")


def _infer_modules_summary(rows: list[tuple[str, str, str]], out: str) -> str:
    """Compact, LLM-facing summary as a JSON object — counts only, never the
    per-step names (which would bloat the turn at ~1500 steps). The full map
    lives in the written CSV (`out`). Fields:

      counts_topk   the top-5 real modules by count (high→low), {name: count}
      total_counts  total steps classified
      total_kind    number of distinct real modules (excl. Other / Unknown)
      Others        count of steps the model placed in `Other`
      Unknown       count of steps the tool couldn't classify (`unknown`)
      out           where the per-step module-map CSV was written
    """
    counts: dict[str, int] = {}
    for _step, module, _reason in rows:
        counts[module] = counts.get(module, 0) + 1
    others = counts.pop("Other", 0)
    unknown = counts.pop("unknown", 0)
    topk = dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:5])
    return json.dumps(
        {
            "counts_topk": topk,
            "total_counts": len(rows),
            "total_kind": len(counts),
            "Others": others,
            "Unknown": unknown,
            "out": out,
        },
        ensure_ascii=False,
    )


def _book_citations(ctx: RunContextWrapper[AgentToolContext], tool: str) -> int:
    """Reserve this call's citation slot NOW, empty, and return its index.

    `chat_send` pairs buckets with tool messages BY POSITION, and every way a
    tool call can end — a refusal, a returned error, a `WorkspaceFull` the
    quota guard converts to a string, an exception the SDK converts to one —
    still produces a tool message. So a bucket booked per remembered exit is an
    enumeration, and this one was short four separate times (the authz gate,
    two returned errors, the quota path, then a `csv.Error` and an unwired
    `run_subagent`). Booking up front makes it structural: whatever happens
    after this line, the call owns exactly one slot.

    The INDEX, not `[-1]`: two calls in one assistant message run concurrently,
    so the last slot is not necessarily this call's."""
    bucket = ctx.context.subagent_citations.setdefault(tool, [])
    bucket.append([])
    return len(bucket) - 1


async def infer_modules_impl(
    ctx: RunContextWrapper[AgentToolContext],
    path: str,
    column: str = "step_name",
    out: str = "step2-data/module-map.csv",
    defect_context: str | None = None,
) -> str:
    """Classify EVERY process step in a file into its fab-process module
    (`STI` / `Gate` / `Contact` / `M1`–`M6` / `Pad` / `Pass` / `Other`, or
    a KB-justified fab-specific name) and write the result to a CSV.

    Use this after pulling wafer-history but BEFORE Q-Time analysis — the
    module mapping is the structural backbone for both.

    `path` is a workspace file (typically `wafer-history.csv`); the unique
    values of its `column` (default `step_name`) are each classified by a
    focused KB-backed sub-agent, ONE step at a time (run in parallel), so
    nothing is skipped even at ~1500 steps. The tool writes `out` (default
    `step2-data/module-map.csv`) with columns `step_name,module,reason` and
    returns a short summary (per-module counts + any steps it couldn't
    classify, which are written as `unknown`). A non-CSV file is read as a
    plain one-step-per-line list.

    Pass `defect_context` (e.g. the brief.md defect type) to bias the
    classifier towards modules physically relevant to the defect when a
    step is ambiguous.
    """
    # First statement of the body, so every exit past it — including the ones that
    # raise and reach the model as the SDK's error string — owns exactly one slot.
    slot = _book_citations(ctx, "infer_modules")
    # BOTH verbs, read from the table. `path` is a read channel — `_read_step_names`
    # falls back to "every non-empty line is a step", and each step's sub-agent
    # streams its queries and reasoning back through `on_exec_output` — so gating
    # only the write would hand a preset with no reader a reader.
    for verb in TOOL_VERBS["infer_modules"]:
        if (denied := authorize_tool(ctx.context, verb)) is not None:
            return denied
    fs, inv = _workspace(ctx)
    try:
        data = await fs.read(inv, path)
    except FileNotFound:
        return f"error: file not found: {rel_path(path)}"
    steps = _read_step_names(data.decode("utf-8", errors="replace"), column)
    if not steps:
        return f"error: no step names found in {rel_path(path)} (looked for column {column!r})"

    run = ctx.context.run_subagent
    assert run is not None  # the API layer wires this for RCA runs
    sink = ctx.context.on_exec_output
    origin = ctx.context.investigation_id
    sem = asyncio.Semaphore(max(1, ctx.context.infer_modules_parallelism))

    async def classify(step: str) -> tuple[str, str, str, list[Citation]]:
        payload = json.dumps(
            {"step_name": step, "defect_context": defect_context}, ensure_ascii=False
        )
        try:
            async with sem:
                answer, cites = await run("infer_modules", payload, sink, origin)
        except Exception as exc:  # noqa: BLE001 — one step failing must not sink the batch
            return step, "unknown", f"classification error: {type(exc).__name__}: {exc}", []
        module, reason = _parse_module_json(answer)
        return step, module, reason, cites

    results = await asyncio.gather(*(classify(s) for s in steps))

    rows: list[tuple[str, str, str]] = []
    all_cites: list[Citation] = []
    for step, module, reason, cites in results:
        rows.append((step, module, reason))
        all_cites.extend(cites)

    ctx.context.subagent_citations["infer_modules"][slot] = all_cites

    csv_bytes = _module_map_csv(rows)
    # Overwrite: re-running a build replaces the map. create() refuses an
    # existing path (returns its content), so delete first when present.
    if await fs.create(inv, out, csv_bytes) is not None:
        # The delete comes first, so the replacement can only be smaller than
        # what it frees — the quota cannot refuse it.
        await fs.delete(inv, out)
        await fs.create(inv, out, csv_bytes)

    return _infer_modules_summary(rows, out)


async def mention_user_impl(
    ctx: RunContextWrapper[AgentToolContext], user_id: str, reason: str = ""
) -> str:
    """Summon a human teammate to look at this investigation.

    Use when the case needs a person — a domain expert, the owner, a reviewer.
    They get a notification linking here. Pass their user id and a short reason.
    """
    mention = ctx.context.mention
    assert mention is not None  # the API layer wires this for RCA runs
    investigation_id = ctx.context.investigation_id
    assert investigation_id is not None  # mentions belong to an investigation
    mention(investigation_id, [user_id], reason)
    return f"Notified {user_id} to come look at this investigation."


# How many questions one `ask_user` call may carry. More than a handful stops
# being a conversation and becomes a form the user has to fill in before the
# agent will talk to them again.
_MAX_QUESTIONS = 5
# A single option is an announcement, not a choice — the user has nothing to
# decide, and the agent should just say it instead of asking.
_MIN_OPTIONS = 2


class AskOption(TypedDict):
    """One choice offered for a question. Both fields are required so the tool's
    schema is STRICT: an open ``dict[str, Any]`` gave the model no field names to
    honour, so even a top model split between ``label`` and ``option`` — the shape
    was the tool's to specify, not the model's to guess. ``description`` says what
    picking it leads to; pass ``""`` when there is nothing to add."""

    label: str
    description: str


class AskQuestion(TypedDict):
    """One question and the concrete choices for it.

    ``header`` is the tab label a multi-question card shows, so it has to fit in
    a few characters — which is why the MODEL writes it instead of the UI
    truncating ``question``. A whole sentence cut at the twelfth character
    breaks wherever the sentence happens to be, and the result names nothing.
    """

    header: str
    question: str
    options: list[AskOption]


async def ask_user_impl(
    ctx: RunContextWrapper[AgentToolContext],
    questions: list[AskQuestion],
) -> str:
    """Ask the user to choose between concrete options, and stop until they answer.

    Use this when you need a decision only the user can make and guessing would
    waste their time — which alternative to take, which of several readings of
    an ambiguous request is right. Each question carries its own options, and
    each option carries a short description of what choosing it means, so the
    user can decide without asking you what the options are.

    Pass up to five questions. Batch questions whose answers do NOT depend on
    each other; ask one at a time when a later question only makes sense once
    you know the earlier answer.

    Write each question the way you would say it out loud: get to the point in
    one short sentence, use the words the user has already used, and give a
    concrete example where it helps. Each option's description says what
    picking it leads to.

    Each question also carries a `header` — two to six words naming what that
    question is about ("storage backend", "rollout order"). Several questions
    arrive as tabs and the header is the tab's label, so it is what the user
    reads before deciding which one to open.

    The user can always answer in their own words, add a note to whichever
    option they pick, or tell you the question itself did not land — in which
    case ask the same question again, shorter and more plainly.

    Your turn ends here. The user's answer arrives as their next message, and
    you continue from there — so put everything they need in the question, and
    do not answer it yourself.
    """
    if not questions:
        return "error: ask_user needs at least one question"
    if len(questions) > _MAX_QUESTIONS:
        return (
            f"error: ask_user takes at most {_MAX_QUESTIONS} questions "
            f"(got {len(questions)}). Ask the most important ones first — the "
            "rest can follow once these are answered."
        )

    lines: list[str] = []
    for i, q in enumerate(questions, start=1):
        text = str(q.get("question", "")).strip()
        if not text:
            return f"error: question {i} is empty"
        options = q.get("options") or []
        if len(options) < _MIN_OPTIONS:
            return (
                f"error: question {i} needs at least {_MIN_OPTIONS} options — "
                "with fewer there is nothing for the user to choose between."
            )
        lines.append(f"{i}. {text}")
        for opt in options:
            label = str(opt.get("label", "")).strip()
            desc = str(opt.get("description", "")).strip()
            lines.append(f"   - {label}" + (f" — {desc}" if desc else ""))

    # The options the UI renders come from this call's own `tool_args`, which
    # the turn reducer already persists and streams (turns.py). This return
    # value is what the MODEL sees, so it is a plain restatement — enough for
    # the transcript to read sensibly, with no second copy of the schema to
    # drift from the first.
    return "Asked the user:\n" + "\n".join(lines)


async def lookup_user_impl(ctx: RunContextWrapper[AgentToolContext], handle: str) -> str:
    """Look up a teammate in this shared workspace by their handle.

    Each message a person wrote is prefixed with `[Name (handle)]:`. Pass the
    `handle` (the part in parentheses) of someone you need to act on — this
    resolves them to their canonical id plus section / email, e.g. so you can
    `mention_user` them. Returns a single line; an unrecognised handle returns
    a short note instead.
    """
    from ..users.labels import display_handle

    users = ctx.context.users
    if users is None:
        return "error: lookup_user is only available in a shared workspace turn"
    user = users.find_by_handle(handle)
    if user is None:
        return (
            f"No teammate with handle '{handle}'. Use the handle shown in "
            "parentheses after a name in the [Name (handle)]: message prefixes."
        )
    parts = [f"handle {display_handle(user)}", f"id {user.id}"]
    if user.section:
        parts.append(f"section {user.section}")
    if user.email:
        parts.append(f"email {user.email}")
    return f"{user.name} — " + ", ".join(parts)


async def read_skill_impl(ctx: RunContextWrapper[AgentToolContext], name: str) -> str:
    """Load a skill's body markdown by name. Progressive disclosure: the
    system prompt's "Available skills" index already lists `(name,
    description)`; this tool returns the *body* on demand so large
    methodologies don't bloat every turn.

    Returns a friendly error string (not raise) for the agent to recover
    from — unknown name lists the available skills, body-cap exceeded
    explains the deployer should split the skill. Host-side only: never
    wakes the sandbox (skills are pure host markdown)."""
    from ..apps.skills import (
        SkillError,
        load_skill,
        merged_profile_skills,
        read_workspace_skill,
        workspace_skill_metas,
    )

    # #380: a skill the item toggled OFF (skill_prefs False) is not readable —
    # it's also absent from the advertised index, so refusing here is defense in
    # depth against a model that guessed the name. A skill *applied this turn*
    # overrides the toggle (its body is preloaded anyway), so it stays readable.
    if ctx.context.skill_prefs.get(name) is False and name not in ctx.context.applied_skills:
        return (
            f"error: skill {name!r} is turned off for this item. "
            f"Enable it in the skills picker to use it."
        )

    # #298: a user+AI co-created skill in this workspace shadows any package
    # skill of the same name. Read live (uncached) — it may have just been saved.
    from ..apps.skills import augment_shared_skill_body, materialize_skill, usage_source
    from .tool_usage import record_skill

    def _wui_callable(actx: AgentToolContext) -> list[str]:
        """Which of this turn's tools a WUI may call.

        Read off the SAME resolved packages and allow-list the toolset was built
        from, so what the skill names and what the route admits cannot drift.
        The model has no other way to tell one of these from a built-in."""
        from ..tooling.registry import allowed_command_names

        cfg = actx.agent_config
        return allowed_command_names(actx.packages, cfg.allowed_tools if cfg else [])

    files = ctx.context.files
    inv = ctx.context.investigation_id
    if files is not None and inv is not None:
        # #589: reading a skill is the moment its body starts telling the model to
        # run `scripts/…`, so it is the moment those files have to exist.
        await materialize_skill(
            files, inv, ctx.context.app_slug, ctx.context.template_profile, name
        )
        try:
            body, origin = await read_workspace_skill(files, inv, name, ctx.context.agent_folder)
        except SkillError as e:
            return f"error: {e}"
        hub = ctx.context.skill_hub
        # A use of a skill hub entry (plan-skill-hub-history U1): counted in
        # memory; `.origin` came in the same read as the body.
        if (
            hub is not None
            and body is not None
            and origin is not None
            and origin.source == "hub"
            and origin.entry
            # A fork's starting point is the user's own skill now (G23).
            and not origin.forked
        ):
            hub.usage.use(origin.entry, user=ctx.context.acting_user, item=inv)
        if body is not None:
            # #589: the derived reference is appended to a body from ANY source.
            # It used to hang off the shared branch below, which was fine while a
            # baked-in skill could never be copied here. Once it can, this branch
            # wins — and a source-specific augmentation would silently stop
            # firing, freezing the workflow syntax the AI writes against on the
            # day the skill was copied. The AUTHORED text is what gets copied and
            # edited; the DERIVED part is recomputed every read.
            out = augment_shared_skill_body(
                name,
                body,
                ctx.context.app_slug,
                ctx.context.template_profile,
                wui_tools=_wui_callable(ctx.context),
                # #942: the sub-agents its chat delegates to, from the same list.
                wui_agents=[d.name for d in ctx.context.subagent_defs],
            )
            record_skill(ctx.context, name, usage_source(origin))
            return out

    # #298 Q7: a built-in (shared) skill the App opted into — author-skill etc.
    from ..apps.shared_skills import load_shared_skill, shared_skill_source

    if shared_skill_source(name) is not None:
        try:
            # plan §3.2: author-workflow's static body is purpose-only; append the
            # machine-derived DSL grammar + this app's capability/tool boundaries.
            out = augment_shared_skill_body(
                name,
                load_shared_skill(name),
                ctx.context.app_slug,
                ctx.context.template_profile,
                wui_tools=_wui_callable(ctx.context),
                # #942: the sub-agents its chat delegates to, from the same list.
                wui_agents=[d.name for d in ctx.context.subagent_defs],
            )
        except SkillError as e:
            return f"error: {e}"
        record_skill(ctx.context, name, "shared")
        return out

    slug = ctx.context.app_slug
    profile = ctx.context.template_profile
    if slug is None or profile is None:
        # No package profile, but a workspace might still hold skills to list.
        ws = (
            [m.name for m in await workspace_skill_metas(files, inv, ctx.context.agent_folder)]
            if files is not None and inv is not None
            else []
        )
        if ws:
            return f"error: unknown skill {name!r}. available skills: {', '.join(ws)}"
        return "error: read_skill is only available in an App workspace turn"
    try:
        out = load_skill(slug, profile, name)
    except SkillError as e:
        declared = _declared_shared_skills(slug)
        names = [m.name for m in merged_profile_skills(slug, profile, declared)]
        if files is not None and inv is not None:
            names += [
                m.name for m in await workspace_skill_metas(files, inv, ctx.context.agent_folder)
            ]
        avail = ", ".join(sorted(set(names))) or "(none)"
        return f"error: {e}. available skills: {avail}"
    record_skill(ctx.context, name, "profile")
    return out


async def save_skill_impl(
    ctx: RunContextWrapper[AgentToolContext], name: str, description: str, body: str
) -> str:
    """Save a reusable skill into THIS workspace so you (and the user) can load it
    later with `read_skill`. Use this once the user has approved a skill you drafted
    together — it captures a repeatable procedure, the terminology, and the preferred
    output style for a kind of task.

    `name` is a short title (it's slugified to kebab-case — e.g. "SMT Reflow Triage"
    → `smt-reflow-triage`); `description` is a one-line "when to use this" shown in the
    skill index; `body` is the methodology in markdown. This owns the file format, so
    you only supply these three fields — it can't be silently dropped by a bad
    frontmatter. Re-saving the same name overwrites (refine freely). For a skill that
    needs reference docs or scripts, write them with `write_file` into the same
    `.skill/<name>/` folder (e.g. `.skill/<name>/references/…`, `.skill/<name>/scripts/…`)
    and point to them from the body. Returns a confirmation or an `error:` note."""
    for verb in TOOL_VERBS["save_skill"]:
        if (denied := authorize_tool(ctx.context, verb)) is not None:
            return denied
    from ..apps.skills import (
        SKILL_BODY_CAP,
        WORKSPACE_SKILL_DIR,
        render_skill_md,
        slugify_skill_name,
    )

    files = ctx.context.files
    inv = ctx.context.investigation_id
    if files is None or inv is None:
        return "error: save_skill needs a workspace (none on this turn)"
    slug = slugify_skill_name(name)
    if not slug:
        return f"error: {name!r} has no letters or digits to make a skill name from"
    if len(body) > SKILL_BODY_CAP:
        return (
            f"error: skill body is {len(body)} chars, over the {SKILL_BODY_CAP} cap — "
            "split it into smaller skills"
        )
    path = f"/{WORKSPACE_SKILL_DIR}/{slug}/SKILL.md"
    await files.write(inv, path, render_skill_md(slug, description, body).encode("utf-8"))
    return (
        f"saved skill '{slug}' to {rel_path(path)}. Load it any time with "
        f"read_skill('{slug}'). "
        "To reuse it elsewhere, download the .skill folder from the Skills panel."
    )


#: How much of the change since the current version a refused publish shows
#: the model to draft a release note from: enough for a skill's text, bounded
#: so a large folder cannot flood the turn.
_RELEASE_NOTE_DIFF_CAP = 6000

#: The longest release note `publish_skill` stores. It is the commit message,
#: read back in every history view and in every behind copy's skill listing,
#: so a pasted diff would sit in all of them for good.
RELEASE_NOTE_MAX = 2000


def release_note_needed(name: str, change: str) -> str:
    """`publish_skill`'s reply to a new version sent without a note
    (plan-skill-hub-release-notes D2). One function, so the `skill_eval` double
    answers in exactly these words."""
    return (
        f"not published yet — this is a new version of your '{name}', and a new version "
        "needs a release note telling the people who installed it what changed. Draft a "
        "short one from the change below (what was added, what changed, what to watch "
        "for), show it to the user and ask them to confirm or edit it, then call "
        f"publish_skill('{name}', release_note=...) again with it.\n\nChanged since the "
        f"current version:\n```\n{change}\n```"
    )


def _changes_since(current: Mapping[str, bytes], new: Mapping[str, bytes]) -> str:
    """What `new` changes over `current`, per file: added / removed / changed.
    A changed or added text file comes with its diff (an added one as added
    lines, so a note can say what it holds); a removed one gets its status line
    only (unlike the hub's diff — a note says what is gone, not what it said),
    and so does a binary one or one over the hub's `DIFF_TEXT_CAP` on either
    side, as the hub's own diff does — difflib over a whole 20 MiB file is
    seconds of CPU. The result is capped at `_RELEASE_NOTE_DIFF_CAP`. Blocking: call it
    through `asyncio.to_thread`."""
    import difflib

    from ..apps.skill_hub import DIFF_TEXT_CAP

    parts: list[str] = []
    for path in sorted(current.keys() | new.keys()):
        old, now = current.get(path), new.get(path)
        if old == now:
            continue
        status = "added" if old is None else "removed" if now is None else "changed"
        if status == "removed":
            parts.append(f"{path}: removed")
            continue
        if len(old or b"") > DIFF_TEXT_CAP or len(now or b"") > DIFF_TEXT_CAP:
            parts.append(f"{path}: {status} (too large to show)")
            continue
        parts.append(f"{path}: {status}")
        try:
            a = (old or b"").decode("utf-8").splitlines()
            b = (now or b"").decode("utf-8").splitlines()
        except UnicodeDecodeError:
            continue  # not text: the status line says it
        parts.extend(list(difflib.unified_diff(a, b, lineterm="", n=1))[2:])
        if sum(len(x) + 1 for x in parts) > _RELEASE_NOTE_DIFF_CAP:
            break
    if not parts:
        return "No file differs from the current version."
    text = "\n".join(parts)
    if len(text) > _RELEASE_NOTE_DIFF_CAP:
        text = text[:_RELEASE_NOTE_DIFF_CAP] + "\n… (the rest of the change is not shown)"
    return text


async def publish_skill_impl(
    ctx: RunContextWrapper[AgentToolContext], name: str, release_note: str | None = None
) -> str:
    """Publish one of THIS workspace's skills (a `.skill/<name>/` folder) to the
    skill hub, where every user of the platform can find it and install it into
    their own items. Use it when the user asks to share, publish or upload a
    skill — and only after they have said which one.

    `name` is the folder name under `.skill/` (the same name `read_skill` loads).
    Before anything is published the folder is checked for the traps that make a
    skill silently useless (frontmatter name ≠ folder, no description, a body
    over the cap, a `references/` file the body names but does not ship, a script
    that does not parse) — those come back as an `error:` naming each one, and
    nothing is published until they are fixed. A well-formed skill is then read by an AI
    reviewer whose notes are returned to you: relay them to the user verbatim,
    they are suggestions, not blockers — the skill IS published either way.

    Publishing the same name again replaces your earlier version. A folder
    installed from someone else's skill hub entry publishes as a fork of theirs.
    The entry is public by default. Returns a confirmation or an `error:` note.

    `release_note` tells the people who installed the skill what this version
    changes. Send `null` unless the user has approved a note: a new version of
    an entry that already exists then publishes nothing and the reply shows
    what changed since the current version — draft a short note from that
    (what was added, changed, what to watch for), confirm it with the user,
    then call again with the text they approved (at most 2000 characters). A
    first version needs none."""
    for verb in TOOL_VERBS["publish_skill"]:
        if (denied := authorize_tool(ctx.context, verb)) is not None:
            return denied
    import msgspec

    from ..api.skill_review import SkillReviewUnavailable
    from ..apps.skill_hub import (
        mint_entry_id,
        referenced_tools,
        skill_description,
        skill_size_problem,
        validate_skill_payload,
    )
    from ..apps.skill_payload import ORIGIN_FILE, SkillOrigin
    from ..apps.skills import (
        WORKSPACE_SKILL_DIR,
        workspace_skill_metas,
        workspace_skill_origin,
        workspace_skill_payload,
    )

    c = ctx.context
    files, inv = c.files, c.investigation_id
    if files is None or inv is None:
        return "error: publish_skill needs a workspace (none on this turn)"
    hub, review_via = c.skill_hub, c.review_skill_via
    if hub is None or review_via is None or c.app_slug is None:
        return "error: publish_skill is only available in an App workspace turn"
    if not c.acting_user:
        return "error: publish_skill needs a signed-in user to own the entry (none on this turn)"

    # The cap first, from sizes alone: a folder over it is refused before a
    # byte of it is read (review round 2 — the check used to come after the
    # whole folder was in memory). `.origin` is the copy's, not the skill's.
    folder = f"/{WORKSPACE_SKILL_DIR}/{name}/"
    manifest_path = folder + ORIGIN_FILE
    sizes = dict(await files.stat_all(inv, folder))
    manifest_size = sizes.pop(manifest_path, 0)
    if (too_big := skill_size_problem(sizes)) is not None:
        return f"error: not published — {too_big}"
    payload = await workspace_skill_payload(files, inv, name)
    if not payload:
        have = ", ".join(m.name for m in await workspace_skill_metas(files, inv)) or "(none)"
        return f"error: no skill folder .skill/{name}/ in this workspace. Skills here: {have}"
    # Structure first, and ALL of it: each of these installs as nothing, with no
    # error anywhere, so the publisher hears the whole list now rather than one
    # item per round trip. No model is spent on a skill that cannot load.
    if problems := validate_skill_payload(name, payload):
        return "error: not published — fix these first:\n" + "\n".join(f"- {p}" for p in problems)
    skill_md = payload["SKILL.md"].decode("utf-8")
    tools = referenced_tools(skill_md, _IMPLS)

    # Lineage from `.origin` (plan: fork / revision / root). A copy of someone
    # else's entry is a fork of it; a copy of the publisher's own is a new
    # revision of theirs (`publish` resolves that by name); a copy whose
    # upstream cannot be READ by the publisher — deleted, or taken private
    # since they installed it — is a root: Q10, what cannot be read is gone
    # (and its owner is never named).
    forked_from, forked_owner = "", ""
    origin = await workspace_skill_origin(files, inv, name)
    if origin is not None and origin.source == "hub" and origin.entry:
        _state, upstream = hub.state_for(origin.entry, c.acting_user)
        if upstream is not None and upstream.owner != c.acting_user:
            forked_from, forked_owner = origin.entry, upstream.owner
    existed = hub.find(c.acting_user, name)
    if forked_from and existed is not None:
        # Two rules both apply: `owner/name` says "a revision of yours",
        # `.origin` says "a fork of theirs". Taking the first silently
        # overwrote the user's own entry with someone else's content and
        # recorded no lineage (review round 1). Unless the existing entry IS
        # the fork (a re-publish of it), refuse and name both.
        mine = hub.get(existed)
        if mine is None or mine.forked_from != forked_from:
            return (
                f"error: not published — you already publish a skill named {name!r}, and this "
                f"folder was installed from {forked_owner}'s {name!r}. Publishing it would replace "
                "yours with theirs. Rename the folder to publish it as a fork under another name, "
                "or remove its `.origin` file to publish it as a new version of your own."
            )

    # A new version tells the people who installed the earlier one what it
    # changes (plan-skill-hub-release-notes D2): without a note nothing is
    # published — before the room check and the review, so neither is spent —
    # and the change since the current version comes back to draft it from.
    note = (release_note or "").strip()
    if len(note) > RELEASE_NOTE_MAX:
        return (
            f"error: not published — the release note is {len(note)} characters; it can be "
            f"at most {RELEASE_NOTE_MAX}. It is what the people who installed this skill read "
            "before updating: what changed and what to watch for, not the diff."
        )
    if existed is not None and not note:
        before = await hub.payload_of(existed)
        return release_note_needed(name, await asyncio.to_thread(_changes_since, before, payload))

    # After the publish the folder's manifest is rewritten to the entry it
    # just became (below) — but only where that changes nothing about what the
    # folder IS in this item: the publisher's own work (no manifest yet) or a
    # hub copy (a fork must track the fork, not the root). A PACKAGE copy keeps
    # its package manifest: publishing changes what the hub holds, never this
    # folder's source or default-on (review round 3 — rewriting it flipped a
    # materialized default-off skill on, the #589 invariant from the other
    # side).
    tracks_entry = origin is None or origin.source == "hub"
    if tracks_entry:
        # That rewrite is the one write this tool makes into the workspace, so
        # its room is checked BEFORE the reviewer is spent and the entry goes
        # live — a `WorkspaceFull` raised at the end reported "workspace full"
        # over a publish that had happened (review round 2). Checked as the
        # facade's own rule would at write time: by GROWTH over the manifest
        # already there (a re-publish replaces one of the same length, which
        # passes on a full workspace), asking rather than charging
        # (`record=False` — nothing is written yet). The size does not depend
        # on which id or commit the manifest names (`mint_entry_id` mints them
        # all one length; a commit is always a 40-hex sha1).
        probe = SkillOrigin(
            source="hub", files={}, entry=existed or mint_entry_id(), commit="0" * 40
        )
        growth = len(msgspec.json.encode(probe)) - manifest_size
        for refusal in await files.room_refusals(inv, growth, record=False):
            raise refusal

    # The review is the gate (Q9): a review that did not happen is not a pass.
    try:
        review = await review_via(c, name, payload, _delegation(ctx))
    except SkillReviewUnavailable as e:
        return (
            f"error: not published — the review service could not review it ({e}). "
            "Nothing was written; ask the user to try again later."
        )

    entry_id = await hub.publish(
        owner=c.acting_user,
        name=name,
        description=skill_description(skill_md),
        source_item=inv,
        source_app=c.app_slug,
        source_profile=c.template_profile or "",
        payload=payload,
        referenced_tools=tools,
        review=review,
        forked_from=forked_from,
        release_note=note,
    )
    # The folder now tracks the entry it just became (review round 1): its
    # manifest is rewritten to the version just published, so the Skills panel
    # does not offer an "update" to the very copy the update came from, and a
    # published fork tracks the fork rather than the root it was installed
    # from. Under `tracks_entry` only: from here on such a folder is a copy of
    # its own entry — a re-publish from another item shows up as an update,
    # and Refresh brings it. A package copy keeps tracking the package.
    manifest_unwritten = False
    if tracks_entry:
        published = hub.get(entry_id)
        assert published is not None  # it was just written
        manifest = msgspec.json.encode(hub.copy_manifest(entry_id, published))
        try:
            await files.write(inv, manifest_path, manifest)
        except WorkspaceFull:
            # The room was there when this started and is gone now (something
            # else wrote during the review). The entry IS live, so the reply
            # below is still the reply — with the reviewer's notes, which are
            # the review — plus what was not written: "workspace full" alone
            # would read as "not published".
            manifest_unwritten = True
    how = (
        "updated your earlier version"
        if existed is not None
        else f"a fork of {forked_owner}'s '{name}'"
        if forked_from
        else "new"
    )
    # Paragraphs, joined by a blank line (plan-skill-hub-ui-polish D15): the
    # reply is markdown to whoever reads it — the model relays it, the chat
    # renders it — and a sentence one newline after a bullet list is a lazy
    # continuation of the LAST NOTE, not a sentence. The notes are one
    # paragraph of their own: a list.
    lines = [f"published skill '{name}' to the skill hub ({how}; entry {entry_id})."]
    if review.notes:
        lines.append(
            f"The reviewer ({review.model or 'AI'}) left {len(review.notes)} note(s) — "
            "relay them to the user as suggestions:"
        )
        lines.append("\n".join(f"- {n}" for n in review.notes))
    else:
        lines.append(f"The reviewer ({review.model or 'AI'}) had nothing to flag.")
    if tools:
        lines.append(
            f"It mentions these tools: {', '.join(tools)} — an App without them cannot follow it."
        )
    if manifest_unwritten:
        lines.append(
            f"BUT the workspace is full, so its manifest `{rel_path(manifest_path)}` could not "
            "be written: this folder does not yet know it is a copy of that entry. Free some "
            "space (delete_file) and publish it again to write it — that runs the review again "
            "and stores the same files as a new version."
        )
    # Read back, not assumed: a re-publish keeps the entry's permission, so
    # one the owner had unpublished stays private — saying "public" there
    # would be false in the one direction that matters.
    published = hub.get(entry_id)
    visibility = published.permission.visibility if published is not None else "public"
    if visibility == "private":
        lines.append(
            "It is UNPUBLISHED (private): only the owner can see it, because it was taken "
            "down earlier — the owner can republish it on the skill hub page."
        )
    elif visibility == "restricted":
        lines.append("It is visible to the people on its access list (restricted).")
    else:
        lines.append("It is public: everyone on the platform can find and install it.")
    # The chat draws the entry's live card from this marker, as it does for
    # `show_skill_hub_entry`: the person can open what they just published.
    return "\n\n".join(lines) + SKILL_HUB_ENTRY_MARKER + json.dumps({"entry_id": entry_id})


async def install_skill_impl(ctx: RunContextWrapper[AgentToolContext], entry_id: str) -> str:
    """Install a skill from the skill hub into THIS workspace, as `.skill/<name>/`,
    so it is loadable with `read_skill` from the next turn on. Use it after the
    user has picked an entry (by id, from `search_skill_hub` or the skill hub
    page) and said to install it.

    The copy keeps a note of where it came from, so the Skills panel can offer
    an update when the publisher re-publishes, and Refresh brings it. A skill
    written for another App may name tools this App does not have — the reply
    says which, and the choice is the user's: it is installed either way.

    Refuses, without touching anything, when this workspace already has a
    `.skill/<name>/` folder of that name (remove or rename it first), and when
    there is no such entry. Returns a confirmation or an `error:` note."""
    for verb in TOOL_VERBS["install_skill"]:
        if (denied := authorize_tool(ctx.context, verb)) is not None:
            return denied
    from ..apps.skill_hub import missing_tools_for
    from ..apps.skills import install_hub_skill, skill_folder_in_the_way

    c = ctx.context
    files, inv = c.files, c.investigation_id
    if files is None or inv is None:
        return "error: install_skill needs a workspace (none on this turn)"
    hub = c.skill_hub
    if hub is None or c.app_slug is None:
        return "error: install_skill is only available in an App workspace turn"
    # Q10: an entry this person may not read IS one that does not exist, and
    # the two are worded identically so a refusal never says "exists, not for
    # you".
    _state, entry = hub.state_for(entry_id, c.acting_user)
    if entry is None:
        return f"error: no skill hub entry {entry_id!r} — check the id, or search again."
    name = entry.name
    if taken := await skill_folder_in_the_way(files, inv, hub, name, c.acting_user):
        return f"error: {taken.sentence()}."
    await install_hub_skill(files, inv, hub, entry_id)
    hub.usage.install(entry_id, user=c.acting_user, item=inv)
    lines = [
        f"installed skill '{name}' (by {entry.owner}, written in the {entry.source_app} App) "
        f"into .skill/{name}/. It is in the skill index from the next turn on; load it any "
        f"time with read_skill('{name}')."
    ]
    if missing := missing_tools_for(entry.referenced_tools, c.app_slug):
        lines.append(
            f"Note: it mentions {', '.join(missing)}, which this App does not have — parts of "
            "it may not be followable here. Tell the user."
        )
    if entry.review.notes:
        lines.append("The publish-time review noted:")
        lines.append("\n".join(f"- {n}" for n in entry.review.notes))
    # Paragraphs (D15) — see publish_skill_impl.
    return "\n\n".join(lines)


#: How many skill hub entries one search shows before it asks for a narrower
#: query. A skill's whole listing is a few lines; 25 keeps a bare `search("")`
#: on a busy hub inside a screen rather than a tool-output cap.
SEARCH_SKILL_HUB_LIMIT = 25


async def show_skill_hub_entry_impl(ctx: RunContextWrapper[AgentToolContext], entry_id: str) -> str:
    """Show one skill hub entry to the user as a live card in the chat: its
    name, who published it, what it does, how often it has been installed and
    used, which of its tools this App lacks, what its review said, and an
    Install button. Use it when you recommend a skill — after
    `search_skill_hub` — so the user decides from the card rather than from
    your summary. `entry_id` is the id a search hit shows."""
    import json

    c = ctx.context
    hub = c.skill_hub
    if hub is None or c.app_slug is None:
        return "error: show_skill_hub_entry is only available in an App workspace turn"
    _state, entry = hub.state_for(entry_id, c.acting_user)
    if entry is None:
        return f"error: no skill hub entry {entry_id!r} — check the id, or search again."
    said = (
        f"{entry.owner}/{entry.name} is now displayed in the chat as a card — the user can "
        "read it there and install it with one press."
    )
    return f"{said}{SKILL_HUB_ENTRY_MARKER}{json.dumps({'entry_id': entry_id})}"


def _times(n: int) -> str:
    return f"{n} time{'' if n == 1 else 's'}"


async def search_skill_hub_impl(ctx: RunContextWrapper[AgentToolContext], query: str) -> str:
    """Find skills other users have published to the skill hub. Use it when the
    user asks whether a skill for some task exists, or wants to install one.

    `query` matches the skill's name and description (case-insensitive); an
    empty query lists everything. Each hit shows `owner/name`, the description,
    which App it was written in, and the ENTRY ID that `install_skill` and
    `show_skill_hub_entry` take. Forks are listed under the skill they were
    forked from. Each hit also says how often it was installed and used,
    whether this item already has it, when its current version was published,
    and what its review said — what to weigh when the user asks which one to
    install. A hit also says which of the tools it mentions this App does not
    have — tell the user before installing such a skill; parts of it may not
    be followable here.
    """
    import datetime

    from ..apps.skill_hub import matches_query, missing_tools_for, nest_forks
    from ..apps.skill_hub_git import GitError
    from ..apps.skills import hub_entries_here

    c = ctx.context
    hub = c.skill_hub
    if hub is None or c.app_slug is None:
        return "error: search_skill_hub is only available in an App workspace turn"
    hits = [(i, e) for i, e in hub.visible(c.acting_user) if matches_query(e, query)]
    if not hits:
        return (
            f"no skill hub entry matches {query!r}. The user can publish one of this "
            "workspace's skills with publish_skill."
        )
    # Roots first, each followed by its forks — a fork whose root is not in the
    # hits (filtered out, or unreadable to this viewer) stands on its own.
    by_id = {i: e for i, e in hits}
    ordered: list[tuple[str, SkillHubEntry, bool]] = []
    for root, forks in nest_forks(by_id):
        ordered.append((root, by_id[root], False))
        ordered += [(j, by_id[j], True) for j in forks]
    shown = ordered[:SEARCH_SKILL_HUB_LIMIT]
    # What the user weighs in choosing one (plan-skill-hub-history A2): how much
    # it is used, whether this item already has it, how recent its version is,
    # and what its review said.
    counts = await asyncio.to_thread(hub.usage.totals, [i for i, _e, _f in shown])
    # "Already installed here" reads the item's `.skill/` folders — item
    # content, so only for a speaker who may read it (round 2); the hits
    # themselves are the skill hub's, scoped to the speaker already.
    here = (
        await hub_entries_here(c.files, c.investigation_id)
        if c.files and c.investigation_id and authorize_tool(c, "read_content") is None
        else set()
    )

    async def published(entry_id: str, commit: str) -> tuple[str, datetime.date | None]:
        # One entry's broken repo costs that hit its date, not the whole search.
        try:
            return entry_id, (await hub.repos.committed_at(entry_id, commit)).date()
        except GitError:
            return entry_id, None

    found = await asyncio.gather(*(published(i, e.commit) for i, e, _f in shown if e.commit))
    dates = dict(found)
    lines = [f"{len(hits)} skill hub entr{'y' if len(hits) == 1 else 'ies'} match {query!r}:"]
    for i, e, is_fork in shown:
        lineage = ""
        if e.forked_from:
            # As the SPEAKER may know the root: a root taken private reads
            # "(fork)" exactly like a deleted one (Q10), never its owner's name.
            _state, root = hub.state_for(e.forked_from, c.acting_user)
            lineage = f" (fork of {root.owner}/{root.name})" if root is not None else " (fork)"
        indent = "  ↳ " if is_fork else "- "
        lines.append(
            f"{indent}{e.owner}/{e.name}{lineage} — {e.description} "
            f"[written in {e.source_app}; id {i}]"
        )
        installs, uses = counts[i]
        updated = dates.get(i)
        facts = [
            f"installed {_times(installs)}, used {_times(uses)}",
            *(["already installed in this item"] if i in here else []),
            *([f"last updated {updated.isoformat()}"] if updated else []),
            f"review notes: {'; '.join(e.review.notes)}" if e.review.notes else "review: no notes",
        ]
        lines.append("    " + " · ".join(facts))
        if missing := missing_tools_for(e.referenced_tools, c.app_slug):
            lines.append(f"    mentions {', '.join(missing)}, which this App lacks")
    if len(ordered) > SEARCH_SKILL_HUB_LIMIT:
        lines.append(f"… and {len(ordered) - SEARCH_SKILL_HUB_LIMIT} more — narrow the query.")
    return "\n".join(lines)


async def save_subagent_impl(
    ctx: RunContextWrapper[AgentToolContext],
    name: str,
    description: str,
    tools: list[str],
    body: str,
) -> str:
    """Save a sub-agent into THIS workspace so you can delegate to it with
    `run_agent` — including later in this same reply.

    Use this when a kind of sub-task keeps coming back: reading long logs,
    surveying a directory, drafting something to a fixed shape. `name` is a short
    title (slugified — "Log Digger" becomes `log-digger`); `description` is the
    one-line "when would I use this" that the delegation index shows YOU, so
    write it for the caller, not for the sub-agent; `tools` is the subset it may
    use, and can only name tools you hold yourself; `body` is its system prompt —
    say what to do and what to report back, because it starts with an EMPTY
    context and answers once.

    This owns the file format, so a sub-agent you save is always one you can
    call — it cannot be silently dropped by malformed frontmatter. Re-saving the
    same name overwrites, so refine freely. Returns a confirmation, or an
    `error:` note naming exactly what to fix."""
    if (denied := authorize_tool(ctx.context, "edit_content")) is not None:
        return denied
    from ..apps.subagents import (
        SUBAGENT_FORBIDDEN_TOOLS,
        WORKSPACE_AGENT_DIR,
        round_trip,
        slugify_subagent_name,
    )

    files = ctx.context.files
    inv = ctx.context.investigation_id
    if files is None or inv is None:
        return "error: save_subagent needs a workspace (none on this turn)"
    slug = slugify_subagent_name(name)
    if not slug:
        return f"error: {name!r} has no letters or digits to make a sub-agent name from"
    if not description.strip():
        # The same argument as the empty body below, and it bites harder: the
        # description is the ONLY thing the calling agent picks by, so an empty
        # one is a sub-agent listed in the index that nobody can tell when to use.
        return (
            "error: a sub-agent needs a description — it is the one line the "
            "delegation index shows, so write when you would use this one."
        )
    if not body.strip():
        # An empty body still loads and still lists, so the failure surfaces as a
        # sub-agent that answers from nothing — indistinguishable, to the caller,
        # from one that simply answered badly.
        return (
            "error: a sub-agent needs instructions — `body` is its whole system prompt. "
            "Say what it should do and what to report back."
        )
    # Tools outside the ceiling are REFUSED, not quietly trimmed. A sub-agent that
    # starts out believing it holds `exec` and then finds it missing fails in a way
    # its caller cannot read; being told now is what lets the agent pick another way.
    # "Outside" is judged by the same rule the loader clamps with (`narrow_entries`),
    # at either granularity: a turn holds package tools as `pkg:cmd` units, and a
    # definition may still say `pkg` — meaning what the turn holds of it.
    from ..tooling.catalog import narrow_entries

    allowed = _subagent_tool_ceiling(ctx.context)
    if allowed is not None and (
        outside := sorted(t for t in tools if not narrow_entries([t], allowed))
    ):
        # Two rules wearing one sentence. "it can only use tools you hold
        # yourself" was said for the four a sub-agent may NEVER hold — which the
        # parent is usually holding, so the agent can check the reason and find
        # it false. A refusal whose stated cause is untrue invites a retry of the
        # same call; the ceiling subtracts the two sets for different reasons, so
        # the message has to as well.
        never = [t for t in outside if t in SUBAGENT_FORBIDDEN_TOOLS]
        unheld = [t for t in outside if t not in SUBAGENT_FORBIDDEN_TOOLS]
        why = []
        if never:
            why.append(
                f"{', '.join(never)} belongs to this conversation, not to a delegated task, "
                "so no sub-agent may hold it"
            )
        if unheld:
            why.append(f"you are not holding {', '.join(unheld)} yourself")
        return (
            f"error: cannot grant {', '.join(outside)} to a sub-agent — {'; and '.join(why)}. "
            f"Available: {', '.join(sorted(allowed)) or 'none'}"
        )
    # The promise in this docstring, checked rather than asserted: render it and
    # read it back with the real loader before anything is written. Owning the
    # format is not the same as owning what the caller puts INTO it.
    if (checked := round_trip(slug, description, tools, body)).reason is not None:
        return f"error: {checked.reason}"
    path = f"/{WORKSPACE_AGENT_DIR}/{slug}/AGENT.md"
    await files.write(inv, path, checked.rendered.encode("utf-8"))
    # Splice it into THIS turn's index. `run_agent` re-reads the workspace when a
    # name misses, which covers a brand-new sub-agent — but re-saving an existing
    # one is a HIT, so without this the turn would keep running the old body
    # while this tool says "re-saving overwrites, so refine freely". Delegating,
    # reading a poor report and refining is the obvious loop; silently discarding
    # the refinement is the worst way to lose it.
    #
    # `checked.parsed` is the definition the round-trip check already parsed —
    # re-parsing here produced a branch that could never be false, which the
    # 100% gate would have failed on.
    # Spliced with the SAME clamp the loader applies to a file it reads: the
    # index is what `run_agent` delegates from for the rest of this turn, and a
    # bare package name that the refusal above accepted (it means "what this
    # turn holds of it") must reach the index already narrowed to that.
    from ..apps.subagents import clamp_tools

    others = tuple(d for d in ctx.context.subagent_defs if d.name != slug)
    ctx.context.subagent_defs = tuple(
        sorted((*others, clamp_tools(checked.parsed, allowed)), key=lambda d: d.name)
    )
    saved = f"saved sub-agent '{slug}' to {rel_path(path)}."
    # Through the SAME predicate `build_tools` and the delegation index use. This
    # was a third reader that simply assumed, so a per-item toggle switching
    # `run_agent` off while leaving this tool on made the confirmation walk the
    # model into calling a tool absent from its own payload.
    cfg = ctx.context.agent_config
    if not delegation_is_available(cfg.allowed_tools if cfg is not None else None, True):
        return (
            f"{saved} You are not holding run_agent on this turn, so you cannot delegate to "
            "it yourself — it is saved, and a turn that holds run_agent can call it."
        )
    return (
        f"{saved} Delegate to it with run_agent('{slug}', <a self-contained task>) — "
        "it is callable now, including in this reply."
    )


def _subagent_tool_ceiling(ctx: AgentToolContext) -> set[str] | None:
    """What a sub-agent saved on this turn may be granted: what THIS turn holds,
    minus what no sub-agent may ever hold. ``None`` ⇒ nothing to check against (a
    synthetic slug and a config that named no tools) — the load-time clamp in
    ``apps.subagents.clamp_tools`` still applies either way.

    Derived from the TURN rather than from the App alone, because otherwise a
    per-item tool toggle becomes a suggestion: turning `exec` off for an item has
    to turn it off for the sub-agents that item's agent writes, too."""
    from ..apps.subagents import SUBAGENT_FORBIDDEN_TOOLS

    held = ctx.agent_config.allowed_tools if ctx.agent_config is not None else None
    # What the turn HOLDS, alone — not intersected with the profile. A per-item
    # force-ON deliberately re-adds a tool the profile narrowed away
    # (`_apply_tool_prefs` ceilings on the APP, not the profile), so intersecting
    # refused `exec` to an agent that was holding `exec`, with a message reading
    # "it can only use tools you hold yourself". The resolved list already IS the
    # answer to "what may this turn do"; anything further is a second, wrong rule.
    # Only when there is no resolved list does the profile stand in for it.
    ceiling = held_tool_names(held, ctx.app_slug, ctx.template_profile)
    if ceiling is None:
        return None
    # Minus what a sub-agent can never hold, so those are REFUSED by name like
    # any other over-reach. Accepting them and stripping them later is the
    # quiet trim this tool's own rule forbids — and the refusal's "Available:"
    # line would otherwise advertise them.
    return ceiling - SUBAGENT_FORBIDDEN_TOOLS


def held_tool_names(
    allowed: list[str] | None, app_slug: str | None, profile: str | None
) -> set[str] | None:
    """What a turn is HOLDING, in the names a model can actually call. ``None``
    (skip the clamp) when neither source can answer.

    One function because there were two copies of this three-line rule —
    `_subagent_tool_ceiling` (which refuses a sub-agent definition naming a tool
    the parent does not hold) and `_subagent_defs`' clamp (which strips one from
    a definition already saved). Renaming in only the first made them disagree
    in the worst possible direction: `save_subagent` accepted `list_files`,
    answered "callable now", and the clamp then handed the sub-agent nothing.

    A THIRD reader, `_live_subagent_defs`, clamps with `_subagent_tool_ceiling`
    — this set MINUS `SUBAGENT_FORBIDDEN_TOOLS` — so `run_agent`'s live re-read
    is deliberately stricter than the turn's frozen index. That difference is
    the sub-agent rule, not this one, and `subagent_run` strips those again in
    the child either way.

    The rename is applied to a STORED list only. The profile branch reads
    authored manifest files, where a legacy name would be a config error rather
    than old data, and normalising it would silently change a validator and a
    clamp on a case no shipped manifest can produce."""
    if allowed is not None:
        return {LEGACY_TOOL_RENAMES.get(t, t) for t in allowed}
    return _profile_tool_ceiling(app_slug, profile)


def _profile_tool_ceiling(
    app_slug: str | None, profile: str | None, packages: Sequence[PackageInfo] = ()
) -> set[str] | None:
    """The tools a turn in this App profile holds BY DEFAULT — the App's ``agent.tools``
    ceiling narrowed by the profile's ``tools`` override. The fallback answer of
    `held_tool_names` when the turn's own list is not known — which feeds the
    sub-agent clamps (`_subagent_defs`, `_live_subagent_defs`) and `save_subagent`'s
    refusal.
    Not what a workflow step is judged by: the item's picker can switch on anything in
    the App's list, so that is `_app_tool_ceiling`. ``None`` (skip the clamp) for a
    synthetic / unreadable slug.

    Brought to COMMAND granularity when the caller has the package list
    (``expand_entries``); without packages it keeps the bare names, which read
    as "the whole package" everywhere they are used."""
    if app_slug is None or profile is None:
        return None
    from msgspec import UNSET

    from ..apps.manifest import load_app_manifest
    from ..apps.profiles import load_profile
    from ..tooling.catalog import expand_entries

    try:
        app_tools = set(load_app_manifest(app_slug).agent.tools)
    except (FileNotFoundError, ModuleNotFoundError, OSError):
        return None
    pm_tools = load_profile(app_slug, profile).tools
    # NOT renamed. This ceiling comes from authored manifest files, not from
    # stored config, and it feeds the sub-agent clamps and `save_subagent`'s
    # refusal (through `held_tool_names`). No shipped manifest names a legacy
    # tool, so normalising here would change them on a case none can be handed.
    ceiling = (set(pm_tools) & app_tools) if pm_tools is not UNSET else app_tools
    return set(expand_entries(sorted(ceiling), packages))


def _app_tool_ceiling(
    app_slug: str | None, packages: Sequence[PackageInfo] = ()
) -> set[str] | None:
    """The tools a WORKFLOW step may name in this App: the App's ``agent.tools``
    — the same list `AppCatalog.resolve` hands an item as its ``tool_ceiling``,
    i.e. everything the item's tool picker can switch on. Not the profile's
    ``tools``: that is the profile's DEFAULT set, and a tool it leaves off is
    still one the item's author can switch on and use by hand, so refusing it
    in a workflow refused what the author could do (the #323 Q4 rule is "no
    more than by hand", not "no more than the default"). At run time a node is
    still narrowed to what the item holds (`TurnContextBuilder._finalized`).

    ``None`` (skip the clamp) for a synthetic / unreadable slug. Brought to
    command granularity with ``packages`` exactly as `_profile_tool_ceiling`."""
    if app_slug is None:
        return None
    from ..apps.manifest import load_app_manifest
    from ..tooling.catalog import expand_entries

    try:
        app_tools = load_app_manifest(app_slug).agent.tools
    except (FileNotFoundError, ModuleNotFoundError, OSError):
        return None
    return set(expand_entries(sorted(app_tools), packages))


async def save_workflow_impl(
    ctx: RunContextWrapper[AgentToolContext], id: str, workflow_json: str
) -> str:
    """Save a workflow you co-designed with the user into THIS workspace so it can be run,
    downloaded to hand off, or promoted to a default. A workflow is DATA, not code (#323):
    a small ordered set of steps — `agent` (an LLM turn), `sandbox` (a command), `gate` (a
    human approval), `capability` (file into a collection / write a context card), and
    `map` (repeat over uploaded files) — that the platform interprets, so it's safe to run.
    The `author-workflow` skill walks you through drafting one with the user.

    `id` is a short name (kebab-cased to the filename + id); `workflow_json` is the full
    workflow.json text. This VALIDATES it before saving — if a step type, phase, capability,
    check, or `{variable}` is off, it returns the problems so you can fix and re-save (don't
    guess; address each one). Re-saving the same id overwrites. On success the user can Run
    it, download `.workflows/` to reuse elsewhere, or you can put it on a clock with
    `save_schedules`."""
    for verb in TOOL_VERBS["save_workflow"]:
        if (denied := authorize_tool(ctx.context, verb)) is not None:
            return denied
    from ..workflow.workspace_store import (
        RESERVED_WORKFLOW_ID,
        save_workspace_workflow,
        slugify_workflow_id,
        validate_workflow_json,
        workspace_workflow_bytes,
    )

    files = ctx.context.files
    inv = ctx.context.investigation_id
    if files is None or inv is None:
        return "error: save_workflow needs a workspace (none on this turn)"
    slug = slugify_workflow_id(id)
    if not slug:
        return f"error: {id!r} has no letters or digits to make a workflow id from"
    if slug == RESERVED_WORKFLOW_ID:
        # Before validating: the name is wrong whatever the body says, and
        # `save_workspace_workflow` would refuse it anyway — this is the
        # sentence that tells the model what to do instead.
        return (
            f"error: {slug!r} is the name of this item's schedules file, not a workflow id — "
            "pick another id. To put a workflow on a clock, call save_schedules."
        )
    # Judged against the App's tools only, not this turn's own list: the turn
    # saving may be a sub-agent, an agent copy's chat or a workflow node, each
    # holding a narrower list than the item's tool picker — refusing by that
    # list would call a tool "off" that the picker shows on.
    ceiling = _app_tool_ceiling(ctx.context.app_slug, ctx.context.packages)
    workflow, errs = validate_workflow_json(workflow_json, tool_ceiling=ceiling)
    if workflow is None or errs:
        return "error: the workflow has problems — fix these and save again:\n- " + "\n- ".join(
            errs
        )
    path = await save_workspace_workflow(files, inv, slug, workflow)
    await _workflow_written(ctx, inv, path, workspace_workflow_bytes(slug, workflow))
    return (
        f"saved workflow '{slug}' to {rel_path(path)}. The user can Run it from this "
        "item, or download "
        "the .workflows folder from the Workflows panel to reuse or hand it to the dev team. "
        # The moment a workflow exists is the moment "and every night?" comes up
        # — name the next tool here rather than leave it to be discovered.
        f"To run it on a clock (nightly, every Monday, …) call save_schedules with `run: {slug!r}`."
    )


def _runs_as_said(user: str) -> str:
    """How a saved row's identity reads in `save_schedules`'s reply."""
    if user:
        return f" — runs as {user} (with their own sign-ins and values)"
    return " — runs as nobody (the item's shared values only)"


async def save_schedules_impl(ctx: RunContextWrapper[AgentToolContext], schedules_json: str) -> str:
    # The docstring — what the model reads as this tool's description — is
    # assigned below, built from the vocabulary the validator accepts, so the
    # words offered here can never drift from the words that pass.
    for verb in TOOL_VERBS["save_schedules"]:
        if (denied := authorize_tool(ctx.context, verb)) is not None:
            return denied
    from ..api.schedule_index import ScheduleIndex
    from ..workflow.offered import (
        no_such_workflow,
        offered_workflow_ids,
        unparsable_workflow,
        wont_parse,
    )
    from ..workflow.user_schedules import (
        ITEM_SCHEDULES_PATH,
        last_window_lookup,
        schedule_key,
        schedule_views,
        usable_rows,
        utc_now,
    )

    files = ctx.context.files
    inv = ctx.context.investigation_id
    if files is None or inv is None:
        return "error: save_schedules needs a workspace (none on this turn)"
    policy = ctx.context.schedule_policy
    if policy is None:
        # Not "assume the sweep runs": a turn that cannot say what the deploy
        # does with the file cannot promise anything about it.
        return "error: save_schedules is not available on this turn"

    rows, problems = usable_rows(schedules_json)
    if problems:
        # The WHOLE file, unlike the sweep, which skips a bad row and keeps the
        # rest: the sweep has nobody to tell, and this has the author on the
        # line. Writing the good rows here would leave a file that is
        # half of what was asked, reported as saved.
        return "error: the schedules have problems — fix these and save again:\n- " + "\n- ".join(
            problems
        )
    if len(rows) > policy.max_rows:
        return (
            f"error: {len(rows)} schedules is over this deployment's cap of "
            f"{policy.max_rows} per file — fold the fan-out into the workflow instead"
        )
    offered = await offered_workflow_ids(
        files.ls, inv, slug=ctx.context.app_slug or "", profile=ctx.context.template_profile or ""
    )
    unknown = sorted({row.run for row in rows if row.run not in offered})
    if unknown:
        return (
            "error: "
            + " ".join(no_such_workflow(u, offered) for u in unknown)
            + " Save the workflow first with save_workflow, then the schedules."
        )
    # The item has the file; will it run? A schedule on a workflow that does
    # not parse fires nothing, forever, with the reason in a log the author
    # never reads — refused here with that reason, the sentence the panel shows.
    for run in sorted({row.run for row in rows}):
        problem = await unparsable_workflow(files.read, inv, run)
        if problem is not None:
            return f"error: {wont_parse(run, problem)} Then save the schedules."

    doc = json.loads(schedules_json)
    authorship = ctx.context.schedule_authorship
    before: str | None = None
    credit = authorship is not None
    if authorship is not None:
        try:
            before = (await files.read(inv, ITEM_SCHEDULES_PATH)).decode("utf-8", "replace")
        except FileNotFound:
            pass
        except Exception:  # noqa: BLE001 — the save goes ahead, credited to nobody
            _LOGGER.exception("save_schedules: could not read %s before saving", inv)
            credit = False
    written = json.dumps({"schedules": doc["schedules"]}, indent=2)
    await files.write(inv, ITEM_SCHEDULES_PATH, written.encode())
    # plan-schedule-run-as G2: the rows this save ADDS run as the person the
    # turn acts for — never the rows that were already there.
    if authorship is not None and credit:
        await authorship.credit(
            inv, ITEM_SCHEDULES_PATH, before=before, after=written, author=ctx.context.acting_for
        )

    # "Next run" as the sweep will actually compute it — the same views the
    # Workflows panel lists, ledger AND landing stamp included, so an unchanged
    # row re-saved after today's run says tomorrow, and a new row whose moment
    # has already passed today says its next period too (the birth rule, docs/
    # plan-schedule-overview.md §1) — not "now". Without a ledger (no
    # spec, or the sweep is off and never registered its store) every row reads
    # as never fired, which is the truth for a file that cannot run. Off the
    # loop as one hop: the ledger reads inside are blocking specstar I/O.
    last = last_window_lookup(ctx.context.spec if policy.sweep_enabled else None, inv)
    # Asked of the index the write hook just stamped — the value the sweep will
    # compare against, not a clock read here that could disagree with it.
    landed: int | None = None
    if policy.sweep_enabled and ctx.context.spec is not None:
        try:
            landed = await asyncio.to_thread(
                ScheduleIndex(ctx.context.spec).landed_at, inv, ITEM_SCHEDULES_PATH
            )
        except Exception:  # noqa: BLE001 — the file is saved; only the reply's "next" degrades
            _LOGGER.exception("save_schedules: could not read the landing stamp for %s", inv)
    views, _ = await asyncio.to_thread(
        schedule_views,
        schedules_json,
        offered=offered,
        now_utc=utc_now(),
        last_window=last,
        max_rows=policy.max_rows,
        enabled=policy.sweep_enabled,
        landed_ms=landed,
        # Each row's identity — the key its binding is filed under.
        key_of=schedule_key(inv, ITEM_SCHEDULES_PATH),
    )
    # The returns above leave the switch as the only gate a row here can fail
    # (`run` is offered, the file is within the cap, and `indexed` is left at
    # its default because the write just went through the facade, which
    # records it), so the sentence is keyed on the switch — the cause — rather
    # than on the verdict, which would attribute any other failure to it.
    # Whose values each row will carry — said, so the agent tells the person
    # plainly rather than leaving "set up" to mean "with your sign-in".
    who = {
        v.trigger_id: (
            await asyncio.to_thread(authorship.runs_as, v.trigger_id) if authorship else ""
        )
        for v in views
        if v.trigger_id
    }
    lines = [
        f"- {v.run}: {v.describe}"
        + (f" with {json.dumps(v.payload, sort_keys=True)}" if v.payload else "")
        + (
            f" — next run {v.next_run}"
            if policy.sweep_enabled
            else " — will not run (scheduled work is switched off on this deployment)"
        )
        + (_runs_as_said(who.get(v.trigger_id, "")) if authorship is not None else "")
        for v in views
    ]
    noun = "schedule" if len(rows) == 1 else "schedules"
    out = [
        f"saved {len(rows)} {noun} to {rel_path(ITEM_SCHEDULES_PATH)} — the whole file, so "
        "these are the only rows now:",
        *lines,
        "A schedule's runs share one conversation in this item (named after the workflow). "
        "To change or cancel one, save the full list again without it.",
    ]
    if not policy.sweep_enabled:
        out.append(
            "WARNING: this deployment has scheduled work switched off "
            "(server.trigger_check_interval_sec is 0). The file is saved, but NOTHING will "
            "run until an operator turns the sweep on — tell the user so, plainly."
        )
    return "\n".join(out)


def _save_schedules_doc() -> str:
    from ..workflow.user_schedules import EVERY

    every = " · ".join(f"`{e}`" for e in EVERY)
    return (
        "Put a workflow of THIS item on a clock — nightly reports, hourly pollers, the "
        "first-of-the-month close — by saving the item's `.workflows/schedules.json`. "
        '`schedules_json` is the WHOLE file as JSON text: `{"schedules": [row, ...]}`. '
        "Saving REPLACES the file, so pass every row you want to keep; to add one, "
        "read_file('.workflows/schedules.json') first and include the existing rows. An "
        "empty list cancels everything.\n\n"
        "Each row: `run` (a workflow id this item has — one you saved with "
        "save_workflow, or one the app ships; check with the Workflows panel or by "
        "listing .workflows/), `every` (one of " + every + "), and for `minutes` an `n` "
        'that divides 60; `at` as "HH:MM" for daily/weekly/monthly; `dow` (ONE of '
        "mon..sun) for weekly; `dom` (1-31, clamped) for "
        'monthly; `tz` an IANA zone like "Asia/Taipei" (defaults to UTC — name the zone '
        "whenever the time is one a person chose); `with` a payload handed to the "
        "workflow as-is.\n\n"
        "Use `every` when ONE such row says it. When it would take several — every "
        "weekday at nine, every 2 hours, the 1st and the 15th — write ONE row with `cron` "
        "instead of `every` and its fields: a standard 5-field cron (minute hour "
        'day-of-month month day-of-week), read in `tz` — `{"cron": "0 9 * * 1-5", '
        '"tz": "Asia/Taipei", "run": "..."}`, `"0 */2 * * *"`, `"0 9 1,15 * *"`. A row '
        "has `cron` or `every`, never both.\n\n"
        "This VALIDATES before saving and returns the problems so you can fix and "
        "re-save (address each one; don't guess), and refuses a `run` this item does "
        "not have. On success it says when each row runs next — relay that to the "
        "user, including the WARNING when this deployment has schedules switched off. "
        "A new row whose time already passed today first runs at its NEXT time (a daily "
        "09:00 saved at 14:00 runs tomorrow) — nothing is caught up."
    )


save_schedules_impl.__doc__ = _save_schedules_doc()


def resolve_collection_impl(ctx: RunContextWrapper[AgentToolContext], ref: str) -> str:
    """Resolve a collection id-or-name to its canonical {id, name} (JSON).

    Use this when the user asks to add or switch a collection: pass the id or name
    they gave, then write the returned {id, name} into `collections.json` yourself
    with write_file / edit_file. Returns a JSON object whose `status` is `ok` (with
    `id` + `name`), `ambiguous` (with `candidates`), or `not_found` (with the
    `available` collections). This only LOOKS UP — it never edits the file."""
    from ..kb.collections import resolve_collection

    spec = ctx.context.spec
    if spec is None:
        return "error: resolve_collection is only available in a Topic Hub turn"
    return json.dumps(resolve_collection(spec, ref), ensure_ascii=False)


def lookup_entity_impl(ctx: RunContextWrapper[AgentToolContext], name: str) -> str:
    """Look up one named thing in the knowledge graph and get its dossier.

    Deterministic + instant — no search, no model call. Pass the name the user
    asked about; returns everything the indexed documents state about that exact
    thing: its other spellings, the numbers stated beside it, every document
    that mentions it, and what it connects to — each line tagged with the
    document it came from, ready to cite. If nothing matches exactly you get
    the closest known names — re-ask with one of them verbatim. Prefer this
    FIRST for "what is X" / "tell me about X" questions; use kb_search
    afterwards for prose and context the graph doesn't carry."""
    from ..kb.graph.lookup import entity_card

    spec = ctx.context.spec
    if spec is None:
        return "error: lookup_entity needs a knowledge-base context (no spec on this turn)"
    return entity_card(spec, name, as_user=ctx.context.acting_user)


def lookup_glossary_impl(ctx: RunContextWrapper[AgentToolContext], query: str) -> str:
    """Look up the Hub's glossary (context cards) for a term or phrase.

    Deterministic + instant — no knowledge-base search. Pass a term you don't
    recognise (or the sentence containing it); returns any matching glossary entries
    as authoritative context (each tagged with its ``card_id`` so you can update it
    via update_context_card), or a short "not found" note. Prefer this BEFORE
    ask_knowledge_base for jargon / abbreviations / domain terms."""
    from ..kb.context_cards import (
        card_context_block,
        cards_with_ids_for_collections,
        match_with_ids,
    )

    spec = ctx.context.spec
    if spec is None:
        return "error: lookup_glossary needs a collection-scoped context (no spec on this turn)"
    pairs = cards_with_ids_for_collections(spec, ctx.context.collection_ids)
    hits = match_with_ids(query, pairs)
    block = card_context_block([c for _, c in hits], ids=[rid for rid, _ in hits])
    return block or f"No glossary entries found for: {query}"


def update_context_card_impl(
    ctx: RunContextWrapper[AgentToolContext],
    card_id: str,
    keys: list[str],
    title: str,
    body: str,
    expected_body: str,
) -> str:
    """Update an EXISTING glossary card (#111), overwriting it with new content.

    Read the card FIRST with lookup_glossary — copy its `card_id` here, and pass the
    body you just read as `expected_body` so a stale edit can't clobber a newer one.
    `keys`/`title`/`body` fully REPLACE the card's current values (merge any content you
    want to keep into `body` yourself). Use this when a term already has a card and you
    mean the SAME thing; for a same-term-different-meaning entry, use create_context_card
    instead.

    `keys` are how the card is found: each is matched by EXACT membership after normalisation,
    so a query must equal a WHOLE key. Keep EVERY surface form a reader might type (its
    abbreviation, full name, an English/Chinese alias) as its OWN short key — since this
    overwrites, dropping an existing alias means the card stops matching it. Write `body` in
    markdown. Returns a confirmation, or an `error:` note (re-read and retry on a clash)."""
    from ..workflow.capabilities import CardConflict, CardNotFound, update_context_card

    spec = ctx.context.spec
    if spec is None:
        return "error: update_context_card needs a collection-scoped context (no spec on this turn)"
    try:
        update_context_card(
            spec,
            card_id=card_id,
            keys=keys,
            title=title,
            body=body,
            user=ctx.context.acting_user,
            expected_body=expected_body,
        )
    except CardNotFound:
        return f"error: no glossary card with id {card_id!r} (it may have been deleted) — re-read"
    except CardConflict:
        return (
            f"error: card {card_id!r} changed since you read it — re-read it with "
            "lookup_glossary and retry with the current body as expected_body"
        )
    return f"Updated glossary card {card_id}."


def create_context_card_impl(
    ctx: RunContextWrapper[AgentToolContext],
    collection: str,
    keys: list[str],
    title: str,
    body: str,
) -> str:
    """Create a NEW glossary card in a collection (#111).

    Use this only for a term that has NO card yet, or a same-term-DIFFERENT-meaning
    entry. If an exact key already exists in the collection, this REFUSES and returns
    the existing card id — update that card with update_context_card instead (read it
    first). `collection` is an id or name.

    `keys` are how the card is later found: each key is matched by EXACT membership after
    normalisation (case-folded, full/half-width unified, whitespace collapsed), so a query
    must equal a WHOLE key — 'M4' never finds an 'M40' card. List every surface form a reader
    might type (abbreviation, full name, an English/Chinese alias) as its OWN key, each a
    short term or phrase not a sentence; case/width variants already normalise together so
    don't repeat them. Write `body` in markdown (bold / lists / `code`; the title already
    shows). Returns a confirmation or an `error:` note."""
    from ..kb.context_cards import find_cards_by_key
    from ..workflow.capabilities import (
        CollectionNotFound,
        create_context_card,
        resolve_collection_id,
    )

    spec = ctx.context.spec
    if spec is None:
        return "error: create_context_card needs a collection-scoped context (no spec on this turn)"
    try:
        collection_id = resolve_collection_id(spec, collection)
    except CollectionNotFound:
        return f"error: unknown collection {collection!r}"
    for key in keys:
        existing = find_cards_by_key(spec, collection_id, key)
        if existing:
            ids = ", ".join(rid for rid, _ in existing)
            return (
                f"error: a card for key {key!r} already exists in this collection "
                f"(card_id: {ids}) — update it with update_context_card instead of "
                "creating a duplicate (read it first with lookup_glossary)"
            )
    card_id = create_context_card(
        spec,
        collection=collection_id,
        keys=keys,
        title=title,
        body=body,
        user=ctx.context.acting_user,
    )
    return f"Created glossary card {card_id}."


def _wiki_enabled(spec, collection_id: str) -> bool:
    """Whether ``collection_id`` exists and has its LLM wiki on (#397) — the tool
    only offers to correct collections that actually have a wiki."""
    from specstar.types import ResourceIDNotFoundError

    from ..resources.kb import Collection

    try:
        coll = spec.get_resource_manager(Collection).get(collection_id).data
    except ResourceIDNotFoundError:
        return False
    return isinstance(coll, Collection) and coll.use_wiki


async def request_wiki_update_impl(
    ctx: RunContextWrapper[AgentToolContext],
    instruction: str,
    target_page: str = "",
    reference: str = "",
    collection: str = "",
) -> str:
    """Ask the wiki maintainer to CORRECT the knowledge wiki (#397) — use this
    instead of editing wiki pages yourself. Describe what is wrong and how it
    should read; the maintainer then finds and fixes the affected page(s). The
    corrected fact is recorded so a later rebuild can't reintroduce the error.

    `instruction` (required): the correction in plain language — what the wiki
    currently gets wrong and what it should say. `target_page` (optional): the
    wiki page path at fault (e.g. `entities/foo.md`) if you know it; leave blank
    to let the maintainer locate it. `reference` (optional): a short reference
    document or passage to follow for the fix — its text is used for THIS
    correction only. `collection` (optional): the collection to correct, by name
    or id — required only when more than one wiki-enabled collection is in scope.

    Returns a confirmation, or an `error:` note (e.g. no wiki to correct). The fix
    runs in the background; you don't wait for it."""
    from ..kb.wiki.corrections import WikiNotEnabledError

    submit = ctx.context.submit_wiki_correction
    if submit is None:
        return (
            "error: request_wiki_update isn't available here (no wiki-enabled collection in scope)"
        )
    spec = ctx.context.spec
    if spec is None:
        return "error: request_wiki_update needs a collection-scoped context (no spec on this turn)"
    if not instruction.strip():
        return "error: describe what's wrong in `instruction` — it can't be empty"

    in_scope = ctx.context.collection_ids
    if collection.strip():
        from ..workflow.capabilities import CollectionNotFound, resolve_collection_id

        try:
            cid = resolve_collection_id(spec, collection)
        except CollectionNotFound:
            return f"error: unknown collection {collection!r}"
        if cid not in in_scope:
            return f"error: collection {collection!r} isn't in scope for this chat"
    else:
        wiki_cids = [c for c in in_scope if _wiki_enabled(spec, c)]
        if not wiki_cids:
            return "error: no wiki-enabled collection is in scope to correct"
        if len(wiki_cids) > 1:
            return (
                "error: more than one wiki-enabled collection is in scope — pass `collection` "
                "(a name or id) to say which wiki to correct"
            )
        cid = wiki_cids[0]

    try:
        await submit(
            cid,
            instruction=instruction,
            target_page=target_page,
            reference=reference,
            requested_by=ctx.context.acting_user,
        )
    except WikiNotEnabledError:
        return "error: that collection has no wiki to correct"
    return (
        "Submitted your wiki correction. It's on record and the wiki is being "
        "updated to reflect it."
    )


# ── entity tools (#419) ──────────────────────────────────────────────────────
# The agent's write path into the file-first entity framework — the same
# `EntityStore` pipeline the quick-create UI and workflows use (permanent
# numbering + skeleton render + lint), so an AI-authored issue/milestone is
# indistinguishable from a UI-authored one. Schema-agnostic: `type_name` selects
# the entity type the workspace declares under `.entity/`, so one set of tools
# serves any app's entities.

# Process-wide numbering locks, keyed `"{workspace}:{type}"` — so two entity
# creates racing across turns on one item can't claim the same number (mirrors
# the API's shared lock registry; single-pod serialization, §N5).
_ENTITY_LOCKS: dict[str, asyncio.Lock] = {}


async def _entity_store(ctx: RunContextWrapper[AgentToolContext], type_name: str):
    """`(store, error)` — build an `EntityStore` for this item and confirm the
    type exists. On an unknown/absent type, `store` is None and `error` is a
    ready-to-return message listing the declared types."""
    from ..entity.catalog import discover_catalog
    from ..entity.store import EntityStore

    files, ws = _workspace(ctx)
    catalog, _diags = await discover_catalog(files, ws)
    if type_name not in catalog:
        declared = ", ".join(catalog.names()) or "none"
        return (
            None,
            f"error: unknown entity type {type_name!r} (this workspace declares: {declared})",
        )
    return (
        EntityStore(
            files, ws, catalog, locks=_ENTITY_LOCKS, on_write=ctx.context.entity_write_sink
        ),
        None,
    )


def _entity_diag_suffix(entity) -> str:
    """A trailing ` Warnings: …` note for any lint diagnostics (§C7 lint-not-block
    — the write still lands, the agent just hears what looked off)."""
    if not entity.diagnostics:
        return ""
    return " Warnings: " + "; ".join(d.message for d in entity.diagnostics)


async def create_entity_impl(
    ctx: RunContextWrapper[AgentToolContext], type_name: str, args: dict[str, Any]
) -> str:
    """Create a structured record (an issue, a milestone, …) in this workspace.

    `type_name` is the record type the workspace declares (call query_entity or
    read `.entity/` to see which). `args` fills the type's create fields by name
    (the same fields the quick-create form shows) — e.g.
    `{"title": "Login broken", "status": "open"}`. The record gets the next
    permanent number automatically; reference it later by that number. Returns
    the new record's number (and any lint warnings)."""
    for verb in TOOL_VERBS["create_entity"]:
        if (denied := authorize_tool(ctx.context, verb)) is not None:
            return denied
    store, err = await _entity_store(ctx, type_name)
    if store is None:
        return err
    from datetime import UTC, datetime

    created = await store.create(
        type_name,
        args,
        actor=ctx.context.acting_user,
        now=datetime.now(UTC).date().isoformat(),
        origin=ctx.context.entity_write_origin,
    )
    return f"Created {type_name} #{created.number}.{_entity_diag_suffix(created)}"


async def update_entity_impl(
    ctx: RunContextWrapper[AgentToolContext],
    type_name: str,
    number: int,
    patch: dict[str, Any],
    expected_version: str = "",
) -> str:
    """Change fields on an existing record. `patch` carries only the fields to
    change (others keep their current value) — e.g. `{"status": "done"}` or
    `{"progress": 60}`. Identify the record by its `type_name` + `number`. Pass
    `expected_version` (the `version` query_entity reported for the record) to be
    told, instead of silently overwriting, if the record changed since you read
    it — then re-read and retry. Returns a confirmation (and any lint warnings)."""
    for verb in TOOL_VERBS["update_entity"]:
        if (denied := authorize_tool(ctx.context, verb)) is not None:
            return denied
    from ..entity.store import EntityConflict

    store, err = await _entity_store(ctx, type_name)
    if store is None:
        return err
    try:
        updated = await store.update(
            type_name,
            number,
            patch,
            expected_version=expected_version or None,
            actor=ctx.context.acting_user,
            origin=ctx.context.entity_write_origin,
        )
    except FileNotFound:
        return f"error: no {type_name} #{number} in this workspace"
    except EntityConflict as e:
        return f"error: {e} — re-read it with query_entity and retry"
    return f"Updated {type_name} #{number}.{_entity_diag_suffix(updated)}"


# One page of records, when the caller doesn't say. Sized so a typical page is
# a few thousand characters; the character budget below is what actually binds
# when records are wide rather than numerous.
_ENTITY_PAGE_DEFAULT = 50


async def query_entity_impl(
    ctx: RunContextWrapper[AgentToolContext],
    type_name: str,
    offset: int = 1,
    limit: int | None = None,
) -> str:
    """List the records of a type with their fields (relational fields like
    back-references and roll-ups are resolved for you). Use this to see what
    exists before creating or updating. Reads ONE page: `offset` is the 1-based
    first record (default 1) and `limit` the number of records (default: the
    configured page). Returns JSON: `entities` (the readable records), `total`
    (how many records the type has), `invalid` (numbers of records whose file
    couldn't be parsed, itself a page — `invalid_total` is how many there are),
    and `next_offset` when more records remain."""
    for verb in TOOL_VERBS["query_entity"]:
        if (denied := authorize_tool(ctx.context, verb)) is not None:
            return denied
    store, err = await _entity_store(ctx, type_name)
    if store is None:
        return err
    result = await store.query(type_name)
    start = max(offset, 1) - 1
    # A page of zero records whose `next_offset` points back at itself is a loop
    # with no exit, and the generated schema REQUIRES the model to emit `limit`
    # with no default — so a small model answering 0 is an ordinary failure, not
    # an abuse. Clamp rather than trust (a negative would slice from the end).
    count = max(limit, 1) if limit is not None else _ENTITY_PAGE_DEFAULT
    # A page is bounded twice: by record count, and by the characters those
    # records render to. Neither alone is enough — 2000 records overflow a
    # context by being many, five records with a pasted log in a field overflow
    # it by being wide. `total` is always the true count, so a paged answer can
    # never read as "this is everything".
    budget = ctx.context.exec_output_max_chars
    entities: list[dict[str, Any]] = []
    used = 0
    for entity in result.entities[start : start + count]:
        record = {"number": entity.number, "version": entity.version, "fields": entity.fields}
        used += len(json.dumps(record, ensure_ascii=False, default=str))
        if used > budget and entities:
            break
        entities.append(record)
    payload: dict[str, Any] = {
        "entities": entities,
        "total": len(result.entities),
        # `invalid` grows with the store exactly like `entities` does — a
        # workspace where a bad template broke every record would otherwise
        # dump every number from the one tool that pages.
        "invalid": [e.number for e in result.invalid[:_ENTITY_PAGE_DEFAULT]],
        "invalid_total": len(result.invalid),
    }
    if start + len(entities) < len(result.entities):
        payload["next_offset"] = start + len(entities) + 1
    return json.dumps(payload, ensure_ascii=False, default=str)


async def link_entity_impl(
    ctx: RunContextWrapper[AgentToolContext],
    type_name: str,
    number: int,
    field: str,
    target: int,
) -> str:
    """Point one record's reference field at another record. E.g. attach issue #3
    to milestone #1 with `type_name="issue", number=3, field="milestone",
    target=1`. `field` is the reference field on `type_name`; `target` is the
    referenced record's number. Returns a confirmation."""
    for verb in TOOL_VERBS["link_entity"]:
        if (denied := authorize_tool(ctx.context, verb)) is not None:
            return denied
    store, err = await _entity_store(ctx, type_name)
    if store is None:
        return err
    try:
        await store.update(
            type_name,
            number,
            {field: target},
            actor=ctx.context.acting_user,
            origin=ctx.context.entity_write_origin,
        )
    except FileNotFound:
        return f"error: no {type_name} #{number} in this workspace"
    return f"Linked {type_name} #{number} {field} → #{target}."


class TodoArg(TypedDict):
    """One todo item: what to do, and where it stands."""

    text: str
    status: Literal["pending", "in_progress", "completed"]


def update_todos_impl(
    ctx: RunContextWrapper[AgentToolContext],
    todos: list[TodoArg],
) -> str:
    """Maintain this conversation's visible todo checklist (whole-list REPLACE).

    Use it for multi-step work (3+ distinct steps): write the full plan as todos
    up front, then call again after each step with the SAME list, statuses
    updated. Every call REPLACES the entire list — always pass every item you
    want kept, in order; an item you leave out disappears.

    Each todo is `{text, status}`: `text` is one short, concrete step; `status`
    is exactly one of `pending` / `in_progress` / `completed`. Keep at most ONE
    item `in_progress` at a time. The user sees this list live next to the chat,
    so keep it truthful — mark an item `completed` only when it is actually
    done. Returns a confirmation."""
    from ..resources.conversation_todos import TODO_STATUSES, TodoItem, upsert_todos

    spec = ctx.context.spec
    conversation_id = ctx.context.conversation_id
    if spec is None or conversation_id is None:
        return "error: update_todos is unavailable on this turn (no conversation context)"
    for t in todos:
        if t["status"] not in TODO_STATUSES:
            return (
                f"error: invalid status {t['status']!r} for todo {t['text']!r} — "
                f"use one of {', '.join(TODO_STATUSES)}"
            )
    items = [TodoItem(text=t["text"], status=t["status"]) for t in todos]
    upsert_todos(spec, conversation_id, items, user=ctx.context.acting_user)
    if ctx.context.on_todos_updated is not None:
        ctx.context.on_todos_updated(items)
    done = sum(1 for i in items if i.status == "completed")
    return f"Todo list updated ({done}/{len(items)} completed)."


_IMPLS = {
    "exec": exec_impl,
    "read_file": read_file_impl,
    "read_image": read_image_impl,
    "show_file": show_file_impl,
    "make_deck": make_deck_impl,
    "write_file": write_file_impl,
    "edit_file": edit_file_impl,
    "list_files": list_files_impl,
    "exists": exists_impl,
    "delete_file": delete_file_impl,
    "mention_user": mention_user_impl,
    "lookup_user": lookup_user_impl,
    "ask_user": ask_user_impl,
    "ask_knowledge_base": ask_knowledge_base_impl,
    "infer_modules": infer_modules_impl,
    "kb_search": kb_search_impl,
    # plan-rag-context P3: the exact-string arm — Ctrl+F, locate-only, not citable.
    "kb_grep": kb_grep_impl,
    # plan-rag-context P4: read the original — a page as an image + text layer, or
    # lines of text. Where a kb_grep hit leads; what a citation is read from.
    "read_page": read_page_impl,
    "read_lines": read_lines_impl,
    # #537: the KB agent's wiki entry point. Delegating like ask_knowledge_base —
    # the index-first navigation runs in a throwaway context and only the answer
    # comes back — NOT a leaf like `search_wiki`, which is why granting it to a KB
    # agent doesn't recurse: the wiki reader it spawns holds the leaves, not this.
    "ask_wiki": ask_wiki_impl,
    # Topic Hub tools — query specstar resources via ctx.spec (no retriever).
    "resolve_collection": resolve_collection_impl,
    "lookup_glossary": lookup_glossary_impl,
    # #628: the knowledge-graph dossier — same family as lookup_glossary
    # (deterministic, zero LLM, ctx.spec + acting_user). Granted to the KB
    # chat presets; app agents reach the graph through ask_knowledge_base.
    "lookup_entity": lookup_entity_impl,
    "update_context_card": update_context_card_impl,
    "create_context_card": create_context_card_impl,
    # #397: submit a wiki correction (tell the maintainer what's wrong instead of
    # editing pages directly). In _WORKSPACE_TOOLS + the kb_chat presets; no-ops
    # with a friendly error on turns that scope no wiki-enabled collection.
    "request_wiki_update": request_wiki_update_impl,
    # Wiki agent tools (#50). Opt-in via the wiki presets' allowed_tools;
    # not in _WORKSPACE_TOOLS (they need a wiki context).
    "search_wiki": search_wiki_impl,
    "read_new_source": read_new_source_impl,
    "list_sources": list_sources_impl,
    "read_source": read_source_impl,
    # Delegation: granted only when the turn HAS sub-agent definitions, which
    # `build_tools(has_subagents=)` decides — never in `_WORKSPACE_TOOLS`.
    "run_agent": run_agent_impl,
    # `read_skill` is opt-in (#29 / §A): granted when this turn can load any
    # skill (`_grant_read_skill`) — never in `_WORKSPACE_TOOLS`. Listed here
    # so a config may also name it outright; `build_tools` registers it once.
    "read_skill": read_skill_impl,
    # `save_skill` (#298) is a normal opt-in tool — listed in an App's
    # `agent.tools` like any other (the workspace apps that ship the
    # `author-skill` meta-skill grant it). Deterministic SKILL.md write.
    "save_skill": save_skill_impl,
    # `publish_skill` (docs/plan-skill-hub.md) — the skill hub's write door:
    # validates, scans, reviews, THEN stores. Opt-in per App like `save_skill`;
    # refuses on a turn with no hub / reviewer wired.
    "publish_skill": publish_skill_impl,
    # `install_skill` — the skill hub's read door into a workspace: a copy with
    # an `.origin`, same shape `read_skill` materializes. Opt-in per App.
    "install_skill": install_skill_impl,
    # `search_skill_hub` — reads the skill hub as the speaker may; it reads the
    # item (its `.skill/` folders, for "already installed") only under its own
    # `read_content` check, so it has no row in `TOOL_VERBS`. Opt-in per App.
    "search_skill_hub": search_skill_hub_impl,
    # plan-skill-hub-history A3: one entry as a live card with an Install
    # button. Reads the skill hub as the speaker may; touches nothing here.
    "show_skill_hub_entry": show_skill_hub_entry_impl,
    # `save_subagent` (#738) — same shape again: an opt-in tool that owns the
    # AGENT.md write, so a sub-agent the agent authors is always one it can call.
    "save_subagent": save_subagent_impl,
    # `save_workflow` (#323) — same shape: an opt-in tool the apps that ship the
    # `author-workflow` meta-skill grant. Validates + writes a workspace workflow.json.
    "save_workflow": save_workflow_impl,
    # `save_schedules` — the same shape one step on: validates + writes the item's
    # `.workflows/schedules.json`, so a workflow the agent saved can be put on a
    # clock without a page. Granted wherever `save_workflow` is.
    "save_schedules": save_schedules_impl,
    # #419 entity tools — the AI write path into the file-first entity framework
    # (same EntityStore pipeline as the quick-create UI + workflows). Opt-in per
    # app; need `function.workspace` (they touch the item's files).
    "create_entity": create_entity_impl,
    "update_entity": update_entity_impl,
    "query_entity": query_entity_impl,
    "link_entity": link_entity_impl,
    # #613: the agent-maintained per-conversation todo checklist (whole-list
    # replace). Chat turns only — build_workflow_turn sets no conversation_id,
    # so on workflow turns the tool reports itself unavailable.
    "update_todos": update_todos_impl,
}

# The RCA workspace toolset — what `build_tools(None)` hands out. It includes
# ask_knowledge_base (the RCA agent consults the KB through it). `kb_search`
# lives in `_IMPLS` for lookup but is opt-in only — it's the KB agent's OWN
# tool and needs a retriever in the context, which RCA runs never set.
_WORKSPACE_TOOLS = [
    "exec",
    "read_file",
    "write_file",
    "edit_file",
    "list_files",
    "exists",
    "delete_file",
    # Default-on: bundled presets carry `allowed_tools: null` and resolve THIS
    # list, so a tool omitted here never reaches them (#613).
    "show_file",
    "ask_knowledge_base",
    "request_wiki_update",
    "infer_modules",
    "mention_user",
    "lookup_user",
    # #613: the default-on todo checklist. Presets with `allowed_tools: null`
    # (every bundled workspace preset) resolve THIS set — the app.json ceiling
    # alone doesn't reach them (the live-probe regression).
    "update_todos",
]

# Tools whose args include a free-form `dict[str, Any]` (entity `args` / `patch`):
# a strict JSON schema forbids the `additionalProperties` such an open object
# needs, so they build as non-strict. Entity fields are open by design (the
# schema lives in the workspace, not the tool signature), so this is correct, not
# a workaround.
_NONSTRICT_TOOLS = frozenset({"create_entity", "update_entity"})


def builtin_tool_names() -> frozenset[str]:
    """Every built-in tool's registered name, and nothing else — for a caller
    that only has to tell a built-in from a package entry. A set lookup:
    `builtin_tool_descriptions` builds every tool's schema to read its
    description (~40 ms), which is the wrong price for a membership test that
    runs on every turn."""
    return frozenset(_IMPLS)


def builtin_tool_descriptions() -> dict[str, str]:
    """Every built-in tool's registered name → its LLM-facing description (the
    impl's docstring). One source for the tool catalog (#322) so the web picker
    and chat tool cards label tools off the same text the model sees, instead of
    a hand-kept FE map that drifts. Package-command descriptions are read
    separately from the prebuilt bundles (``discover_packages``).

    docs/plan-api-cpu.md P1: building them is a pydantic schema per tool, every
    item page opened asks, and under load that was 31% of the API's CPU. With
    `WORKSPACE_PERF_TOOLS_CACHE=1` they are built once — what they are built
    from is fixed by the end of import (`_IMPLS`, and the two docstrings this
    module rewrites at its top level) — and each caller gets its own copy, so
    one that edits what it was handed cannot change the next caller's."""
    if not perf_flags.on(perf_flags.TOOLS_CACHE):
        return _build_builtin_tool_descriptions()
    global _BUILTIN_DESCRIPTIONS
    if _BUILTIN_DESCRIPTIONS is None:
        _BUILTIN_DESCRIPTIONS = _build_builtin_tool_descriptions()
    return dict(_BUILTIN_DESCRIPTIONS)


_BUILTIN_DESCRIPTIONS: dict[str, str] | None = None


def _build_builtin_tool_descriptions() -> dict[str, str]:
    return {
        name: (
            function_tool(
                impl, name_override=name, strict_mode=name not in _NONSTRICT_TOOLS
            ).description
            or ""
        )
        for name, impl in _IMPLS.items()
    }


def _nullable_arg_names(tool: FunctionTool) -> list[str]:
    """The tool's args that accept ``null`` — i.e. the ones with a Python default.

    Read off the emitted schema rather than the signature so it reflects what the
    MODEL is actually shown."""
    schema = tool.params_json_schema or {}
    props = schema.get("properties")
    if not isinstance(props, dict):
        return []
    out: list[str] = []
    for name, prop in props.items():
        if not isinstance(prop, dict):
            continue
        variants = prop.get("anyOf") or prop.get("oneOf")
        types: set[str] = set()
        if isinstance(variants, list):
            for v in variants:
                t = v.get("type") if isinstance(v, dict) else None
                if isinstance(t, str):
                    types.add(t)
        else:
            t = prop.get("type")
            if isinstance(t, str):
                types.add(t)
            elif isinstance(t, list):
                types.update(x for x in t if isinstance(x, str))
        if "null" in types:
            out.append(name)
    return out


def _with_absent_convention(tool: FunctionTool) -> FunctionTool:
    """Tell the model, on the tool itself, how to say "I am not setting this".

    Strict mode lists every property in ``required`` and `ensure_strict_json_schema`
    strips the ``null`` default, so a tool with optional args presents slots the
    model must fill on its FIRST call with no stated convention for leaving one
    empty. Nothing in the schema, the description or the prompt has ever said what
    "unset" looks like — so the model invents a spelling, and one that thinks in
    Python invents ``None``, which is not JSON. The call fails, and the validation
    error becomes the only specification it ever receives. That is why the first
    attempt reliably fails and a later one works.

    This is not prose arguing with the schema — the schema is silent on the point.
    It is the missing sentence, derived from the schema so any tool that grows an
    optional arg is covered without anyone remembering.

    It rides on the tool DESCRIPTION, so it reaches the model with the tool
    definition itself — once. (It used to arrive twice: `format_tools_for_prompt`
    rendered every description into the system prompt as well, until
    `docs/plan-tool-on-demand-loading.md` removed that second copy.) The cost is
    bounded: only a minority of built-ins have nullable args, so this is one short line
    each, and the alternative (a prompt-only note) would leave the wire-level
    tool definition silent on its own convention."""
    names = _nullable_arg_names(tool)
    if not names:
        return tool
    listed = ", ".join(f"`{n}`" for n in names)
    note = (
        f"Optional arguments ({listed}): send JSON `null` for any you are not "
        f"setting — `null` means 'no value', and is always accepted."
    )
    desc = f"{tool.description}\n\n{note}" if tool.description else note
    return dataclasses.replace(tool, description=desc)


def _offer_subagent_models(
    tool: FunctionTool, models: Collection[SubagentModel] | None
) -> FunctionTool:
    """Shape `run_agent`'s `model` argument to the operator's curated list
    (plan-subagent-model-choice, the #537 rule both ways).

    No list ⇒ the argument is REMOVED from the schema outright — an option that
    cannot be used must not appear, and the tool is byte-identical to the
    pre-feature one. A list ⇒ the argument's string side gets the names as its
    `enum` (provider-side validation for free) and the description grows one
    line per preset — the operator's own `description`, the same line the FE
    picker shows humans — because an enum of bare names tells the model nothing
    about which engine suits which sub-task."""
    schema = tool.params_json_schema or {}
    props = schema.get("properties")
    if not isinstance(props, dict) or "model" not in props:
        return tool
    if not models:
        del props["model"]
        req = schema.get("required")
        if isinstance(req, list) and "model" in req:
            req.remove("model")
        return tool
    names = [m.name for m in models]
    prop = props["model"]
    variants = prop.get("anyOf") if isinstance(prop, dict) else None
    if isinstance(variants, list):
        for v in variants:
            if isinstance(v, dict) and v.get("type") == "string":
                v["enum"] = names
    elif isinstance(prop, dict):
        prop["enum"] = names
    lines = "\n".join(f"- `{m.name}` — {m.description or '(no description)'}" for m in models)
    note = (
        "`model` — the engine this delegation runs on (send JSON `null` to use "
        f"this conversation's model):\n{lines}"
    )
    desc = f"{tool.description}\n\n{note}" if tool.description else note
    return dataclasses.replace(tool, description=desc)


def _inline_schema_refs(schema: dict[str, Any]) -> dict[str, Any]:
    """Resolve local ``#/$defs/...`` refs in a tool's JSON schema and drop the
    ``$defs`` block plus pydantic's decorative ``title``s. Semantically the
    identical schema — but local chat templates (Ollama qwen3, #613 live probe)
    render a ``$ref`` tool so poorly the model either declares it "not
    available" or mangles the nested args (``status: {"title": ...}``).

    A recursive schema has no finite inlining, so it is REFUSED (``ValueError``)
    rather than cut off: the ``$defs`` block is dropped here, and a depth cap
    left whatever ``$ref`` it stopped at pointing at nothing — a schema the
    provider rejects or the model misreads. That cap also cut off deep but
    finite nesting (``show_file``'s layout, #847), so it is a cycle check along
    the chain of refs being expanded, not a depth."""
    defs = schema.get("$defs", {})

    def walk(node: Any, expanding: tuple[str, ...] = ()) -> Any:
        if not isinstance(node, (dict, list)):
            return node
        if isinstance(node, list):
            return [walk(v, expanding) for v in node]
        ref = node.get("$ref", "")
        if isinstance(ref, str) and ref.startswith("#/$defs/"):
            name = ref.rsplit("/", 1)[-1]
            if name in expanding:
                raise ValueError(f"recursive tool schema ({' → '.join((*expanding, name))})")
            target = defs.get(name, {})
            rest = {k: v for k, v in node.items() if k != "$ref"}
            return walk({**target, **rest}, (*expanding, name))
        return {k: walk(v, expanding) for k, v in node.items() if k != "title"}

    return walk({k: v for k, v in schema.items() if k != "$defs"})


def build_tools(
    allowed: list[str] | None = None,
    *,
    app_slug: str | None = None,
    profile: str | None = None,
    has_subagents: bool = False,
    skills_reachable: bool | None = None,
    subagent_models: Collection[SubagentModel] | None = None,
) -> list[FunctionTool]:
    """Build FunctionTool list for the Agent. If `allowed` is None, the
    workspace toolset (file/exec); otherwise exactly the named tools.

    `read_skill` rides in on whether this turn can load ANY skill — one decision,
    `_grant_read_skill` below (issue #29 / §A: "skill index + tool same flag
    in/out"). Naming it in `allowed` grants it too; a hand-written list is an
    explicit request, and it is registered once either way.

    `skills_reachable` is tri-state: `None` = "nobody could answer, derive it
    from the package", a bool = the caller answered. Only a caller holding the
    item can answer it — the workspace's own `.skill/` and the per-item skill
    toggles are both live state `app_slug`/`profile` cannot reach — so its answer
    wins. `has_subagents` is the same rule for `run_agent`. Granting a tool that
    refuses every call reads to a model as "stop trying" (#537); the mirror
    image, advertising an index for a tool that was never registered, wastes the
    turn on a call that cannot resolve."""
    names = granted_builtin_names(allowed)
    if not delegation_is_available(names, has_subagents):
        names = [n for n in names if n != "run_agent"]
    # Not `append` unconditionally: a config that already names `read_skill`
    # would then produce a duplicate this very function has to drop, and the
    # de-dupe warning would fire every turn at a deployer who did nothing wrong.
    if _grant_read_skill(app_slug, profile, skills_reachable) and "read_skill" not in names:
        names.append("read_skill")
    # Skip names that aren't built-ins — they may be provisioned tool-package
    # commands (#21, #25), which the runner adds separately via
    # `workspace_app.tooling.registry.build_function_tools`. The colon syntax
    # entries (`pkg:cmd`) likewise aren't built-ins and fall through here.
    tools = [
        function_tool(
            _guard_workspace_full(_IMPLS[n]),
            name_override=n,
            strict_mode=n not in _NONSTRICT_TOOLS,
        )
        for n in names
        if n in _IMPLS
    ]
    # The model-choice surgery runs BEFORE `_with_absent_convention`: with no
    # curated list the `model` property is REMOVED, and the absent-convention
    # note reads the emitted schema — done the other way round it would tell
    # the model how to leave empty an argument that no longer exists.
    tools = [
        _offer_subagent_models(t, subagent_models) if t.name == "run_agent" else t for t in tools
    ]
    tools = [_with_absent_convention(t) for t in tools]
    # #613 live-probe fix: pydantic renders a nested TypedDict param as
    # `$defs` + `$ref`, which local chat templates (Ollama qwen3) present so
    # poorly the model either declares the tool "not available" or emits nested
    # args as mangled objects. Inlining local refs is semantically the same
    # JSON Schema, and every provider accepts it — so flatten for all builtins.
    for t in tools:
        t.params_json_schema = _inline_schema_refs(t.params_json_schema)
    # Nothing leaves here without a ceiling on what it can put in the context.
    return cap_tool_outputs(dedupe_tools(tools))


def granted_builtin_names(allowed: list[str] | None) -> list[str]:
    """The built-in names an allow-list asks for, as `build_tools` reads it:
    `None` is the workspace default, and legacy names are renamed."""
    names = allowed if allowed is not None else _WORKSPACE_TOOLS
    return [LEGACY_TOOL_RENAMES.get(n, n) for n in names]


def _grant_read_skill(
    app_slug: str | None, profile: str | None, skills_reachable: bool | None
) -> bool:
    """Whether this turn can load a skill at all — the ONE question `read_skill`
    is granted on.

    `read_skill` reads three sources (#298): the App's declared shared skills,
    the profile's package `.skill/`, and the item's own workspace `.skill/` —
    and #380 lets the user pin any of them off per item. Only two of those are
    derivable here, and neither honours the toggles, so a caller that holds the
    item answers instead (`skills_reachable`) and its answer is taken as final.
    `None` is the fallback for callers with no item in hand (tests, a bare
    `_agent_for`): what the package alone can prove. That is NOT a conservative
    superset — it over-grants when every skill is pinned off (the tool is there
    and refuses each call) and under-grants when only the workspace holds one
    (the index names a tool that was never built, the bug this change exists to
    close). So every live path answers; `None` means nobody could."""
    if skills_reachable is not None:
        return skills_reachable
    if app_slug is None or profile is None:
        return False
    from ..apps.skills import merged_profile_skills

    return bool(merged_profile_skills(app_slug, profile, _declared_shared_skills(app_slug)))


def dedupe_tools(tools: list[FunctionTool]) -> list[FunctionTool]:
    """`tools` with any repeat of a name dropped, first occurrence kept.

    Two definitions sharing a name is not a cosmetic wart: the provider rejects
    the whole payload, so one duplicated line in a config kills every turn that
    config drives. Names converge from routes that cannot see each other — a
    hand-written `allowed_tools` and the `read_skill` grant, `ls` and
    `list_files` after the rename (#241), a tool package whose command matches a
    built-in (`build_function_tools` checks collisions BETWEEN packages, never
    against ours) — so the check belongs wherever a list is finalised, and above
    all at the boundary the payload leaves through.

    First-wins makes the built-ins authoritative: the platform's guardrails
    (`_guard_workspace_full`, the output cap) are wrapped around those, so a
    package must not be able to shadow one. Logged, never silent — a shadowed
    tool is a config the deployer wants to know about."""
    seen: set[str] = set()
    out: list[FunctionTool] = []
    for t in tools:
        if t.name in seen:
            _LOGGER.warning("tool %r is defined more than once — keeping the first", t.name)
            continue
        seen.add(t.name)
        out.append(t)
    return out


def delegation_is_available(allowed: Collection[str] | None, has_subagents: bool) -> bool:
    """Whether this turn ends up holding `run_agent`.

    ONE function because two readers must never disagree: `build_tools` strips
    the tool when this is false, and the system prompt's delegation index is
    rendered only when it is true. Computed separately, they drifted — the block
    was unconditional, so an App that lists neither `run_agent` nor
    `save_subagent` (topic-hub) told the model to call a tool it did not have the
    moment a user dropped an `.agent/` file into the workspace. That is #537's
    failure inverted, and an adversarial review found it rather than a test.

    `read_skill` cannot drift this way because it is APPENDED where the index is
    decided; `run_agent` must stay opt-in per App, so it gets a shared predicate
    instead. True when there is someone to delegate to, or the means to create
    one — a sub-agent saved mid-turn is callable in the same turn."""
    raw = list(allowed) if allowed is not None else _WORKSPACE_TOOLS
    # Normalised the same way `build_tools` does. The table is only `ls` today,
    # so the two readers cannot disagree — but they read the SAME list through
    # different paths, and the point of one predicate is that adding an alias
    # cannot quietly split them.
    names = [LEGACY_TOOL_RENAMES.get(n, n) for n in raw]
    if "run_agent" not in names:
        return False
    return has_subagents or "save_subagent" in names


def _declared_shared_skills(app_slug: str) -> list[str]:
    """The App's opted-in shared skills (``app.json`` ``agent.skills``), or ``[]``
    when the manifest is missing/unreadable (test-synthetic slugs)."""
    from ..apps.manifest import load_app_manifest

    try:
        return list(load_app_manifest(app_slug).agent.skills)
    except (FileNotFoundError, ModuleNotFoundError, OSError):
        return []
