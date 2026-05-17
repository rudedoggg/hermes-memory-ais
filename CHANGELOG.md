# Changelog

All notable changes to `hermes-memory-ais` will be documented here.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added — Phases 6/7/8 (2026-05-17)

The implementation is **functionally complete** for `v0.1.0`. What
remains is operational: tag a release, publish to PyPI, open the
upstream PR.

**Phase 6 — More tests** (33 new tests; 66/66 green):
- `tests/test_identity.py` — 6 tests on the `hermes_agent_name` policy
  and `HermesIdentityResolver` (cache hit/miss, per-profile separation,
  managedBy metadata, clear).
- `tests/test_provider_behavior.py` — 27 tests on the wired bodies:
  prefetch consume-once, queue_prefetch background-failure swallow,
  sync_turn payload shape + metadata, sync_turn skipped on empty,
  tool dispatch (recall validates query, remember validates content,
  breaker-open and uninitialized-client paths surface as JSON errors,
  exception-becomes-JSON-error contract, unknown-tool fall-through),
  on_session_end fires dream + swallows failure, lifecycle (on_turn_start,
  on_session_switch reset, shutdown joins workers + closes client),
  system_prompt_block, tool-schema shape validation, get_config_schema
  + save_config merge.

**Phase 7 — Release + dogfood**:
- `.github/workflows/release.yml` — PyPI publish on `v*` tag push.
  Two-job pipeline (build + publish) using PyPI Trusted Publishing
  (OIDC), no long-lived `PYPI_API_TOKEN` required. Bootstrap notes
  in the workflow's top comment.
- `scripts/dogfood.sh` + `scripts/dogfood.py` — end-to-end smoke
  test that hits real AIS. Discovers the user's existing key file,
  writes a tmp `$HERMES_HOME/ais.json`, instantiates an
  `AISMemoryProvider`, walks one full turn cycle
  (initialize → queue_prefetch → prefetch → ais_remember → ais_recall
  → ais_full_context → sync_turn → on_session_end → shutdown), and
  prints a marker memory id the user can verify in their AIS dashboard.

**Phase 8 — Upstream PR scaffolding**:
- Fork created at https://github.com/rudedoggg/hermes-agent.
- Branch `feat/memory-provider-ais` checked out off `upstream/main`
  in `~/hermes-agent/`.
- `~/hermes-agent/plugins/memory/ais/{__init__.py, plugin.yaml, README.md}`
  match the convention of the existing nine bundled providers.
- `UPSTREAM_PR.md` in THIS repo holds the draft PR title + body +
  push instructions. The PR can wait until `hermes-memory-ais@0.1.0`
  is on PyPI (the wrapper does `from ais import …` and needs the
  package installable).

### Added — Phase 2 (2026-05-17)

End-to-end functionality.

- `ais/breaker.py` — process-local circuit breaker.
- `ais/client.py` — five method bodies wired (recall, remember,
  full_context, dream, resolve_or_create_agent) with 401-retry and
  breaker integration.
- `ais/provider.py` — five body methods wired (prefetch,
  queue_prefetch, sync_turn, handle_tool_call, on_session_end).
- `tests/test_client.py`, `tests/test_breaker.py`, `tests/conftest.py`.

### Added — Phase 1 (2026-05-16)

Skeleton for the `MemoryProvider` ABC plus the auth substrate.

- `ais/key_auth.py` — Ed25519 sign + key-file I/O. Python port of
  `packages/agentmemory/src/key-auth.ts`.
- `ais/client.py` — `httpx` client shell with cached owner JWT + auth
  dance. Method signatures defined; bodies stubbed for Phase 2.
- `ais/identity.py` — `HermesIdentityResolver`.
- `ais/provider.py` — `AISMemoryProvider` subclassing the
  `MemoryProvider` ABC. All 14 method signatures present.
- `ais/_mp_shim.py` — local ABC stub for non-Hermes envs.
- `ais/_version.py` — single source of truth for `__version__`.
- `tests/test_key_auth.py`, `tests/test_smoke.py`.

### Added — Phase 0 (2026-05-15)

- Initial repo bootstrap — `pyproject.toml`, `plugin.yaml`, `README`,
  CI scaffolding, `LICENSE`, `.gitignore`, `register_memory_provider`
  factory stub.

## [0.1.0] — TBD

Initial alpha release. Not yet published.
