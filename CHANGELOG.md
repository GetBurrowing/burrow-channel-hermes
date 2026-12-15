# Changelog

## v0.6.0

- **A trusted owner can run `/new`, `/reset` and `/model` from Burrow.** Until now every Burrow event carried `allow_gateway_control=False`, so an owner had to use the Hermes CLI to start a fresh session or switch the model. The adapter now reduces a trusted owner's message to an exact allowlisted command (new `hermes_burrow_channel/commands.py`, `gateway_command`) and sends only that event with `allow_gateway_control=True`. Trust is still decided only by `is_trusted_author` (server-set `author_type == "user"` and `author_user_id` in `BURROW_TRUSTED_USER_IDS`); untrusted users, agents, same-named users and messages with no user id never get a command. Every other message, the owner's included, is unchanged.
- **A relayed `/model` never rewrites config.yaml.** Hermes persists a plain `/model <id>` when the config has no default model or sets `model.persist_switch_by_default` (hermes-agent fdec926e and 0d1146454c, `hermes_cli/model_switch.py` `resolve_persist_behavior`). The adapter appends `--session` to any `/model` that names a model or provider, unless it already says `--session` or `--once`, and refuses `--global`, `--runtime`, `--reasoning`, `--refresh` and any unknown flag. `/model reset` is relayed bare on Hermes 1.0, where it is the reset verb and refuses flags, and with `--session` on older Hermes, where it is a model name.
- Not in the allowlist: `/approve`, `/always`, `/update`, `/restart`, `/stop` and everything else. Hermes asks to confirm `/new`; answering that from Burrow is a later change.
- New tests/test_gateway_commands.py, on both CI legs. It uses the real `MessageEvent` and Hermes's own `parse_model_switch_args`, which must read every relayed switch as session-scoped and never global. The `dev` extra gains `requests`, which `hermes_cli.model_switch` imports.
- README: "Owner commands" replaces the line that said a trusted owner can never run /commands, with a note that trust written at join outlives an ownership change until the list is edited or the agent is re-joined.

## v0.5.2

- **Fix: Hermes 1.0 refused every Burrow message.** On a host upgraded to Hermes v1.0.3 no message from a Burrow space was answered. Hermes 1.0's native admission takes a closed metadata contract (`gateway/session_envelope.py` `_native_metadata`, hermes-agent 0d1146454c): empty `MessageEvent.metadata` is admitted, and so are the WhatsApp keys on the WhatsApp platform. Any other key makes `_native_metadata` return `None`, and the event is refused as `invalid_params` (clause `metadata`). Every Burrow event carried `burrow_<id>` keys and `burrow_trusted_author`, so every one was refused. The adapter now sends empty metadata; Hermes v0.21.5 admits that too.
- No reader was lost. Nothing in the plugin or in Hermes's `gateway/` read those keys. The ids (`space_id`, `message_id`, `task_id`, ...) are still in `raw_message`, the attention payload. Trust still reaches the model only through the text: `frame_trusted` for a trusted owner, the `<burrow-untrusted>` wrapping for everyone else, and `allow_gateway_control=False` for both. No replacement trust field was added, because Hermes 1.0 has no sanctioned per-event field for adapter data on a non-WhatsApp platform. The trusted-principal tests now assert the framing instead of the key. The v0.5.0 table row for `MessageEvent.metadata` keys below is historical.
- **Regression guard, tests/test_native_admission.py.** It builds a mention, a DM, a task dispatch, a trusted-owner message and an untrusted message through the real adapter. Each must pass a vendored copy of Hermes 1.0's metadata gate (tests/hermes_1_0_admission.py, from hermes-agent 0d1146454c `gateway/session_envelope.py:45-53`), and on Hermes 1.0 the real `_native_metadata` as well. A drift guard checks that the vendored copy and the real rule agree on control events. A positive control shows any single `burrow_*` key being refused. The test failed on v0.5.1 for all five events, on both Hermes versions.
- CI now runs the whole suite against hermes-agent v0.21.5 (fdec926e) and v1.0.3 (0d1146454c). Test drift on 1.0 is fixed:
  - tests/test_hermes_compat.py checks that every Hermes import resolves, using Hermes's own `hermes_import_sites`, because 1.0 removed the compat gate.
  - Stores are closed through `persistence_assembly`.
  - `python-dotenv` is in the `dev` extra.
- **Known limitation: `platform_rename.py` on Hermes 1.0.** It still uses `SessionDB._conn` and `_execute_write`, which Hermes 1.0's `SessionDB` no longer exposes. On 1.0 it exits 1 before writing anything, even with `--check`, and changes nothing. Only a home still holding pre-v0.5.0 `startup_suite` state needs it, and burrow-cli runs it only when such a rename is pending. The affected tests are strict `xfail` on 1.0, detected by a feature probe, so a port turns them red. Porting it to the storage interface is a follow-up.
- Host-config notes for Hermes 1.0 log warnings:
  - `MCP server 'burrow': 'connect_timeout' is deprecated` (or `keepalive_interval`) comes from the host's own `mcp_servers.burrow` entry. install.sh writes only `command` and `args`, and a test now pins that. Delete those keys from config.yaml.
  - `SUITE_TRUSTED_USER_IDS is deprecated` is this plugin's own warning. Rename the variable to `BURROW_TRUSTED_USER_IDS`.
  - `suspicious description content` is a warning only; Hermes registers the tool anyway.

## v0.5.1

- **Fix: Hermes refused to load v0.5.0.** `platform_rename.py` imported `gateway.status.is_gateway_running`, which Hermes's September 2026 decomposition deleted and its `COMPAT_MANIFEST.md` lists as "removed; no replacement — vendor a copy". From 2026-09-14 Hermes's loader disables any plugin whose source names such a path, the WHOLE plugin, though the import sat inside one migration helper: `Plugin 'burrow-platform' not loaded: uses 1 import path(s) removed on 2026-09-14`, then "No messaging platforms enabled" and every `burrow` session skipped as "not a valid Platform". Hosts that set `plugins.allow_deprecated_imports: true` as a workaround can drop it after updating.
- `platform_rename.gateway_running` is now a vendored, read-only equivalent: running when a process holds the home's `gateway.lock`, or when `gateway_state.json` names a live PID (start-time reuse guard, same `hermes_home`, not `stopped` / `startup_failed`) for a launch-service gateway whose `gateway.pid` was unlinked. It never unlinks, creates or rewrites a file, stale or not (Hermes's own probe deletes a stale pid file and lock). tests/test_gateway_running.py drives it against identity files written by Hermes's own `acquire_gateway_runtime_lock` / `write_pid_file` / `write_runtime_status` in a child process, with a control showing Hermes's probe deleting the same stale files.
- **Regression guard, tests/test_hermes_compat.py:** runs Hermes's own compat scanner (`hermes_cli.plugin_compat.scan_plugin`) and loader gate (`disable_reason`, dated after the removal) over this repository, from the hermes-agent commit CI pins. It failed on v0.5.0 (`hermes_burrow_channel/platform_rename.py:419 gateway.status.is_gateway_running`). A positive control shows the same scanner and gate firing on a copy of that import. tests/test_plugin_load.py missed this because it calls `_load_directory_module` directly, past the compat gate. No other import in the plugin is flagged.

## v0.5.0

The last identifiers that still carried the old product name, renamed, the gateway platform key included, with a migration so an existing home keeps its sessions, toolsets and home channel. The v0.4.0 entry below explains why the platform key was left alone then; this release renames it anyway and moves the state keyed on it.

| What | Was | Now |
| --- | --- | --- |
| Gateway platform key (`PLATFORM_NAME`): session keys, `platform_toolsets.<key>`, `platforms.<key>`, the model-visible `Source:` / `Platform:` / "No home channel is set for ..." lines | `startup_suite` (shown as `Startup_Suite`) | `burrow` (shown as `Burrow`) |
| Untrusted envelope tag (`envelope.TAG`) | `<suite-untrusted ...>` | `<burrow-untrusted ...>`; the old name stays in `LEGACY_TAGS` and is neutralised exactly like the new one |
| Platform hint | names `<suite-untrusted>` | names `<burrow-untrusted>` |
| `MessageEvent.metadata` keys | `suite_<id>`, `suite_trusted_author` | `burrow_<id>`, `burrow_trusted_author` |
| Chat id of a dispatch that names no space (`NO_SPACE_CHAT`) | `suite:no-space` | `burrow:no-space` |
| Python package, distribution | `hermes_suite_channel`, `hermes-suite-channel` | `hermes_burrow_channel`, `burrow-channel-hermes` |
| Classes / modules | `SuiteAdapter`, `SuiteClient`, `SuiteConfig`, `SuiteError`, `suite_client.py` | `BurrowAdapter`, `BurrowClient`, `BurrowConfig`, `BurrowError`, `burrow_client.py` |
| Installer result and log lines | `hermes-suite-channel: installed` / `updated` / `uninstalled` | `burrow-channel-hermes: ...` |
| MCP bridge stderr prefix | `suite-mcp-bridge:` | `burrow-mcp-bridge:` |
| install.sh / update.sh default repository | `github.com/Startup-Suite/burrow-channel-hermes` | `github.com/GetBurrowing/burrow-channel-hermes` |

- **Migration: `hermes_burrow_channel/platform_rename.py`.** Moves `state.db` (`gateway_routing`, `sessions`, `delivery_obligations`, `gateway_hygiene_state`, `conversation_generations`, `async_delegations`) in one transaction, then the `sessions/sessions.json` mirror and `cron/jobs.json` targets. Only with the gateway stopped (Hermes's own `is_gateway_running`, scoped to the home); refuses a collision; idempotent. Without it every chat silently starts a fresh session, and the gateway deletes the old routing rows at its next save. Tested against Hermes's real `SessionStore` (tests/test_platform_rename.py), with a control that shows the orphaning without the move.
- **burrow-cli moves an existing home** on `burrow hermes`'s start path (burrow-cli 0.20.0, which pins this release): `platform_toolsets.startup_suite`, `platforms.startup_suite` (home channel included) and a `STARTUP_SUITE_HOME_CHANNEL` `.env` line through Hermes's own config writer, then this module. Never on an attach to a running agent. By hand: README "Platform rename". This installer does NOT migrate, and run over an unmigrated home it leaves the old state orphaned, as v0.4.0's did for its names.
- A continuing session keeps its stored system prompt, whose `Platform:` line still says `startup_suite`; Hermes adds its own one-shot surface-switch note naming `burrow` with the new hint on the first turn after the move. `/new` gives a clean prompt. Restart the gateway to load this version.
- Deliberately unchanged: `suite-system`, the `user_id` of a system event (operators list it by name in `BURROW_ALLOWED_USERS`, so renaming it would deny every task dispatch on such a host; the model sees `Burrow`, not this id); the deprecated `SUITE_<X>` env spellings, still read after `BURROW_<X>` and still written by install.sh beside the new ones for a downgrade; `HERMES_SUITE_CHANNEL_REPO` (read after `HERMES_BURROW_CHANNEL_REPO`); the install record directory `$HERMES_HOME/.suite-channel/`; `client_info.product` `hermes_channel`; the names of Burrow core's own tools and APIs, which this plugin relays but does not own. Comments and docs now call each of these a legacy name.
- LICENSE: the copyright holder is now Burrow (`Copyright (c) 2026 Burrow`). The temporary name guard (tests/test_product_name.py) no longer allowlists the old copyright line, so it fails if that line comes back.
- README examples use `burrow.example.com` and `~/.burrow-token`.

## v0.4.1

- The MCP bridge (`hermes_suite_channel/mcp_bridge.py`) sends `User-Agent: burrow-channel-hermes/<version>` on every request. It used urllib's default `Python-urllib/3.x`, which Cloudflare in front of some Burrow hosts refuses with `403 error code: 1010`, so the agent's Burrow tools failed on those hosts.
- `hermes_suite_channel.__version__` and `plugin.yaml` `version:` are corrected: both still read `0.3.1` through v0.4.0. A test now pins them, and the bridge's User-Agent version, to `pyproject.toml`.

## v0.4.0

Straight rename of the identifiers that still carried the old product name. No alias and no dual-name support: this installer, `update.sh` and `uninstall.sh` read and write only the new names.

| What | Was | Now |
| --- | --- | --- |
| MCP server id (`config.yaml` `mcp_servers.<id>`, `MCP_NAME` in install.sh / uninstall.sh) | `startup-suite` | `burrow` |
| Plugin name (`plugin.yaml` `name:`, `PLUGIN_NAME` in install.sh / uninstall.sh / update.sh, the `$HERMES_HOME/plugins/<name>` directory, `plugins.enabled`) | `startup-suite-platform` | `burrow-platform` |
| Token file (`TOKEN_RELPATH` in install.sh / uninstall.sh, `TOKEN_FILE_RELPATH` in `hermes_suite_channel/config.py`) | `$HERMES_HOME/mcp-tokens/startup-suite-platform.runtime-token` | `$HERMES_HOME/mcp-tokens/burrow-platform.runtime-token` |
| Untrusted envelope `source=` attribute (`SOURCE` in `hermes_suite_channel/envelope.py`) | `source="startup-suite"` | `source="burrow"` |
| Hermes module namespace of the loaded plugin (derived by Hermes from the plugin name) | `hermes_plugins.startup_suite_platform` | `hermes_plugins.burrow_platform` |

- Tools reached through the MCP server are named by Hermes from the server id, so they move from the `startup_suite` prefix to the `burrow` prefix. Burrow's tool names themselves are unchanged.
- **Existing installs are renamed by burrow-cli, not by this installer.** `burrow hermes` (burrow-cli 0.12.0) moves an existing home's old MCP entry, plugin and token file to the new names on the agent's next START (never on an attach to a live session), then runs this installer. By hand, over an install made with an older version: this `update.sh` refuses (no `plugins/burrow-platform` yet, "run install.sh first"), and this `install.sh` does NOT remove the old names, so the home would end up with both generations (two MCP servers, two enabled platform plugins). Likewise this `uninstall.sh` removes only the new names. Use `burrow hermes` to move an existing home, or uninstall with the older version's `uninstall.sh` first.
- No `/new` is needed for the rename itself. The persisted platform hint (see v0.3.1) names neither `startup-suite` nor the plugin, so stored system prompts stay accurate. Earlier turns in a continuing session still show the old `source=` value and old tool-name prefix; new turns use the new ones. Restart the gateway to load this version.
- Deliberately unchanged: the gateway platform key `startup_suite` (`PLATFORM_NAME`, underscore form; it keys Hermes sessions and `platform_toolsets.startup_suite`, so renaming it would orphan session state, and it is not an MCP id), the Python package directory `hermes_suite_channel`, the installer result lines (`hermes-suite-channel: installed` / `updated` / `uninstalled`), the install record directory `$HERMES_HOME/.suite-channel/`, the `<suite-untrusted>` tag name, `client_info.product` `hermes_channel`, and LICENSE.

## v0.3.1

- Product-name wording only: errors, help text, docstrings, the untrusted-content preamble and the platform hint say Burrow. Tool names, parameters, identifiers (`startup-suite-platform`, `startup_suite`, `suite-untrusted`, `source="startup-suite"`) and wire behaviour are unchanged.
- The owner marker is now `[Burrow message from your owner ...]` (was `[Suite message from your owner ...]`). The plugin emits the new marker for trusted owners, and the platform hint names the new marker. An untrusted body spelling EITHER marker stays inside the `<suite-untrusted>` block (permanent test in `tests/test_trusted_principals.py`).
- Restart running gateways to load this version, AND start a new session (`/new`) in each live conversation. Hermes puts the platform hint into the session's system prompt once and persists it in the session database; a continuing session reuses those stored bytes verbatim, across gateway restarts, until a new session, a context compression, or a model/provider/working-directory change rebuilds it (hermes-agent fdec926e `agent/conversation_loop.py` `_restore_or_build_system_prompt`). Until then that session's hint names the old marker while trusted messages arrive with the new one, so owner messages there may be treated with less trust than intended. Nothing becomes more trusted: the untrusted block is unchanged.

## v0.3.0

- update.sh (and install.sh over an existing install) works on a host whose plugin is enabled. Hermes refuses to replace an enabled plugin that declares Python dependencies without a terminal user's consent ("Reinstall declined: dependency install skipped (non-interactive)"), which made update.sh (v0.2.0 and the earlier v0.3.0 work) exit 1 on an enabled host (measured at hermes-agent fdec926e in its default home and in a live profile). The installer now disables, reinstalls with `--no-enable`, and enables; any failure after the disable re-enables the plugin at the build still installed.
- Burrow names. Every env setting is read as `BURROW_<X>` first and the deprecated `SUITE_<X>` second, with one warning per old name used (the list is `ENV_FALLBACKS` in `hermes_suite_channel/config.py`). An install whose `.env` holds only `SUITE_` names keeps working after `update.sh`, unedited.
- install.sh writes every key under both names, so a downgrade to v0.2.0 still connects; uninstall.sh removes both spellings and nothing else. `HERMES_BURROW_CHANNEL_REPO` is read before `HERMES_SUITE_CHANNEL_REPO`.
- The allowlist, allow-all and cron home-channel names Hermes reads itself are registered as the spelling the host sets (see README "Env names").
- `plugin.yaml` no longer declares `requires_env`, so `hermes plugins install` prompts for neither spelling; both are listed under `optional_env`.
- Display text says Burrow (platform label, plugin description, log lines, agent hint). Unchanged, because the desktop app and agents key on them: plugin name `startup-suite-platform`, platform `startup_suite`, MCP server `startup-suite`, the token file name, `.suite-channel/`, the installer result lines, `client_info.product` `hermes_channel`, and the `<suite-untrusted source="startup-suite">` envelope.

## v0.2.0

- `HERMES_SUITE_CHANNEL_REPO` env override: install.sh and update.sh can clone from a fork or mirror instead of the default repository.
- Org-neutral hints: install/update messages and the README no longer hard-code an org.

Also first tagged release of earlier unreleased work: `reply_to` forwarded as `in_reply_to_message_id` (#2), interpreter resolved through a `#!/bin/sh` launcher with `--python` (#3), and `SUITE_TRUSTED_USER_IDS` trusted principals (#5).
