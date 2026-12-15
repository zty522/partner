"""Compatibility re-export: CUA intent detection lives in the kernel routing layer."""
from partner.routing.cua_intent import detect_cua_request

__all__ = ["detect_cua_request"]
