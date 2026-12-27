"""Common ChatGPT provider interface (Web/Playwright, OpenAI API, Mock)."""
from __future__ import annotations

from abc import ABC, abstractmethod
from pathlib import Path


class ProviderError(Exception):
    """Generic, retryable failure."""


class PolicyRefusalError(ProviderError):
    """Non-retryable content/safety policy refusal."""


class RateLimitError(ProviderError):
    """Account hit a usage/rate limit → switch account or wait."""

    def __init__(self, message: str = "", retry_after_sec: int | None = None):
        super().__init__(message)
        self.retry_after_sec = retry_after_sec


class AuthError(ProviderError):
    """Account not logged in / invalid key → disable account, switch."""


class BotCheckError(ProviderError):
    """CAPTCHA / human verification shown → pause queue, user must act. Never bypassed."""


class ChatGPTProvider(ABC):
    name = "base"

    def __init__(self, account: dict | None, settings: dict):
        self.account = account
        self.settings = settings

    @abstractmethod
    async def generate_text(self, system: str, user: str, image_paths: list[str] | None = None) -> str:
        """LLM text completion (used for auto-decoupage and style playbook learning)."""

    @abstractmethod
    async def generate_image(self, prompt: str, ref_paths: list[str], out_path: Path) -> Path:
        """Create ONE image in an independent request/chat, attach refs, save to out_path."""

    async def close(self) -> None:  # optional
        return None
