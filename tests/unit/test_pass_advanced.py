"""Advanced create_pass criteria, fingerprinting and retention body mapping."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from channels_dvr_mcp.api.private import (
    criteria_fingerprint,
    fingerprint_from_rule_body,
    parse_pass,
)
from channels_dvr_mcp.models.tools import CreatePassInput, PassMatch
from channels_dvr_mcp.services.operations import create_body


def test_create_pass_requires_series_or_match() -> None:
    with pytest.raises(ValidationError):
        CreatePassInput(action="create_pass", name="n")


def test_create_body_series_convenience() -> None:
    change = CreatePassInput(action="create_pass", name="Show", series_id="SR1")
    assert create_body(change) == {
        "Name": "Show",
        "EQ": {"SeriesID": "SR1", "Tags": "New"},
        "PaddingStart": 0,
        "PaddingEnd": 0,
        "Paused": False,
    }


def test_create_body_cast_and_retention() -> None:
    change = CreatePassInput(
        action="create_pass",
        name="Tim McGraw",
        match=PassMatch(eq={"Cast": "Tim McGraw"}),
        keep_num=3,
        keep_only="last",
        limit=3,
    )
    assert create_body(change) == {
        "Name": "Tim McGraw",
        "EQ": {"Cast": "Tim McGraw"},
        "PaddingStart": 0,
        "PaddingEnd": 0,
        "Paused": False,
        "KeepNum": 3,
        "KeepOnly": "last",
        "Limit": 3,
    }


def test_create_body_gt_lt_and_image() -> None:
    change = CreatePassInput(
        action="create_pass",
        name="Recent",
        match=PassMatch(gt={"OriginalDate": "2024-01-01"}, lt={"OriginalDate": "2025-01-01"}),
        image_url="https://example.invalid/poster.jpg",
    )
    body = create_body(change)
    assert body["GT"] == {"OriginalDate": "2024-01-01"}
    assert body["LT"] == {"OriginalDate": "2025-01-01"}
    assert body["Image"] == "https://example.invalid/poster.jpg"


def test_parse_pass_advanced_summary_and_retention() -> None:
    raw = parse_pass(
        {
            "ID": "10",
            "Name": "Ken Burns Documentaries",
            "EQ": {},
            "IN": {"Summary": "Ken Burns"},
            "KeepNum": 3,
            "KeepOnly": "last",
            "Limit": 3,
            "Rerecord": False,
            "Priority": 0,
            "Duplicates": False,
            "Image": "https://example.invalid/x.jpg",
            "NumJobs": 1,
            "UpdatedAt": 1,
            "GT": None,
            "LT": None,
        }
    )
    assert raw is not None
    assert raw.series_id is None
    assert raw.match["IN"]["Summary"] == "Ken Burns"
    assert raw.keep_num == 3
    assert raw.keep_only == "last"
    assert raw.has_unsupported_fields is False
    assert raw.fingerprint == fingerprint_from_rule_body(
        {"EQ": {}, "IN": {"Summary": "Ken Burns"}}
    )


def test_series_fingerprint_stable_for_ops_shape() -> None:
    fp_legacy_shape = criteria_fingerprint("SR1", ["New"])
    fp_body = fingerprint_from_rule_body({"EQ": {"SeriesID": "SR1", "Tags": "New"}})
    assert fp_legacy_shape == fp_body
