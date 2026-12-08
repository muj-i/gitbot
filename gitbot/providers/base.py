from abc import ABC, abstractmethod


class ProviderError(RuntimeError):
    pass


class Provider(ABC):
    """One AI backend able to turn a prompt into a commit message.

    Implementations must be side-effect free: read the prompt, return raw
    model text. Model selection, prompt construction, and validation live
    outside the provider.
    """

    name = "base"
    display_name = "Base"

    @abstractmethod
    def generate_commit_message(self, prompt: str, model: str) -> str:
        """Return the raw model output for the given prompt."""

    def list_models(self) -> list[dict[str, str]]:
        """Return available models as [{"id": ..., "name": ...}, ...]."""
        return []

    def check_status(self) -> dict:
        """Return installation and auth status for this provider."""
        return {
            "id": self.name,
            "display_name": self.display_name,
            "installed": False,
            "binary": None,
            "authenticated": False,
            "status_detail": "status check not implemented",
        }

    def inspect(self) -> dict:
        """Return status + available models in a single pass."""
        info = self.check_status()
        info["models"] = self.list_models()
        return info
