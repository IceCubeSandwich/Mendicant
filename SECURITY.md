# Security Policy

## Scope

Mendicant is an authorized security research platform. Vulnerabilities
in Mendicant itself (the framework, its TUI/CLI, persistence layer,
authorization gates, or distribution packaging) are in scope for
private disclosure.

Vulnerabilities you find in *other* systems while using Mendicant belong
to those systems' owners; follow the rules of your engagement and their
disclosure policies.

## Reporting a vulnerability

**Please use GitHub private vulnerability reporting** (Security
Advisories) on this repository: from the repository page, go to the
**Security** tab and choose **Report a vulnerability**. This opens a
private advisory visible only to you and repository maintainers.

Do **not** file a public issue for a security problem, and do not
include credentials, real assessment data, or unauthorized target
information in any report, issue, or pull request.

If private reporting is unavailable for any reason, say so in a public
issue *without details*, and the maintainers will enable an
alternative channel. Maintainer contact addresses are intentionally
not published in this file.

## What to include

- Mendicant version (`mendicant admin status --json` output helps).
- Python version, operating system, and PostgreSQL version.
- A minimal reproduction using fixture mode where possible.
- Impact assessment, especially anything touching the authorization
  boundary, evidence integrity, or engagement isolation.

## Our commitments

- We acknowledge reports within a reasonable timeframe and keep the
  advisory private until a fix is released.
- We credit reporters unless they ask otherwise.
- Fixes ship through the gated release process in
  [docs/mendicant/releasing.md](docs/mendicant/releasing.md).

## Supported versions

Only the latest beta receives security fixes. There are no long-term
support branches yet.
