# botlib

Pure-Blood `0.0.22` client SDK for [botd](https://botd.sh/)'s [Wire v1](https://botd.sh/specs/wire/) protocol.

[SOURCE](./protocol/SOURCE) pins the [client](./protocol/client-frame.json) and [server](./protocol/server-frame.json) schemas used here. A method in the schema may be unavailable on your daemon.

## Add the package

Use the root `botlib` package. The local socket API needs `std.os.Libc`. Declare `ffi: Ffi {}` in the executable and grant FFI on the dependency path:

```blood
Dep {
    name: "botlib",
    allow_ffi: true,
    source: .Git { url: "https://github.com/odonckers/botlib.git", rev: "<commit>" }
}
```

Run `blood pkg lock` and commit the consumer lockfile. Namespaces are fully qualified.

The public SDK frames Wire v1 on a byte stream. `botlib.Reader.new().read(chunk)` decodes envelopes. Call `frame.server_kind()` for the generated server tag and required envelope checks. Keep a reader per connection, check `failed` after reads and `complete()` at EOF. `botlib.hello()`, `hello_with_token`, `hello_with_pairing_code`, `create_pairing_code`, `list_devices`, `revoke_device`, `attach`, `credit`, `detach`, `heartbeat`, `send_message`, `cancel`, `answer`, `answer_text`, `read_task`, `submit_task`, `cancel_task`, `order_task`, `capture`, `describe_server`, `inspect_turn`, `read_bot_settings`, `save_bot_settings`, `project_command`, `agent_command`, `set_archived`, `rename_thread`, and `set_permission_mode` produce big-endian length-prefixed UTF-8 JSON. Per `ClientHello.pair` (`PairRequest`), `hello_with_pairing_code` carries the client HMAC-SHA256 `proof` and optional device `name`, never the raw pairing code. Multi-string request inputs use `botlib.TextAnswer`, `botlib.TaskSpec`, `botlib.OrderSpec`, and `botlib.CaptureSpec`.

## Remote transport (`botlib.transport`)

`transport.blood` provides `Pin`, `valid_pin`, `normalize_pin`, constant-time `pins_match`, `TcpEndpoint`, `Endpoint` (`Unix`, `Tcp`, `Bridge`), `parse_endpoint` (`unix:///abs/path`, `tcp://host:port`, `tls://host:port`, including bracketed IPv6 literals), nonblocking `TcpLink` (`std.os.tcp_connect_addr` with bounded timeout and 16 MiB frame budget), piped stdio `BridgeLink` (`std.sys.spawn_io` with separate stderr and zero shell interpolation), and `RemoteSession` reusing `botlib.client.Client` state machine, heartbeat, identity binding, and single-write guard. `botlib.transport` reads no credential files. Blood `0.0.22`'s `tls` package validates X.509 chains via `TrustStore` without a self-signed fingerprint-only bypass hook, so `Pin` / `pins_match` provide the constant-time DER fingerprint check directly.

## Local socket on Linux and macOS

Pass an absolute socket path from the trusted local route. Run the session on a worker with one owner. A connection never starts a process, opens TCP or tries another route. The kernel peer effective UID must match the caller before the first byte. Blood uses `SO_PEERCRED` on Linux and `getpeereid` on macOS. This trusts processes of the same user. Neither a PID nor a server name proves application identity.

```blood
provide { std.os.Libc } {
    let s = botlib.local.session(path, botlib.client.open(thread))
    defer botlib.local.Session.close(move s)
    if s.connect() {
        while !(s.poll(50) is .Closed) {
            // Read s.client here and service the application's action queue.
        }
    }
}
```

Use `botlib.client.resolve("local", "chief")` in place of `open(thread)` for a standing thread. Keep the same session for that selection. `connect() -> bool` verifies the peer and writes hello. Wait for `s.client.live` before acting. The first operator hello binds the server, log ID and role. A changed binding closes the link before sending subscription bytes. Only an explicit new selection can accept a different identity.

- `s.poll(timeout_ms: u64) -> botlib.local.Poll` returns `.Idle`, `.Progress` or `.Closed`. Call again on idle. The timeout bounds the read. Protocol writes have a separate one-second budget. Hello must arrive within five seconds. Each side sends a heartbeat when idle for the negotiated interval. Three intervals without a complete envelope close the session.
- Immediately pass a nonempty request from `s.client` to `s.write(action.view_of(), timeout_ms)` once, before polling or constructing another request. The session rejects a second write for the same request ID. On failure, discard the bytes and inspect `s.client.unknown`. Never enqueue encoded commands across connections.
- `s.disconnect()` invalidates the current epoch. After loss, use caller-controlled backoff and `s.connect()` to request a fresh snapshot. The binding and any uncertain ID survive. Resolve uncertainty as described below before discarding the session.

For a separate framing loop, `botlib.local.open(path: str) -> Option<Link>` returns a verified nonblocking socket or `.None`. A full backlog can refuse the connection immediately. Defer `botlib.local.Link.close(move link)`. `link.read(timeout_ms: u64)` returns `.Data(bytes)` (up to 64 KiB), `.Timeout`, `.Eof` or `.Error`. Keep one Reader per link and enforce the 16 MiB frame limit. `link.write(bytes.view_of(), timeout_ms: u64) -> bool` shares one deadline across partial writes. Both operations cap waits at 60 seconds. Zero polls immediately. EOF, read error and failed write make the link unusable. The raw link leaves Wire identity, heartbeat and reconnect policy to the caller.

## List bots and reopen a session

Use `botlib.client.inventory(route)` with the same loop as a thread client. Wait for `live`. Read `bots`, `projects` and `threads` as vectors keyed by `id`. Capture the inventory epoch with the selection. A bot can have an empty `standing_thread`. A thread with a `bot` belongs to that bot. A nonempty `task` identifies a worker. Archived rows remain visible.

For an explicit create action on a live local inventory session `s`, take the project ID from `s.client.projects` and the profile, model ID and optional string options from the daemon's advertised settings. Use distinct fresh UUIDv7 values for the command and thread.

```blood
let spec = botlib.client.Session {
    project: project, profile: profile, model: model, title: title,
}
let bytes = s.client.create_session(epoch, command, thread, spec)
if !bytes.is_empty() && !s.write(bytes.view_of(), 1000) {
    // Inspect s.client.unknown before reconnecting.
}
```

The default permission mode is `approval_required`. An unlisted project, stale epoch, existing thread or uncertain command produces no bytes. Wait for both `result == "accepted"` and the requested thread ID in the live inventory. Either can arrive first. On rejection inspect `error`. Never retry an uncertain create automatically.

For a user selection, call `s.client.reopen(epoch, thread)` with the displayed inventory epoch. It returns `.None` for an invalid selection. For `.Some(client)`, use `botlib.local.session(path, move client)` on the same trusted route. Connect and poll as above. Wait for a live snapshot before displaying items. Reopen checks the server, log, operator role, thread, project and plain session role. Wire omits the default session role. Reopening an archived session leaves its archive flag unchanged. Use `resolve` for a standing thread.

## Read output and answer state

On a live operator thread, write `s.client.item_output(epoch, item)` immediately like the create request. One read can be pending alongside a command. Match `s.client.output.item` and inspect `state` after polling.

- `pending` waits for the matching reply. `ready` carries the Wire `ItemResult` in `output.result`. Command results include output text and an optional exit code. Tool results preserve arbitrary JSON and `is_error`.
- `absent` means botd has no result for that ID. `error` carries the request error in `output.error`. Link failures use `s.client.error`. A resubscription or disconnect clears the read.
- `pending` on the client lists open requests and agent decisions. `resolved` records harness resolutions. `decisions` lists closed agent decisions supplied in the snapshot, with `id`, `state`, answer kind and chosen option. Text content stays private. Snapshots may omit closed decisions. An accepted command alone never records an answer.

## Shared thread client

For a configured bridge, have the application open the trusted route. Keep stdout binary and stderr separate. The shared client below handles framing itself.

```blood
let c = botlib.client.open(thread)
let first = c.start()
let next = c.feed(chunk)
```

Write each nonempty result's `.view_of()` fully in order, starting with the hello before reading any bytes. Send `botlib.heartbeat()` after `c.host.heartbeat_ms` idle milliseconds once connected. Close on three missed beats, `c.closed`, EOF or write failure. Call `c.lost()`, discard outstanding reads and start again on a new bridge. A gap triggers a fresh subscription. Reconnect always requests a full snapshot. A direct thread client retains the first server, log and role across reconnects.

Render `c.items`, `c.streaming`, `c.turns`, `c.contact` and `c.pending` as untrusted data. A live version-zero stream with no thread has `c.exists == false`. It stays subscribed until creation. Only act when `c.live`, `c.exists`, `c.inflight.is_empty()` and `c.unknown.is_empty()`. Capture `c.epoch` with the displayed action. Supply distinct fresh UUIDv7 strings for command, turn and item on send.

- `c.send(epoch, command, turn, item, text)` queues a message.
- `c.answer(epoch, command, id, option)` takes a pending ID and offered option ID. An empty option list is read-only.
- `c.answer_text(epoch, command, id, text)` answers an open agent decision (`agent == true`) with free text.
- `c.cancel(epoch, command, turn)` requests cancellation or interruption based on the observed phase.
- `c.read_task(epoch, task)` and `c.inspect_turn(epoch)` are correlated reads populating `c.task_read` (`TaskRead`) and `c.turn_obs` (`TurnObservation`), cleared on resubscribe or disconnect.
- `c.submit_task(epoch, command, spec)`, `c.cancel_task(epoch, command, bot, task)`, and `c.capture(epoch, command, spec)` issue task and capture commands on live operator clients with the same epoch, single-inflight, and unknown-outcome guards.

Empty action output means no write. Only botd commits decisions, grants authority, persists history and schedules work. Wait for the daemon's events. Check `c.error`, `c.result` and `c.unknown` (last uncertain command ID). A lost reply or `unavailable` preserves the command ID and blocks all further writes, including replacement IDs. After reconnecting, independently verify the outcome on the original daemon. Only then call `c.reconciled(epoch, command)` with that ID and the current epoch. It checks the server, log, role and epoch and unlocks local actions. It cannot verify the outcome itself. If uncertain, leave it blocked. No automatic command replay.

### Recorded outcomes

Read these fields only on a live view. Keep the route, server, log and thread together. Match records by durable ID within that scope.

- `botlib.client.Turn.outcome` is the Wire `turn_finishing.outcome.kind`, retained at settlement and restored from `state.outcome.kind`. Values are `completed`, `interrupted` and `failed`. Empty means unavailable or unknown. A queued cancellation uses `phase == "cancelled"`. The existing `interrupted` flag means someone requested an interrupt.
- `Client.resolved` holds `botlib.client.Resolved` records in request opening order. All fields are strings. `id` and `turn` identify the harness request. `resolution` is `answered`, `withdrawn` or `expired`. An answered request has `answer` equal to `choose` or `answers`. Only `choose` has an `option` ID. An exact, unique ID match supplies the original `label`. If the ID appears more than once, `Client.answer` refuses it. A recorded answer from another client still carries that ID with an empty label. Never infer a label from the ID. Other fields without a value are empty. Treat labels as untrusted display text. Free-text answers and failure messages stay out of this projection.
- Live resolutions and snapshots use the same matching rules. A choice absent from the original options triggers resubscription on an event and closes a malformed snapshot. A gap, resync or disconnect clears the projected outcomes. Revoking an alias drops the view. Only a fresh authoritative view can repopulate it.

These records grant no authority. A submitted command or local key never produces an outcome. Keep uncertain commands blocked even if an answer appears. Wire v1 supplies no request ID on a tool item. Display item status, request choice and turn outcome separately. A shared turn does not establish causality.

## Resolve a standing thread

For an explicit operator action such as `--host nas attach chief`, the application selects the configured, trusted route for `nas` (see [`route/README.md`](./route/README.md)). Never construct a shell command from a bot or host name. Pass that bridge's bytes to `let c = botlib.client.resolve("nas", "chief")` with the same loop above. The alias need not match the server name.

Wait for `c.live`. The client requires an operator hello, subscribes to management, selects exactly one matching name with a bot UUID and standing thread UUID, then checks the thread's standing role and owner. Read `c.host.server`, `c.host.log_id`, `c.contact.bot`, `c.thread` and the bot's `c.tasks`. Management inventory is separate from public directory discovery.

Wire v1 supplies a server name and event log UUID. Neither authenticates the daemon. The trusted transport must verify the endpoint before exchanging bytes. Keep the route bound to that endpoint. Only reuse a live selection on that same trusted route. `c.start()` checks the previous binding again. To use a separate client on the same verified route, pass the complete live `c.target` value inside `.Some` to `botlib.client.pinned(target)`. Never treat a cached name, inventory row or log UUID as authorization.

A missing or ambiguous match, refusal, removal, changed binding or management gap closes the view. Discard queued UI actions. Reconnect explicitly on a trusted route and require a new selection for changed identity. The client never falls back to a remembered thread. A user-selected ordinary session still uses `open(thread)`.

## Verify

From the repository root with Blood `0.0.22`, Clang 16+, and Python 3.11+:

```sh
bash testing/verify.sh
```

The script checks `server.blood` against `protocol/server-frame.json`, fetches locked dependencies, runs `blood check`, `blood test --engine vm`, `blood test --engine native`, `blood lint`, builds `probe.main --dev` in a short temporary directory to run `testing/blood/local.py`, `testing/blood/direct.py`, and `testing/blood/replay.py`, and builds `botroute.main --dev` to confirm a missing host exits `2` without writing protocol bytes.

To regenerate server tags after an intentional protocol sync, run `python3 testing/blood/schema.py`.

To run the live harness against a pure-Blood `botd` binary and a disposable PostgreSQL cluster, set `BOTD_BIN` (and optionally `BOTD_SCHEMA`, which defaults to `../botd/store/initialize.sql` when present):

```sh
BOTD_BIN=/path/to/botd bash testing/verify.sh
```

## License

[MIT](./LICENSE).
