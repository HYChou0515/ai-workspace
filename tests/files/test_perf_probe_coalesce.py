"""docs/plan-api-cpu.md P2: operations on one item that ask "is its sandbox
alive?" at the same moment share the one question in flight, behind
`WORKSPACE_PERF_PROBE_COALESCE=1`.

What must NOT change (files/facade.py `_warm`): the answer is not remembered —
the next operation after the question returns asks again — and a sandbox found
gone still sends every operation down its own rebuild path."""

from __future__ import annotations

import asyncio

import pytest

from workspace_app.files import WorkspaceFiles
from workspace_app.filestore.memory import MemoryFileStore
from workspace_app.sandbox.mock import MockSandbox
from workspace_app.sandbox.protocol import SandboxHandle, SandboxNotFound, SandboxSpec

WS = "inv-1"
FLAG = "WORKSPACE_PERF_PROBE_COALESCE"


class _HeldProbe(MockSandbox):
    """Counts the liveness probes (`exists(handle, "/")`) and holds each until
    the test releases it, so several operations can be waiting at once."""

    def __init__(self) -> None:
        super().__init__()
        self.probes = 0
        self.release = asyncio.Event()
        self.gone = False

    async def exists(self, handle: SandboxHandle, path: str) -> bool:
        if path == "/":
            self.probes += 1
            await self.release.wait()
            if self.gone:
                raise SandboxNotFound(handle.id)
        return await super().exists(handle, path)


async def _setup(*, rebuild=None):
    sb = _HeldProbe()
    handle = await sb.create(SandboxSpec())
    sb.release.set()
    files = WorkspaceFiles(
        MemoryFileStore(), sandbox=sb, handle_for=_const(handle), rebuild=rebuild
    )
    await files.write(WS, "/a.txt", b"hello")
    sb.probes = 0
    sb.release.clear()
    return sb, files, handle


def _const(handle: SandboxHandle):
    async def resolve(_ws: str) -> SandboxHandle:
        return handle

    return resolve


async def _five_reads_at_once(sb: _HeldProbe, files: WorkspaceFiles) -> list[bytes]:
    reads = [asyncio.create_task(files.read(WS, "/a.txt")) for _ in range(5)]
    await asyncio.sleep(0.01)  # all five are waiting on a probe now
    sb.release.set()
    return await asyncio.gather(*reads)


async def test_with_the_flag_five_operations_at_once_ask_once(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    sb, files, _ = await _setup()
    assert await _five_reads_at_once(sb, files) == [b"hello"] * 5
    assert sb.probes == 1


async def test_the_answer_is_not_remembered_the_next_operation_asks_again(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    sb, files, _ = await _setup()
    await _five_reads_at_once(sb, files)
    assert await files.read(WS, "/a.txt") == b"hello"
    assert sb.probes == 2


async def test_without_the_flag_each_operation_asks_as_before(monkeypatch):
    monkeypatch.delenv(FLAG, raising=False)
    sb, files, _ = await _setup()
    assert await _five_reads_at_once(sb, files) == [b"hello"] * 5
    assert sb.probes == 5


@pytest.mark.parametrize("flag", ["1", "0"])
async def test_a_sandbox_found_gone_sends_every_operation_to_its_rebuild(monkeypatch, flag):
    """The probe is the recovery trigger: sharing it must not take the rebuild
    away from any operation that was waiting on it."""
    monkeypatch.setenv(FLAG, flag)
    rebuilt: list[str] = []
    fresh: dict[str, SandboxHandle] = {}

    async def rebuild(ws: str) -> SandboxHandle:
        rebuilt.append(ws)
        return fresh["h"]

    sb, files, _ = await _setup(rebuild=rebuild)
    fresh["h"] = await MockSandbox.create(sb, SandboxSpec())
    await MockSandbox.upload(sb, fresh["h"], b"rebuilt", "/a.txt")
    sb.gone = True

    assert await _five_reads_at_once(sb, files) == [b"rebuilt"] * 5
    assert rebuilt == [WS] * 5


async def test_one_caller_giving_up_does_not_cancel_the_question_for_the_others(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    sb, files, _ = await _setup()
    first = asyncio.create_task(files.read(WS, "/a.txt"))
    second = asyncio.create_task(files.read(WS, "/a.txt"))
    await asyncio.sleep(0.01)
    first.cancel()
    sb.release.set()
    assert await second == b"hello"
    with pytest.raises(asyncio.CancelledError):
        await first
    assert sb.probes == 1


class _BusyThenFine(MockSandbox):
    """The first liveness probe is held, then answers SandboxBusy (the host's
    retry ladder ran out); every later probe answers at once — the host
    recovered. Counts probes and remembers whether one was cancelled."""

    def __init__(self) -> None:
        super().__init__()
        self.probes = 0
        self.release = asyncio.Event()
        self.busy_first = True
        self.cancelled = 0

    async def exists(self, handle: SandboxHandle, path: str) -> bool:
        if path == "/":
            self.probes += 1
            if self.probes == 1:
                try:
                    await self.release.wait()
                except asyncio.CancelledError:
                    self.cancelled += 1
                    raise
                if self.busy_first:
                    from workspace_app.sandbox.protocol import SandboxBusy

                    raise SandboxBusy(handle.id)
        return await super().exists(handle, path)


async def _busy_setup():
    sb = _BusyThenFine()
    handle = await sb.create(SandboxSpec())
    files = WorkspaceFiles(MemoryFileStore(), sandbox=sb, handle_for=_const(handle))
    await MockSandbox.upload(sb, handle, b"hello", "/a.txt")
    return sb, files


async def test_a_joiner_handed_a_busy_answer_asks_for_itself_as_before(monkeypatch):
    """Review: what is shared is the host client's whole retry ladder. An
    operation that joined as it was running out would get its SandboxBusy —
    where, asking for itself, it would have reached a host that had recovered."""
    from workspace_app.sandbox.protocol import SandboxBusy

    monkeypatch.setenv(FLAG, "1")
    sb, files = await _busy_setup()
    first = asyncio.create_task(files.read(WS, "/a.txt"))
    await asyncio.sleep(0.01)
    second = asyncio.create_task(files.read(WS, "/a.txt"))
    await asyncio.sleep(0.01)
    sb.release.set()
    with pytest.raises(SandboxBusy):
        await first  # its own ladder ran out: loud, as before
    assert await second == b"hello"


async def test_when_every_caller_gives_up_the_question_is_withdrawn(monkeypatch):
    """Review: without this, a probe nobody waits for kept retrying a busy host
    — the cancellation master's per-operation probe always had."""
    monkeypatch.setenv(FLAG, "1")
    sb, files = await _busy_setup()
    callers = [asyncio.create_task(files.read(WS, "/a.txt")) for _ in range(2)]
    await asyncio.sleep(0.01)
    for c in callers:
        c.cancel()
    await asyncio.gather(*callers, return_exceptions=True)
    await asyncio.sleep(0.01)
    assert sb.cancelled == 1
    # A caller that comes after starts a fresh question, not a cancelled one.
    sb.busy_first = False
    assert await files.read(WS, "/a.txt") == b"hello"
    assert sb.probes == 2


async def test_a_caller_right_after_the_last_gave_up_gets_an_answer_not_a_cancellation(
    monkeypatch,
):
    """The withdrawn question is still cancelling for a moment; a caller in that
    moment must start its own, not join one that is about to raise
    CancelledError at someone who never cancelled anything."""
    monkeypatch.setenv(FLAG, "1")
    sb, files = await _busy_setup()
    gone = asyncio.create_task(files.read(WS, "/a.txt"))
    await asyncio.sleep(0.01)
    gone.cancel()
    with pytest.raises(asyncio.CancelledError):
        await gone
    sb.busy_first = False
    assert await files.read(WS, "/a.txt") == b"hello"  # no sleep in between


async def test_a_withdrawn_question_finishing_late_does_not_remove_the_new_one(monkeypatch):
    """The cancelled question's clean-up runs after a new one took its place; it
    must remove only itself, or the next caller would start a third."""
    monkeypatch.setenv(FLAG, "1")
    sb, files, _ = await _setup()
    gone = asyncio.create_task(files.read(WS, "/a.txt"))
    await asyncio.sleep(0.01)
    gone.cancel()
    await asyncio.sleep(0)  # `gone` gives up: the question is withdrawn and cancelled
    # Created now, it registers its own question BEFORE the cancelled one has
    # finished and run its clean-up.
    second = asyncio.create_task(files.read(WS, "/a.txt"))
    await asyncio.sleep(0.01)  # the old one's clean-up has run by now
    assert gone.cancelled()
    third = asyncio.create_task(files.read(WS, "/a.txt"))
    await asyncio.sleep(0.01)
    sb.release.set()
    assert await asyncio.gather(second, third) == [b"hello", b"hello"]
    assert sb.probes == 2
