# Known limitations (public beta)

Consolidated from the phase documents. Passing tests do not establish
production readiness or universal security; these limitations are
disclosed per the Phase 10 exit condition.

## Release status

- **Mendicant is public beta software.** The API, configuration format,
  database schema, and operator workflows may change without a
  deprecation window between beta releases.
- **Real-world reliability has not been comprehensively validated.**
  All validation is fixture-based; no production deployment history
  exists.
- **Production readiness has not been established.** Do not deploy
  Mendicant as an unattended or safety-critical component.

## Security-relevant

- **Redaction is pattern-based and English-centric.** Novel secret
  formats evade it; diagnostics and previews can only be as safe as the
  patterns. Treat any new secret shape as a redaction-pattern patch.
- **Trust labels are not enforced at runtime.** `/skills` documents and
  reviews `trust` classifications, but a `quarantined` label does not by
  itself stop a tool from running; enforcement is a follow-up.
- **Approval UX assumes a watching operator.** A rubber-stamping
  operator defeats the gate; nothing in the platform measures approval
  quality.
- **Fixture suite gates are finite.** The scorecard (scorecard.md)
  counts synthetic-fixture results, not real-world defect rates.

## Platform and packaging

- **Validated matrix is narrower than the documented one.** Documented
  support: Linux/macOS, Python 3.10-3.12, PostgreSQL 14+. Observed
  validation: Linux, Python 3.12, embedded PostgreSQL (pgserver).
  macOS and 3.10/3.11 legs exist in CI but were not observed locally.
- **GitHub workflows were not executed on GitHub.** ci.yml and
  release.yml are validated YAML plus a mirrored local runner
  (scripts/ci_local.sh) that was executed end-to-end; first real CI runs
  may surface environment-only issues (for example pgserver startup
  policies on hosted runners).
- **PTY goldens assume frozen repaint timers** (MENDICANT_PTY_NO_TICKS=1)
  and Linux-style terminals at 80x24 and 120x36.
- **svglib (LGPL-3.0-or-later)** ships transitively via xhtml2pdf;
  reviewed and accepted for beta with attribution (supply-chain.md).
  Replacement with a permissive renderer is the follow-up.

## Operational

- **Config audit and policy audit logs are per-process.** Durable
  policy-affecting events live in approval/execution rows linked by
  correlation ID; the in-memory trails do not survive restart.
- **Skills governance rows have no operator-facing delete.** Removed
  skills stay visible as `removed` in `/skills review` until reconciled
  out of band.
- **Usage ceilings are process-wide**, not per-profile.
- **Host metrics are optional** (psutil); when unavailable the bundle
  reports `available: false` rather than estimating.
- **Legacy companion surface** (`--legacy`) is inherited Mitsu code kept
  for attribution; it is not the assessment platform and is not
  covered by the Mendicant phase gates.

## Skipped checks

None at release time: the local CI run observed 336 passed with zero
skips, and CI treats any skip as a failure.
