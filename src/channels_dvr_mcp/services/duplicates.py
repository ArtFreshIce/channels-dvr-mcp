"""Advisory duplicate evidence (DESIGN.md section 6.2).

Exact ProgramID is strong evidence of the same indexed program, not of file quality. Title-based
matches are only ever "possible". A missing ProgramID yields "unknown", never "new". Channels
ultimately controls its scheduling and duplicate rules; this is advisory.
"""

from __future__ import annotations

from typing import Any

from ..api.private import PrivateApi, RawPass
from ..config import Settings
from ..errors import ChannelsError, ErrorCode
from ..models.domain import DuplicateEvidence, DuplicateReport, Job, RecordingDetail
from ..text import clean_text, fold
from .library import LibraryService
from .passes import PassService

MAX_EVIDENCE = 50
ADVISORY_NOTE = (
    "Advisory only: Channels DVR applies its own duplicate rules. 'none_found' means no "
    "evidence in the sources checked, not that a program is new or will be recorded."
)


def _same(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and fold(a or "") == fold(b or "")


class DuplicateService:
    def __init__(
        self,
        settings: Settings,
        library: LibraryService,
        passes: PassService,
        private_api: PrivateApi,
    ) -> None:
        self._settings = settings
        self._library = library
        self._passes = passes
        self._private = private_api

    async def check(
        self,
        *,
        program_id: str | None = None,
        series_id: str | None = None,
        title: str | None = None,
        episode_title: str | None = None,
        original_air_date: str | None = None,
        fresh_passes: list[RawPass] | None = None,
    ) -> DuplicateReport:
        clean_title = clean_text(title, 512)
        clean_episode = clean_text(episode_title, 512)
        if not program_id and not clean_title:
            raise ChannelsError(ErrorCode.INVALID_ARGUMENT, "Provide at least program_id or title.")
        evidence: list[DuplicateEvidence] = []
        checked = {"recordings": False, "jobs": False, "passes": False, "recorded_history": False}

        # recordings ----------------------------------------------------------------------
        try:
            recordings, _, _, _ = await self._library.all_recordings()
            checked["recordings"] = True
            evidence += self._match_recordings(
                recordings, program_id, clean_title, clean_episode, original_air_date
            )
        except ChannelsError:
            pass

        # scheduled jobs ------------------------------------------------------------------
        try:
            jobs, _ = await self._library.all_jobs()
            checked["jobs"] = True
            evidence += self._match_jobs(jobs, program_id, clean_title, clean_episode)
        except ChannelsError:
            pass

        # passes and recorded history (private, profile-gated) -----------------------------
        if self._settings.private_api_profile is not None:
            try:
                raws = fresh_passes if fresh_passes is not None else (await self._passes.fetch())[0]
                checked["passes"] = True
                evidence += self._match_passes(raws, series_id, clean_title)
            except ChannelsError:
                pass
            if program_id:
                try:
                    ids, _ = await self._private.list_program_ids()
                    checked["recorded_history"] = True
                    if program_id in ids:
                        evidence.append(
                            DuplicateEvidence(
                                match="exact",
                                source="recorded_history",
                                reference_id=program_id,
                                reason="ProgramID is present in the DVR's recorded-program memory "
                                "(it may have been recorded and since deleted).",
                            )
                        )
                except ChannelsError:
                    pass

        verdict = self._verdict(evidence, checked, program_id)
        return DuplicateReport(
            verdict=verdict,
            evidence=evidence[:MAX_EVIDENCE],
            sources_checked=checked,
            note=ADVISORY_NOTE,
        )

    @staticmethod
    def _verdict(
        evidence: list[DuplicateEvidence], checked: dict[str, bool], program_id: str | None
    ) -> Any:
        if any(e.match == "exact" for e in evidence):
            return "exact_match"
        if any(e.match == "possible" for e in evidence):
            return "possible_match"
        if program_id and all(checked.values()):
            return "none_found"
        return "unknown"

    @staticmethod
    def _match_recordings(
        recordings: list[RecordingDetail],
        program_id: str | None,
        title: str | None,
        episode_title: str | None,
        air_date: str | None,
    ) -> list[DuplicateEvidence]:
        out: list[DuplicateEvidence] = []
        title_only = 0
        for rec in recordings:
            if program_id and rec.program_id == program_id:
                out.append(
                    DuplicateEvidence(
                        match="exact",
                        source="recordings",
                        reference_id=rec.id,
                        title=rec.title,
                        reason="Same ProgramID already in the recordings library.",
                    )
                )
            elif title and _same(rec.title, title):
                if episode_title and _same(rec.episode_title, episode_title):
                    date_note = (
                        " and original air date"
                        if air_date and rec.original_air_date == air_date
                        else ""
                    )
                    out.append(
                        DuplicateEvidence(
                            match="possible",
                            source="recordings",
                            reference_id=rec.id,
                            title=rec.title,
                            reason=f"Same title and episode title{date_note}.",
                        )
                    )
                elif not episode_title:
                    title_only += 1
        if title_only:
            out.append(
                DuplicateEvidence(
                    match="possible",
                    source="recordings",
                    title=title,
                    reason=f"{title_only} recording(s) share this title (no episode title given).",
                )
            )
        return out

    @staticmethod
    def _match_jobs(
        jobs: list[Job], program_id: str | None, title: str | None, episode_title: str | None
    ) -> list[DuplicateEvidence]:
        out: list[DuplicateEvidence] = []
        title_only = 0
        for job in jobs:
            if program_id and job.program_id == program_id:
                out.append(
                    DuplicateEvidence(
                        match="exact",
                        source="jobs",
                        reference_id=job.id,
                        title=job.name,
                        reason="Same ProgramID is already scheduled to record.",
                    )
                )
            elif title and _same(job.name, title) and not episode_title:
                title_only += 1
        if title_only:
            out.append(
                DuplicateEvidence(
                    match="possible",
                    source="jobs",
                    title=title,
                    reason=f"{title_only} scheduled job(s) share this title.",
                )
            )
        return out

    @staticmethod
    def _match_passes(
        raws: list[RawPass], series_id: str | None, title: str | None
    ) -> list[DuplicateEvidence]:
        out: list[DuplicateEvidence] = []
        for p in raws:
            if series_id and p.series_id == series_id:
                out.append(
                    DuplicateEvidence(
                        match="exact" if not p.has_unsupported_fields else "possible",
                        source="passes",
                        reference_id=p.id,
                        title=clean_text(p.name, 512),
                        reason="An existing pass targets this SeriesID"
                        + (
                            " (it has settings this server cannot interpret)."
                            if p.has_unsupported_fields
                            else "."
                        ),
                    )
                )
            elif title and _same(p.name, title):
                out.append(
                    DuplicateEvidence(
                        match="possible",
                        source="passes",
                        reference_id=p.id,
                        title=clean_text(p.name, 512),
                        reason="An existing pass has the same name.",
                    )
                )
        return out
