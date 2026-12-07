# Phase 6.2: Structured HITL Approval Editor

Implements PRD Part 3 (FR-6.2.1 through FR-6.2.6). The approval drawer
upgrades from raw-JSON-only to schema-driven typed forms, with validation,
a diff view, and a scope preview that makes out-of-scope edits unapprovable.

## Pieces

- `agents/skill_manager.py`: `CatalogEntry` gains `input_schema` (a
  JSON-Schema-subset dict, loaded from MCP config files via `from_dict`), and
  `ToolCatalog.schema_for(tool_name)` resolves it for the drawer (FR-6.2.1).
  Tools without a schema keep the Phase 5 raw-JSON card.
- `db/models.py` + migration `0005_phase6_approval_metadata`:
  `tool_approvals.metadata` JSONB stores the audit edit trail (FR-6.2.6).
- `agents/approval_form.py`: pure, headlessly testable form model.
  - `FormField`: name, type (string/integer/boolean/enum/array/unknown),
    required marker, enum options, array item type, min/max, description.
  - `ApprovalForm.set/toggle/cycle_enum/set_array_item`: typed controls with
    coercion (FR-6.2.2). Integer fields accept `"8080"` and reject garbage;
    enums validate membership; arrays accept one-item-per-line text; a
    multi-line value the coerce path cannot parse raises `ValueError` before
    anything is stored.
  - `validate()`: required, type, enum membership, integer ranges
    (FR-6.2.3). Values start exactly at the original args, so a zero-edit
    approval renders a zero-entry diff.
  - `diff()` / `edit_trail()`: field-level added/changed/removed entries
    (FR-6.2.4, FR-6.2.6).
  - `scope_preview(scope)`: every extracted target checked against the live
    EngagementScope with a blocking reason (`matches an explicit deny rule`,
    `IP outside every authorized network`, `domain not under an authorized
    suffix`) (FR-6.2.5). `blocking_reasons()` merges validation and scope
    failures into the list the drawer shows.
- `agents/hitl.py`: `ApprovalQueue.approve` records the field-level trail
  between requested and approved args in the row metadata, for edits and
  for plain approvals (empty trail).
- `tui/mendicant.py`: `ApprovalQueueScreen` rework.
  - The selected card expands into form rows: `> name* (type): value`,
    validation errors inline, a `scope preview` block (`[ok]` / `[OUT]` with
    reason), and a `diff` block (FR-6.2.1/6.2.4/6.2.5).
  - Keys: up/down move the field cursor; enter cycles enums, toggles
    booleans, or opens the inline value editor (arrays pre-fill one item per
    line); left/right cycle enum options; space toggles booleans; `a`
    approves only when `blocking_reasons()` is empty and shows the blocking
    list otherwise; `e` is the raw-JSON escape hatch; `r` rejects.
  - Binding note: modal bindings are deliberately non-priority. While the
    inline editor Input is focused it keeps printable keys (space, letters),
    which then never reach the screen bindings; when the list has focus,
    printable keys bubble up and fire. Priority bindings would steal
    keystrokes from the editor.

## Verification

- `tests/test_phase6_2.py`: 17 tests covering schema parsing, every typed
  control, coercion failures, validation rules, diff shapes, scope preview
  reasons, queue edit trails, and two headless TUI runs: invalid value
  blocks approval then a fix approves with the diff visible, and an
  out-of-scope target renders `[OUT]`, blocks `a`, and settles through the
  raw-JSON escape hatch.
- Full suite: 127 tests passing (Phase 5 modal tests included: no
  regression).
