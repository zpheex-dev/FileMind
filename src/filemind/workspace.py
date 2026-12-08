"""Application state published by a completed workspace scan."""
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
import logging
from pathlib import Path

from filemind.activity_log import write_action_log
from filemind.analyzer.metadata import FileMetadata
from filemind.inventory import Inventory, inventory
from filemind.duplicate_detector.detector import DuplicateResult
from filemind.scanner.scanner import ScanIssue


@dataclass
class ScanAttempt:
    root: Path
    started: datetime
    finished: datetime | None = None
    elapsed: float | None = None
    status: str = "Discovering files"
    folders: int = 0
    discovered: int = 0
    processed: int = 0
    discovery_issues: tuple[ScanIssue, ...] = ()
    metadata_issues: tuple[ScanIssue, ...] = ()
    error: str = ""
    log_path: Path | None = None
    log_error: str = ""


@dataclass
class Workspace:
    attempt: ScanAttempt | None = None
    view: Inventory | None = None
    records: list[FileMetadata] = field(default_factory=list)
    generation: int = 0
    duplicates: DuplicateResult | None = None
    failed_scan_root: Path | None = None

    @property
    def root(self):
        return self.view.root if self.view else None

    def begin_scan(self, directory: Path) -> ScanAttempt:
        self.attempt = ScanAttempt(directory, datetime.now().astimezone())
        return self.attempt

    def _publish(self, directory, files, issues):
        records = [item.metadata for item in files]
        self.view = inventory(directory, records, issues)
        self.records = records
        self.generation += 1
        self.duplicates = None

    def accept_duplicates(self, generation, result):
        if self.view is None or generation != self.generation or result.cancelled:
            return False
        self.duplicates = result
        return True

    def finish_attempt(self, attempt, scan, status, *, elapsed, log_directory, files=(), error=""):
        if attempt is not self.attempt or attempt.finished is not None:
            return None
        scan_result = scan.result
        if status == "Completed":
            if scan_result.issues or scan.metadata_issues:
                status = "Completed with warnings"
            self._publish(attempt.root, files, scan_result.issues)
            if self.failed_scan_root == attempt.root:
                self.failed_scan_root = None
        elif status == "Failed":
            self.failed_scan_root = attempt.root
        attempt.status = status
        attempt.error = error
        attempt.finished = datetime.now().astimezone()
        attempt.elapsed = elapsed
        if scan_result is not None:
            attempt.folders = scan_result.directories_scanned
            attempt.discovered = len(scan_result.files)
            attempt.discovery_issues = scan_result.issues
        attempt.processed = scan.metadata_processed
        attempt.metadata_issues = tuple(scan.metadata_issues)
        warnings = [
            {"stage": stage, "path": str(issue.path), "reason": issue.message}
            for stage, issues in (("discovery", attempt.discovery_issues),
                                  ("metadata", attempt.metadata_issues))
            for issue in issues
        ]
        try:
            attempt.log_path = write_action_log(
                log_directory, "scan", scan_root=str(attempt.root),
                status=status, started_at=attempt.started.isoformat(),
                finished_at=attempt.finished.isoformat(), elapsed_seconds=round(attempt.elapsed, 3),
                folders_visited=attempt.folders, files_found=attempt.discovered,
                files_processed=attempt.processed,
                categories=dict(Counter(item.classification.category for item in files)),
                warnings=warnings, error=error,
            )
        except OSError as log_error:
            attempt.log_error = f"Could not save the scan log: {log_error}"
            logging.getLogger(__name__).warning("%s", attempt.log_error)
        return attempt
