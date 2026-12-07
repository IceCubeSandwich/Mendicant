# Data handling

## What Mendicant stores

- Engagement graph (assets, findings, goals, intents), verification
  records and retraction lineage.
- Evidence references with redacted previews; raw evidence stays where
  the operator put it.
- Approval decisions with edit trails and correlation IDs; tool execution
  audit rows.
- LLM usage events (latency, tokens, error class; cost when the provider
  reports it, NULL otherwise, never zero).
- Configuration audit trail and skills governance records.

## Secrets

- API keys live in environment variables, never in the configuration
  document, the database, or diagnostic bundles.
- Redaction (provider keys, credential patterns) is applied to logs,
  diagnostics, evidence previews and PTY transcripts. Redaction is
  pattern-based; novel secret formats are a known limitation (see
  [known-limitations.md](known-limitations.md)).
- Diagnostic export is redacted by default and contains no raw evidence
  or credentials (FR-8.05; enforced by secret-scanning tests with
  planted canaries).

## Retention and deletion

Retention defaults are an open maintainer decision (see the PRD);
until then, keep data only as long as the engagement authorization
requires and dispose of it afterwards:

1. Export per engagement: `mendicant admin export-diagnostics` covers
   service state; engagement records are exported with standard
   PostgreSQL tooling (see [backup.md](backup.md)).
2. Delete per engagement: remove the engagement's rows transactionally
   per your retention policy. Deletion must not expose unrelated
   engagements; the Phase 7 isolation tests cover this boundary.
3. Verify: re-open the console read-only (`/sessions`,
   `/evidence --engagement <id>`) to confirm removal.

## Cross-engagement isolation

Every inspection surface filters by engagement; the Phase 7 isolation
suite asserts zero cross-engagement disclosure with synthetic fixtures.
If you suspect a leak, treat it as a release-blocking defect and report
it per [known-limitations.md](known-limitations.md).

## Privacy

Fixture mode writes only synthetic loopback data and lives in a
disposable embedded PostgreSQL under `/tmp`; nothing leaves the machine.
