"""Turn a fixed Git snapshot into analyzable repository file records."""

from collections import Counter

from repoevidence.domain.models import RepositoryFile, RepositorySnapshot, SnapshotManifest
from repoevidence.infrastructure.git_client import GitClient
from repoevidence.services.file_classifier import FileClassifier
from repoevidence.services.file_scan_policy import FileScanPolicy


class RepositoryFileScanner:
    """Coordinate Git file discovery, eligibility checks and classification."""

    def __init__(
        self,
        git_client: GitClient,
        policy: FileScanPolicy | None = None,
        classifier: FileClassifier | None = None,
    ) -> None:
        self.git_client = git_client
        self.policy = policy or FileScanPolicy()
        self.classifier = classifier or FileClassifier()

    def scan(self, snapshot: RepositorySnapshot) -> SnapshotManifest:
        root = snapshot.local_path.resolve(strict=True)
        actual_sha = self.git_client.run(["rev-parse", "HEAD"], cwd=root)
        if actual_sha != snapshot.resolved_commit_sha:
            raise ValueError("Snapshot HEAD does not match resolved_commit_sha")

        paths = self.git_client.list_tracked_files(root)
        files: list[RepositoryFile] = []
        skipped: Counter[str] = Counter()

        for relative_path in paths:
            if relative_path.is_absolute() or ".." in relative_path.parts:
                skipped["unsafe_path"] += 1
                continue

            full_path = root / relative_path
            try:
                # Never index linked content outside the checked-out snapshot.
                if full_path.is_symlink():
                    skipped["symlink"] += 1
                    continue
                if not full_path.resolve().is_relative_to(root):
                    skipped["unsafe_path"] += 1
                    continue
                if not full_path.is_file():
                    skipped["missing_or_special"] += 1
                    continue

                size_bytes = full_path.stat().st_size
                reason = self.policy.exclusion_reason(relative_path, size_bytes)
                if reason is not None:
                    skipped[reason] += 1
                    continue

                tags = self.classifier.identify_tags(full_path)
                if "file" not in tags or "text" not in tags:
                    skipped["non_text_or_special"] += 1
                    continue

                # A known suffix may be labeled text without content sampling.
                # A bounded NUL check also rejects many mislabeled binary files.
                with full_path.open("rb") as stream:
                    if b"\0" in stream.read(8192):
                        skipped["binary_content"] += 1
                        continue

                language = self.classifier.detect_language(tags)
                files.append(
                    RepositoryFile(
                        relative_path=relative_path,
                        kind=self.classifier.classify_kind(relative_path, language),
                        language=language,
                        size_bytes=size_bytes,
                    )
                )
            except OSError:
                skipped["unreadable"] += 1

        files.sort(key=lambda file: file.relative_path.as_posix())
        return SnapshotManifest(
            snapshot_id=snapshot.snapshot_id,
            resolved_commit_sha=snapshot.resolved_commit_sha,
            tracked_file_count=len(paths),
            files=files,
            skipped_by_reason=dict(sorted(skipped.items())),
        )
