# Backup, migration and rollback

## Backup

All durable state lives in PostgreSQL. Back up with the standard tools:

```
pg_dump -Fc -d mendicant -f mendicant-$(date +%F).dump
```

Keep dumps encrypted at rest; they contain engagement data and evidence
references (see [data-handling.md](data-handling.md)). The configuration
document (`MENDICANT_CONFIG`, default `~/.config/mendicant/config.json`)
contains no secrets; back it up alongside the database.

## Migration (upgrade)

1. Review the new revision's notes in `alembic/versions/` and the phase
   document that introduced it (`docs/mendicant/phaseN.md`).
2. Check state before upgrading:

   ```
   mendicant admin check-migrations --db $DSN
   ```

3. Take a backup (above).
4. Upgrade: starting any console against the database applies pending
   migrations automatically. For an unattended upgrade use alembic:

   ```
   alembic -x sqlalchemy.url=$DSN upgrade head
   ```

5. Verify:

   ```
   mendicant admin check-migrations --db $DSN   # expect exit 0
   ```

Migrations 0001-0008 are forward-only in practice; test the upgrade on
a restored copy before touching production data.

## Rollback

Rollback means restoring the pre-upgrade dump; there is no automatic
downgrade path for application data:

```
mendicant --db $DSN   # stop the console first
dropdb mendicant && createdb mendicant
pg_restore -d mendicant mendicant-<date>.dump
```

Then deploy the previous Mendicant version whose code matches the
restored schema (`mendicant admin check-migrations` must report exit 0).
Record what happened: interrupted or uncertain work is presented for
operator review on restart (FR-7.22); Mendicant never replays external
actions automatically.

## Data removal

Per-engagement export and removal follow the retention procedures in
[data-handling.md](data-handling.md); removal operations do not expose
unrelated engagements (FR-7.24, covered by the Phase 7 tests).
