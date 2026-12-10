"""Immutable process configuration (DESIGN.md section 10).

Precedence: explicit CLI options > environment > explicitly named TOML file > defaults.
Unknown TOML keys and unknown ``CHANNELS_*`` environment variables abort startup. Error
messages name keys but never echo values. This service needs no secrets: OIDC verification
uses public keys only.
"""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from pydantic import Field, ValidationError, field_validator, model_validator
from pydantic_settings import (
    BaseSettings,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
    TomlConfigSettingsSource,
)

from .errors import ConfigError
from .netpolicy import parse_dvr_url, parse_networks, validate_static

ENV_PREFIX = "CHANNELS_"
KNOWN_PROFILES = frozenset({"community-2026-12"})
ASYMMETRIC_ALGORITHMS = frozenset(
    {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"}
)
_WILDCARD = re.compile(r"[*?\[\]]")


class Action(StrEnum):
    CREATE_PASS = "create_pass"
    UPDATE_PASS = "update_pass"
    DELETE_PASS = "delete_pass"
    SCHEDULE_AIRING = "schedule_airing"
    CANCEL_JOB = "cancel_job"
    TRASH_RECORDING = "trash_recording"


DESTRUCTIVE_ACTIONS = frozenset({Action.DELETE_PASS, Action.CANCEL_JOB, Action.TRASH_RECORDING})


def _split(value: Any) -> Any:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return value


CsvList = Annotated[list[str], NoDecode]


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        extra="forbid",
        frozen=True,
        env_nested_delimiter=None,
        case_sensitive=False,
    )

    dvr_url: str
    allowed_dvr_ips: CsvList = Field(default_factory=list)
    transport: Literal["stdio", "http"] = "stdio"
    bind_host: str = "127.0.0.1"
    port: int = Field(default=8101, ge=1, le=65535)

    enable_writes: bool = False
    enable_destructive: bool = False
    require_cli_approval: bool = True
    allowed_actions: Annotated[list[Action], NoDecode] = Field(default_factory=list)
    private_api_profile: str | None = None
    state_dir: Path | None = None

    oidc_issuer: str | None = None
    oidc_audience: str | None = None
    oidc_jwks_uri: str | None = None
    oidc_algorithms: CsvList = Field(default_factory=lambda: ["RS256", "ES256"])
    oidc_allow_private_network: bool = False
    public_url: str | None = None
    allowed_hosts: CsvList = Field(default_factory=list)
    allowed_origins: CsvList = Field(default_factory=list)
    trusted_proxies: CsvList = Field(default_factory=list)

    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR"] = "INFO"
    dvr_profile_build: str | None = Field(default=None, max_length=64)
    audit_retention_days: int = Field(default=30, ge=1, le=3650)

    read_rate_per_minute: int = Field(default=60, ge=1, le=6000)
    read_burst: int = Field(default=10, ge=1, le=1000)
    execute_rate_per_minute: int = Field(default=5, ge=1, le=600)

    @field_validator(
        "allowed_dvr_ips",
        "allowed_actions",
        "oidc_algorithms",
        "allowed_hosts",
        "allowed_origins",
        "trusted_proxies",
        mode="before",
    )
    @classmethod
    def _csv(cls, value: Any) -> Any:
        return _split(value)

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper(cls, value: Any) -> Any:
        return value.upper() if isinstance(value, str) else value

    @field_validator("private_api_profile", "oidc_jwks_uri", "oidc_issuer", mode="before")
    @classmethod
    def _empty_none(cls, value: Any) -> Any:
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def _validate(self) -> Settings:
        target = parse_dvr_url(self.dvr_url)
        validate_static(target, parse_networks(self.allowed_dvr_ips))

        if self.enable_destructive and not self.enable_writes:
            raise ConfigError("enable_destructive requires enable_writes.")
        if not self.require_cli_approval:
            if not self.enable_writes:
                raise ConfigError("require_cli_approval=false requires enable_writes.")
            if self.transport != "stdio":
                raise ConfigError(
                    "require_cli_approval=false is only allowed with transport=stdio "
                    "(trusted local operator chat confirmation)."
                )
        if self.private_api_profile is not None and self.private_api_profile not in KNOWN_PROFILES:
            raise ConfigError("private_api_profile is not a registered profile ID.")
        if self.enable_writes:
            if self.private_api_profile is None:
                raise ConfigError("enable_writes requires private_api_profile.")
            if self.state_dir is None:
                raise ConfigError("enable_writes requires state_dir.")
        bad_algs = [a for a in self.oidc_algorithms if a not in ASYMMETRIC_ALGORITHMS]
        if bad_algs or not self.oidc_algorithms:
            raise ConfigError(
                "oidc_algorithms must be a non-empty subset of the asymmetric algorithms "
                f"{sorted(ASYMMETRIC_ALGORITHMS)}."
            )
        for entry in (*self.allowed_hosts, *self.allowed_origins, *self.trusted_proxies):
            if _WILDCARD.search(entry):
                raise ConfigError(
                    "allowed_hosts/allowed_origins/trusted_proxies must not contain wildcards."
                )
        for url_field in ("oidc_issuer", "oidc_jwks_uri"):
            value = getattr(self, url_field)
            if value is not None and not _is_https_origin_or_path(value):
                raise ConfigError(f"{url_field} must be an https URL.")
        if self.transport == "http":
            self._validate_http()
        return self

    def _validate_http(self) -> None:
        missing = [
            name
            for name in ("oidc_issuer", "oidc_audience", "public_url")
            if not getattr(self, name)
        ]
        if missing:
            raise ConfigError(f"transport=http requires: {', '.join(sorted(missing))}.")
        assert self.public_url is not None
        parts = urlsplit(self.public_url)
        if parts.scheme != "https" or not parts.hostname:
            raise ConfigError("public_url must be an https URL.")
        if parts.path != "/mcp" or parts.query or parts.fragment or parts.username:
            raise ConfigError("public_url must be the canonical https resource ending in /mcp.")

    # -- derived values -------------------------------------------------------------------

    @property
    def effective_allowed_hosts(self) -> list[str]:
        """Explicit allowlist, defaulting to the host of ``public_url`` (HTTP mode)."""
        if self.allowed_hosts:
            return list(self.allowed_hosts)
        if self.public_url:
            parts = urlsplit(self.public_url)
            host = parts.hostname or ""
            return [host if parts.port in (None, 443) else f"{host}:{parts.port}"]
        return []

    @property
    def effective_allowed_origins(self) -> list[str]:
        if self.allowed_origins:
            return list(self.allowed_origins)
        if self.public_url:
            parts = urlsplit(self.public_url)
            return [f"{parts.scheme}://{parts.netloc}"]
        return []

    @property
    def state_db_path(self) -> Path | None:
        return None if self.state_dir is None else self.state_dir / "state.sqlite3"


def _is_https_origin_or_path(value: str) -> bool:
    parts = urlsplit(value)
    return parts.scheme == "https" and bool(parts.hostname) and not parts.fragment


def _field_names() -> set[str]:
    return set(Settings.model_fields)


def check_environment(environ: Mapping[str, str]) -> None:
    """Reject unknown ``CHANNELS_*`` variables (typo protection). Values are never echoed."""
    known = {ENV_PREFIX + name.upper() for name in _field_names()}
    unknown = sorted(
        k for k in environ if k.upper().startswith(ENV_PREFIX) and k.upper() not in known
    )
    if unknown:
        raise ConfigError(f"unknown environment setting(s): {', '.join(unknown)}")


def load_settings(
    config_path: Path | None = None,
    cli_overrides: Mapping[str, Any] | None = None,
) -> Settings:
    """Load settings with the documented precedence. Raises ``ConfigError`` on any problem."""
    check_environment(os.environ)

    toml_file: Path | None = None
    if config_path is not None:
        toml_file = Path(config_path)
        if not toml_file.is_file():
            raise ConfigError("config file does not exist or is not a regular file.")

    class _Loaded(Settings):
        model_config = SettingsConfigDict(
            env_prefix=ENV_PREFIX,
            extra="forbid",
            frozen=True,
            toml_file=str(toml_file) if toml_file else None,
        )

        @classmethod
        def settings_customise_sources(
            cls,
            settings_cls: type[BaseSettings],
            init_settings: PydanticBaseSettingsSource,
            env_settings: PydanticBaseSettingsSource,
            dotenv_settings: PydanticBaseSettingsSource,
            file_secret_settings: PydanticBaseSettingsSource,
        ) -> tuple[PydanticBaseSettingsSource, ...]:
            sources: list[PydanticBaseSettingsSource] = [init_settings, env_settings]
            if toml_file is not None:
                sources.append(TomlConfigSettingsSource(settings_cls))
            return tuple(sources)

    overrides = {k: v for k, v in (cli_overrides or {}).items() if v is not None}
    try:
        return _Loaded(**overrides)
    except ValidationError as exc:
        raise ConfigError(_summarize(exc)) from None


def _summarize(exc: ValidationError) -> str:
    """Name offending keys and reasons without echoing any supplied value."""
    problems: list[str] = []
    for err in exc.errors(include_input=False, include_url=False):
        loc = ".".join(str(p) for p in err["loc"]) or "settings"
        msg = err["msg"]
        if err["type"] == "extra_forbidden":
            msg = "unknown setting"
        elif err["type"] == "missing":
            msg = "required setting is missing"
        elif err["type"].startswith("value_error") and "ctx" in err:
            msg = str(err["ctx"].get("error", msg))
        problems.append(f"{loc}: {msg}")
    return "; ".join(problems[:10])
