"""The agent CLIs this release runs, and the workshops' default models (SPEC §5.3, §8.3;
docs/DECISIONS.md, Pins).

A release moves these, and a rollout applies them: `workshop/admin/push_config.py` reads this
file from the release it installs (never imported there, by `ast`: plain string literals only)
and brings each VM's Codex and Claude Code to them (`workshop/admin/agent_clis.py`). `zab
doctor` warns about another version, `workshop/ami/build_ami.py` builds images with them, and
`workshop/ami/build.sh`'s defaults are checked to agree (tests/workshop/test_agent_clis.py).
"""

#: `codex-package-x86_64-unknown-linux-musl.tar.gz` of the GitHub release `rust-v<version>`
CODEX_VERSION = "0.177.3"
CODEX_PACKAGE_SHA256 = "385ad23ba6e5c83fecd3dba8e01f03b1aa3f86d183e0828a0e7af8699f0db850"
#: Of the `bin/codex` in it, which a rollout holds a VM's Codex to, running nothing (#1413). At a
#: pin's move, from the package whose own SHA-256 matched: `tar -xzOf PACKAGE bin/codex | sha256sum`
CODEX_BIN_SHA256 = "09896056e5ecc23fa753f5bc300cdde6bf0226f5d09aa2fe9f3e7271bfc72d5e"
#: The native build for linux-x64, its SHA-256 from that version's `manifest.json`
CLAUDE_VERSION = "2.1.311"
CLAUDE_SHA256 = "86dc1fcc69498159eaf15f446613e847010f9036bfbbdffd4c49350be8489ada"

#: The workshops' default models, at effort high (Drew, Nov 18, #1074): `push_config.py` writes
#: them into the config of the VMs it installs this release on (`release_models`), and only
#: then, since a release without them names none. A new session whose agent can't use its model
#: starts on the agent's own default (`zab.core.creation`, SPEC §7.9). Codex 0.177.3's catalog
#: has `gpt-6.3-astra`, 0.169.1's doesn't; Claude's is the full name, since Claude Code 2.1.311
#: resolves `fable` to `claude-fable-5-1` (DECISIONS, 2026-11-18)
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
