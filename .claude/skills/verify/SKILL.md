---
name: verify
description: "Verify the pure-Blood 0.0.22 botlib Wire v1 SDK, offline socket probes, Wire v1 corpus replay, and botroute SSH bridge opener."
---

# Verify botlib

All commands run from the `botlib` repository root with Blood `0.0.22`, Clang 16+, and Python 3.11+ on `PATH`.

## Full Offline Verification

Run the end-to-end offline verification script:

```sh
bash testing/verify.sh
```

This script verifies:

1. `python3 testing/blood/schema.py --check` confirms `server.blood` matches `protocol/server-frame.json`.
2. `blood pkg fetch` verifies `package.lock` dependencies (including `toml` for `route/cli`).
3. `blood check` type-checks the workspace (`.`, `testing/blood`, `route/cli`).
4. `blood test --engine vm` and `blood test --engine native` run the unit tests across `botlib`, `probe`, and `botroute`.
5. `blood lint` checks lint rules (pre-existing `swappable_str_params` advice notes do not fail the exit status).
6. Builds `probe.main --dev` in a short temporary directory under `/private/tmp` (macOS) or `/tmp` (Linux) and runs:
   - `testing/blood/local.py`: peer/path validation, timeout, data, EOF, and stalled writes over Unix sockets.
   - `testing/blood/direct.py`: real sockets with the shared client (fragmented hello, identity refusal, fresh snapshot, heartbeat, silence timeout, oversize header).
   - `testing/blood/replay.py`: two native processes replaying `testing/blood/wire-v1.jsonl` (split UTF-8, duplicate events, gap resubscription, reconnect, stale choice, error, malformed frames).
7. Builds `botroute.main --dev` and confirms a missing host alias exits `2` without writing any protocol bytes.

The script removes its temporary directory on exit and leaves no build artifacts in the working tree.

## Individual Commands

When iterating on a single area:

- Schema check / regenerate: `python3 testing/blood/schema.py --check` (or omit `--check` after updating `protocol/server-frame.json`)
- Type check: `blood check`
- Unit tests: `blood test --engine vm` / `blood test --engine native`
- Lint: `blood lint`

## Live Daemon Tests (Phase 1)

`testing/blood/live.py` and `testing/blood/direct_live.py` are legacy reference scripts that still import the removed Python SDK. Replacing them with a pure-Blood live harness against a disposable `botd` instance is tracked for Phase 1.
