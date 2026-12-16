"""Stage 1 research pipeline and forward odds evaluation."""

from orderflow.research.odds import attach_forward_outcomes, compute_odds_table, score_bucket_series
from orderflow.research.pipeline import ResearchPipeline, build_default_registry

__all__ = [
    "ResearchPipeline",
    "attach_forward_outcomes",
    "build_default_registry",
    "compute_odds_table",
    "score_bucket_series",
]
