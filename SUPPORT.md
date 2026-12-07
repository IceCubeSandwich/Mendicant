# Support

## Where to get help

- **Documentation**: start with
  [docs/mendicant/setup.md](docs/mendicant/setup.md),
  [docs/mendicant/configuration.md](docs/mendicant/configuration.md),
  and [docs/mendicant/troubleshooting.md](docs/mendicant/troubleshooting.md).
- **Fixture mode**: `mendicant --fixture` runs the full console with
  zero external services and is the fastest way to check whether a
  problem is environmental.
- **Admin CLI**: `mendicant admin status --fixture --json` and
  `mendicant admin export-diagnostics` produce redacted diagnostics
  suitable for attaching to a report.

## Asking questions and reporting bugs

Use the repository's issue tracker with the bug report template. When
filing an issue:

- Include the Mendicant version, Python version, operating system, and
  PostgreSQL version.
- Prefer fixture-mode reproductions.
- **Never attach credentials, real assessment data, engagement scopes,
  or unauthorized target information.** Replace sensitive values with
  placeholders before posting.

## Response expectations

This is a small open-source beta project. There are no SLAs; issues
are handled as maintainer time allows.

## Security issues

Do not use public issues for security problems. See
[SECURITY.md](SECURITY.md) for the private reporting channel.
