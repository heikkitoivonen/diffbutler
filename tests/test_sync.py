"""Offline queue acceptance with a programmable read-only forge and real SQLite."""

import asyncio
from collections.abc import AsyncGenerator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
import pytest_asyncio
from sqlalchemy import event, func, select

from diffbutler.core.sync import DiffButler, list_queue
from diffbutler.domain.forge import (
    Account,
    Discovery,
    ForgeHealth,
    PRCommit,
    PRPage,
    PRQuery,
    PRRef,
    PullRequest,
    ReadBudget,
    RequestedPR,
)
from diffbutler.domain.sync import (
    CommentEvent,
    RequestEvent,
    ReviewActivity,
    ReviewEvent,
    TrackedPR,
    merges_only,
    stale_request,
    team_approved,
)
from diffbutler.forges.base import ForgeError
from diffbutler.store.base import SyncConflict
from diffbutler.store.dashboard import SQLiteDashboardStore
from diffbutler.store.database import Database
from diffbutler.store.models import AIRun, CleanupJob, ObservedActivity, ReviewTask
from diffbutler.store.queue import SQLiteQueueStore
from diffbutler.store.review import SQLiteReviewStore

NOW = datetime(2026, 9, 1, tzinfo=UTC)
ACCOUNT = Account("github:https://api.github.com", "reader", "Reader")
REF = PRRef(ACCOUNT.forge, "acme", "api", 1)
PR = PullRequest(
    REF,
    "Synthetic PR",
    "author",
    "https://github.com/acme/api/pull/1",
    "open",
    "head",
    "base",
    "topic",
    "main",
    False,
    NOW,
    NOW,
    ("reader",),
    (),
)


class FakeForge:
    """No reviewer or publication capability exists on this fake."""

    def __init__(self) -> None:
        self.account = ACCOUNT
        self.id = ACCOUNT.forge
        self.prs = {REF: PR}
        self.discovery = Discovery((RequestedPR(PR, ("user:reader",)),), True)
        self.activity = ReviewActivity(ACCOUNT)
        # None makes listing the PR's commits fail.
        self.commits: tuple[PRCommit, ...] | None = ()
        self.lookups: list[PRRef] = []
        self.cursors: list[str | None] = []
        self.failed: set[PRRef] = set()
        self.closed = False

    def ref(self, value: str) -> PRRef:
        if value != "acme/api#1":
            raise ForgeError("Invalid synthetic reference")
        return REF

    async def whoami(self) -> Account:
        return self.account

    async def list_review_requests(self) -> Discovery:
        return self.discovery

    async def list_repositories(self, owner: str) -> tuple[str, ...]:
        return tuple(
            sorted(
                {f"{ref.namespace}/{ref.repository}" for ref in self.prs if ref.namespace == owner}
            )
        )

    def read_budget(self) -> ReadBudget:
        return ReadBudget(None, 0.0)

    async def get_pull_request(self, ref: PRRef) -> PullRequest:
        self.lookups.append(ref)
        if ref in self.failed:
            raise ForgeError("Synthetic access failure")
        return self.prs[ref]

    async def get_review_activity(self, ref: PRRef) -> ReviewActivity:
        return self.activity

    async def list_pull_request_commits(self, ref: PRRef) -> tuple[PRCommit, ...]:
        if self.commits is None:
            raise ForgeError("Synthetic commit listing failure")
        return self.commits

    async def search_pull_requests(self, query: PRQuery, cursor: str | None = None) -> PRPage:
        self.cursors.append(cursor)
        return PRPage(tuple(self.prs.values()), "2" if cursor is None else None)

    async def health(self) -> ForgeHealth:
        return ForgeHealth(self.account, (), None)

    async def close(self) -> None:
        self.closed = True


@pytest_asyncio.fixture
async def database(tmp_path: Path) -> AsyncGenerator[Database]:
    db = Database(f"sqlite+aiosqlite:///{tmp_path}/queue.db")
    await db.initialize()
    try:
        yield db
    finally:
        await db.close()


@pytest.mark.asyncio
async def test_discovery_restart_removal_and_push(database: Database) -> None:
    forge = FakeForge()
    forge.discovery = Discovery(
        (RequestedPR(PR, ("user:reader",)), RequestedPR(PR, ("team:acme/reviewers",))), True
    )
    store = SQLiteQueueStore(database)
    service = DiffButler(store, forge)
    report = await service.sync()
    assert report.discovered == report.active == 1
    assert (await store.snapshot(ACCOUNT)).items[0].sources == (
        "team:acme/reviewers",
        "user:reader",
    )
    await database.close()
    reopened = Database(str(database.url))
    try:
        await reopened.initialize(auto_migrate=False)
        store = SQLiteQueueStore(reopened)
        service = DiffButler(store, forge)
        forge.discovery = Discovery((), True)
        forge.prs[REF] = replace(PR, head_sha="pushed", requested_users=())
        await service.sync()
        assert forge.lookups == [REF]
        rows = await list_queue(store)
        assert len(rows) == 1 and rows[0].tracked.following
        assert rows[0].tracked.pull_request.head_sha == "pushed"
        assert rows[0].tracked.state == "PENDING_AI_REVIEW"
        assert await list_queue(store, view="requested") == ()
        await service.sync()
        async with reopened.sessions() as session:
            assert await session.scalar(select(func.count()).select_from(ReviewTask)) == 1
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_partial_discovery_and_failed_follow_refresh_preserve_queue(
    database: Database,
) -> None:
    forge = FakeForge()
    store = SQLiteQueueStore(database)
    service = DiffButler(store, forge)
    await service.sync()
    forge.discovery = Discovery((), False, ("Team visibility restricted",))
    forge.failed.add(REF)
    report = await service.sync()
    assert not report.complete and len(report.warnings) == 2
    item = (await store.snapshot(ACCOUNT)).items[0]
    assert item.sources == ("user:reader",) and item.state != "DONE"
    forge.failed.clear()
    forge.discovery = Discovery((), True)
    await service.sync()
    assert (await store.snapshot(ACCOUNT)).items[0].sources == ()


@pytest.mark.asyncio
async def test_browse_is_paged_and_has_no_persistence_side_effects(database: Database) -> None:
    forge = FakeForge()
    store = SQLiteQueueStore(database)
    service = DiffButler(store, forge)
    page = await service.browse_prs(PRQuery())
    assert page.complete and page.next_cursor == "2"
    assert (await service.browse_prs(PRQuery(), page.next_cursor)).next_cursor is None
    assert forge.cursors == [None, "2"]
    assert await store.accounts() == ()
    row = await service.follow_pr(REF)
    assert row.tracked.following and not row.tracked.sources
    assert row.tracked.task_id is not None
    await service.follow_pr(REF)
    assert len((await store.snapshot(ACCOUNT)).items) == 1


@pytest.mark.asyncio
async def test_approval_completion_suppression_new_cycles_and_cleanup(database: Database) -> None:
    forge = FakeForge()
    store = SQLiteQueueStore(database)
    service = DiffButler(store, forge)
    request = RequestEvent("request:1", NOW)
    other = ReviewEvent("review:1", NOW + timedelta(seconds=1), "other", "APPROVED", "head")
    forge.activity = ReviewActivity(ACCOUNT, (request,), (other,))
    await service.sync()
    assert len(await list_queue(store)) == 1
    own = replace(other, id="review:2", author="reader")
    forge.activity = replace(forge.activity, reviews=(other, own))
    await service.sync()
    assert await list_queue(store) == ()
    completed = (await store.snapshot(ACCOUNT)).items[0]
    assert completed.state == "DONE" and completed.completion_reason == "own_approval"
    await service.sync()
    await service.follow_pr(REF)
    assert await list_queue(store) == ()
    # A renewed same-SHA request is an event, not a request-membership toggle.
    renewed = RequestEvent("request:2", NOW + timedelta(seconds=2))
    forge.activity = replace(forge.activity, requests=(request, renewed, renewed))
    await service.sync()
    pending = (await store.snapshot(ACCOUNT)).items[0]
    assert pending.cycle == 2 and pending.state == "PENDING_AI_REVIEW"
    assert pending.task_id != completed.task_id
    await service.sync()
    assert (await store.snapshot(ACCOUNT)).items[0].cycle == 2
    forge.prs[REF] = replace(PR, state="merged")
    await service.sync()
    assert await list_queue(store) == ()
    forge.discovery = Discovery((), True)
    lookups = len(forge.lookups)
    await service.sync()
    assert len(forge.lookups) == lookups  # Closed PRs no longer poll.
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(ReviewTask)) == 2
        jobs = (await session.scalars(select(CleanupJob))).all()
        assert len(jobs) == 2 and all(job.status == "pending" for job in jobs)
        old = await session.get(ReviewTask, completed.task_id)
        assert old is not None and old.completion_reason == "own_approval"


CUTOFF = NOW - timedelta(days=30)
OLD_REQUEST = RequestEvent("request:1", CUTOFF - timedelta(seconds=1))


@pytest.mark.parametrize(
    "tracked,stale",
    [
        (TrackedPR(PR, activity=ReviewActivity(ACCOUNT, (OLD_REQUEST,))), True),
        # The newest request decides, whatever the event order or ID.
        *(
            (TrackedPR(PR, activity=ReviewActivity(ACCOUNT, requests)), False)
            for requests in (
                (RequestEvent("request:0", CUTOFF), OLD_REQUEST),
                (OLD_REQUEST, RequestEvent("request:0", CUTOFF)),
            )
        ),
        (TrackedPR(PR), False),
        (TrackedPR(PR, activity=ReviewActivity(ACCOUNT)), False),
        (
            TrackedPR(PR, state="QUEUED", activity=ReviewActivity(ACCOUNT, (OLD_REQUEST,))),
            False,
        ),
        (
            TrackedPR(
                PR,
                activity=ReviewActivity(ACCOUNT, (OLD_REQUEST,)),
                background_runs=((NOW, NOW, None),),
            ),
            False,
        ),
        # Your review after the request counts as acting on it; another reviewer's does not.
        (
            TrackedPR(
                PR,
                activity=ReviewActivity(
                    ACCOUNT,
                    (OLD_REQUEST,),
                    (ReviewEvent("review:1", CUTOFF, "READER", "COMMENTED", "head"),),
                ),
            ),
            False,
        ),
        (
            TrackedPR(
                PR,
                activity=ReviewActivity(
                    ACCOUNT,
                    (OLD_REQUEST,),
                    (ReviewEvent("review:1", CUTOFF, "other", "COMMENTED", "head"),),
                ),
            ),
            True,
        ),
        (
            TrackedPR(
                PR,
                activity=ReviewActivity(
                    ACCOUNT,
                    (OLD_REQUEST,),
                    (
                        ReviewEvent(
                            "review:1",
                            OLD_REQUEST.created_at - timedelta(seconds=1),
                            "reader",
                            "COMMENTED",
                            "head",
                        ),
                    ),
                ),
            ),
            True,
        ),
    ],
)
def test_stale_request_only_for_unacted_pending_prs(tracked: TrackedPR, stale: bool) -> None:
    assert stale_request(tracked, CUTOFF) is stale


@pytest.mark.asyncio
async def test_old_review_requests_hidden_until_requested_again(database: Database) -> None:
    forge = FakeForge()
    store = SQLiteQueueStore(database)
    service = DiffButler(store, forge)
    now = datetime.now(UTC)
    old = RequestEvent("request:1", now - timedelta(days=31))
    forge.activity = ReviewActivity(ACCOUNT, (old,))
    await service.sync()
    for view in ("active", "requested", "following"):
        assert await list_queue(store, view=view, max_request_age_days=30) == ()
        assert len(await list_queue(store, view=view, max_request_age_days=0)) == 1
    assert len(await list_queue(store, max_request_age_days=32)) == 1
    assert len(await list_queue(store)) == 1

    forge.activity = ReviewActivity(ACCOUNT, (old, RequestEvent("request:2", now)))
    await service.sync()
    assert len(await list_queue(store, max_request_age_days=30)) == 1


@pytest.mark.asyncio
async def test_explicit_selection_shows_old_review_request(database: Database) -> None:
    forge = FakeForge()
    store = SQLiteQueueStore(database)
    service = DiffButler(store, forge)
    forge.activity = ReviewActivity(
        ACCOUNT, (RequestEvent("request:1", datetime.now(UTC) - timedelta(days=31)),)
    )
    await service.sync()
    assert await list_queue(store, max_request_age_days=30) == ()
    await service.follow_pr(REF, for_review=True)
    assert len(await list_queue(store, max_request_age_days=30)) == 1


TEAM = "acme/reviewers"
TEAM_PR = replace(PR, requested_users=(), requested_teams=(TEAM,))
TEAM_REQUEST = RequestEvent("request:1", NOW, TEAM)


def approval(
    author: str = "teammate",
    teams: tuple[str, ...] = (TEAM,),
    at: datetime = NOW + timedelta(hours=1),
    state: str = "APPROVED",
    id: str = "review:1",
) -> ReviewEvent:
    return ReviewEvent(id, at, author, state, "head", teams=teams)


def team_tracked(
    *reviews: ReviewEvent,
    requests: tuple[RequestEvent, ...] = (TEAM_REQUEST,),
    pr: PullRequest = TEAM_PR,
    **changes: object,
) -> TrackedPR:
    return replace(TrackedPR(pr, activity=ReviewActivity(ACCOUNT, requests, reviews)), **changes)


@pytest.mark.parametrize(
    "tracked,hidden",
    [
        (team_tracked(approval()), True),
        (team_tracked(), False),
        (TrackedPR(TEAM_PR), False),
        # The approver must belong to the requested team.
        (team_tracked(approval(teams=())), False),
        # Your own approval is not a teammate's.
        (team_tracked(approval(author="READER")), False),
        (team_tracked(approval(state="COMMENTED")), False),
        (team_tracked(approval(state="CHANGES_REQUESTED")), False),
        # The approver's latest decisive review counts; a comment after it does not.
        (
            team_tracked(
                approval(),
                approval(state="DISMISSED", at=NOW + timedelta(hours=2), id="review:2"),
            ),
            False,
        ),
        (
            team_tracked(
                approval(state="CHANGES_REQUESTED", id="review:0"),
                approval(at=NOW + timedelta(hours=2), id="review:2"),
                approval(state="COMMENTED", at=NOW + timedelta(hours=3), id="review:3"),
            ),
            True,
        ),
        # One teammate's later change request does not undo another's approval.
        (
            team_tracked(
                approval(),
                approval("other", state="CHANGES_REQUESTED", at=NOW + timedelta(hours=2)),
            ),
            True,
        ),
        # A request for the team after the approval brings the PR back.
        (
            team_tracked(
                approval(),
                requests=(TEAM_REQUEST, RequestEvent("request:2", NOW + timedelta(hours=2), TEAM)),
            ),
            False,
        ),
        (team_tracked(approval(at=NOW - timedelta(hours=1))), False),
        # A direct request, past or current, keeps the PR visible.
        (team_tracked(approval(), requests=(TEAM_REQUEST, RequestEvent("request:0", NOW))), False),
        (team_tracked(approval(), pr=replace(TEAM_PR, requested_users=("reader",))), False),
        # Every requested team needs its own approval.
        (
            team_tracked(
                approval(),
                requests=(TEAM_REQUEST, RequestEvent("request:2", NOW, "acme/other")),
            ),
            False,
        ),
        (
            team_tracked(
                approval(),
                approval("other", teams=("acme/other",), id="review:2"),
                requests=(TEAM_REQUEST, RequestEvent("request:2", NOW, "acme/other")),
            ),
            True,
        ),
        # A request source the saved activity has not recorded keeps the PR visible.
        (team_tracked(approval(), sources=(f"team:{TEAM}",)), True),
        (team_tracked(approval(), sources=(f"team:{TEAM}", "team:acme/other")), False),
        (team_tracked(approval(), sources=("user:reader",)), False),
        (team_tracked(approval(), state="QUEUED"), False),
        (team_tracked(approval(), background_runs=((NOW, NOW, None),)), False),
    ],
)
def test_team_approved_only_for_unacted_team_only_requests(
    tracked: TrackedPR, hidden: bool
) -> None:
    assert team_approved(tracked) is hidden


def test_team_fields_load_from_legacy_activity_and_round_trip() -> None:
    from diffbutler.store.queue import ACTIVITY_ADAPTER

    activity = ReviewActivity(ACCOUNT, (TEAM_REQUEST,), (approval(),))
    assert ACTIVITY_ADAPTER.validate_json(ACTIVITY_ADAPTER.dump_json(activity)) == activity
    legacy = ACTIVITY_ADAPTER.dump_python(activity, mode="json")
    del legacy["requests"][0]["team"], legacy["reviews"][0]["teams"]
    loaded = ACTIVITY_ADAPTER.validate_python(legacy)
    assert loaded.requests[0].team is None and loaded.reviews[0].teams == ()
    # Saved before teams were recorded, the request reads as direct.
    assert not team_approved(team_tracked(*loaded.reviews, requests=loaded.requests))


@pytest.mark.asyncio
async def test_team_approved_requests_hidden_until_requested_again(database: Database) -> None:
    forge = FakeForge()
    store = SQLiteQueueStore(database)
    service = DiffButler(store, forge)
    forge.prs[REF] = TEAM_PR
    forge.discovery = Discovery((RequestedPR(TEAM_PR, (f"team:{TEAM}",)),), True)
    forge.activity = ReviewActivity(ACCOUNT, (TEAM_REQUEST,))
    await service.sync()
    assert len(await list_queue(store)) == 1

    # The PR stays followed and refreshes even when discovery no longer lists it.
    forge.discovery = Discovery((), True)
    forge.activity = ReviewActivity(ACCOUNT, (TEAM_REQUEST,), (approval(),))
    await service.sync()
    for view in ("active", "following"):
        assert await list_queue(store, view=view) == ()
        assert len(await list_queue(store, view=view, include_team_approved_prs=True)) == 1

    later = RequestEvent("request:2", NOW + timedelta(hours=2), TEAM)
    forge.discovery = Discovery((RequestedPR(TEAM_PR, (f"team:{TEAM}",)),), True)
    forge.activity = ReviewActivity(ACCOUNT, (TEAM_REQUEST, later), (approval(),))
    await service.sync()
    assert len(await list_queue(store)) == 1


@pytest.mark.asyncio
async def test_explicit_selection_shows_team_approved_request(database: Database) -> None:
    forge = FakeForge()
    store = SQLiteQueueStore(database)
    service = DiffButler(store, forge)
    forge.prs[REF] = TEAM_PR
    forge.discovery = Discovery((RequestedPR(TEAM_PR, (f"team:{TEAM}",)),), True)
    forge.activity = ReviewActivity(ACCOUNT, (TEAM_REQUEST,), (approval(),))
    await service.sync()
    assert await list_queue(store) == ()
    await service.follow_pr(REF, for_review=True)
    assert len(await list_queue(store)) == 1


async def hide(store: SQLiteQueueStore) -> TrackedPR:
    (item,) = (await store.snapshot(ACCOUNT)).items
    assert item.task_id is not None
    await SQLiteDashboardStore(store.database).reset_task(item.task_id, hide=True)
    return item


@pytest.mark.asyncio
async def test_hidden_pr_stays_hidden_until_requested_directly(database: Database) -> None:
    forge = FakeForge()
    store = SQLiteQueueStore(database)
    service = DiffButler(store, forge, monitor_repositories=("acme/api",))
    seen_direct = RequestEvent("request:0", NOW - timedelta(hours=1))
    forge.prs[REF] = TEAM_PR
    forge.discovery = Discovery((RequestedPR(TEAM_PR, (f"team:{TEAM}",)),), True)
    forge.activity = ReviewActivity(ACCOUNT, (seen_direct, TEAM_REQUEST))
    await service.sync()
    hidden = await hide(store)

    pushed = replace(TEAM_PR, head_sha="head2")
    forge.prs[REF] = pushed
    forge.discovery = Discovery((RequestedPR(pushed, (f"team:{TEAM}",)),), True)
    team_again = RequestEvent("request:2", NOW + timedelta(hours=2), TEAM)
    direct = RequestEvent("request:3", NOW + timedelta(hours=3))
    for activity in (
        ReviewActivity(ACCOUNT, (seen_direct, TEAM_REQUEST, team_again)),
        ReviewActivity(ACCOUNT, (seen_direct, TEAM_REQUEST, team_again, direct), complete=False),
    ):
        forge.activity = activity
        await service.sync()
        assert await list_queue(store) == ()
        assert await list_queue(store, view="following") == ()
        (item,) = (await store.snapshot(ACCOUNT)).items
        assert (item.task_id, item.cycle, item.state, item.completion_reason) == (
            hidden.task_id,
            hidden.cycle,
            "DONE",
            "local_hidden",
        )

    # All-PR monitoring alone keeps refreshing the PR without showing it.
    pushed = replace(TEAM_PR, head_sha="head3")
    forge.prs[REF] = pushed
    forge.discovery = Discovery((), True)
    forge.activity = ReviewActivity(ACCOUNT, (seen_direct, TEAM_REQUEST, team_again))
    await service.sync()
    assert await list_queue(store) == ()
    (item,) = (await store.snapshot(ACCOUNT)).items
    assert item.pull_request.head_sha == "head3" and item.task_id == hidden.task_id

    forge.activity = ReviewActivity(ACCOUNT, (seen_direct, TEAM_REQUEST, team_again, direct))
    await service.sync()
    (row,) = await list_queue(store)
    assert row.tracked.task_id != hidden.task_id and row.tracked.cycle == hidden.cycle + 1
    assert row.tracked.state == "PENDING_AI_REVIEW" and row.tracked.following
    assert row.tracked.notice == "Requested directly; no longer hidden"


@pytest.mark.asyncio
async def test_explicit_selection_shows_hidden_pr(database: Database) -> None:
    forge = FakeForge()
    store = SQLiteQueueStore(database)
    service = DiffButler(store, forge)
    forge.prs[REF] = TEAM_PR
    forge.discovery = Discovery((RequestedPR(TEAM_PR, (f"team:{TEAM}",)),), True)
    forge.activity = ReviewActivity(ACCOUNT, (TEAM_REQUEST,))
    await service.sync()
    hidden = await hide(store)
    await service.sync()
    assert await list_queue(store) == ()
    row = await service.follow_pr(REF, for_review=True)
    assert row.tracked.task_id != hidden.task_id and row.tracked.cycle == hidden.cycle + 1
    assert row.tracked.state == "PENDING_AI_REVIEW" and row.tracked.explicit_review
    assert len(await list_queue(store)) == 1


# A PR branch with commits a1 and a2 on top of the base, then pushes to it.
BRANCH = (PRCommit("a1", ("base1",)), PRCommit("a2", ("a1",)))
MERGE_BASE = PRCommit("m1", ("a2", "base2"))


@pytest.mark.parametrize(
    "commits,old,new,expected",
    [
        ((*BRANCH, MERGE_BASE), "a2", "m1", True),
        ((*BRANCH, MERGE_BASE, PRCommit("m2", ("m1", "base3"))), "a2", "m2", True),
        # Stacked on parent commit p1, which is listed once the parent lands by squash.
        (
            (PRCommit("p1", ("base1",)), PRCommit("b1", ("p1",)), PRCommit("m1", ("b1", "base2"))),
            "b1",
            "m1",
            True,
        ),
        # The parent branch merged the base, then this PR merged the parent branch.
        (
            (
                PRCommit("p1", ("base1",)),
                PRCommit("b1", ("p1",)),
                PRCommit("pm", ("p1", "base2")),
                PRCommit("m1", ("b1", "pm")),
            ),
            "b1",
            "m1",
            True,
        ),
        # The parent branch gained an ordinary commit, which the merge brings in.
        (
            (
                PRCommit("p1", ("base1",)),
                PRCommit("b1", ("p1",)),
                PRCommit("p2", ("p1",)),
                PRCommit("m1", ("b1", "p2")),
            ),
            "b1",
            "m1",
            False,
        ),
        ((*BRANCH, MERGE_BASE, PRCommit("c1", ("m1",))), "a2", "c1", False),
        ((*BRANCH, PRCommit("c1", ("a2",))), "a2", "c1", False),
        # Merging another branch brings commits that are not in the base.
        ((*BRANCH, PRCommit("x1", ("a1",)), PRCommit("m1", ("a2", "x1"))), "a2", "m1", False),
        # A rebase or force push drops the old head from the PR.
        ((PRCommit("r1", ("base2",)), PRCommit("r2", ("r1",))), "a2", "r2", False),
        ((*BRANCH, MERGE_BASE), "a2", "elsewhere", False),
        (BRANCH, "a2", "a2", False),
        ((), "a2", "m1", False),
    ],
)
def test_merges_only_requires_every_added_commit_to_be_a_merge(
    commits: tuple[PRCommit, ...], old: str, new: str, expected: bool
) -> None:
    assert merges_only(commits, old, new) is expected


async def wait_on_author(forge: FakeForge, service: DiffButler, store: SQLiteQueueStore) -> None:
    """Sync a PR into author state through a submitted review with comments."""
    request = RequestEvent("request:1", NOW)
    forge.prs[REF] = replace(PR, head_sha="a2")
    forge.discovery = Discovery((RequestedPR(forge.prs[REF], ("user:reader",)),), True)
    forge.activity = ReviewActivity(ACCOUNT, (request,))
    await service.sync()
    review = ReviewEvent("review:1", NOW + timedelta(seconds=1), "reader", "COMMENTED", "a2")
    forge.activity = ReviewActivity(ACCOUNT, (request,), (review,))
    await service.sync()
    assert (await store.snapshot(ACCOUNT)).items[0].state == "PENDING_AUTHOR_CHANGES"


@pytest.mark.asyncio
@pytest.mark.parametrize("follow", [False, True])
async def test_merge_only_push_keeps_waiting_on_author(database: Database, follow: bool) -> None:
    forge = FakeForge()
    store = SQLiteQueueStore(database)
    service = DiffButler(store, forge)
    await wait_on_author(forge, service, store)
    before = (await store.snapshot(ACCOUNT)).items[0]
    forge.prs[REF] = replace(PR, head_sha="m1")
    forge.commits = (*BRANCH, MERGE_BASE)
    if follow:
        await service.follow_pr(REF)
    else:
        await service.sync()
    item = (await store.snapshot(ACCOUNT)).items[0]
    assert item.state == "PENDING_AUTHOR_CHANGES"
    assert item.pull_request.head_sha == "m1"
    assert (item.cycle, item.task_id) == (before.cycle, before.task_id)
    assert before.posted_at is not None and item.posted_at == before.posted_at
    assert item.notice == "Merge commits only; still waiting on the author"
    await service.sync()
    assert (await store.snapshot(ACCOUNT)).items[0].state == "PENDING_AUTHOR_CHANGES"

    # The next ordinary commit is new work for the reviewer.
    forge.prs[REF] = replace(PR, head_sha="c1")
    forge.commits = (*BRANCH, MERGE_BASE, PRCommit("c1", ("m1",)))
    await service.sync()
    item = (await store.snapshot(ACCOUNT)).items[0]
    assert item.state == "PENDING_AI_REVIEW"
    assert item.notice == "New commits detected"


@pytest.mark.asyncio
async def test_follow_rechecks_account_after_listing_commits(
    database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    forge = FakeForge()
    store = SQLiteQueueStore(database)
    service = DiffButler(store, forge)
    await wait_on_author(forge, service, store)
    before = await store.snapshot(ACCOUNT)
    forge.prs[REF] = replace(PR, head_sha="m1")

    async def switch_account(ref: PRRef) -> tuple[PRCommit, ...]:
        forge.account = replace(ACCOUNT, login="second")
        return (*BRANCH, MERGE_BASE)

    monkeypatch.setattr(forge, "list_pull_request_commits", switch_account)
    with pytest.raises(ForgeError, match="Account changed"):
        await service.follow_pr(REF)
    assert await store.snapshot(ACCOUNT) == before


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["commits", "unlisted", "requested", "check"])
async def test_merge_only_exemption_is_narrow(database: Database, case: str) -> None:
    forge = FakeForge()
    store = SQLiteQueueStore(database)
    service = DiffButler(store, forge)
    await wait_on_author(forge, service, store)
    forge.prs[REF] = replace(PR, head_sha="m1")
    forge.commits = (*BRANCH, MERGE_BASE)
    if case == "commits":
        forge.commits = (*BRANCH, PRCommit("c1", ("a2",)), PRCommit("m1", ("c1", "base2")))
    elif case == "unlisted":
        forge.commits = None
    elif case == "requested":
        renewed = RequestEvent("request:2", NOW + timedelta(seconds=2))
        forge.activity = replace(forge.activity, requests=(*forge.activity.requests, renewed))
    else:
        snapshot = await store.snapshot(ACCOUNT)
        checked = replace(snapshot.items[0], state="FINDINGS_TRIAGE")
        await store.apply(ACCOUNT, snapshot.version, (checked,))
    await service.sync()
    assert (await store.snapshot(ACCOUNT)).items[0].state == "PENDING_AI_REVIEW"


def test_foreground_resume_attends_reviews_after_every_earlier_background_run() -> None:
    from diffbutler.domain.sync import TrackedPR, during_background

    finished = NOW + timedelta(minutes=10)
    review = ReviewEvent("review:1", finished + timedelta(seconds=30), "reader", "APPROVED", "head")
    runs = ((NOW, finished), (NOW + timedelta(minutes=1), finished + timedelta(seconds=20)))
    resumed = finished + timedelta(seconds=25)  # Of either reviewer's session.
    unresumed = TrackedPR(PR, background_runs=tuple((*run, None) for run in runs))
    attended = TrackedPR(PR, background_runs=tuple((*run, resumed) for run in runs))
    assert during_background(review, unresumed)
    assert not during_background(review, attended)
    inside = replace(review, created_at=NOW + timedelta(minutes=5))
    assert during_background(inside, attended)


@pytest.mark.asyncio
async def test_partial_activity_does_not_consume_events_or_approve(database: Database) -> None:
    forge = FakeForge()
    store = SQLiteQueueStore(database)
    service = DiffButler(store, forge)
    own = ReviewEvent("review:1", NOW, "reader", "APPROVED", "head")
    forge.activity = ReviewActivity(
        ACCOUNT, reviews=(own,), complete=False, warnings=("Missing activity page",)
    )
    assert not (await service.sync()).complete
    assert (await store.snapshot(ACCOUNT)).items[0].review_key == ""
    assert len(await list_queue(store)) == 1
    forge.activity = replace(forge.activity, complete=True, warnings=())
    await service.sync()
    assert await list_queue(store) == ()
    forge.prs[REF] = replace(PR, head_sha="new-head")
    await service.sync()
    assert (await store.snapshot(ACCOUNT)).items[0].cycle == 2
    assert len(await list_queue(store)) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("assigned", [False, True])
async def test_own_pr_visibility_is_per_reviewing_account(
    database: Database, assigned: bool
) -> None:
    forge = FakeForge()
    own = replace(PR, assignees=("READER",)) if assigned else replace(PR, author="READER")
    forge.prs[REF] = own
    forge.discovery = Discovery((RequestedPR(own, ("team:acme/reviewers",)),), True)
    store = SQLiteQueueStore(database)
    await DiffButler(store, forge).sync()
    forge.account = replace(ACCOUNT, login="second")
    forge.activity = ReviewActivity(forge.account)
    await DiffButler(store, forge).sync()

    rows = await list_queue(store, view="requested")
    assert [row.account.login for row in rows] == ["second"]
    rows = await list_queue(store, include_own_prs=not assigned, include_assigned_prs=assigned)
    assert len(rows) == 2
    assert await list_queue(store, login="reader") == ()


@pytest.mark.asyncio
async def test_account_isolation_expected_login_and_stale_writes(database: Database) -> None:
    forge = FakeForge()
    store = SQLiteQueueStore(database)
    service = DiffButler(store, forge, expected_login="wrong")
    with pytest.raises(ForgeError, match="identity"):
        await service.sync()
    assert await store.accounts() == ()
    await DiffButler(store, forge).sync()
    old = await store.snapshot(ACCOUNT)
    forge.account = replace(ACCOUNT, login="second")
    forge.activity = ReviewActivity(forge.account)
    forge.discovery = Discovery((), True)
    await DiffButler(store, forge).follow_pr(REF)
    assert len(await store.accounts()) == 2
    assert len(await list_queue(store, login="reader")) == 1
    assert (await store.snapshot(forge.account)).items[0].sources == ()
    await store.apply(ACCOUNT, old.version, old.items)
    with pytest.raises(SyncConflict):
        await store.apply(ACCOUNT, old.version, ())
    assert len((await store.snapshot(ACCOUNT)).items) == 1


@pytest.mark.asyncio
async def test_two_services_deduplicate_concurrent_sync(database: Database) -> None:
    store = SQLiteQueueStore(database)
    forge = FakeForge()
    await asyncio.gather(DiffButler(store, forge).sync(), DiffButler(store, forge).sync())
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(ReviewTask)) == 1


@pytest.mark.asyncio
async def test_completion_and_cleanup_roll_back_together(database: Database) -> None:
    forge = FakeForge()
    store = SQLiteQueueStore(database)
    service = DiffButler(store, forge)
    await service.sync()
    snapshot = await store.snapshot(ACCOUNT)
    item = replace(snapshot.items[0], state="DONE", completion_reason="closed")
    foreign = replace(item, pull_request=replace(PR, ref=replace(REF, forge="other")))
    with pytest.raises(ValueError, match="different account forge"):
        await store.apply(ACCOUNT, snapshot.version, (item, foreign))
    assert len(await list_queue(store)) == 1
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(CleanupJob)) == 0


def test_cli_sync_browse_follow_and_offline_listing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from diffbutler.config.settings import Forge
    from diffbutler.forges.base import ReadForge
    from diffbutler.ui.cli import main

    config = tmp_path / "config.toml"
    config.write_text(
        '[[forges]]\nkind="github"\nbase_url="https://api.github.com"\n'
        'token_env="SYNTHETIC_TOKEN"\n'
    )
    forge = FakeForge()
    calls = 0

    async def open_fake(_config: Forge) -> ReadForge:
        nonlocal calls
        calls += 1
        return forge

    monkeypatch.setattr("diffbutler.core.application.open_forge", open_fake)
    args = ["--config", str(config)]
    main(["ls", *args, "--json"])
    assert capsys.readouterr().out.strip() == "[]" and calls == 0
    main(["ls", *args, "--view", "all", "--json"])
    assert '"next_cursor":"2"' in capsys.readouterr().out
    assert forge.closed
    main(["ls", *args, "--json"])
    assert capsys.readouterr().out.strip() == "[]" and calls == 1
    main(["sync", *args, "--json"])
    assert '"discovered": 1' in capsys.readouterr().out
    main(["follow", "acme/api#1", *args, "--json"])
    assert '"following":true' in capsys.readouterr().out
    previous_calls = calls
    main(["ls", *args])
    assert "acme/api#1" in capsys.readouterr().out and calls == previous_calls
    forge.discovery = Discovery((), False, ("restricted teams",))
    with pytest.raises(SystemExit) as error:
        main(["sync", *args])
    assert error.value.code == 1 and "restricted teams" in capsys.readouterr().err
    # Removing remote configuration still permits offline access to the local queue.
    config.write_text("")
    main(["ls", *args, "--json"])
    assert '"head_sha": "head"' in capsys.readouterr().out and calls == previous_calls + 1


@pytest.mark.asyncio
async def test_restart_preserves_completion_watermarks(database: Database) -> None:
    forge = FakeForge()
    forge.activity = ReviewActivity(
        ACCOUNT,
        (RequestEvent("1", NOW),),
        (ReviewEvent("1", NOW + timedelta(seconds=1), "reader", "APPROVED", "head"),),
    )
    store = SQLiteQueueStore(database)
    await DiffButler(store, forge).sync()
    await database.close()
    reopened = Database(str(database.url))
    try:
        await reopened.initialize()
        store = SQLiteQueueStore(reopened)
        service = DiffButler(store, forge)
        await service.sync()
        assert await list_queue(store) == ()
        forge.activity = replace(
            forge.activity,
            requests=(
                *forge.activity.requests,
                RequestEvent("2", NOW + timedelta(seconds=2)),
            ),
        )
        await service.sync()
        assert (await store.snapshot(ACCOUNT)).items[0].cycle == 2
        assert len(await list_queue(store)) == 1
    finally:
        await reopened.close()


@pytest.mark.asyncio
async def test_failed_refresh_cannot_overwrite_other_accounts_newer_cache(
    database: Database,
) -> None:
    from diffbutler.store.models import PullRequest as StoredPR

    store = SQLiteQueueStore(database)
    first = FakeForge()
    await DiffButler(store, first).sync()
    second = FakeForge()
    second.account = replace(ACCOUNT, login="second")
    second.activity = ReviewActivity(second.account)
    second.prs[REF] = replace(PR, head_sha="newer-head")
    await DiffButler(store, second).follow_pr(REF)
    first.failed.add(REF)
    first.discovery = Discovery((), True)
    assert not (await DiffButler(store, first).sync()).complete
    async with database.sessions() as session:
        assert await session.scalar(select(StoredPR.head_sha)) == "newer-head"
    # The first account still sees the change on its next successful refresh.
    assert (await store.snapshot(ACCOUNT)).items[0].pull_request.head_sha == "head"
    first.failed.clear()
    first.prs[REF] = second.prs[REF]
    await DiffButler(store, first).sync()
    assert (await store.snapshot(ACCOUNT)).items[0].pull_request.head_sha == "newer-head"


@pytest.mark.asyncio
@pytest.mark.parametrize("repository", ["acme/api", "ACME/*"])
async def test_monitor_all_pages_without_request_membership(
    database: Database, repository: str
) -> None:
    forge = FakeForge()
    forge.discovery = Discovery((), True)
    forge.prs[REF] = replace(PR, requested_users=())
    store = SQLiteQueueStore(database)
    service = DiffButler(store, forge, monitor_repositories=(repository,))
    report = await service.sync()
    assert report.complete
    assert report.discovered == 1
    assert forge.cursors == [None, "2"]
    item = (await store.snapshot(ACCOUNT)).items[0]
    assert item.following
    assert item.sources == ()
    assert item.state == "PENDING_AI_REVIEW"
    assert await list_queue(store, view="requested") == ()
    # Turning off broad discovery retains existing monitors and reconciles closure.
    forge.prs[REF] = replace(forge.prs[REF], state="closed")
    await DiffButler(store, forge).sync()
    assert (await store.snapshot(ACCOUNT)).items[0].state == "DONE"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("repositories", "expected"),
    [
        (("acme/api",), {"acme/api"}),
        (("ACME/*", "acme/api"), {"acme/api", "acme/web"}),
        (("ACME/*", "other/api"), {"acme/api", "acme/web", "other/api"}),
    ],
)
async def test_monitoring_repository_scopes_filters_and_deduplicates(
    database: Database, repositories: tuple[str, ...], expected: set[str]
) -> None:
    forge = FakeForge()
    forge.discovery = Discovery((), True)
    forge.prs.clear()
    for name in ("acme/api", "acme/web", "other/api", "acme-other/api"):
        owner, repository = name.split("/")
        ref = replace(REF, namespace=owner, repository=repository)
        forge.prs[ref] = replace(PR, ref=ref, requested_users=())
    store = SQLiteQueueStore(database)
    report = await DiffButler(store, forge, monitor_repositories=repositories).sync()
    assert report.complete and report.discovered == len(expected)
    items = (await store.snapshot(ACCOUNT)).items
    assert {
        f"{item.pull_request.ref.namespace}/{item.pull_request.ref.repository}" for item in items
    } == expected
    assert all(item.following and not item.sources for item in items)
    assert not await list_queue(store, view="requested")
    async with database.sessions() as session:
        assert await session.scalar(select(func.count()).select_from(AIRun)) == 0


@pytest.mark.asyncio
async def test_monitor_search_failure_preserves_followed_prs(database: Database) -> None:
    class BrokenSearch(FakeForge):
        async def search_pull_requests(self, query: PRQuery, cursor: str | None = None) -> PRPage:
            raise ForgeError("Synthetic search failure")

    forge = BrokenSearch()
    store = SQLiteQueueStore(database)
    await DiffButler(store, forge).sync()
    report = await DiffButler(store, forge, monitor_repositories=("acme/api",)).sync()
    assert not report.complete
    assert report.refreshed == 1
    assert any("Synthetic search failure" in warning for warning in report.warnings)
    assert (await store.snapshot(ACCOUNT)).items[0].sources == ("user:reader",)


@pytest.mark.asyncio
@pytest.mark.parametrize("local", [False, True])
@pytest.mark.parametrize("finish", ["approved", "merged", "closed", "requested"])
async def test_post_approval_changes_stay_visible_last_without_starting_ai(
    database: Database, local: bool, finish: str
) -> None:
    forge = FakeForge()
    queue = SQLiteQueueStore(database)
    sync = DiffButler(queue, forge)
    await sync.sync()
    original = (await queue.snapshot(ACCOUNT)).items[0]
    assert original.task_id is not None
    approval = ReviewEvent("approval", NOW, "reader", "APPROVED", PR.head_sha)
    if local:
        await SQLiteReviewStore(database).mark_approved(original.task_id)
    else:
        forge.activity = ReviewActivity(ACCOUNT, reviews=(approval,))
        await sync.sync()
    assert await list_queue(queue) == ()
    # Monitoring must work after request membership disappears.
    forge.discovery = Discovery((), True)
    forge.prs[REF] = replace(PR, head_sha="after-approval")
    await sync.sync()
    changed = (await queue.snapshot(ACCOUNT)).items[0]
    assert changed.state == "DONE_PLUS" and changed.cycle == 2
    assert changed.task_id != original.task_id
    assert changed.completion_reason is None
    forge.prs[REF] = replace(PR, head_sha="another-push")
    await sync.sync()
    forge.activity = replace(forge.activity, complete=False)
    await sync.sync()
    forge.activity = replace(forge.activity, complete=True)
    await sync.sync()
    reopened = Database(str(database.url))
    try:
        saved = (await SQLiteQueueStore(reopened).snapshot(ACCOUNT)).items[0]
        assert saved.state == "DONE_PLUS" and saved.task_id == changed.task_id
        assert saved.cycle == 2
    finally:
        await reopened.close()
    second = replace(PR, ref=replace(REF, number=2), head_sha="second-pr-head")
    forge.prs[second.ref] = second
    await sync.follow_pr(second.ref)
    rows = await list_queue(queue)
    assert [row.tracked.pull_request.ref.number for row in rows] == [2, 1]
    async with database.sessions() as db:
        old = await db.get(ReviewTask, original.task_id)
        assert old is not None and old.state == "DONE"
        assert old.completed_head_sha == PR.head_sha
        assert await db.scalar(select(func.count()).select_from(CleanupJob)) == 1
        assert await db.scalar(select(func.count()).select_from(AIRun)) == 0
    if finish == "approved":
        forge.activity = ReviewActivity(
            ACCOUNT,
            reviews=(
                replace(
                    approval,
                    id="new",
                    head_sha="another-push",
                    created_at=NOW + timedelta(seconds=1),
                ),
            ),
        )
    elif finish == "requested":
        forge.activity = replace(
            forge.activity, requests=(RequestEvent("renewed", NOW + timedelta(seconds=2)),)
        )
    else:
        forge.prs[REF] = replace(forge.prs[REF], state=finish)
    await sync.sync()
    final = next(
        item for item in (await queue.snapshot(ACCOUNT)).items if item.pull_request.ref == REF
    )
    assert final.state == ("PENDING_AI_REVIEW" if finish == "requested" else "DONE")
    assert final.task_id == changed.task_id


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [10, 500])
async def test_poll_receipt_writes_do_not_scale_with_discussion_volume(
    database: Database, count: int
) -> None:
    # Receipts are written inside the poll's write lock; commenters control their count.
    statements: list[str] = []

    def record(_conn: object, _cursor: object, statement: str, *_args: object) -> None:
        statements.append(statement)

    forge = FakeForge()
    comments = tuple(
        CommentEvent(f"comment:{index}", NOW, "commenter", f"body {index}")
        for index in range(count)
    )
    forge.activity = ReviewActivity(ACCOUNT, comments=comments)
    store = SQLiteQueueStore(database)
    await DiffButler(store, forge).sync()
    event.listen(database.engine.sync_engine, "before_cursor_execute", record)
    try:
        await DiffButler(store, forge).sync()
        unchanged = len(statements)
        edited = (replace(comments[0], body="edited"), *comments[1:])
        forge.activity = ReviewActivity(ACCOUNT, comments=edited)
        statements.clear()
        await DiffButler(store, forge).sync()
        changed = len(statements)
    finally:
        event.remove(database.engine.sync_engine, "before_cursor_execute", record)
    assert unchanged <= 30 and changed <= unchanged + 2
    async with database.sessions() as session:
        payloads = (await session.scalars(select(ObservedActivity.payload_json))).all()
    assert len(payloads) == count
    assert sum('"edited"' in payload for payload in payloads) == 1
