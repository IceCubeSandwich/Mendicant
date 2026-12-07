"""Mendicant operator console (PRD Part 5, Phase 5).

Textual widgets layered on top of the headless Phase 4 surfaces:

- AgentStatusBar (PRD 5.1): one line per agent with state, effective LLM
  binding, and active intent id. Refreshes from the AgentStatusTracker on a
  throttle plus bus events.
- MetricsPanel (PRD 5.2): dockable /metrics dashboard, 1.5 s refresh into the
  TTL-throttled MetricsCollector (NFR 5.3).
- ApprovalQueueScreen (PRD 5.1, FR-4.5): modal over chat history; inspect
  args, approve, edit args then approve, or reject pending tool calls.
- MendicantApp: binds the slash commands (CommandProcessor) to a chat input.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Optional

from rich.text import Text
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.screen import ModalScreen, Screen
from textual.widgets import Footer, Header, Input, Static

from mitsu.agents.approval_form import (
    TYPE_ARRAY,
    TYPE_BOOLEAN,
    TYPE_ENUM,
    ApprovalForm,
    FormField,
)
from mitsu.agents.commands import CommandProcessor
from mitsu.agents.hitl import ApprovalQueue
from mitsu.agents.metrics import MetricsCollector
from mitsu.agents.scope import EngagementScope
from mitsu.agents.status import AgentStatusTracker
from mitsu.agents.steering import CLASS_STEER_OBJECTIVE, CLASS_STEER_SCOPE, SteeringEngine
from mitsu.agents.skill_manager import ToolCatalog

STATUS_REFRESH_S = 1.0
METRICS_REFRESH_S = 1.5


@dataclass
class ConsoleContext:
    """Everything the TUI needs, injected (tests build these headlessly)."""

    commands: CommandProcessor
    tracker: AgentStatusTracker
    metrics: MetricsCollector
    approvals: ApprovalQueue
    #: Phase 6.1: root-chat steering engine; None keeps the Phase 5 stub reply.
    steering: Optional[SteeringEngine] = None
    #: Phase 6.2: live tool catalog + engagement scope for the structured
    #: approval editor (schema forms, diff view, scope preview).
    catalog: Optional[ToolCatalog] = None
    scope: Optional[EngagementScope] = None


class AgentStatusBar(Static):
    """Single-line status bar; expandable detail lives in the drawer."""

    def __init__(self, tracker: AgentStatusTracker, bus=None, **kwargs) -> None:
        super().__init__("agents: (starting)", **kwargs)
        self._tracker = tracker
        self._pending_refresh = False

        def on_event(_event) -> None:
            # Debounce: mark dirty; the interval loop picks it up.
            self._pending_refresh = True

        if bus is not None:
            bus.subscribe(on_event)

    async def refresh_status(self) -> None:
        snap = await self._tracker.snapshot()
        self.update(snap.render())

    def on_mount(self) -> None:
        self.set_interval(STATUS_REFRESH_S, self._tick)

    async def _tick(self) -> None:
        if self._pending_refresh or True:  # cheap enough; DB poll is throttled
            self._pending_refresh = False
            await self.refresh_status()


class MetricsPanel(Static):
    """Dockable /metrics dashboard (toggle with the 'm' key)."""

    def __init__(self, collector: MetricsCollector, **kwargs) -> None:
        super().__init__("", **kwargs)
        self._collector = collector

    async def on_mount(self) -> None:
        self.set_interval(METRICS_REFRESH_S, self._tick)
        await self._tick()

    async def _tick(self) -> None:
        snap = await self._collector.collect()
        # Text() bypasses console-markup parsing: without it, section
        # headers like "[Freshness]" are swallowed as (unknown) style tags
        # and the operator loses the freshness/usage-limit section labels.
        self.update(Text(self._collector.render(snap)))


class FocusableStatic(Static):
    """Static that accepts focus so its screen joins the key-binding chain."""

    can_focus = True


class ApprovalQueueScreen(ModalScreen[None]):
    """HITL approval drawer over the chat history (FR-4.5, FR-6.2.x).

    Schema mode (tool has a catalog input schema): the card expands into
    typed form rows; up/down select a field, enter edits inline (enum fields
    cycle with left/right or enter), space toggles booleans, arrays edit one
    item per line. The bottom of the drawer always shows the field diff, the
    scope preview, and any blocking reasons. Approval is impossible while
    validation or scope checks fail; `e` drops to raw JSON as the escape
    hatch. Tools without a schema render the Phase 5 raw-JSON card.

    Keys: a approve, e raw JSON edit, r reject, esc close.
    """

    # Non-priority on purpose: while the inline edit Input is focused it must
    # keep printable keys (space, letters), which then never reach these
    # bindings; when the list has focus, printable keys bubble up and fire.
    BINDINGS = [
        Binding("up", "prev_field", "Prev field"),
        Binding("down", "next_field", "Next field"),
        Binding("left", "cycle_back", "Prev option"),
        Binding("right", "cycle_forward", "Next option"),
        Binding("enter", "edit_or_cycle", "Edit"),
        Binding("space", "toggle_bool", "Toggle"),
        Binding("a", "approve", "Approve"),
        Binding("e", "edit_raw", "Raw JSON"),
        Binding("r", "reject", "Reject"),
        Binding("escape", "close", "Close"),
    ]

    def __init__(
        self,
        queue: ApprovalQueue,
        catalog: Optional[ToolCatalog] = None,
        scope: Optional[EngagementScope] = None,
    ) -> None:
        super().__init__()
        self._queue = queue
        self._catalog = catalog
        self._scope = scope
        self._selected = 0
        self._form: Optional[ApprovalForm] = None
        self._form_owner: Optional[str] = None
        self._field_idx = 0
        self._editing_field: Optional[str] = None
        self._raw_editing: Optional[str] = None
        self._status = ""

    def compose(self) -> ComposeResult:
        yield Static("HITL Approval Queue", id="approval-title")
        yield FocusableStatic("loading...", id="approval-list")
        yield FocusableStatic("", id="approval-form")
        yield Static("", id="approval-status")
        yield Input(placeholder="value (edit mode)", id="approval-edit")
        yield Static(
            "up/down: field  enter: edit  left/right: enum  space: bool  "
            "a: approve  e: raw JSON  r: reject  esc: close",
            id="approval-help",
        )

    def on_mount(self) -> None:
        self.query_one("#approval-edit", Input).display = False
        self._render_cards()
        # Focus lands inside the modal so its bindings join the key chain.
        self.query_one("#approval-list", FocusableStatic).focus()

    # -- card / form state ----------------------------------------------------

    def _current(self):
        pending = self._queue.pending()
        if not pending:
            return None
        self._selected %= len(pending)
        return pending[self._selected]

    def _current_form(self) -> Optional[ApprovalForm]:
        approval = self._current()
        if approval is None:
            return None
        if self._form is None or self._form_owner != approval.id:
            schema = self._catalog.schema_for(approval.tool_name) if self._catalog else {}
            self._form = ApprovalForm(schema, dict(approval.args))
            self._form_owner = approval.id
            self._field_idx = 0
        return self._form

    def _current_field(self) -> Optional[FormField]:
        form = self._current_form()
        if form is None or not form.fields:
            return None
        self._field_idx %= len(form.fields)
        return form.fields[self._field_idx]

    # -- rendering -------------------------------------------------------------

    def _render_cards(self) -> None:
        pending = self._queue.pending()
        lines = []
        for i, approval in enumerate(pending):
            marker = ">" if i == self._selected else " "
            lines.append(f"{marker} {self._queue.render_card(approval)}")
        self.query_one("#approval-list", Static).update(
            "\n".join(lines) if lines else "no pending approvals"
        )
        self._render_form()

    def _render_form(self) -> None:
        form_widgets = []
        approval = self._current()
        form = self._current_form()
        if approval is None:
            self.query_one("#approval-form", Static).update("")
            self.query_one("#approval-status", Static).update("")
            return
        if form is not None and form.has_schema:
            errors = dict(form.validate())
            for i, field in enumerate(form.fields):
                marker = ">" if i == self._field_idx else " "
                value = form.value(field.name)
                if value is None and field.default is not None:
                    value = f"(default {field.default!r})"
                flag = f"  ! {errors[field.name]}" if field.name in errors else ""
                form_widgets.append(f"{marker} {field.label()}: {value!r}{flag}")
            if self._scope is not None:
                preview = form.scope_preview(self._scope)
                if preview:
                    form_widgets.append("  scope preview:")
                    for target, ok, reason in preview:
                        mark = "ok " if ok else "OUT"
                        suffix = "" if ok else f"  ({reason})"
                        form_widgets.append(f"    [{mark}] {target}{suffix}")
            diff = form.diff()
            form_widgets.append("  diff:")
            if diff:
                form_widgets.extend(f"    {e.render()}" for e in diff)
            else:
                form_widgets.append("    (no changes)")
        else:
            form_widgets.append("  (no input schema; press e for raw JSON edit)")
        self.query_one("#approval-form", Static).update("\n".join(form_widgets))
        self._render_status()

    def _render_status(self) -> None:
        form = self._current_form()
        if form is not None and form.has_schema:
            reasons = form.blocking_reasons(self._scope)
            if reasons:
                self._status = "blocked: " + "; ".join(reasons)
            else:
                self._status = ""
        self.query_one("#approval-status", Static).update(self._status)

    # -- field actions (FR-6.2.2) ----------------------------------------------

    def action_prev_field(self) -> None:
        form = self._current_form()
        if form and form.fields:
            self._field_idx = (self._field_idx - 1) % len(form.fields)
            self._render_form()

    def action_next_field(self) -> None:
        form = self._current_form()
        if form and form.fields:
            self._field_idx = (self._field_idx + 1) % len(form.fields)
            self._render_form()

    def action_cycle_forward(self) -> None:
        self._cycle(1)

    def action_cycle_back(self) -> None:
        self._cycle(-1)

    def _cycle(self, step: int) -> None:
        field = self._current_field()
        form = self._current_form()
        if field is None or form is None or self._editing_field is not None:
            return
        if field.type == TYPE_ENUM:
            try:
                form.cycle_enum(field.name, step)
                self._status = ""
            except ValueError as exc:
                self._status = str(exc)
            self._render_form()

    def action_toggle_bool(self) -> None:
        field = self._current_field()
        form = self._current_form()
        if field is None or form is None or self._editing_field is not None:
            return
        if field.type == TYPE_BOOLEAN:
            form.toggle(field.name)
            self._status = ""
            self._render_form()

    def action_edit_or_cycle(self) -> None:
        """enter: cycle enums, toggle bools, open the inline editor otherwise."""
        field = self._current_field()
        form = self._current_form()
        if field is None or form is None or self._editing_field is not None:
            return
        if field.type == TYPE_ENUM:
            self._cycle(1)
            return
        if field.type == TYPE_BOOLEAN:
            self.action_toggle_bool()
            return
        value = form.value(field.name)
        if field.type == TYPE_ARRAY and isinstance(value, list):
            text = "\n".join(str(v) for v in value)
        else:
            text = "" if value is None else str(value)
        self._editing_field = field.name
        edit = self.query_one("#approval-edit", Input)
        edit.placeholder = f"{field.name} ({field.type})"
        edit.value = text
        edit.display = True
        edit.focus()

    # -- decisions --------------------------------------------------------------

    async def action_approve(self) -> None:
        if self._editing_field is not None:
            return
        approval = self._current()
        form = self._current_form()
        if approval is None:
            return
        if form is not None and form.has_schema:
            reasons = form.blocking_reasons(self._scope)
            if reasons:
                self._status = "blocked: " + "; ".join(reasons)
                self._render_status()
                return
            await self._queue.approve(approval.id, edited_args=form.args())
        else:
            # FR-9.06: the no-schema path enforces the same policy checks
            # as the raw JSON editor (scope checks via extract_targets), so
            # approving untouched args can never bypass what an edit could
            # not. Schema validation is vacuous without a schema.
            form = ApprovalForm({}, dict(approval.args))
            reasons = form.blocking_reasons(self._scope)
            if reasons:
                self._status = "blocked: " + "; ".join(reasons)
                self.query_one("#approval-status", Static).update(self._status)
                return
            await self._queue.approve(approval.id)
        self._reset_after_decide()

    async def action_reject(self) -> None:
        approval = self._current()
        if approval is not None:
            await self._queue.reject(approval.id)
            self._reset_after_decide()

    def action_edit_raw(self) -> None:
        """FR-6.2.3 escape hatch: raw JSON edit regardless of schema."""
        approval = self._current()
        if approval is None:
            return
        import json

        self._raw_editing = approval.id
        self._editing_field = None
        edit = self.query_one("#approval-edit", Input)
        edit.placeholder = "args JSON"
        edit.value = json.dumps(approval.args, sort_keys=True)
        edit.display = True
        edit.focus()

    def _reset_after_decide(self) -> None:
        self._selected = 0
        self._field_idx = 0
        self._form = None
        self._form_owner = None
        self._status = ""
        self.query_one("#approval-edit", Input).display = False
        self.query_one("#approval-list", FocusableStatic).focus()
        self._render_cards()

    def _cancel_edit(self) -> bool:
        """FR-9.06: esc cancels an in-progress edit before it cancels the drawer.

        Returns True when an edit was active (and is now cancelled): the
        inline/raw input hides, focus returns to the card list, and the
        half-typed value is discarded without touching the form or the
        approval. Returns False when nothing was being edited.
        """
        if self._editing_field is None and self._raw_editing is None:
            return False
        self._editing_field = None
        self._raw_editing = None
        edit = self.query_one("#approval-edit", Input)
        edit.display = False
        edit.value = ""
        self._status = "edit cancelled"
        self.query_one("#approval-list", FocusableStatic).focus()
        self._render_form()
        self._status = "edit cancelled"
        self.query_one("#approval-status", Static).update(self._status)
        return True

    def action_close(self) -> None:
        # FR-9.06: a single esc cancels the edit; only a second esc (with
        # nothing in flight) closes the drawer. This matches the operator's
        # intent: esc while typing means "get me out of this field".
        if self._cancel_edit():
            return
        self.dismiss(None)

    async def on_input_submitted(self, message: Input.Submitted) -> None:
        if message.input.id != "approval-edit":
            return
        if self._editing_field is not None:
            form = self._current_form()
            if form is not None:
                try:
                    form.set(self._editing_field, message.input.value)
                except ValueError as exc:
                    self._status = f"invalid value: {exc}"
                    # Render directly: _render_status recomputes from the
                    # (unchanged) form and would wipe the refusal message.
                    self.query_one("#approval-status", Static).update(self._status)
                    return
            self._editing_field = None
            message.input.display = False
            self.query_one("#approval-list", FocusableStatic).focus()
            self._render_form()
            return
        if self._raw_editing is not None:
            import json

            try:
                edited = json.loads(message.input.value)
            except json.JSONDecodeError:
                message.input.value = "invalid JSON, try again"
                return
            if not isinstance(edited, dict):
                message.input.value = "args must be a JSON object, try again"
                return
            # FR-9.06: the raw JSON path enforces the same validation and
            # policy checks as the schema form. An edit that fails schema
            # validation or scope checks is refused here, at edit time,
            # instead of relying on the worker's execution-time re-check.
            form = ApprovalForm(
                self._catalog.schema_for(self._current().tool_name) if self._catalog else {},
                edited,
            )
            reasons = form.blocking_reasons(self._scope)
            if reasons:
                self._status = "blocked: " + "; ".join(reasons)
                # Render directly: _render_status recomputes from the
                # (unedited) current form and would wipe the refusal message.
                self.query_one("#approval-status", Static).update(self._status)
                return
            await self._queue.approve(self._raw_editing, edited_args=edited)
            self._raw_editing = None
            self._reset_after_decide()


class MendicantScreen(Screen[None]):
    """Main operator screen. Key bindings live here (screen-level priority
    bindings preempt the focused command Input; app-level ones do not)."""

    # F-keys: Textual filters printable keys out of ancestor binding chains
    # while an Input is focused, so m/p never fire during command entry.
    BINDINGS = [
        Binding("f2", "toggle_metrics", "Metrics", priority=True),
        Binding("f3", "approvals", "Approvals", priority=True),
    ]

    def __init__(self, context: ConsoleContext, bus=None) -> None:
        super().__init__()
        self.ctx = context
        self._bus = bus
        self._chat_lines: list[str] = []

    def compose(self) -> ComposeResult:
        yield AgentStatusBar(self.ctx.tracker, bus=self._bus)
        yield MetricsPanel(self.ctx.metrics, id="metrics-panel")
        yield Static("", id="chat-log")
        yield Input(placeholder="/agent list, /workers 2, /llm profiles, /metrics, or chat", id="command-line")

    def on_mount(self) -> None:
        panel = self.query_one("#metrics-panel", MetricsPanel)
        panel.display = False
        self._focus_command_line()
        self._log("Mendicant ready. Type /agent list to see the fleet.")
        if self._bus is not None:
            self._bus.subscribe(self._on_bus_event)

    def on_screen_resume(self) -> None:
        # A dismissed modal returns focus to the screen, not to the Input;
        # without this, typing after the approval drawer silently goes
        # nowhere (found by the Phase 6.5 PTY focus-transition test).
        self._focus_command_line()

    def _focus_command_line(self) -> None:
        try:
            self.query_one("#command-line", Input).focus()
        except Exception:
            pass

    def _on_bus_event(self, event) -> None:
        """Worker-originated notices interleave with root> lines (FR-6.1.7)."""
        if event.kind == "approval_requested":
            payload = event.payload
            self._log(f"hitl> approval requested: {payload.get('tool_name', '?')}")
        elif event.kind == "approval_decided":
            payload = event.payload
            word = "approved" if payload.get("approved") else "rejected"
            self._log(f"hitl> approval {word}: {payload.get('tool_name', '?')}")
        elif event.kind == "worker_started":
            self._log(f"fleet> worker started: {event.payload.get('name', '?')}")
        elif event.kind == "worker_stopped":
            self._log(f"fleet> worker stopped: {event.payload.get('name', '?')}")
        elif event.kind == "fleet_paused":
            self._log("fleet> paused; workers drain to idle")
        elif event.kind == "fleet_resumed":
            self._log("fleet> resumed; workers claim new intents")

    def _log(self, line: str) -> None:
        self._chat_lines.append(line)
        try:
            self.query_one("#chat-log", Static).update("\n".join(self._chat_lines[-200:]))
        except Exception:
            pass  # screen not composed yet; the line is already in the buffer

    async def on_input_submitted(self, message: Input.Submitted) -> None:
        if message.input.id != "command-line":
            return
        message.input.value = ""
        line = message.value.strip()
        if not line:
            return
        if line.startswith("/"):
            if line in ("/confirm", "/cancel") and self.ctx.steering is not None:
                response = await self.ctx.steering.confirm(line == "/confirm")
                self._log(f"root> {response}")
                return
            response = await self.ctx.commands.execute(line)
            self._log(f"> {line}\n{response}")
            # Surface fleet changes immediately.
            if line.split()[0] in ("/agent", "/workers", "/pause", "/resume"):
                await self.query_one(AgentStatusBar).refresh_status()
            return
        steering = self.ctx.steering
        if steering is None:
            self._log(f"> {line}\n(root orchestrator chat lands in a later phase)")
            return
        low = line.lower()
        # FR-6.1.3: settle a pending confirmation card. A bare y/n line is
        # the y/n keystroke routed through the command Input (printable keys
        # cannot be priority-bound while the Input owns them; see phase5.md).
        if steering.has_pending and low in ("y", "yes"):
            response = await steering.confirm(True)
            self._log(f"root> {response}")
            return
        if steering.has_pending and low in ("n", "no"):
            response = await steering.confirm(False)
            self._log(f"root> {response}")
            return
        # FR-6.1.7: everything the Root Orchestrator answers gets the root> prefix.
        response = await steering.handle_input(line)
        self._log(f"root> {response}")

    def action_toggle_metrics(self) -> None:
        panel = self.query_one("#metrics-panel", MetricsPanel)
        panel.display = not panel.display

    def action_approvals(self) -> None:
        self.app.push_screen(
            ApprovalQueueScreen(self.ctx.approvals, catalog=self.ctx.catalog, scope=self.ctx.scope)
        )


class MendicantApp(App[None]):
    """Operator console shell: chat + slash commands + status bar + metrics."""

    TITLE = "Mendicant"
    SUB_TITLE = "multi-agent authorized red teaming"

    BINDINGS = [Binding("ctrl+q", "quit", "Quit")]

    def __init__(self, context: ConsoleContext, bus=None) -> None:
        super().__init__()
        self.ctx = context
        self._bus = bus

    def on_mount(self) -> None:
        self.push_screen(MendicantScreen(self.ctx, bus=self._bus))

    def compose(self) -> ComposeResult:
        yield Header()
        yield Footer()
