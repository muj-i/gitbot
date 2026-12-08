from concurrent.futures import ThreadPoolExecutor

from .base import Provider, ProviderError
from .claude_cli import ClaudeCLIProvider
from .codex_cli import CodexCLIProvider
from .copilot_cli import CopilotCLIProvider
from .gemini_cli import AntigravityCLIProvider, GeminiCLIProvider

# Canonical ordered list of supported AI clients
PROVIDERS_ORDER = (
    ClaudeCLIProvider.name,
    CodexCLIProvider.name,
    AntigravityCLIProvider.name,
    CopilotCLIProvider.name,
)

_ALIASES: dict[str, str] = {
    "gemini-cli": AntigravityCLIProvider.name,
    "antigravity": AntigravityCLIProvider.name,
    "claude": ClaudeCLIProvider.name,
    "codex": CodexCLIProvider.name,
    "copilot": CopilotCLIProvider.name,
    "github-copilot": CopilotCLIProvider.name,
}

_REGISTRY: dict[str, type[Provider]] = {
    ClaudeCLIProvider.name: ClaudeCLIProvider,
    CodexCLIProvider.name: CodexCLIProvider,
    AntigravityCLIProvider.name: AntigravityCLIProvider,
    CopilotCLIProvider.name: CopilotCLIProvider,
}


def canonical_provider_name(name: str) -> str:
    return _ALIASES.get(name, name)


def get_provider(name: str) -> Provider:
    canonical = canonical_provider_name(name)
    try:
        return _REGISTRY[canonical]()
    except KeyError:
        available = ", ".join(PROVIDERS_ORDER)
        raise ProviderError(f"unknown provider '{name}' (available: {available})") from None


def list_providers_info() -> list[dict]:
    """Inspect all supported clients in parallel: install/auth status and live available models."""
    def _inspect(name: str) -> dict:
        return _REGISTRY[name]().inspect()

    with ThreadPoolExecutor(max_workers=len(PROVIDERS_ORDER)) as pool:
        return list(pool.map(_inspect, PROVIDERS_ORDER))
