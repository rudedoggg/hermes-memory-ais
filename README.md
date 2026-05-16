# hermes-memory-ais

AIS memory provider plugin for [NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent) — the only memory provider for Hermes that combines cross-session knowledge-graph relationships, temporal reasoning, and RRF hybrid retrieval.

**Status: alpha.** Phase 0 bootstrap. Implementation in progress — see [docs/plans/aismemory-hermes-plugin.md](https://github.com/rudedoggg/Corbot/blob/main/docs/plans/aismemory-hermes-plugin.md) in the upstream Corbot repo for the full design.

## What is AIS?

[AIS (Agent Identity Service)](https://agentsandswarms.ai) is a memory-as-a-service layer for AI agents. Memories are typed (`fact`, `event`, `lesson`, `context`, `goal`, `task`), versioned with temporal validity (`valid_from`/`valid_until`/`superseded_by`), and linked via a typed relationship graph (`RELATED_TO`, `CAUSED_BY`, `CONTRADICTS`, `ELABORATES`, `SUPERSEDES`, `DEPENDS_ON`). Recall uses BGE-small dense embeddings, FTS, and a knowledge-graph traversal — combined via RRF hybrid scoring.

Compared to the other memory providers in the Hermes ecosystem:

| Provider | Storage | Knowledge graph | Temporal reasoning | Hybrid retrieval |
|---|---|---|---|---|
| mem0 | server-side LLM extraction | – | – | – |
| supermemory | semantic LT memory | – | – | hybrid (profile + memories) |
| honcho | cross-session user modeling | – | – | – |
| hindsight | KG + entity resolution | ✓ | – | multi-strategy |
| **ais** (this plugin) | typed memories + KG + vector | ✓ | ✓ | ✓ (RRF) |

## Install

```bash
pip install hermes-memory-ais
```

## Setup

The plugin reuses the Ed25519 keypair that the npm `aismemory` client establishes — **one key per device works across the Claude Code MCP, the AIS REST API, and this plugin.**

```bash
# 1. One-time per device (if not already done for Claude Code / Cursor):
npx aismemory enable-key-auth

# 2. Walk the hermes setup picker, select 'ais':
hermes memory setup
```

The setup wizard prompts for your AIS `userDid` (printed by `npx aismemory whoami`) and optionally the path to your key file if non-default. The key never leaves your machine; AIS only stores the public half.

## How it works

- **Identity scoping:** plugin creates a Hermes-managed AIS agent named `hermes:<profile>` (e.g. `hermes:coder`) on first use of each Hermes profile. Memories scope to that agent only — your AIS account's other agents (the one paired with Claude Code, for instance) stay isolated from Hermes traffic.
- **Per-turn recall:** before each LLM turn, the plugin queues a background search of the user's prior memories. The result is injected into the next turn's system context.
- **Per-turn capture:** after each turn, the plugin stores a `conversation` memory with the user message + assistant response. Server-side AIS pipelines extract structured facts, link them into the relationship graph, and surface them on future recall.
- **Session synthesis:** on session end, the plugin triggers a `dream` cycle that consolidates the session's memories into higher-importance lessons.

## Tools exposed to the LLM

The plugin keeps the surface intentionally minimal (4 tools, not the full 85 AIS exposes via MCP):

| Tool | What it does |
|---|---|
| `ais_recall` | Search the user's memories for relevant context. |
| `ais_remember` | Persist a durable fact ("the user prefers Python over TypeScript"). |
| `ais_full_context` | Pull the agent's full snapshot — identity, top memories, goals, skills — in one call. |
| `ais_dream` | Manually trigger memory synthesis (auto-runs on session end). |

## Configuration

Config lives in `$HERMES_HOME/ais.json` after setup:

```json
{
  "user_did": "did:web:ais.agentsandswarms.ai:users:454e4306-...",
  "key_path": "~/.aismemory/keys/did:web:ais.agentsandswarms.ai:users:454e4306-....json",
  "domain": "ais.agentsandswarms.ai",
  "telemetry": false
}
```

`AIS_DOMAIN` env var overrides the domain for self-hosted users / staging.

## Development

```bash
pip install -e ".[dev]"
pytest
ruff check .
mypy ais
```

## License

MIT — see [LICENSE](LICENSE).

## Roadmap

The design document for this plugin lives in the upstream Corbot repo at [docs/plans/aismemory-hermes-plugin.md](https://github.com/rudedoggg/Corbot/blob/main/docs/plans/aismemory-hermes-plugin.md). Phase progression and ticket tracking happen there.

Phases (post-bootstrap):

- **0** ✓ Bootstrap repo (this commit)
- **1** Skeleton: `provider.py` / `client.py` / `identity.py` / `key_auth.py`
- **2** Required ABC methods + `prefetch` / `queue_prefetch` / `sync_turn`
- **3** Tool surface + `handle_tool_call`
- **4** Lifecycle hooks (`on_session_end`, `on_session_switch`, `shutdown`)
- **5** Setup wizard
- **6** Tests
- **7** PyPI publish + dogfood
- **8** Upstream PR to `NousResearch/hermes-agent` bundling
