"""The complete outbound route allowlist (DESIGN.md sections 3 and 8).

Adapters name a route by key; they never supply a method or free-form path. The HTTP client
refuses anything not in this table.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum


class Kind(StrEnum):
    READ = "read"  # no side effects
    PREVIEW = "preview"  # POST that must be proven side-effect free before use
    WRITE = "write"  # mutation; requires a grant from the operations service


@dataclass(frozen=True)
class Route:
    key: str
    method: str
    template: str
    kind: Kind
    evidence: str  # D, C or H (DESIGN.md section 3)
    requires_profile: bool = False
    allowed_query: frozenset[str] = frozenset()
    has_body: bool = False

    @property
    def retry_safe(self) -> bool:
        return self.kind is Kind.READ


_EPISODE_QUERY = frozenset({"source", "watched", "favorited", "verified", "sort", "order"})

_ROUTES = [
    Route(
        "shows.list", "GET", "/api/v1/shows", Kind.READ, "D", False, frozenset({"sort", "order"})
    ),
    Route("shows.get", "GET", "/api/v1/shows/{id}", Kind.READ, "D"),
    Route(
        "shows.episodes",
        "GET",
        "/api/v1/shows/{id}/episodes",
        Kind.READ,
        "D",
        False,
        _EPISODE_QUERY,
    ),
    Route("episodes.list", "GET", "/api/v1/episodes", Kind.READ, "D", False, _EPISODE_QUERY),
    Route("episodes.get", "GET", "/api/v1/episodes/{id}", Kind.READ, "D"),
    Route("movies.list", "GET", "/api/v1/movies", Kind.READ, "D", False, _EPISODE_QUERY),
    Route("movies.get", "GET", "/api/v1/movies/{id}", Kind.READ, "D"),
    Route("jobs.list", "GET", "/api/v1/jobs", Kind.READ, "D"),
    Route("jobs.get", "GET", "/api/v1/jobs/{id}", Kind.READ, "D"),
    Route("rules.list", "GET", "/dvr/rules", Kind.READ, "C", True),
    Route("rules.get", "GET", "/dvr/rules/{id}", Kind.READ, "C", True),
    Route("programs.list", "GET", "/dvr/programs", Kind.READ, "C", True),
    Route(
        "guide.get",
        "GET",
        "/devices/ANY/guide",
        Kind.READ,
        "C",
        True,
        frozenset({"time", "duration"}),
    ),
    Route("status.get", "GET", "/status", Kind.READ, "H"),
    Route("rules.test", "POST", "/dvr/rules/test", Kind.PREVIEW, "C", True, has_body=True),
    Route("rules.new", "POST", "/dvr/rules/new", Kind.WRITE, "C", True, has_body=True),
    Route("rules.update", "PUT", "/dvr/rules/{id}", Kind.WRITE, "C", True, has_body=True),
    Route("rules.delete", "DELETE", "/dvr/rules/{id}", Kind.WRITE, "C", True),
    Route("jobs.private_list", "GET", "/dvr/jobs", Kind.READ, "C", True),
    Route("jobs.new", "POST", "/dvr/jobs/new", Kind.WRITE, "C", True, has_body=True),
    Route("jobs.delete", "DELETE", "/dvr/jobs/{id}", Kind.WRITE, "C", True),
    Route("files.list", "GET", "/dvr/files", Kind.READ, "C", True),
    Route("files.get", "GET", "/dvr/files/{id}", Kind.READ, "C", True),
    Route("files.delete", "DELETE", "/dvr/files/{id}", Kind.WRITE, "C", True),
]

ROUTES: dict[str, Route] = {r.key: r for r in _ROUTES}
