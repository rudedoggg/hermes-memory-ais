"""Single source of truth for the package version.

Kept in its own module so callers (like ``provider.py``) can import the
version without triggering a circular import through ``ais/__init__.py``.
"""

from __future__ import annotations

__version__ = "0.1.0"
