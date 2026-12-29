"""The agent CLIs this release runs, and the workshops' default models (SPEC §5.3, §8.3;
docs/DECISIONS.md, Pins).

A release moves these, and a rollout applies them: `workshop/admin/push_config.py` reads this
file from the release it installs (never imported there, by `ast`: plain string literals only)
and brings each VM's Codex and Claude Code to them (`workshop/admin/agent_clis.py`). `zab
doctor` warns about another version, `workshop/ami/build_ami.py` builds images with them, and
`workshop/ami/build.sh`'s defaults are checked to agree (tests/workshop/test_agent_clis.py).
"""

#: `codex-package-x86_64-unknown-linux-musl.tar.gz` of the GitHub release `rust-v<version>`
CODEX_VERSION = "0.180.0"
CODEX_PACKAGE_SHA256 = "2cb8bcc392ab7d5a18e767bbd7350fbd88d499ada25d6ba7baaf33dc10b70cb2"
#: Of the `bin/codex` in it, which a rollout holds a VM's Codex to, running nothing (#1413). At a
#: pin's move, from the package whose own SHA-256 matched: `tar -xzOf PACKAGE bin/codex | sha256sum`
CODEX_BIN_SHA256 = "046cfe6da4cb02263537141873d63f8a7b457062aabc4a47d99a08c37ccec51b"
#: The native build for linux-x64, its SHA-256 from that version's `manifest.json`
CLAUDE_VERSION = "2.1.358"
CLAUDE_SHA256 = "b4867406bbf4053e627d466a46dde08b509962e4f0cd240deefc08ed440617d5"

#: The workshops' default models, at effort high (Drew, Nov 18, #1074): `push_config.py` writes
#: them into the config of the VMs it installs this release on (`release_models`), and only
#: then, since a release without them names none. A new session whose agent can't use its model
#: starts on the agent's own default (`zab.core.creation`, SPEC §7.9). Codex's catalog has
#: `gpt-6.3-astra` from 0.177.3 on; Claude's is the full name, since what an alias means moves
#: with Claude Code: `fable` was `claude-fable-5-1` on 2.1.311 (DECISIONS, 2026-11-18) and is
#: `claude-fable-5-2` on 2.1.358 (#1939)
CODEX_MODEL = "gpt-6.3-astra"
CLAUDE_MODEL = "claude-fable-5-2"

#: The revision of the Codex daemon's unit that this release's `zab service install` writes
#: (#996): `workshop/admin/push_config.py`'s `unit_revision` of it, for a fixed config, a digest
#: of what its code writes there, whatever a config gives it. A test holds it to the rendering, so
#: a release that changes the unit changes it. `push_config.py --if-idle` skips a VM whose unit is
#: of another revision, whose daemon the install would restart.
CODEX_DAEMON_REVISION = "519c8c526f7427c1"
#: ... and `unit_rendering` of the same unit, whole, its PATH included: the renderer itself. A
#: `push_config.py --if-idle` whose own (`RENDERING`) differs can't predict this release's units,
#: and skips every row (Codex round 5 on #1312).
CODEX_DAEMON_RENDERING = "b1ebc8cd49721734"
