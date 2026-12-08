"""Textual dashboard over the same configured core used by the CLI."""

import asyncio
import logging
from collections.abc import Awaitable
from datetime import UTC, datetime
from pathlib import Path
from typing import ClassVar, Literal
from uuid import UUID

from rich.cells import cell_len
from rich.text import Text
from textual.app import ComposeResult
from textual.binding import BindingsMap, BindingType
from textual.containers import VerticalScroll
from textual.coordinate import Coordinate
from textual.events import Resize
from textual.screen import ModalScreen
from textual.timer import Timer
from textual.widgets import Button, DataTable, Footer, Header, Input, Static

from diffbutler.config.editor import ConfigEditor
from diffbutler.config.settings import ConfigError, Settings, load_settings
from diffbutler.core.dashboard import (
    CycleDetail,
    DashboardRow,
    HistoryFilter,
    Poller,
    SortSpec,
    cancel_task_configured,
    column_value,
    dashboard_rows,
    detail_configured,
    diff_configured,
    history_configured,
    log_configured,
    pause_configured,
    poll_configured,
    preferences_configured,
    save_sort_configured,
    sort_rows,
    state_configured,
    statistics_configured,
    toggle_monitoring_configured,
)
from diffbutler.core.managed import (
    approved_configured,
    cleanup_configured,
    handoff_configured,
    reset_task_configured,
    review_configured,
    reviewer_choices_configured,
)
from diffbutler.core.native import foreground_environment
from diffbutler.core.sync import PullRequestRow
from diffbutler.core.updates import CHECK_INTERVAL_S, UpdateCheckError, check_for_update
from diffbutler.domain.dashboard import STATE_LABELS, CycleRecord
from diffbutler.domain.review import ReviewConflict
from diffbutler.forges.base import ForgeError
from diffbutler.reviewers.process import HostBootError
from diffbutler.sources.git import SourceError
from diffbutler.ui.statistics import format_statistics
from diffbutler.ui.tui.app import TerminalApp
from diffbutler.ui.tui.browse import BrowseScreen
from diffbutler.ui.tui.browser import open_browser
from diffbutler.ui.tui.foreground import run_foreground
from diffbutler.ui.tui.review_prompt import ReviewPrompt
from diffbutler.ui.tui.settings import SettingsScreen


def safe(value: object) -> str:
    return "".join(char if char.isprintable() or char == "\n" else " " for char in str(value))


def queue_widths(
    ids: list[str], labels: list[str], data: list[tuple[str, tuple[str, ...]]], width: int
) -> list[int]:
    """Fit columns in terminal cells, reserving the remaining space for the title."""
    widths = [
        max(cell_len(label), *(cell_len(cells[index]) for _, cells in data))
        if data
        else cell_len(label)
        for index, label in enumerate(labels)
    ]
    if "author" in ids:
        index = ids.index("author")
        widths[index] = min(16, widths[index])
    available = max(80, width) - 2 * len(ids)
    if "title" in ids:
        index = ids.index("title")
        widths[index] = max(1, available - sum(widths) + widths[index])
    while sum(widths) > available:
        index = widths.index(max(widths))
        widths[index] -= 1
    return widths


def queue_cell(value: str, column: str, width: int) -> Text:
    value = safe(value).replace("\n", " ")
    if column == "author" and len(value) > 15:
        value = value[:15] + "…"
    text = Text(value, no_wrap=True, overflow="ellipsis")
    text.truncate(width, overflow="ellipsis")
    return text


def detail_metadata(detail: CycleDetail) -> list[str]:
    cycle = detail.cycle
    run = cycle.runs[-1] if cycle.runs else None
    result = next((result for result in detail.results if run and result.run_id == run.id), None)
    findings = str(len(result.document.findings)) if result and result.document else "—"
    if result and result.markdown is not None:
        findings = "Read review drafts"
    age_hours = (datetime.now(UTC) - cycle.pull_request.created_at).total_seconds() / 3600
    return [
        f"AI Status: {run.status if run else 'Not started'}",
        *([f"Reason: {run.status_reason}"] if run and run.status_reason else []),
        f"Findings: {findings}",
        f"Age: {age_hours:.0f}h",
    ]


def describe(detail: CycleDetail) -> str:
    cycle = detail.cycle
    pr = cycle.pull_request
    lines = [
        f"{pr.ref.namespace}/{pr.ref.repository}#{pr.ref.number} · cycle {cycle.cycle}",
        pr.title,
        pr.url,
        *detail_metadata(detail),
        f"Current/saved head: {pr.head_sha}",
        f"Completion: {cycle.completion_reason or 'unfinished'} · {cycle.completed_at or ''}",
        f"Cleanup: {cycle.cleanup_status} · {cycle.cleanup_error or ''}",
    ]
    for session in cycle.sessions:
        lines.append(f"Session: {session.display_name} · {session.status}")
    for run in cycle.runs:
        lines.append(f"\nReviewed {run.head_sha} · {run.reviewer_id} · {run.status}")
        if run.status_reason:
            lines.append(f"Reason: {run.status_reason}")
        result = next((result for result in detail.results if result.run_id == run.id), None)
        if result is None:
            continue
        if result.error:
            lines.append(result.error)
        if result.markdown is not None:
            lines.extend(["\nReview drafts:", result.markdown])
        if result.document:
            orientation = result.document.orientation
            lines.extend(["\nIntent: " + orientation.intent, "Shape: " + orientation.shape])
            for location in orientation.look_here:
                lines.append(f"Look here: {location.path}:{location.line} · {location.why}")
            lines.extend("Low risk: " + item for item in orientation.low_risk)
            lines.extend("Unverified: " + item for item in orientation.unverified)
            if not result.document.findings:
                lines.append("No issues found — ready for your human review.")
            for finding in result.document.findings:
                lines.extend(
                    [
                        f"\n{finding.severity} · {finding.path}:{finding.line}",
                        finding.title,
                        finding.body,
                    ]
                )
    if cycle.cleanup_status == "succeeded":
        lines.append(
            "\nTemporary sources, native session and raw output deleted; analysis retained."
        )
    for receipt in cycle.receipts:
        lines.append(
            f"\nForge {receipt.id} · {receipt.author} · {receipt.created_at}\n{receipt.body}"
        )
    return safe("\n".join(lines))


def preview_summary(detail: CycleDetail) -> str:
    cycle = detail.cycle
    pr = cycle.pull_request
    lines = [
        f"#{pr.ref.number} {pr.title}",
        f"Repository: {pr.ref.namespace}/{pr.ref.repository}",
        *detail_metadata(detail),
    ]
    run = cycle.runs[-1] if cycle.runs else None
    result = next((result for result in detail.results if run and result.run_id == run.id), None)
    if result and result.markdown is not None:
        lines.append("Review ready · Enter to read drafts · c to check findings")
        lines.append(result.markdown)
    elif result and result.document:
        doc = result.document
        lines.append(
            "No issues found — your turn."
            if not doc.findings
            else f"{len(doc.findings)} findings · c to check findings"
        )
        lines.append("Intent: " + doc.orientation.intent)
        lines.extend(
            f"Look here: {item.path}:{item.line} · {item.why}" for item in doc.orientation.look_here
        )
        lines.extend("Unverified: " + item for item in doc.orientation.unverified)
        lines.extend(
            f"{item.severity}: {item.title} · {item.path}:{item.line}" for item in doc.findings
        )
    elif result and result.error:
        lines.append(result.error)
    if run:
        lines.append(f"Analyzed {run.head_sha[:12]} · current {pr.head_sha[:12]} · {run.status}")
        session = next(
            (session for session in cycle.sessions if session.id == run.session_id), None
        )
        if session:
            lines.append("Session: " + session.display_name)
    if cycle.opened_at:
        lines.append("Ready to approve chosen · " + cycle.opened_at.isoformat())
    lines.append("Enter for full orientation, findings, receipts and cleanup status.")
    return safe("\n".join(lines))


class DetailScreen(ModalScreen[None]):
    BINDINGS: ClassVar[list[BindingType]] = [("escape", "dismiss", "Back")]
    CSS = "DetailScreen { padding: 2 4; } VerticalScroll { background: $surface; padding: 1 2; }"

    def __init__(self, content: str) -> None:
        super().__init__()
        self.content = content

    def compose(self) -> ComposeResult:
        with VerticalScroll():
            yield Static(Text(self.content))
        yield Footer()


class UpdateBadge(Static):
    """Newer-release notice in the header's right slot, which the dashboard leaves empty."""

    DEFAULT_CSS = """
    UpdateBadge {
        dock: right;
        width: auto;
        min-width: 10;
        padding: 0 1;
        content-align: center middle;
        text-wrap: nowrap;
        color: $text-warning;
        text-style: bold;
    }
    """


class DashboardHeader(Header):
    def compose(self) -> ComposeResult:
        # Textual's header ends with an empty clock-sized space when the clock is off.
        *widgets, _ = super().compose()
        yield from widgets
        yield UpdateBadge("", id="update", markup=False)


class Dashboard(TerminalApp):
    TITLE = "DiffButler"
    BINDINGS: ClassVar[list[BindingType]] = [
        ("o", "open_in_browser", "Open PR"),
        ("w", "mark_waiting_for_author", "Wait for author"),
        ("a", "mark_ready_to_approve", "Ready to approve"),
        ("r", "run_review", "Review"),
        ("n", "next_reviewer", "Next reviewer"),
        ("c", "resume_session", "Check findings"),
        ("m", "mark_approved", "Mark approved"),
        ("k", "reset_pr", "Reset PR"),
        ("H", "hide_pr", "Hide PR"),
        ("h", "view_history", "History"),
        ("t", "statistics", "Statistics"),
        ("b", "browse_prs", "Browse all PRs"),
        ("A", "toggle_monitoring", "Monitor all PRs"),
        ("ctrl+r", "refresh", "Refresh"),
        ("ctrl+u", "check_for_updates", "Check for updates"),
        ("R", "review_pr", "Review PR…"),
        ("space", "primary_action", "Next action"),
        ("enter", "open_detail", "Detail"),
        ("D", "view_diff", "Pinned diff"),
        ("L", "view_run_log", "Run log"),
        ("C", "cleanup_session", "Retry cleanup"),
        ("s", "sort", "Sort"),
        ("S", "reverse_sort", "Reverse"),
        ("f", "cycle_filter_preset", "View"),
        ("/", "filter", "Filter"),
        ("ctrl+c", "cancel_review", "Cancel review"),
        ("P", "toggle_pause", "Pause AI dispatch"),
        ("y", "copy_url", "Copy URL"),
        ("comma", "settings", "Settings"),
        ("?", "help", "Help"),
        ("q", "quit", "Quit"),
    ]
    CSS = """
    #queue { height: 1fr; }
    #status { height: 2; }
    #preview-scroll { height: 4; overflow-x: hidden; }
    #preview { width: 100%; height: auto; padding: 0 2; }
    #primary { dock: bottom; width: 100%; }
    """

    def __init__(self, path: Path | None, settings: Settings, *, offline: bool = False) -> None:
        super().__init__()
        self.path = path
        self.settings = settings
        self.offline = offline
        self.rows: dict[str, DashboardRow] = {}
        self.history: dict[str, CycleRecord] = {}
        self.view = settings.ui.default_filter
        if self.view not in {"active", "requested", "following", "triage", "posted", "history"}:
            self.view = "active"
        self.sort = SortSpec(column=settings.ui.sort_by, descending=settings.ui.sort_desc)
        self.attached = False
        self.attaching = False
        self.ai_paused = False
        self.monitor_all_prs = False
        self.reload_lock = asyncio.Lock()
        self.sync_lock = asyncio.Lock()
        self.preference_lock = asyncio.Lock()
        self.refresh_notices: set[str] = set()
        self.review_tasks: dict[str, asyncio.Task[None]] = {}
        self.pending_review_requests: set[str] = set()
        self.resetting_tasks: set[str] = set()
        self.current_reviewer: str | None = None
        self.poller = Poller(self.sync, settings.effective_poll_interval_s)
        self.ready = False
        self.closing = False
        self.preview_content = ""
        # Set when a reload removed the selected PR and moved the cursor to another row.
        self.moved_selection: str | None = None
        self.loaded_scope: tuple[str, str] | None = None
        self.update_timer: Timer | None = None
        self.announced_update: str | None = None
        # State labels of the last queue load, used to ring on entering a ui.bell_on state.
        self.bell_scope: tuple[str, str] | None = None
        self.bell_states: dict[str, str] = {}
        # A state chosen here, with the queue read count once the choice was saved:
        # reaching it does not ring, and the first later read settles it.
        self.chosen_states: dict[str, tuple[str, int | None]] = {}
        self.queue_reads = 0
        # Includes bindings Textual adds while constructing the app, such as the palette.
        self.default_bindings: BindingsMap = self._bindings.copy()

    def compose(self) -> ComposeResult:
        yield DashboardHeader()
        yield Static("Local queue", id="status", markup=False)
        yield Input(
            placeholder="Filter by repository, number, title or author", id="filter", compact=True
        )
        yield DataTable[Text](cursor_type="row", id="queue")
        with VerticalScroll(id="preview-scroll"):
            yield Static("Select a PR", id="preview", markup=False)
        yield Button("Select a PR", id="primary")
        yield Footer()

    def apply_key_bindings(self) -> None:
        """Start from the constructed bindings so saved settings replace earlier choices."""
        self._bindings: BindingsMap = self.default_bindings.copy()
        for index in range(1, min(9, len(self.settings.ui.columns)) + 1):
            self._bindings.bind(str(index), f"sort_column({index - 1})", "Sort column", show=False)
        for action, keys in self.settings.keys.items():
            if action in self.actions():
                for key, bindings in list(self._bindings.key_to_bindings.items()):
                    self._bindings.key_to_bindings[key] = [
                        binding for binding in bindings if binding.action != action
                    ]
                self._bindings.bind(",".join(keys), action, action.replace("_", " "))
        self.refresh_bindings()

    def actions(self) -> list[str]:
        return [binding[1] for binding in self.BINDINGS if isinstance(binding, tuple)]

    async def on_mount(self) -> None:
        self.apply_key_bindings()
        choices, default = await reviewer_choices_configured(self.path)
        self.current_reviewer = default if default in choices else next(iter(choices), None)
        self.status(
            f"Current AI reviewer: {self.current_reviewer or 'not configured'} - n to change"
        )
        preferences = await preferences_configured(self.path)
        self.ai_paused = preferences.get("reviews_paused") == "true"
        self.monitor_all_prs = preferences.get("monitor_all_prs") == "true"
        if (
            preferences.get("sort_by") in self.settings.ui.columns
            or preferences.get("sort_by") == "attention"
        ):
            self.sort = SortSpec(
                column=preferences["sort_by"], descending=preferences.get("sort_desc") == "true"
            )
        self.query_one(DataTable[Text]).focus()
        self.ready = True
        await self.reload()
        self.set_interval(1, self.local_tick)
        self.schedule_update_checks()
        if not self.offline:
            self.run_worker(self.poller.run(), name="forge polling", exit_on_error=False)
        if self.settings.ui.default_filter == "all":
            self.action_browse_prs()

    def selected_key(self) -> str | None:
        if len(self.screen_stack) > 1:
            return None
        table = self.query_one(DataTable[Text])
        if not table.row_count:
            return None
        return str(table.coordinate_to_cell_key(table.cursor_coordinate).row_key.value)

    def selected(self) -> DashboardRow | None:
        return self.rows.get(self.selected_key() or "")

    def status(self, message: str) -> bool:
        """Show a message unless a session or another screen hides the status line."""
        if not self.attached and len(self.screen_stack) == 1:
            self.query_one("#status", Static).update(safe(message))
            return True
        return False

    def refresh_status_once(self, message: str) -> None:
        if (
            message not in self.refresh_notices
            and not self.attached
            and len(self.screen_stack) == 1
        ):
            self.status(message)
            self.refresh_notices.add(message)

    async def local_tick(self) -> None:
        if self.ready and not self.closing and not self.attached and not self.reload_lock.locked():
            # Timer callbacks share the keyboard message pump. Database reads
            # must not hold it while reviews are starting or changing state.
            self.run_worker(self.reload(), group="queue-refresh", exit_on_error=False)

    def on_resize(self, _: Resize) -> None:
        if self.ready:
            self.call_after_refresh(self.local_tick)

    async def reload(self) -> None:
        if self.attached or self.closing or len(self.screen_stack) > 1:
            return
        async with self.reload_lock:
            if self.attached or self.closing or len(self.screen_stack) > 1:
                return
            text = self.query_one(Input).value
            view = self.view
            sort = self.sort
            started: int | None = None  # This queue read's number; history is not a queue.
            if view == "history":
                cycles = await history_configured(self.path, HistoryFilter())
                self.history = {
                    str(cycle.task_id): cycle
                    for cycle in cycles
                    if text.lower()
                    in (
                        f"{cycle.pull_request.title} {cycle.pull_request.ref.namespace}/"
                        f"{cycle.pull_request.ref.repository}#{cycle.pull_request.ref.number} "
                        f"{cycle.completion_reason}"
                    ).lower()
                }
                data = [
                    (
                        key,
                        (
                            cycle.pull_request.title,
                            f"Cycle {cycle.cycle}",
                            cycle.completion_reason or "",
                            cycle.cleanup_status,
                        ),
                    )
                    for key, cycle in self.history.items()
                ]
                columns = ["PR", "Cycle", "Completion", "Cleanup"]
                column_ids = ["title", "cycle", "completion", "cleanup"]
            else:
                self.queue_reads += 1
                started = self.queue_reads
                rows = sort_rows(await dashboard_rows(self.path, view, text), sort)
                for row in rows:
                    if row.run_status in {"queued", "running"}:
                        self.pending_review_requests.discard(str(row.row.tracked.task_id))
                self.rows = {str(row.row.tracked.task_id): row for row in rows}
                data = [
                    (key, tuple(self.cell(row, column) for column in self.settings.ui.columns))
                    for key, row in self.rows.items()
                ]
                columns = [
                    " ".join(
                        {"number": "PR", "ai": "AI", "ci": "CI", "url": "URL"}.get(
                            word, word.title()
                        )
                        for word in column.split("_")
                    )
                    + (
                        (" ▼" if self.sort.descending else " ▲")
                        if column == self.sort.column
                        else ""
                    )
                    for column in self.settings.ui.columns
                ]
                column_ids = self.settings.ui.columns
            if (
                self.attached
                or self.closing
                or len(self.screen_stack) > 1
                or view != self.view
                or sort != self.sort
                or text != self.query_one(Input).value
            ):
                return
            if started is not None:
                self.ring_on_state_changes((view, text), started)
            else:
                self.bell_scope = None  # Leaving history is a view change.
            table = self.query_one(DataTable[Text])
            wide = self.size.width >= 80
            table.styles.overflow_x = "hidden" if wide else "auto"
            table.styles.overflow_y = "hidden" if wide else "auto"
            widths = queue_widths(column_ids, columns, data, self.size.width)
            selected = self.selected_key()
            old_cursor = table.cursor_row
            # Update cells in place while identity/order is unchanged.
            keys = [key for key, _ in data]
            existing = [
                str(table.coordinate_to_cell_key(Coordinate(index, 0)).row_key.value)
                for index in range(table.row_count)
            ]
            if (
                keys != existing
                or [str(column.label) for column in table.columns.values()] != columns
                or [column.width for column in table.columns.values()] != widths
            ):
                table.clear(columns=True)
                for label, width in zip(columns, widths, strict=True):
                    table.add_column(label, width=width)
                for key, cells in data:
                    table.add_row(
                        *(
                            queue_cell(value, column, width)
                            for value, column, width in zip(cells, column_ids, widths, strict=True)
                        ),
                        key=key,
                    )
                table.move_cursor(
                    row=keys.index(selected)
                    if selected in keys
                    else min(old_cursor, max(0, len(keys) - 1))
                )
                # Only a refresh of the same view and filter moves the cursor unasked.
                if (
                    selected is not None
                    and selected not in keys
                    and keys
                    and self.loaded_scope == (view, text)
                ):
                    self.moved_selection = self.selected_key()
            else:
                for index, (_, cells) in enumerate(data):
                    for col, value in enumerate(cells):
                        content = queue_cell(value, column_ids[col], widths[col])
                        if table.get_cell_at(Coordinate(index, col)) != content:
                            table.update_cell_at(Coordinate(index, col), content)
            self.loaded_scope = (view, text)
            mode = "offline" if self.offline else "paused" if self.poller.paused else "live"
            scope = "all open PRs" if self.monitor_all_prs else "review requests"
            self.sub_title = f"{self.view} · {len(keys)} PRs · {mode} · Monitoring: {scope}" + (
                " · AI paused" if self.ai_paused else ""
            )
            await self.preview()

    def ring_on_state_changes(self, scope: tuple[str, str], started: int) -> None:
        """Ring once when a row of the same view and filter enters a ui.bell_on state.

        A first load, a changed view or filter, and a state chosen here stay silent.
        """
        # Saved states only: a review requested here shows as queued before it is saved.
        states = {
            key: STATE_LABELS.get(row.row.tracked.state, "") for key, row in self.rows.items()
        }
        ring = False
        for key, label in states.items():
            if key in self.chosen_states:
                chosen, saved = self.chosen_states[key]
                if label == chosen or (saved is not None and started > saved):
                    del self.chosen_states[key]
                if label == chosen:
                    continue
            if (
                scope == self.bell_scope
                and label != self.bell_states.get(key)
                and label in self.settings.ui.bell_on
            ):
                ring = True
        if ring:
            self.bell()
        self.bell_scope, self.bell_states = scope, states

    def cell(self, row: DashboardRow, column: str) -> str:
        value = column_value(row, column)
        if str(row.row.tracked.task_id) in self.pending_review_requests and column in {
            "state",
            "ai_status",
        }:
            value = "queued"
        if column == "age" and isinstance(value, (int, float)):
            return f"{value / 3600:.0f}h"
        if column == "max_severity":
            return row.max_severity or "—"
        if column == "state" and row.row.tracked.refresh_pending:
            return safe(value) + " -"
        return safe(value) if value is not None else "—"

    async def preview(self) -> None:
        key = self.selected_key()
        if key is None:
            self.preview_content = ""
            self.query_one("#preview", Static).update("No PRs in this view.")
            self.query_one(Button).label = "Select a PR"
            return
        row = self.selected() if self.view != "history" else None
        label = (
            "Open historical PR"
            if self.view == "history"
            else "Review queued · Ctrl+C to cancel"
            if key in self.pending_review_requests
            else {
                "PENDING_AI_REVIEW": "Start AI review",
                "FINDINGS_TRIAGE": "Discuss findings",
                "FINDINGS_TRIAGE_MERGED": "Discuss findings",
                "PENDING_AUTHOR_CHANGES": "Discuss findings",
                "QUEUED": "Review queued · Ctrl+C to cancel",
                "AI_RUNNING": "Review running · Ctrl+C to cancel",
            }.get(row.row.tracked.state if row else "", "Open PR in browser")
        )
        self.query_one(Button).label = label
        if self.selected_key() != key or self.attached:
            return
        if not self.settings.ui.preview_pane:
            return
        detail = await detail_configured(self.path, UUID(key))
        if self.selected_key() == key and not self.attached:
            notice = row.row.tracked.notice + "\n" if row else ""
            content = notice + (
                describe(detail) if self.view == "history" else preview_summary(detail)
            )
            if content != self.preview_content:
                self.query_one("#preview", Static).update(
                    Text(content, no_wrap=False, overflow="fold")
                )
                self.preview_content = content

    async def on_data_table_row_selected(self, event: DataTable.RowSelected) -> None:
        if len(self.screen_stack) == 1:
            event.stop()
            self.action_open_detail()

    async def on_data_table_row_highlighted(self, _: DataTable.RowHighlighted) -> None:
        # Compare the current selection, not the event: a rebuild's highlights arrive
        # after the reload that moved the cursor.
        if self.selected_key() != self.moved_selection:
            self.moved_selection = None
        if not self.reload_lock.locked() and not self.attached and len(self.screen_stack) == 1:
            self.run_worker(
                self.preview(), group="selection-preview", exclusive=True, exit_on_error=False
            )

    def on_input_changed(self, _: Input.Changed) -> None:
        if self.ready and len(self.screen_stack) == 1:
            self.run_worker(self.reload(), group="queue-refresh", exit_on_error=False)

    def on_input_submitted(self, _: Input.Submitted) -> None:
        self.query_one(DataTable[Text]).focus()

    def action_filter(self) -> None:
        self.query_one(Input).focus()

    async def on_button_pressed(self, _: Button.Pressed) -> None:
        self.action_primary_action()

    def start(self, operation: Awaitable[None], *, message: str | None = None) -> None:
        if message is not None:
            self.status(message)
        self.run_worker(self.guarded(operation), exit_on_error=False)

    async def guarded(self, operation: Awaitable[None]) -> None:
        try:
            await operation
        except (ForgeError, ConfigError, SourceError, ReviewConflict, HostBootError) as exc:
            logging.getLogger(__name__).exception("Dashboard operation failed")
            self.status(f"Operation failed: {exc}")
        except Exception as exc:
            logging.getLogger(__name__).exception("Dashboard operation failed")
            self.status(f"Operation failed ({type(exc).__name__}); see diagnostic log for details.")
        finally:
            if not self.attached:
                await self.reload()

    async def sync(self) -> None:
        if self.sync_lock.locked():
            return
        async with self.sync_lock:
            try:
                self.refresh_status_once(
                    "Refreshing GitHub; requests are paced to respect rate limits."
                )
                logging.getLogger(__name__).debug("Forge sync started")
                observations = await self.poller.refresh_observed(
                    lambda: poll_configured(self.path)
                )
                quota = observations.minimum_core
                logging.getLogger(__name__).info(
                    "Forge sync completed limit=%s remaining=%s",
                    quota.limit if quota else None,
                    quota.remaining if quota else None,
                )
                self.refresh_status_once("Forge refreshed")
            except ForgeError as exc:
                logging.getLogger(__name__).exception("Forge sync failed")
                self.status(f"Refresh pending: {exc}. Previous evidence retained.")
                raise
            except Exception:
                logging.getLogger(__name__).exception("Forge sync failed")
                self.status("Refresh pending; previous evidence retained. Polling will retry.")
                raise
            finally:
                if not self.attached:
                    await self.reload()

    def schedule_update_checks(self) -> None:
        """Check at startup and daily while enabled; offline mode checks only on request."""
        enabled = self.settings.general.check_for_updates and not self.offline
        if enabled and self.update_timer is None:
            self.update_timer = self.set_interval(
                CHECK_INTERVAL_S, lambda: self.start_update_check(manual=False)
            )
            self.start_update_check(manual=False)
        elif not enabled and self.update_timer is not None:
            self.update_timer.stop()
            self.update_timer = None
            self.query_one(UpdateBadge).update("")

    def start_update_check(self, *, manual: bool) -> None:
        """A manual check replaces a running one; an automatic check defers to it."""
        if not manual and any(
            worker.group == "update-check" and not worker.is_finished for worker in self.workers
        ):
            return
        self.run_worker(
            self.update_check(manual=manual),
            group="update-check",
            exclusive=manual,
            exit_on_error=False,
        )

    async def update_check(self, *, manual: bool) -> None:
        try:
            result = await check_for_update()
        except UpdateCheckError as exc:
            logging.getLogger(__name__).warning("Update check failed: %s", exc)
            if manual:
                self.status(f"Update check failed: {exc}")
            return
        logging.getLogger(__name__).info(
            "Update check installed=%s latest=%s", result.installed, result.latest
        )
        if not manual and self.update_timer is None:
            return  # Automatic checks were turned off while this one was running.
        self.query_one(UpdateBadge).update(f"↑ {safe(result.latest)}" if result.available else "")
        if result.available and (manual or result.latest != self.announced_update):
            # A hidden status line leaves the notice for the next check to repeat.
            if self.status(
                f"DiffButler {result.latest} is available (installed {result.installed})."
            ):
                self.announced_update = result.latest
        elif manual:
            self.status(f"DiffButler {result.installed} is up to date.")

    def action_check_for_updates(self) -> None:
        self.status("Checking PyPI for a newer DiffButler…")
        self.start_update_check(manual=True)

    def action_refresh(self) -> None:
        self.start(self.sync(), message="Refreshing GitHub…")

    async def open_pr_url(self, url: str) -> None:
        """Only open the PR: no state change and no cursor movement."""
        try:
            opened = await open_browser(url, self.settings.ui.browser_command)
        except OSError, TimeoutError:
            opened = False
        if not opened:
            self.copy_to_clipboard(url)
            self.status(f"Open this URL (copied if supported): {url}")

    def action_open_in_browser(self) -> None:
        key = self.selected_key() or ""
        cycle = self.history.get(key) if self.view == "history" else None
        row = self.selected() if self.view != "history" else None
        url = cycle.pull_request.url if cycle else row.row.tracked.pull_request.url if row else ""
        if url:
            self.start(self.open_pr_url(url), message="Opening PR…")

    def action_copy_url(self) -> None:
        key = self.selected_key()
        cycle = self.history.get(key or "") if self.view == "history" else None
        row = self.selected()
        url = cycle.pull_request.url if cycle else row.row.tracked.pull_request.url if row else ""
        if url:
            self.copy_to_clipboard(url)
            self.status(url)

    async def state_action(
        self, row: DashboardRow, choice: Literal["waiting", "ready", "approved"]
    ) -> None:
        pr = row.row.tracked.pull_request
        if choice == "approved":
            status = await approved_configured(self.path, pr.url, row.row.account.login)
            self.status(f"Completion recorded locally · cleanup: {status}")
        else:
            operation = state_configured(
                self.path, pr.url, row.row.account.login, waiting=choice == "waiting"
            )
            if choice == "ready":
                await self.choose_state(str(row.row.tracked.task_id), "approve", operation)
            else:
                await operation

    async def choose_state(self, key: str, label: str, operation: Awaitable[object]) -> None:
        """Run an action moving a PR to label; reaching it does not ring."""
        self.chosen_states[key] = (label, None)
        try:
            await operation
        except BaseException:
            self.chosen_states.pop(key, None)
            raise
        self.chosen_states[key] = (label, self.queue_reads)

    def chosen_saved(self, key: str, label: str) -> None:
        """Record a state the user just gave a PR; the next queue read does not ring for it."""
        self.chosen_states[key] = (label, self.queue_reads)

    def selection_confirmed(self) -> bool:
        """Hold the first state key after a refresh moved the cursor off a removed PR."""
        key = self.selected_key()
        if key is None or key != self.moved_selection:
            return True
        self.moved_selection = None
        row = self.rows.get(key)
        number = f" #{row.row.tracked.pull_request.ref.number}" if row else ""
        self.status(f"The selected PR left the queue; now on PR{number}. Press again to act on it.")
        return False

    def action_mark_waiting_for_author(self) -> None:
        row = self.selected()
        if row is not None and self.view != "history" and self.selection_confirmed():
            self.start(self.state_action(row, "waiting"), message="Recording waiting for author…")

    def action_mark_ready_to_approve(self) -> None:
        row = self.selected()
        if row is not None and self.view != "history" and self.selection_confirmed():
            self.start(self.state_action(row, "ready"), message="Recording ready to approve…")

    def action_mark_approved(self) -> None:
        row = self.selected()
        if row is not None and self.view != "history" and self.selection_confirmed():
            self.start(self.state_action(row, "approved"), message="Recording completion…")

    def action_next_reviewer(self) -> None:
        self.next_reviewer()

    def next_reviewer(self) -> None:
        choices = tuple(
            reviewer.id
            for reviewer in self.settings.reviewers
            if reviewer.preset in {"codex", "claude"}
        )
        if not choices:
            self.status("No native reviewers configured; add a Codex or Claude reviewer in config.")
            return
        current = self.current_reviewer
        index = choices.index(current) + 1 if current in choices else 0
        reviewer = choices[index % len(choices)]
        self.current_reviewer = reviewer
        if len(choices) == 1:
            self.status(
                f"Only {reviewer} is configured; add another native reviewer in config to switch."
            )
        else:
            self.status(f"Current AI reviewer: {reviewer}. Press r to start a review.")

    def action_run_review(self) -> None:
        row = self.selected()
        if row is not None and self.view != "history" and self.selection_confirmed():
            self.start_review(row.row)

    def action_review_pr(self) -> None:
        if len(self.screen_stack) > 1:
            return

        def chosen(row: PullRequestRow | None) -> None:
            if row is not None:
                self.chosen_saved(str(row.tracked.task_id), "pending")
                self.start(self.review_target(row), message="Preparing selected PR…")

        self.push_screen(ReviewPrompt(self.path), chosen)

    async def review_target(self, row: PullRequestRow) -> None:
        self.view = "active"
        self.query_one(Input).value = ""
        await self.reload()
        key = str(row.tracked.task_id)
        keys = list(self.rows)
        if key in keys:
            self.query_one(DataTable[Text]).move_cursor(row=keys.index(key))
        self.start_review(row)

    def start_review(self, row: PullRequestRow) -> None:
        key = str(row.tracked.task_id)
        if row.tracked.task_id is None or key in self.review_tasks or key in self.resetting_tasks:
            return

        reviewer = self.current_reviewer
        pr_number = row.tracked.pull_request.ref.number
        self.pending_review_requests.add(key)
        self.status(f"Review queued for PR #{pr_number}")
        if self.is_running and self.selected_key() == key and self.view != "history":
            table = self.query_one(DataTable[Text])
            for index, column in enumerate(self.settings.ui.columns):
                if column in {"state", "ai_status"}:
                    width = list(table.columns.values())[index].width
                    table.update_cell_at(
                        Coordinate(table.cursor_row, index),
                        queue_cell(self.cell(DashboardRow(row=row), column), column, width),
                    )
            self.query_one(Button).label = "Review queued · Ctrl+C to cancel"

        def progress(message: str) -> None:
            if key in self.pending_review_requests:
                # The core reports progress only after persisting the request.
                # Hand rendering back to the ledger even if this run finishes
                # before the next periodic refresh observes its queued state.
                self.pending_review_requests.discard(key)
                if self.is_running:
                    self.run_worker(self.reload(), group="queue-refresh", exit_on_error=False)
            self.status(message)

        async def review() -> None:
            logging.getLogger(__name__).info("Review requested task=%s pr=%s", key, pr_number)
            try:
                result = await review_configured(
                    self.path,
                    row.tracked.pull_request.url,
                    row.account.login,
                    reviewer,
                    progress,
                )
                logging.getLogger(__name__).info(
                    "Review finished task=%s pr=%s status=%s", key, pr_number, result.status
                )
                if result.status_reason:
                    self.status(
                        f"AI review {result.status}: {result.status_reason} Press L for output."
                    )
                else:
                    self.status(f"AI review {result.status}; no publication or approval implied.")
            finally:
                self.pending_review_requests.discard(key)
                self.review_tasks.pop(key, None)

        self.review_tasks[key] = asyncio.create_task(self.guarded(review()))

    def action_cancel_review(self) -> None:
        key = self.selected_key()
        if key is None or self.view == "history":
            return

        async def cancel() -> None:
            await self.choose_state(key, "pending", cancel_task_configured(self.path, UUID(key)))
            task = self.review_tasks.get(key)
            if task:
                task.cancel()

        self.start(cancel(), message="Cancelling review…")

    def action_reset_pr(self) -> None:
        self.reset_selected(hide=False)

    def action_hide_pr(self) -> None:
        self.reset_selected(hide=True)

    def reset_selected(self, *, hide: bool) -> None:
        key = self.selected_key()
        if key is None or self.view == "history" or self.attached or key in self.resetting_tasks:
            return
        if not self.selection_confirmed():
            return
        self.resetting_tasks.add(key)

        async def stop_review() -> None:
            task = self.review_tasks.get(key)
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)

        async def reset() -> None:
            try:
                # Finish any in-flight refresh before removing its saved tracking.
                async with self.sync_lock:
                    result = await reset_task_configured(
                        self.path, UUID(key), stop_review, hide=hide
                    )
                    self.status(
                        "PR hidden until you are requested directly or review it with R. "
                        f"Cleanup: {result}"
                        if hide
                        else f"PR reset; next forge refresh may rediscover it. Cleanup: {result}"
                    )
            finally:
                self.resetting_tasks.discard(key)

        self.start(
            reset(),
            message="Hiding PR and stopping its review…"
            if hide
            else "Resetting PR and stopping its review…",
        )

    async def attach(self, row: DashboardRow) -> None:
        if self.attaching or self.attached:
            return
        logging.getLogger(__name__).info(
            "Foreground agent requested pr=%s", row.row.tracked.pull_request.ref.number
        )
        self.status("Preparing agent session…")
        self.attaching = True
        error: BaseException | None = None
        code: int | None = None
        try:
            async with handoff_configured(
                self.path, row.row.tracked.pull_request.url, row.row.account.login
            ) as (launch, started):
                self.attached = True
                with self.suspend():
                    try:
                        code = await run_foreground(
                            launch.argv,
                            cwd=launch.cwd,
                            env=foreground_environment(launch),
                            started=started,
                        )
                    except BaseException as exc:
                        error = exc
                self.attached = False
                self.status("")
                # Textual's suspend must exit normally to restore the dashboard.
                if error is not None:
                    raise error
        finally:
            self.attached = False
            self.attaching = False
        logging.getLogger(__name__).info("Foreground agent exited code=%s", code)
        if code != 0:
            self.status(
                f"Agent exited {code}; forge refresh attempted. Check refresh-pending badges."
            )

    def action_resume_session(self) -> None:
        row = self.selected()
        if row and self.view != "history" and not self.attached and not self.attaching:
            self.start(self.attach(row))

    def action_primary_action(self) -> None:
        row = self.selected()
        if self.view == "history":
            self.action_open_in_browser()
        elif row:
            state = (
                "QUEUED"
                if self.selected_key() in self.pending_review_requests
                else row.row.tracked.state
            )
            if state == "PENDING_AI_REVIEW":
                self.action_run_review()
            elif state in {"FINDINGS_TRIAGE", "FINDINGS_TRIAGE_MERGED", "PENDING_AUTHOR_CHANGES"}:
                self.action_resume_session()
            elif state in {"QUEUED", "AI_RUNNING"}:
                self.status("Review in progress; Ctrl+C cancels the selected local run.")
            else:
                self.action_open_in_browser()

    def action_statistics(self) -> None:
        async def show() -> None:
            stats = await statistics_configured(self.path)
            self.push_screen(DetailScreen(format_statistics(stats)))

        self.start(show(), message="Loading statistics…")

    def action_open_detail(self) -> None:
        key = self.selected_key()
        if key:

            async def show() -> None:
                detail = await detail_configured(self.path, UUID(key))
                self.push_screen(DetailScreen(describe(detail)))

            self.start(show(), message="Loading PR details…")

    def action_view_diff(self) -> None:
        key = self.selected_key()
        if key:

            async def show() -> None:
                content = await diff_configured(self.path, UUID(key))
                self.push_screen(DetailScreen(safe(content)))

            self.start(show(), message="Loading reviewed diff…")

    def action_view_run_log(self) -> None:
        key = self.selected_key()
        if key:

            async def show() -> None:
                content = await log_configured(self.path, UUID(key))
                self.push_screen(DetailScreen(safe(content)))

            self.start(show(), message="Loading review output…")

    def action_browse_prs(self) -> None:
        async def followed(task_id: str | None) -> None:
            if task_id is not None:
                self.chosen_saved(task_id, "pending")
                self.view = "active"
                self.query_one(Input).value = ""
                await self.reload()
                keys = list(self.rows)
                if task_id in keys:
                    self.query_one(DataTable[Text]).move_cursor(row=keys.index(task_id))
                self.status("PR followed; press r to explicitly start AI review.")

        self.push_screen(BrowseScreen(self.path, len(self.settings.forges)), followed)

    def action_toggle_monitoring(self) -> None:
        async def toggle() -> None:
            try:
                enabled = await toggle_monitoring_configured(self.path)
            except ForgeError as exc:
                self.status(str(exc))
                return
            self.monitor_all_prs = enabled
            self.view = "active"
            self.query_one(Input).value = ""
            if enabled and not self.offline:
                await self.sync()
            self.status(
                "Monitoring all open PRs in configured repositories."
                if enabled
                else "Monitoring review requests and followed PRs."
            )

        self.start(toggle(), message="Changing monitored PRs…")

    def action_view_history(self) -> None:
        self.view = "active" if self.view == "history" else "history"
        self.sub_title = f"{self.view} · loading"
        self.start(self.reload())

    def action_cycle_filter_preset(self) -> None:
        views = ["active", "requested", "following", "triage", "posted", "history"]
        self.view = views[(views.index(self.view) + 1) % len(views)]
        self.sub_title = f"{self.view} · loading"
        self.start(self.reload())

    def action_cleanup_session(self) -> None:
        async def cleanup() -> None:
            self.status(f"Cleanup: {await cleanup_configured(self.path)}")

        self.start(cleanup(), message="Cleaning up sessions…")

    async def save_sort(self, sort: SortSpec) -> None:
        async with self.preference_lock:
            await save_sort_configured(self.path, sort)

    def action_sort(self) -> None:
        columns = self.settings.ui.columns
        index = columns.index(self.sort.column) if self.sort.column in columns else -1
        self.sort = SortSpec(
            column=columns[(index + 1) % len(columns)], descending=self.sort.descending
        )
        self.start(self.save_sort(self.sort))

    def action_reverse_sort(self) -> None:
        self.sort = self.sort.model_copy(update={"descending": not self.sort.descending})
        self.start(self.save_sort(self.sort))

    def action_sort_column(self, index: int) -> None:
        self.sort = SortSpec(
            column=self.settings.ui.columns[index], descending=self.sort.descending
        )
        self.start(self.save_sort(self.sort))

    async def on_data_table_header_selected(self, event: DataTable.HeaderSelected) -> None:
        if self.view != "history":
            self.action_sort_column(event.column_index)

    def action_toggle_pause(self) -> None:
        self.ai_paused = not self.ai_paused
        self.status(
            "AI dispatch paused; current runs finish" if self.ai_paused else "AI dispatch resumed"
        )
        paused = self.ai_paused

        async def save() -> None:
            async with self.preference_lock:
                await pause_configured(self.path, paused)

        self.start(save())

    def action_settings(self) -> None:
        if len(self.screen_stack) > 1 or self.attached:
            return

        async def show() -> None:
            editor = await asyncio.to_thread(ConfigEditor.open, self.path)

            def closed(saved: bool | None) -> None:
                if saved:
                    self.start(self.apply_settings(), message="Applying settings…")
                else:
                    self.status("Settings unchanged.")

            self.push_screen(SettingsScreen(editor, self.actions()), closed)

        self.start(show(), message="Opening settings…")

    async def apply_settings(self) -> None:
        """Most operations read the file themselves; refresh what the dashboard keeps."""
        settings = await asyncio.to_thread(load_settings, self.path)
        self.settings = settings
        self.poller.set_minimum(settings.effective_poll_interval_s)
        self.apply_key_bindings()
        self.schedule_update_checks()
        if self.sort.column not in settings.ui.columns and self.sort.column != "attention":
            self.sort = SortSpec(column=settings.ui.sort_by, descending=settings.ui.sort_desc)
        if not settings.ui.preview_pane:
            self.preview_content = ""
            self.query_one("#preview", Static).update("Select a PR")
        choices, default = await reviewer_choices_configured(self.path)
        if self.current_reviewer not in choices:
            self.current_reviewer = default if default in choices else next(iter(choices), None)
        self.status(
            f"Settings saved and applied. Current AI reviewer: "
            f"{self.current_reviewer or 'not configured'}."
        )

    def action_help(self) -> None:
        self.push_screen(
            DetailScreen(
                "r starts an AI run only on your explicit action. c resumes its native session.\n"
                "n chooses the next configured reviewer for this PR; r starts that reviewer.\n"
                "Tell the agent explicitly which feedback to post.\n"
                "Opening the session grants no posting permission.\n"
                "o opens the PR in the browser without changing its state.\n"
                "a chooses ready to approve. w chooses waiting for author.\n"
                "m records your completed approval locally and schedules cleanup.\n"
                "It does not submit approval.\n"
                "On check+ (merged with findings), c resumes and m completes it as merged.\n"
                "A toggles monitoring all open PRs in configured repositories.\n"
                "H hides the PR until you are requested directly or review it with R.\n"
                "h browses offline history, including hidden PRs. C retries due cleanup.\n"
                "t shows review statistics from locally observed activity.\n"
                "Ctrl+R refreshes forge evidence. Ctrl+U checks PyPI for a newer release.\n"
                "R asks for a PR link or number to review, then a repository if ambiguous.\n"
                "s cycles sort columns; S reverses; 1-9 or a column header selects a sort.\n"
                "/ filters; f cycles views. Ctrl+C cancels the selected run launched here.\n"
                "P pauses AI dispatch; forge polling continues.\n"
                ", edits settings; saving applies them without restarting.\n"
                "q quits and cancels reviews launched in this dashboard."
            )
        )

    async def on_unmount(self) -> None:
        self.closing = True
        # Textual cancels workers on exit but does not await their finalizers.
        # Keep the event loop alive for polling/action database cleanup as well
        # as review jobs; do not cancel a worker already finishing cancellation.
        workers = list(self.workers)
        for worker in workers:
            if not worker.is_cancelled:
                worker.cancel()
        await asyncio.gather(*(worker.wait() for worker in workers), return_exceptions=True)
        for key, task in list(self.review_tasks.items()):
            await cancel_task_configured(self.path, UUID(key))
            task.cancel()
        await asyncio.gather(*self.review_tasks.values(), return_exceptions=True)

    async def action_quit(self) -> None:
        await self.on_unmount()
        self.exit()
