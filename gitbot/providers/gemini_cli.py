import json
import re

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

ANSI_RE = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _parse_agy_models(output: str) -> list[dict[str, str]]:
    models: list[dict[str, str]] = []
    seen: set[str] = set()
    cleaned = ANSI_RE.sub("", output)
    for raw_line in cleaned.splitlines():
        # Strip carriage-return spinner frames on the same line
        line = raw_line.split("\r")[-1].strip()
        if not line or line.startswith("Fetching "):
            continue
        parts = re.split(r"\t+|\s{2,}", line, maxsplit=1)
        model_id = parts[0].strip()
        if not model_id or " " in model_id or model_id in seen:
            continue
        seen.add(model_id)
        label = parts[1].strip() if len(parts) > 1 and parts[1].strip() else model_id
        models.append({"id": model_id, "name": label})
    return models


class AntigravityCLIProvider(Provider):
    """Use Antigravity's supported CLI (`agy`) and cached login.
    Reuses a single persistent conversation across requests and models."""

    name = "antigravity-cli"
    display_name = "Antigravity"

    def list_models(self) -> list[dict[str, str]]:
        try:
            binary = find_binary("agy")
            result = run_cli([binary, "models"], cwd=str(get_session_dir()), timeout=AUTH_TIMEOUT_SECONDS)
            if result.returncode == 0:
                return _parse_agy_models(result.stdout)
        except ProviderError:
            pass
        return []

    def inspect(self) -> dict:
        """Avoid calling `agy models` twice when fetching status + models."""
        try:
            binary = find_binary("agy")
        except ProviderError as exc:
            return {
                "id": self.name,
                "display_name": self.display_name,
                "installed": False,
                "binary": None,
                "authenticated": False,
                "status_detail": str(exc),
                "models": [],
            }
        try:
            result = run_cli([binary, "models"], cwd=str(get_session_dir()), timeout=AUTH_TIMEOUT_SECONDS)
            if result.returncode == 0:
                models = _parse_agy_models(result.stdout)
                return {
                    "id": self.name,
                    "display_name": self.display_name,
                    "installed": True,
                    "binary": binary,
                    "authenticated": bool(models),
                    "status_detail": f"Ready ({len(models)} models available)" if models else "Signed in (no models returned)",
                    "models": models,
                }
            detail = (result.stderr.strip() or result.stdout.strip())[:300] or "Not authenticated"
            return {
                "id": self.name,
                "display_name": self.display_name,
                "installed": True,
                "binary": binary,
                "authenticated": False,
                "status_detail": detail,
                "models": [],
            }
        except ProviderError as exc:
            return {
                "id": self.name,
                "display_name": self.display_name,
                "installed": True,
                "binary": binary,
                "authenticated": False,
                "status_detail": str(exc),
                "models": [],
            }

    def check_status(self) -> dict:
        info = self.inspect()
        info.pop("models", None)
        return info

    def generate_commit_message(self, prompt: str, model: str) -> str:
        binary = find_binary("agy")
        cwd = str(get_session_dir())
        session_id = get_session_id(self.name)
        result = None
        if session_id:
            result = run_cli(
                [binary, "--print", "Respond only to the supplied text. Do not use tools.\n\n" + prompt,
                 "--conversation", session_id,
                 "--model", model, "--output-format", "json", "--mode", "plan",
                 "--sandbox", "--disable-slash-commands", "--print-timeout", "240s"],
                cwd=cwd,
            )
            if result.returncode != 0:
                clear_session_id(self.name)
                session_id = None

        if not session_id:
            result = run_cli(
                [binary, "--print", "Respond only to the supplied text. Do not use tools.\n\n" + prompt,
                 "--model", model, "--output-format", "json", "--mode", "plan",
                 "--sandbox", "--disable-slash-commands", "--print-timeout", "240s"],
                cwd=cwd,
            )

        require_success(result, "agy --print")

        try:
            payload = json.loads(result.stdout)
        except json.JSONDecodeError as exc:
            detail = (result.stderr.strip() or result.stdout.strip())[:1000]
            raise ProviderError(f"Antigravity returned invalid JSON: {detail}") from exc
        if not isinstance(payload, dict) or payload.get("status") != "SUCCESS":
            err_detail = ""
            if isinstance(payload, dict):
                err_detail = str(payload.get("error") or payload.get("message") or payload.get("status") or "")
            if not err_detail:
                err_detail = result.stderr.strip()
            suffix = f": {err_detail}" if err_detail else "; check login and model access"
            raise ProviderError(f"Antigravity did not complete the request{suffix}")

        new_conv = payload.get("conversation_id") or payload.get("session_id")
        if new_conv:
            save_session_id(self.name, str(new_conv))

        output = payload.get("response")
        if not isinstance(output, str) or not output.strip():
            raise ProviderError("Antigravity returned empty output")
        return output.strip()


# Backwards-compatible alias for older imports/tests
GeminiCLIProvider = AntigravityCLIProvider

