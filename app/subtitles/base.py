"""Abstract base interface for Chinese subtitle providers."""

from __future__ import annotations

from abc import ABC, abstractmethod

from app.models import SubtitleCandidate


class SubtitleProvider(ABC):
    name: str = "base"
    display_name: str = "Base"

    @abstractmethod
    def is_configured(self) -> tuple[bool, str]:
        """Return (configured, note) indicating whether this provider can be used."""

    @abstractmethod
    def search(self, code: str) -> list[SubtitleCandidate]:
        """Search Chinese subtitle candidates for a JAV code."""

    @abstractmethod
    def download(self, candidate: SubtitleCandidate) -> tuple[bytes, str]:
        """Download raw bytes and format extension for a chosen candidate."""

    @abstractmethod
    def test_connectivity(self) -> tuple[bool, str]:
        """Run a lightweight connectivity/auth check."""
