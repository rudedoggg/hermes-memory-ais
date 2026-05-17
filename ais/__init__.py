"""AIS memory provider plugin for hermes-agent.

This package implements the ``MemoryProvider`` ABC from hermes-agent
(``agent/memory_provider.py:42``). The plugin is loaded by hermes-agent's
plugin-discovery scanner in two places:

1. Bundled — when this package is installed into hermes-agent's own
   ``plugins/memory/ais/`` (after the upstream-PR step).
2. User-installed — when this package lives in
   ``$HERMES_HOME/plugins/ais/``.

The discovery scanner looks for ``MemoryProvider`` subclasses or a
``register_memory_provider`` function in this module. We export both
the class and the factory.

Design doc:
https://github.com/rudedoggg/Corbot/blob/main/docs/plans/aismemory-hermes-plugin.md
"""

from __future__ import annotations

from ais._version import __version__
from ais.provider import AISMemoryProvider


def register_memory_provider() -> AISMemoryProvider:
    """Factory called by hermes-agent's plugin loader.

    Returns a fresh ``AISMemoryProvider`` instance. Each Hermes session
    gets its own provider; the loader caches the instance for the
    session's lifetime.
    """
    return AISMemoryProvider()


__all__ = ["AISMemoryProvider", "__version__", "register_memory_provider"]
