"""Pass patch merge, image immutability helpers, and recreate suggestions."""

from __future__ import annotations

from channels_dvr_mcp.api.private import parse_pass
from channels_dvr_mcp.models.tools import PassMatch, PassPatch
from channels_dvr_mcp.services.write_actions import (
    IMAGE_UPDATE_MESSAGE,
    apply_pass_patch,
    patch_non_image_fields,
    recreate_suggestion,
)


def _raw_pass(**extra: object):
    wire = {
        "ID": "21",
        "Name": "Tim McGraw",
        "EQ": {"Cast": "Tim McGraw"},
        "IN": {"Summary": "concert"},
        "PaddingStart": 0,
        "PaddingEnd": 60,
        "Paused": False,
        "KeepNum": 3,
        "KeepOnly": "last",
        "Limit": 3,
        "Image": "https://example.invalid/old.jpg",
        **extra,
    }
    parsed = parse_pass(wire)
    assert parsed is not None
    return parsed, wire


def test_apply_pass_patch_ignores_image_url_and_preserves_existing() -> None:
    existing, wire = _raw_pass()
    body = apply_pass_patch(
        existing,
        wire,
        PassPatch(paused=True, image_url="https://example.invalid/new.jpg"),
    )
    assert body["Paused"] is True
    assert body["Image"] == "https://example.invalid/old.jpg"
    assert body["IN"] == {"Summary": "concert"}


def test_apply_pass_patch_merges_match_operators() -> None:
    existing, wire = _raw_pass()
    body = apply_pass_patch(
        existing,
        wire,
        PassPatch(match=PassMatch(in_={"Title": "Ken Burns"})),
    )
    assert body["EQ"] == {"Cast": "Tim McGraw"}
    assert body["IN"] == {"Title": "Ken Burns"}
    assert body["KeepNum"] == 3


def test_apply_pass_patch_clears_operator_with_empty_map() -> None:
    existing, wire = _raw_pass()
    body = apply_pass_patch(existing, wire, PassPatch(match=PassMatch(in_={})))
    assert "IN" not in body
    assert body["EQ"] == {"Cast": "Tim McGraw"}


def test_patch_non_image_fields() -> None:
    assert patch_non_image_fields(PassPatch(image_url="https://example.invalid/x.jpg")) is False
    assert patch_non_image_fields(PassPatch(paused=True)) is True
    assert (
        patch_non_image_fields(PassPatch(paused=True, image_url="https://example.invalid/x.jpg"))
        is True
    )


def test_recreate_suggestion_includes_delete_and_create() -> None:
    existing, wire = _raw_pass()
    suggestion = recreate_suggestion(
        existing=existing,
        raw=wire,
        image_url="https://example.invalid/new.jpg",
        patch=PassPatch(name="Tim McGraw Shows", keep_num=5),
    )
    assert IMAGE_UPDATE_MESSAGE in suggestion["reason"]
    assert suggestion["delete_pass"]["pass_id"] == "21"
    assert suggestion["delete_pass"]["expected_revision"] == existing.revision_hash
    create = suggestion["create_pass"]
    assert create["action"] == "create_pass"
    assert create["name"] == "Tim McGraw Shows"
    assert create["image_url"] == "https://example.invalid/new.jpg"
    assert create["keep_num"] == 5
    assert create["match"]["eq"] == {"Cast": "Tim McGraw"}
    assert create["match"]["in"] == {"Summary": "concert"}
