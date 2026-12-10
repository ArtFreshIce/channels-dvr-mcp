"""The plan -> approve -> execute workflow: the project's highest-risk behavior."""

from __future__ import annotations

import asyncio
import sqlite3
import uuid
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from channels_dvr_mcp.app import App
from channels_dvr_mcp.errors import ChannelsError
from channels_dvr_mcp.fake_dvr import FakeDvr
from channels_dvr_mcp.policy import Principal

from ..conftest import make_settings
from .harness import Clock, Harness, build_harness


@pytest.fixture
async def h(fake: FakeDvr, state_dir: Path) -> AsyncIterator[Harness]:
    async for harness in build_harness(fake, state_dir):
        yield harness


def raw_db(h: Harness) -> sqlite3.Connection:
    return sqlite3.connect(h.state_dir / "state.sqlite3")


# -- registration and gates --------------------------------------------------------------


async def test_execute_tool_is_registered_only_when_writes_enabled(h: Harness, read_tools) -> None:
    names = {t.name for t in await h.tools.client.list_tools()}
    assert "channels_execute_change" in names
    assert "channels_execute_change" not in {t.name for t in await read_tools.client.list_tools()}


async def test_execute_schema_has_no_payload_or_confirm_flag(h: Harness) -> None:
    tool = next(t for t in await h.tools.client.list_tools() if t.name == "channels_execute_change")
    assert set(tool.input_schema["properties"]) == {"plan_id", "idempotency_key"}


async def test_read_only_deployment_denies_execute_even_if_called_directly(
    fake: FakeDvr, app_factory
) -> None:
    app: App = app_factory()
    principal = Principal("p", frozenset({"channels:read", "channels:write"}), "http")
    with pytest.raises(ChannelsError) as exc:
        await app.operations.execute(principal, str(uuid.uuid4()), str(uuid.uuid4()))
    assert exc.value.code.value == "WRITE_DISABLED"
    assert fake.mutation_count() == 0


async def test_trusted_stdio_skips_cli_approve(fake: FakeDvr, state_dir: Path) -> None:
    async for h in build_harness(fake, state_dir, require_cli_approval=False):
        await h.verify()
        plan = await h.prepare()
        assert plan["executable"] is True
        assert plan["approval_required"] is False
        assert "approval_command" not in plan
        result = (await h.execute(plan["plan_id"]))["data"]
        assert result["status"] == "succeeded"
        break


async def test_list_pass_matches_uses_verified_preview(h: Harness) -> None:
    err = await h.tools.err("channels_list_pass_matches", pass_id="missing")
    assert err["code"] == "UNSUPPORTED_CAPABILITY"
    await h.verify(exercise=False)
    h.fake.rules.append(
        {
            "ID": "rule-match",
            "Name": "Mystery matches",
            "EQ": {"SeriesID": "SR1001", "Tags": "New"},
            "PaddingStart": 0,
            "PaddingEnd": 0,
        }
    )
    matches = await h.tools.ok("channels_list_pass_matches", pass_id="rule-match")
    assert matches["mode"] == "server_rule_test"
    assert matches["match_count"] > 0
    assert matches["samples"]


async def test_image_only_update_requires_recreate(h: Harness) -> None:
    await h.verify()
    h.fake.rules.append(
        {
            "ID": "rule-art",
            "Name": "Art pass",
            "EQ": {"Cast": "Someone"},
            "PaddingStart": 0,
            "PaddingEnd": 0,
            "Paused": False,
            "Image": "https://images.invalid/old.jpg",
        }
    )
    passes = await h.tools.ok("channels_list_passes")
    seed = next(p for p in passes["items"] if p["id"] == "rule-art")
    before = h.fake.mutation_count()
    result = await h.tools.ok(
        "channels_prepare_change",
        change={
            "action": "update_pass",
            "pass_id": "rule-art",
            "expected_revision": seed["revision_hash"],
            "patch": {"image_url": "https://images.invalid/new.jpg"},
        },
    )
    assert result["status"] == "image_requires_recreate"
    assert result["plan_id"] is None
    assert result["executable"] is False
    assert result["recreate_suggestion"]["create_pass"]["image_url"] == (
        "https://images.invalid/new.jpg"
    )
    assert result["recreate_suggestion"]["delete_pass"]["pass_id"] == "rule-art"
    assert h.fake.mutation_count() == before
    assert next(r for r in h.fake.rules if r["ID"] == "rule-art")["Image"] == (
        "https://images.invalid/old.jpg"
    )


async def test_update_with_image_ignores_artwork_and_suggests_recreate(h: Harness) -> None:
    await h.verify()
    h.fake.rules.append(
        {
            "ID": "rule-mix",
            "Name": "Mixed",
            "EQ": {"SeriesID": "SR1003", "Tags": "New"},
            "PaddingStart": 0,
            "PaddingEnd": 0,
            "Paused": False,
            "Image": "https://images.invalid/keep.jpg",
        }
    )
    passes = await h.tools.ok("channels_list_passes")
    seed = next(p for p in passes["items"] if p["id"] == "rule-mix")
    update = await h.tools.ok(
        "channels_prepare_change",
        change={
            "action": "update_pass",
            "pass_id": "rule-mix",
            "expected_revision": seed["revision_hash"],
            "patch": {
                "paused": True,
                "image_url": "https://images.invalid/new.jpg",
            },
        },
    )
    assert update["status"] == "prepared"
    assert update["executable"] is True
    assert "IMAGE_IGNORED_USE_RECREATE" in update.get("warnings", [])
    assert update["recreate_suggestion"]["create_pass"]["image_url"].endswith("/new.jpg")
    assert update["diff"]["after"].get("Image") == "https://images.invalid/keep.jpg"
    await h.approve(update["plan_id"])
    executed = (await h.execute(update["plan_id"]))["data"]
    assert executed["status"] == "succeeded"
    rule = next(r for r in h.fake.rules if r["ID"] == "rule-mix")
    assert rule["Paused"] is True
    assert rule["Image"] == "https://images.invalid/keep.jpg"


async def test_update_delete_schedule_cancel_trash_prepare_and_execute(h: Harness) -> None:
    await h.verify()
    # Seed a pass we can update/delete.
    h.fake.rules.append(
        {
            "ID": "rule-seed",
            "Name": "Seed pass",
            "EQ": {"SeriesID": "SR1002", "Tags": "New"},
            "PaddingStart": 0,
            "PaddingEnd": 0,
            "Paused": False,
        }
    )
    passes = await h.tools.ok("channels_list_passes")
    seed = next(p for p in passes["items"] if p["id"] == "rule-seed")
    rev = seed["revision_hash"]

    mutations_before = h.fake.mutation_count()
    update = await h.tools.ok(
        "channels_prepare_change",
        change={
            "action": "update_pass",
            "pass_id": "rule-seed",
            "expected_revision": rev,
            "patch": {"paused": True, "keep_num": 2},
        },
    )
    assert update["executable"] is True
    assert h.fake.mutation_count() == mutations_before
    await h.approve(update["plan_id"])
    updated = (await h.execute(update["plan_id"]))["data"]
    assert updated["status"] == "succeeded"
    assert next(r for r in h.fake.rules if r["ID"] == "rule-seed")["Paused"] is True

    passes = await h.tools.ok("channels_list_passes")
    seed = next(p for p in passes["items"] if p["id"] == "rule-seed")
    delete = await h.tools.ok(
        "channels_prepare_change",
        change={
            "action": "delete_pass",
            "pass_id": "rule-seed",
            "expected_revision": seed["revision_hash"],
        },
    )
    await h.approve(delete["plan_id"], answer="DELETE pass rule-seed")
    deleted = (await h.execute(delete["plan_id"]))["data"]
    assert deleted["status"] == "succeeded"
    assert all(r.get("ID") != "rule-seed" for r in h.fake.rules)

    jobs = await h.tools.ok("channels_list_jobs")
    job = jobs["items"][0]
    cancel = await h.tools.ok(
        "channels_prepare_change",
        change={
            "action": "cancel_job",
            "job_id": job["id"],
            "expected_revision": job["revision_hash"],
        },
    )
    await h.approve(cancel["plan_id"], answer=f"CANCEL job {job['id']}")
    cancelled = (await h.execute(cancel["plan_id"]))["data"]
    assert cancelled["status"] == "succeeded"
    assert all(j["id"] != job["id"] for j in h.fake._jobs())

    rec = await h.tools.ok("channels_get_recording", kind="episode", id="2000")
    trash = await h.tools.ok(
        "channels_prepare_change",
        change={
            "action": "trash_recording",
            "kind": "episode",
            "recording_id": "2000",
            "expected_revision": rec["revision_hash"],
        },
    )
    await h.approve(trash["plan_id"], answer="DELETE episode 2000")
    trashed = (await h.execute(trash["plan_id"]))["data"]
    assert trashed["status"] == "succeeded"
    assert all(e["id"] != "2000" for e in h.fake.episodes)

    from datetime import UTC, datetime, timedelta

    start = datetime.now(UTC).replace(microsecond=0)
    end = start + timedelta(days=1)
    guide = await h.tools.ok(
        "channels_search_guide",
        query="Mystery",
        start=start.strftime("%Y-%m-%dT%H:%M:%SZ"),
        end=end.strftime("%Y-%m-%dT%H:%M:%SZ"),
    )
    assert guide["items"], "expected guide hits for schedule_airing"
    airing_ref = guide["items"][0]["airing_ref"]
    schedule = await h.tools.ok(
        "channels_prepare_change",
        change={"action": "schedule_airing", "airing_ref": airing_ref},
    )
    assert schedule["executable"] is True
    await h.approve(schedule["plan_id"])
    scheduled = (await h.execute(schedule["plan_id"]))["data"]
    assert scheduled["status"] == "succeeded"
    assert scheduled.get("resulting_job") or scheduled.get("evidence")


# -- prepare ---------------------------------------------------------------------------


async def test_unverified_deployment_prepares_a_non_executable_plan(h: Harness) -> None:
    plan = await h.prepare()
    assert plan["executable"] is False
    assert {"create_unverified", "server_preview_unverified", "retention_defaults_unknown"} <= set(
        plan["blockers"]
    )
    assert plan["preview"]["mode"] == "local_estimate"
    assert plan["approval_required"] is True
    assert plan["execution_available"] is False
    assert h.fake.mutation_count() == 0


async def test_non_executable_plan_cannot_be_approved_or_executed(h: Harness) -> None:
    plan = await h.prepare()
    with pytest.raises(ChannelsError) as exc:
        await h.approve(plan["plan_id"])
    assert exc.value.code.value == "UNSUPPORTED_CAPABILITY"
    result = await h.execute(plan["plan_id"])
    assert result["error"]["code"] == "UNSUPPORTED_CAPABILITY"
    assert h.creates() == 0


async def test_verified_plan_is_executable_with_server_preview(h: Harness) -> None:
    report = await h.verify()
    assert report.ok, report.lines
    plan = await h.prepare()
    assert plan["executable"] is True
    assert plan["blockers"] == []
    assert plan["preview"]["mode"] == "server_rule_test"
    assert plan["preview"]["match_count"] > 0
    assert plan["retention"]["known"] is True
    assert plan["approval_command"] == (
        f"channels-dvr-mcp --config <same-config-as-server> approve {plan['plan_id']}"
    )
    assert "state_dir" in plan["approval_hint"]
    assert plan["execution_available"] is True
    assert plan["diff"]["before"] is None


async def test_prepare_does_not_mutate_the_dvr(h: Harness) -> None:
    await h.verify()
    before = h.creates()
    rules_before = list(h.fake.rules)
    await h.prepare()
    assert h.creates() == before
    assert h.fake.rules == rules_before


async def test_existing_identical_pass_reports_already_exists(h: Harness) -> None:
    await h.verify()
    h.fake.rules.append(
        {
            "ID": "rx",
            "Name": "Same",
            "EQ": {"SeriesID": "SR1001", "Tags": "New"},
            "PaddingStart": 0,
            "PaddingEnd": 0,
        }
    )
    result = await h.prepare()
    assert result["status"] == "already_exists"
    assert result["executable"] is False
    assert result["plan_id"] is None
    assert result["existing_pass_id"] == "rx"


async def test_possible_duplicates_raise_risk(h: Harness) -> None:
    await h.verify()
    h.fake.rules.append({"ID": "ry", "Name": "Other", "EQ": {"SeriesID": "SR1001"}})
    plan = await h.prepare()
    assert plan["risk"] == "elevated"
    assert any(p["id"] == "ry" for p in plan["possible_duplicate_passes"])


async def test_prepare_validates_input(h: Harness) -> None:
    for bad in (
        {"action": "create_pass", "name": "", "series_id": "SR1"},
        {"action": "create_pass", "name": "n", "series_id": "../x"},
        {"action": "create_pass", "name": "n", "series_id": "SR1", "extra": 1},
        {"action": "create_pass", "name": "n", "series_id": "SR1", "padding_start_seconds": 99999},
        {"action": "create_pass", "name": "n"},
        {"action": "create_pass", "name": "n", "new_only": True},
        {
            "action": "create_pass",
            "name": "n",
            "series_id": "SR1",
            "match": {"eq": {"SeriesID": "SR2"}},
        },
        {
            "action": "create_pass",
            "name": "n",
            "match": {"eq": {"UnknownField": "x"}},
        },
        {"action": "nope"},
    ):
        err = await h.tools.err("channels_prepare_change", change=bad)
        assert err["code"] == "INVALID_ARGUMENT", bad


# -- approval ceremony -----------------------------------------------------------------


async def test_execute_before_approval_is_refused(h: Harness) -> None:
    await h.verify()
    plan = await h.prepare()
    result = await h.execute(plan["plan_id"])
    assert result["error"]["code"] == "APPROVAL_REQUIRED"
    assert "approve" in result["error"]["details"]["approval_command"]
    assert h.creates() == 1  # only the verification pass


async def test_wrong_confirmation_phrase_does_not_approve(h: Harness) -> None:
    await h.verify()
    plan = await h.prepare()
    with pytest.raises(ChannelsError) as exc:
        await h.approve(plan["plan_id"], answer="yes")
    assert exc.value.code.value == "FORBIDDEN"
    state = await h.tools.ok("channels_get_plan", plan_id=plan["plan_id"])
    assert state["state"] == "prepared"
    assert state["approved"] is False


async def test_approval_requires_interactive_terminal(h: Harness) -> None:
    from channels_dvr_mcp.api.capabilities import dvr_fingerprint
    from channels_dvr_mcp.services.approval import approve_plan

    await h.verify()
    plan = await h.prepare()
    with pytest.raises(ChannelsError, match="interactive terminal"):
        await approve_plan(
            h.store,
            plan["plan_id"],
            current_fingerprint=dvr_fingerprint(h.settings.dvr_url),
            interactive=False,
            input_fn=lambda _: "APPROVE",
        )


async def test_no_mcp_tool_can_approve(h: Harness) -> None:
    tools = await h.tools.client.list_tools()
    for tool in tools:
        assert "approve" not in tool.name
        assert "confirm" not in tool.input_schema.get("properties", {})


async def test_happy_path_executes_exactly_once(h: Harness) -> None:
    plan_id = await h.ready_plan()
    baseline = h.creates()
    key = str(uuid.uuid4())
    result = await h.execute(plan_id, key)
    assert "error" not in result, result
    data = result["data"]
    assert data["status"] == "succeeded"
    assert data["evidence"]["verified_by_reread"] is True
    assert data["resulting_pass"]["name"] == "Mystery pass"
    assert h.creates() == baseline + 1
    assert [r["Name"] for r in h.fake.rules][-1] == "Mystery pass"

    # Replaying the same idempotency key returns the same operation and does not re-dispatch.
    replay = await h.execute(plan_id, key)
    assert replay["data"]["operation_id"] == data["operation_id"]
    assert h.creates() == baseline + 1

    # The approval is one-time: a new key on a consumed plan is refused.
    again = await h.execute(plan_id)
    assert again["error"]["code"] == "PLAN_EXPIRED"
    assert h.creates() == baseline + 1

    got = await h.tools.ok("channels_get_operation", operation_id=data["operation_id"])
    assert got["status"] == "succeeded"
    assert "pre_pass_ids" not in got


async def test_approved_body_is_what_gets_sent(h: Harness) -> None:
    await h.verify()
    plan = await h.prepare(
        "SR1002", "Cooking", new_only=False, padding_start_seconds=60, padding_end_seconds=120
    )
    await h.approve(plan["plan_id"])
    await h.execute(plan["plan_id"])
    sent = [b for m, p, _, b in h.fake.requests if m == "POST" and p == "/dvr/rules/new"][-1]
    assert sent == {
        "Name": "Cooking",
        "EQ": {"SeriesID": "SR1002"},
        "PaddingStart": 60,
        "PaddingEnd": 120,
        "Paused": False,
    }


async def test_advanced_cast_pass_with_keep_last_three(h: Harness) -> None:
    await h.verify()
    plan = await h.tools.ok(
        "channels_prepare_change",
        change={
            "action": "create_pass",
            "name": "Tim McGraw",
            "match": {"eq": {"Cast": "Alex Example"}},
            "keep_num": 3,
            "keep_only": "last",
            "limit": 3,
        },
    )
    assert plan["executable"] is True
    assert plan["retention"]["source"] == "requested"
    assert plan["retention"]["requested_settings"] == {
        "KeepNum": 3,
        "KeepOnly": "last",
        "Limit": 3,
    }
    assert plan["preview"]["mode"] == "server_rule_test"
    await h.approve(plan["plan_id"])
    result = await h.execute(plan["plan_id"])
    assert "error" not in result, result
    data = result["data"]
    assert data["status"] == "succeeded"
    sent = [b for m, p, _, b in h.fake.requests if m == "POST" and p == "/dvr/rules/new"][-1]
    assert sent == {
        "Name": "Tim McGraw",
        "EQ": {"Cast": "Alex Example"},
        "PaddingStart": 0,
        "PaddingEnd": 0,
        "Paused": False,
        "KeepNum": 3,
        "KeepOnly": "last",
        "Limit": 3,
    }
    created = data["resulting_pass"]
    assert created["criteria"]["eq"]["Cast"] == "Alex Example"
    assert created["keep_num"] == 3
    assert created["keep_only"] == "last"
    assert created["limit"] == 3


async def test_explicit_retention_skips_unknown_defaults_blocker(h: Harness) -> None:
    plan = await h.prepare("SR1001", "With keep", keep_num=1, keep_only="last")
    assert "retention_defaults_unknown" not in plan["blockers"]
    assert plan["retention"]["known"] is True
    assert plan["retention"]["source"] == "requested"


# -- expiry, ownership, tampering --------------------------------------------------------


async def test_plans_expire_after_five_minutes(h: Harness) -> None:
    await h.verify()
    plan = await h.prepare()
    h.clock.advance(301)
    with pytest.raises(ChannelsError) as exc:
        await h.approve(plan["plan_id"])
    assert exc.value.code.value == "PLAN_EXPIRED"
    state = await h.tools.ok("channels_get_plan", plan_id=plan["plan_id"])
    assert state["state"] == "expired"


async def test_approval_does_not_extend_expiry(h: Harness) -> None:
    plan_id = await h.ready_plan()
    h.clock.advance(301)
    result = await h.execute(plan_id)
    assert result["error"]["code"] == "PLAN_EXPIRED"
    assert h.creates() == 1


async def test_other_principals_cannot_see_or_execute_a_plan(h: Harness) -> None:
    plan_id = await h.ready_plan()
    mallory = Principal("mallory", frozenset({"channels:read", "channels:write"}), "http")
    for call in (
        h.app.operations.get_plan(mallory, plan_id),
        h.app.operations.execute(mallory, plan_id, str(uuid.uuid4())),
    ):
        with pytest.raises(ChannelsError) as exc:
            await call
        assert exc.value.code.value == "NOT_FOUND"
    assert h.creates() == 1


async def test_plan_for_a_different_dvr_cannot_be_approved(h: Harness) -> None:
    from channels_dvr_mcp.services.approval import approve_plan

    await h.verify()
    plan = await h.prepare()
    with pytest.raises(ChannelsError) as exc:
        await approve_plan(
            h.store,
            plan["plan_id"],
            current_fingerprint="some-other-dvr",
            interactive=True,
            input_fn=lambda _: "APPROVE",
        )
    assert exc.value.code.value == "STALE_PLAN"


async def test_tampered_revision_invalidates_approval(h: Harness) -> None:
    plan_id = await h.ready_plan()
    with raw_db(h) as db:
        db.execute("UPDATE plans SET revision_hash='tampered' WHERE id=?", (plan_id,))
    result = await h.execute(plan_id)
    assert result["error"]["code"] in {"APPROVAL_REQUIRED", "STALE_PLAN"}
    assert h.creates() == 1


async def test_tampered_body_is_not_what_was_approved(h: Harness) -> None:
    plan_id = await h.ready_plan()
    with raw_db(h) as db:
        db.execute("UPDATE plans SET body_hash='tampered' WHERE id=?", (plan_id,))
    result = await h.execute(plan_id)
    assert result["error"]["code"] == "APPROVAL_REQUIRED"
    assert h.creates() == 1


async def test_competing_pass_after_approval_voids_it(h: Harness) -> None:
    plan_id = await h.ready_plan()
    h.fake.rules.append({"ID": "late", "Name": "Late", "EQ": {"SeriesID": "SR1001"}})
    result = await h.execute(plan_id)
    assert result["error"]["code"] == "STALE_PLAN"
    assert result["error"]["details"]["reason"] == "state_changed"
    assert h.creates() == 1
    state = await h.tools.ok("channels_get_plan", plan_id=plan_id)
    assert state["state"] == "expired"


async def test_identical_pass_created_after_approval_voids_it(h: Harness) -> None:
    plan_id = await h.ready_plan()
    h.fake.rules.append(
        {
            "ID": "dup",
            "Name": "Dup",
            "EQ": {"SeriesID": "SR1001", "Tags": "New"},
            "PaddingStart": 0,
            "PaddingEnd": 0,
        }
    )
    result = await h.execute(plan_id)
    assert result["error"]["code"] == "STALE_PLAN"
    assert result["error"]["details"]["reason"] == "duplicate_created"
    assert h.creates() == 1


async def test_new_verification_record_changes_revision_and_voids_approval(h: Harness) -> None:
    plan_id = await h.ready_plan()
    await h.verify("SR1003", exercise=False)  # a fresh record alters the plan revision
    result = await h.execute(plan_id)
    assert result["error"]["code"] == "STALE_PLAN"


# -- idempotency and concurrency -----------------------------------------------------------


async def test_same_key_for_a_different_plan_conflicts(h: Harness) -> None:
    await h.verify()
    first = await h.prepare("SR1001", "A")
    second = await h.prepare("SR1002", "B")
    await h.approve(first["plan_id"])
    await h.approve(second["plan_id"])
    key = str(uuid.uuid4())
    assert (await h.execute(first["plan_id"], key))["data"]["status"] == "succeeded"
    clash = await h.execute(second["plan_id"], key)
    assert clash["error"]["code"] == "IDEMPOTENCY_CONFLICT"
    assert h.creates() == 2  # verification + first plan only


async def test_parallel_executes_dispatch_at_most_once(h: Harness) -> None:
    plan_id = await h.ready_plan()
    results = await asyncio.gather(*(h.execute(plan_id) for _ in range(8)))
    assert h.creates() == 2  # verification + exactly one create
    successes = [r for r in results if "data" in r and r["data"]["status"] == "succeeded"]
    assert len(successes) == 1
    for r in results:
        if "error" in r:
            assert r["error"]["code"] in {
                "PLAN_EXPIRED",
                "APPROVAL_REQUIRED",
                "OUTCOME_UNKNOWN",
                "STALE_PLAN",
            }


async def test_parallel_executes_with_the_same_key_share_one_operation(h: Harness) -> None:
    plan_id = await h.ready_plan()
    key = str(uuid.uuid4())
    results = await asyncio.gather(*(h.execute(plan_id, key) for _ in range(6)))
    ids = {r["data"]["operation_id"] for r in results if "data" in r}
    assert len(ids) == 1
    assert h.creates() == 2


async def test_execute_rate_limit(fake: FakeDvr, state_dir: Path) -> None:
    async for harness in build_harness(
        fake, state_dir, limit_rates=True, execute_rate_per_minute=2
    ):
        calls = [await harness.execute(str(uuid.uuid4())) for _ in range(4)]
        codes = [c.get("error", {}).get("code") for c in calls]
        assert "RATE_LIMITED" in codes[2:]
        limited = next(c for c in calls if c.get("error", {}).get("code") == "RATE_LIMITED")
        assert limited["error"]["retryable"] is True


# -- unknown outcomes ------------------------------------------------------------------


async def test_lost_response_is_unknown_then_reconciled_without_resubmitting(h: Harness) -> None:
    plan_id = await h.ready_plan()
    h.transport.lose_create_response = True
    result = await h.execute(plan_id)
    # The DVR applied the create but we never saw the reply; the post-write re-read proves it.
    data = result["data"]
    assert data["status"] in {"succeeded", "unknown"}
    assert h.creates() == 2
    got = await h.tools.ok("channels_get_operation", operation_id=data["operation_id"])
    assert got["status"] == "succeeded"
    assert h.creates() == 2  # reconciliation never re-sends


async def test_unconfirmable_write_is_cleared_by_reread_without_a_terminal(h: Harness) -> None:
    plan_id = await h.ready_plan()
    h.fake.drop_create = True  # DVR says 200 but nothing was created
    result = await h.execute(plan_id)
    data = result["data"]
    assert data["status"] == "unknown"
    assert "OUTCOME_UNKNOWN" in data["warning"]

    # The next change re-reads, sees the pass was not created, and proceeds.
    h.fake.drop_create = False
    second = await h.prepare("SR1002", "Second")
    await h.approve(second["plan_id"])
    retried = await h.execute(second["plan_id"])
    assert retried["data"]["status"] == "succeeded"
    assert h.creates() == 3
    closed = await h.tools.ok("channels_get_operation", operation_id=data["operation_id"])
    assert closed["status"] == "failed"
    assert closed["evidence"]["applied"] is False


async def test_upstream_5xx_on_write_is_unknown_not_failed(h: Harness) -> None:
    plan_id = await h.ready_plan()
    h.fake.create_status = 503
    result = await h.execute(plan_id)
    assert result["data"]["status"] == "unknown"
    assert h.creates() == 2  # never retried


async def test_upstream_4xx_on_write_is_a_definite_failure(h: Harness) -> None:
    plan_id = await h.ready_plan()
    h.fake.create_status = 400
    result = await h.execute(plan_id)
    assert result["data"]["status"] == "failed"
    assert result["data"]["error"]["code"]
    assert h.creates() == 2


async def test_connect_failure_before_send_is_a_definite_failure(h: Harness) -> None:
    plan_id = await h.ready_plan()
    h.transport.fail_create_before_send = True
    result = await h.execute(plan_id)
    assert result["data"]["status"] == "failed"
    assert result["data"]["error"]["code"] == "UPSTREAM_UNAVAILABLE"
    assert h.creates() == 1


async def test_manual_resolution_only_applies_to_unknown(h: Harness) -> None:
    from channels_dvr_mcp.services.approval import resolve_operation

    plan_id = await h.ready_plan()
    ok = await h.execute(plan_id)
    assert not await resolve_operation(h.store, ok["data"]["operation_id"], "failed", "x")
    assert not await resolve_operation(h.store, "nonexistent", "failed", "x")
    assert not await resolve_operation(h.store, ok["data"]["operation_id"], "bogus", "x")


# -- restart recovery ------------------------------------------------------------------------


async def test_restart_expires_open_plans_and_marks_inflight_unknown(
    fake: FakeDvr, state_dir: Path
) -> None:
    async for h1 in build_harness(fake, state_dir):
        plan_id = await h1.ready_plan()
        spare = await h1.prepare("SR1002", "Spare")
        # Simulate a crash mid-write: operation recorded as executing, then process dies.
        outcome, op = await h1.store.begin_execution(
            plan_id=plan_id,
            principal=h1.principal.key,
            idempotency_key=str(uuid.uuid4()),
            request_hash="r",
            operation_id=str(uuid.uuid4()),
            action="create_pass",
            dvr_fingerprint=h1.app.registry.fingerprint,
        )
        assert outcome == "started"
        assert op is not None
        op_id = op.id

    async for h2 in build_harness(fake, state_dir):
        recovered = await h2.store.get_operation(op_id)
        assert recovered is not None
        assert recovered.state == "unknown"
        state = await h2.tools.ok("channels_get_plan", plan_id=spare["plan_id"])
        assert state["state"] == "expired"
        # The interrupted write never landed. A re-read clears it and the next change proceeds.
        await h2.verify("SR1003", exercise=False)
        fresh = await h2.prepare("SR1002", "After restart")
        await h2.approve(fresh["plan_id"])
        continued = await h2.execute(fresh["plan_id"])
        assert continued["data"]["status"] == "succeeded"
        closed = await h2.store.get_operation(op_id)
        assert closed is not None
        assert closed.state == "failed"


async def test_state_survives_restart_for_idempotency(fake: FakeDvr, state_dir: Path) -> None:
    key = str(uuid.uuid4())
    async for h1 in build_harness(fake, state_dir):
        plan_id = await h1.ready_plan()
        first = await h1.execute(plan_id, key)
    async for h2 in build_harness(fake, state_dir):
        replay = await h2.execute(plan_id, key)
        assert replay["data"]["operation_id"] == first["data"]["operation_id"]
        assert h2.creates() == 2


# -- verification harness ------------------------------------------------------------------


async def test_chat_setup_checks_without_a_disposable_pass(h: Harness) -> None:
    result = await h.tools.ok("channels_setup")
    assert result["status"] == "ready"
    assert result["changed_the_dvr"] is False
    assert "terminal" not in result["message"].lower()
    assert h.creates() == 0
    caps = await h.tools.ok("channels_capabilities")
    status = {c["key"]: c["status"] for c in caps["capabilities"]}
    assert status["preview"] == "available"
    assert status["create_pass"] == "available"
    plan = await h.prepare()
    assert "create_unverified" not in plan["blockers"]
    assert "server_preview_unverified" not in plan["blockers"]
    assert "retention_defaults_unknown" in plan["blockers"]
    again = await h.tools.ok("channels_setup")
    assert again["status"] == "already_ready"
    assert h.creates() == 0


async def test_chat_setup_explains_a_dvr_that_does_not_answer(h: Harness) -> None:
    h.fake.status_on["rules"] = 500
    result = await h.tools.ok("channels_setup")
    assert result["status"] == "failed"
    assert result["changed_the_dvr"] is False
    assert "not stuck" in result["message"]
    assert "8089" in result["message"]
    assert h.creates() == 0
    caps = await h.tools.ok("channels_capabilities")
    assert caps["verification"] == "none"
    h.fake.status_on.pop("rules")
    retried = await h.tools.ok("channels_setup")
    assert retried["status"] == "ready"


async def test_prepare_says_what_to_do_when_retention_is_unknown(h: Harness) -> None:
    await h.tools.ok("channels_setup")
    plan = await h.prepare()
    assert "retention_defaults_unknown" in plan["blockers"]
    assert any("how many episodes" in step for step in plan["what_to_do"])
    assert plan["executable"] is False


async def test_missing_plan_does_not_block_the_next_change(h: Harness) -> None:
    plan_id = await h.ready_plan()
    h.fake.drop_create = True
    result = await h.execute(plan_id)
    data = result["data"]
    assert data["status"] == "unknown"
    db = raw_db(h)
    db.execute("DELETE FROM plans WHERE id = ?", (plan_id,))
    db.commit()
    db.close()
    h.fake.drop_create = False
    second = await h.prepare("SR1002", "Second")
    await h.approve(second["plan_id"])
    retried = await h.execute(second["plan_id"])
    assert retried["data"]["status"] == "succeeded"
    closed = await h.tools.ok("channels_get_operation", operation_id=data["operation_id"])
    assert closed["status"] == "failed"
    assert closed["evidence"]["plan_missing"] is True


async def test_chat_setup_refuses_a_preview_that_mutates(h: Harness) -> None:
    h.fake.mutate_on_test = True
    result = await h.tools.ok("channels_setup")
    assert result["status"] == "failed"
    assert result["changed_the_dvr"] is True
    assert h.creates() == 0
    caps = await h.tools.ok("channels_capabilities")
    assert caps["verification"] == "none"


async def test_verification_detects_a_preview_endpoint_that_mutates(h: Harness) -> None:
    h.fake.mutate_on_test = True
    report = await h.verify(exercise=False)
    assert report.ok is False
    assert any("NOT side-effect free" in line for line in report.lines)
    caps = await h.tools.ok("channels_capabilities")
    assert caps["verification"] == "none"


async def test_verification_requires_the_exact_confirmation_phrase(h: Harness) -> None:
    from channels_dvr_mcp.api.capabilities import dvr_fingerprint
    from channels_dvr_mcp.api.client import DvrClient
    from channels_dvr_mcp.services.verify import run_verification

    client = DvrClient(h.settings, transport=h.transport, preview_enabled=lambda: True)
    await client.start()
    try:
        report = await run_verification(
            settings=h.settings,
            client=client,
            store=h.store,
            fingerprint=dvr_fingerprint(h.settings.dvr_url),
            series_id="SR1004",
            exercise_create=True,
            operator="o",
            build=None,
            confirm=lambda _: "yes",
        )
    finally:
        await client.close()
    assert report.ok is False
    assert h.creates() == 0


async def test_capabilities_report_local_verification(h: Harness) -> None:
    await h.verify()
    caps = await h.tools.ok("channels_capabilities")
    assert caps["verification"] != "none"
    status = {c["key"]: c["status"] for c in caps["capabilities"]}
    assert status["create_pass"] == "available"
    assert caps["project_verified_builds"] == []


async def test_verification_requires_a_profile() -> None:
    from channels_dvr_mcp.services.verify import run_verification

    with pytest.raises(ChannelsError):
        await run_verification(
            settings=make_settings(),
            client=None,  # type: ignore[arg-type]
            store=None,  # type: ignore[arg-type]
            fingerprint="x",
            series_id="s",
            exercise_create=False,
            operator="o",
            build=None,
        )


async def test_clock_helper_is_usable() -> None:
    c = Clock(5.0)
    c.advance(2)
    assert c() == 7.0
