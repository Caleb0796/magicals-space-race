# durable/ - Durable Intelligence workflow sync (team MagicalS)

`worker.py` mirrors the ledger to Durable workflows. It is read-only on PG and never calls the game server.
- Every `fsm` row (M1 launch tasks and playbook tasks) becomes one idempotent workflow transition
  (workflow `launch:<co>:<task>` / `playbook:<co>:<pb>`, key `<co>:<task>:<version>`).
- Every `decisions` row (Fable, from swarm/decider.py) becomes `decision:<co>:<event_id>`.
- States follow the cookbook (PLANNED, FUELED, AWAITING_WEATHER, LAUNCHED, IN_TRANSIT, ARRIVED, DEPLOYED);
  the raw step stays in the payload.
- Wake events (first costed step sent, launch_transit receipt, step FAILED, asset deployed) append to
  `events.jsonl` and run `swarm/decider.py --once` once per event key (120 s timeout; skipped if the file is absent).

Backlog mode: with no credentials, rows go to `outbox.jsonl` with status `backlog`. When credentials
appear, the next pass back-fills them in order and stops at the first error.

Owner: paste into the team `.env` (values from the organisers): `DURABLE_API_URL=...` and
`DURABLE_API_TOKEN=...` (alias `DURABLE_API_KEY`). The request shape (PUT {url}/workflows/{id}/transitions/{version},
Bearer + Idempotency-Key) is UNVERIFIED; adjust `build_request` once the real API is known.

Run: `.venv/bin/python durable/worker.py --once | --demo` (no flag = loop; the brain starts it).
Judges: the Durable dashboard shows one workflow per task/decision; locally `outbox.jsonl` (sync log) and
`events.jsonl` (wake log: workflow id, event id, decision id) are the same trace.
