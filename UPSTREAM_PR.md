# Upstream PR — bundle `ais` as a Hermes memory provider

This is the draft body for the PR against
[NousResearch/hermes-agent](https://github.com/NousResearch/hermes-agent)
that bundles `hermes-memory-ais` as a discoverable memory provider.

## Status

- Fork: https://github.com/rudedoggg/hermes-agent (created 2026-05-17)
- Branch: `feat/memory-provider-ais` (off `upstream/main`)
- Files staged in `~/hermes-agent/plugins/memory/ais/`:
  - `plugin.yaml`
  - `__init__.py` (thin re-export of `hermes-memory-ais`)
  - `README.md`

Not yet pushed. Once `hermes-memory-ais` is on PyPI, push the branch
and open the PR with the body below.

---

## PR title

```
feat(plugins/memory): bundle the ais provider
```

## PR body

### Summary

Adds AIS (Agent Identity Service) as a bundled memory provider, taking
the same shape as the existing nine (`mem0`, `supermemory`, `honcho`,
`hindsight`, `holographic`, `byterover`, `openviking`, `retaindb`, …).

The wrapper in `plugins/memory/ais/` is intentionally thin — it
re-exports `register_memory_provider` and `AISMemoryProvider` from the
[`hermes-memory-ais`](https://pypi.org/project/hermes-memory-ais/) PyPI
package. Implementation, tests, CI, and release tagging live in the
[separate repo](https://github.com/rudedoggg/hermes-memory-ais) so this
PR's surface is small and reviewable.

### What is AIS?

AIS is a memory-as-a-service layer for AI agents. Memories are typed
(`fact` / `event` / `lesson` / `context` / `goal` / `task`), versioned
with temporal validity (`valid_from` / `valid_until` / `superseded_by`),
and linked into a typed relationship graph (`RELATED_TO`, `CAUSED_BY`,
`CONTRADICTS`, `ELABORATES`, `SUPERSEDES`, `DEPENDS_ON`). Recall uses
BGE-small dense embeddings, FTS, and knowledge-graph traversal — combined
via RRF hybrid scoring.

### What's new for users

- **Cross-session knowledge graph** — agents accumulate typed
  relationships across conversations, not just flat memory rows.
- **Temporal reasoning** — memories carry validity windows; recall can
  query "what did the user prefer last Tuesday?" not just "what does
  the user prefer?".
- **DID-based key auth** — users enroll an Ed25519 keypair once per
  device via `npx aismemory enable-key-auth`; no browser, no per-session
  OAuth ceremony.

### How users opt in

```bash
pip install hermes-memory-ais  # installed automatically by `hermes memory setup`
npx aismemory enable-key-auth  # one-time keypair enrollment
hermes memory setup            # select "ais"
```

### Identity scoping (important for review)

The plugin creates one AIS agent per Hermes profile, prefixed
`hermes:<profile>` and tagged `metadata.managedBy = "hermes-memory-plugin"`.
Memories scope to that agent only. Users who already use AIS via the
npm client or directly get **completely isolated** memory streams for
their Hermes profiles — no cross-contamination. The `hermes:` prefix
makes Hermes-managed agents visually distinct in AIS dashboards.

### Tool surface

The plugin exposes 4 tools (intentionally minimal, not the 85 AIS
exposes via MCP):

| Tool | Purpose |
|---|---|
| `ais_recall` | Search the user's memories |
| `ais_remember` | Persist a durable fact |
| `ais_full_context` | Pull the agent's full snapshot |
| `ais_dream` | Trigger memory synthesis |

Auto behaviors wired through the ABC hooks:

| Hook | Action |
|---|---|
| `prefetch` / `queue_prefetch` | Background recall before each turn |
| `sync_turn` | Persist conversation turn as `event` memory |
| `on_session_end` | Fire dream synthesis |
| `on_session_switch` | Update session lineage + parent linkage |

### Failure modes + defenses

- **Circuit breaker** trips after 3 consecutive failures, 60s cooldown.
  AIS outages don't accumulate exceptions through background workers.
- **401 retry** — server-side JWT rotation transparently triggers a
  re-handshake.
- **Prompt-injection defense** — `_agent_id` is pinned at `initialize()`.
  The `ais_recall` tool schema has no `agent_id` arg; the LLM can't
  cross over to a different agent within the same session.
- **Tool errors return JSON `{ok: false, error}`** instead of raising,
  so an AIS outage never blows up an LLM turn.

### Tests

The implementation repo has 66 tests covering: Ed25519 sign/verify
round-trip, key-file I/O (v1 schema), challenge/prove auth dance, 401
retry, breaker lifecycle, all 5 client methods with `pytest-httpx` mock
shapes, identity-resolver caching, provider lifecycle hooks, all 4 tool
dispatch paths including breaker-open and exception-becomes-JSON-error
contracts, setup-wizard schema + save_config merge. CI runs `ruff +
ruff format + mypy strict + pytest` on Python 3.11 and 3.12.

### Compatibility

- Python ≥ 3.11 (matches the bundled `mem0` plugin)
- Dependencies pinned narrow: `httpx>=0.27,<1.0`, `cryptography>=42.0`,
  `pydantic>=2.6,<3.0`
- Implements the `MemoryProvider` ABC in `agent/memory_provider.py:42`
  verbatim — no fork, no shim required in this tree

### Checklist

- [x] `plugins/memory/ais/__init__.py` with `register_memory_provider`
- [x] `plugins/memory/ais/plugin.yaml` with name, version, pip_dependencies, hooks
- [x] `plugins/memory/ais/README.md` matching the layout of mem0/supermemory/honcho
- [x] No new top-level dependencies in upstream `hermes-agent`; everything is in the wheel
- [x] Tests live in the implementation repo; CI green at v0.1.0

### Out of scope

- The CLI flow for `npx aismemory enable-key-auth` lives in the npm
  `aismemory` package — already published.
- Server-side AIS endpoints (challenge / did-prove / agents / memory
  / full-context / dream) — already in production at
  `ais.agentsandswarms.ai`.

---

## How to push when ready

From the upstream-fork clone (`~/hermes-agent`):

```bash
git add plugins/memory/ais/
git commit -m "feat(plugins/memory): bundle the ais provider

Adds AIS as a bundled memory provider; implementation lives at
https://github.com/rudedoggg/hermes-memory-ais."
git push origin feat/memory-provider-ais
gh pr create --repo NousResearch/hermes-agent \
  --title "feat(plugins/memory): bundle the ais provider" \
  --body-file UPSTREAM_PR_BODY.md  # paste the PR body section above
```

The PR should wait until `hermes-memory-ais@0.1.0` is on PyPI — the
wrapper's `__init__.py` does `from ais import …`, so the package
needs to be installable before reviewers can pull and test.
