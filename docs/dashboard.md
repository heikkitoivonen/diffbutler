# Dashboard, reconciliation, and history

Run `diffbutler dashboard` (or `diffbutler` in an interactive terminal). The dashboard
uses the same async core as the CLI. `--config FILE` selects configuration;
`--offline` loads local records without starting periodic forge sync. Explicit remote
search, refresh, and native session actions still do their requested I/O.

The dashboard defaults to `ansi-light` when the terminal reports a light background,
and `ansi-dark` otherwise. It queries the background at startup, falling back to
the terminal's `COLORFGBG` environment variable when available. If neither provides
a usable color, it uses `ansi-dark`. Use the command palette's Theme command to
select a different theme for the current session. The palette's Keys
command opens keyboard help; press Escape to close that panel.

The dashboard asks PyPI for the latest DiffButler release when it starts and every
24 hours while it runs. A newer release shows as `↑ 0.9.0` at the right of the title
bar, and the status line announces each newly found version once. The request fetches only the public
project metadata from `pypi.org`; it sends no configuration, PR, or account data.
`--offline` skips these automatic checks. Set `check_for_updates = false` in
`[general]` or `DIFFBUTLER_GENERAL__CHECK_FOR_UPDATES=false` to turn them off.
`Ctrl+U` checks on request either way and reports the result in the status line.

The dashboard rings the terminal bell when a PR in the current view enters `check`
or `check+`. Set `bell_on` in `[ui]` to the states that should ring, from `pending`,
`approve`, `check`, and `check+`; `bell_on = []` turns the bell off. In Settings
(`,`), edit `bell_on` on the Interface tab: enter states separated by spaces, or `[]`
for no bell. Adding `pending` rings for new review requests. A refresh rings once
however many PRs changed. PRs shown when the dashboard starts or when you change the
view or filter do not ring, and the history view never does. A state you choose yourself does not ring
either: `a` choosing `approve`, `Ctrl+C` returning a PR to `pending`, or `b` and `R`
adding a PR as `pending`. While an agent session or another screen covers the
dashboard, it rings when you return. Your terminal decides whether the bell makes a
sound, flashes, or does nothing.

Press `,` to view and edit all settings while the dashboard runs. Saved changes apply
without restarting; see [editing settings](configuration.md#editing-settings-in-the-dashboard).

The managed native presets support **Codex CLI or Claude Code on Linux and macOS**
without version checks.
[Native review setup and limitations](native-reviews.md) apply unchanged. Every AI
run requires an explicit review action. Discovery, periodic sync, new commits,
renewed requests, and returning from a session never request another run.

## Working through the queue

PRs authored by the reviewing account are hidden from all local queue views by
default, even with direct or team review requests, following, or all-PR monitoring.
Author matching ignores letter case and uses each row's forge account.
To review PRs created by an agent using your account, set this in your configuration:

```toml
[ui]
include_own_prs = true
```

This also applies to CLI local queue listings. The setting only changes visibility;
saved review state and monitoring are retained. History and accessible-PR search
continue to include your PRs. Following a search result does not override this setting;
explicitly selecting a PR with `R` does.

PRs assigned to the reviewing account are also hidden by default, even with direct
or team review requests. Set `include_assigned_prs = true` in `[ui]` to include them.
This independent filter uses the same case-insensitive, per-account matching and
applies to all dashboard and CLI local queue views unless the PR was explicitly
selected with `R`. Otherwise, both settings must be enabled
for PRs you authored and are assigned to. Existing saved PRs gain assignee data on
the next successful forge refresh; history and accessible-PR search are unaffected.

Draft PRs are hidden by default too, whether requested, monitored, or followed. Set
`include_draft_prs = true` in `[ui]` to include them. A PR converted to draft leaves
the queue views on the next refresh and returns when it is marked ready for review;
selecting it with `R` shows it while it is active.

Pending PRs requested from you only through teams are hidden once a member of each of
those teams has approved them, unless you have started an AI review. A direct request
to you keeps the PR visible, and a new request to the team brings it back. Set
`include_team_approved_prs = true` in `[ui]` to include them; selecting a PR with `R`
shows it while it is active.

Set `max_request_age_days` in `[ui]` to also hide pending PRs whose newest review
request to you or your team is older than that many days, unless you have started an
AI review or submitted a review on the forge since that request. A new request brings
the PR back. The default `0` shows all requests. Selecting a PR with `R` shows it while
it is active.

The default columns are PR, Title, Author, and State.
The selected PR's repository, AI status, findings count, and age appear in the preview
and full details. Age is the time since the PR was created, shown in hours. Headers use
Title Case; the `number` column is labeled PR. To apply this layout to an existing
configuration with explicit `ui.columns`, set:

```toml
[ui]
columns = ["number", "title", "author", "state"]
```

State labels are `pending` (awaiting AI review), `queued`, `running`, `approve`
(awaiting human review), `check` (review needs inspection), `check+` (merged while it
showed `check`), `author` (awaiting author changes), `done` (completed cycle), and
`done+` (new commits after your approval).
The `approve` and `check` labels indicate the next human step; they do not trigger
publication or approval.
The default state sort lists `running`, `queued`, `pending`, `done`, `check+`, `check`,
`approve`, then `author`; `S` reverses it. `done+` rows sort last, as described below.
A trailing `-` marks a pending forge refresh (for example, `check -`).

Keyboard actions acknowledge work immediately and perform I/O in background workers,
so a slow fetch, cleanup, or local read does not hold up subsequent commands.
Pressing `r` immediately shows `queued`; the request is recorded before cleanup or
repository preparation waits for shared resources. It starts when dispatch is enabled
and capacity is available. Repeated starts for the same PR are ignored while its
dashboard action is active; `Ctrl+C` cancels it, including while queued. If starting
fails, the dashboard shows the error and returns to the recorded state.
Routine repository retention skips a busy cache and retries on a later cleanup pass.

When an approved, still-open PR receives new commits, it reappears as `done+`.
These rows sort after all other visible PRs, regardless of sort column or direction,
and stay `done+` across further pushes and refreshes. The completed approval cycle
remains in history. No AI run starts automatically; press `r` to review the new
changes, `o` to read it in the browser, or `a` to choose `approve`. A renewed review
request returns any open PR to `pending`, including when new commits arrive in the
same refresh.
A new approval, closure, or merge completes it.

When a PR is merged while it shows `check`, it becomes `check+` instead of completing, so
findings that still need follow-up work stay on the board and in the triage view. Its
saved session and workspace are kept: `c` or `Space` resumes the conversation, and `m`
completes the cycle with completion reason `merged` and schedules cleanup. `a`, `w`, and
`r` refuse a merged PR. If a refresh observes a review with comments or requested changes
that you submitted on its head, the cycle also completes as `merged`. A PR closed
without merging still completes from any state.

At widths of 80 terminal columns or more, the PR table fits the available width
and hides its scrollbars; keyboard navigation still reaches every row. Smaller
windows can show scrollbars. Author names show at most 15 characters plus an
ellipsis, and titles use the remaining width with an ellipsis when needed.
The details preview occupies four rows, leaving the remaining space for the PR table.
Long lines wrap without a horizontal scrollbar; scroll vertically to read more details.

| Key | Action |
|---|---|
| `space` | Start review, discuss findings, or open the PR according to its state |
| `r` | Request a background native review of the selected active PR |
| `R` | Enter a PR link or number to review; choose a repository if ambiguous |
| `n` | Change the current AI reviewer globally for subsequent runs |
| `c` | Resume the exact saved conversation in the same terminal |
| `o` / `ctrl+o` | Open the PR in the browser without changing its state |
| `a` | Choose ready to approve (`approve`) |
| `w` | Choose pending author changes |
| `m` | Record your completed approval locally and dispatch cleanup |
| `k` | Stop the selected PR's review, reset its local tracking, and dispatch cleanup |
| `H` | Hide the selected PR until you are requested directly or select it with `R` |
| `enter` | Full orientation, findings, run/session identities, receipts, and cleanup |
| `D` | Inspect the last run's pinned diff from the configured local repository |
| `L` | Inspect captured run output, or its deleted/unavailable indication |
| `h` | Toggle offline completed-cycle history |
| `t` | Show review statistics from locally observed activity |
| `C` | Retry due cleanup jobs, respecting persisted backoff |
| `A` | Toggle monitoring all open PRs in configured repositories; saved across restarts |
| `b` | Search accessible open PRs; select one with Enter to follow it |
| `ctrl+r` | Refresh forge evidence now |
| `ctrl+u` | Check PyPI for a newer DiffButler release now |
| `/` | Filter the local queue by repository, number, title, or author |
| `f` | Cycle active, requested, following, triage, waiting/posted, and history views |
| `s` / `S` | Cycle displayed sort columns / reverse direction |
| `1`–`9`, header click | Sort by a displayed column |
| `P` | Persistently pause/resume AI dispatch; current runs finish and polling continues |
| `ctrl+c` | Cancel the selected active review; live ownership lasts until exit |
| `y` | Copy the PR URL using terminal clipboard support |
| `?` / `q` | Help / quit and settle reviews launched by this dashboard |

For `check` and `author` PRs, `space` and the **Discuss findings** button resume
the saved agent conversation, just like `c`. Resuming does not itself change the
review state; returning from the session reconciles any new forge activity.

At startup, the top message area shows `Current AI reviewer: <name> - n to change`.
The next status message replaces it; queue refreshes do not restore it.
Press `n` to cycle configured Codex/Claude reviewers in configuration order, starting
from the global default (or the first native reviewer if no native default is set).
The selection applies to every PR, overriding repository reviewer defaults, and lasts
until the dashboard closes; configuration defaults are unchanged. It also works in
empty and history views. Cycling does not start a review or change a running review.
Press `r` (or `space` for a pending PR) to start the current reviewer. `c` still resumes
the saved conversation from the latest run, regardless of the current selection.
A new run replaces the current review details, including when switching reviewers;
earlier results remain in full details and history. Configure multiple `[[reviewers]]`
entries to choose between agents; with one entry, `n` explains that another native
reviewer must be configured to switch.

Accessible-PR search is paginated (`n`); `f` in that screen chooses the next configured
forge. Following a result does not start AI. Return to the queue and press `r`.
The CLI also supports repository/author/state search filters through `ls --view all`.

Press `R` to request a review of a PR by its HTTPS link or positive number (with an
optional `#`). A link must belong to a configured forge and can name a repository
outside your monitoring scope. Numbers are checked against every configured forge's
`repositories` list, including owner wildcards, regardless of the current queue view
or all-PR monitoring switch. Wildcards enumerate accessible repositories and check
the number directly in each, avoiding GitHub's PR search limits. A full link is faster
for owners with many repositories; when checking every repository would use too much
rate limit or take longer than the lookup allows, the dialog asks for one
([details](github.md#configure-and-check-an-account)). Only accessible, open PRs
qualify. If several repositories match, select the intended repository and press Enter; the account and forge are
shown too. Lookup and validation errors appear in the dialog and allow retry;
lookups time out after 60 seconds with guidance to retry or use the full link.
Failed or incomplete lookups must be retried rather than treating partial results
as unambiguous. Escape cancels without starting a review.
Submitting a unique match or choosing a repository validates and saves that PR,
closes the dialog, switches to the active queue, and selects the PR before requesting
a review with the current reviewer. The usual queue, pause, and cancellation controls
apply. If AI review fails, the PR stays visible with the error available in the dashboard.
Explicitly selected active PRs bypass author, assignee, request membership, queue-view,
and text filters, even when you are the author, assignee, and requested reviewer.
This per-PR override survives refreshes and restarts; it does not change your global
settings or request membership. Completion still removes the task from the active
queue, and resetting the PR removes its override along with local tracking.
If that open PR's previous review cycle is complete, this explicit request starts
a fresh cycle and retains the completed cycle and its cleanup in history.

The preview and full details show the saved Markdown review drafts. Each issue
includes a copyable comment for human evaluation. Native reviews show “Read review
drafts” instead of an inferred finding count.
A successful review moves from `running` to `approve` only when its first nonblank
line is exactly `Review outcome: no_findings`, with no other outcome lines.
All other successful Markdown reviews move to `check`, including findings,
inconclusive reviews, and missing or unrecognized outcomes. If the agent exits
normally but DiffButler cannot parse its output, the task also moves to `check`.
The attempt retains its failed status and diagnostic; inspect the saved conversation
with `c` when available, or captured output with `L`. Nonzero exits and execution
failures return to `pending`. Press `a` after checking the review to choose `approve`,
or `w` to wait for author changes. Existing saved review states are unchanged. Severity
and confidence thresholds filter only legacy structured findings; any reported finding
keeps a newly completed structured review in `check`. Full details
retain all findings. Analyzed and current SHAs are shown separately. Table cell updates preserve
selection; changed ordering preserves selection by task identity where possible.
Forge and model text is displayed literally, with terminal control characters removed.

`o` only opens the PR: it changes neither the task state nor the selected row. If a
refresh of the same view removes the selected PR, for example after your approval on
GitHub is detected, the cursor moves to a neighbouring row; the next `a`, `w`, `m`,
`k`, `H`, or `r` then only reports the move, and pressing it again acts on the new row.
Moving the cursor yourself first skips that extra press. A browser failure shows a
copyable URL. SSH or a missing graphical browser environment uses the same
URL/clipboard fallback. Local macOS sessions use the default browser without requiring
Linux display variables. The optional `ui.browser_command` is an **argv list**; the URL
is appended as one argument, with no shell interpolation.

`a` records your choice of `approve` and its time, and marks any queued or running AI
review of the PR cancelled, as `w` does when choosing `author`. Neither submits
anything to the forge.

`m` is a local completion record, not a forge approval submission. Approval on GitHub
remains the human's browser action. Completed rows disappear immediately; cleanup
may remain pending while a foreground or background owner is still alive.

Use `k` to recover a PR from a failed or stuck review. It cancels queued work, stops
the selected PR's review launched by this dashboard, and removes its request membership
and followed-PR tracking. Owned workspaces, snapshots, captured output, and repository
pins are cleaned up after the review exits. Other PRs and user-owned repositories and
agent history are preserved. The old cycle remains in History with reason `local_reset`;
this does not record an approval or write to the forge.

The PR disappears from the queue. The next forge refresh brings it back as a fresh
cycle if it is still awaiting your review (or included in all-PR monitoring). A PR
that was only followed stays absent until you follow it again. No AI review starts
automatically. `k` does nothing in History. Cleanup failures remain available for
retry with `C`; ownership left by an earlier crashed instance still defers deletion
until process exit can be established, as described in the
[session lifecycle guide](session-lifecycle.md).

Use `H` to hide a PR you have nothing to do with, such as one requested only from
your team. It stops the PR's review and cleans up like `k`, and the cycle remains in
History with reason `local_hidden`. Unlike `k`, the hide is remembered: refreshes keep
the PR hidden through new commits, team review requests, and all-PR monitoring. It
returns as a fresh `pending` cycle when someone newly requests your review directly
rather than through a team, or when you select it with `R`. No AI review starts
automatically. `H` does nothing in History.

## Return reconciliation

Entering a native session records a durable refresh-pending flag and resumes the saved
conversation without sending a prompt. The human enters questions or explicit posting
instructions inside that session. Foreground Codex uses
its configured sandbox with on-request approvals; Claude uses default tools with auto permissions.
DiffButler does not execute or retry any posting operation.

On verified foreground exit, the core refreshes that PR using its configured account
and reads paginated request events, submitted reviews, inline comments, and discussion
comments. Successful polling repeats this reconciliation for followed PRs independently
of current request membership. Agent output claiming publication is never evidence.
Successful agent exits show no status message; nonzero exits remain visible.

- Closure/merge or a newly observed own approval completes the cycle and schedules cleanup,
  except that a PR merged while it shows `check` becomes `check+`, as described above.
- A renewed review request returns any open PR to `pending`, taking precedence over
  new commits. Otherwise, new commits after approval start a visible `done+` cycle
  at the end of the queue; other new heads return attention to pending AI review.
  Feedback on an older head cannot hide that work.
- A newly observed own submitted COMMENTED/CHANGES_REQUESTED review on the current head
  defaults to waiting for author changes and shows the observed inline-comment count.
- Own reviews submitted while a background AI run for the cycle was active (allowing a
  minute of clock skew either side, but not past a later foreground resume) count as
  neither approval nor feedback: the agent holds your forge credentials and only its
  prompt forbids posting. The run continues and the PR shows a notice; if the review is
  yours, mark the PR approved manually. Attribution assumes the forge and host clocks
  agree within that minute and uses each cycle's latest foreground resume; a review posted
  just after a run, before a later repeated resume, may need manual approval.
- Standalone comments and other people's reviews are retained and surfaced as activity;
  they do not establish waiting or completion. No new feedback preserves the prior state.
- Incomplete activity reads preserve previous activity evidence and defer feedback
  transitions. A failed return refresh leaves a visible refresh-pending indication.

Stable event IDs deduplicate receipts across polling and cycles. Receipts retain author,
body, head association where available, and timestamps. A local `a`/`w` choice increments
the account's sync generation and saves an event/time watermark. In-flight refreshes
must retry; older feedback cannot repeatedly undo that choice. Nothing attempts to map
similar comment text onto finding agreement or rejection.

Polling runs serially, starting with a minimum interval of 60 seconds when all
configured accounts use authentication (`token_env`, resolved from the environment or
`gh` login). Anonymous accounts retain the 600-second / 10-minute default. A configuration
containing both uses a 600-second minimum because each poll refreshes every account.
An explicit `general.poll_interval_s` sets the minimum instead. Intervals are measured
between refresh starts; time spent refreshing counts toward the interval.

Polling adapts to response headers for each account, host, and rate-limit resource
(including core and search); anonymous accounts on a host share one per-IP budget.
After each refresh, the next interval is the refresh cost multiplied by the time until
reset, divided by the remaining quota above a 10% reserve, aiming to end the window
with the reserve unspent. The reserve is left for interactive
actions and other clients. Refresh cost counts request attempts, including pagination
and retries, and is the larger of the latest refresh and a moving average, so a larger
refresh raises it immediately and an incomplete refresh never lowers it. The interval is
recomputed from the latest remaining count rather than accumulated, so quota spent by
other clients slows the next refresh, and spare quota shortens the interval again within
the same window, down to the configured minimum. The longest required interval governs
the next refresh. If the quota above the reserve cannot cover a refresh, polling waits
until reset. Missing headers do not authorize acceleration; expired quota observations
stop delaying polling.

Manual `Ctrl+R` refreshes can bypass the adaptive interval and update the next automatic
deadline, but still respect recorded server cooldowns and request pacing. Quota and
cooldowns observed during incomplete refreshes also affect scheduling. Errors retain
exponential retry backoff, including requests that fail inside an otherwise finished
refresh. A refresh that is incomplete only because of a lasting forge condition (a PR
past the activity pagination limit, SSO-restricted or token-scoped visibility, or the
search and team pagination limits) is reported as pending without that backoff, so one
PR's lasting condition does not delay the others. Interval changes are logged with account, resource, remaining
quota, time until reset, and estimated refresh cost. These estimates cannot guarantee
quota availability when other applications consume it unexpectedly; the adapter's
request-level rate-limit handling remains in force. The app remains
responsive while reads and native reviews
run. Polling never replays writes or requests AI. Pausing AI dispatch also applies to
configured CLI reviews; an already explicitly requested run may wait queued until resume.

The routine refresh-start and refresh-success status messages each appear only once
per dashboard launch, including manual refreshes. Later refreshes preserve other
status messages; refresh errors remain visible every time and sync activity is logged.

Quitting waits for polling and action workers to finish cleanup as well as cancelling
reviews launched by this dashboard. Database connections finish closing before
cancellation propagates, including when quitting just after returning from an agent.

## Offline history and CLI actions

```sh
diffbutler open 'acme/api#1841'
diffbutler ready 'acme/api#1841'
diffbutler waiting 'acme/api#1841'
diffbutler history --repo acme/api --number 1841
diffbutler history --reason local_approval --since 2026-09-01 --json
diffbutler history --task CYCLE_UUID
diffbutler stats
```

History reads SQLite without forge credentials or native tools. Each completed cycle
retains its PR snapshot, reviewed SHAs, review drafts (or legacy orientation/findings/anchors),
submitted feedback receipts, completion reason/time, and cleanup result. `--task` selects a specific
cycle, including earlier cycles after the PR receives another push. `--login`, `--until`,
repository, number, reason and date filters are available. Dates without a timezone use UTC.

Cleanup deletes owned native conversations, snapshots and raw output, while these retained
records remain. `D` explicitly rereads pinned objects from the user's configured repository;
it does not recreate a session or fetch missing Git objects. Raw logs are unavailable after
cleanup. No history pruning is performed. Cycles completed before migration `0009` have their retained
SHA/completion records but may use the latest known PR title/URL when no cycle snapshot exists.

Migration `0009` adds cycle snapshots, refresh status, forge receipts and UI preferences.
The existing database upgrade/backup rules apply. Sort and AI-dispatch pause survive restart.
All configured column IDs are validated and sortable; unavailable numeric metadata sorts
last. CI currently displays `unknown` because status/check hydration is not implemented.

## Review statistics

Press `t`, or run `diffbutler stats` (optionally with `--login`), for statistics over the
last 365, 30, and 7 days. They read only the local database and make no forge requests.
Each account is shown separately:

- **PRs commented on**: PRs where you submitted a comment or changes-requested review,
  or wrote a comment. Inline comments count only once their review is submitted.
- **PRs approved** and **Reviews submitted**: your approvals and all your submitted reviews.
  GitHub keeps no original type for a dismissed review, so it counts as a submitted review
  and a round, but neither as commenting nor as an approval.
- **Review rounds**: each distinct PR commit you reviewed is one round, so several reviews
  of the same commit count once. **Average rounds per PR** uses rounds in the period;
  **rounds to approval** counts every round up to your first approval in the period,
  including earlier ones.
- **By PR author**: PRs reviewed, reviews, approvals, and average rounds to approval for
  each author, with the author you review most and the one needing the most rounds.

Statistics cover only PRs that DiffButler tracked, and only activity it observed while
refreshing them. Your own PRs are excluded. A period starts no earlier than the first PR
DiffButler tracked for that account, so **Days covered** can be shorter than the period;
per-day averages divide by the days covered, at least one.

## Evidence and remaining scope

Offline tests cover submitted feedback, partial/comment pagination failures, manual override
races, deduplication, history across cycles, headless dashboard actions, browser failure,
sorting, accessible browsing, paused/cancelled queued runs and native handoff reconciliation.
An end-to-end synthetic Codex flow starts from the dashboard, resumes the saved conversation,
observes fake forge feedback on return, completes the cycle, deletes owned resources, and
reads retained history. The production dashboard also passes repeated same-terminal resume
in a controlling PTY, with terminal modes restored. These are synthetic acceptance tests;
no live managed Codex review or GitHub write was performed.

The native discussion/posting loop is implemented. Claude/macOS native integration,
live-provider acceptance, same-boot orphan supervision, automatic fetching, and large-diff
splitting remain outside this supported scope. Optional structured finding dispositions
and dashboard posting, snooze/dismiss conveniences, finding deep links, and CI hydration
are not implemented; this guide lists the supported actions.

The title bar shows the monitoring scope. Press `A` to switch between your review
requests and all open PRs in every configured forge's `repositories` list. Each forge
must have a nonempty repository list before enabling this. The switch is saved in the
local database, alongside other dashboard preferences, and also applies to CLI sync.
Enabling all-PR monitoring refreshes immediately in live mode; offline mode saves the
choice for the next live sync. Switching back shows the saved Active view without
another network request; normal polling updates it. Already followed PRs remain
monitored, including PRs discovered while all-PR monitoring was enabled. Visibility
respects the author and assignee filters except for PRs explicitly selected with `R`.
Requested includes direct/team
review requests; assignees do not affect membership, including stale saved assignment
entries. The default view and return from History show Active. A discovered PR is
automatically followed, so submitting comments or losing its GitHub review request
does not hide an unfinished review. Waiting-for-author reviews remain visible across
polls and restarts, and new commits return them to pending without starting AI.
A push that adds only merge commits, such as merging the base branch or an updated
parent branch of a stack, keeps the PR in `author` with a notice instead, since merging
rarely addresses review comments. A push that adds any other commit, a rebase or
force push, a renewed review request, or a commit list that cannot be read still
returns it to pending.
Use the Requested filter to see current review requests and explicitly selected active PRs.
Refresh failures show the specific safe forge diagnostic
and preserve saved rows. No AI review starts as a result of this switch.

Pressing `r` prepares missing repository sources automatically. The status area shows
queueing, repository preparation, and fetching progress. Fetch failures explain how
to retry; no agent starts until the pinned base/head source context is ready.
You can move to another pending PR and press `r` or `space` while the first review
starts; preview and queue refresh reads run without blocking keyboard actions.

Failed, cancelled, and stale review attempts retain their reason in the preview and
`Enter` detail, even after refresh or restart. `L` shows available partial agent output
for interrupted runs. A pending task still requires `r` to retry; no automatic retry
is scheduled. See [review invalidation and failure handling](native-reviews.md).
