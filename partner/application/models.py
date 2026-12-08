"""Small durable contracts for the user-facing Partner application layer.

``JobRecord`` is re-exported from the kernel so that the runtime (kernel layer)
can load/save jobs without importing this product layer.
"""

from __future__ import annotations

from dataclasses import dataclass

from partner.kernel.jobs import JobRecord

__all__ = ["JobRecord", "Submission"]


@dataclass(frozen=True)
class Submission:
    accepted: bool
    job_id: str
    project_id: str
    assigned_instance: str
    status: str
    route: str
    message: str
    message_id: str = ""
