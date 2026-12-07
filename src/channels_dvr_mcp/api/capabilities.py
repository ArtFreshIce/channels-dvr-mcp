"""Capability registry and verification gating (DESIGN.md sections 5.3 and 11.1).

A capability is *executable* only if the profile is selected, its adapter is implemented, and
a local verification record for this DVR fingerprint, profile and adapter version covers it.
There is no flag that skips the check. Deleting the record disables the capability.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from importlib import resources
from typing import Any

from .. import __version__
from ..config import Action, Settings
from ..netpolicy import parse_dvr_url
from ..state.database import StateStore, VerificationRow

ADAPTER_VERSION = __version__

IMPLEMENTED_ACTIONS = frozenset({Action.CREATE_PASS})

_DISCOVERY_REASONS = {
    Action.UPDATE_PASS: "Pass update is unverified (evidence H): method, path and body are unknown.",
    Action.DELETE_PASS: "Pass deletion is unverified (evidence H) and may cancel future recordings.",
    Action.SCHEDULE_AIRING: "No schedule-one-airing endpoint is evidenced (H).",
    Action.CANCEL_JOB: "No job-cancel endpoint is evidenced (H); cancelling a recording is destructive.",
    Action.TRASH_RECORDING: "File-delete semantics (trash vs permanent) are unverified.",
}

CAP_PREVIEW = "preview"
CAP_CREATE = "create_pass"


def load_manifest() -> dict[str, Any]:
    text = (
        resources.files("channels_dvr_mcp.contracts").joinpath("manifest.json").read_text("utf-8")
    )
    loaded = json.loads(text)
    assert isinstance(loaded, dict)
    return loaded


def dvr_fingerprint(dvr_url: str) -> str:
    origin = parse_dvr_url(dvr_url).origin
    return hashlib.sha256(f"channels-dvr-mcp:dvr:{origin}".encode()).hexdigest()[:32]


@dataclass(frozen=True)
class CapabilityItem:
    key: str
    status: str  # available | blocked | unsupported
    evidence: str
    reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "key": self.key,
            "status": self.status,
            "evidence": self.evidence,
            "reason": self.reason,
        }


class CapabilityRegistry:
    def __init__(self, settings: Settings, store: StateStore | None) -> None:
        self._settings = settings
        self._store = store
        self.fingerprint = dvr_fingerprint(settings.dvr_url)
        self.detected_build: str | None = None
        self._records: list[VerificationRow] = []
        self._manifest = load_manifest()

    # -- verification records -------------------------------------------------------------

    async def refresh(self) -> None:
        """Re-read local verification records (the operator CLI writes them out-of-process)."""
        if self._store is not None:
            self._records = await self._store.list_verifications(self.fingerprint)

    @property
    def current_build(self) -> str | None:
        return self.detected_build or self._settings.dvr_profile_build

    def _valid_records(self) -> list[VerificationRow]:
        profile = self._settings.private_api_profile
        if profile is None:
            return []
        valid = []
        for rec in self._records:
            if rec.profile != profile or rec.adapter_version != ADAPTER_VERSION:
                continue
            if rec.dvr_fingerprint != self.fingerprint:
                continue
            current = self.current_build
            if rec.build is not None and current is not None and rec.build != current:
                continue  # the DVR was upgraded since verification
            valid.append(rec)
        return valid

    def is_verified(self, capability: str) -> bool:
        return any(capability in rec.capabilities for rec in self._valid_records())

    def preview_enabled(self) -> bool:
        return self._settings.private_api_profile is not None and self.is_verified(CAP_PREVIEW)

    def observed_defaults(self) -> dict[str, Any] | None:
        """Retention-like defaults observed on the pass the operator's verification created."""
        from .private import sanitize_observed_defaults

        for rec in self._valid_records():
            if CAP_CREATE in rec.capabilities:
                return sanitize_observed_defaults(rec.observed_defaults)
        return None

    @property
    def verification_level(self) -> str:
        return "local" if self._valid_records() else "none"

    # -- reporting -----------------------------------------------------------------------

    def private_reads_enabled(self) -> bool:
        return self._settings.private_api_profile is not None

    def write_policy(self) -> dict[str, Any]:
        s = self._settings
        return {
            "writes_enabled": s.enable_writes,
            "destructive_enabled": s.enable_destructive,
            "allowed_actions": sorted(a.value for a in s.allowed_actions),
            "state_configured": s.state_dir is not None,
        }

    def action_blockers(self, action: Action) -> list[str]:
        """Reasons an action cannot currently be *planned* (not policy for execution)."""
        if action not in IMPLEMENTED_ACTIONS:
            return [_DISCOVERY_REASONS.get(action, "Action is not implemented.")]
        blockers: list[str] = []
        if self._settings.private_api_profile is None:
            blockers.append("private_api_profile is not configured")
        if self._store is None:
            blockers.append("state_dir is not configured")
        return blockers

    def capability_items(self) -> list[CapabilityItem]:
        profile = self._settings.private_api_profile
        items = [
            CapabilityItem("library_reads", "available", "D"),
            CapabilityItem("jobs_read", "available", "D"),
        ]
        no_profile = None if profile else "private_api_profile is not configured"
        for key in ("passes_read", "guide", "duplicate_history"):
            items.append(
                CapabilityItem(key, "unsupported" if no_profile else "available", "C", no_profile)
            )
        preview_reason = no_profile or (
            None
            if self.is_verified(CAP_PREVIEW)
            else "no local verification record: run `channels-dvr-mcp verify`"
        )
        items.append(
            CapabilityItem(
                CAP_PREVIEW, "blocked" if preview_reason else "available", "C", preview_reason
            )
        )
        create_reasons = self.action_blockers(Action.CREATE_PASS)
        if not self.is_verified(CAP_CREATE):
            create_reasons.append(
                "no local create verification record: run `channels-dvr-mcp verify --exercise-create`"
            )
        if not self._settings.enable_writes:
            create_reasons.append("writes are disabled (enable_writes=false)")
        elif Action.CREATE_PASS not in self._settings.allowed_actions:
            create_reasons.append("create_pass is not in allowed_actions")
        items.append(
            CapabilityItem(
                CAP_CREATE,
                "blocked" if create_reasons else "available",
                "C",
                "; ".join(create_reasons) or None,
            )
        )
        for action in Action:
            if action in IMPLEMENTED_ACTIONS:
                continue
            items.append(
                CapabilityItem(action.value, "unsupported", "H", _DISCOVERY_REASONS[action])
            )
        return items

    def report(self) -> dict[str, Any]:
        profile = self._settings.private_api_profile
        profiles = self._manifest.get("profiles", {})
        return {
            "adapter_version": ADAPTER_VERSION,
            "private_api_profile": profile,
            "profile_evidence": profiles.get(profile, {}).get("evidence") if profile else None,
            "dvr_build": self.current_build,
            "verification": self.verification_level,
            "project_verified_builds": profiles.get(profile, {}).get("verified_builds", [])
            if profile
            else [],
            "write_policy": self.write_policy(),
            "capabilities": [c.to_dict() for c in self.capability_items()],
            "warnings": []
            if self.verification_level == "local" or not profile
            else ["unverified_build: private endpoints are read with shape validation only"],
        }
