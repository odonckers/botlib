# botlib

Follow [odonckers/conventions](https://github.com/odonckers/conventions) for the rules every odonckers repository shares. This file adds only this project's own.

`botlib` is a pure-Blood `0.0.22` client SDK for [botd](https://github.com/odonckers/botd)'s Wire v1 protocol, matching the root-package layout of `memlib`.

## Layout

- Root (`*.blood`, `package.blood`): the `botlib` Blood package.
- `route/cli/`: the `botroute` SSH bridge opener (`botroute.main`).
- `protocol/`: pinned Wire v1 schemas (`SOURCE`, `client-frame.json`, `server-frame.json`).
- `testing/blood/`: `probe` test driver, `schema.py` generator for `server.blood`, synthetic corpus `wire-v1.jsonl`, standalone `wire_ref.py`, offline test scripts (`local.py`, `direct.py`, `replay.py`, `remote.py`), and `live.py` (stdlib-only live harness against pure-Blood `botd` when `BOTD_BIN` is set).
- `testing/claude/`: synthetic Claude harness retained for live daemon testing.
- `testing/verify.sh`: full offline verification runner.

## Rules

- Only the wire protocol. `botlib` reads no botd file, database, or config beyond `[hosts]` (in `botroute`), and never shells out to `bot`. If it needs something the protocol lacks, that goes into botd's spec first.
- No process of its own. A client opens one connection. It never starts a daemon or tries another route.
- `server.blood` is generated from `protocol/server-frame.json` via `python3 testing/blood/schema.py`. Commit `protocol/` and `server.blood` together after syncing from botd.
- Keep `package.lock` committed and verified with `blood pkg fetch`.

## Commands

Run from the repository root with Blood `0.0.22`, Clang 16+, and Python 3.11+ on `PATH`:

- `bash testing/verify.sh`: runs schema check, `blood pkg fetch`, `blood check`, `blood test --engine vm`, `blood test --engine native`, `blood lint`, offline socket/replay/remote probes, and `botroute` build + refusal check.
- `python3 testing/blood/schema.py --check`: fails when `server.blood` is stale.
- `blood check`: type-check workspace members (`.`, `testing/blood`, `route/cli`).
- `blood test --engine vm` / `blood test --engine native`: run unit tests.
- `blood lint`: lint all workspace members.
