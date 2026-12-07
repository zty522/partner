"""Identity resolution for Partner.

The web workbench is the only user entry, so identity is derived from the
web session/instance context rather than an external bot binding.
"""
from .partners import resolve_partner

__all__ = ["resolve_partner"]
