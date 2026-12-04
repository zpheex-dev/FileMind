"""Collect and classify one scan independently of its presentation."""
from collections.abc import Callable
from pathlib import Path
from threading import Event
from time import monotonic

from filemind.analyzer.metadata import analyze_file
from filemind.categorizer.classifier import ClassifiedFile, Classifier
from filemind.scanner.scanner import ScanIssue, ScanProgress, ScanResult, scan_directory


class ScanWorkflow:
    def __init__(self, directory: Path, classifier: Classifier, cancel: Event):
        self.directory = directory
        self.classifier = classifier
        self.cancel = cancel
        self.result: ScanResult | None = None
        self.metadata_processed = 0
        self.metadata_issues: list[ScanIssue] = []

    def collect(self, progress: Callable[[str, int, int, int], None]) -> list[ClassifiedFile] | None:
        last_progress = 0.0

        def discovery(update: ScanProgress):
            nonlocal last_progress
            now = monotonic()
            if now - last_progress >= 0.05:
                progress("Scanning", update.files_found, 0, update.directories_scanned)
                last_progress = now

        scan_result = scan_directory(self.directory, progress_callback=discovery,
                                     cancellation_event=self.cancel)
        self.result = scan_result
        if scan_result.cancelled or self.cancel.is_set():
            return None

        total_files = len(scan_result.files)
        analyses: list[ClassifiedFile] = []
        last_analysis_progress = monotonic()
        progress("Analyzing", 0, total_files, scan_result.directories_scanned)
        for index, file_path in enumerate(scan_result.files, start=1):
            if self.cancel.is_set():
                return None

            metadata = analyze_file(file_path, extract_content=False)
            classification = self.classifier.classify(metadata)
            analyses.append(ClassifiedFile(metadata, classification))
            if metadata.analysis_error:
                self.metadata_issues.append(ScanIssue(file_path, metadata.analysis_error))
            self.metadata_processed = index
            if monotonic() - last_analysis_progress >= 0.05 or index == total_files:
                progress("Analyzing", index, total_files, scan_result.directories_scanned)
                last_analysis_progress = monotonic()

        if self.cancel.is_set():
            return None
        return analyses
