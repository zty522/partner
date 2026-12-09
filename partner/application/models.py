"""Small durable contracts for the user-facing Partner application layer.

``JobRecord`` is re-exported from the kernel so that the runtime (kernel layer)
can load/save jobs without importing this product layer.
"""

from __future__ import annotations

from dataclasses import dataclass

from partner.kernel.jobs import JobRecord

#: The only public entry modes of the product.  The console always posts a
#: message to ``/api/turn``; the runtime decides between a direct answer and a
#: bounded project iteration.  Other historical modes (self_improvement,
#: learning_improvement, active_learning, benchmark, ...) are internal flow
#: names now and are rejected by the public API.
PUBLIC_MODES = ("direct_answer", "project_iteration")

__all__ = ["JobRecord", "PUBLIC_MODES", "Submission"]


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
