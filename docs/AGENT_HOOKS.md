# Native hook capture

All supported CLIs use one pipeline:

```text
Claude / Codex / agy native hook
  -> normalize event name + identify owner
  -> redact payload + atomically spool JSON
  -> collector -> Cubicle hook_events table
                      |
         managed orchestration only -> MLflow exporter
```

The capture function is `hook_events.capture`; the native adapters preserve the
response shape required by each CLI. Ownership is selected independently of the
native conversation ID: workers use their own attempt ID and parent linkage never
steals ownership. Direct sessions receive an ID derived from backend and native
session ID. If a direct hook omits its native ID, capture saves an ungrouped event
rather than inventing a session association.

All hooks have the same table columns: ID, owner ID/role (`cli`, `orchestrator`,
`worker`), backend, native session ID, event type, redacted payload, observation
and ingestion times. Original provider fields are retained in the payload. A
missing model in a native event remains missing; session-start evidence can still
identify the provider-reported model without fabricating it on other events.

## Installation and replay

```bash
cubicle db-init
cubicle init-hooks --agent codex
cubicle init-hooks --agent claude
cubicle init-hooks --agent agy
```

Use the Python environment containing the current Cubicle install. These commands
refresh adapter/helper copies and register absolute command paths in native config.
`cubicle orchestrate` also refreshes those copies without changing registrations.
A native agent may require trust approval or restart after changing hooks.

Both direct and managed sessions use `CUBICLE_HOME`, normally `~/.cubicle`.
The collector uses `CUBICLE_DATABASE_URL` from the environment or `CUBICLE_HOME/.env`.
Spools are private files, written atomically before attempting asynchronous
collection. Capture never needs MLflow. A database outage leaves files for replay;
`cubicle db-init` and MCP startup retry them idempotently. Collector errors go to
`logs/collector.log`; native adapter failures go to `logs/hooks.log` without dumping
payloads. Native hooks fail softly so capture failure does not halt the CLI.

Hook directories distinguish owners but share implementation and schema:

- `sessions/ID/hooks`: direct CLI sessions; no automatic MLflow reporting.
- `orchestrators/ID/hooks`: managed interactive sessions.
- `attempts/ID/hooks`: separately managed workers.

Schema version 10 migrates old supervisor/worker hook rows into `hook_events`.
Historical tables and old `supervisors/` and `runs/` spools remain readable for
migration/replay; new code does not use them as separate capture paths. Existing
standalone `data/telemetry.db` files are retained as historical data, without new
writes or automatic import. Hook evidence is partial and timestamps describe
observation, not inferred tool/model durations.
