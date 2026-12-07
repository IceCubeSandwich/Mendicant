# Configuration

Mendicant is configured by a versioned JSON document:

```json
{
  "version": 1,
  "profiles": [
    {
      "id": "team-openai",
      "provider": "openai",
      "model": "gpt-5",
      "base_url": "https://api.openai.com/v1",
      "api_key_env": "OPENAI_API_KEY"
    }
  ],
  "usage_limits": {
    "max_calls_per_window": 100,
    "window_seconds": 3600,
    "max_cost_usd": 25.0
  },
  "admin": {"log_level": "INFO"}
}
```

- `profiles`: the LLM profiles the pool may bind. `id` must match
  letters, digits, underscore, dot, dash. Secrets never live in this
  file: `api_key_env` names an environment variable that holds the key.
- `usage_limits`: call and cost ceilings per rolling window. At least one
  ceiling must be non-zero. Environment limits (`MENDICANT_MAX_CALLS`,
  `MENDICANT_MAX_COST_USD`, `MENDICANT_WINDOW_SECONDS`) win over the file
  at bootstrap and cannot be overridden by the document or by model
  output.
- `admin.log_level`: DEBUG, INFO, WARNING or ERROR.

## Change workflow

Every change is validated first; invalid changes are rejected wholesale
and the prior configuration (memory and disk) is preserved:

```
mendicant admin validate-config ./candidate.json   # no database needed
mendicant --fixture
> /config validate ./candidate.json                # preview + issues
> /config apply ./candidate.json                   # audited apply
> /config audit                                    # accepted/rejected trail
> /config show                                     # effective document
```

An accepted apply takes effect immediately (usage limits and log level
everywhere; profile replacement on non-fixture runtimes) and is written
to the audit trail with a correlation id.

## MCP servers

External tool servers hot-reload from JSON files in the MCP config
directory. Each tool entry documents its governance metadata:

```json
{
  "servers": [{"name": "nmap", "command": "...", "args": []}],
  "tools": [
    {
      "name": "run_exploit",
      "category": "exploit",
      "server": "nmap",
      "input_schema": {"type": "object", "properties": {}, "required": []},
      "version": "1.0.0",
      "origin": "servers.json",
      "trust": "reviewed",
      "permissions": ["network.read"]
    }
  ]
}
```

Trust classifications: `builtin`, `reviewed`, `unreviewed`,
`quarantined` (labels are stored verbatim; review with `/skills`).

## Environment variables

- `MENDICANT_DB`: PostgreSQL DSN (same as `--db`).
- `MENDICANT_CONFIG`: configuration document path.
- `MENDICANT_MAX_CALLS`, `MENDICANT_MAX_COST_USD`,
  `MENDICANT_WINDOW_SECONDS`: bootstrap usage ceilings.
- `MENDICANT_LOG_LEVEL`: startup log level.
- `MENDICANT_NO_PTY=1`: disable PTY terminal tests (test environments
  without a pseudo-terminal).
- `MENDICANT_PTY_NO_TICKS=1`, `MENDICANT_REGEN_GOLDEN=1`: test harness
  controls (freeze repaint timers; regenerate terminal goldens).
