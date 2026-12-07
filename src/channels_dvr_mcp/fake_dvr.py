"""A synthetic Channels DVR for tests and demos. It contains no real data.

Shapes follow the documented/community contracts in DESIGN.md section 3 (schemas are authored
from evidence, not captured from a device). Failure-injection flags let tests exercise the
client, the verification harness and the write workflow without any real DVR.

Run standalone:  ``channels-dvr-mcp fake-dvr --port 18089``
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field
from typing import Any

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, PlainTextResponse, Response
from starlette.routing import Route

SHOWS = [
    {
        "id": "1001",
        "name": "Example Mystery Hour",
        "summary": "A detective solves puzzles.",
        "episode_count": 3,
        "number_unwatched": 2,
    },
    {
        "id": "1002",
        "name": "Sample Cooking Show",
        "summary": "Meals in thirty minutes.",
        "episode_count": 2,
        "number_unwatched": 1,
    },
    {
        "id": "1003",
        "name": "Demo Nature Documentary",
        "summary": "Wildlife around the world.",
        "episode_count": 2,
        "number_unwatched": 2,
    },
]

_BASE_MS = 1_700_000_000_000  # an arbitrary fixed instant (milliseconds) for stable fixtures


def _episode(
    i: int, show: dict[str, Any], title: str, season: int, ep: int, **extra: Any
) -> dict[str, Any]:
    return {
        "id": str(2000 + i),
        "show_id": show["id"],
        "program_id": f"EP{show['id']}{ep:04d}",
        "path": f"/shares/EXAMPLE/TV/{show['name']}/S{season:02d}E{ep:02d}.mpg",
        "channel": "512",
        "season_number": season,
        "episode_number": ep,
        "title": show["name"],
        "episode_title": title,
        "summary": f"{title}: a short summary.",
        "full_summary": f"{title}: a longer summary of the episode.",
        "image_url": "https://images.invalid/poster.jpg",
        "thumbnail_url": f"/dvr/files/{2000 + i}/preview.jpg",
        "duration": 1800.5,
        "playback_time": 0,
        "original_air_date": f"2024-0{season}-1{ep}",
        "genres": ["Drama"],
        "tags": ["HD 1080i", "New"],
        "categories": ["Episode", "Series"],
        "cast": ["Alex Example", "Sam Sample"],
        "commercials": [55.09, 100.6],
        "watched": i % 2 == 0,
        "favorited": False,
        "delayed": False,
        "cancelled": False,
        "corrupted": False,
        "completed": True,
        "processed": True,
        "locked": False,
        "verified": False,
        "created_at": _BASE_MS + i * 86_400_000,
        "updated_at": _BASE_MS + i * 86_400_000 + 5000,
        **extra,
    }


def default_episodes() -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    i = 0
    plan = [
        (
            SHOWS[0],
            [("The Missing Clue", 1, 1), ("Midnight Train", 1, 2), ("The Last Suspect", 1, 3)],
        ),
        (SHOWS[1], [("Pasta Perfection", 1, 1), ("Soup Season", 1, 2)]),
        (SHOWS[2], [("Savanna Dawn", 1, 1), ("Ocean Depths", 1, 2)]),
    ]
    for show, eps in plan:
        for title, season, ep in eps:
            out.append(_episode(i, show, title, season, ep))
            i += 1
    return out


def default_movies() -> list[dict[str, Any]]:
    return [
        {
            "id": "5001",
            "program_id": "MV0000000001",
            "path": "/shares/EXAMPLE/Movies/Example Movie (2001).mpg",
            "channel": "6004",
            "title": "Example Movie (2001)",
            "summary": "A sample feature film.",
            "full_summary": "A sample feature film with a longer description.",
            "image_url": "https://images.invalid/movie.jpg",
            "thumbnail_url": "http://192.0.2.10:8089/dvr/files/5001/preview.jpg",
            "duration": 7200.0,
            "release_year": 2001,
            "genres": ["Adventure"],
            "tags": ["HD 1080i"],
            "cast": ["Alex Example"],
            "watched": True,
            "completed": True,
            "corrupted": False,
            "created_at": _BASE_MS + 40 * 86_400_000,
            "updated_at": _BASE_MS + 41 * 86_400_000,
        }
    ]


_GUIDE_TITLES = [
    ("Example Mystery Hour", "SR1001"),
    ("Sample Cooking Show", "SR1002"),
    ("Demo Nature Documentary", "SR1003"),
    ("Evening News", "SR1004"),
]
_CHANNELS = [("512", "EXAMPLE-HD"), ("513", "SAMPLE-TV"), ("600", "DEMO-NEWS")]
SLOT_SECONDS = 1800


@dataclass
class FakeDvr:
    """In-memory DVR with a request log and failure-injection flags."""

    now: float = field(default_factory=time.time)
    extra_rule_fields: dict[str, Any] = field(default_factory=lambda: {"KeepNumber": 5})
    rules: list[dict[str, Any]] = field(default_factory=list)
    requests: list[tuple[str, str, dict[str, str], Any]] = field(default_factory=list)
    episodes: list[dict[str, Any]] = field(default_factory=default_episodes)
    movies: list[dict[str, Any]] = field(default_factory=default_movies)
    history_program_ids: list[str] = field(default_factory=lambda: ["EP10010001"])
    # failure injection
    html_on: set[str] = field(default_factory=set)
    status_on: dict[str, int] = field(default_factory=dict)
    mutate_on_test: bool = False
    drop_create: bool = False
    create_status: int = 200
    create_delay: float = 0.0
    omit_rule_ids: bool = False
    build_version: str | None = "2026.12.01.0000"
    next_id: int = 1
    guide_chunk_failures: set[int] = field(default_factory=set)
    app: Starlette = field(init=False)

    def __post_init__(self) -> None:
        self.app = Starlette(
            routes=[
                Route("/api/v1/shows", self.shows),
                Route("/api/v1/shows/{id}", self.show),
                Route("/api/v1/shows/{id}/episodes", self.show_episodes),
                Route("/api/v1/episodes", self.list_episodes),
                Route("/api/v1/episodes/{id}", self.get_episode),
                Route("/api/v1/movies", self.list_movies),
                Route("/api/v1/movies/{id}", self.get_movie),
                Route("/api/v1/jobs", self.jobs),
                Route("/api/v1/jobs/{id}", self.job),
                Route("/dvr/rules", self.list_rules),
                Route("/dvr/rules/test", self.rules_test, methods=["POST"]),
                Route("/dvr/rules/new", self.rules_new, methods=["POST"]),
                Route("/dvr/programs", self.programs),
                Route("/devices/ANY/guide", self.guide),
                Route("/status", self.status),
            ]
        )

    # -- helpers -------------------------------------------------------------------------

    def _log(self, request: Request, body: Any = None) -> None:
        self.requests.append((request.method, request.url.path, dict(request.query_params), body))

    def _gate(self, request: Request, key: str) -> Response | None:
        self._log(request)
        if key in self.html_on:
            return PlainTextResponse("<html>not json</html>", media_type="text/html")
        code = self.status_on.get(key)
        if code:
            headers = {"Retry-After": "0"} if code == 429 else {}
            return Response(status_code=code, headers=headers)
        return None

    @staticmethod
    def _filter_episodes(items: list[dict[str, Any]], request: Request) -> list[dict[str, Any]]:
        watched = request.query_params.get("watched")
        if watched in ("true", "false"):
            items = [i for i in items if i.get("watched") is (watched == "true")]
        return items

    def mutation_count(self) -> int:
        """Number of non-GET requests the DVR received (tests assert zero when denied)."""
        return sum(1 for method, *_ in self.requests if method != "GET")

    def post_count(self, path: str) -> int:
        return sum(1 for m, p, *_ in self.requests if m == "POST" and p == path)

    # -- library -------------------------------------------------------------------------

    async def shows(self, request: Request) -> Response:
        return self._gate(request, "shows") or JSONResponse(SHOWS)

    async def show(self, request: Request) -> Response:
        if g := self._gate(request, "show"):
            return g
        found = next((s for s in SHOWS if s["id"] == request.path_params["id"]), None)
        return JSONResponse(found) if found else Response(status_code=404)

    async def show_episodes(self, request: Request) -> Response:
        if g := self._gate(request, "show_episodes"):
            return g
        items = [e for e in self.episodes if e["show_id"] == request.path_params["id"]]
        return JSONResponse(self._filter_episodes(items, request))

    async def list_episodes(self, request: Request) -> Response:
        return self._gate(request, "episodes") or JSONResponse(
            self._filter_episodes(self.episodes, request)
        )

    async def get_episode(self, request: Request) -> Response:
        if g := self._gate(request, "episode"):
            return g
        found = next((e for e in self.episodes if e["id"] == request.path_params["id"]), None)
        return JSONResponse(found) if found else Response(status_code=404)

    async def list_movies(self, request: Request) -> Response:
        return self._gate(request, "movies") or JSONResponse(
            self._filter_episodes(self.movies, request)
        )

    async def get_movie(self, request: Request) -> Response:
        if g := self._gate(request, "movie"):
            return g
        found = next((m for m in self.movies if m["id"] == request.path_params["id"]), None)
        return JSONResponse(found) if found else Response(status_code=404)

    def _jobs(self) -> list[dict[str, Any]]:
        base = int(self.now // 1800 * 1800) + 3600
        return [
            {
                "id": f"{base}-231",
                "name": "Example Mystery Hour",
                "start_time": base,
                "end_time": base + 3600,
                "duration": 3600,
                "channels": ["512", "12.1"],
                "channel": "512",
                "skipped": False,
                "failed": False,
                "updated_at": int(self.now * 1000),
                "item": {
                    "show_id": "1001",
                    "program_id": "EP10010004",
                    "title": "Example Mystery Hour",
                    "episode_title": "New Case",
                },
            },
            {
                "id": f"{base + 7200}-232",
                "name": "Sample Cooking Show",
                "start_time": base + 7200,
                "end_time": base + 9000,
                "duration": 1800,
                "channels": ["513"],
                "skipped": False,
                "failed": True,
                "error": "No tuner available",
                "updated_at": int(self.now * 1000),
                "item": {"program_id": "EP10020003", "title": "Sample Cooking Show"},
            },
            {
                "id": f"{base + 86400 * 20}-233",
                "name": "Demo Nature Documentary",
                "start_time": base + 86400 * 20,
                "end_time": base + 86400 * 20 + 3600,
                "duration": 3600,
                "channels": ["600"],
                "skipped": False,
                "failed": False,
                "updated_at": int(self.now * 1000),
                "item": {"program_id": "EP10030003"},
            },
        ]

    async def jobs(self, request: Request) -> Response:
        return self._gate(request, "jobs") or JSONResponse(self._jobs())

    async def job(self, request: Request) -> Response:
        if g := self._gate(request, "job"):
            return g
        found = next((j for j in self._jobs() if j["id"] == request.path_params["id"]), None)
        return JSONResponse(found) if found else Response(status_code=404)

    # -- private (community-evidenced) ---------------------------------------------------

    def _rules_view(self) -> list[dict[str, Any]]:
        if not self.omit_rule_ids:
            return self.rules
        return [{k: v for k, v in r.items() if k != "ID"} for r in self.rules]

    async def list_rules(self, request: Request) -> Response:
        return self._gate(request, "rules") or JSONResponse(self._rules_view())

    async def programs(self, request: Request) -> Response:
        return self._gate(request, "programs") or JSONResponse(
            [{"ProgramID": pid, "Title": "History"} for pid in self.history_program_ids]
        )

    async def status(self, request: Request) -> Response:
        if g := self._gate(request, "status"):
            return g
        if self.build_version is None:
            return Response(status_code=404)
        return JSONResponse({"version": self.build_version})

    def _guide_airings(self, start: int, duration: int) -> list[dict[str, Any]]:
        first = start - (start % SLOT_SECONDS)
        slots = range(first, start + duration, SLOT_SECONDS)
        airings_by_channel: list[list[dict[str, Any]]] = []
        for c_idx, _ in enumerate(_CHANNELS):
            airings = []
            for slot in slots:
                n = (slot // SLOT_SECONDS + c_idx) % len(_GUIDE_TITLES)
                title, series = _GUIDE_TITLES[n]
                airings.append(
                    {
                        "Time": slot,
                        "Duration": SLOT_SECONDS,
                        "Title": title,
                        "EpisodeTitle": f"Episode {slot // SLOT_SECONDS % 97}",
                        "Summary": f"{title} synthetic description.",
                        "SeriesID": series,
                        "ProgramID": f"EP{series[2:]}{slot // SLOT_SECONDS % 9999:04d}",
                        "Tags": ["New"] if slot // SLOT_SECONDS % 2 == 0 else ["Repeat"],
                        **({"Cast": ["Alex Example"]} if title.startswith("Example") else {}),
                    }
                )
            airings_by_channel.append(airings)
        return [
            {
                "Channel": {
                    "Number": num,
                    "ChannelID": f"ID{num}",
                    "DeviceID": "DEV",
                    "Name": name,
                },
                "Airings": airings_by_channel[i],
            }
            for i, (num, name) in enumerate(_CHANNELS)
        ]

    async def guide(self, request: Request) -> Response:
        if g := self._gate(request, "guide"):
            return g
        try:
            start = int(request.query_params["time"])
            duration = int(request.query_params["duration"])
        except (KeyError, ValueError):
            return Response(status_code=400)
        chunk_index = (start // (8 * 3600)) % 1000
        if chunk_index in self.guide_chunk_failures:
            return Response(status_code=500)
        return JSONResponse(self._guide_airings(start, duration))

    async def rules_test(self, request: Request) -> Response:
        body = await _json_body(request)
        self._log(request, body)
        if self.mutate_on_test:  # simulate a DVR whose "test" endpoint is NOT side-effect free
            self.rules.append({"ID": f"rule-{self.next_id}", "Name": "leaked", "EQ": {}})
            self.next_id += 1
        series = (body or {}).get("EQ", {}).get("SeriesID")
        start = int(self.now // SLOT_SECONDS * SLOT_SECONDS)
        airings = []
        for chunk in self._guide_airings(start, 3 * 86400):
            for airing in chunk["Airings"]:
                if airing["SeriesID"] == series:
                    airings.append(airing)
        return JSONResponse(airings)

    async def rules_new(self, request: Request) -> Response:
        body = await _json_body(request)
        self._log(request, body)
        if self.create_delay:
            await asyncio.sleep(self.create_delay)
        if self.create_status != 200:
            return Response(status_code=self.create_status)
        if not self.drop_create and isinstance(body, dict):
            rule = {
                "ID": f"rule-{self.next_id}",
                "Name": body.get("Name"),
                "EQ": body.get("EQ", {}),
                "PaddingStart": body.get("PaddingStart", 0),
                "PaddingEnd": body.get("PaddingEnd", 0),
                "Paused": False,
                **self.extra_rule_fields,
            }
            self.next_id += 1
            self.rules.append(rule)
        return Response(status_code=200)


async def _json_body(request: Request) -> Any:
    try:
        return json.loads(await request.body())
    except ValueError:
        return None


def create_fake_dvr(**kwargs: Any) -> FakeDvr:
    return FakeDvr(**kwargs)


def run_fake_dvr(host: str = "127.0.0.1", port: int = 18089) -> None:  # pragma: no cover
    import uvicorn

    dvr = create_fake_dvr()
    uvicorn.run(dvr.app, host=host, port=port, log_level="warning")
