"""Read-only forge seam. Review execution and publishing are separate capabilities."""

from typing import Protocol

from diffbutler.domain.diff import DiffIndex as DiffIndex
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
)
from diffbutler.domain.sync import ReviewActivity

# Incompleteness that recurs on every refresh (forge limits or visibility), as
# opposed to a failed request; polling reports it without failure backoff.
TEAM_ANONYMOUS = "Team review requests require authentication; only direct requests are visible"
TEAM_SCOPE_UNVERIFIED = (
    "Team visibility is token-scoped; cross-organization coverage cannot be verified"
)
TEAM_SSO = "Organization SSO restricts team visibility"
TEAM_PAGINATION_LIMIT = "Team pagination limit reached"
SEARCH_RESULT_LIMIT = "GitHub search is limited to 1,000 results; narrow the filters"
SEARCH_SSO = "Organization SSO restricts search visibility"
ACTIVITY_SSO = "Organization SSO restricts review activity visibility"
ACTIVITY_PAGINATION_LIMIT = "Review activity pagination limit reached"
LASTING_INCOMPLETENESS = frozenset(
    {
        TEAM_ANONYMOUS,
        TEAM_SCOPE_UNVERIFIED,
        TEAM_SSO,
        TEAM_PAGINATION_LIMIT,
        SEARCH_RESULT_LIMIT,
        SEARCH_SSO,
        ACTIVITY_SSO,
        ACTIVITY_PAGINATION_LIMIT,
    }
)


class ForgeError(Exception):
    """Safe diagnostic, never an HTTP body, URL with credentials, or auth output."""

    def __init__(
        self, message: str, *, status: int | None = None, retry_after: float | None = None
    ) -> None:
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


class ReadForge(Protocol):
    @property
    def id(self) -> str: ...
    async def whoami(self) -> Account: ...
    async def list_review_requests(self) -> Discovery: ...
    async def list_repositories(self, owner: str) -> tuple[str, ...]: ...
    def read_budget(self) -> ReadBudget: ...
    async def search_pull_requests(self, query: PRQuery, cursor: str | None = None) -> PRPage: ...
    async def get_pull_request(self, ref: PRRef) -> PullRequest: ...
    def ref(self, value: str) -> PRRef: ...
    async def get_review_activity(self, ref: PRRef) -> ReviewActivity: ...
    async def list_pull_request_commits(self, ref: PRRef) -> tuple[PRCommit, ...]: ...
    async def health(self) -> ForgeHealth: ...
    async def close(self) -> None: ...
