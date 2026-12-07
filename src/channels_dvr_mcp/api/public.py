"""Adapter for the official, documented read surface (evidence level D)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ValidationError

from ..errors import ChannelsError, ErrorCode
from ..models.wire import JobWire, RecordingWire, ShowWire
from .client import DvrClient

W = TypeVar("W", bound=BaseModel)


@dataclass(frozen=True)
class Fetched(Generic[W]):
    items: list[W]
    skipped: int
    size_bytes: int


def parse_list(data: Any, model: type[W], size_bytes: int = 0) -> Fetched[W]:
    """Validate a JSON array item by item. A non-array reply is a schema change; an invalid
    item is skipped (and counted) rather than failing or fabricating a record."""
    if not isinstance(data, list):
        raise ChannelsError(
            ErrorCode.UPSTREAM_SCHEMA_CHANGED, "DVR returned an unexpected response shape."
        )
    items: list[W] = []
    skipped = 0
    for raw in data:
        if not isinstance(raw, dict):
            skipped += 1
            continue
        try:
            items.append(model.model_validate(raw))
        except ValidationError:
            skipped += 1
    return Fetched(items, skipped, size_bytes)


def parse_one(data: Any, model: type[W]) -> W:
    if not isinstance(data, dict):
        raise ChannelsError(
            ErrorCode.UPSTREAM_SCHEMA_CHANGED, "DVR returned an unexpected response shape."
        )
    try:
        return model.model_validate(data)
    except ValidationError:
        raise ChannelsError(
            ErrorCode.UPSTREAM_SCHEMA_CHANGED, "DVR returned an item that failed validation."
        ) from None


class PublicApi:
    def __init__(self, client: DvrClient) -> None:
        self._client = client

    async def list_shows(self) -> Fetched[ShowWire]:
        resp = await self._client.request("shows.list")
        return parse_list(resp.data, ShowWire, resp.size_bytes)

    async def get_show(self, show_id: str) -> ShowWire:
        resp = await self._client.request("shows.get", path_params={"id": show_id})
        return parse_one(resp.data, ShowWire)

    async def list_show_episodes(
        self, show_id: str, *, watched: bool | None = None
    ) -> Fetched[RecordingWire]:
        query: dict[str, Any] = {"source": "recordings"}
        if watched is not None:
            query["watched"] = watched
        resp = await self._client.request(
            "shows.episodes", path_params={"id": show_id}, query=query
        )
        return parse_list(resp.data, RecordingWire, resp.size_bytes)

    async def list_episodes(self, *, watched: bool | None = None) -> Fetched[RecordingWire]:
        query: dict[str, Any] = {"source": "recordings"}
        if watched is not None:
            query["watched"] = watched
        resp = await self._client.request("episodes.list", query=query)
        return parse_list(resp.data, RecordingWire, resp.size_bytes)

    async def get_episode(self, episode_id: str) -> RecordingWire:
        resp = await self._client.request("episodes.get", path_params={"id": episode_id})
        return parse_one(resp.data, RecordingWire)

    async def list_movies(self, *, watched: bool | None = None) -> Fetched[RecordingWire]:
        query: dict[str, Any] = {"source": "recordings"}
        if watched is not None:
            query["watched"] = watched
        resp = await self._client.request("movies.list", query=query)
        return parse_list(resp.data, RecordingWire, resp.size_bytes)

    async def get_movie(self, movie_id: str) -> RecordingWire:
        resp = await self._client.request("movies.get", path_params={"id": movie_id})
        return parse_one(resp.data, RecordingWire)

    async def list_jobs(self) -> Fetched[JobWire]:
        resp = await self._client.request("jobs.list")
        return parse_list(resp.data, JobWire, resp.size_bytes)

    async def get_job(self, job_id: str) -> JobWire:
        resp = await self._client.request("jobs.get", path_params={"id": job_id})
        return parse_one(resp.data, JobWire)
