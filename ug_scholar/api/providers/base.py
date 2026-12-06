from abc import ABC, abstractmethod
import re


class ProviderError(RuntimeError):
    """A provider failure that is safe to report in synchronization logs."""


class ProviderRateLimitError(ProviderError):
    """Raised when a provider asks the caller to retry after a cooldown."""


class ProviderTransientError(ProviderError):
    """Raised for temporary network/provider failures that should be retried."""


class AuthorNotMatchedError(ProviderError):
    """Raised when a local profile cannot be matched without ambiguity."""


def safe_provider_error(error):
    """Remove API credentials from provider exceptions before persistence."""

    message = str(error)
    return re.sub(
        r"(?i)([?&](?:api[_-]?key|access[_-]?token|token)=)[^&\s]+",
        r"\1<redacted>",
        message,
    )


class PublicationProvider(ABC):
    name: str

    @abstractmethod
    def fetch_author(self, profile) -> dict:
        """Return normalized ``author_data`` and ``author_articles`` dictionaries."""
