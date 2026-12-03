"""IsolatedProcessSandbox — the production backend this host runs.

A `LocalProcessSandbox` subclass that adds the isolation a *sandbox* must have
(otherwise it would be no better than the plain local backend): each handle runs
as its own Linux uid/gid under its own cgroup v2, so sandboxes cannot read,
signal, or starve one another. NO namespaces/jail — isolation is pure uid +
cgroups, the model that works in our pods.

Per handle, `create` allocates a numeric uid/gid from a pool, owns the workspace
to it (`chmod 700` + a default POSIX ACL so files the root host later writes stay
writable by the uid), and makes a cgroup with memory/cpu/pids caps; `exec` wraps
the command so it joins the cgroup and drops privilege via `setpriv`; `kill`
frees the uid and removes the cgroup. The file ops + the exec pump/timeout are
inherited from `LocalProcessSandbox` unchanged.
"""

from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import os
import shlex
import subprocess
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey

from .local_process import _HOME, _ITEM_CACHES, _TOOL_HOME, _TOOL_PATH, LocalProcessSandbox
from .protocol import EnforcedLimits, ExecResult, OutputSink, SandboxHandle, SandboxSpec

# cgroup v2 cpu.max uses a fixed 100ms accounting period.
_CPU_PERIOD = 100_000
# #775: uv's cache root, a sibling of the sandbox dirs on the same scratch
# volume — same filesystem as the venvs, which is what lets uv hardlink into
# them instead of copying.
_SIZE_UNITS = {"K": 1024, "M": 1024**2, "G": 1024**3}


def _parse_size(text: str) -> str:
    """Friendly size ("512M") → the byte string cgroup `memory.max` wants.

    cgroup v2 takes a raw byte count or the literal "max" — not a suffixed
    string — so the human-facing config unit is translated here."""
    text = text.strip()
    if text == "max":
        return "max"
    unit = _SIZE_UNITS.get(text[-1].upper())
    if unit is None:
        return str(int(text))
    return str(int(text[:-1]) * unit)


def _fmt_bytes(nbytes: int) -> str:
    """A resolved byte count → what cgroup v2's `memory.max` wants. 0 means
    unbounded and must reach the cgroup as `max`."""
    return "max" if nbytes <= 0 else str(nbytes)


def _cpu_max(cores: float) -> str:
    """Fractional cores → cgroup v2 `cpu.max` ("<quota> <period>")."""
    return f"{int(cores * _CPU_PERIOD)} {_CPU_PERIOD}"


def _acl_argv(workspace: Path, *uids: int) -> list[str]:
    """`setfacl` argv granting every `uid` rwx on the workspace AND as the
    default ACL.

    For the sandbox uid it is defence-in-depth since #504: app/host-written
    files are now chowned to it (real ownership, see `_own` / `reown`), so the
    default ACL is a belt-and-suspenders fallback for any residual root-written
    path. For the TOOL uid (docs/plan-tool-identity-secrets.md) it is how the
    two identities reach each other's files: a third-party tool writes as its
    own uid, and the default entry for the sandbox uid is what lets the user
    and the agent edit and delete those files — and the tool's entry is what
    lets it read theirs. A named entry is capped by the file's mask, which a
    later mode change shrinks; `exec` widens it around each tool call. One
    call, so the two entries can never be applied to different trees."""
    spec = ",".join(f"u:{uid}:rwx" for uid in uids)
    return ["setfacl", "-R", "-m", spec, "-d", "-m", spec, str(workspace)]


def _setpriv_cgroup_argv(
    cmd: list[str], *, uid: int, gid: int, cgroup: Path, group: int | None = None
) -> list[str]:
    """Wrap `cmd` so it (1) joins the per-handle cgroup by writing the shell's
    own pid into `cgroup.procs`, then (2) `exec`s `setpriv` to drop to the
    sandbox uid/gid. `cmd` rides through `"$@"`, so it is never re-quoted.

    `group` is a supplementary group to hold instead of none at all — the tool
    group, which is what reads the third-party bundles. Only a tool command
    gets one; the agent's own commands keep `--clear-groups`."""
    procs = shlex.quote(str(cgroup / "cgroup.procs"))
    script = f'echo $$ > {procs}; exec "$@"'
    groups = "--clear-groups" if group is None else f"--groups={group}"
    return [
        "sh",
        "-c",
        script,
        "sh",
        "setpriv",
        f"--reuid={uid}",
        f"--regid={gid}",
        groups,
        "--",
        *cmd,
    ]


class _CgroupManager:
    """Creates/removes a per-handle cgroup v2 directory under a delegated root.

    `root` is the delegated subtree (real `/sys/fs/cgroup/...` in production, a
    tmp dir in tests — the writes are identical plain-file writes either way).
    """

    def __init__(self, root: Path, *, memory_max: str, cpu_cores: float, pids_max: int) -> None:
        self._root = root
        self._memory_max = _parse_size(memory_max)
        self._cpu_max = _cpu_max(cpu_cores)
        self._pids_max = str(pids_max)
        # Kept as NUMBERS beside the cgroup spellings above: `effective` answers
        # "what does this sandbox cost", and `"100000 100000"` is a cpu.max line,
        # not a core count. Same two values, so the fallback below and the one in
        # `create` cannot disagree about which one won.
        self._cpu_cores = cpu_cores
        self._memory_bytes = 0 if self._memory_max == "max" else int(self._memory_max)

    def effective(self, cpu_cores: float | None, memory_bytes: int | None) -> EnforcedLimits:
        """The ceilings `create` would really write for these arguments."""
        return EnforcedLimits(
            cpu_cores=self._cpu_cores if cpu_cores is None else cpu_cores,
            memory_bytes=self._memory_bytes if memory_bytes is None else memory_bytes,
        )

    def create(
        self,
        name: str,
        *,
        cpu_cores: float | None = None,
        memory_bytes: int | None = None,
        pids_max: int | None = None,
    ) -> Path:
        cg = self._root / name
        cg.mkdir(parents=True, exist_ok=False)
        # Per-sandbox ceilings from the request; `None` falls back to this
        # host's configured default PER DIMENSION, so a spec stating only memory
        # keeps the host's cpu and pids. 0 is not None — it means explicitly
        # unbounded, and `_fmt_bytes` turns it into the cgroup's own `max`
        # (writing a literal 0 would OOM-kill every process instantly).
        memory = self._memory_max if memory_bytes is None else _fmt_bytes(memory_bytes)
        cpu = self._cpu_max if cpu_cores is None else _cpu_max(cpu_cores)
        pids = self._pids_max if pids_max is None else str(pids_max)
        (cg / "memory.max").write_text(memory)
        (cg / "cpu.max").write_text(cpu)
        (cg / "pids.max").write_text(pids)
        return cg

    def remove(self, cg: Path) -> None:
        # cgroup.kill (v2) reaps any procs still inside; then the now-empty
        # cgroup rmdir's. Both are best-effort — a tmp-fs fake can't rmdir a
        # populated dir, and a real leak is cleaned at pod restart.
        with contextlib.suppress(OSError):
            (cg / "cgroup.kill").write_text("1")
        with contextlib.suppress(OSError):
            cg.rmdir()


class _UidPool:
    """Hands out distinct numeric uid/gid pairs from an inclusive range.

    Bare numbers — no `/etc/passwd` entry is needed to `setuid`/`chown` to a
    uid. gid == uid (symmetric, and irrelevant to file isolation once the
    workspace is `chmod 700`). Freed ids are reused; exhaustion is loud."""

    def __init__(self, uid_min: int, uid_max: int) -> None:
        self._free: list[int] = list(range(uid_min, uid_max + 1))
        self._used: set[int] = set()

    def alloc(self) -> tuple[int, int]:
        if not self._free:
            raise RuntimeError("uid pool exhausted")
        uid = self._free.pop()
        self._used.add(uid)
        return uid, uid

    def free(self, uid: int, gid: int) -> None:
        if uid in self._used:
            self._used.discard(uid)
            self._free.append(uid)


def _run_setfacl(argv: list[str]) -> None:
    subprocess.run(argv, check=True, capture_output=True)


def _run_chown(path: Path, uid: int) -> None:
    """Chown `path` to `uid`, leaving the gid unchanged (-1). The host runs as
    root (or with CAP_CHOWN) — the same power `_provision` already uses.

    Never follows a symlink that IS `path` (the final component): every path
    here is inside a USER's workspace, so it may be a link they made. Following
    it chowned the target as root — a link to a file outside the workspace
    handed it to the sandbox uid — and a dangling one (pnpm's macOS-only
    `fsevents`) raised, failing every restore of the item. A symlinked DIRECTORY
    earlier in the path is still resolved by the kernel (`reown`'s `rglob` never
    descends into one; `_own` after an upload through one can reach outside —
    `_resolve` is lexical, a separate and older gap). Same rule as
    `tool_cache`'s `lchown`."""
    os.chown(path, uid, -1, follow_symlinks=False)


@dataclass(frozen=True)
class _Identity:
    uid: int
    gid: int
    cgroup: Path
    tool_uid: int | None = None
    """The uid this sandbox's third-party tools run as, or None on a host built
    without a tool group (they then run as `uid`, as they always did)."""


# A seam for the one true system-binary boundary (`setfacl`): the default shells
# out; tests inject a spy so they need neither root nor the `acl` package.
AclRunner = Callable[[list[str]], None]
# A seam for running a command AS one of a sandbox's uids, outside the exec
# path (no cgroup, no streaming): the per-call widening around a tool call. The
# default drops via `setpriv`; tests record the (uid, argv) pairs. Failures are
# expected and ignored — each uid can only change what it owns.
RunAs = Callable[[int, list[str]], None]


def _run_as(uid: int, argv: list[str]) -> None:
    subprocess.run(
        ["setpriv", f"--reuid={uid}", f"--regid={uid}", "--clear-groups", "--", *argv],
        check=False,
        capture_output=True,
    )


# A seam for the privileged `chown` in `_own` (#504): the default calls
# `os.chown`; tests inject a spy to assert the (path, uid) pairs non-root (the
# uid pool is pinned to the caller's own uid).
ChownRunner = Callable[[Path, int], None]

logger = logging.getLogger(__name__)


class IsolatedProcessSandbox(LocalProcessSandbox):
    """`LocalProcessSandbox` + per-handle uid/gid + cgroup isolation (no jail).

    Inherits the file ops and the exec pump/timeout unchanged; overrides only
    `create` (allocate identity, own + ACL the workspace, make the cgroup),
    `kill` (free the identity, reap the cgroup), and the `_exec_argv` seam (wrap
    the command in a cgroup-join + `setpriv` privilege drop). The host process
    must run as root to setuid/chown.
    """

    def __init__(
        self,
        *,
        uid_min: int,
        uid_max: int,
        cgroup_root: str | Path,
        root_dir: str | Path | None = None,
        exec_timeout: float = 60.0,
        log_timeout: float = 60.0,
        tools_dir: Path | None = None,
        memory_max: str = "512M",
        cpu_cores: float = 1.0,
        pids_max: int = 512,
        acl_runner: AclRunner | None = None,
        chown_runner: ChownRunner | None = None,
        tool_gid: int | None = None,
        tool_secret_key: X25519PrivateKey | None = None,
        run_as: RunAs | None = None,
    ) -> None:
        super().__init__(
            root_dir=Path(root_dir) if root_dir is not None else None,
            exec_timeout=exec_timeout,
            log_timeout=log_timeout,
            isolate=False,  # uid + cgroup ARE the isolation; no namespaces
            tools_dir=tools_dir,
            tool_secret_key=tool_secret_key,
        )
        self._pool = _UidPool(uid_min, uid_max)
        self._cgroups = _CgroupManager(
            Path(cgroup_root),
            memory_max=memory_max,
            cpu_cores=cpu_cores,
            pids_max=pids_max,
        )
        self._identities: dict[str, _Identity] = {}
        self._acl_runner: AclRunner = acl_runner or _run_setfacl
        self._chown_runner: ChownRunner = chown_runner or _run_chown
        # One hand-over per cache at a time (see `_hand_over_if_anothers`).
        self._handover_locks: dict[Path, threading.Lock] = {}
        self._run_as: RunAs = run_as or _run_as
        self._alloc_lock = asyncio.Lock()
        # docs/plan-tool-identity-secrets.md: the group every sandbox's TOOL uid
        # holds and no sandbox uid does — it is what reads the third-party
        # bundles. Without one there is no second identity to run a tool as.
        self._tool_gid = tool_gid
        if tool_gid is None:
            logger.warning(
                "isolated sandbox built without a tool group: third-party tools run "
                "as the sandbox's own uid, so the agent can read their files and "
                "their environment"
            )

    async def effective_limits(self, spec: SandboxSpec) -> EnforcedLimits:
        """What this sandbox will really be capped at — the cgroup manager's own
        answer, so the number published is the number written to `cpu.max`."""
        return self._cgroups.effective(spec.cpu_cores, spec.memory_bytes)

    async def create(self, spec: SandboxSpec, item_id: str | None = None) -> SandboxHandle:
        # `item_id` is forwarded, not ignored: the base keys this sandbox's uv
        # cache by it (#775), and a uid cannot stand in — this class POOLS uids
        # and frees them on kill, so a uid-keyed cache would be handed to the
        # next tenant. Dropping the argument here left `_item_of` empty and the
        # cache back on a per-sandbox uuid; keeping the old SIGNATURE broke
        # `POST /sandboxes` outright, because the controller passes it.
        async with self._alloc_lock:  # serialize uid allocation across handles
            handle = await super().create(spec, item_id)
            taken: list[int] = []
            cgroup: Path | None = None
            try:
                uid, gid = self._pool.alloc()
                taken.append(uid)
                # The tool identity is a second uid from the SAME pool: the range
                # is already the one the operator set aside for sandboxes, so it
                # needs no setting of its own and cannot collide with a host
                # account.
                tool_uid = self._pool.alloc()[0] if self._tool_gid is not None else None
                if tool_uid is not None:
                    taken.append(tool_uid)
                ws = self._workspace(handle)
                cgroup = await asyncio.to_thread(
                    functools.partial(
                        self._cgroups.create,
                        handle.id,
                        cpu_cores=spec.cpu_cores,
                        memory_bytes=spec.memory_bytes,
                        pids_max=spec.pids_max,
                    )
                )
                tools = () if tool_uid is None else (tool_uid,)
                await asyncio.to_thread(self._provision, ws, uid, *tools)
            except BaseException:
                # Nothing half-made survives: a uid taken here and never freed is
                # one this host never hands out again, and nothing would notice.
                for taken_uid in taken:
                    self._pool.free(taken_uid, taken_uid)
                if cgroup is not None:
                    await asyncio.to_thread(self._cgroups.remove, cgroup)
                with contextlib.suppress(Exception):
                    await LocalProcessSandbox.kill(self, handle)
                raise
            self._identities[handle.id] = _Identity(
                uid=uid, gid=gid, cgroup=cgroup, tool_uid=tool_uid
            )
            return handle

    def _own(self, handle: SandboxHandle, target: Path) -> None:
        # #504: chown the just-written path AND every ancestor up to the
        # workspace root to the sandbox uid, so a newly-created nested path is
        # uid-owned end to end — not just the leaf (a mid-chain root-owned dir
        # still blocks git / rmdir, which check ownership, not the default ACL).
        # Chowning a component already owned by the uid is an idempotent no-op.
        # The loop only touches the workspace root and paths below it, never the
        # infra siblings (`.home`/`.tools`/`.ready`) or the shared root above.
        uid = self._identities[handle.id].uid
        workspace = self._workspace(handle)
        node = target
        while node == workspace or workspace in node.parents:
            self._chown_runner(node, uid)
            if node == workspace:
                break
            node = node.parent

    async def reown(self, handle: SandboxHandle) -> None:
        # #504: the host's bulk rsync restore (NfsArchive.restore) writes files
        # as root — no `-o` — bypassing per-write `_own`, so the restored tree
        # comes back root-owned. Recursively re-own the whole workspace to the
        # sandbox uid so git / chmod work inside. Idempotent (chowning an
        # already-uid file is a no-op); the per-write `_own` covers everything
        # that DOESN'T bypass the sandbox (upload / create_file / mkdir).
        await asyncio.to_thread(self._reown_sync, handle)

    def _reown_sync(self, handle: SandboxHandle) -> None:
        ident = self._identities[handle.id]
        workspace = self._workspace(handle)
        self._chown_runner(workspace, ident.uid)
        for path in workspace.rglob("*"):
            self._chown_runner(path, ident.uid)

    def _provision(self, workspace: Path, uid: int, *tool_uids: int) -> None:
        # Own the workspace to the sandbox uid (gid left as-is via -1, so this
        # works non-root when uid == the caller) and lock it to the owner; the
        # default ACL keeps root-host-written files writable by the uid — and,
        # when there is a tool uid, keeps each one's files writable by the other.
        os.chown(workspace, uid, -1)
        os.chmod(workspace, 0o700)
        self._acl_runner(_acl_argv(workspace, uid, *tool_uids))
        # #393: the per-sandbox HOME (a workspace sibling) must be writable by
        # the dropped uid so the carrier launcher's HOME/caches + a user's `pip
        # --user` install land there. No default ACL — only the uid writes here.
        self._own_privately(workspace.parent / _HOME, uid)
        for tool_uid in tool_uids:
            tool_home = workspace.parent / _TOOL_HOME
            tool_home.mkdir(exist_ok=True)
            self._own_privately(tool_home, tool_uid)

    def _own_privately(self, path: Path, uid: int) -> None:
        """Hand one infra-area dir to the sandbox uid, 0700 — `.home` (#393) and
        the project venv (#775), both of which the dropped uid has to write and
        neither of which anyone else may read. Idempotent: chowning to the same
        uid is a no-op, which is what lets the exec path redo it."""
        os.chown(path, uid, -1)
        os.chmod(path, 0o700)

    def _ensure_venv(self, handle: SandboxHandle, root: Path) -> Path:
        """The base makes the dir; here it also has to be OWNED correctly.

        `uv sync` is the thing that fills it, and it runs as the sandbox uid via
        `setpriv` — so a directory this pod owns is one uv cannot write, and the
        profile's whole environment fails to build. Idempotent, like `.home`:
        chowning to the same derived uid is a no-op, which is what lets the exec
        path redo it every time."""
        venv = super()._ensure_venv(handle, root)
        self._own_privately(venv, self._identities[handle.id].uid)
        return venv

    def _own_cache(self, handle: SandboxHandle, cache: Path) -> None:
        """The cache belongs to the ITEM, so it outlives any one sandbox — but
        the uid that must fill it is per sandbox (derived here, POOLED on the
        host) and cannot be assumed. Re-established every exec, the same shape
        `.home` has, for the same reason.

        0700 is what makes the key's guarantee real: a cache only the tenant
        that filled it can read is the entire argument for keeping one.

        A cache last filled under ANOTHER uid is handed over whole, not just its
        top dir: everything inside is still that uid's, and `uv sync` died on
        `sdists-v9/.git: Permission denied` in front of every exec of the item
        (docs/plan-host-persist-stamp.md P6). Only when the CONTENTS are another
        uid's, read off the first level: the top is no signal, because
        `_release_cache` gives it back to the service on every last kill, and
        judged by it every reopen walked the whole tree on the event loop
        (review round 1). When the pool hands the same uid back, nothing walks.

        The hand-over itself is `_before_exec`'s, off the event loop: this runs
        inside the synchronous `_exec_argv`, where a walk of the whole cache
        stood every sandbox on the pod still (review round 3). A cache that is
        STILL another uid's here is therefore not walked but refused — the
        caller falls back as for any cache it cannot prepare — rather than
        pointing the command at files it cannot read."""
        uid = self._identities[handle.id].uid
        if self._contents_owned_by_another(cache, uid):
            raise PermissionError(f"{cache} holds another uid's files and was not handed over")
        self._own_privately(cache, uid)

    async def _before_exec(self, handle: SandboxHandle) -> None:
        """Hand the item's caches over to this sandbox's uid, in a worker thread.

        The walk is one chown per entry of the item's whole cache. The pool
        hands out the last-freed uid first, so a reopen usually draws another
        uid and this is the common case, not the rare one. Per cache, so one
        that cannot be handed over does not cost the other; a failure is left to
        `_own_cache`, which refuses the cache and lets the exec go on without."""
        await super()._before_exec(handle)
        identity = self._identities.get(handle.id)
        if identity is None:
            return  # not ours: `_exec_argv` is the one that says so
        for name in _ITEM_CACHES:
            cache = self._root / name / self._cache_key(handle)
            try:
                await asyncio.to_thread(self._hand_over_if_anothers, cache, identity.uid)
            except OSError:
                logger.warning(
                    "isolated_process: cannot hand the cache at %s over to uid %d",
                    cache,
                    identity.uid,
                    exc_info=True,
                )

    def _hand_over_if_anothers(self, cache: Path, uid: int) -> None:
        """Runs in a worker thread, so two of these can meet on ONE cache — two
        sandboxes of an item, or a walk still going for a sandbox just killed.
        Overlapped, each chowns to its own uid and whichever ends last leaves the
        first level its own over deeper entries that are the other's: the one
        state the first-level check cannot see (review round 4). One at a time
        per cache — what the event loop gave for free while this ran on it —
        and the check is made INSIDE the lock, against what the last walk left.

        A `threading.Lock`, held by the thread: a cancelled `exec` stops waiting
        for its walk but does not stop it."""
        with self._handover_locks.setdefault(cache, threading.Lock()):
            if cache.is_dir() and self._contents_owned_by_another(cache, uid):
                self._hand_over(cache, uid)

    @staticmethod
    def _contents_owned_by_another(cache: Path, uid: int) -> bool:
        """Does anything at the cache's first level belong to someone else?"""
        with os.scandir(cache) as entries:
            return any(e.stat(follow_symlinks=False).st_uid != uid for e in entries)

    def _hand_over(self, root: Path, uid: int) -> None:
        """Every entry under ``root`` to ``uid``. `os.walk` does not descend a
        symlinked dir and `chown_runner` does not follow a link: a link the last
        tenant planted pointing outside the cache changes owner itself, and
        nothing it points at does.

        BOTTOM-UP, so the first level — what `_contents_owned_by_another` reads
        — changes last: a walk cut short (the pod dies, an error) leaves that
        level the old uid's, and the next exec walks again. Top-down, a cut
        walk looked finished for good (review round 2). An entry that vanished
        under the walk (a sibling sandbox of the item removing a temp dir)
        needs no owner, so it is skipped rather than ending the walk."""
        for dirpath, dirnames, filenames in os.walk(root, topdown=False):
            for name in (*dirnames, *filenames):
                with contextlib.suppress(FileNotFoundError):
                    self._chown_runner(Path(dirpath) / name, uid)

    def _release_cache(self, handle: SandboxHandle) -> None:
        """Hand the item's cache back to THIS SERVICE when its LAST sandbox ends.

        The cache outlives the sandbox deliberately, but `_own_cache` left it
        owned by that sandbox's uid — and this backend hands uids back to a pool
        on kill. Without this, the next tenant of that uid reads and writes the
        previous item's cache: exactly the inheritance keying by item was chosen
        to prevent, one step later. Owned by the service between sandboxes, and
        re-chowned to the new uid the next time the item runs.

        The last, because `kill` is per-HANDLE and the cache is per-ITEM. This
        host mints a fresh uuid handle per create, so one item can have two live
        sandboxes here — which is not exotic, it is what the #366 rebuild race
        produces every time two app pods wake one cold item: the loser kills its
        orphan while the winner is running. Releasing on that kill revoked the
        WINNER's access to a cache its `uv sync` was filling, so the sync died
        of EACCES and took the turn with it. The orphan usually never exec'd, so
        it had taken no ownership to hand back and the release was pure damage.
        """
        key = self._cache_key(handle)
        still_live = any(
            self._cache_key(SandboxHandle(id=other)) == key
            for other in self._dirs
            if other != handle.id
        )
        if still_live:
            return
        for name in _ITEM_CACHES:  # the uv cache and the pnpm store (P7)
            cache = self._root / name / key
            if cache.is_dir():
                with contextlib.suppress(OSError):
                    self._own_privately(cache, os.getuid())

    def _ensure_home(self, handle: SandboxHandle, root: Path) -> Path:
        """The base makes the dir; here it also has to be OWNED correctly.

        A dir the exec path has to create belongs to this service's process,
        while the command that follows drops to the sandbox uid via `setpriv` —
        a plain `mkdir` would hand it a HOME it cannot write, which is the same
        failure from the permission side."""
        home = super()._ensure_home(handle, root)
        self._own_privately(home, self._identities[handle.id].uid)
        return home

    async def kill(self, handle: SandboxHandle) -> None:
        ident = self._identities.pop(handle.id, None)
        if ident is not None:
            await asyncio.to_thread(self._cgroups.remove, ident.cgroup)
        # The uid goes back to the pool only AFTER `super().kill()` has run
        # `_release_cache`. While that release was unconditional the order did
        # not matter — the cache returned to the service on the same tick — but
        # it can now be DEFERRED (another sandbox for this item is still live),
        # and a deferred release leaves the cache owned 0700 by a uid already
        # back in the pool. Whoever takes that uid next could read the surviving
        # item's downloads until its own next exec re-chowns them: the
        # inheritance keying by ITEM was chosen to prevent, through the guard
        # that was added to protect the same cache.
        try:
            await super().kill(handle)
        finally:
            # In a `finally` because `_identities.pop` above already happened:
            # once the teardown raises — a `CancelledError` during the rmtree
            # is the realistic one, from a client disconnect or SIGTERM —
            # nothing else could ever free this uid, and a leaked uid is
            # invisible because it is simply never handed out again.
            if ident is not None:
                self._pool.free(ident.uid, ident.gid)
                if ident.tool_uid is not None:
                    self._pool.free(ident.tool_uid, ident.tool_uid)

    async def exec(
        self,
        handle: SandboxHandle,
        cmd: list[str],
        on_output: OutputSink | None = None,
        env: Mapping[str, str] | None = None,
        exec_timeout: float | None = None,
        tool: bool | str = False,
    ) -> ExecResult:
        as_tool = tool if isinstance(tool, str) else None
        ident = self._identities.get(handle.id)
        if (
            as_tool is None
            or ident is None
            or ident.tool_uid is None
            or self._refuse_tool_exec(handle, cmd, as_tool) is not None
        ):
            # The agent's own command, a host without a tool identity, or a call
            # the base is about to refuse: nothing of the workspace to hand over.
            return await super().exec(
                handle, cmd, on_output, env, exec_timeout=exec_timeout, tool=tool
            )
        # docs/plan-tool-identity-secrets.md: each identity reaches the other's
        # files only through its named ACL entry, which a file's MASK caps — and
        # any mode set after creation shrinks it (`chmod 644`, an archive the
        # agent unpacked, a tool's 0600 temp file renamed into place). On a file
        # with an ACL, `chmod g+…` sets the mask, so each identity widens what
        # IT OWNS, AS ITSELF: the sandbox uid before the call, the tool uid
        # after. NOT as root: a root walk over a tree the agent writes can be
        # raced — a process it left running swaps a file for a symlink mid-walk
        # and root grants it the target, any file on the host (review round 2,
        # reproduced). As the owner, a race only makes a uid change what it
        # already owns. Nobody outside the two named entries gains anything:
        # the owning group is the sandbox's own, and "other" is untouched.
        # A walk of the workspace each way: the price of sharing it.
        # Before, the agent's directories and the files its group can already
        # read (644 -> 664): the tool can then create where the agent unpacked
        # and edit what a tool always could — while a file the agent made 600
        # (an SSH key, say), with no group access at all, stays as it chose.
        # After, only the tool's own files, so its outputs — 0600 temp files
        # renamed into place included — are the agent's to read and edit.
        # `find` does not follow symlinks.
        ws = str(self._workspace(handle))
        shared = ["find", ws, "(", "-type", "d", "-o", "-perm", "-g+r", ")"]
        shared += ["-exec", "chmod", "g+rwX", "{}", "+"]
        await asyncio.to_thread(self._run_as, ident.uid, shared)
        try:
            return await super().exec(
                handle, cmd, on_output, env, exec_timeout=exec_timeout, tool=tool
            )
        finally:
            made = ["find", ws, "-user", str(ident.tool_uid), "-exec", "chmod", "g+rwX", "{}", "+"]
            await asyncio.to_thread(self._run_as, ident.tool_uid, made)

    def _exec_argv(
        self, handle: SandboxHandle, cmd: list[str], as_tool: str | None = None
    ) -> tuple[list[str], Path, dict[str, str]]:
        argv, cwd, env = super()._exec_argv(handle, cmd, as_tool=as_tool)
        ident = self._identities[handle.id]
        env["TMPDIR"] = str(cwd)  # per-handle tmp inside the workspace
        if as_tool is None or ident.tool_uid is None:
            wrapped = _setpriv_cgroup_argv(argv, uid=ident.uid, gid=ident.gid, cgroup=ident.cgroup)
            return wrapped, cwd, env
        # A third-party tool: its own uid, the tool group, its own HOME — the
        # SAME cgroup, so its limits and its owner's bill are unchanged. The
        # launcher builds its user site from `SANDBOX_HOME` and Python adds one
        # from `HOME`; both must be a dir the agent cannot write, and Python must
        # not add any other (`PYTHONNOUSERSITE`) nor the script's own dir
        # (`PYTHONSAFEPATH`). `exec` keeps these over the caller's (`_TOOL_PINNED`).
        tool_home = str(self._ensure_tool_home(handle, ident.tool_uid))
        env["HOME"] = tool_home
        env["SANDBOX_HOME"] = tool_home
        env["TMPDIR"] = str(Path(tool_home) / "tmp")
        env["PYTHONNOUSERSITE"] = "1"
        env["PYTHONSAFEPATH"] = "1"
        # Nothing that points at the agent's environment: its PATH heads with a
        # shim into the project venv, and these name that venv, uv's cache and
        # the item's pnpm store (0700 to the agent's uid: a tool would get EACCES).
        env["PATH"] = _TOOL_PATH
        for name in (
            "VIRTUAL_ENV",
            "UV_PROJECT_ENVIRONMENT",
            "UV_CACHE_DIR",
            "SANDBOX_JAILBIN",
            "npm_config_store_dir",
        ):
            env.pop(name, None)
        assert self._tool_gid is not None  # a tool uid exists only with a group
        wrapped = _setpriv_cgroup_argv(
            argv,
            uid=ident.tool_uid,
            gid=ident.tool_uid,
            cgroup=ident.cgroup,
            group=self._tool_gid,
        )
        return wrapped, cwd, env

    def _ensure_tool_home(self, handle: SandboxHandle, tool_uid: int) -> Path:
        """The tool identity's HOME, guaranteed where it is used — the shape
        `_ensure_home` has for the sandbox's, for the same reason."""
        home = self._require(handle) / _TOOL_HOME
        home.mkdir(exist_ok=True)
        self._own_privately(home, tool_uid)
        # Its TMPDIR too (review round 3): in the workspace, a tool's private
        # temp file — a credential written out for a subprocess — sat where the
        # agent could move it aside mid-run and read it after the call.
        tmp = home / "tmp"
        tmp.mkdir(exist_ok=True)
        self._own_privately(tmp, tool_uid)
        return home
