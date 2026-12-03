"""The app twin does NOT pin pnpm's store (docs/plan-host-persist-stamp.md §2).

App-only on purpose, and so NOT in `test_project_venv_shim.py`, whose host twin
is generated from it (`scripts/gen_host_shim_twin.py`): the host DOES pin the
store (`sandbox-host/tests/test_pnpm_store.py`).
"""

from __future__ import annotations

from pathlib import Path

from workspace_app.sandbox.local_process import LocalProcessSandbox
from workspace_app.sandbox.protocol import SandboxSpec


async def test_an_items_home_is_already_one_path_so_pnpm_keeps_its_own_store(
    tmp_path: Path,
) -> None:
    """Why this twin does NOT pin pnpm's store, unlike the host's P7
    (docs/plan-host-persist-stamp.md): here the sandbox dir IS the item's
    (#345), so `HOME` — and pnpm's default store under it — is already the same
    path in every sandbox of the item. Pinning it elsewhere would CHANGE the
    path once, under every live workspace whose `node_modules` names the old
    one: pnpm then asks "remove and reinstall?" with no TTY to answer
    (review round 1)."""
    sb = LocalProcessSandbox(root_dir=tmp_path / "sb", isolate=False)
    first = await sb.create(SandboxSpec(), sandbox_id="item-a")
    again = await sb.create(SandboxSpec(), sandbox_id="item-a")

    envs = [sb._exec_argv(h, ["true"])[2] for h in (first, again)]

    assert envs[0]["HOME"] == envs[1]["HOME"]
    assert not [e for e in envs if "npm_config_store_dir" in e], envs
