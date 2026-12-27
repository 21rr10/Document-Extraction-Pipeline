"""Optional Google Drive backup adapter stub (5 TB AI Pro storage target)."""

from __future__ import annotations

from dataclasses import dataclass

from docpipe.domain.models import ArtifactRef


@dataclass(frozen=True)
class DriveSyncConfig:
    """Configuration for optional Google Drive backup synchronization."""

    enabled: bool = False
    folder_id: str | None = None


class GoogleDriveSyncStub:
    """No-op backup adapter keeping the storage sync boundary pluggable.

    Replace with an authenticated Drive v3 client when remote backup is enabled.
    """

    def __init__(self, config: DriveSyncConfig | None = None) -> None:
        self._config = config or DriveSyncConfig()

    @property
    def enabled(self) -> bool:
        return self._config.enabled

    def sync_artifact(self, artifact: ArtifactRef) -> str | None:
        """Return remote Drive URI when enabled, or None when running locally."""
        if not self._config.enabled:
            return None
        return f"gdrive://{self._config.folder_id or 'root'}/{artifact.sha256}"
