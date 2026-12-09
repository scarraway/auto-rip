"""Structured pipeline progress events and observer interfaces."""
from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol, runtime_checkable


class DiscReadError(RuntimeError):
    """Raised when optical disc extraction fails due to drive or medium read errors."""

    def __init__(
        self,
        message: str,
        *,
        failed_track_ids: tuple[str, ...] = (),
        failing_streams: tuple[str, ...] = (),
        error_count: int = 0,
        completed_count: int = 0,
    ) -> None:
        super().__init__(message)
        self.failed_track_ids = failed_track_ids
        self.failing_streams = failing_streams
        self.error_count = error_count
        self.completed_count = completed_count


class PipelineStage(StrEnum):
    """High-level execution stages emitted by RipPipeline."""

    DETECTING_DRIVE = "detecting_drive"
    IDENTIFYING_DISC = "identifying_disc"
    FETCHING_METADATA = "fetching_metadata"
    SCANNING_TRACKS = "scanning_tracks"
    PLANNING = "planning"
    RIPPING = "ripping"
    INGESTING = "ingesting"
    SCANNING_LIBRARY = "scanning_library"
    COMPLETE = "complete"


@dataclass(frozen=True, slots=True)
class StageChangedEvent:
    """Emitted when the pipeline enters a new high-level stage."""

    stage: PipelineStage
    message: str


@dataclass(frozen=True, slots=True)
class LogMessageEvent:
    """Emitted for diagnostic or status log messages."""

    message: str
    level: str = "info"


@dataclass(frozen=True, slots=True)
class RipProgressEvent:
    """Emitted during disc extraction with current/total percentage progress."""

    current_pct: float
    total_pct: float
    task_name: str = ""
    subtask_name: str = ""


@dataclass(frozen=True, slots=True)
class TrackStatusEvent:
    """Emitted when an individual track changes ripping/ingesting state."""

    track_id: str
    status: str
    detail: str = ""


PipelineEvent = StageChangedEvent | LogMessageEvent | RipProgressEvent | TrackStatusEvent


@runtime_checkable
class ProgressObserver(Protocol):
    """Observer receiving structured pipeline events for CLI or TUI rendering."""

    def on_event(self, event: PipelineEvent) -> None: ...


class ConsoleProgressObserver:
    """Default headless CLI observer that prints stage and log messages to stdout."""

    def on_event(self, event: PipelineEvent) -> None:
        if isinstance(event, StageChangedEvent | LogMessageEvent) and event.message:
            print(event.message)


class NullProgressObserver:
    """No-op observer useful for silent tests or non-interactive runs."""

    def on_event(self, event: PipelineEvent) -> None:
        _ = event
