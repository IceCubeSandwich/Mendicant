# Mendicant

**Mendicant is a provider-agnostic, multi-agent security research
framework** with persistent graph-based memory, evidence-driven
reporting, human-in-the-loop governance, and a terminal-first operator
experience. It is built for **authorized security work only**: every
consequential action stops at a human approval gate scoped to the
engagement, out-of-scope activity is a hard stop, and every decision is
audited.

> **Authorization required.** Only run Mendicant against systems you
> own or are explicitly authorized to test. See
> [docs/mendicant/authorization.md](docs/mendicant/authorization.md).

Mendicant is a fork of [Mitsu](https://github.com/ARCANGEL0/Mitsu)
(MIT), reshaped into an assessment platform. This is the initial public
beta: functional and heavily tested against inert fixtures, not
production-hardened.

## Features

- **Multi-agent fleet with provider-agnostic inference.** Hosted and
  self-hosted providers are treated equally through a profile/pool
  layer; models are selected by provider and model ID, with concurrency
  and usage limits per profile.
- **Persistent graph-based memory.** Assets, findings, and evidence
  relationships are stored in PostgreSQL and survive restarts.
- **Evidence integrity and reporting.** Findings carry evidence with
  claim digests; verification requires a human decision or a
  deterministic method, cross-engagement evidence is refused, and
  engagement reports reconcile evidence against recorded ground truth.
- **Human-in-the-loop governance.** High-impact tool categories require
  explicit per-call approval with engagement-scope validation; the same
  checks apply on the schema-guided and raw-JSON edit paths.
- **Terminal-first operator experience.** A keyboard-first console
  (usable at 80x24 and 120x36) with fleet control, live metrics, an
  approval drawer with schema-guided argument editing, and readable
  error surfaces.
- **Fixture mode** (`mendicant --fixture`): the full surface runs
  against a disposable embedded PostgreSQL with inert loopback-only
  profiles and no MCP servers. Safe for demos, CI, and evaluation.
- **Administrative CLI** (`mendicant admin ...`): read-only status,
  configuration validation, diagnostic export, and migration checks.
- **Skills governance.** Installed skills carry version, origin, trust,
  and permission metadata with a persisted ledger, review diffing, and
  auto-documentation on reload. Trust labels are informational and are
  not enforced as runtime security boundaries.
- **Redacted diagnostics.** Logs, startup/shutdown output, and
  diagnostic bundles pass secret-scan tests with planted canaries.

## Architecture

Python 3.10+ asyncio services over **PostgreSQL-only** persistence
(embedded `pgserver` in fixture/test mode), with alembic migrations, a
Textual TUI, an MCP integration layer, and fixture-based regression
testing throughout. Provider calls go through a clean-room pool
implementation informed by ScopeWeaver's architecture (see
[NOTICE.md](NOTICE.md)).

## Quickstart

```bash
pip install .            # or: pip install -e . for a checkout
mendicant --fixture      # full console, zero external services
mendicant admin status --fixture --json
```

Run the test suite (embedded PostgreSQL, inert fixtures, PTY terminal
tests):

```bash
XDG_RUNTIME_DIR=/tmp/mendicant-xdg-runtime python3 -m pytest tests/ -q
```

## Environments

- **Supported:** Linux or macOS with a PTY-capable terminal; Python
  3.10 to 3.12; PostgreSQL 14+.
- **Validated:** Linux (x86_64) on Python 3.12 with an embedded
  PostgreSQL fixture. Additional matrix legs (macOS, Python 3.10 to
  3.11) are configured in CI but were not exercised in the validating
  environment. See
  [docs/mendicant/known-limitations.md](docs/mendicant/known-limitations.md).

## Documentation

- [Setup](docs/mendicant/setup.md) and
  [configuration](docs/mendicant/configuration.md)
- [Authorization boundaries](docs/mendicant/authorization.md) and
  [data handling](docs/mendicant/data-handling.md)
- [Backup and recovery](docs/mendicant/backup.md) and
  [troubleshooting](docs/mendicant/troubleshooting.md)
- [Known limitations](docs/mendicant/known-limitations.md)
- [Regression scorecard](docs/mendicant/scorecard.md) and
  [supply-chain review](docs/mendicant/supply-chain.md)
- [Release process](docs/mendicant/releasing.md) and
  [changelog](docs/mendicant/changelog.md)
- [Development history](docs/development/) (phase-by-phase
  implementation notes)

## Contributing

Contributions are welcome. Please read
[CONTRIBUTING.md](CONTRIBUTING.md) before opening a pull request, and
note that this project only accepts changes consistent with its
authorized-use constraints: no offensive capability against
non-consenting targets, no weakened approval gates, and fixture-based
tests only.

## Security

To report a vulnerability, use the private channel described in
[SECURITY.md](SECURITY.md). Please do not file public issues for
security problems or include credentials, assessment data, or
unauthorized target information in any issue or pull request.

## Known limitations

Mendicant is public beta software. Observed platform compatibility is
limited to the validated environment above; skill governance trust
labels are informational; validation is fixture-based and does not
establish universal security or production readiness. The full list is
in [docs/mendicant/known-limitations.md](docs/mendicant/known-limitations.md).

## Credits and license

Mendicant is developed by Mendicant Labs as a fork of **Mitsu** by
[ARCANGEL0](https://github.com/ARCANGEL0/Mitsu). Both the upstream and
Mendicant-specific code are MIT-licensed; see
[LICENSE](LICENSE) and [NOTICE.md](NOTICE.md). Companion artwork is
inherited from upstream with credits in `pets/catalog.py`.
