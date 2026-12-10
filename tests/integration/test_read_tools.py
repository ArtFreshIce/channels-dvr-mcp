"""Read tools through the real MCP protocol (in-memory FastMCP client) against the fake DVR."""

from __future__ import annotations

import json
from collections.abc import AsyncIterator, Callable

import pytest
from fastmcp import Client

from channels_dvr_mcp.app import App
from channels_dvr_mcp.server import create_server

from ..conftest import PROFILE, Tools

START = "2027-01-15T08:00:00Z"
END = "2027-01-15T12:00:00Z"


@pytest.fixture
async def tools(app_factory: Callable[..., App]) -> AsyncIterator[Tools]:
    app = app_factory(private_api_profile=PROFILE)
    async with Client(create_server(app, manage_lifecycle=True)) as client:
        yield Tools(client)


async def test_tool_list_is_read_only_by_default(read_tools: Tools) -> None:
    names = {t.name for t in await read_tools.client.list_tools()}
    assert names == {
        "channels_capabilities",
        "channels_setup",
        "channels_health",
        "channels_list_shows",
        "channels_list_recordings",
        "channels_get_recording",
        "channels_list_jobs",
        "channels_list_passes",
        "channels_list_pass_matches",
        "channels_search_guide",
        "channels_check_duplicates",
        "channels_get_operation",
        "channels_get_plan",
        "channels_prepare_change",
    }
    assert "channels_execute_change" not in names


async def test_every_tool_has_annotations_and_output_schema(read_tools: Tools) -> None:
    for tool in await read_tools.client.list_tools():
        assert tool.annotations is not None, tool.name
        assert tool.output_schema, tool.name
        assert tool.description
        assert len(tool.description) > 40
        if tool.name not in {"channels_prepare_change", "channels_setup"}:
            assert tool.annotations.read_only_hint is True, tool.name
        if tool.name == "channels_setup":
            assert tool.annotations.read_only_hint is False
            assert tool.annotations.destructive_hint is False


async def test_list_shows_paging_and_filter(read_tools: Tools) -> None:
    first = await read_tools.ok("channels_list_shows", limit=2)
    assert len(first["items"]) == 2
    assert first["next_cursor"]
    second = await read_tools.ok("channels_list_shows", limit=2, cursor=first["next_cursor"])
    assert len(second["items"]) == 1
    assert second["next_cursor"] is None
    names = [i["name"] for i in first["items"] + second["items"]]
    assert len(set(names)) == 3

    filtered = await read_tools.ok("channels_list_shows", query="COOKING")
    assert [i["name"] for i in filtered["items"]] == ["Sample Cooking Show"]


async def test_cursor_rejected_for_different_filters(read_tools: Tools) -> None:
    first = await read_tools.ok("channels_list_shows", limit=1)
    err = await read_tools.err(
        "channels_list_shows", limit=1, query="x", cursor=first["next_cursor"]
    )
    assert err["code"] == "INVALID_ARGUMENT"


async def test_list_recordings_and_get_recording(read_tools: Tools) -> None:
    page = await read_tools.ok("channels_list_recordings", limit=100)
    kinds = {i["kind"] for i in page["items"]}
    assert kinds == {"episode", "movie"}
    movie = next(i for i in page["items"] if i["kind"] == "movie")
    detail = await read_tools.ok("channels_get_recording", kind="movie", id=movie["id"])
    assert detail["title"] == "Example Movie (2001)"
    assert detail["kind"] == "movie"

    only_unwatched = await read_tools.ok(
        "channels_list_recordings", kind="episode", watched=False, limit=100
    )
    assert only_unwatched["items"]
    assert all(i["watched"] is False for i in only_unwatched["items"])

    by_show = await read_tools.ok("channels_list_recordings", show_id="1002", limit=100)
    assert {i["show_id"] for i in by_show["items"]} == {"1002"}


async def test_get_recording_not_found_and_bad_ids(read_tools: Tools) -> None:
    assert (await read_tools.err("channels_get_recording", kind="episode", id="999999"))[
        "code"
    ] == "NOT_FOUND"
    for bad in ("../../etc/passwd", "1/2", "..", "a\\b", "", "x" * 200, "1\n2"):
        err = await read_tools.err("channels_get_recording", kind="episode", id=bad)
        assert err["code"] == "INVALID_ARGUMENT", bad


async def test_path_parameters_cannot_smuggle_query_or_traversal(
    read_tools: Tools,
    fake,
) -> None:
    for odd in ("1?x=1", "1#frag", "%2e%2e", "1%2F2"):
        err = await read_tools.err("channels_get_recording", kind="episode", id=odd)
        assert err["code"] == "NOT_FOUND", odd
    assert fake.requests, "requests should have reached the DVR"
    assert all(not query for _, _, query, _ in fake.requests)
    assert all(path.startswith(("/api/v1/", "/status")) for _, path, _, _ in fake.requests)


async def test_list_jobs_window_failed_and_timezone(read_tools: Tools) -> None:
    everything = await read_tools.ok("channels_list_jobs", limit=100)
    assert len(everything["items"]) == 3
    failed = await read_tools.ok("channels_list_jobs", failed=True, limit=100)
    assert [j["failed"] for j in failed["items"]] == [True]

    window = await read_tools.ok(
        "channels_list_jobs",
        start="2027-01-15T00:00:00Z",
        end="2027-01-16T00:00:00Z",
        timezone="America/New_York",
        limit=100,
    )
    assert 1 <= len(window["items"]) < 3
    assert window["items"][0]["start_local"] is not None
    assert window["items"][0]["start_at"].endswith("Z")


async def test_list_jobs_argument_validation(read_tools: Tools) -> None:
    for kwargs in (
        {"start": "2027-01-15T00:00:00"},  # naive
        {"start": "2027-01-16T00:00:00Z", "end": "2027-01-15T00:00:00Z"},
        {"start": "2027-01-01T00:00:00Z", "end": "2027-03-01T00:00:00Z"},  # > 31 days
        {"timezone": "Not/AZone"},
    ):
        err = await read_tools.err("channels_list_jobs", **kwargs)
        assert err["code"] == "INVALID_ARGUMENT", kwargs


async def test_passes_require_a_configured_profile(read_tools: Tools) -> None:
    err = await read_tools.err("channels_list_passes")
    assert err["code"] == "UNSUPPORTED_CAPABILITY"
    err = await read_tools.err("channels_search_guide", query="x", start=START, end=END)
    assert err["code"] == "UNSUPPORTED_CAPABILITY"


async def test_list_passes(tools: Tools, fake) -> None:
    fake.rules.append(
        {
            "ID": "r1",
            "Name": "Mystery",
            "EQ": {"SeriesID": "SR1001"},
            "KeepNum": 3,
            "KeepOnly": "last",
            "Limit": 3,
            "Rerecord": False,
        }
    )
    fake.rules.append(
        {
            "ID": "r2",
            "Name": "Ken Burns Documentaries",
            "EQ": {},
            "IN": {"Summary": "Ken Burns"},
            "KeepNum": 3,
            "KeepOnly": "last",
            "Limit": 3,
        }
    )
    page = await tools.ok("channels_list_passes")
    by_id = {item["id"]: item for item in page["items"]}
    assert by_id["r1"]["criteria"]["series_id"] == "SR1001"
    assert by_id["r1"]["keep_num"] == 3
    assert by_id["r1"]["has_unsupported_fields"] is False
    assert by_id["r2"]["criteria"]["in"]["Summary"] == "Ken Burns"
    assert by_id["r2"]["criteria"]["series_id"] is None
    assert by_id["r2"]["has_unsupported_fields"] is False


async def test_search_guide(tools: Tools) -> None:
    page = await tools.ok(
        "channels_search_guide", query="mystery", start=START, end=END, timezone="UTC", limit=100
    )
    assert page["items"]
    assert all("mystery" in i["title"].lower() for i in page["items"])
    meta = (await tools.call("channels_search_guide", query="mystery", start=START, end=END))[
        "meta"
    ]
    assert meta["complete"] is True
    assert meta["coverage_start"]
    assert meta["coverage_end"]


async def test_search_guide_window_limits(tools: Tools) -> None:
    err = await tools.err(
        "channels_search_guide",
        query="x",
        start="2027-01-15T00:00:00Z",
        end="2027-01-25T00:00:00Z",
    )
    assert err["code"] == "INVALID_ARGUMENT"


async def test_guide_partial_coverage_is_reported(tools: Tools, fake) -> None:
    fake.guide_chunk_failures = {(1_800_000_000 + 8 * 3600) // (8 * 3600) % 1000}
    result = await tools.call(
        "channels_search_guide",
        query="show",
        start="2027-01-15T08:00:00Z",
        end="2027-01-16T08:00:00Z",
        limit=100,
    )
    assert "error" not in result
    assert result["meta"]["complete"] is False
    assert any(w.startswith("GUIDE_CHUNKS_FAILED") for w in result["meta"]["warnings"])


async def test_check_duplicates_flags_history_and_unknowns(tools: Tools) -> None:
    report = await tools.ok("channels_check_duplicates", program_id="EP10010001")
    assert report["verdict"] != "none_found"
    assert report["evidence"]
    clean = await tools.ok("channels_check_duplicates", program_id="NOPE123")
    assert clean["verdict"] in {"none_found", "possible"}
    assert "sources_checked" in clean


async def test_check_duplicates_validation(tools: Tools) -> None:
    assert (await tools.err("channels_check_duplicates"))["code"] == "INVALID_ARGUMENT"
    err = await tools.err("channels_check_duplicates", title="x", original_air_date="2027-13-45")
    assert err["code"] == "INVALID_ARGUMENT"


async def test_capabilities_and_health(read_tools: Tools) -> None:
    caps = await read_tools.ok("channels_capabilities")
    assert caps["write_policy"]["writes_enabled"] is False
    assert caps["verification"] == "none"
    keys = {c["key"]: c["status"] for c in caps["capabilities"]}
    assert keys["library_reads"] == "available"
    assert keys["passes_read"] == "unsupported"

    health = await read_tools.ok("channels_health")
    assert health["dvr_reachable"] is True
    assert health["dvr_message"] == "Channels answered."
    assert health["mcp"] == "ok"


async def test_health_when_dvr_down(read_tools: Tools, fake) -> None:
    fake.status_on["jobs"] = 500
    payload = await read_tools.call("channels_health")
    assert payload["data"]["dvr_reachable"] is False
    assert "Nothing is stuck" in payload["data"]["dvr_message"]
    assert payload["meta"]["complete"] is False


async def test_envelope_shape_and_text_mirror(read_tools: Tools) -> None:
    result = await read_tools.client.call_tool("channels_list_shows", {})
    payload = result.structured_content
    assert payload is not None
    assert set(payload) >= {"schema_version", "request_id", "data", "meta"}
    assert payload["schema_version"] == "1.0"
    assert result.content
    assert result.content[0].text
    assert json.loads(json.dumps(payload)) == payload


async def test_unknown_arguments_are_rejected(read_tools: Tools) -> None:
    result = await read_tools.client.call_tool(
        "channels_list_shows", {"bogus": 1}, raise_on_error=False
    )
    assert result.is_error


async def test_prepare_change_without_state_is_a_clear_error(read_tools: Tools) -> None:
    err = await read_tools.err(
        "channels_prepare_change",
        change={"action": "create_pass", "name": "x", "series_id": "SR1001"},
    )
    assert err["code"] == "UNSUPPORTED_CAPABILITY"
