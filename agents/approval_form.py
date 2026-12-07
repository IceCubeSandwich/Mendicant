"""Structured HITL approval editor model (Phase 6.2, FR-6.2.1 to FR-6.2.6).

Pure logic over a JSON-Schema-subset input schema (from the live tool
catalog) plus the original tool args. The TUI drawer renders FormFields and
delegates every decision here so the behavior stays testable headlessly:

- typed controls with coercion (FR-6.2.2)
- validation that blocks approval (FR-6.2.3)
- field-level diff view (FR-6.2.4)
- scope preview with blocking reasons (FR-6.2.5)

Supported schema subset:

    {
      "type": "object",
      "properties": {
        "target": {"type": "string", "description": "host"},
        "port":   {"type": "integer", "minimum": 1, "maximum": 65535},
        "mode":   {"type": "string", "enum": ["quick", "full"]},
        "aggressive": {"type": "boolean"},
        "tags":   {"type": "array", "items": {"type": "string"}},
      },
      "required": ["target"],
    }
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional

from .scope import EngagementScope, extract_targets

#: Value types the editor knows how to render and validate.
TYPE_STRING = "string"
TYPE_INTEGER = "integer"
TYPE_BOOLEAN = "boolean"
TYPE_ENUM = "enum"
TYPE_ARRAY = "array"
TYPE_UNKNOWN = "unknown"


@dataclass
class FormField:
    """One labeled form row (FR-6.2.1)."""

    name: str
    type: str
    required: bool = False
    enum: list[Any] = None  # type: ignore[assignment]
    items_type: str = TYPE_STRING
    description: str = ""
    minimum: Optional[float] = None
    maximum: Optional[float] = None
    default: Any = None

    def label(self) -> str:
        marker = "*" if self.required else ""
        return f"{self.name}{marker} ({self.type})"


@dataclass
class DiffEntry:
    """One field-level difference between original and edited args."""

    field: str
    kind: str  # "added" | "changed" | "removed"
    old: Any = None
    new: Any = None

    def render(self) -> str:
        if self.kind == "added":
            return f"+ {self.field} = {self.new!r}"
        if self.kind == "removed":
            return f"- {self.field} (was {self.old!r})"
        return f"~ {self.field}: {self.old!r} -> {self.new!r}"


class ApprovalForm:
    """Editable form bound to one pending approval card."""

    def __init__(self, schema: dict[str, Any], original_args: dict[str, Any]) -> None:
        self._schema = schema or {}
        self._original: dict[str, Any] = dict(original_args or {})
        required = list(self._schema.get("required") or [])
        properties = self._schema.get("properties") or {}
        self._fields: list[FormField] = []
        for name, spec in properties.items():
            spec = spec or {}
            raw_type = spec.get("type", TYPE_UNKNOWN)
            if raw_type == TYPE_STRING and spec.get("enum"):
                field_type, enum = TYPE_ENUM, list(spec["enum"])
            elif raw_type in (TYPE_STRING, TYPE_INTEGER, TYPE_BOOLEAN, TYPE_ARRAY):
                field_type, enum = raw_type, None
            else:
                field_type, enum = TYPE_UNKNOWN, None
            items = spec.get("items") or {}
            self._fields.append(
                FormField(
                    name=name,
                    type=field_type,
                    required=name in required,
                    enum=enum,
                    items_type=items.get("type", TYPE_STRING),
                    description=str(spec.get("description", "")),
                    minimum=spec.get("minimum"),
                    maximum=spec.get("maximum"),
                    default=spec.get("default"),
                )
            )
        # Values start exactly at the original args: fields the tool did not
        # pass stay absent so a zero-edit approval renders a zero-entry diff
        # (fields with schema defaults show the default as a hint only).
        self._values: dict[str, Any] = dict(self._original)

    # -- structure ----------------------------------------------------------

    @property
    def fields(self) -> list[FormField]:
        return list(self._fields)

    def field(self, name: str) -> Optional[FormField]:
        for f in self._fields:
            if f.name == name:
                return f
        return None

    @property
    def has_schema(self) -> bool:
        return bool(self._fields)

    def value(self, name: str) -> Any:
        return self._values.get(name)

    # -- editing (FR-6.2.2) ---------------------------------------------------

    def set(self, name: str, value: Any) -> None:
        """Coerce and store. Raises ValueError on uncoercible input."""
        f = self.field(name)
        if f is None:
            raise ValueError(f"unknown field {name!r}")
        self._values[name] = self._coerce(f, value)

    def toggle(self, name: str) -> Any:
        """Boolean space-toggle (FR-6.2.2)."""
        f = self.field(name)
        if f is None or f.type != TYPE_BOOLEAN:
            raise ValueError(f"field {name!r} is not a boolean")
        new = not bool(self._values.get(name))
        self._values[name] = new
        return new

    def cycle_enum(self, name: str, step: int = 1) -> Any:
        """Enum select control (FR-6.2.2)."""
        f = self.field(name)
        if f is None or f.type != TYPE_ENUM or not f.enum:
            raise ValueError(f"field {name!r} is not an enum")
        try:
            idx = f.enum.index(self._values.get(name))
        except ValueError:
            idx = -1
        new = f.enum[(idx + step) % len(f.enum)]
        self._values[name] = new
        return new

    def set_array_item(self, name: str, index: int, value: Any) -> None:
        f = self.field(name)
        if f is None or f.type != TYPE_ARRAY:
            raise ValueError(f"field {name!r} is not an array")
        items = list(self._values.get(name) or [])
        while len(items) <= index:
            items.append(None)
        items[index] = self._coerce_simple(f.items_type, value)
        self._values[name] = items

    def _coerce(self, f: FormField, value: Any) -> Any:
        if value is None:
            return None
        if f.type == TYPE_STRING:
            return str(value)
        if f.type == TYPE_ENUM:
            if value not in (f.enum or []):
                raise ValueError(f"{value!r} is not one of {f.enum!r}")
            return value
        if f.type == TYPE_INTEGER:
            return self._coerce_simple(TYPE_INTEGER, value)
        if f.type == TYPE_BOOLEAN:
            if isinstance(value, bool):
                return value
            if str(value).lower() in ("true", "1", "yes", "on"):
                return True
            if str(value).lower() in ("false", "0", "no", "off"):
                return False
            raise ValueError(f"cannot interpret {value!r} as boolean")
        if f.type == TYPE_ARRAY:
            if isinstance(value, str):
                # One item per line when given a multi-line string.
                value = [v for v in value.replace(",", "\n").split("\n") if v.strip()]
            if not isinstance(value, (list, tuple)):
                raise ValueError(f"expected a list, got {type(value).__name__}")
            return [self._coerce_simple(f.items_type, v) for v in value]
        return value  # unknown-typed fields pass through untouched

    @staticmethod
    def _coerce_simple(type_name: str, value: Any) -> Any:
        if value is None:
            return None
        if type_name == TYPE_INTEGER:
            if isinstance(value, bool):
                raise ValueError("boolean is not an integer")
            if isinstance(value, int):
                return value
            text = str(value).strip()
            try:
                return int(text)
            except ValueError as exc:
                raise ValueError(f"{text!r} is not an integer") from exc
        if type_name == TYPE_BOOLEAN:
            if isinstance(value, bool):
                return value
            raise ValueError(f"{value!r} is not a boolean")
        return str(value)

    # -- validation (FR-6.2.3) ------------------------------------------------

    def validate(self) -> list[tuple[str, str]]:
        """(field, message) pairs; empty means approvable."""
        errors: list[tuple[str, str]] = []
        for f in self._fields:
            value = self._values.get(f.name)
            if f.required and (value is None or value == "" or value == []):
                errors.append((f.name, "required"))
                continue
            if value is None:
                continue
            if f.type == TYPE_STRING and not isinstance(value, str):
                errors.append((f.name, f"expected string, got {type(value).__name__}"))
            elif f.type == TYPE_INTEGER:
                if isinstance(value, bool) or not isinstance(value, int):
                    errors.append((f.name, f"expected integer, got {value!r}"))
                else:
                    if f.minimum is not None and value < f.minimum:
                        errors.append((f.name, f"must be >= {f.minimum:g}"))
                    if f.maximum is not None and value > f.maximum:
                        errors.append((f.name, f"must be <= {f.maximum:g}"))
            elif f.type == TYPE_BOOLEAN and not isinstance(value, bool):
                errors.append((f.name, f"expected boolean, got {value!r}"))
            elif f.type == TYPE_ENUM and value not in (f.enum or []):
                errors.append((f.name, f"must be one of {f.enum!r}"))
            elif f.type == TYPE_ARRAY:
                if not isinstance(value, list):
                    errors.append((f.name, f"expected array, got {type(value).__name__}"))
                elif f.items_type == TYPE_INTEGER:
                    bad = [v for v in value if isinstance(v, bool) or not isinstance(v, int)]
                    if bad:
                        errors.append((f.name, f"non-integer items: {bad!r}"))
        return errors

    @property
    def is_valid(self) -> bool:
        return not self.validate()

    # -- diff (FR-6.2.4) ------------------------------------------------------

    def diff(self) -> list[DiffEntry]:
        entries: list[DiffEntry] = []
        names = list(dict.fromkeys([*self._original.keys(), *self._values.keys()]))
        for name in names:
            old = self._original.get(name)
            new = self._values.get(name)
            in_old, in_new = name in self._original, self._values.get(name) is not None
            if in_old and not in_new:
                entries.append(DiffEntry(name, "removed", old=old))
            elif in_new and not in_old:
                entries.append(DiffEntry(name, "added", new=new))
            elif in_old and in_new and old != new:
                entries.append(DiffEntry(name, "changed", old=old, new=new))
        return entries

    def edit_trail(self) -> dict[str, Any]:
        """FR-6.2.6: field-level changes for the approval row metadata."""
        trail: dict[str, Any] = {"changed": {}, "added": {}, "removed": {}}
        for entry in self.diff():
            if entry.kind == "changed":
                trail["changed"][entry.field] = {"from": entry.old, "to": entry.new}
            elif entry.kind == "added":
                trail["added"][entry.field] = {"to": entry.new}
            else:
                trail["removed"][entry.field] = {"from": entry.old}
        return trail

    # -- scope preview (FR-6.2.5) ---------------------------------------------

    def scope_preview(self, scope: EngagementScope) -> list[tuple[str, bool, str]]:
        """Per extracted target: (target, allowed, reason)."""
        preview: list[tuple[str, bool, str]] = []
        for target in extract_targets({k: v for k, v in self._values.items() if v is not None}):
            ok = scope.allows(target)
            reason = "" if ok else _scope_reason(target, scope)
            preview.append((target, ok, reason))
        return preview

    def blocking_reasons(self, scope: Optional[EngagementScope] = None) -> list[str]:
        """Everything that must be fixed before approve can be offered."""
        reasons = [f"{field}: {msg}" for field, msg in self.validate()]
        if scope is not None:
            for target, ok, reason in self.scope_preview(scope):
                if not ok:
                    reasons.append(f"target {target}: {reason}")
        return reasons

    # -- output ---------------------------------------------------------------

    def args(self) -> dict[str, Any]:
        """Current edited args (schema fields plus untyped extras)."""
        return {k: v for k, v in self._values.items() if v is not None}


def _scope_reason(target: str, scope: EngagementScope) -> str:
    from .scope import _host_of, _matches_any

    host = _host_of(target)
    if host and _matches_any(host, scope.denied_targets):
        return "matches an explicit deny rule"
    try:
        import ipaddress

        addr = ipaddress.ip_address(host)
        return "IP outside every authorized network"
    except ValueError:
        pass
    if host and "." in host:
        return "domain not under an authorized suffix"
    return "not in authorized scope"
