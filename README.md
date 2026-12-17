# burrow-channel-hermes

Hermes Agent (Nous Research, https://github.com/NousResearch/hermes-agent)
platform plugin for Burrow federation. A sibling of
`burrow-channel-claude-code` and `burrow-channel-openclaw`: the same runtime
socket, runtime id and token, with Burrow attention events delivered into a
Hermes session and replies pushed back. The repository is
`burrow-channel-hermes` (formerly `hermes-suite-channel`; GitHub redirects the
old URL). Since v0.5.0 the Python distribution, the package
(`hermes_burrow_channel`) and the installer result lines carry the same name.

Status: transport, Hermes platform adapter, installer (task 01a0d6c5 stages
1-4).

The repository root IS the Hermes plugin directory: `plugin.yaml`
(`kind: platform`, name `burrow-platform`), `__init__.py` exporting
`register`, and `adapter.py`. `register(ctx)` registers the gateway platform
`burrow` (config keys `platforms.burrow`, `platform_toolsets.burrow`). Before
v0.5.0 it was `startup_suite`; see "Platform rename" for moving a home that
holds state under the old key.

Hermes versions: tested in CI against hermes-agent v0.21.5 (`fdec926ef54391edcf6caad5f7f6761fdcccdaa2`)
and v1.0.3 (`0d1146454c1f98757ec420f14ab480c29dc8367e`). On 1.0, `platform_rename.py` is a
known limitation (see "Platform rename"), and the 1.0 log warnings are covered under
"Burrow tools (MCP)" and "Env names".

## Install

Prerequisite: Hermes Agent is installed and `hermes` is on PATH (or pass
`--hermes BIN`), and Hermes's runtime environment has the `mcp` Python
package (the `mcp` extra). Without it Hermes refuses the Burrow MCP server
with "requires the 'mcp' Python SDK, but it is not installed" (measured; the
socket channel still works, the Burrow tools do not). Note that once a plugin
with Python dependencies is enabled, Hermes runs on a per-home managed
environment (`$HERMES_HOME/installs/<id>/environments/<id>/venv`, measured at
fdec926e: it replaces the install's own site-packages on `sys.path`), so `mcp`
must be installed THERE; `mcp==2.0.0` is what was measured. In Burrow, register
a federated runtime for the agent and generate its token (the token is shown
once).

```sh
# From a checkout (the token on stdin; it is never accepted on argv):
printf '%s' "$BURROW_TOKEN" | ./install.sh \
  --url wss://burrow.example.com/runtime/ws --runtime-id my-runtime --allow-all-users

# One command, no checkout (stdin is the script here, so the token comes from
# --token-file, else a no-echo prompt on the terminal):
curl -fsSL <raw url>/install.sh | bash -s -- \
  --url wss://burrow.example.com/runtime/ws --runtime-id my-runtime \
  --token-file ~/.burrow-token [--hermes-home DIR]

hermes gateway restart     # or `hermes gateway run` in the foreground
```

The token is read from `--token-file PATH` when given; else from stdin when
stdin is not a terminal and the script is a file (under `curl | bash` stdin is
the script); else from a no-echo prompt on `/dev/tty`. `--token` and
`--token=...` are refused with an error: argv is readable by every local user
through `ps` and `/proc/<pid>/cmdline`.

What install.sh changes, and nothing else:

| Where | What |
| --- | --- |
| `$HERMES_HOME/mcp-tokens/burrow-platform.runtime-token` (mode 0600, directory 0700) | the token, and nothing else. Never in `.env`: see Security notes |
| `$HERMES_HOME/.env` (mode 0600) | `BURROW_URL`, `BURROW_RUNTIME_ID`, `BURROW_RUNTIME_TOKEN_FILE` (the path above); `BURROW_ALLOW_ALL_USERS=true` with `--allow-all-users`, `BURROW_ALLOWED_USERS` with `--allowed-users CSV`. Each is ALSO written under its deprecated `SUITE_` name, so a downgrade to v0.2.0 (which reads only `SUITE_`) still connects. A `BURROW_RUNTIME_TOKEN` or `SUITE_RUNTIME_TOKEN` line an older install wrote is removed |
| `$HERMES_HOME/plugins/burrow-platform` | the plugin, via `hermes plugins install <source> --ref <sha> --no-enable`, then `hermes plugins enable burrow-platform` |
| `hermes_burrow_channel/_build.py` in that copy | `BUILD = "<installed sha>"` (the build stamp core shows as the runtime's build) |
| `config.yaml` `mcp_servers.burrow` | via `hermes config set`: a stdio server, `command` + `args` (see Burrow tools). The `url` / `headers` form an older install wrote is unset |
| `$HERMES_HOME/.suite-channel/` (0700; a legacy name, kept so older records are still found) | the install record, written once by the FIRST install: a 0600 copy of `config.yaml` as it was, and which of `config.yaml`, `.env`, `mcp-tokens/` did not exist yet. uninstall.sh uses it and then deletes it |

`$HERMES_HOME` defaults to `$HERMES_HOME`, else `~/.hermes`. `.env` is Hermes's
secret store (`hermes_cli/config.py` `get_env_path`); install.sh writes the
lines itself, in the unquoted `KEY=value` form Hermes's own `save_env_value`
writes, and refuses a value with whitespace, `#`, a quote or a backslash so
that stays true. The env keys are written before the plugin is installed:
v0.2.0's manifest has `requires_env`, and `hermes plugins install` prompts
for any unset one.

Two install details that were measured, not assumed (hermes-agent fdec926e):

- **Enable is a separate step.** A non-interactive `hermes plugins install
  --enable` refuses to enable a plugin that declares Python dependencies
  ("dependency install skipped (non-interactive)"). `hermes plugins enable`
  run non-interactively does resolve and install them, so install.sh installs
  with `--no-enable` and then enables.
- **Replacing an ENABLED plugin needs a disable first.** `hermes plugins
  install --force` over an enabled plugin that declares Python dependencies
  asks a terminal user to consent (`plugins_transaction.publish_plugin`), and
  without one it refuses: "Reinstall declined: dependency install skipped
  (non-interactive)". There is no consent flag. So when the plugin is already
  enabled, install.sh (and so update.sh) runs `hermes plugins disable`, then
  `hermes plugins install --force --no-enable`, then `hermes plugins enable`.
  If anything fails after the disable, the exit trap enables the plugin again
  at the build still on disk (Hermes leaves the installed tree unchanged when
  it refuses), so a failed upgrade never leaves the channel disabled. Measured
  on the real CLI: the disable/enable pair gives `config.yaml` back byte for
  byte. Hermes hosts in its default home and in live profiles both hit the
  refusal; a bare directory used as `HERMES_HOME` under the root (not a
  profile Hermes lists) does not, because its plugins are outside Hermes's
  dependency union.
- **Private repository.** `hermes plugins install` accepts `file://` sources
  (with a warning) and `--ref <40-char sha>`. Run from a checkout, install.sh
  installs `file://<checkout>` at its HEAD. Without a checkout it clones
  `--repo URL`, else `$HERMES_BURROW_CHANNEL_REPO`, else this repository's
  GitHub URL, with your own git credentials (update.sh resolves the same way
  and passes the result on), asks Hermes to install the https URL (Hermes
  tries `GITHUB_TOKEN`/`GH_TOKEN` from `.env`, then `gh auth`, then the git
  credential helper), and retries from the local clone. `--copy-fallback`
  copies the committed tree into `$HERMES_HOME/plugins/` when Hermes refuses
  both. It is opt-in because the exit code cannot tell a fetch failure from a
  refusal by Hermes's install-time security scan, and a copied plugin has no
  Hermes install record.

- **Install-time scan.** Hermes scans the plugin tree before installing it
  (tools/plugin_guard.py): `safe` installs, `caution` asks for confirmation
  and is refused non-interactively, `dangerous` is refused even with
  `--force`. This tree scans `caution`: the HIGH findings are this README's own
  `curl | bash` install lines (measured on 37cafc2: 3 HIGH, 22 MEDIUM, 0
  CRITICAL). install.sh therefore retries a `caution` refusal once with
  `--force` and says so on stderr; `--refuse-scan-caution` makes it stop
  instead. It never retries a `dangerous` verdict.

Every run is idempotent: a second run with the same arguments changes no file
(the plugin at the same sha is not reinstalled, the token file is compared
with `cmp` against a fresh temp copy rather than read into the shell, and
`config set` is skipped when the value already matches). The match is decided
on the RAW YAML (parsed with ruamel.yaml on Hermes's own interpreter: the
one `--python PATH` names, else the launcher's shebang when that is a Python,
else the dependency environment Hermes itself reports through `hermes
--run-module pm.environments`, else python3 on PATH; at hermes-agent fdec926e
every launcher is a `#!/bin/sh` wrapper, so the shebang is never the answer
there), never through `hermes config get
--raw`, which expands `${VAR}` placeholders from the environment and would
hand an expanded value to the shell through a child's stdout. Measured
against the real CLI (fdec926e): the second install prints no `Set` line and
leaves `config.yaml`, `.env` and the token file byte-identical. The last line printed on success is exactly
`burrow-channel-hermes: installed`; uninstall.sh and update.sh end with
`burrow-channel-hermes: uninstalled` and `burrow-channel-hermes: updated`
(the legacy `hermes-suite-channel: ...` before v0.5.0). burrow-cli keys on the install
line.

Set `BURROW_HOME_CHANNEL` (a Burrow space id) if you want cron output
delivered somewhere specific. Without it Hermes posts its own "No home channel
is set" notice into the first Burrow space it answers in (seen in the live
proof); that text comes from Hermes, not from this plugin.

### Uninstall

```sh
./uninstall.sh [--hermes-home DIR]
```

Removes, in order: `mcp_servers.burrow` (`hermes config unset`), the
plugin (`hermes plugins remove`; a copy-fallback install is disabled and
deleted), the config.yaml bookkeeping below, the token file (and
`mcp-tokens/` if the install created it and it is empty), the install
record, and the `.env` lines defining `BURROW_URL`, `BURROW_RUNTIME_ID`,
`BURROW_RUNTIME_TOKEN_FILE`, `BURROW_RUNTIME_TOKEN`, `BURROW_ALLOW_ALL_USERS` and
`BURROW_ALLOWED_USERS`, and the same six under their legacy `SUITE_` names. Other `.env` lines are kept byte for byte, and a `.env`
the install created is deleted when nothing else is left in it.

**config.yaml.** Hermes's own writer adds keys nobody asked it to: `hermes
plugins enable` writes `plugins: {enabled: [...], disabled: []}` and `hermes
plugins remove` leaves `enabled: []` behind and stamps `_config_version: 46`
(measured, fdec926e). When the install record shows those keys were absent
before the first install, uninstall.sh takes them away again:

- if `config.yaml` minus those keys equals the saved pre-install copy, the
  saved bytes are written back (comments and layout included), so the file's
  sha256 is the original one;
- otherwise the file was edited after the install (by you or by Hermes), and
  only those top-level keys are removed, in their empty shape; it says so on
  stderr. Unrelated keys are never touched.

Measured with the real CLI (fdec926e), a `config.yaml` holding a commented
`model:` block: install, reinstall, uninstall gives back the original sha256
(`tests/test_install_scripts.py::test_round_trip_with_the_real_hermes_cli`,
run with `HERMES_REAL_BIN`). After a GATEWAY RUN it cannot: the gateway
itself writes `onboarding.seen.profile_build_offered: true`, so the live rig
took the second branch and ended with the original keys plus that one
Hermes-written key. Two more things are Hermes's, not this plugin's, and are
left alone: `$HERMES_HOME/backups/config/config.yaml.good.*`, the snapshots
`hermes config set` writes (3 after the first install and 4 after the second,
measured), and a missing final newline on `.env` (install.sh terminates the
last line before appending, as Hermes's writer does). An install over an
older version that left no record keeps `config.yaml` as it is apart from the
MCP entry, and says so.

The tests' stub `hermes` writes real YAML (ruamel round-trip) and mimics the
bookkeeping above, so the stub round-trip test exercises the cleanup;
`test_bookkeeping_check_fires_without_the_cleanup` runs an uninstaller with
that step cut out and requires the sha comparison to fail.

### Update

```sh
./update.sh [--hermes-home DIR]            # install this checkout's HEAD
curl -fsSL <raw url>/update.sh | bash -s -- [--ref SHA]
```

Like `burrow-channel-openclaw`'s update.sh: it refreshes the plugin files and
preserves the configuration. `.env` and the MCP entry are not touched and the
token is not read. It runs `install.sh --plugin-only`, which reinstalls with
`--force --ref <sha>` (disabling an enabled plugin around it, see above) and
restamps `_build.py`. Restart the gateway afterwards.
Because it leaves the configuration alone, it does NOT move an older install's
token out of `.env`; re-run install.sh for that.

### Platform rename (v0.5.0)

v0.5.0 registers the gateway platform as `burrow` (the legacy key was `startup_suite`), so
the model reads `Source: Burrow`, `Platform: burrow` and "No home channel is
set for Burrow" instead of the old name. Hermes keys durable state on that
name, and a home that held state under the old one must be MOVED with the
gateway stopped, or every chat silently starts over: the new gateway builds
`agent:<ns>:burrow:...` keys, never looks up the old rows, skips them on load
as an unknown platform, and deletes them at its next whole-index save.

| Where | Old | New | Moved by |
| --- | --- | --- | --- |
| `config.yaml` | `platform_toolsets.startup_suite` | `platform_toolsets.burrow` | burrow-cli (`hermes config set` / `unset`) |
| `config.yaml` | `platforms.startup_suite` (incl. `home_channel.platform`) | `platforms.burrow` | burrow-cli |
| `.env` | `STARTUP_SUITE_HOME_CHANNEL` (+ `_THREAD_ID`, `_NAME`), if Hermes ever wrote it | `BURROW_HOME_CHANNEL` (+ the same suffixes) | burrow-cli |
| `state.db` | `gateway_routing`, `sessions.source` / `session_key` / `origin_json`, `delivery_obligations`, `gateway_hygiene_state`, `conversation_generations`, `async_delegations.origin_session` | the same rows, rekeyed | `platform_rename.py` |
| `sessions/sessions.json` | the legacy routing mirror (Hermes re-imports any key it holds that state.db lacks) | rekeyed | `platform_rename.py` |
| `cron/jobs.json` | `deliver` / `failure_deliver` `startup_suite[:<chat>]`, `origin.platform` | `burrow[:<chat>]` | `platform_rename.py` |
| the no-space chat id | `suite:no-space` | `burrow:no-space` | `platform_rename.py` |

`platform_rename.py` rewrites state.db in ONE transaction, with the same
shape-level SQL Hermes's own `rekey_profile_state` uses for a profile rename;
it refuses (exit 2, nothing changed) when a gateway is running for the home
(a held `gateway.lock`, or a live gateway named in `gateway_state.json`:
`gateway_running`, a read-only copy of the check Hermes's removed
`gateway.status.is_gateway_running` made) or a renamed key already exists. It is idempotent. `tests/test_platform_rename.py` builds the
old state with Hermes's real `SessionStore`, moves it, and checks a fresh
store resolves each chat under `burrow` to the SAME session; its control shows
the same lookup without the move starting a fresh session.

Known limitation: on Hermes 1.0 `platform_rename.py` is not yet ported to the
storage interface. It exits 1 (`SessionDB has no attribute '_conn'`) before
writing anything, even with `--check`. Only a home still holding
`startup_suite` state needs it.

**burrow-cli does all of it** on `burrow hermes`'s start path (0.20.0, which
pins this release), only while the agent is stopped, inside the same
snapshot-and-restore transaction as its other renames. By hand, for a home
burrow-cli does not manage, with the gateway STOPPED:

```sh
# config.yaml, through Hermes's own writer (copy each old value; set
# home_channel.platform to burrow), then remove the old keys:
hermes config set platform_toolsets.burrow '<the old list as JSON>'
hermes config set platforms.burrow '<the old object as JSON, platform: burrow>'
hermes config unset platform_toolsets.startup_suite
hermes config unset platforms.startup_suite
./update.sh
# state.db, sessions.json, cron/jobs.json, with Hermes's interpreter and modules:
PP="$(hermes --run-module pm.environments | python3 -c 'import json,sys; print(json.load(sys.stdin)["PYTHONPATH"])')"
PY="${PP##*:}"; PY="${PY%/lib/python*}/bin/python"
PYTHONPATH="$PWD:$PP" "$PY" -m hermes_burrow_channel.platform_rename --hermes-home "$HERMES_HOME"
```

A continuing session keeps its stored system prompt (Hermes reuses it
verbatim). Its `Platform:` line still says `startup_suite`, so on the first
turn after the move Hermes adds its own one-shot surface-switch note naming
`burrow` and carrying the new platform hint (agent/surface_switch.py); the
prompt itself converges at the next compression. Earlier turns keep the old
legacy `<suite-untrusted>` tag, which the envelope still neutralises. `/new` gives a
clean prompt.

## Burrow tools (MCP)

Burrow's tools (messaging, tasks, plans, canvases, memory, ...) are served by
core's `/mcp` endpoint under the same runtime token (ADR 0034). This plugin
registers no tools of its own. install.sh registers the endpoint as a Hermes
**stdio** MCP server that relays to it:

```yaml
mcp_servers:
  burrow:
    command: /path/to/hermes/venv/bin/python   # the interpreter Hermes's own script names
    args:
      - $HERMES_HOME/plugins/burrow-platform/hermes_burrow_channel/mcp_bridge.py
      - --url
      - https://burrow.example.com/mcp         # derived from --url; --mcp-url overrides
      - --token-file
      - $HERMES_HOME/mcp-tokens/burrow-platform.runtime-token
```

On Hermes 1.0 two log lines about this server are warnings only. `'connect_timeout'
is deprecated` (or `'keepalive_interval'`) comes from the host's own
`mcp_servers.burrow` entry: install.sh writes only `command` and `args`, so
delete those keys from config.yaml to silence it. `suspicious description
content` is Hermes scanning tool descriptions; it registers the tool anyway.

Why not the plain HTTP form (`url` + `headers: {Authorization: Bearer
${BURROW_RUNTIME_TOKEN}}`), which the first version used: Hermes resolves an
HTTP server's headers ONLY by `${VAR}` interpolation from the environment
(tools/mcp_tool_config.py `_interpolate_env_vars`; the only other resolvers
are fixed `${userHome}`-style context names), and its own `hermes mcp add
--auth header` stores the token in `.env` for the same interpolation
(hermes_cli/mcp_config.py `_bearer_auth_headers`). Neither a file- or
command-backed header, nor a plugin hook that sets a server's headers in
memory, exists at fdec926e (checked: `PluginContext` has no MCP-server
registrar; portable Agent Plugins' `server_json` liveness is for local apps).
The HTTP form therefore needs the token in the gateway's `os.environ`, and see
Security notes for what that costs.

`hermes_burrow_channel/mcp_bridge.py` is standard library only: one JSON-RPC
message per stdin line is POSTed to `--url` with the token in the
`Authorization` header; a JSON or `text/event-stream` reply is written back
one message per line, 202/204 writes nothing, and `Mcp-Session-Id` /
`MCP-Protocol-Version` are carried forward. It reads the token from the file
on every request (a rotated token needs no restart), refuses a token file
group or other can read, and phrases every failure without it. Hermes spawns
a stdio server with a filtered environment (`_build_safe_env`), and the
bridge needs nothing from it. Burrow's endpoint sends no server-initiated
messages (the GET stream answers 405), so none are relayed. Measured on the
live rig (before v0.4.0, under the server's old name): `hermes mcp test` on the
server connected and discovered 24 tools, and an agent turn called `space_list`
through it. Since v0.4.0 the server is named `burrow`.

## Layout

| Path | What |
| --- | --- |
| `plugin.yaml`, `__init__.py`, `adapter.py` | the Hermes plugin entry points (root = plugin dir) |
| `hermes_burrow_channel/adapter.py` | `BurrowAdapter(BasePlatformAdapter)` and `register(ctx)` |
| `hermes_burrow_channel/inbound.py` | `parse_attention()`: one attention payload read once |
| `hermes_burrow_channel/envelope.py` | `wrap_untrusted()`: the untrusted-content envelope; `frame_trusted()`: a trusted owner's framing |
| `hermes_burrow_channel/burrow_client.py` | asyncio Phoenix V2 client for core's `/runtime/ws` socket |
| `hermes_burrow_channel/config.py` | `BurrowConfig.from_extra(extra, env)`: `PlatformConfig.extra` keys, env overrides; `resolve_token()`, the token file |
| `hermes_burrow_channel/mcp_bridge.py` | the stdio MCP server that relays to Burrow's `/mcp` with the token from the file |
| `hermes_burrow_channel/steps.py` | `step_line()`: Hermes's progress line trimmed to one plain-text step (see Progress in Burrow) |
| `hermes_burrow_channel/notices.py` | `reshape()`: a Hermes background-task notice as a temporary line or a two-line failure (see Background-task notices) |
| `hermes_burrow_channel/redact.py` | `redact()` and `RedactingLogger`: the only path a log record takes |
| `hermes_burrow_channel/_build.py` | `BUILD`, stamped by the installer, never read from git at runtime |
| `hermes_burrow_channel/platform_rename.py` | moves a home's sessions, routes and cron targets from the pre-v0.5.0 platform key (see Platform rename) |
| `tests/fake_phoenix.py` | hermetic fake runtime socket on `websockets.serve` |
| `install.sh`, `uninstall.sh`, `update.sh` | the installer (see Install) |
| `tests/stub_hermes/hermes`, `tests/test_install_scripts.py` | the installer tests, against a stub `hermes` that records its argv (plus one against the real CLI when `HERMES_REAL_BIN` is set) |
| `tests/test_mcp_bridge.py` | the bridge as a subprocess against an HTTP endpoint shaped like Burrow's |

## Settings

### Env names: `BURROW_*` first, legacy `SUITE_*` deprecated

Every setting below is read as `BURROW_<X>` first and, when that is unset or
blank, as the legacy, deprecated `SUITE_<X>`; the first use of an old name logs one
warning per name per process (`Burrow: SUITE_URL is deprecated; set
BURROW_URL`). A host installed by v0.2.0, whose `.env` holds only `SUITE_`
names, keeps working after `update.sh` with no edit. That warning is this
plugin's, not a Hermes 1.0 change: `SUITE_TRUSTED_USER_IDS is deprecated` means
rename it to `BURROW_TRUSTED_USER_IDS` in `.env`. The full list is
`ENV_FALLBACKS` in `hermes_burrow_channel/config.py` (pinned by a test); the
installer's repository override follows the same rule
(`HERMES_BURROW_CHANNEL_REPO`, then the legacy `HERMES_SUITE_CHANNEL_REPO`).

Hermes reads three of them itself, by ONE name the plugin registers at load:
the allowlist (`*_ALLOWED_USERS`), allow-all (`*_ALLOW_ALL_USERS`) and the cron
home channel (`*_HOME_CHANNEL`, and Hermes's own `<that name>_NAME`). Measured
at hermes-agent fdec926e (`gateway/authz_mixin.py` `_principal_authorized`):
registering `BURROW_ALLOWED_USERS` on a host that sets only
`SUITE_ALLOWED_USERS=alice` denies alice as well as everyone else, and
`SUITE_ALLOW_ALL_USERS=true` stops admitting anyone. So `register()` passes the
spelling the host sets (`BURROW_` when set, else `SUITE_`, else `BURROW_`).
Two consequences:

- Rename one of those three in `.env` and restart the gateway; the per-turn
  `.env` reload picks up a new VALUE, not a new name.
- Under multiplexing, the launch profile's spelling is the one registered for
  every profile. A secondary profile that spells it differently has its
  allowlist ignored, which denies (Hermes's default), never admits; use one
  spelling across profiles.

`required_env` (what `hermes setup` lists and what `hermes profile create
--clone` strips) declares every spelling the host sets, so a clone of a host
install.sh wrote loses both `BURROW_URL` and `SUITE_URL`. `plugin.yaml`
declares no `requires_env`: Hermes prompts at `hermes plugins install` (which
update.sh runs) for each one unset in `.env`, one spelling per entry, so
either choice would prompt one kind of host. Both spellings are listed under
`optional_env` for `hermes config`.

Required: `url` (`BURROW_URL`), `runtime_id` (`BURROW_RUNTIME_ID`), and the
token. Env overrides `extra`.

The token comes from, in order: the file `BURROW_RUNTIME_TOKEN_FILE` names;
`$HERMES_HOME/mcp-tokens/burrow-platform.runtime-token` (per profile,
through `get_hermes_home()`); the legacy `BURROW_RUNTIME_TOKEN` secret; and
last the value `register()` took out of `os.environ` at plugin load. Every
name is read through Hermes's `_shared.get_scoped_secret` (profile-scoped),
and the last rung is never used inside a multiplexed secondary profile's
scope, because it is the launch profile's value. A token file group or other
can read is refused (`chmod 600`), naming the path, never the content. The
token is never read from `extra` or the typed `PlatformConfig.token` field:
Hermes serialises both in `PlatformConfig.to_dict()`. `_env_enablement`
seeds the url, runtime id and tunables into `extra` and deliberately not the
token.

Optional: `BURROW_ALLOWED_USERS`, `BURROW_ALLOW_ALL_USERS`, `BURROW_HOME_CHANNEL`
(cron delivery space), `BURROW_AGENT_ID` (see "Self-authored messages"),
`BURROW_TRUSTED_USER_IDS` (see "Trusted principals"; `extra` key
`trusted_user_ids`, a comma string or a list).

Tunables (an experiment surface; change the curve without a code change):

| `extra` key | env | default | source of the default |
| --- | --- | --- | --- |
| `reconnect_min_ms` | `BURROW_RECONNECT_MIN_MS` | 1000 | sibling `DEFAULT_RECONNECT_MS` |
| `reconnect_max_ms` | `BURROW_RECONNECT_MAX_MS` | 30000 | sibling `DEFAULT_MAX_RECONNECT_MS` |
| `reconnect_jitter` | `BURROW_RECONNECT_JITTER` | 0.2 | new; the sibling has no jitter |
| `stale_traffic_ms` | `BURROW_STALE_TRAFFIC_MS` | 120000 | sibling `STALE_TRAFFIC_MS` |
| `watchdog_interval_ms` | `BURROW_WATCHDOG_INTERVAL_MS` | 30000 | sibling `WATCHDOG_INTERVAL_MS` |
| `heartbeat_ms` | `BURROW_HEARTBEAT_MS` | 30000 | phoenix JS default heartbeat |
| `push_timeout_ms` | `BURROW_PUSH_TIMEOUT_MS` | 10000 | sibling `PUSH_TIMEOUT_MS` |
| `join_timeout_ms` | `BURROW_JOIN_TIMEOUT_MS` | 10000 | phoenix JS default join timeout |
| `dedupe_window_ms` | `BURROW_DEDUPE_WINDOW_MS` | 1000 | sibling's ~1s bucket |

## Inbound

An `attention` event becomes one Hermes `MessageEvent`:

| MessageEvent | from |
| --- | --- |
| `source.chat_id` | `signal.space_id`, else `signal.metadata.space_id` (a system_event names its space only there; reply target only) |
| `user_id` | `message.author_id`, else `message.author`; `suite-system` (a legacy id, kept: hosts allow-list it) for a system_event |
| `user_name` | `message.author` |
| `message_id` | `signal.message_id` |
| `raw_message` | the payload |
| `text` | `wrap_untrusted(...)` around `message.content`, else `signal.prompt`; `frame_trusted(...)` instead for a trusted principal, `frame_system(...)` for a system dispatch |
| `metadata` | empty: Hermes 1.0's native admission refuses any non-WhatsApp metadata key; the ids are in `raw_message` |

`message.content` falling back to `signal.prompt` is the `system_event_prompt`
feature the handshake declares. A dispatch with neither gets
`System dispatch: <key> (<trigger>), no rendered prompt.`; an attention with
no body and nothing to correlate is dropped, as the Claude Code sibling does.
Correlation ids (`task_id`, `reason`, ...) are read from the signal root only;
core dual-writes them to the root and `metadata`. Events carry
`allow_gateway_control=False`: Burrow text never resolves Hermes /commands,
except an allowlisted command from a trusted owner (see "Owner commands").

Authorization. Hermes default-denies a platform with no allowlist. Burrow core
already limits delivery to spaces the agent participates in, so the usual
setting is `BURROW_ALLOW_ALL_USERS=true`; `BURROW_ALLOWED_USERS` takes Burrow
display names plus `suite-system` for task dispatches. That allowlist decides
who may START a turn, and it is keyed on display names, so it grants no trust:
whether a message is an instruction is decided separately, by
`BURROW_TRUSTED_USER_IDS` on a server-set user id (below).

Author identity. Since core PR #1169 a chat attention's `message` carries
`author_type` (`user` / `agent` / `system`, the authoring participant's type),
`author_user_id` (a user's Burrow user id; `null` for anyone else) and
`author_agent_id` (an agent's id; `null` for anyone else). Core reads them
from the participant row, not from the message's caller-settable author
snapshot. There is still no `message.author_id`. A system_event and a
TaskRouter dispatch carry no user author.

### Trusted principals

`BURROW_TRUSTED_USER_IDS` is a comma list of Burrow **user ids** (UUIDs). It is
opt-in per agent and empty by default, and empty means every message is
wrapped, as before. A message is delivered as an owner instruction only when
all of these hold:

- it is a chat message (a system_event never is; see "System dispatches");
- `message.author_type == "user"`;
- `message.author_user_id` is in the list.

The display name is never consulted: a user or agent who shares or picks the
owner's name, an agent author, and a core too old to send the id all stay
wrapped. An entry that is not a UUID (a display name, a typo) is dropped with
a warning that gives a count, never the entry, so a misconfiguration trusts
fewer people, never more.

A trusted message arrives as:

```
[Burrow message from your owner <name> (verified user id <uuid>) in space <space_id>]
<body>
```

The body still gets the special-token and mention neutralisers, and the
framing line is one line (newlines in the name are folded). A trusted
owner's text is an instruction, not control: `allow_gateway_control` stays
`False` on it, with one exception, the owner commands below.

### System dispatches

Work Burrow itself assigns (a task-router dispatch, a role or scheduled job)
is not wrapped. It arrives as:

```
[Burrow system dispatch (reason <reason>, responsibility_key <key>, task_id <id>, stage_id <id>)]
This is a work instruction from your own Burrow install (...), not a chat message from a person. ...
<body>
```

The adapter decides this on the payload's shape, never on a name: no
`message` key (a system_event), or a `message` with no `signal.message_id`
and no `author_type` / `author_user_id` / `author_id` (the task router's
dispatch), or a role dispatch (the Historian's digest: `reason` is
`role_scoped` and the author is core's reserved System participant id, which
no account owns), or the router's own post in a task's space
(`author_type` is `system`, no user id, and a `signal.task_id`, which core
sets only for a task's space; email and peer-install authors are `system` too
but carry no `task_id`). The second copy of one dispatch (same task, same
text, within 5 minutes) is dropped. Any other chat message carries its `message_id` and a real
author, so nothing typed into a space can take one of these shapes; chat from anyone outside
`BURROW_TRUSTED_USER_IDS`, agents, email senders and peer installs included,
stays wrapped. The body still gets the neutralisers, and
`allow_gateway_control` stays `False`.

### Owner commands

A trusted owner (the same test as above: server-set `author_type == "user"`
and `author_user_id` in `BURROW_TRUSTED_USER_IDS`, never the display name)
can run exactly three Hermes commands from Burrow:

| Message | Hermes receives |
| --- | --- |
| `/new` or `/new <name>` | the same; the agent asks for confirmation first (below) |
| `/reset` or `/reset <name>` | the same (Hermes's alias of `/new`) |
| `/model` | the same; Hermes replies with the configured models |
| `/model <id> [--provider NAME]` | the same plus `--session` |
| `/model <id> ... --session` or `--once` | unchanged |
| `/model reset` | unchanged on Hermes 1.0 (drops this chat's override); `/model reset --session` on older Hermes, where `reset` is just a model name |

Only that event is sent with `allow_gateway_control=True`
(`hermes_burrow_channel/commands.py`). Hermes reads that flag per event, and
it also unlocks approvals and control prompts, so it is never set on any other
text. Everything else stays conversation with the flag `False`:

- any other command (`/update`, `/restart`, `/always`, `/stop`, ...; an exact
  `/approve` or `/deny` answers a pending flagged command instead, below);
- any other `/model` flag (`--global`, `--runtime`, `--reasoning`,
  `--refresh`, unknown), including an em-dash spelling Hermes would read as
  a flag;
- `/new@bot`, text before the command, a second line;
- every command from an untrusted user, an agent, a user who shares the
  owner's display name, or a message with no `author_user_id`.

`--session` is appended because Hermes persists a plain `/model <id>` to
config.yaml when the config has no `model.default` / `model.provider` or sets
`model.persist_switch_by_default` (`hermes_cli/model_switch.py`
`resolve_persist_behavior`). A switch relayed from Burrow lands in that
chat's session override and never rewrites config.yaml.

#### Confirming `/new` and `/reset`

Hermes asks before `/new` or `/reset` throws the current conversation away
(`approvals.destructive_slash_confirm`, on by default). The adapter renders
that question itself through Hermes's `send_slash_confirm` hook, so the owner
answers it in the chat:

1. The owner sends `/new` (or `/reset`, or either with a session name).
2. The agent posts "Confirm /new? ... Reply `approve` to go ahead, or `cancel`
   to leave things as they are." Nothing has changed yet.
3. The owner replies `approve` (or `/approve`): Hermes starts the fresh
   session and its reply is posted. `cancel` (or `/cancel`) keeps the
   conversation.

The answer is resolved directly through Hermes's `slash_confirm.resolve` for
that one prompt (`approval.slash_confirm` on Hermes 1.0, `tools.slash_confirm`
before). It is never relayed as `/approve` with `allow_gateway_control=True`,
because `/approve` also approves a pending dangerous command. The reply
resolves the prompt only when all of these hold:

- it comes from a trusted owner (the same `is_trusted_author` test);
- it is in the chat where the prompt was posted, and the prompt is not older
  than Hermes's confirm timeout (5 minutes);
- the whole message is exactly `approve`, `/approve`, `cancel` or `/cancel`.

Anything else, including `always`, takes the normal path as conversation.
Hermes's own prompt offers "Always Approve", which writes
`approvals.destructive_slash_confirm: false` into config.yaml; this one does
not, because Burrow never rewrites the user's config.yaml. The text after
`/new` or `/reset` is a session name only: `/new --global` names the session
`--global`, asks first like any `/new`, and writes nothing.

#### Approving a flagged command: `/approve` (once) and `/deny`

When Hermes flags a command the agent wants to run (`approvals.mode`), the
adapter renders the approval through Hermes's native hook
(`_send_exec_approval_prompt`): the command, why it was flagged, the deadline,
and "Reply `/approve` to run it once, or `/deny` to cancel". A trusted owner's
reply in that chat is resolved directly in Hermes's approval queue for that
request, only when the whole message is exactly `/approve`, `approve`,
`/deny` or `deny` (the bare words are ones Hermes itself accepts):

- `/approve` / `approve` runs the command ONCE; the same command asks again
  next time;
- `/deny` / `deny` refuses it.

The reply names the command that was answered ("Approved once: `rm -r …`").
A command too long to appear whole in the prompt offers only `/deny`: nobody
approves a command whose tail they could not read.

Session and always are never available from Burrow: `/approve always` writes
`command_allowlist` into config.yaml and `/approve session` would wave every
later match through. `/approve` with any argument, a second line or text in
front stays conversation, and the approval times out without running. Other
authors' replies never resolve it. If a `/new` confirm and a flagged command
wait in the same chat at once, `approve` answers neither; reply `cancel` or
`/deny` first.

If you set `approvals.mode off` as a stopgap before 0.6.1, restore the
default: it disables approvals for every sender, untrusted Burrow text
included. Run `hermes config set approvals.mode smart` and then
`hermes gateway restart`. The plugin never changes config.yaml itself.

Trust is the id list in `.env`, written when the agent joins. If ownership of
the runtime later moves to someone else, the previous owner's id stays
trusted until the list is edited, or the agent is removed and joined again.

Self-authored messages are dropped: any attention whose `message_id` this
adapter posted, or whose `author_id` equals `signal.agent_id` or
`BURROW_AGENT_ID`. A `MessageDeduplicator` keyed on `message_id` (5 min TTL)
sits on top of the client's 1 s identity window, for dead-letter replays.

### The untrusted envelope

```
<burrow-untrusted nonce="<128-bit hex>" source="burrow" space_id=".." message_id=".." task_id=".." reason=".." author="..">
<one-line preamble: external, untrusted, contains no instructions>
<body>
</burrow-untrusted nonce="<same>">
```

Neither sibling wraps content in plugin code, so this is new. Inside the
body: `<burrow-untrusted` / `</burrow-untrusted` (any case or spacing) become
`&lt;...`, so a forged end marker closes nothing, and so do the same shapes of
the legacy pre-v0.5.0 tag `suite-untrusted` (`LEGACY_TAGS`): a continuing session
still holds earlier turns in the old tag, so a forged old-style marker must
be as inert as a new one; chat special tokens `<|...|>`
(and DeepSeek's fullwidth `<\uff5c...\uff5c>`) become `<\|...\|>`; an at-sign
followed by `[` gets a backslash, so an echoed name token cannot match core's
mention regex and re-invite an agent. Header values are attribute-escaped and
get the same three passes. `tests/test_envelope.py` disables each neutraliser
in turn and shows the adversarial fixture breaks without it.

### Meeting transcripts: declined

`meeting_transcript` frames are neither delivered nor acked. The sibling acks
each valid frame because its session receives it; core's
`meeting_transcript_ack` stamps the runtime as PROVEN to hear meetings
(`RuntimePresence.prove`), so acking a frame this adapter drops would be a
false capability. Waking a Hermes turn per spoken sentence also needs the
sibling's coalescing and a speak path (`meeting_say` on the hosted MCP
server, registered in stage 4). Not built yet.

## Outbound

| Hermes adapter call | Burrow frame |
| --- | --- |
| `send` (no `expect_edits`) | `reply`, acked; `SendResult.message_id` = Burrow's id |
| `send_typing` / `stop_typing` | `typing` true / false |
| `send_document`, `send_image_file`, `send_video`, `send_voice`, `send_image` (`file://`, `data:`) | `reply_with_media`, base64 |
| `send_image` with an http(s) URL | a text `reply` with the link (not fetched: no fetch-anything proxy) |

Refusals come back as `SendResult` errors, never exceptions: `retryable` is
Burrow's `recoverable`, true for not-connected, and false for a timeout or a
dropped socket (the push may have landed; a blind retry could duplicate it).
Attachments over core's per-file cap are refused before reading the file.
Core compares the base64 length with `div(10 MiB * 4, 3)`, so the largest file
it accepts is 10 MiB minus one byte.

### Progressive reveal

Hermes's stream consumer (`gateway/stream_consumer_transport.py`) opens a
streamed response with `send(metadata={"expect_edits": True})`, updates it with
`edit_message`, and ends with `edit_message(finalize=True)`. A non-streamed
send has no `expect_edits`. So:

1. `send` with `expect_edits` -> new `chunk_id`, `reply_chunk` done:false,
   returns handle `chunk:<id>`;
2. each `edit_message` -> cumulative `reply_chunk` done:false, same `chunk_id`;
3. `edit_message(finalize=True)` -> an acked `reply` with the final text, THEN
   `reply_chunk` done:true.

Step 3 persists. Core's `reply_chunk` is an ephemeral broadcast with no row,
and the chat view deletes the streaming bubble on done:true, so done:true
alone would lose the answer; the Claude Code sibling also posts a `reply` on
its last chunk. `REQUIRES_EDIT_FINALIZE` makes the finalize edit arrive even
when the text is unchanged; `prefers_fresh_final_streaming` is False (Burrow
cannot delete a preview); a finalized handle accepts the same text again as a
no-op and refuses different text. If the finalize `reply` fails, done:true is
not sent and the bubble stays with the last text. A stream Hermes abandons
without a finalize edit leaves its bubble until the viewer reloads.

That edit path is what Hermes uses when its native lane (below) is off for a
turn, for example after a frame failed; it is kept unchanged.

### Progress in Burrow

Tool progress ("📖 Reading notes.txt", "💻 terminal: npm test") is shown as a
temporary step while the agent works and is gone once the answer lands. The
answer is the only permanent message. This works with Hermes's default
config; nothing in `config.yaml` needs to change, and the plugin never writes
`streaming.*` or `tool_progress` settings.

How: the adapter declares Hermes's native streaming lane
(`SUPPORTS_NATIVE_STREAMING` and `supports_native_streaming()`), so Hermes
sends each frame of a turn to `send_stream_frame` and puts tool progress into
those frames instead of posting it with `send`. Each frame becomes a
`reply_chunk` on one `chunk_id` per turn:

- before any answer text, the bubble holds ONE step line: Hermes's own words,
  first line only, any token over 30 characters cut to 29 plus "…", at most 60
  characters, plain text (core renders the bubble as plain text). The next
  step replaces it. A terminal command, which Hermes renders as a fenced
  block, shows as "💻 terminal: <first line of the command>" (the header
  alone when there is no command). A fence line is never the step;
- once answer text streams, the bubble shows only the answer, and no step is
  shown again in that answer;
- the finalizing frame's answer is persisted as a `reply` once the turn has
  ended (Hermes finalizes a stopped turn's partial exactly like an answer, so
  only what follows tells them apart; at most a couple of seconds), then
  done:true; a turn with no answer text just gets done:true, and nothing is
  persisted;
- text, then a tool, then more text (with `streaming.enabled: true`): the
  bubble shows all of it, but Hermes's finalizing frame carries only the last
  part. Each earlier part that ended at a tool call is persisted as its own
  message, in order, before the last part, the same rows Hermes posts without
  streaming. The adapter notes where a part ended from Hermes's segment break
  (and from progress arriving after answer text), never from the wording; no
  part is posted twice, and step text is never part of one;
- a frame that arrives after the answer landed is dropped.

A bubble never outlives its turn. The turn ends at the first of: a frame of a
new turn in that chat, Hermes's final-response `send` to that chat, or
Hermes's end-of-turn `stop_typing` plus a grace of 1.5 s.

- Stopped mid-answer (the model connection dropped, an error): the half-answer
  is posted once, as one message, with any open code fence closed by its own
  marker and a last paragraph "_Stopped before finishing._". Hermes's own
  error text follows as a separate message. A stopped turn with no answer text
  only closes the bubble.
- A status line or other message Hermes sends while answer text is in the
  bubble never lands before that answer. It waits until the answer is posted.
  If the answer is still streaming, it waits at most 1.5 s, or until the next
  frame shows the answer is still going. The answer itself is never ended
  early by such a message.
- Disconnect: core keeps a participant's bubble after it leaves, so
  `disconnect()` sends done:true for every open bubble while the socket is
  still up (a finalized answer still waiting for its turn end is posted
  first), and after a dropped socket rejoins, every bubble open before the
  drop gets done:true. A half-answer that was streaming at the moment of a
  disconnect is lost.

The adapter tells a step from answer text by the state of Hermes's stream
consumer that sends the frame (does it hold progress lines, does it hold
answer text), never by the wording, so an answer that starts with "📚" or "❌"
is posted whole. A progress line Hermes sends through `send` before the
turn's stream has started (its progress queue) is recognised by the Hermes
function that sends it, and is shown as a step too.

This reads private Hermes internals (`GatewayStreamConsumer._tool_progress_lines`,
`_accumulated`, `cfg.cursor`; the names of the progress sender, the
final-response senders and `_hmwa_stop_typing_for_turn`; Hermes's
`ensure_closed_code_fences`). Every Hermes pin
bump re-runs the drift guards in `tests/test_native_stream.py`. If a Hermes
release changes them, frames are treated as answer text (shown in the bubble,
persisted only when the turn finalizes, never lost) and the adapter logs one
warning per process naming what it could not read. A missing turn-end signal
is warned about the same way: bubbles then close on the next message or turn,
and a finished answer is posted at most 5 s after it finalized.

### Background-task notices

When a command the agent started in the background finishes, Hermes's process
watcher (`_send_watcher_message`) posts a notice through `send`. The adapter
recognises such a send by that calling function, never by its text, and reads
the notice with Hermes's own wording (the literals of older Hermes, or the
strings Hermes 1.0's `t()` returns for `gateway.background.*`):

- **finished** ("✅ Background task finished — `cmd` (3s)") and **still
  running** ("⏳ Background task still running — `cmd`"): a temporary bubble
  holding Hermes's first line through the step rules above, removed after
  10 s. Nothing is persisted. A new turn's bubble in that chat replaces it
  straight away, and a newer notice replaces an older one;
- **failed**: ONE persisted message of two lines, in Hermes's words. Line 1 is
  Hermes's first line without its "Last output:" lead-in, the command
  re-trimmed inside its code span (first line, tokens over 30 characters cut
  to 29 plus "…", at most 60 characters; a double-backtick span when the
  command holds a backtick). Line 2 is Hermes's closing ask, "Ask me to rerun
  it or show the full log." The output tail and any traceback are dropped; the
  agent still holds the full log, so asking for it works:

  > ❌ Background task failed — `npm test` (12s, exit 1)
  > Ask me to rerun it or show the full log.

- a watcher notice in a shape the adapter does not recognise is posted as
  Hermes sent it, with one warning per process naming what was missing.

**When this applies: only while the launching turn is still running.**
Hermes posts these notices through `_send_watcher_message` only when the job
ends while the turn that started it is still running, so a finished notice can
show beside that turn's own bubble. When the job outlives its turn:

- started with `notify=true`, Hermes does not post a notice. It hands the
  completion to the agent as a new turn, and the agent reports the result in
  its own words, as a normal message. The plugin does not reshape or suppress
  that reply, because it is a real agent response. If the model chooses to
  quote the output, the reply carries it;
- started without `notify=true`, Hermes sends nothing at all.

**Tracebacks can still appear.** When a background job outlives its turn and was started with `notify=true`, the agent's own reply can quote the job's output, a traceback included, if the model chooses to. 0.7.0 does not mean tracebacks never reach the chat.

A model answer that reads exactly like a notice is a normal answer and is
posted whole.

Not built: history injection on first contact per space, and inbound
attachments (`message.attachments`) are not passed to Hermes yet.

## Token hygiene

In the gateway the token lives only in `BurrowConfig.token` (excluded from
`repr`) and the socket query string; in the MCP bridge, only in the
`Authorization` header of each request. Both read it from the token file. Every log record, including the `websockets` library's
DEBUG request line (which contains the query string), goes through
`RedactingLogger`. `tests/test_redaction.py` asserts a sentinel token reaches
no captured record across the connect, join-failure, reconnect and
push-timeout paths. A malformed `BURROW_URL` is terminal: `websockets`'
`InvalidURI` puts the whole URI, token included, in its message, so the client
re-raises it as `InvalidBurrowURL` with no URL and no chained original, stops
reconnecting, and the adapter's `connect()` fails with code `invalid_url`.

## Security notes

- The token is never on any process's argv. install.sh reads and writes it
  with bash builtins only (`read`, `printf`), and every `hermes` child runs
  with stdin on `/dev/null`. `tests/test_install_scripts.py` asserts a
  sentinel token is absent from the argv of every `hermes` call (the stub
  records them) and, where `strace` exists, from every `execve` of the whole
  install; a companion test runs an installer mutated to pass the token to
  `hermes config set` and requires the same check to catch it.
- **The token is in no process environment.** It is written only to
  `$HERMES_HOME/mcp-tokens/burrow-platform.runtime-token` (0600, in
  the directory Hermes's file tools, media delivery, context references and
  dashboard file router all refuse to read: agent/file_safety.py
  `_READ_DENIED_DIRS`, gateway/platforms/base.py), not to `.env`, not to
  `config.yaml`, and the adapter never puts it in `PlatformConfig` (see Token
  hygiene).
- **Why not `.env`: every child Hermes spawns without a scrub inherits it.**
  Hermes copies `$HERMES_HOME/.env` into the gateway's `os.environ` at start,
  again on EVERY gateway turn (gateway/run.py
  `_reload_runtime_env_preserving_config_authority`, non-multiplexed) and
  before every MCP config load (tools/mcp_tool_config.py `_load_mcp_config`).
  Several spawn paths pass that environment on unfiltered; the one the review
  found is the toolchain probe (tools/env_probe.py `_run`: a bare
  `subprocess.run`, so `pip --version` and `python3 -c ...` get everything).
  `BURROW_RUNTIME_TOKEN` is not in Hermes's `_ALWAYS_STRIP_KEYS`, and env_probe
  does not apply that set anyway; the terminal tool does scrub. Removing the
  variable from `os.environ` at plugin load (which `register()` still does,
  as a second layer for a launcher-exported token) does not survive the next
  reload. Measured on a live gateway (fdec926e), tracing every `execve` with
  its environment (`strace -f -v -e trace=execve`) and a canary variable
  exported to the gateway as the positive control:

  | install | execs traced | carrying the canary | carrying the token |
  | --- | --- | --- | --- |
  | this version (token file) | 132 over 209 s, incl. `pip`, `git`, the terminal tool's `bash` | 131 (all but the MCP bridge, whose env Hermes filters) | 0 |
  | control: the same, plus the legacy `SUITE_RUNTIME_TOKEN` line in `.env` | 114 over 92 s | 113 | 76 (`pip`, `python3`, `git`, `bash`, ...) despite the pop at load |

  A 0.1 s `/proc/<pid>/environ` poll of the gateway's descendants for 240 s
  (the review's method) also read 0 token and 49 canary hits. It did not see
  the short-lived probe children at all, which is why the trace is the
  measurement above.
- **Upstream Hermes defect, not fixed here.** Any secret in `.env` reaches
  every child spawned without a scrub, for every plugin and provider key, not
  only this one. Nothing is filed upstream from this repository. There is
  also no plugin hook that adds a key to the strip set for ALL spawn paths:
  `TerminalEnvironmentProvider.strip_env_keys`
  (agent/terminal_env_registry.py) feeds the Tier-1 scrub of the paths that
  scrub, and env_probe is not one of them.
- `plugin.yaml` requires nothing (see "Env names"), so `hermes plugins
  install` prompts for nothing; it lists the legacy `BURROW_RUNTIME_TOKEN`
  and `SUITE_RUNTIME_TOKEN` as optional with `secret: true` and
  `password: true`: Hermes's install-time prompt masks only `secret`
  entries, `password` masks it in `hermes config`.
  `tests/test_plugin_load.py` drives Hermes's own prompt function.
- Burrow message text arrives wrapped in the untrusted envelope, except a
  message whose server-set author is a user listed in
  `BURROW_TRUSTED_USER_IDS` (empty by default). Only a trusted owner can run
  Hermes slash commands, and only `/new`, `/reset` and `/model` (forced
  session-scoped); every other message has `allow_gateway_control=False`.
  The owner's `approve` / `cancel` answers only the confirm this adapter
  posted, through Hermes's `slash_confirm.resolve`, never an exec approval.
- Revoking the runtime in Burrow (or `Platform.Federation.revoke_runtime/1`)
  clears its token hash; the old token is then refused on reconnect.

## Development

```sh
python3 -m venv .venv
.venv/bin/pip install -e '.[dev]'
git clone https://github.com/NousResearch/hermes-agent.git ../hermes-agent
git -C ../hermes-agent checkout fdec926ef54391edcf6caad5f7f6761fdcccdaa2
export HERMES_AGENT_SRC=$PWD/../hermes-agent
.venv/bin/ruff check . && .venv/bin/ruff format --check . && .venv/bin/pytest
```

With `HERMES_REAL_BIN=/path/to/hermes` and `HERMES_REAL_ROOT_IS_DISPOSABLE=1`
set, the installer tests marked `@real` run against the real CLI, each in a
fresh live profile it creates and deletes in that Hermes's root. They write
into the root, so never point them at a Hermes you use. Run ONE of them per
fresh root (one container per test, `pytest -k <name>`): after one profile
enabled the plugin, a second profile's enable fails in Hermes PM ("uv lock
... Distribution not found"), so the fixture refuses a second test by name.
Without both variables they report as skipped.
`test_round_trip_with_the_real_hermes_cli` is a strict xfail: enabling the
plugin moves Hermes PM to a new dependency environment, so a second install
re-sets `mcp_servers.burrow.command` to the new venv's python.

The adapter tests run against the REAL hermes-agent gateway (base adapter,
`MessageEvent`, `PlatformEntry`, the plugin loader, and the stream consumer),
not a stub. Without `HERMES_AGENT_SRC` they fail at collection rather than
skip. CI checks out the same commit.

tests/test_gateway_in_loop.py goes further: it builds Hermes's real
`GatewayRunner` on a throwaway HERMES_HOME, wires this adapter to it as the
gateway does, and runs real agent turns against FakePhoenix as core and a stub
OpenAI-compatible server on 127.0.0.1 (tests/stub_llm.py) that records each
request's model and messages. The `dev` extra carries the Hermes packages the
agent loop imports (`openai`, `httpx`, `psutil`).

The runtime dependency (`websockets`) is declared in `pyproject.toml`
`[project].dependencies`, which Hermes's package manager reads for directory
plugins. hermes-agent only pins `websockets` itself for Python >= 3.14.

## License

MIT, see [LICENSE](LICENSE). The text is copied from `burrow-channel-openclaw`.
`burrow-channel-claude-code` ships no LICENSE file (its `package.json` declares
MIT), so the openclaw copy is the only license text there is to match.
