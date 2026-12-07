"""Scope enforcement for network-touching tool calls.

FR-4.4 (Scope Enforcement): every network-touching MCP tool call is
validated against the engagement's authorized scope rules before execution.
Out-of-scope targets are hard-blocked and logged (the caller writes a
tool_executions row with blocked_by_scope=True).
"""

from __future__ import annotations

import ipaddress
from dataclasses import dataclass, field
from urllib.parse import urlsplit


@dataclass
class EngagementScope:
    """Authorized scope rules for one engagement."""

    allowed_networks: list[str] = field(default_factory=list)  # CIDR notation
    allowed_domains: list[str] = field(default_factory=list)  # suffix match
    denied_targets: list[str] = field(default_factory=list)  # explicit blocks win

    def __post_init__(self) -> None:
        self._allowed_nets = []
        for cidr in self.allowed_networks:
            try:
                self._allowed_nets.append(ipaddress.ip_network(cidr, strict=False))
            except ValueError as exc:
                raise ValueError(f"invalid CIDR in scope: {cidr!r}") from exc

    def allows(self, target: str) -> bool:
        host = _host_of(target)
        if not host:
            return False
        if _matches_any(host, self.denied_targets):
            return False
        try:
            addr = ipaddress.ip_address(host)
        except ValueError:
            addr = None
        if addr is not None:
            return any(addr in net for net in self._allowed_nets)
        # A CIDR target is allowed only if it fits entirely inside an
        # authorized network (strict=False accepts "10.0.0.0/24" forms).
        try:
            net = ipaddress.ip_network(host, strict=False)
        except ValueError:
            net = None
        if net is not None:
            return any(net.subnet_of(allowed) for allowed in self._allowed_nets)
        # Domain: allowed if it matches an allowed suffix, or no domain
        # rules exist but network rules do not apply to names.
        host_l = host.lower().rstrip(".")
        if self.allowed_domains:
            return any(
                host_l == d.lower().rstrip(".") or host_l.endswith("." + d.lower().rstrip("."))
                for d in self.allowed_domains
            )
        return False

    def allows_all(self, targets: list[str]) -> bool:
        return all(self.allows(t) for t in targets)

    def replace(
        self,
        *,
        allowed_networks: list[str],
        allowed_domains: list[str],
        denied_targets: list[str],
    ) -> None:
        """FR-6.1.5: swap the full rule set in place (validated).

        Every worker holds a reference to this same instance, so an in-place
        swap is visible to all running workers on their next scope check.
        Callers serialize concurrent replaces with a lock; readers call the
        synchronous allows() without awaiting, so asyncio never interleaves a
        read inside a swap.
        """
        nets = []
        for cidr in allowed_networks:
            try:
                nets.append(ipaddress.ip_network(cidr, strict=False))
            except ValueError as exc:
                raise ValueError(f"invalid CIDR in scope: {cidr!r}") from exc
        # Rebuild before publishing so a bad rule set never half-applies.
        self.allowed_networks = list(allowed_networks)
        self.allowed_domains = list(allowed_domains)
        self.denied_targets = list(denied_targets)
        self._allowed_nets = nets


#: Tool argument keys that commonly carry a network target.
TARGET_ARG_KEYS = ("target", "host", "ip", "url", "domain", "rhost", "address", "hostname")


def extract_targets(args: dict) -> list[str]:
    """Pull target-looking values out of tool arguments."""
    targets: list[str] = []
    for key, value in args.items():
        if isinstance(value, str) and (
            key.lower() in TARGET_ARG_KEYS or _looks_like_target(value)
        ):
            targets.append(value)
        elif isinstance(value, (list, tuple)):
            targets.extend(str(v) for v in value if _looks_like_target(str(v)))
    return targets


def _host_of(target: str) -> str:
    target = target.strip()
    if not target:
        return ""
    if "://" in target:
        return urlsplit(target).hostname or ""
    # host:port
    if target.count(":") == 1 and not target.endswith(":"):
        return target.split(":", 1)[0]
    return target.strip("[]")


def _looks_like_target(value: str) -> bool:
    host = _host_of(value)
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    return "." in host and " " not in host and all(c.isalnum() or c in ".-_" for c in host)


def _matches_any(host: str, patterns: list[str]) -> bool:
    host = host.lower().rstrip(".")
    for pattern in patterns:
        p = pattern.lower().rstrip(".")
        if host == p or host.endswith("." + p):
            return True
        try:
            if ipaddress.ip_address(host) in ipaddress.ip_network(p, strict=False):
                return True
        except ValueError:
            pass
    return False
