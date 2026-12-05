"""Configuration precedence, diagnostics, and source-only defaults."""

from pathlib import Path

import pytest

from diffbutler.config.editor import SECTIONS
from diffbutler.config.settings import ConfigError, Forge, Settings, config_path, load_settings


def test_defaults_do_not_need_a_config_or_forge(tmp_path: Path) -> None:
    settings = load_settings()
    assert settings.forges == settings.reviewers == []
    assert settings.review.mode == "source_only"
    assert settings.ui.include_own_prs is False
    assert settings.ui.include_assigned_prs is False
    assert settings.ui.include_draft_prs is False
    assert settings.ui.include_team_approved_prs is False
    assert settings.ui.max_request_age_days == 30
    assert settings.ui.columns[3] == settings.ui.sort_by == "state"
    assert settings.ui.sort_desc is True
    assert settings.db.url == f"sqlite+aiosqlite:///{tmp_path}/data/diffbutler/diffbutler.db"
    assert not (tmp_path / "data").exists()


@pytest.mark.parametrize(
    "setting",
    ["include_own_prs", "include_assigned_prs", "include_draft_prs", "include_team_approved_prs"],
)
def test_own_pr_visibility_environment_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setting: str
) -> None:
    path = tmp_path / "config.toml"
    path.write_text(f"[ui]\n{setting} = true\n")
    assert getattr(load_settings(path).ui, setting) is True
    monkeypatch.setenv(f"DIFFBUTLER_UI__{setting.upper()}", "false")
    assert getattr(load_settings(path).ui, setting) is False


def test_max_request_age_override_and_bounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    path.write_text("[ui]\nmax_request_age_days = 0\n")
    assert load_settings(path).ui.max_request_age_days == 0
    monkeypatch.setenv("DIFFBUTLER_UI__MAX_REQUEST_AGE_DAYS", "7")
    assert load_settings(path).ui.max_request_age_days == 7
    monkeypatch.delenv("DIFFBUTLER_UI__MAX_REQUEST_AGE_DAYS")
    for value in (-1, 36501):
        path.write_text(f"[ui]\nmax_request_age_days = {value}\n")
        with pytest.raises(ConfigError):
            load_settings(path)


@pytest.mark.parametrize(
    "tokens,expected",
    [
        ([], 600),
        ([None], 600),
        (["GITHUB_TOKEN"], 60),
        (["TOKEN_A", "TOKEN_B"], 60),
        (["GITHUB_TOKEN", None], 600),
    ],
)
def test_polling_defaults_follow_account_authentication(
    tokens: list[str | None], expected: int
) -> None:
    settings = Settings(
        forges=[
            Forge(kind="github", base_url="https://api.github.com", token_env=token, login="reader")
            for token in tokens
        ]
    )
    assert settings.effective_poll_interval_s == expected


def test_authenticated_polling_preserves_explicit_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    forge = '[[forges]]\nkind="github"\nbase_url="https://api.github.com"\ntoken_env="TOKEN"\n'
    path.write_text(forge)
    assert load_settings(path).effective_poll_interval_s == 60
    path.write_text(forge + "[general]\npoll_interval_s=600\n")
    assert load_settings(path).effective_poll_interval_s == 600
    monkeypatch.setenv("DIFFBUTLER_GENERAL__POLL_INTERVAL_S", "120")
    assert load_settings(path).effective_poll_interval_s == 120


def test_precedence_and_partial_nested_merge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "config.toml"
    path.write_text("""
[general]
poll_interval_s = 240
max_concurrent_reviews = 3
[review]
default_reviewer = "codex"
min_confidence = 0.7
[[reviewers]]
id = "codex"
command = ["codex"]
[[reviewers]]
id = "claude"
command = ["claude"]
[repos."acme/api"]
default_reviewer = "claude"
path = "sources"
""")
    assert load_settings(path).review.default_reviewer == "codex"
    assert load_settings(path, repo="acme/api").review.default_reviewer == "claude"
    monkeypatch.setenv("DIFFBUTLER_REVIEW__DEFAULT_REVIEWER", "codex")
    monkeypatch.setenv("DIFFBUTLER_GENERAL__POLL_INTERVAL_S", "300")
    settings = load_settings(path, repo="acme/api")
    assert settings.review.default_reviewer == "codex"
    assert settings.general.poll_interval_s == 300
    assert settings.general.max_concurrent_reviews == 3
    assert settings.review.min_confidence == 0.7
    assert settings.repos["acme/api"].path == tmp_path / "sources"
    assert (
        load_settings(
            path, repo="acme/api", overrides={"review": {"default_reviewer": "claude"}}
        ).review.default_reviewer
        == "claude"
    )


def test_xdg_config_is_loaded() -> None:
    path = config_path()
    path.parent.mkdir(parents=True)
    path.write_text("[general]\npoll_interval_s = 60\n")
    assert load_settings().general.poll_interval_s == 60


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ("[general]\npoll_interval_s = 0", "general.poll_interval_s"),
        ("[general]\nauto_review = true", "general.auto_review"),
        ('[review]\nmode = "execute"', "source_only"),
        ("[review]\nmin_confidence = 1.1", "review.min_confidence"),
        ('[review]\ndefault_reviewer = "missing"', "configured reviewers.id"),
        ('[[reviewers]]\nid="a"\ncommand=["a"]\n[[reviewers]]\nid="a"\ncommand=["b"]', "unique"),
        ('[db]\nurl = "SENSITIVE"\npassword = "SENSITIVE"', "db.password"),
        ('[db\nsecret = "SENSITIVE"', "invalid TOML"),
    ],
)
def test_bad_configuration_is_actionable_without_values(
    tmp_path: Path, document: str, message: str
) -> None:
    path = tmp_path / "bad.toml"
    path.write_text(document)
    with pytest.raises(ConfigError, match=message) as error:
        load_settings(path)
    assert "SENSITIVE" not in str(error.value)


def test_missing_explicit_file_is_an_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="does not exist"):
        load_settings(tmp_path / "absent.toml")


def test_invalid_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DIFFBUTLER_REVIEWERS", "secret-invalid-json")
    with pytest.raises(ConfigError, match="environment") as error:
        load_settings()
    assert "secret-invalid-json" not in str(error.value)


def test_documented_config_example_parses(tmp_path: Path) -> None:
    guide = (Path(__file__).parents[1] / "docs" / "configuration.md").read_text()
    example = guide.split("```toml\n")[1].split("```")[0]
    path = tmp_path / "example.toml"
    path.write_text(example)
    settings = load_settings(path, repo="acme/api")
    assert settings.repos["acme/api"].enabled is False


def test_dashboard_columns_and_single_key_binding(tmp_path: Path) -> None:
    path = tmp_path / "dashboard.toml"
    path.write_text(
        '[ui]\ncolumns=["title", "ci", "files"]\nsort_by="attention"\n[keys]\nresume_session="v"\n'
    )
    settings = load_settings(path)
    assert settings.keys["resume_session"] == ["v"]
    path.write_text('[ui]\ncolumns=["unknown"]\n')
    with pytest.raises(ConfigError, match="valid columns"):
        load_settings(path)


def test_legacy_byte_limits_load_without_affecting_serialized_settings(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        "[review]\nmax_diff_bytes = 1\n"
        '[[reviewers]]\nid = "codex"\ncommand = ["codex"]\nmax_output_bytes = 1\n'
    )
    settings = load_settings(path)
    assert "max_diff_bytes" not in settings.review.model_dump()
    assert "max_output_bytes" not in settings.reviewers[0].model_dump()


@pytest.mark.parametrize("table", ["[review]", '[repos."acme/api"]'])
def test_unimplemented_mediated_checkout_is_rejected(tmp_path: Path, table: str) -> None:
    # Ignoring it would send the full, unredacted checkout the user tried to withhold.
    path = tmp_path / "config.toml"
    path.write_text(f'{table}\ncheckout = "mediated"\n')
    with pytest.raises(ConfigError, match="mediated source preparation is not supported"):
        load_settings(path, repo="acme/api")


def test_legacy_source_settings_load_but_are_hidden_and_ignored(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        '[review]\ncheckout = "worktree"\nexclude_globs = ["secret/**"]\n'
        '[repos."acme/api"]\ncheckout = "worktree"\n'
    )
    settings = load_settings(path, repo="acme/api")
    assert {"checkout", "exclude_globs"}.isdisjoint(settings.review.model_dump())
    assert "checkout" not in settings.repos["acme/api"].model_dump()
    labels = {spec.label for section in SECTIONS for spec in section.fields}
    assert {"exclude_globs", "checkout"}.isdisjoint(labels)


def test_repository_keys_are_case_insensitive_and_fail_closed(tmp_path: Path) -> None:
    path = tmp_path / "config.toml"
    path.write_text(
        '[repos."Acme/API"]\nenabled = false\npath = "checkout"\ndefault_reviewer = "codex"\n'
        '[repos."acme/api"]\ngit_transport = "ssh"\n'
        '[[reviewers]]\nid = "codex"\ncommand = ["codex"]\n'
    )
    settings = load_settings(path, repo="acme/api")
    assert set(settings.repos) == {"acme/api"}
    repository = settings.repos["acme/api"]
    assert repository.enabled is False and repository.git_transport == "ssh"
    assert repository.path == tmp_path / "checkout"
    assert settings.review.default_reviewer == "codex"
    path.write_text('[repos."acme/api"]\npath = "a"\n[repos."ACME/api"]\npath = "b"\n')
    with pytest.raises(ConfigError, match="conflict on path"):
        load_settings(path)
