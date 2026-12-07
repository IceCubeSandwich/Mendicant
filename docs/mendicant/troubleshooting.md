# Troubleshooting

## "database: unreachable" or ConnectionRefused

The console degrades (status bar shows the failure) instead of crashing.
Check the DSN with the read-only CLI, which works even when the
database is down:

```
mendicant admin status --db postgresql+asyncpg://user@host/db
```

## Migrations pending after upgrade

```
mendicant admin check-migrations --db $DSN
```

Exit 1 with pending revisions: start any console against that database
(migrations run at startup) or apply manually with alembic. Never edit
`alembic_version` by hand.

## PTY tests skip or fail in CI

The terminal tests need a real pseudo-terminal (Linux/macOS). Skips
under `MENDICANT_NO_PTY=1` are expected; in CI they are treated as
failures ("skipped is not passed"). If they skip unexpectedly, check
that the environment variable is unset and the platform supports `openpty`.

## Golden mismatches after an intentional UI change

Regenerate, then verify determinism with two plain runs before
committing:

```
MENDICANT_REGEN_GOLDEN=1 XDG_RUNTIME_DIR=/tmp/mendicant-xdg-runtime \
  python3 -m pytest tests/test_phase6_5.py tests/test_phase9_3.py -q
python3 -m pytest tests/test_phase6_5.py tests/test_phase9_3.py -q   # twice
```

Review the diff: goldens are reviewed artifacts, not refreshed
casually.

## pgserver will not start in tests

```
export XDG_RUNTIME_DIR=/tmp/mendicant-xdg-runtime
mkdir -p "$XDG_RUNTIME_DIR"
```

Without `XDG_RUNTIME_DIR` the embedded PostgreSQL refuses to start on
some systems. A stale data directory (`/tmp/mendicant-test-pgdata`) can
also block startup after an unclean shutdown; remove it and re-run.

## Diagnosing a redacted bundle

```
mendicant admin export-diagnostics --db $DSN --out /tmp/bundle.json
```

The bundle carries health, configuration, error history and version
information with secrets redacted. Attach it to bug reports; it never
contains raw evidence or credentials by default.

## Verbose logging

Set `admin.log_level` to DEBUG via `/config apply`, or start with
`MENDICANT_LOG_LEVEL=DEBUG`. Startup and shutdown logs are redacted
(FR-7.19).
