# Setup

## Supported platforms

- Linux or macOS with a PTY-capable terminal.
- Python 3.10, 3.11 or 3.12.
- PostgreSQL 14+ for real engagements. Fixture and test mode use an
  embedded PostgreSQL (the `pgserver` package) automatically.

## Validated environments

Only the following environment was exercised during release
preparation: Linux (x86_64), Python 3.12, embedded PostgreSQL via
pgserver. macOS and Python 3.10 to 3.11 are configured in CI
(`.github/workflows/ci.yml`) but were not observed in the validating
environment. See `known-limitations.md` for the disclosed gap.

## Install

From PyPI (beta):

```
pip install mendicant
```

From a checkout:

```
pip install -e .
```

This installs the `mendicant` console entry point. The internal package
name remains `mitsu` (inherited module layout; see
[authorization.md](authorization.md) and the README attribution section).

## First run (fixture mode)

```
mendicant --fixture
```

Fixture mode starts a disposable embedded PostgreSQL, applies all
migrations, and runs the full console with an inert loopback-only LLM
profile and no MCP servers. Nothing in fixture mode can reach external
systems: use it for evaluation, demos and CI.

## Real database

```
createdb mendicant
mendicant --db postgresql+asyncpg://user@host/mendicant
```

Migrations run automatically at startup. To check migration state without
launching the console:

```
mendicant admin check-migrations --db postgresql+asyncpg://user@host/mendicant
```

Exit codes: 0 everything applied, 1 pending or unknown revisions, 2 usage
or environment errors.

## Configuration

Profiles and usage limits come from a JSON document (default
`~/.config/mendicant/config.json`, override with `MENDICANT_CONFIG`).
Validate and preview changes before applying:

```
mendicant admin validate-config ./candidate.json
# inside the console:
/config validate ./candidate.json
/config apply ./candidate.json
```

See [configuration.md](configuration.md) for the document format.

## Verifying the install

```
XDG_RUNTIME_DIR=/tmp/mendicant-xdg-runtime python3 -m pytest tests/ -q
```

Expected: all tests pass with PTY tests included. A green suite is a
beta gate, not a production-readiness claim (see
[known-limitations.md](known-limitations.md)).
