"""Partner Core v1: typed advice, frozen decisions and evidence settlement.

The package is deliberately smaller than the domain Event implementations.  It
connects them without becoming a second runtime: domain Events still propose and
execute work, while Core v1 records what was considered, freezes one decision
and settles it from downstream evidence.
"""

from .models import (
    CandidateAction,
    CoreDecisionRecord,
    CoreMode,
    CoreSettlement,
    DecisionState,
    Route,
)
from .policy import TriggerEvidence, route_next

__all__ = [
    "CandidateAction", "CoreDecisionRecord", "CoreMode", "CoreSettlement",
    "DecisionState", "Route", "TriggerEvidence", "route_next",
]
