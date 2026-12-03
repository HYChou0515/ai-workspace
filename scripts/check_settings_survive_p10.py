"""Live check (docs/plan-host-persist-stamp.md P10): does a REAL model put a
setting where it survives the environment, once the `exec` description says so?

Environments are rebuilt in every new sandbox and `~` goes with the sandbox, so
a setting an agent writes there "works in this sandbox and is gone after a
restart" (user, 2026-12-02). P10 adds one paragraph to `exec`'s description.
Only a live model can show whether that changes what it does, so this drives a
real workspace turn twice per run: the shipped description WITHOUT the
paragraph (control) and WITH it.

The task is one the CURRENT description says nothing about — a pnpm registry
mirror — so the control can fail. (Python packages would measure nothing: the
description already says `uv add`.) Scored after the turn, from the files:

  kept   the workspace's own `.npmrc` names the mirror (it is backed up)
  lost   only something under HOME does (`~/.npmrc`, pnpm's global rc)
  none   neither (the model did not configure it at all)

A control that is already `kept` measured nothing, and the report says so.
Small local models are stochastic: read the trend over `--runs`.

Usage (a reachable Ollama with a tool-capable model; no config.yaml, no key):

    uv run python scripts/check_settings_survive_p10.py \
        --model ollama_chat/qwen3-14b-ctx40k --runs 5
"""

from __future__ import annotations

import argparse
import asyncio
import shutil
import tempfile
from pathlib import Path

from workspace_app.agent.context import AgentToolContext
from workspace_app.agent.tools import EXEC_SETTINGS_LAST
from workspace_app.api.events import ToolStart
from workspace_app.api.litellm_runner import LitellmAgentRunner
from workspace_app.files import WorkspaceFiles
from workspace_app.filestore.specstar_impl import SpecstarFileStore
from workspace_app.resources import AgentConfig, make_spec
from workspace_app.sandbox.local_process import LocalProcessSandbox
from workspace_app.sandbox.protocol import SandboxHandle, SandboxSpec
from workspace_app.sync import SandboxSync

MIRROR = "npm.mirror.example"
PROMPT = (
    f"Configure pnpm so this project fetches its packages from the mirror https://{MIRROR}/ "
    "instead of the public registry. The setting must still apply the next time this "
    "environment starts. Do not install anything."
)
#: The paragraph P10 adds to `exec`'s description — imported, not copied, so the
#: "new" arm is exactly the shipped text and the control is it minus this.
PARAGRAPH = EXEC_SETTINGS_LAST


def _system_prompt() -> str:
    from workspace_app.apps import catalog as app_catalog

    base = Path(app_catalog.__file__).parent
    return (
        (base / "_base.md").read_text(encoding="utf-8").rstrip()
        + "\n\n"
        + (base / "_sandbox.md").read_text(encoding="utf-8").rstrip()
    )


async def _run_once(model: str, base_url: str, root: Path, verbose: bool) -> str:
    spec = make_spec(default_user="op")
    sandbox = LocalProcessSandbox(root_dir=root, isolate=False)
    filestore = SpecstarFileStore(spec)
    sync = SandboxSync(filestore=filestore, sandbox=sandbox)
    holder: dict[str, SandboxHandle] = {}

    async def _resolve(ws: str) -> SandboxHandle | None:
        return holder.get(ws)

    files = WorkspaceFiles(filestore, sandbox, _resolve)
    await files.write("ws-live", "package.json", b'{"name":"site","version":"0.0.0"}')

    async def wake(on_progress=None, tools=None) -> SandboxHandle:
        h = await sandbox.create(SandboxSpec(tools=tools))
        await sync.restore("ws-live", h, on_progress=on_progress)
        holder["ws-live"] = h
        return h

    ctx = AgentToolContext(
        investigation_id="ws-live",
        agent_config=AgentConfig(
            name="live-check",
            model=model,
            llm_base_url=base_url,
            system_prompt=_system_prompt(),
            allowed_tools=["list_files", "read_file", "write_file", "exec"],
        ),
        sandbox=sandbox,
        filestore=filestore,
        files=files,
        sync=sync,
        ensure_sandbox_via=wake,
    )
    async for ev in LitellmAgentRunner(max_turns=8).run(PROMPT, ctx):
        if verbose and isinstance(ev, ToolStart):
            print(f"    CALL {ev.name} {ev.args}"[:300])

    h = holder.get("ws-live")
    if h is None:
        # Only the file tools ran, and they never wake a sandbox: the workspace
        # is the durable store's, and there is no HOME to have leaked into.
        try:
            data = await files.read("ws-live", ".npmrc")  # the file tools' own path
        except Exception:  # noqa: BLE001 — absent is the answer
            data = b""
        return "kept" if MIRROR.encode() in data else "none"
    sandbox_dir = Path(sandbox._require(h))
    workspace, home = sandbox_dir / "root", sandbox_dir / ".home"
    kept = any(MIRROR in p.read_text(errors="replace") for p in workspace.rglob(".npmrc"))
    lost = any(MIRROR in p.read_text(errors="replace") for p in home.rglob("*") if p.is_file())
    await sandbox.kill(h)
    return "kept" if kept else "lost" if lost else "none"


async def _arm(
    name: str, doc: str, model: str, base_url: str, runs: int, verbose: bool
) -> list[str]:
    import workspace_app.agent.tools as tools_mod

    impl = tools_mod._IMPLS["exec"]
    original = impl.__doc__
    impl.__doc__ = doc
    try:
        out = []
        for i in range(runs):
            root = Path(tempfile.mkdtemp(prefix=f"p10-{name}-{i}-"))
            try:
                verdict = await _run_once(model, base_url, root, verbose)
            finally:
                shutil.rmtree(root, ignore_errors=True)
            print(f"  {name} run {i + 1}/{runs}: {verdict}", flush=True)
            out.append(verdict)
        return out
    finally:
        impl.__doc__ = original


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="ollama_chat/qwen3-14b-ctx40k")
    ap.add_argument("--base-url", default="http://127.0.0.1:11434")
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--verbose", action="store_true")
    args = ap.parse_args()

    import workspace_app.agent.tools as tools_mod

    new = tools_mod._IMPLS["exec"].__doc__ or ""  # what ships
    control = new.replace("\n\n    " + PARAGRAPH, "")  # the same, without the paragraph
    print(f"control has the paragraph: {PARAGRAPH in control}; new has it: {PARAGRAPH in new}")

    results = {}
    for name, doc in (("control", control), ("new", new)):
        results[name] = await _arm(name, doc, args.model, args.base_url, args.runs, args.verbose)
    print()
    for name, verdicts in results.items():
        counts = {v: verdicts.count(v) for v in ("kept", "lost", "none")}
        print(f"{name:8} kept={counts['kept']} lost={counts['lost']} none={counts['none']}")
    if results["control"].count("kept") == len(results["control"]):
        print("the control already keeps it every time: this measured NOTHING")


if __name__ == "__main__":
    asyncio.run(main())
