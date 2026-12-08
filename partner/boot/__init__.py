"""Composition-root package (binds real providers into kernel ports)."""
from partner.boot.composer import ensure_installed, install, installed, storage_providers

__all__ = ["ensure_installed", "install", "installed", "storage_providers"]
