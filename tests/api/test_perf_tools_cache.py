"""docs/plan-api-cpu.md P1: the built-in tools' descriptions are built once,
behind `WORKSPACE_PERF_TOOLS_CACHE=1` — and the answer is the same either way.

Measured: 31% of the API's CPU under 40 concurrent users was
`GET .../tools` rebuilding every built-in tool's pydantic schema only to read
its description, on every item page opened."""

from __future__ import annotations

from typing import Any

import pytest

import workspace_app.agent.tools as tools_mod

from .conftest import register_rca_item
from .test_tools_routes import _carrier_pkg, _picker_with_packages, _rca_tools_pkg

FLAG = "WORKSPACE_PERF_TOOLS_CACHE"


def _counting_function_tool(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    calls = [0]
    real = tools_mod.function_tool

    def counting(*a: Any, **kw: Any) -> Any:
        calls[0] += 1
        return real(*a, **kw)

    monkeypatch.setattr(tools_mod, "function_tool", counting)
    return calls


def _fresh() -> dict[str, str]:
    """The oracle: every built-in tool's description, built from scratch."""
    return {
        name: (
            tools_mod.function_tool(
                impl, name_override=name, strict_mode=name not in tools_mod._NONSTRICT_TOOLS
            ).description
            or ""
        )
        for name, impl in tools_mod._IMPLS.items()
    }


def test_with_the_flag_opening_a_page_again_builds_no_schema(monkeypatch):
    monkeypatch.setenv(FLAG, "1")
    spec, client, _ = _picker_with_packages(_rca_tools_pkg(), _carrier_pkg())
    item = register_rca_item(spec)
    assert client.get(f"/a/rca/items/{item}/tools").status_code == 200
    calls = _counting_function_tool(monkeypatch)

    assert client.get(f"/a/rca/items/{item}/tools").status_code == 200

    assert calls[0] == 0


def test_without_the_flag_every_page_open_builds_them_as_before(monkeypatch):
    monkeypatch.delenv(FLAG, raising=False)
    spec, client, _ = _picker_with_packages(_rca_tools_pkg(), _carrier_pkg())
    item = register_rca_item(spec)
    assert client.get(f"/a/rca/items/{item}/tools").status_code == 200
    calls = _counting_function_tool(monkeypatch)

    assert client.get(f"/a/rca/items/{item}/tools").status_code == 200

    assert calls[0] == len(tools_mod._IMPLS)


def test_the_page_shows_the_same_tools_with_the_flag_on_or_off(monkeypatch):
    spec, client, _ = _picker_with_packages(_rca_tools_pkg(), _carrier_pkg())
    item = register_rca_item(spec)
    monkeypatch.delenv(FLAG, raising=False)
    off = client.get(f"/a/rca/items/{item}/tools").json()
    monkeypatch.setenv(FLAG, "1")
    client.get(f"/a/rca/items/{item}/tools")  # fills the cache
    on = client.get(f"/a/rca/items/{item}/tools").json()
    assert on == off


def test_the_remembered_descriptions_are_a_fresh_build_and_cannot_be_changed_by_a_caller(
    monkeypatch,
):
    monkeypatch.setenv(FLAG, "1")
    first = tools_mod.builtin_tool_descriptions()
    assert first == _fresh()
    first["exec"] = "changed by a caller"
    assert tools_mod.builtin_tool_descriptions() == _fresh()
