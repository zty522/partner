"""Host API client/token primitives (capability layer; shared by web + desktop)."""

from .client import PartnerHostClient
from .tokens import TOKEN_ENV, TOKEN_REL, ensure_host_token, read_host_token, token_path

__all__ = ["PartnerHostClient", "TOKEN_ENV", "TOKEN_REL", "ensure_host_token",
           "read_host_token", "token_path"]
