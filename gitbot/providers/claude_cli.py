import json
import uuid
from pathlib import Path

from .base import Provider, ProviderError
from .cli_support import (
    AUTH_TIMEOUT_SECONDS,
    clear_session_id,
    find_binary,
    get_session_dir,
    get_session_id,
    require_success,
    run_cli,
    save_session_id,
)

DEFAULT_CLAUDE_MODELS = [
    {"id": "sonnet", "name": "Claude Sonnet (latest alias)"},
    {"id": "opus", "name": "Claude Opus (latest alias)"},
    {"id": "haiku", "name": "Claude Haiku (latest alias)"},
]


class ClaudeCLIProvider(Provider):
    """Generates messages with `claude -p` — headless Claude Code using the
    logged-in subscription (no API key billing). Reuses a single persistent
    session across all models."""

    name = "claude-cli"
    display_name = "Claude"
    binary = "claude"

    def list_models(self) -> list[dict[str, str]]:
        catalog_dir = Path.home() / ".claude" / "cache" / "model-catalog"
        models: list[dict[str, str]] = []
        seen: set[str] = set()
        if catalog_dir.is_dir():
            files = sorted(catalog_dir.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            for path in files:
                try:
                    data = json.loads(path.read_text())
                    raw_models = data.get("catalog", {}).get("config", {}).get("models", [])
                    for entry in raw_models if isinstance(raw_models, list) else []:
                        model_id = entry.get("id")
                        if isinstance(model_id, str) and model_id and model_id not in seen:
                            seen.add(model_id)
                            label = entry.get("name") or model_id
                            models.append({"id": model_id, "name": str(label)})
                except (OSError, json.JSONDecodeError, AttributeError):
                    continue
                if models:
                    break
        for alias in DEFAULT_CLAUDE_MODELS:
            if alias["id"] not in seen:
                seen.add(alias["id"])
                models.append(dict(alias))
        return models

    def check_status(self) -> dict:
        try:
            binary = find_binary(self.binary)
        except ProviderError as exc:
            return {
                "id": self.name,
                "display_name": self.display_name,
                "installed": False,
                "binary": None,
                "authenticated": False,
                "status_detail": str(exc),
            }
        try:
            status = run_cli([binary, "auth", "status"], cwd=str(get_session_dir()), timeout=AUTH_TIMEOUT_SECONDS)
            auth = json.loads(status.stdout)
            ok = (
                status.returncode == 0
                and isinstance(auth, dict)
                and bool(auth.get("loggedIn"))
                and auth.get("authMethod") in ("claude.ai", "oauth_token")
            )
            detail = "Signed in" if ok else "Not signed in — run `claude auth login`"
            if ok and auth.get("email"):
                detail = f"Signed in as {auth['email']}"
            return {
                "id": self.name,
                "display_name": self.display_name,
                "installed": True,
                "binary": binary,
                "authenticated": ok,
                "status_detail": detail,
            }
        except (ProviderError, json.JSONDecodeError) as exc:
            return {
                "id": self.name,
                "display_name": self.display_name,
                "installed": True,
                "binary": binary,
                "authenticated": False,
                "status_detail": f"Auth check failed: {exc}",
            }

    def generate_commit_message(self, prompt: str, model: str) -> str:
        binary = find_binary(self.binary)
        cwd = str(get_session_dir())
        status = run_cli([binary, "auth", "status"], cwd=cwd, timeout=AUTH_TIMEOUT_SECONDS)
        try:
            auth = json.loads(status.stdout)
        except json.JSONDecodeError as exc:
            raise ProviderError("could not check Claude subscription login") from exc
        if (status.returncode != 0 or not isinstance(auth, dict)
                or not auth.get("loggedIn")
                or auth.get("authMethod") not in ("claude.ai", "oauth_token")):
            raise ProviderError("Claude subscription is not signed in — run `claude auth login`")

        session_id = get_session_id(self.name)
        result = None
        if session_id:
            result = run_cli(
                [binary, "-p", "--resume", session_id, "--model", model,
                 "--output-format", "text", "--tools", "", "--safe-mode"],
                prompt=prompt, cwd=cwd,
            )
            if result.returncode != 0:
                clear_session_id(self.name)
                session_id = None

        if not session_id:
            session_id = str(uuid.uuid4())
            result = run_cli(
                [binary, "-p", "--session-id", session_id, "--model", model,
                 "--output-format", "text", "--tools", "", "--safe-mode"],
                prompt=prompt, cwd=cwd,
            )
            if result.returncode == 0:
                save_session_id(self.name, session_id)

        require_success(result, "claude -p")


        output = result.stdout.strip()
        if not output:
            raise ProviderError("claude -p returned empty output")
        return output

