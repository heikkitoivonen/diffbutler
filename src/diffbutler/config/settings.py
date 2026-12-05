"""Validated local configuration; loading never starts reviews or contacts a forge."""

import os
import tomllib
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, Self, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    PrivateAttr,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, PydanticBaseSettingsSource, SettingsConfigDict
from pydantic_settings.exceptions import SettingsError
from pydantic_settings.sources import InitSettingsSource

from diffbutler.domain.forge import PRQuery

NATIVE_PRESETS: tuple[Literal["codex", "claude"], ...] = ("codex", "claude")


class ConfigError(ValueError):
    """A user-facing configuration error with no input values or secrets."""


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class General(Section):
    workspace_root: Path = Field(default_factory=lambda: data_path() / "reviews")
    repository_root: Path = Field(default_factory=lambda: data_path() / "repos")
    repository_retention_days: int = Field(default=30, ge=0)
    snapshot_root: Path | None = None
    poll_interval_s: int | None = Field(default=None, gt=0)
    max_concurrent_reviews: int = Field(default=2, gt=0)
    check_for_updates: bool = True


def data_path() -> Path:
    return (
        Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local/share"))).expanduser()
        / "diffbutler"
    )


class Database(Section):
    url: str = Field(default_factory=lambda: f"sqlite+aiosqlite:///{data_path() / 'diffbutler.db'}")
    auto_migrate: bool = True


class Forge(Section):
    kind: Literal["github", "gitlab"]
    base_url: str
    token_env: str | None = Field(default=None, pattern=r"^[A-Za-z_][A-Za-z0-9_]*$")
    include_team_requests: bool = True
    login: str | None = None
    repositories: list[str] = Field(default_factory=list)

    @field_validator("repositories")
    @classmethod
    def valid_repositories(cls, values: list[str]) -> list[str]:
        for value in values:
            PRQuery(repository=value)
        return values


def supported_checkout(value: str) -> str:
    # Fail closed: a redacted, mediated source mode was documented but never implemented.
    if value == "mediated":
        raise ValueError(
            "mediated source preparation is not supported; native reviews always receive "
            "the full pinned Git checkout, so remove this setting"
        )
    return value


class Review(Section):
    default_reviewer: str | None = None
    findings_threshold: Literal["blocking", "important", "minor", "nit", "question"] = "minor"
    min_confidence: float = Field(default=0.5, ge=0, le=1)
    # Accepted for compatibility with existing configuration; no longer enforced.
    max_diff_bytes: int | None = Field(default=None, exclude=True)
    # Accepted for compatibility; native reviews receive the full pinned checkout.
    exclude_globs: list[str] | None = Field(default=None, exclude=True)
    mode: Literal["source_only"] = "source_only"
    checkout: Literal["worktree", "mediated"] = Field(default="worktree", exclude=True)
    prompt: Path | None = None

    @field_validator("checkout")
    @classmethod
    def supported_checkout(cls, value: str) -> str:
        return supported_checkout(value)


class Reviewer(Section):
    id: str = Field(min_length=1)
    kind: Literal["cli"] = "cli"
    command: list[str] = Field(min_length=1)
    preset: Literal["codex", "claude"] | None = None
    # Accepted for compatibility with existing configuration; no longer enforced.
    max_output_bytes: int | None = Field(default=None, exclude=True)
    timeout_s: int = Field(default=900, gt=0)
    parse: Literal["json_envelope", "jsonl_stream"] = "json_envelope"
    json_path: str | None = None
    stdin: Literal["prompt"] | None = None


class Attention(Section):
    blocking: int = 100
    important: int = 40
    age_pressure_per_day: int = 5
    size_penalty_per_100_lines: int = 2


class UI(Section):
    include_own_prs: bool = False
    include_assigned_prs: bool = False
    include_draft_prs: bool = False
    include_team_approved_prs: bool = False
    max_request_age_days: int = Field(default=30, ge=0, le=36500)
    browser_command: list[str] | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def known_columns(self) -> Self:
        from diffbutler.domain.dashboard import COLUMN_IDS

        if not self.columns or len(set(self.columns)) != len(self.columns):
            raise ValueError("ui.columns must be nonempty and unique")
        if any(column not in COLUMN_IDS for column in [*self.columns, self.sort_by]):
            raise ValueError("Unknown column; valid columns: " + ", ".join(COLUMN_IDS))
        return self

    @field_validator("bell_on")
    @classmethod
    def known_bell_states(cls, values: list[str]) -> list[str]:
        from diffbutler.domain.dashboard import BELL_STATES

        if any(value not in BELL_STATES for value in values):
            raise ValueError("Unknown state; valid states: " + ", ".join(BELL_STATES))
        return values

    columns: list[str] = Field(
        default_factory=lambda: [
            "number",
            "title",
            "author",
            "state",
        ]
    )
    sort_by: str = "state"
    sort_desc: bool = True
    preview_pane: bool = True
    bell_on: list[str] = Field(default_factory=lambda: ["check", "check+"])
    default_filter: Literal[
        "active", "requested", "following", "all", "triage", "posted", "snoozed", "history"
    ] = "active"
    attention: Attention = Field(default_factory=Attention)


class Repository(Section):
    enabled: bool = True
    path: Path | None = None
    default_reviewer: str | None = None
    prompt: Path | None = None
    # Accepted for compatibility; native reviews receive the full pinned checkout.
    checkout: Literal["worktree", "mediated"] | None = Field(default=None, exclude=True)
    git_transport: Literal["auto", "https", "ssh"] = "auto"

    @field_validator("checkout")
    @classmethod
    def supported_checkout(cls, value: str | None) -> str | None:
        return None if value is None else supported_checkout(value)


def repository_keys(repos: Mapping[str, object], repository: str) -> list[str]:
    """Existing keys naming a repository; keys are matched case-insensitively."""
    return [key for key in repos if key.lower() == repository.lower()]


class Settings(BaseSettings):
    _config_file: Path | None = PrivateAttr(default=None)
    model_config = SettingsConfigDict(
        env_prefix="DIFFBUTLER_", env_nested_delimiter="__", extra="forbid"
    )
    general: General = Field(default_factory=General)
    db: Database = Field(default_factory=Database)
    forges: list[Forge] = Field(default_factory=list[Forge])
    review: Review = Field(default_factory=Review)
    reviewers: list[Reviewer] = Field(default_factory=list[Reviewer])
    ui: UI = Field(default_factory=UI)
    keys: dict[str, list[str]] = Field(default_factory=lambda: {"open_in_browser": ["o", "ctrl+o"]})
    repos: dict[str, Repository] = Field(default_factory=dict)

    @field_validator("repos")
    @classmethod
    def canonical_repositories(cls, values: dict[str, Repository]) -> dict[str, Repository]:
        """Key repositories as stored PR identities are: case-insensitive, lowercase.

        Entries differing only in case are merged; disabling either disables the
        repository. A remembered git_transport from the lowercase key wins, since
        earlier releases wrote it there; other settings may not disagree.
        """
        merged: dict[str, Repository] = {}
        for key, repository in values.items():
            name = key.lower()
            existing = merged.get(name)
            if existing is None:
                merged[name] = repository
                continue
            update: dict[str, Any] = {}
            for field in repository.model_fields_set:
                value = getattr(repository, field)
                if field == "enabled":
                    update[field] = existing.enabled and value
                elif field not in existing.model_fields_set or getattr(existing, field) == value:
                    update[field] = value
                elif field == "git_transport":
                    if key == name:
                        update[field] = value
                else:
                    raise ValueError(f"repos entries for {name} conflict on {field}")
            merged[name] = existing.model_copy(update=update)
        return merged

    @property
    def config_file(self) -> Path | None:
        return self._config_file

    @config_file.setter
    def config_file(self, path: Path) -> None:
        self._config_file = path

    @property
    def effective_poll_interval_s(self) -> int:
        if self.general.poll_interval_s is not None:
            return self.general.poll_interval_s
        # One poll refreshes every account; retain the public cadence in mixed setups.
        authenticated = self.forges and all(forge.token_env is not None for forge in self.forges)
        return 60 if authenticated else 600

    @field_validator("keys", mode="before")
    @classmethod
    def key_lists(cls, value: object) -> object:
        if isinstance(value, dict):
            return {
                key: [keys] if isinstance(keys, str) else keys
                for key, keys in cast(dict[str, object], value).items()
            }
        return value

    @model_validator(mode="after")
    def reviewer_references(self) -> Self:
        ids = [reviewer.id for reviewer in self.reviewers]
        if len(ids) != len(set(ids)):
            raise ValueError("reviewers.id must be unique")
        for name in [
            self.review.default_reviewer,
            *(repo.default_reviewer for repo in self.repos.values()),
        ]:
            if name is not None and name not in ids:
                raise ValueError(
                    "review.default_reviewer / repos.default_reviewer "
                    "must name a configured reviewers.id"
                )
        return self


def validation_message(exc: ValidationError) -> str:
    return "; ".join(
        f"{'.'.join(map(str, error['loc'])) or 'config'}: {error['msg']}"
        for error in exc.errors(include_input=False)
    )


def validate_document(document: dict[str, Any]) -> None:
    """Validate file contents alone, ignoring environment overrides."""

    class FileSettings(Settings):
        @classmethod
        def settings_customise_sources(
            cls,
            settings_cls: type[BaseSettings],
            init_settings: PydanticBaseSettingsSource,
            env_settings: PydanticBaseSettingsSource,
            dotenv_settings: PydanticBaseSettingsSource,
            file_secret_settings: PydanticBaseSettingsSource,
        ) -> tuple[PydanticBaseSettingsSource, ...]:
            return (InitSettingsSource(settings_cls, document),)

    try:
        FileSettings()
    except ValidationError as exc:
        raise ConfigError(validation_message(exc)) from None


def config_path() -> Path:
    return (
        Path(os.environ.get("XDG_CONFIG_HOME", str(Path.home() / ".config"))).expanduser()
        / "diffbutler/config.toml"
    )


def load_settings(
    path: Path | None = None,
    *,
    repo: str | None = None,
    overrides: dict[str, Any] | None = None,
    missing_ok: bool = False,
) -> Settings:
    """CLI > environment > selected repo review options > TOML > defaults.

    Only the implicit default config may be missing unless startup opts in with
    missing_ok. No dotenv or repository code is loaded. Relative configured paths
    are relative to the config directory.
    """
    selected = (path or config_path()).expanduser().absolute()
    try:
        with selected.open("rb") as stream:
            document = tomllib.load(stream)
    except FileNotFoundError:
        if path is not None and not missing_ok:
            raise ConfigError("config: explicitly selected file does not exist") from None
        document = {}
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(
            f"config: invalid TOML at line {exc.lineno}, column {exc.colno}"
        ) from None
    except OSError:
        raise ConfigError("config: cannot read configuration file") from None

    repo_values: dict[str, Any] = {}
    repositories = document.get("repos", {})
    if repo is not None and isinstance(repositories, dict):
        # Repository keys are case-insensitive; conflicting entries fail validation below.
        selected_values: dict[str, Any] = {}
        for name, entry in cast(dict[str, Any], repositories).items():
            if name.lower() == repo.lower() and isinstance(entry, dict):
                selected_values.update(
                    (key, value)
                    for key, value in cast(dict[str, Any], entry).items()
                    if key in {"default_reviewer", "prompt", "checkout"}
                )
        if selected_values:
            repo_values = {"review": selected_values}

    class LoadedSettings(Settings):
        @classmethod
        def settings_customise_sources(
            cls,
            settings_cls: type[BaseSettings],
            init_settings: PydanticBaseSettingsSource,
            env_settings: PydanticBaseSettingsSource,
            dotenv_settings: PydanticBaseSettingsSource,
            file_secret_settings: PydanticBaseSettingsSource,
        ) -> tuple[PydanticBaseSettingsSource, ...]:
            return (
                init_settings,
                env_settings,
                InitSettingsSource(settings_cls, repo_values),
                InitSettingsSource(settings_cls, document),
            )

    try:
        result = LoadedSettings(**(overrides or {}))
        result.config_file = selected
    except ValidationError as exc:
        raise ConfigError(validation_message(exc)) from None
    except SettingsError:
        raise ConfigError(
            "environment: invalid DIFFBUTLER_* value; use JSON for lists and objects"
        ) from None

    def resolve(value: Path) -> Path:
        value = value.expanduser()
        return value if value.is_absolute() else selected.parent / value

    result.general.workspace_root = resolve(result.general.workspace_root)
    result.general.repository_root = resolve(result.general.repository_root)
    if result.general.snapshot_root is not None:
        result.general.snapshot_root = resolve(result.general.snapshot_root)
    if result.review.prompt is not None:
        result.review.prompt = resolve(result.review.prompt)
    for repository in result.repos.values():
        if repository.path is not None:
            repository.path = resolve(repository.path)
        if repository.prompt is not None:
            repository.prompt = resolve(repository.prompt)
    return result
