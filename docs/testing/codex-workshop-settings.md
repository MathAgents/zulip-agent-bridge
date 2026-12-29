# Codex 0.157.1 workshop settings

Verified on 2026-10-02 (issue #35; SPEC §8, §13.3). The workshop image writes these lines
into the agent's `~/.codex/config.toml` (`workshop/ami/build.sh`), and the first boot writes
them again where they are missing (`workshop/ami/README.md`, "First boot"):

```toml
# Root setting: put this before any [table] header.
check_for_update_on_startup = false

[mcp_servers.lmfdb]
url = "https://mcp.lmfdb.org/mcp"
```

The URL config selects streamable HTTP. This public server needs no token,
headers, OAuth login, or `type` key. Keep other existing config tables intact.

The release TUI checks for updates by default and can show an update prompt.
In the 0.157.1 source, `get_upgrade_version` returns immediately when
`check_for_update_on_startup` is false, before consulting its cached version or
scheduling the check. This setting controls the CLI's startup check and prompt;
it is not a package-manager version lock. Workshop provisioning must install
0.157.1 explicitly and avoid automatic package upgrades. By the deployment policy
(SPEC §8.3), upgrading Codex on the VMs requires a bridge release with a new validated
pin. zab does **not** enforce the daemon version (v0.2.15): RPC initialization
checks the home, and doctor only warns about the local CLI version. Do not rely
on a runtime rejection to enforce this policy. Claude Code moves to a release's
pin by a rollout too; where `DISABLE_UPDATES` is set, `claude update` refuses.

## Verification

Used the already-installed 0.157.1 release binary, not the current 0.159.0
launcher. Every live command used `CODEX_HOME=~/.codex-zabtest`; the app-server was
a dedicated stdio process created and closed for this check. No daemon under
`~/.codex` was started, stopped or contacted. Config was passed as `-c` overrides;
no home config or credential files were opened or modified by the test driver.

- `codex --version`: `codex-cli 0.157.1`.
- `codex mcp get lmfdb --json`: enabled, transport `streamable_http`, URL as above,
  no bearer-token environment variable or configured headers.
- `codex exec --json`: an actual `lmfdb/run_sql` call completed without error and
  returned the elliptic-curve label `11.a1`.
- Dedicated app-server: initialized, opened an ephemeral read-only thread, and
  `mcpServerStatus/list` reported LMFDB 1.28.1 connected with nine tools.
  `mcpServer/tool/call` invoked `count_rows` on `ec_curvedata` with
  `lmfdb_label = '11.a1'`; returned `count: 1`, `isError: false`.
- No Zulip messages or workshop infrastructure were involved. This verifies MCP
  configuration and tool use, not the full VM installation acceptance test.

## 0.169.1

Read on 2026-11-18 from the source at `rust-v0.169.1`, not run (SPEC §8.3). Its
`codex-rs/core/config.schema.json` still has `check_for_update_on_startup` (boolean,
root) and `mcp_servers.<id>.url`, and its `get_upgrade_version` still returns first
when `check_for_update_on_startup` is false. So the lines above serve 0.169.1 too.
The LMFDB call above was not repeated with 0.169.1. Its generated app-server schema
is `docs/protocol/codex-0.169.1`, against which the recorded fixtures validate
(DECISIONS, 2026-11-18).

## 0.177.3

Read live on the test VM on 2026-12-12 for #1517 (comments 7655960869 and 7656297612; SPEC
§5.3, §7.6, §7.9, §8.3), as the test user in the test participant's channel, with the test VM's
ChatGPT-signed-in account: on Codex 0.169.1 first, then on 0.177.3 with zab `v0.2.25` and
the pins moved (`a49f1024`) and with the wheel of 0.2.26's version PR (`9217969e`). Code spans
are quoted as Zulip renders them; its raw text pads them with spaces.

- **The defaults.** The rollout printed `default models: codex gpt-6.3-astra, claude
  claude-fable-5-2 (the release's)` and `default efforts: codex high, claude medium (new
  sessions; !effort changes a session's)`. The bridge's config it wrote gives Codex `approval
  never`, `sandbox danger-full-access`, `model gpt-6.3-astra` and `effort high`
  (`push_config.py`, `[backends.codex]`'s defaults). A new topic's first turn, at both commits:
  ``… · `gpt-6.3-astra` · effort `high` ``. A topic whose session started on 0.169.1 with
  `gpt-6.2-astra` still had it after the rollout; `!model gpt-6.3-astra` switched it, and its
  next turn ran at effort `high`.
- **The catalog `model/list` serves,** as zab lists its models, sorted, in a refusal
  (`codex_settings.py`, `validate`), in a topic whose session was on `gpt-6.3-astra`:
  `!model list` → ``Unknown model `list`. Valid: `codex-auto-review, gpt-5.6-luna, gpt-5.6-sol,
  gpt-5.6-terra, gpt-6-astra, gpt-6-luna, gpt-6-sol, gpt-6.1-sol, gpt-6.1-terra, gpt-6.2-astra,
  gpt-6.2-sol, gpt-6.3-astra, gpt-reserve` ``, 0.169.1's list plus `gpt-6.3-astra`. On 0.169.1,
  `!model gpt-6.3-astra` was refused with that list less `gpt-6.3-astra`. On 0.177.3, `!model
  gpt-6.2-astra` and back each took, with a turn on each.
- **The efforts,** in the same topic: `!effort list` → ``Unknown effort `list`. Valid: `low,
  medium, high, xhigh, max, ultra, persistent` ``: the session's model's own list,
  `gpt-6.3-astra`'s `supportedReasoningEfforts`, in the catalog's order (`validate`). Comment
  7655960869 read this answer as the union of every model's efforts; the code gives that union,
  sorted, only for a session the bridge opened unloaded, as after a restart, and hasn't resumed
  yet (`codex.py`, `_precheck`).
- **`persistent`** (#1517) was accepted (``effort: `persistent` ``) at both commits. One short
  turn on it, "Say hello and stop.", ended by itself in 3 s. How a long turn behaves on it with
  zab wasn't tested.
- **Approvals,** before #1520 took the option away (SPEC §7.6: a session at `untrusted` is now
  refused). New sessions take `never` (above). A session opened with `!new
  --approval untrusted` posted its approval request in Zulip within 5 s and waited; after `!deny`
  it read `Approval: declined`, and the command didn't run. So for that account at `untrusted`,
  the request went to the user. **The reviewer Codex reports, `approvalsReviewer`, was not
  read:** zab logs neither `thread/start`'s response nor `thread/settings/updated`, and its Codex
  backend doesn't send the reviewer. The recorded schema's `ApprovalsReviewer` says "Eligible
  OpenAI sessions default to `auto_review`", where 0.169.1's says "Defaults to `user`".
- **Error codes** (#1521). The recorded schema's `CodexErrorInfo` adds
  `apiKeySpendLimitExceeded`, `organizationSpendLimitExceeded`, `projectSpendLimitExceeded` and
  `bioPolicy` to 0.169.1's; at `v0.2.25` and `v0.2.26`, `codex_events.error_info` mapped each to
  `other`, as it mapped any code it didn't know. Since #1521 the three spend limits are
  `usage_limit` and `bioPolicy` stays `other` (SPEC §8.5). Not tested live.
- **Not read:** anything under `~/.codex`, so the `config.toml` lines above weren't checked on
  0.177.3; nor `codex login status`. The LMFDB call above isn't among these checks.
- **The `config.toml` lines, from the source** at `rust-v0.177.3`, not run (#1517, comment
  7655492350): its `codex-rs/core/config.schema.json` still has `check_for_update_on_startup`
  (boolean, root) and `mcp_servers.<id>.url`, and its `get_upgrade_version` still returns first
  when `check_for_update_on_startup` is false. So by the source the lines above serve 0.177.3
  too.

Its app-server schema is `docs/protocol/codex-0.177.3`: the plain `codex app-server
generate-json-schema` of the test VM's 0.177.3 wrote those 333 files byte for byte, and the
contract tests take it (DECISIONS, 2026-12-12, #1517).

## 0.180.0

Read on 2026-12-27 from the source at `rust-v0.180.0`, not run (#1939; SPEC §8.3). Against
0.177.3's, its `codex-rs/core/config.schema.json` has the same root keys, and the keys the image
and a rollout write are unchanged; its `get_upgrade_version` still returns first when
`check_for_update_on_startup` is false. So the lines above serve 0.180.0 too. Its bundled model
catalog is 0.177.3's, byte for byte. Its app-server schema, `docs/protocol/codex-0.180.0`, is the
one committed at that tag, not generated here; the live check generates it on the test VM.

## Sources

- [0.157.1 config schema](https://github.com/openai/codex/blob/rust-v0.157.1/codex-rs/core/config.schema.json)
- [0.157.1 startup update check](https://github.com/openai/codex/blob/rust-v0.157.1/codex-rs/tui/src/updates.rs)
- [0.169.1 config schema](https://github.com/openai/codex/blob/rust-v0.169.1/codex-rs/core/config.schema.json)
- [0.169.1 startup update check](https://github.com/openai/codex/blob/rust-v0.169.1/codex-rs/tui/src/updates.rs)
- [0.177.3 config schema](https://github.com/openai/codex/blob/rust-v0.177.3/codex-rs/core/config.schema.json)
- [0.177.3 startup update check](https://github.com/openai/codex/blob/rust-v0.177.3/codex-rs/tui/src/updates.rs)
- [0.180.0 config schema](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/core/config.schema.json)
- [0.180.0 startup update check](https://github.com/openai/codex/blob/rust-v0.180.0/codex-rs/tui/src/updates.rs)
- [OpenAI configuration reference](https://developers.openai.com/codex/config-reference/)
- [OpenAI MCP configuration](https://developers.openai.com/codex/mcp/)
