import json
from pathlib import Path

from .providers import canonical_provider_name

CONFIG_DIR = Path.home() / ".gitbot"
CONFIG_FILE = CONFIG_DIR / "config.json"

DEFAULT_PROVIDER_MODELS = {
    "claude-cli": "sonnet",
    "codex-cli": "gpt-6.2-sol",
    "antigravity-cli": "gemini-4-neon-medium",
    "copilot-cli": "gpt-5",
}

DEFAULTS = {
    "provider": "claude-cli",
    "active_model": "sonnet",
    "provider_models": dict(DEFAULT_PROVIDER_MODELS),
    "diff_max_chars": 15000,
    "notifications": True,
    "auto_commit": True,
    "daemon_poll_seconds": 15,
    "repos": [],
}


def load() -> dict:
    cfg = dict(DEFAULTS)
    cfg["provider_models"] = dict(DEFAULT_PROVIDER_MODELS)
    if CONFIG_FILE.exists():
        try:
            raw = json.loads(CONFIG_FILE.read_text())
            if isinstance(raw, dict):
                saved_pm = raw.get("provider_models")
                cfg.update(raw)
                merged_pm = dict(DEFAULT_PROVIDER_MODELS)
                if isinstance(saved_pm, dict):
                    merged_pm.update(saved_pm)
                cfg["provider_models"] = merged_pm
                # If migrating from legacy config without active_model, derive it
                if "active_model" not in raw:
                    cfg["active_model"] = resolve_active_model(cfg)
        except (json.JSONDecodeError, OSError):
            pass
    cfg["provider"] = canonical_provider_name(cfg.get("provider", "claude-cli"))
    return cfg


def resolve_active_model(cfg: dict) -> str:
    """Resolve the single active model for the configured provider."""
    if cfg.get("model_override"):
        return str(cfg["model_override"])
    provider = canonical_provider_name(cfg.get("provider", "claude-cli"))
    if cfg.get("active_model"):
        return str(cfg["active_model"])
    pm = cfg.get("provider_models") or {}
    if isinstance(pm, dict) and pm.get(provider):
        return str(pm[provider])
    # Legacy fallbacks for older config files
    if provider == "codex-cli" and cfg.get("codex_model"):
        return str(cfg["codex_model"])
    if provider == "antigravity-cli" and cfg.get("gemini_model"):
        return str(cfg["gemini_model"])
    if provider == "claude-cli" and cfg.get("model_small"):
        return str(cfg["model_small"])
    return DEFAULT_PROVIDER_MODELS.get(provider, "")


def set_active(provider: str, model: str) -> dict:
    """Persist the active provider and model (no fallbacks)."""
    cfg = load()
    canonical = canonical_provider_name(provider)
    cfg["provider"] = canonical
    cfg["active_model"] = model
    pm = dict(cfg.get("provider_models") or {})
    pm[canonical] = model
    cfg["provider_models"] = pm
    cfg.pop("fallback_providers", None)
    save(cfg)
    return cfg


def save(cfg: dict) -> None:
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    tmp = CONFIG_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n")
    tmp.replace(CONFIG_FILE)


def register_repo(path: Path) -> None:
    cfg = load()
    repo = str(Path(path).resolve())
    if repo not in cfg["repos"]:
        cfg["repos"].append(repo)
        save(cfg)


def registered_repos() -> list[Path]:
    return [Path(p) for p in load().get("repos", [])]
