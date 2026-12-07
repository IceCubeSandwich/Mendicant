# Changelog

All notable changes to Mendicant are documented here. Mendicant follows
the public-beta release process in `releasing.md`; nothing in this file
is published without explicit maintainer approval (FR-10.09).

## v0.1.0b1 (v0.1.0-beta.1, initial public beta)

Mendicant is a hard fork of Mitsu (by ARCANGEL0, MIT) shaped into an
authorized red-teaming platform. PostgreSQL only, fixture mode by
default, human-in-the-loop approval on high-impact tool categories.

### Added

- Authorization layer: engagement scopes, target binding, credited
  actions only; out-of-scope actions are refused and audited.
- Human-in-the-loop approval gates with double-decide race protection.
- Evidence ledger with verified/candidate/retracted states, claim
  digests, cross-engagement isolation, and engagement reports that
  reconcile evidence against fixture ground truth.
- Fixture mode with inert tool fixtures, loopback-scope targets, and
  planted canary secrets as detection controls.
- Diagnostic bundles, health snapshots, metric freshness reporting,
  and redacted exports that pass secret-scan tests.
- Skills governance: catalog metadata (version, origin, trust,
  permissions), a persisted governance ledger, `/skills review` and
  `/skills document`, and auto-documentation on `/mcp reload`.
- Operator console accessibility pass: keyboard-only approval flow,
  readable error surfaces, screen-reader friendly metrics.
- Admin CLI: config validation, migration management, status with
  `--json`.
- Release infrastructure: reproducible build with provenance, supply
  chain inventory with license review, regression scorecard, beta
  validation runner, gated release script, CI workflow with
  skipped-is-not-passed enforcement.

### Changed

- Public branding is Mendicant throughout (package metadata,
  entrypoint `mendicant`, README, docs); Mitsu attribution retained.
- Distribution cleanup: obsolete caches, inherited dev assets, and
  auto-publish workflows removed from the release surface.

### Migration notes (fresh installs and upgrades)

Database migrations run automatically on service start and are
managed via alembic. The beta ships migrations `0001` through
`0008`:

- `0001` to `0007`: engagement, authorization, evidence, telemetry,
  and observability schemas from phases 1 to 8.
- `0008_phase9_skills_governance`: adds the `skill_governance` table
  (unique `name`, version, origin, trust, permissions, source, and
  audit timestamps). Rolling back past `0007` drops this table.

Upgrade path: install the new package, run
`mendicant admin check-migrations --fixture` (or let the service start
and migrate automatically), then verify
`mendicant admin status --fixture --json` reports the expected head
revision. `mendicant admin upgrade` applies pending migrations
manually.

### Rollback guidance

Rollback is backup-based, never a downgrade-in-place:

1. Stop the service.
2. Take a fresh backup (`docs/mendicant/backup.md`, `pg_dump -Fc`).
3. To return to the previous version: drop the migrated database,
   restore the pre-upgrade backup, reinstall the previous package
   version, and start the service. Alembic history is append-only in
   operation; do not edit applied migrations.
4. If rollback follows a failed partial migration, inspect
   `alembic_version` in the database and reconcile manually against
   the migration that reported the error before restoring.

No data format outside PostgreSQL is authoritative, so a consistent
restore point plus the matching package version is sufficient.
