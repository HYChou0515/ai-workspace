"""pnpm's store is the item's on the host (docs/plan-host-persist-stamp.md P7).

Host-only on purpose, and so NOT in `test_project_venv_shim.py`, which is
generated from the app copy (`scripts/gen_host_shim_twin.py`): the app twin
does not pin the store — its sandbox dir is the item's, so HOME is already one
path (plan §2; `tests/sandbox/test_pnpm_store.py` pins that side).
"""

from __future__ import annotations

from pathlib import Path

from sandbox_host.local_process import LocalProcessSandbox
from sandbox_host.protocol import SandboxSpec


async def test_every_sandbox_of_an_item_names_the_same_pnpm_store(tmp_path):
    """pnpm writes its store's ABSOLUTE path into `node_modules/.modules.yaml`
    and refuses to go on when the next install names another one
    (`ERR_PNPM_ABORTED_REMOVE_MODULES_DIR_NO_TTY`, 2026-12-02). Its default is
    under HOME, and HOME here is `<root>/<sandbox id>/.home` — a new path in
    every sandbox. So the store is the item's, like the uv cache, and every
    sandbox of the item spells it the same (docs/plan-host-persist-stamp.md P7).
    An env var beats a project `.npmrc` (measured, V1b), so a `store-dir` an
    agent wrote there cannot move it either."""
    sb = LocalProcessSandbox(root_dir=tmp_path / "sb", isolate=False)
    first = await sb.create(SandboxSpec(), item_id="item-a")
    second = await sb.create(SandboxSpec(), item_id="item-a")

    stores = {sb._exec_argv(h, ["true"])[2]["npm_config_store_dir"] for h in (first, second)}

    (store,) = stores
    assert Path(store) == tmp_path / "sb" / ".pnpm-store" / "item-a"
    assert Path(store).is_dir()


def test_the_sweep_bounds_the_pnpm_stores_too(tmp_path):
    """The per-item store (P7) grows without bound like the uv cache, so the same
    ceiling, policy and in-use rule apply to it: oldest idle first, never a live
    item's. And an item with only a store is still a cache key, or the app's
    cross-pod in-use question never gets asked about it."""
    sb = LocalProcessSandbox(root_dir=tmp_path / "sb", isolate=False)
    for item in ("idle", "busy"):
        store = tmp_path / "sb" / ".pnpm-store" / item
        store.mkdir(parents=True)
        (store / "blob").write_bytes(b"x" * 8192)

    assert {"idle", "busy"} <= sb.cache_keys_present()
    removed = sb.sweep_uv_cache(in_use={"busy"}, max_bytes=1)

    assert removed == ["idle"]
    assert not (tmp_path / "sb" / ".pnpm-store" / "idle").exists()
    assert (tmp_path / "sb" / ".pnpm-store" / "busy").is_dir()


async def test_a_pnpm_store_it_cannot_prepare_does_not_take_the_turn_down(
    tmp_path: Path, caplog
) -> None:
    """The pnpm store (P7) is best-effort like the uv cache: one that cannot be
    made costs pnpm's own per-sandbox default, never the exec — and it is not
    named, since pnpm would then record a store that does not exist. And it is
    SAID: pnpm then falls back to a per-sandbox path, which is exactly how the
    item breaks again on its next sandbox."""
    import logging

    sb = LocalProcessSandbox(root_dir=tmp_path / "sb", isolate=False)
    h = await sb.create(SandboxSpec(), item_id="item-a")
    store_root = tmp_path / "sb" / ".pnpm-store"
    store_root.mkdir(parents=True, exist_ok=True)
    (store_root / "item-a").write_text("in the way")

    res = await sb.exec(h, ["echo", "still ran"])

    assert res.exit_code == 0, res.stderr.decode()
    assert b"still ran" in res.stdout
    with caplog.at_level(logging.WARNING):
        _argv, _cwd, env = sb._exec_argv(h, ["true"])
    assert "npm_config_store_dir" not in env, env.get("npm_config_store_dir")
    assert [r for r in caplog.records if "pnpm store" in r.getMessage()], [
        r.getMessage() for r in caplog.records
    ]
