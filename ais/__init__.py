"""AIS memory provider plugin for hermes-agent.

This package implements the ``MemoryProvider`` ABC from hermes-agent
(``agent/memory_provider.py:42``). The plugin is loaded by hermes-agent's
plugin-discovery scanner in two places:

1. Bundled — when this package is installed into hermes-agent's own
   ``plugins/memory/ais/`` (after the upstream-PR step).
2. User-installed — when this package lives in
   ``$HERMES_HOME/plugins/ais/``.

The discovery scanner looks for ``MemoryProvider`` subclasses or a
``register_memory_provider`` function in this module. Phase 0 (current)
exports the class shell; concrete behavior lands in Phase 1.

See the upstream design doc:
https://github.com/rudedoggg/Corbot/blob/main/docs/plans/aismemory-hermes-plugin.md
"""

from __future__ import annotations

__version__ = "0.1.0"

# Phase 0: empty re-export. AISMemoryProvider lands in Phase 1 (provider.py).
# The discovery scanner accepts either a class or a register() factory; we
# pick `register_memory_provider` to match the convention used by the
# bundled mem0 / supermemory plugins.


def register_memory_provider() -> object:
    """Factory called by hermes-agent's plugin loader.

    Phase 0 stub — raises ImportError to make it obvious during
    integration tests that the plugin shell is wired but no provider
    class has been implemented yet. Phase 1 will return an
    ``AISMemoryProvider`` instance.
    """
    raise ImportError(
        "hermes-memory-ais is in Phase 0 (bootstrap). The AISMemoryProvider "
        "class has not been implemented yet. Track progress at "
        "https://github.com/rudedoggg/Corbot/issues for "
        "CORBOT-772A1FD6."
    )


__all__ = ["__version__", "register_memory_provider"]
