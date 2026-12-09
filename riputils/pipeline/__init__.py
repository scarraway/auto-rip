"""Core planning, formatting, and orchestration pipeline."""
from .events import (
    ConsoleProgressObserver,
    DiscReadError,
    LogMessageEvent,
    NullProgressObserver,
    PipelineEvent,
    PipelineStage,
    ProgressObserver,
    RipProgressEvent,
    StageChangedEvent,
    TrackStatusEvent,
)
from .formatter import format_rename_proposals, format_rip_plan_table
from .planner import build_rip_plan, compute_min_duration_sec, pair_source_and_catalog_tracks
from .runner import PreparedSession, RipPipeline, UnmatchedDiscError

__all__ = [
    "ConsoleProgressObserver",
    "DiscReadError",
    "LogMessageEvent",
    "NullProgressObserver",
    "PipelineEvent",
    "PipelineStage",
    "PreparedSession",
    "ProgressObserver",
    "RipPipeline",
    "RipProgressEvent",
    "StageChangedEvent",
    "TrackStatusEvent",
    "UnmatchedDiscError",
    "build_rip_plan",
    "compute_min_duration_sec",
    "format_rename_proposals",
    "format_rip_plan_table",
    "pair_source_and_catalog_tracks",
]
