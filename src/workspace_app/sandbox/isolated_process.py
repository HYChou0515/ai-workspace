"""IsolatedProcessSandbox — per-item OS-user + cgroup isolation for the LOCAL
sandbox on a SHARED working volume (#345).

A `LocalProcessSandbox` subclass that adds the isolation a *sandbox* must have
once item dirs are siblings on one shared volume: each item's `exec` runs as its
OWN Linux uid under its OWN cgroup v2 slice, so co-tenant items can't read,
signal, or starve one another even though their dirs live side by side. NO
namespaces/jail — pure uid + cgroups, the model that works in our pods (ported
from the standalone sandbox host's `IsolatedProcessSandbox`).

#345 twist vs the host's pool-allocated version: the uid is DERIVED from the
item id (`uid_base + xxhash(item_id) % uid_range`), so it is STABLE on every pod.
That keeps file ownership on the shared vol + the cgroup consistent fleet-wide
with ZERO cross-pod coordination, makes `create` idempotent (a pod re-attaching
to an item another pod provisioned chowns to the same uid — a no-op), and means
recycle frees no uid (nothing was allocated). The host runs as root (or with
CAP_SETUID/SETGID) to setuid/chown; a host without those caps must use the plain
`LocalProcessSandbox` (the factory picks per `sandbox.isolation`).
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
from collections.abc import Callable
from pathlib import Path

import xxhash

from ..capacity.cgroup_usage import Target
from .local_process import _HOME, _UV_CACHE, LocalProcessSandbox, _validate_sandbox_id
from .protocol import EnforcedLimits, SandboxHandle, SandboxSpec

logger = logging.getLogger(__name__)

# cgroup v2 cpu.max uses a fixed 100ms accounting period.
_CPU_PERIOD = 100_000
_SIZE_UNITS = {"K": 1024, "M": 1024**2, "G": 1024**3}
# CAP_SETUID is capability bit 7 (linux/capability.h) — needed to drop to a
# foreign uid without being root.
_CAP_SETUID_BIT = 7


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
    """A resolved byte count → what cgroup v2's `memory.max` wants. 0 is this
    feature's "unbounded" sentinel everywhere else, and it must reach the cgroup
    as `max` — writing a literal 0 would OOM-kill every process instantly."""
    return "max" if nbytes <= 0 else str(nbytes)


def _cpu_max(cores: float) -> str:
    """Fractional cores → cgroup v2 `cpu.max` ("<quota> <period>")."""
    return f"{int(cores * _CPU_PERIOD)} {_CPU_PERIOD}"


def _derive_uid(item_id: str, *, uid_base: int, uid_range: int) -> int:
    """Map an item id to a STABLE numeric uid: ``uid_base + xxhash(item_id) %
    uid_range``. A pure function of the id, so every pod derives the SAME uid for
    an item — file ownership on the shared vol and the cgroup stay consistent
    fleet-wide with no coordination, and recycle needs no uid free (nothing was
    allocated). The wide default range keeps collisions negligible; a collision
    only lets two of OUR items share a uid (degraded isolation for that pair),
    never a privilege gain."""
    return uid_base + xxhash.xxh3_64_intdigest(item_id) % uid_range


def _acl_argv(workspace: Path, uid: int) -> list[str]:
    """`setfacl` argv granting `uid` rwx on the workspace AND as the default ACL.
    Defence-in-depth since #504: app/host-written files are now chowned to `uid`
    (real ownership, see `_own`), so the default ACL is a belt-and-suspenders
    fallback for any residual root-written path — no longer the sole mechanism
    keeping the sandbox able to touch those files."""
    spec = f"u:{uid}:rwx"
    return ["setfacl", "-R", "-m", spec, "-d", "-m", spec, str(workspace)]


def _setpriv_cgroup_argv(cmd: list[str], *, uid: int, gid: int, cgroup: Path) -> list[str]:
    """Wrap `cmd` so it (1) joins the per-item cgroup by writing the shell's own
    pid into `cgroup.procs`, then (2) `exec`s `setpriv` to drop to the item uid/
    gid. `cmd` rides through `"$@"`, so it is never re-quoted."""
    procs = shlex.quote(str(cgroup / "cgroup.procs"))
    script = f'echo $$ > {procs}; exec "$@"'
    return [
        "sh",
        "-c",
        script,
        "sh",
        "setpriv",
        f"--reuid={uid}",
        f"--regid={gid}",
        "--clear-groups",
        "--",
        *cmd,
    ]


def _has_cap_setuid(cap_eff_hex: str) -> bool:
    """True if an effective-capability hex mask (from /proc/self/status CapEff)
    includes CAP_SETUID. A malformed value reads as 'no cap' (conservative)."""
    try:
        return bool(int(cap_eff_hex, 16) & (1 << _CAP_SETUID_BIT))
    except ValueError:
        return False


def _read_cap_eff() -> str:
    """The process's effective capability mask as a hex string ("0" when the
    status file is unreadable — e.g. non-Linux — so detection fails closed)."""
    try:
        for line in Path("/proc/self/status").read_text().splitlines():
            if line.startswith("CapEff:"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return "0"


def isolation_supported(cgroup_root: str | None) -> tuple[bool, str]:
    """Whether this host can actually run isolated sandboxes: it needs the power
    to drop to a foreign uid (root, or CAP_SETUID) AND a writable cgroup v2 root.
    Returns ``(ok, reason)`` — the reason names the missing piece so the factory's
    fail-loud (explicit opt-in on an unsupported host) is actionable."""
    if os.geteuid() != 0 and not _has_cap_setuid(_read_cap_eff()):
        return False, "no CAP_SETUID (not root and the cap is not in CapEff)"
    root = Path(cgroup_root) if cgroup_root else _detect_cgroup_root()
    if root is None:
        return False, "no cgroup v2 root found (mount a delegated cgroup2 subtree)"
    if not (root.is_dir() and os.access(root, os.W_OK)):
        return False, f"cgroup root {root} is not a writable directory"
    return True, "ok"


def _detect_cgroup_root() -> Path | None:
    """The unified cgroup v2 mount, or None. A v2 hierarchy is marked by a
    `cgroup.controllers` file at the mount root."""
    candidate = Path("/sys/fs/cgroup")
    return candidate if (candidate / "cgroup.controllers").exists() else None


class _CgroupManager:
    """Creates/removes a per-item cgroup v2 directory under a delegated root.

    `root` is the delegated subtree (real `/sys/fs/cgroup/...` in production, a
    tmp dir in tests — the writes are identical plain-file writes either way).
    """

    def __init__(self, root: Path, *, memory_max: str, cpu_cores: float, pids_max: int) -> None:
        self._root = root
        self._memory_max = _parse_size(memory_max)
        self._cpu_max = _cpu_max(cpu_cores)
        self._pids_max = str(pids_max)
        # Kept as NUMBERS beside the cgroup spellings above: `effective` has to
        # answer "what does this sandbox cost", and `"50000 100000"` is a cpu.max
        # line, not a core count. Same two values, so the fallback below and the
        # one in `create` can never disagree about which one won.
        self._cpu_cores = cpu_cores
        self._memory_bytes = 0 if self._memory_max == "max" else int(self._memory_max)

    def effective(self, cpu_cores: float | None, memory_bytes: int | None) -> EnforcedLimits:
        """The ceilings `create` would really write for these arguments.

        Same per-dimension fallback, expressed once: a spec stating only memory
        is charged its own memory and THIS manager's cpu."""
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
        # #345: exist_ok=True (vs the host's exist_ok=False) so a re-create on the
        # same pod — an item whose local session was dropped while its shared dir
        # stayed live — re-attaches to its cgroup instead of raising. The limit
        # files are (re)written either way, so the caps are always current.
        #
        # The keyword limits are ONE sandbox's resolved ceilings (per-App, from
        # its `SandboxSpec`). `None` falls back to what this manager was
        # constructed with, PER DIMENSION, so a spec stating only memory keeps
        # the deploy's cpu and pids. 0 is not None: it means explicitly
        # unbounded, and `_fmt_bytes` turns it into the cgroup's own `max`.
        cg = self._root / name
        cg.mkdir(parents=True, exist_ok=True)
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


def _run_setfacl(argv: list[str]) -> None:
    subprocess.run(argv, check=True, capture_output=True)


def _run_chown(path: Path, uid: int) -> None:
    """Chown `path` to `uid`, leaving the gid unchanged (-1). Chowning to a
    foreign uid needs CAP_CHOWN (or root) — the same power `_provision` already
    uses; a host without it must fall back to the plain `LocalProcessSandbox`.

    Never follows a symlink that IS `path` (the final component): every path
    here is inside a USER's workspace, so it may be a link they made, and
    following it chowned the target — a link to a file outside the workspace
    handed that file to the item uid. A symlinked DIRECTORY earlier in the path
    is still resolved by the kernel; `_resolve` is lexical and does not refuse
    one, a separate and older gap. Same rule as the sandbox-host copy (whose
    restore also died on pnpm's dangling `fsevents` link) and `tool_cache`'s
    `lchown`."""
    os.chown(path, uid, -1, follow_symlinks=False)


# A seam for the one true system-binary boundary (`setfacl`): the default shells
# out; tests inject a spy so they need neither root nor the `acl` package.
AclRunner = Callable[[list[str]], None]
# A seam for the privileged `chown` in `_own` (#504): the default calls
# `os.chown` without following a final-component link; tests inject a spy to
# assert the (path, uid) pairs without root (the derived uid collapses to the
# caller's own uid via uid_range=1).
ChownRunner = Callable[[Path, int], None]


class IsolatedProcessSandbox(LocalProcessSandbox):
    """`LocalProcessSandbox` + per-item uid/gid + cgroup isolation (no jail).

    Inherits the shared-dir file ops and the exec pump/timeout unchanged;
    overrides only `create` (derive the uid, own + ACL the workspace, make the
    cgroup), `kill` (reap the cgroup), and the `_exec_argv` seam (wrap the command
    in a cgroup-join + `setpriv` privilege drop). The uid is a pure function of
    the item id, so nothing is pooled or freed — see the module docstring.
    """

    def __init__(
        self,
        *,
        cgroup_root: str | Path,
        uid_base: int = 1_000_000,
        uid_range: int = 2_000_000_000,
        root_dir: str | Path | None = None,
        exec_timeout: float = 60.0,
        log_timeout: float = 60.0,
        tools_dir: Path | None = None,
        memory_max: str = "512M",
        cpu_cores: float = 1.0,
        pids_max: int = 512,
        acl_runner: AclRunner | None = None,
        chown_runner: ChownRunner | None = None,
    ) -> None:
        super().__init__(
            root_dir=Path(root_dir) if root_dir is not None else None,
            exec_timeout=exec_timeout,
            log_timeout=log_timeout,
            isolate=False,  # uid + cgroup ARE the isolation; no namespaces
            tools_dir=tools_dir,
        )
        self._uid_base = uid_base
        self._uid_range = uid_range
        self._cgroup_root = Path(cgroup_root)
        self._cgroups = _CgroupManager(
            self._cgroup_root,
            memory_max=memory_max,
            cpu_cores=cpu_cores,
            pids_max=pids_max,
        )
        self._acl_runner: AclRunner = acl_runner or _run_setfacl
        self._chown_runner: ChownRunner = chown_runner or _run_chown
        # One hand-over per cache at a time (see `_hand_over_if_anothers`).
        self._handover_locks: dict[Path, threading.Lock] = {}
        # docs/plan-capacity-usage.md §6.5: whose each sandbox this process made
        # is — its usage rows are attributed to the labels its spec carried.
        self._usage_labels: dict[str, dict[str, str]] = {}

    @property
    def cgroup_root(self) -> Path:
        return self._cgroup_root

    def usage_targets(self) -> list[Target]:
        """The sandboxes this process created and has not killed, each named for
        its usage rows. The item IS the handle id under `kind: local`. Called
        from the sampler's thread while the event loop creates and kills
        sandboxes, so it walks a snapshot (`list()` copies in one step)."""
        return [
            Target(sandbox=sid, item=sid, user=labels.get("user", ""), app=labels.get("app", ""))
            for sid, labels in list(self._usage_labels.items())
        ]

    def _uid_for(self, handle_id: str) -> int:
        return _derive_uid(handle_id, uid_base=self._uid_base, uid_range=self._uid_range)

    def _own(self, handle: SandboxHandle, target: Path) -> None:
        # #504: chown the just-written path AND every ancestor up to the
        # workspace root to the item uid, so a newly-created nested path is
        # uid-owned end to end — not just the leaf (a mid-chain root-owned dir
        # still blocks git / rmdir, which check ownership, not the default ACL).
        # Chowning a component already owned by the uid is an idempotent no-op.
        # The loop only touches the workspace root and paths below it, never the
        # infra siblings (`.home`/`.tools`/`.ready`) or the shared root above.
        uid = self._uid_for(handle.id)
        workspace = self._workspace(handle)
        node = target
        while node == workspace or workspace in node.parents:
            self._chown_runner(node, uid)
            if node == workspace:
                break
            node = node.parent

    async def effective_limits(self, spec: SandboxSpec) -> EnforcedLimits:
        """What this sandbox will really be capped at — the cgroup manager's own
        answer, so the number charged is the number written to `cpu.max`."""
        return self._cgroups.effective(spec.cpu_cores, spec.memory_bytes)

    async def create(self, spec: SandboxSpec, sandbox_id: str | None = None) -> SandboxHandle:
        handle = await super().create(spec, sandbox_id)
        uid = self._uid_for(handle.id)
        ws = self._workspace(handle)
        await asyncio.to_thread(
            functools.partial(
                self._cgroups.create,
                handle.id,
                cpu_cores=spec.cpu_cores,
                memory_bytes=spec.memory_bytes,
                pids_max=spec.pids_max,
            )
        )
        await asyncio.to_thread(self._provision, ws, uid)
        self._usage_labels[handle.id] = dict(spec.labels or {})
        logger.info("isolated: created sandbox %s uid=%d (uid+cgroup isolation)", handle.id, uid)
        return handle

    def _provision(self, workspace: Path, uid: int) -> None:
        # Own the workspace to the item uid (gid left as-is via -1, so this works
        # non-root when uid == the caller) and lock it to the owner; the default
        # ACL keeps root-host-written files writable by the uid. Idempotent — a
        # re-create chowns to the same derived uid (a no-op).
        os.chown(workspace, uid, -1)
        os.chmod(workspace, 0o700)
        self._acl_runner(_acl_argv(workspace, uid))
        # #393: the per-sandbox HOME (a workspace sibling) must be writable by
        # the item uid so the carrier launcher's HOME/caches + a user's `pip
        # --user` install land there. No default ACL — only the uid writes here.
        # Idempotent — a re-create chowns to the same derived uid (a no-op).
        self._own_privately(workspace.parent / _HOME, uid)
        logger.debug(
            "isolated: provisioned %s -> uid=%d (chown 0700 + default ACL)", workspace, uid
        )

    def _own_privately(self, path: Path, uid: int) -> None:
        """Hand one infra-area dir to the item uid, 0700 — `.home` (#393) and
        the project venv (#775), both of which the dropped uid has to write and
        neither of which anyone else may read. Idempotent: chowning to the same
        derived uid is a no-op, which is what lets the exec path redo it."""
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
        self._own_privately(venv, self._uid_for(handle.id))
        return venv

    def _own_cache(self, handle: SandboxHandle, cache: Path) -> None:
        """The cache belongs to the ITEM, so it outlives any one sandbox — but
        the uid that must fill it is per sandbox (derived here, POOLED on the
        host) and cannot be assumed. Re-established every exec, the same shape
        `.home` has, for the same reason.

        0700 is what makes the key's guarantee real: a cache only the tenant
        that filled it can read is the entire argument for keeping one.

        A cache last filled under ANOTHER uid is handed over whole, not just its
        top dir — the host twin's P6 (docs/plan-host-persist-stamp.md). Here the
        uid is a function of the item, so that happens only when `uid_base` /
        `uid_range` change; then everything inside is still the old uid's and
        `uv sync` dies on `Permission denied`. Only when the CONTENTS are another
        uid's, read off the first level — the host twin learned the top is no
        signal (review round 1); the same rule here keeps the two in step.

        The hand-over itself is `_before_exec`'s, off the event loop (the host
        twin's review round 3): this runs inside the synchronous `_exec_argv`.
        A cache that is STILL another uid's here is not walked but refused, and
        the caller falls back as for any cache it cannot prepare."""
        uid = self._uid_for(handle.id)
        if self._contents_owned_by_another(cache, uid):
            raise PermissionError(f"{cache} holds another uid's files and was not handed over")
        self._own_privately(cache, uid)

    async def _before_exec(self, handle: SandboxHandle) -> None:
        """Hand the item's uv cache over to this item's uid, in a worker thread:
        the walk is one chown per entry of the whole cache. A failure is left to
        `_own_cache`, which refuses the cache and lets the exec go on without."""
        await super()._before_exec(handle)
        try:
            cache = self._root / _UV_CACHE / self._cache_key(handle)
            await asyncio.to_thread(self._hand_over_if_anothers, cache, self._uid_for(handle.id))
        except (OSError, ValueError):
            logger.warning(
                "isolated_process: cannot hand the uv cache of %r over", handle.id, exc_info=True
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
        — changes last: a walk cut short leaves that level the old uid's and
        the next exec walks again (the host twin's review round 2). An entry
        that vanished under the walk needs no owner, so it is skipped."""
        for dirpath, dirnames, filenames in os.walk(root, topdown=False):
            for name in (*dirnames, *filenames):
                with contextlib.suppress(FileNotFoundError):
                    self._chown_runner(Path(dirpath) / name, uid)

    # NOTE: no `_release_cache` override here, deliberately — see the base
    # class's hook. This backend's uid is `uid_base + xxhash(item_id) %
    # uid_range`: a pure function of the item, identical on every pod, and never
    # freed. Nothing INHERITS it when a sandbox dies, which is the whole thing
    # the release protects against — so handing the cache back would buy nothing
    # and cost the window the host's version has to guard (a second live sandbox
    # for the same item losing access mid-sync).
    #
    # ⚠️ Not "never handed to anyone else", which an earlier version of this
    # said: `% uid_range` can collide, and `_derive_uid`'s own docstring is the
    # accurate statement — a collision "only lets two of OUR items share a uid
    # (degraded isolation for that pair)". Negligible at the default 2e9 range,
    # and stable rather than sequential, so it is not the inheritance case; but
    # the sentence justifying a deletion should not be stronger than the code.
    #
    # An override shipped here anyway, justified by a docstring that said this
    # backend pools uids — which the class docstring 130 lines above flatly
    # contradicts.

    def _ensure_home(self, handle: SandboxHandle, root: Path) -> Path:
        """The base makes the dir; here it also has to be OWNED correctly.

        When `_ensure_home` has to create it at exec time — a sandbox older than
        the dir, or one an older image built — the creating process is the pod's,
        while the command that follows drops to the item uid via `setpriv`. A
        plain `mkdir` would therefore hand that uid a HOME it cannot write: the
        same "User installation could not be completed", reached from the
        permission side instead of the missing-directory side."""
        home = super()._ensure_home(handle, root)
        self._own_privately(home, self._uid_for(handle.id))
        return home

    async def kill(self, handle: SandboxHandle) -> None:
        # The cgroup path is DERIVED from the id (no per-pod identity map), so a
        # pod can reap an item it serves without having been the one that created
        # it. Best-effort (remove suppresses OSError); then the inherited kill
        # rmtree's the shared dir + raises SandboxNotFound for an unknown handle.
        with contextlib.suppress(ValueError):
            cg = self._cgroup_root / _validate_sandbox_id(handle.id)
            await asyncio.to_thread(self._cgroups.remove, cg)
            logger.debug("isolated: reaped cgroup for sandbox %s", handle.id)
        self._usage_labels.pop(handle.id, None)
        await super().kill(handle)

    def _exec_argv(
        self, handle: SandboxHandle, cmd: list[str]
    ) -> tuple[list[str], Path, dict[str, str]]:
        argv, cwd, env = super()._exec_argv(handle, cmd)
        uid = self._uid_for(handle.id)
        cgroup = self._cgroup_root / handle.id
        env["TMPDIR"] = str(cwd)  # per-item tmp inside the workspace
        wrapped = _setpriv_cgroup_argv(argv, uid=uid, gid=uid, cgroup=cgroup)
        logger.debug("isolated: exec sandbox %s as uid=%d in cgroup %s", handle.id, uid, cgroup)
        return wrapped, cwd, env
