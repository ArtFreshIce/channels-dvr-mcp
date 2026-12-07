"""Observed defaults must never leak paths/URLs into MCP plan retention."""

from __future__ import annotations

from channels_dvr_mcp.api.private import sanitize_observed_defaults


def test_sanitize_keeps_retention_scalars_only() -> None:
    raw = {
        "KeepNumber": 5,
        "RerecordDeleted": True,
        "Path": "/Volumes/Recordings/Show/file.mpg",
        "ArtworkURL": "http://192.168.1.50:8089/img.jpg",
        "RandomNote": "hello",
        "KeepPath": "/should/drop",
        "KeepLabel": "ok-label",
    }
    assert sanitize_observed_defaults(raw) == {
        "KeepNumber": 5,
        "RerecordDeleted": True,
        "KeepLabel": "ok-label",
    }
