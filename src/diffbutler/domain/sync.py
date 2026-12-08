"""Durable monitoring values and pure review-cycle reconciliation."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

from diffbutler.domain.forge import Account, PRCommit, PullRequest


@dataclass(frozen=True)
class RequestEvent:
    id: str
    created_at: datetime
    # The account's team the request was addressed to, or None for a direct request.
    team: str | None = None

    @property
    def key(self) -> str:
        return f"{self.created_at.astimezone(UTC).isoformat(timespec='microseconds')}:{self.id}"


@dataclass(frozen=True)
class ReviewEvent:
    id: str
    created_at: datetime
    author: str
    state: str
    head_sha: str
    body: str = ""
    # For another user's approval: the account's requested teams that user belongs to.
    teams: tuple[str, ...] = ()

    @property
    def key(self) -> str:
        return f"{self.created_at.astimezone(UTC).isoformat(timespec='microseconds')}:{self.id}"


@dataclass(frozen=True)
class CommentEvent:
    id: str
    created_at: datetime
    author: str
    body: str
    head_sha: str = ""
    review_id: str | None = None


@dataclass(frozen=True)
class ReviewActivity:
    """Requests addressed to the authenticated account or its visible teams."""

    account: Account
    requests: tuple[RequestEvent, ...] = ()
    reviews: tuple[ReviewEvent, ...] = ()
    complete: bool = True
    warnings: tuple[str, ...] = ()
    comments: tuple[CommentEvent, ...] = ()


@dataclass(frozen=True)
class TrackedPR:
    pull_request: PullRequest
    following: bool = True
    sources: tuple[str, ...] = ()
    cycle: int = 1
    task_id: UUID | None = None
    state: str = "PENDING_AI_REVIEW"
    request_key: str = ""
    review_key: str = ""
    completion_reason: str | None = None
    completion_event: str | None = None
    activity: ReviewActivity | None = None
    refresh_pending: bool = False
    manual_after: str = ""
    opened_at: datetime | None = None
    notice: str = ""
    posted_at: datetime | None = None
    review_requested_at: datetime | None = None
    explicit_review: bool = False
    # (started, finished or None, last foreground resume of its session or None)
    # for this task's background AI runs.
    background_runs: tuple[tuple[datetime, datetime | None, datetime | None], ...] = ()


@dataclass(frozen=True)
class QueueSnapshot:
    version: int
    items: tuple[TrackedPR, ...]


# Allow for clock skew between the forge and this host around run boundaries.
BACKGROUND_SKEW = timedelta(minutes=1)


def during_background(event: ReviewEvent, tracked: TrackedPR) -> bool:
    """Whether a review was submitted while only a background run could act for the user.

    A foreground session can start only after the run ends; once resumed, the human
    may instruct the agent to post, so later reviews are attended.
    """
    return any(
        started - BACKGROUND_SKEW <= event.created_at
        and (finished is None or event.created_at <= finished + BACKGROUND_SKEW)
        and not (resumed is not None and started <= resumed <= event.created_at)
        for started, finished, resumed in tracked.background_runs
    )


def stale_request(tracked: TrackedPR, cutoff: datetime) -> bool:
    """Whether a pending PR's newest review request predates the cutoff, unacted on.

    A PR with no recorded request, a started AI run, or a review by the account
    since that request is never stale.
    """
    activity = tracked.activity
    if tracked.state != "PENDING_AI_REVIEW" or tracked.background_runs or activity is None:
        return False
    request = max(activity.requests, key=lambda event: event.key, default=None)
    if request is None or request.created_at >= cutoff:
        return False
    login = activity.account.login.lower()
    return not any(
        event.author.lower() == login and event.created_at > request.created_at
        for event in activity.reviews
    )


def team_approved(tracked: TrackedPR) -> bool:
    """Whether a pending PR requested only through teams is approved for each of them.

    Each team needs an approval by a member, given after the team's newest request,
    that is still the member's latest decisive review. A direct request to the
    account, a started AI run, or a request source missing from the saved activity
    keeps the PR visible.
    """
    activity = tracked.activity
    if tracked.state != "PENDING_AI_REVIEW" or tracked.background_runs or activity is None:
        return False
    login = activity.account.login.lower()
    if login in tracked.pull_request.requested_users or any(
        request.team is None for request in activity.requests
    ):
        return False
    requested: dict[str, datetime] = {}
    for request in activity.requests:
        if request.team is not None:
            requested[request.team] = max(
                requested.get(request.team, request.created_at), request.created_at
            )
    if any(
        not source.startswith("team:") or source.removeprefix("team:") not in requested
        for source in tracked.sources
    ):
        return False
    latest: dict[str, ReviewEvent] = {}
    for event in activity.reviews:
        author = event.author.lower()
        if (
            author != login
            and event.state in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}
            and (author not in latest or event.key > latest[author].key)
        ):
            latest[author] = event
    approvals = [event for event in latest.values() if event.state == "APPROVED"]
    return bool(requested) and all(
        any(team in event.teams and event.created_at > since for event in approvals)
        for team, since in requested.items()
    )


def merges_only(commits: tuple[PRCommit, ...], old_head: str, new_head: str) -> bool:
    """Whether every PR commit added since the old head is a merge commit.

    Merging the base adds only a merge commit, since the merged commits are already
    in the base; so does merging a stack's parent branch whose own new commits are
    merges. A rewritten history loses the old head.
    """
    by_sha = {commit.sha: commit for commit in commits}
    if old_head not in by_sha or new_head not in by_sha:
        return False
    seen: set[str] = set()
    pending = [old_head]
    while pending:
        sha = pending.pop()
        if sha in by_sha and sha not in seen:
            seen.add(sha)
            pending.extend(by_sha[sha].parents)
    added = [commit for commit in commits if commit.sha not in seen]
    return bool(added) and all(len(commit.parents) > 1 for commit in added)


def reconcile(
    previous: TrackedPR | None,
    pr: PullRequest,
    activity: ReviewActivity,
    sources: tuple[str, ...],
    *,
    merge_only: bool = False,
) -> TrackedPR:
    """Observe only complete activity; never dispatch AI or trust posting claims.

    `merge_only` says the new head adds only merge commits; it keeps a PR waiting
    on its author, since merging the base rarely addresses review comments.
    """
    current = previous or TrackedPR(pr)
    request = max(activity.requests, key=lambda event: event.key, default=None)
    by_account = [
        event
        for event in activity.reviews
        if event.author.lower() == activity.account.login.lower()
        and event.state in {"APPROVED", "CHANGES_REQUESTED", "DISMISSED", "COMMENTED"}
    ]
    # The background agent holds the user's forge credentials and only its prompt
    # forbids posting. Reviews submitted while a background run was active are
    # never taken as the human's approval or feedback, though they are consumed.
    unattended: list[ReviewEvent] = []
    own_reviews: list[ReviewEvent] = []
    for event in by_account:
        (unattended if during_background(event, current) else own_reviews).append(event)
    review = max(own_reviews, key=lambda event: event.key, default=None)
    latest = max(by_account, key=lambda event: event.key, default=None)
    request_key = request.key if request and activity.complete else current.request_key
    review_key = latest.key if latest and activity.complete else current.review_key
    # Watermarks never move backwards when access or remote history changes.
    request_key = max(current.request_key, request_key)
    review_key = max(current.review_key, review_key)
    head_changed = previous is not None and pr.head_sha != previous.pull_request.head_sha
    requested_again = (
        previous is not None
        and request_key > previous.request_key
        and request is not None
        and (
            current.review_requested_at is None or request.created_at > current.review_requested_at
        )
    )
    changed = head_changed or requested_again
    hidden = current.state == "DONE" and current.completion_reason == "local_hidden"
    if hidden:
        # A hidden PR stays hidden through pushes and team requests; only a new
        # request addressed to the account itself shows it again.
        direct = max(
            (event for event in activity.requests if event.team is None),
            key=lambda event: event.key,
            default=None,
        )
        requested_again = changed = (
            previous is not None
            and activity.complete
            and direct is not None
            and direct.key > previous.request_key
            and (
                current.review_requested_at is None
                or direct.created_at > current.review_requested_at
            )
        )
    result = replace(
        current,
        pull_request=pr,
        sources=sources,
        request_key=request_key,
        review_key=review_key,
        activity=activity if activity.complete else current.activity,
        refresh_pending=not activity.complete,
    )
    if (
        changed
        and pr.state == "open"
        and merge_only
        and not requested_again
        and current.state == "PENDING_AUTHOR_CHANGES"
    ):
        result = replace(result, notice="Merge commits only; still waiting on the author")
    elif changed and pr.state == "open":
        changed_after_approval = (
            head_changed
            and not requested_again
            and (
                current.state == "DONE_PLUS"
                or (
                    current.state == "DONE"
                    and current.completion_reason in {"own_approval", "local_approval"}
                )
            )
        )
        result = replace(
            result,
            state="DONE_PLUS" if changed_after_approval else "PENDING_AI_REVIEW",
            completion_reason=None,
            completion_event=None,
            cycle=current.cycle + (current.state == "DONE"),
            task_id=None if current.state == "DONE" else current.task_id,
            following=current.following or hidden,
            notice="Requested directly; no longer hidden"
            if hidden
            else "Review requested again"
            if requested_again
            else "New commits detected",
            posted_at=None if current.state == "DONE" else current.posted_at,
        )
    feedback = (
        previous is not None
        and current.activity is not None
        and not changed
        and activity.complete
        and review is not None
        and review.state in {"COMMENTED", "CHANGES_REQUESTED"}
        and review.head_sha == pr.head_sha
        and review.key > max(current.review_key, current.manual_after)
        and (request is None or review.created_at > request.created_at)
    )
    if result.state != "DONE" and feedback:
        count = (
            sum(comment.review_id == review.id for comment in activity.comments) if review else 0
        )
        result = replace(
            result,
            state="PENDING_AUTHOR_CHANGES",
            notice=f"Posted review detected · {count} comments",
            posted_at=review.created_at if review else current.posted_at,
        )
    elif not changed and activity.complete and current.activity is not None:
        known = {comment.id for comment in current.activity.comments}
        count = sum(comment.id not in known for comment in activity.comments)
        if count:
            result = replace(result, notice=f"New discussion activity · {count} comments")
        else:
            known_reviews = {event.id for event in current.activity.reviews}
            new_reviews = sum(event.id not in known_reviews for event in activity.reviews)
            if new_reviews:
                result = replace(result, notice=f"New review activity · {new_reviews} reviews")
    if (
        activity.complete
        and pr.state == "open"
        and any(event.key > current.review_key for event in unattended)
    ):
        result = replace(
            result,
            notice="Your account posted a review during a background AI run; it was not "
            "counted. Check the PR, then mark it approved if the review is yours",
        )
    decisive = max(
        (event for event in own_reviews if event.state != "COMMENTED"),
        key=lambda event: event.key,
        default=None,
    )
    approval = (
        activity.complete
        and decisive is not None
        and decisive.state == "APPROVED"
        and decisive.head_sha == pr.head_sha
        and (previous is None or decisive.key > previous.review_key)
        and (request is None or decisive.created_at > request.created_at)
    )
    if pr.state == "merged" and result.state in {"FINDINGS_TRIAGE", "FINDINGS_TRIAGE_MERGED"}:
        # Findings may still need follow-up work after a merge; keep the cycle active.
        if result.state == "FINDINGS_TRIAGE":
            result = replace(result, state="FINDINGS_TRIAGE_MERGED", notice="Merged with findings")
    elif result.state != "DONE" and (pr.state != "open" or approval):
        result = replace(
            result,
            state="DONE",
            completion_reason=pr.state if pr.state != "open" else "own_approval",
            completion_event=decisive.key if approval and decisive else pr.state,
        )
    return result
