"""Application adapter interface.

An adapter wraps an external local application (today: Ollama; tomorrow:
Kayock Voice, external memory, knowledge management, project tracking, MCP
bridges) behind a small, explicitly-allowlisted surface. Adapters:

* perform **read-only** health checks and discovery;
* expose optional job specs (registered into the engine's allowlist) which
  may declare ``requires_approval`` so a human releases every execution;
* are disabled until a human enables them (Settings page or settings.json);
* never fetch arbitrary URLs — every outbound address is validated against
  loopback hostnames at configuration load time.

This release implements only the interface plus the Ollama adapter; the
planned adapters below are intentionally NOT implemented (see ROADMAP.md):
Kayock Voice, external memory, knowledge management, project tracking, MCP.
"""

from __future__ import annotations

import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any


class AdapterHealth(str, Enum):
    UNCHECKED = "unchecked"
    HEALTHY = "healthy"
    UNREACHABLE = "unreachable"
    DISABLED = "disabled"
    ERROR = "error"


@dataclass
class AdapterStatus:
    health: AdapterHealth = AdapterHealth.UNCHECKED
    detail: dict[str, Any] = field(default_factory=dict)
    checked_at: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "health": self.health.value,
            "detail": self.detail,
            "checked_at": self.checked_at,
        }


class AdapterError(RuntimeError):
    """Clean, user-presentable failure from an adapter operation."""


class ApplicationAdapter(ABC):
    """Base class for local-application adapters."""

    name: str = "abstract"
    title: str = "Abstract adapter"
    description: str = ""

    def __init__(self, settings):
        self.settings = settings
        self._last_status = AdapterStatus()

    # -- introspection ---------------------------------------------------
    def capabilities(self) -> list[dict[str, Any]]:
        """Machine-readable capability entries contributed to the directory."""
        return []

    def status(self) -> AdapterStatus:
        return self._last_status

    def _record(self, status: AdapterStatus) -> AdapterStatus:
        from samwise_companion.db import utcnow_iso

        status.checked_at = utcnow_iso()
        self._last_status = status
        return status

    # -- lifecycle ---------------------------------------------------------
    @abstractmethod
    async def check_health(self) -> AdapterStatus:
        """Bounded, read-only health probe. Must never raise."""

    async def shutdown(self) -> None:
        """Release resources (HTTP clients, sessions)."""

    # -- helpers -------------------------------------------------------------
    @staticmethod
    def _bounded(elapsed_started: float, budget_seconds: float) -> float:
        return round(time.monotonic() - elapsed_started, 3)


class AdapterRegistry:
    def __init__(self) -> None:
        self._adapters: dict[str, ApplicationAdapter] = {}

    def register(self, adapter: ApplicationAdapter) -> None:
        self._adapters[adapter.name] = adapter

    def get(self, name: str) -> ApplicationAdapter | None:
        return self._adapters.get(name)

    def all(self) -> list[ApplicationAdapter]:
        return sorted(self._adapters.values(), key=lambda a: a.name)

    def to_dict(self) -> list[dict[str, Any]]:
        return [
            {
                "name": a.name,
                "title": a.title,
                "description": a.description,
                "capabilities": a.capabilities(),
                "status": a.status().to_dict(),
            }
            for a in self.all()
        ]
