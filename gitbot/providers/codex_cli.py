import json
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


class CodexCLIProvider(Provider):
    """Use the Codex CLI's existing ChatGPT login, with any available Codex model.
    Reuses a single persistent session across requests and models."""

    name = "codex-cli"
    display_name = "Codex"

    def list_models(self) -> list[dict[str, str]]:
        cache_path = Path.home() / ".codex" / "models_cache.json"
        models: list[dict[str, str]] = []
        seen: set[str] = set()
        if cache_path.is_file():
            try:
                data = json.loads(cache_path.read_text())
                raw_models = data.get("models", []) if isinstance(data, dict) else data
                for entry in raw_models if isinstance(raw_models, list) else []:
                    if not isinstance(entry, dict):
                        continue
                    if entry.get("visibility") == "hide":
                        continue
                    slug = entry.get("slug") or entry.get("id")
                    if isinstance(slug, str) and slug and slug not in seen:
                        seen.add(slug)
                        name = entry.get("display_name") or entry.get("name") or slug
                        models.append({"id": slug, "name": str(name)})
            except (OSError, json.JSONDecodeError):
                pass
        return models

    def check_status(self) -> dict:
        try:
            binary = find_binary("codex")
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
            status = run_cli([binary, "login", "status"], cwd=str(get_session_dir()), timeout=AUTH_TIMEOUT_SECONDS)
            combined = (status.stdout + " " + status.stderr).strip()
            ok = status.returncode == 0 and "chatgpt" in combined.lower()
            detail = combined if combined else ("Signed in" if ok else "Not signed in — run `codex login`")
            return {
                "id": self.name,
                "display_name": self.display_name,
                "installed": True,
                "binary": binary,
                "authenticated": ok,
                "status_detail": detail,
            }
        except ProviderError as exc:
            return {
                "id": self.name,
                "display_name": self.display_name,
                "installed": True,
                "binary": binary,
                "authenticated": False,
                "status_detail": f"Auth check failed: {exc}",
            }

    def generate_commit_message(self, prompt: str, model: str) -> str:
        binary = find_binary("codex")
        cwd = str(get_session_dir())
        status = run_cli([binary, "login", "status"], cwd=cwd, timeout=AUTH_TIMEOUT_SECONDS)
        if status.returncode != 0 or "chatgpt" not in (status.stdout + status.stderr).lower():
            raise ProviderError("Codex is not signed in with ChatGPT — run `codex login`")
        output_file = Path(cwd) / "message.txt"
        output_file.unlink(missing_ok=True)

        session_active = bool(get_session_id(self.name))
        result = None
        if session_active:
            result = run_cli(
                [binary, "exec", "--model", model, "--sandbox", "read-only",
                 "--ignore-user-config", "--skip-git-repo-check",
                 "-c", 'approval_policy="never"', "--color", "never",
                 "--output-last-message", str(output_file),
                 "resume", "--last", "-"],
                prompt="Respond only to the supplied text. Do not use tools.\n\n" + prompt,
                cwd=cwd,
            )
            if result.returncode != 0:
                clear_session_id(self.name)
                session_active = False

        if not session_active:
            result = run_cli(
                [binary, "exec", "--model", model, "--sandbox", "read-only",
                 "--ignore-user-config", "--skip-git-repo-check",
                 "-c", 'approval_policy="never"', "--color", "never",
                 "--output-last-message", str(output_file), "-"],
                prompt="Respond only to the supplied text. Do not use tools.\n\n" + prompt,
                cwd=cwd,
            )
            if result.returncode == 0:
                save_session_id(self.name, "active")

        require_success(result, "codex exec")


        try:
            output = output_file.read_text().strip()
        except OSError as exc:
            raise ProviderError("codex exec did not write a final response") from exc
        if not output:
            raise ProviderError("codex exec returned empty output")
        return output

