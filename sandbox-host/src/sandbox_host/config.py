"""Standalone host config — read from `SANDBOX_HOST_*` environment variables.

The host is a separate service: it does NOT read the workspace app's config
loader/schema. Env-var driven (12-factor) so the k8s Deployment sets it inline,
and `load_settings` takes an explicit env mapping so it's covered without
touching the process environment.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True)
class SandboxHostSettings:
    """Wraps an `IsolatedProcessSandbox`: each handle runs as a pooled numeric
    uid, and its third-party tools as a second one (`uid_min` itself is the tool
    group, so the pool is `uid_min+1..uid_max`; docs/plan-tool-identity-secrets.md)
    under a cgroup capped by `memory_max` (e.g. "512M")
    / `cpu_cores` / `pids_max`. `cgroup_root` is the delegated cgroup v2 subtree
    (None = auto-detect this pod's own). `tools_dir` is the prebuilt-tools dir
    bind-mounted read-only into each sandbox at `/.tools` (None = no tools).
    `idle_ttl` reaps sandboxes orphaned by an app-pod crash (0 = off)."""

    bind: str = "0.0.0.0:8000"
    uid_min: int = 100000
    uid_max: int = 199999
    memory_max: str = "512M"
    cpu_cores: float = 1.0
    pids_max: int = 512
    cgroup_root: str | None = None
    root: str | None = None
    exec_timeout: float = 60.0
    log_timeout: float = 60.0
    tools_dir: str | None = None
    tool_secret_key_file: str | None = None
    """docs/plan-tool-identity-secrets.md P4: a FILE holding this deployment's
    X25519 private key (base64 of the raw 32 bytes) — a mounted k8s secret.
    A path, never the key itself: every sandbox command inherits this
    service's environment. None ⇒ a tool with sealed credentials is refused."""
    # None = no ceiling, so nothing unreferenced is evicted. Unset means no
    # limit here as it does everywhere else in this repo; set a number to make
    # the reaper reclaim disk, oldest-unreferenced first.
    tool_cache_max_bytes: int | None = None
    """#674: how much disk third-party bundles may hold. None ⇒ no ceiling,
    and then nothing unreferenced is kept at all — with no bound, the cache
    cannot also serve as the shelf a rollback comes off."""
    # #775: how much disk the per-item uv download caches may hold — and,
    # separately, the per-item pnpm stores (plan-host-persist-stamp P7): each
    # root gets this ceiling on its own, so both together hold up to twice it. None ⇒ no
    # ceiling, and then nothing is evicted — the same thing "unset" means for
    # every other limit here. These live on the pod's own disk, which has no
    # declared ephemeral-storage limit, so leaving this unset trades a slow cold
    # start for a pod the kubelet may evict.
    uv_cache_max_bytes: int | None = None
    idle_ttl: float = 1800.0
    # #492: the durable NFS archive root. When set, a sandbox restores its
    # working dir from `{nfs_root}/{item}` on cold create and the host persists
    # it back via rsync (host-local, so no app↔host network in the bulk path).
    # None = no archive (the transitional / local-dev default).
    nfs_root: str | None = None
    # docs/plan-archive-pack.md: on reap, also leave `<item>.pack.<gen>-<bytes>.tar`
    # beside the tree so the reopen reads ONE file instead of walking every path.
    # Costs up to ~2× archive space for idle items. Off ⇒ never pack, never read
    # a pack: restore is exactly the tree walk.
    archive_pack: bool = True
    # How long a packing kill waits for requests already running on the sandbox
    # (a checkpoint's rsync, an exec) before giving up on the pack. A checkpoint
    # of an item the pack is for walks every path on NFS — about a minute for
    # ~89k paths — and several pods may be walking it at once.
    pack_drain_s: float = 300.0
    # docs/plan-capacity-usage.md §6.5: how often each live sandbox's cgroup is
    # read (0 = off), and the window its `sandbox` rows sum over — one JSON line
    # per sandbox per window on stdout, for the deploy's collector. The window
    # divides 3600 so windows tile the hour, as the app's own do.
    usage_sample_s: float = 60.0
    usage_window_s: int = 300


def load_settings(env: Mapping[str, str]) -> SandboxHostSettings:
    """Build settings from a `SANDBOX_HOST_*` env mapping; unset keys keep the
    dataclass default."""

    def s(name: str, default: str) -> str:
        return env.get(name, default)

    def i(name: str, default: int) -> int:
        v = env.get(name)
        return int(v) if v is not None else default

    def f(name: str, default: float) -> float:
        v = env.get(name)
        return float(v) if v is not None else default

    def opt(name: str) -> str | None:
        return env.get(name)

    def b(name: str, default: bool) -> bool:
        # A string is not a bool — `bool("false")` is True. Read the spellings
        # people write; refuse anything else with the key named, instead of
        # letting a typo silently mean the default.
        raw = env.get(name)
        if raw is None:
            return default
        word = raw.strip().lower()
        if word in ("1", "true", "yes", "on"):
            return True
        if word in ("0", "false", "no", "off"):
            return False
        raise ValueError(f"{name}={raw!r}: expected one of 1/0, true/false, yes/no, on/off")

    return SandboxHostSettings(
        bind=s("SANDBOX_HOST_BIND", "0.0.0.0:8000"),
        uid_min=i("SANDBOX_HOST_UID_MIN", 100000),
        uid_max=i("SANDBOX_HOST_UID_MAX", 199999),
        memory_max=s("SANDBOX_HOST_MEMORY_MAX", "512M"),
        cpu_cores=f("SANDBOX_HOST_CPU_CORES", 1.0),
        pids_max=i("SANDBOX_HOST_PIDS_MAX", 512),
        cgroup_root=opt("SANDBOX_HOST_CGROUP_ROOT"),
        root=opt("SANDBOX_HOST_ROOT"),
        exec_timeout=f("SANDBOX_HOST_EXEC_TIMEOUT", 60.0),
        log_timeout=f("SANDBOX_HOST_LOG_TIMEOUT", 60.0),
        tools_dir=opt("SANDBOX_HOST_TOOLS_DIR"),
        tool_secret_key_file=opt("SANDBOX_HOST_TOOL_SECRET_KEY_FILE"),
        tool_cache_max_bytes=(
            int(raw) if (raw := opt("SANDBOX_HOST_TOOL_CACHE_MAX_BYTES")) else None
        ),
        uv_cache_max_bytes=(int(raw) if (raw := opt("SANDBOX_HOST_UV_CACHE_MAX_BYTES")) else None),
        idle_ttl=f("SANDBOX_HOST_IDLE_TTL", 1800.0),
        nfs_root=opt("SANDBOX_HOST_NFS_ROOT"),
        archive_pack=b("SANDBOX_HOST_ARCHIVE_PACK", True),
        pack_drain_s=f("SANDBOX_HOST_PACK_DRAIN_S", 300.0),
        usage_sample_s=f("SANDBOX_HOST_USAGE_SAMPLE_S", 60.0),
        usage_window_s=_window(i("SANDBOX_HOST_USAGE_WINDOW_S", 300)),
    )


def _window(seconds: int) -> int:
    """A usage window must tile the hour, or it straddles the app's slots."""
    if seconds < 1 or 3600 % seconds:
        raise ValueError(
            f"SANDBOX_HOST_USAGE_WINDOW_S={seconds}: must divide 3600 (e.g. 60 or 300) — and"
            " fit the app's capacity.step_s and its 90-day slot (docs/capacity.md §2)"
        )
    return seconds
