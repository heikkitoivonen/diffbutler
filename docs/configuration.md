# Configuration and local storage

Configuration loads through Pydantic Settings. Precedence is CLI overrides, environment,
the selected repository's review options, user TOML, then defaults. The repository section
is selected with `doctor --repo acme/api`; configuration is never read from repository code.
No dotenv file is loaded. Unknown TOML keys and invalid values are errors. Diagnostics
include keys and reasons without echoing input values or database credentials.

The default file is `$XDG_CONFIG_HOME/diffbutler/config.toml`, falling back to
`~/.config/diffbutler/config.toml`. `doctor --config FILE` chooses an explicit file.
An empty file is valid. No forge or reviewer is configured by default.

Run `diffbutler config` to show the file and its full path. If missing, the command
creates the parent directories and writes an editable default configuration first.
`diffbutler config --config FILE` does the same for a custom path, including one that
does not yet exist. Existing files are displayed without validation or rewriting,
so comments and invalid TOML remain available for inspection. The output is the
file's contents, not the effective configuration after environment overrides.
Generated defaults include commented setup examples; data paths remain unset so
they continue to follow `XDG_DATA_HOME`. This command does not initialize a database,
contact a forge, or launch an agent.

Use `diffbutler config --edit` to create the file if missing and open it in `$EDITOR`
instead of displaying its contents. This also accepts `--config FILE`. DiffButler
waits for the editor to exit and then prints the file path. Set `EDITOR` to an
editor command, such as `vim` or `code --wait`; quoted arguments are supported and
the command runs without a shell. An unset/empty `EDITOR`, launch failure, or
unsuccessful editor exit is reported as an error.

## Editing settings in the dashboard

Press `,` in the dashboard to open **Settings**. Its tabs cover every section of
the configuration file, including forges, reviewers, repositories, and key bindings.
Legacy settings that are accepted but ignored are not shown and stay unchanged.
Fields show what the file contains; an empty field shows its built-in default as a
placeholder. Clearing a field removes the value from the file so the default applies.
List values such as `ui.columns` or a reviewer's `command` are space-separated and use
shell-style quoting for items containing spaces; no shell runs. Enter `[]` for an empty
list, such as `forges.repositories = []`. Checkboxes, and choice lists
without a "not set" option, always hold a value; to remove one from the file so its
default applies, use `diffbutler config --edit`. Use **Add** and
**Remove** for entries. A new forge starts with `kind = "github"` and the public
GitHub API URL. The Keys tab lists the dashboard actions that can be rebound.

`Ctrl+S` validates and saves, then returns to the dashboard. Invalid values are
reported without writing the file. `Escape` closes Settings; with unsaved changes,
it asks you to press `Escape` again to discard them. Saving writes only the values you
changed, preserving comments and unrelated settings. It uses the same lock as the
remembered [Git transport](#repository-git-transport) and re-reads the file first, so
changes saved elsewhere in the meantime are kept. If a value you edited also changed
in the file since Settings opened, nothing is saved; close Settings and reopen it to
see the current values. For forges and reviewers, any change to that list in the file
counts as a conflict with your edits to it. If the file cannot be loaded, fix it with `diffbutler config --edit`.

Saved settings apply without restarting. The dashboard immediately uses new columns,
preview pane, bell states, browser command, key bindings, reviewer choices, and poll interval. Other operations read the configuration when they start, so the next sync,
review, or cleanup uses the new values; a review already running keeps its settings.
`ui.default_filter` selects the view at the next start. `ui.sort_by` and `ui.sort_desc`
set the sort used at the next start when no sort was chosen in the dashboard; removing
the current sort column from `ui.columns` returns to them immediately. Changing `db.url` or a managed
storage root does not move existing data, and the next operation uses the new location.
Change these while no review is running.

Settings edits the file, not the effective configuration. A field or tab overridden by a
`DIFFBUTLER_*` environment variable is marked; saving it changes only the file, and
the environment value still applies. Opening or saving Settings never starts a review
or contacts a forge.

## Single instance

DiffButler permits one running command or dashboard per `XDG_DATA_HOME`, including
commands using custom configuration files. A second invocation fails immediately
with the owner's PID when available, before changing logs or application data.
Top-level `--help` and `--version` remain available.

The owner-only `$XDG_DATA_HOME/.diffbutler-instance.lock` (default
`~/.local/share/.diffbutler-instance.lock`) records the PID and holds an OS advisory
lock for the entire command, including an attached foreground session. The OS
releases the lock when the process exits or crashes. A leftover PID does not block
startup, and PID reuse is not used to determine ownership. The file stays in place
on exit and through reset; deleting a held lock file would allow two owners.
Processes with different data homes must not share custom database or resource paths.

This guard does not establish that orphaned Git or agent processes have stopped.
Git lock files are not automatically deleted, and neither are SQLite journals or
existing resource/session locks. Before removing a Git lock, identify its path using
[`--log-level debug`](github.md#debugging-source-preparation) and verify that its owner
has exited. Close any surviving agents before resetting after a crash. Older versions
without the instance guard must also be closed before starting this version or resetting.

## First-run setup

To start over, close running DiffButler sessions and run `diffbutler reset`.
It prints and removes both `$XDG_CONFIG_HOME/diffbutler` (default
`~/.config/diffbutler`) and `$XDG_DATA_HOME/diffbutler` (default
`~/.local/share/diffbutler`), including configs, databases, history, and session
files. Confirmation defaults to **No**; `diffbutler reset --force` skips it.
Missing directories are harmless, and invalid configuration does not block reset.
Custom paths outside these directories are preserved. Symbolic links are removed
without deleting their targets.

Starting the live dashboard (`diffbutler` in a terminal or `diffbutler dashboard`)
with no configured forge runs setup before rendering. It inspects local Git metadata
without fetching. A GitHub `origin` remote supplies the forge and `owner/repo`; without
`origin`, all remotes must agree. HTTPS and SSH remote forms are supported, and running
from a repository subdirectory saves the Git root as its local source path. Credentials
embedded in remote URLs are never saved. Ambiguous or missing information prompts for
the forge and repository; unknown hosts require confirmation as GitHub Enterprise.
GitLab is not implemented. Existing forge configurations skip setup.
When a local repository is detected, setup asks whether to monitor just `owner/repo`
(the default) or all repositories owned by that account (`owner/*`). The local checkout
path is saved only for the detected repository, regardless of the monitoring choice.

Prepare authentication before launching: prefer
`export GITHUB_TOKEN="$(gh auth token)"` with an existing `gh` login, or create a
[fine-grained token](https://github.com/settings/personal-access-tokens) with
**Pull requests: Read-only** permission for the selected repositories. The
[authentication guide](github.md#authentication-options) covers host/account options,
Git transport, and the anonymous fallback, which is not recommended because of its
low API quota.

Setup checks repository visibility with an anonymous API request. For public repositories,
choose `token` (recommended and the default) or explicitly choose `anonymous`.
With token access, setup tries to detect your GitHub username from the selected token.
If detection fails or you choose anonymous access, setup asks for your username,
defaulting to the owner part of `owner/repo`. For an organization-owned repository,
replace that fallback default with your personal username.
Anonymous access omits `token_env`, saves `login`, and monitors only direct requests
without resolving any token. Public-repository setup disables team-request discovery
in either mode.

For token access, including private or anonymously inaccessible repositories, setup asks for the token's
**environment variable name**, defaulting to `GITHUB_TOKEN`. Set that variable before
launching DiffButler. Setup validates the token's account against the chosen username,
repository access, and pull-request read permission. An unset variable, invalid token,
account mismatch, or inaccessible repository exits with an error before configuration
is saved. Rate-limit/network errors also abort setup; they are not treated as evidence
that a repository is private. Only the variable name is saved, never its value.
Existing anonymous configurations stay anonymous until you add `token_env = "GITHUB_TOKEN"`
to their `[[forges]]` entry. For a minimal fine-grained token, also set
`include_team_requests = false`; private-repository setup otherwise enables team discovery.

The selected forge gets `repositories = ["owner/repo"]` or `repositories = ["owner/*"]`,
which limits both direct and team review-request discovery and the dashboard's
**Monitor all PRs** mode. Exact entries monitor only that repository; `owner/*`
monitors all accessible repositories owned by that account, including new repositories.
You can mix exact entries and owner wildcards, for example
`repositories = ["heikkitoivonen/*", "other/project"]`. Only a whole repository-name
wildcard is supported; partial names and wildcard owners are invalid.
An empty list (the default for manually configured forges) searches review requests
across accessible repositories. Wildcards do not grant additional repository access;
fine-grained tokens must cover the repositories you want to monitor.
Explicitly followed PRs continue to be monitored independently of this request filter.
The chosen repository's existing AI opt-in and review settings are preserved.

Setup saves to the default config or the dashboard's `--config FILE`, creating it if
missing and preserving unrelated settings/comments. It does not save environment
overrides or prompt for token values. Existing authenticated configurations continue
to support an environment token or `gh` login. No AI review starts automatically. Offline dashboards,
help/version, and other CLI commands do not run setup. Without an interactive terminal,
incomplete detection reports an error rather than prompting. Cancelled prompts do not
save partial setup.

When creating a new config, setup detects Codex and Claude in `PATH` and silently
configures every detected agent. It asks only for the default reviewer, even when
just one is found. Agents that are absent get commented-out `[[reviewers]]` entries
that you can enable after installation. If neither is found, setup asks for an agent
and its executable name or full path. Detection never launches either agent. Existing
configurations keep their reviewer entries and commands.

For GitHub configuration and doctor authentication checks, see the
[GitHub adapter guide](github.md). `doctor --offline` skips forge checks and credential
resolution while retaining local configuration, database, and path checks.

```toml
[general]
# Minimum: 60 seconds with authenticated accounts, 600 with any public account.
# poll_interval_s = 600 # Override the minimum; low quota slows polling.
max_concurrent_reviews = 2
check_for_updates = true # Ask PyPI for a newer release at dashboard startup and daily.
# Shared Git objects persist across reviews; active session commits remain pinned.
# repository_root = "~/.local/share/diffbutler/repos"
# repository_retention_days = 30
# Optional disposable source snapshots; keep workspace_root persistent.
# snapshot_root = "/tmp/diffbutler-snapshots-yourname"

[db]
auto_migrate = true
# Omit url to use $XDG_DATA_HOME/diffbutler/diffbutler.db
# (default ~/.local/share/diffbutler/diffbutler.db).
# url = "sqlite+aiosqlite:///~/my-data/diffbutler.db"

[review]
mode = "source_only"
findings_threshold = "minor"
min_confidence = 0.5

[repos."acme/api"]
enabled = false
path = "~/src/acme/api"
```

These settings configure manual sync, dashboard polling, and explicit native reviews. `enabled` is
repository AI opt-in metadata, not a trigger to start anything.
See [native review storage](native-reviews.md) for shared repositories, temporary snapshot
recovery, and retention. Configuration supports CLI reviewers only. Reviewer IDs must be unique and
`default_reviewer` must name a configured reviewer. Repo `default_reviewer` and `prompt`
override the global review section when that repository is selected.
Native reviews always give the agent the full pinned Git checkout, without
redaction or path exclusion. Legacy `review.exclude_globs` and `checkout = "worktree"`
settings are accepted but ignored; `checkout = "mediated"` is rejected because that
mode was never implemented for native reviews.
Managed storage, repository, and prompt paths expand `~`; relative paths resolve beside the config file.
Relative SQLite URL paths resolve against the process working directory.

Environment variables use `DIFFBUTLER_` and `__` between nested keys:

```sh
DIFFBUTLER_GENERAL__POLL_INTERVAL_S=300 uv run diffbutler doctor
DIFFBUTLER_DB__AUTO_MIGRATE=false uv run diffbutler doctor
DIFFBUTLER_GENERAL__CHECK_FOR_UPDATES=false uv run diffbutler dashboard
uv run diffbutler doctor --db-url sqlite+aiosqlite:////tmp/diffbutler.db
```

Lists/objects use JSON environment values. `--db-url` overrides the environment;
`--no-migrate` overrides `db.auto_migrate` to false. Configuration loading itself creates
no files and performs no forge, subprocess, or model operations.

## Repository Git transport

Set a preferred transport per repository:

```toml
[repos."acme/api"]
git_transport = "ssh" # auto | https | ssh
```

`auto` (the default) tries HTTPS first, then SSH. A saved `ssh` or `https`
preference is tried first, with the other transport as fallback. After a successful
fetch, DiffButler remembers the working transport in the selected configuration
file, including when using `--config FILE`. Subsequent reviews and restarts reuse
it. Local source reads and failed fetches do not change the preference.
Comments and unrelated settings are preserved. If the file cannot be saved, the
review continues and a diagnostic is logged; the preference remains in memory.
Use `auto` to reset the order to HTTPS first. Authentication still uses your
existing Git credential helpers or SSH configuration and agent.

## Database initialization

DiffButler supports persistent local SQLite files through `sqlite+aiosqlite`. PostgreSQL/MySQL
drivers, remote URLs, SQLite URI query options, and in-memory databases are not supported
yet. Connections enable foreign keys, WAL journaling, and a five-second busy timeout.

Doctor applies packaged Alembic migrations by default. The initial revision creates
`account`, `repository`, `pull_request`, `review_task`, and `cleanup_job`, including a
stable local account and per-account review-cycle identity. Revision `0002` adds
`forge_account` (API instance/login mapping and optimistic sync generation),
`pr_monitor` (following, request provenance, per-account PR snapshot and activity
watermarks), and the task's completion SHA. Known older revisions upgrade with a
backup; the shipped `0001` is unchanged.

Discovery/follow persist pending attention. Observed completion retains cycle history
and atomically schedules a cleanup job. Monitor state survives completed cycles and
request removal. Completion cleanup and the [offline history interface](dashboard.md) are implemented. Revision `0003`
adds session identity and analysis-attempt tables, including task/reviewer
foreign-key consistency and unique analysis-key/attempt pairs. No sessions or runs
are created by queue sync. Revision `0004` adds durable worker claims for the internal
[explicit scheduling service](review-scheduling.md). Revision `0005` adds a per-run
`review_result` record for orientation/all findings, parse diagnostics, and threshold
selection; raw output remains on `ai_run`. Native execution, foreground ownership, and cleanup are described in the
[native review guide](native-reviews.md); per-finding disposition and posting tables are deferred.
HTTP response validators remain in memory; restart reads are unconditional.

Existing databases receive a consistent SQLite backup before a pending migration.
Backups are written with `VACUUM INTO`: they include committed WAL contents but not
free pages, are owner-only (`0600`), and live beside the database as
`DATABASE.TIMESTAMP.UNIQUE_ID.bak`. Backup failure stops migration. An already-current
database is not backed up again. Startup migrations serialize with a SQLite write lock;
unknown revisions and unversioned tables are rejected rather than adopted or overwritten.
Backups are retained for the user to manage; they may contain the same private data as
the database and must not be committed.

The database holds private PR content and captured agent output, so DiffButler creates
its directory owner-only (`0700`) and the database file owner-only (`0600`); SQLite gives
its WAL sidecars the same mode. Existing database files owned by the user are tightened to
owner-only when opened. Connections enable `secure_delete`, so content removed by cleanup
is overwritten rather than left in free pages. After each successful cleanup DiffButler
also asks SQLite to truncate the WAL; another open reader can delay that until a later
checkpoint. Databases created before this behavior are rewritten once with `VACUUM` and
checkpointed on the first auto-migrating start that is not blocked by another reader,
then marked with `PRAGMA user_version`.

With `db.auto_migrate = false` or `doctor --no-migrate`, a missing database or stale
schema fails without applying migrations. This is a schema check, not a filesystem
read-only mode: connections still configure SQLite pragmas and can create WAL sidecars.
The migration round-trip and model/schema comparison tests run offline against SQLite.
Other database backends and their CI matrix remain deferred.

Revision `0006` retains [anchor validation outcomes](diff-anchors.md) independently
of model findings; older results remain explicitly unvalidated.

Revision `0007` adds durable [foreground leases and cleanup claims](session-lifecycle.md).

Revision `0008` retains claim-protected launch intent and host/boot identities for recovery.


Revision `0009` adds retained forge receipts, per-cycle PR snapshots, refresh-pending
status and persistent UI preferences. See [dashboard operation](dashboard.md).

Revision `0010` adds durable review failure and invalidation reasons on `ai_run`.
Revision `0011` adds per-PR visibility overrides for explicit review selections.

PRs explicitly selected with `R` bypass the following visibility settings while active.
The override is saved per PR and does not change these defaults.

`ui.include_own_prs` defaults to `false`, hiding PRs authored by the reviewing account
from dashboard and CLI local queue views, regardless of direct/team requests or
monitoring scope. Set it to `true` to include them (for example, agent-created PRs
using your account), or use `DIFFBUTLER_UI__INCLUDE_OWN_PRS=true`. History and
accessible-PR search remain available. Saved state is preserved when toggling it.

`ui.include_assigned_prs` defaults to `false`, hiding PRs assigned to the reviewing
account from the same local queue views, even with direct or team review requests.
Set it to `true` or use `DIFFBUTLER_UI__INCLUDE_ASSIGNED_PRS=true` to include them.
Matching ignores letter case. This setting is independent of `include_own_prs`;
both must be enabled for a PR you authored and are assigned to unless you select it
with `R`. Assignees are saved
on forge refresh; older cached PRs need a successful refresh before this filter applies.
History, accessible-PR search, monitoring, and saved review state are preserved.

`ui.include_draft_prs` defaults to `false`, hiding draft PRs from the same local queue
views, whether they arrive by direct or team review request, all-PR monitoring, or
following. Set it to `true` or use `DIFFBUTLER_UI__INCLUDE_DRAFT_PRS=true` to include
them. Draft status is saved on each successful forge refresh, so a PR converted to draft is hidden
and reappears once it is marked ready for review. This setting is independent of the
other two. History, accessible-PR search, monitoring, and saved review state are preserved.

`ui.include_team_approved_prs` defaults to `false`, hiding a pending PR from the same
local queue views when you were requested only through teams and, for each of those
teams, a member other than you approved the PR after the team's latest request. The
approval must still be that member's latest approving, changes-requested, or dismissed
review. A direct request to you, past or current, keeps the PR visible, as does queuing
or running an AI review or any state other than pending. A new request to the team
brings the PR back. Membership is checked on GitHub for each such approver and
requested team; a failed check counts as not a member, so it never hides a PR. Set it
to `true` or use `DIFFBUTLER_UI__INCLUDE_TEAM_APPROVED_PRS=true` to include these PRs.
Requests and approvals come from forge activity saved on refresh, so a PR whose
activity has not yet been fetched since upgrading stays visible.
History, accessible-PR search, monitoring, and saved review state are preserved.

`ui.max_request_age_days` defaults to `0`, which shows all requests. Set it to a
number of days, or use `DIFFBUTLER_UI__MAX_REQUEST_AGE_DAYS`, to hide a pending PR from
the same local queue views when the newest review request addressed to you or one of
your teams is older than that many days. A PR stays visible once you act on it:
queuing or running an AI review, any state other than pending, or a review you
submitted on the forge after that request. A PR with no recorded request, such as one you only follow or monitor,
is unaffected. A new review request brings the PR back. Values above `36500` are
rejected. Request times come from forge activity saved on refresh, so a PR whose
activity has not yet been fetched stays visible. History, accessible-PR search,
monitoring, and saved review state are preserved.

`ui.columns` and `ui.sort_by` accept the registered IDs listed in SPEC §10.2;
unknown IDs fail validation. `ui.sort_by` defaults to `state`, the fourth default
column. `ui.browser_command` accepts an argv list, for example `["firefox", "--new-tab"]`;
the UI appends the PR URL without a shell. `ui.bell_on` lists the states that ring
the terminal bell, from `pending`, `approve`, `check`, and `check+` (default
`["check", "check+"]`; `[]` for none); see the [dashboard guide](dashboard.md). The dashboard
persists interactive sort and AI-dispatch pause choices in SQLite. It supports active,
requested, following, triage, posted/waiting, and history presets; `all` opens accessible
PR search. The future snoozed preset is not yet a separate dashboard view.

The dashboard's `A` switch enables monitoring all open PRs in configured repositories.
This preference is stored in the local database, not the TOML file, and survives restarts.
Every forge needs a nonempty `repositories` list to enable it. The default is review-request
discovery only. Existing followed PRs continue to be monitored when it is disabled.

Each Git read that prepares a review (tree listing, diff, or source object) is limited
to 128 MiB of output, about 1.3 million tree entries, so a compact PR tree that expands
to millions of paths fails the review instead of exhausting memory. There are no other
byte limits on snapshots, prompts, or captured reviewer output, and the limit is not
configurable: legacy `review.max_diff_bytes` and `reviewers.max_output_bytes` settings
are accepted but ignored. Reviewer timeouts still apply; the selected agent and model
retain their own context limits.
