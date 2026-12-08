import re

from .base import Provider, ProviderError
from .cli_support import (
    AUTH_TIMEOUT_SECONDS,
    find_binary,
    get_session_dir,
    require_success,
    run_cli,
)

CHOICES_RE = re.compile(r"--model\b.*?\(choices:\s*([^)]+)\)", re.DOTALL | re.IGNORECASE)
QUOTED_RE = re.compile(r'"([^"]+)"|\'([^\']+)\'')


def _parse_copilot_models(help_text: str) -> list[dict[str, str]]:
    match = CHOICES_RE.search(help_text)
    if not match:
        return []
    models: list[dict[str, str]] = []
    seen: set[str] = set()
    for m in QUOTED_RE.finditer(match.group(1)):
        model_id = (m.group(1) or m.group(2) or "").strip()
        if model_id and model_id not in seen:
            seen.add(model_id)
            models.append({"id": model_id, "name": model_id})
    return models


class CopilotCLIProvider(Provider):
    """Generates messages with GitHub Copilot CLI (`copilot -p`) using the
    signed-in GitHub Copilot subscription."""

    name = "copilot-cli"
    display_name = "GitHub Copilot"
    binary = "copilot"

    def list_models(self) -> list[dict[str, str]]:
        try:
            binary = find_binary(self.binary)
            result = run_cli([binary, "--help"], cwd=str(get_session_dir()), timeout=AUTH_TIMEOUT_SECONDS)
            if result.returncode == 0:
                return _parse_copilot_models(result.stdout + "\n" + result.stderr)
        except ProviderError:
            pass
        return []

    def check_status(self) -> dict:
        try:
            binary = find_binary(self.binary)
        except ProviderError:
            return {
                "id": self.name,
                "display_name": self.display_name,
                "installed": False,
                "binary": None,
                "authenticated": False,
                "status_detail": "copilot CLI not found — install via `brew install copilot-cli` or `npm i -g @github/copilot`",
            }
        try:
            result = run_cli([binary, "--version"], cwd=str(get_session_dir()), timeout=AUTH_TIMEOUT_SECONDS)
            ok = result.returncode == 0
            version = (result.stdout.strip() or result.stderr.strip()).splitlines()[0] if (result.stdout.strip() or result.stderr.strip()) else ""
            detail = f"Installed ({version})" if ok and version else ("Installed" if ok else "CLI returned error")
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
                "status_detail": str(exc),
            }

    def generate_commit_message(self, prompt: str, model: str) -> str:
        try:
            binary = find_binary(self.binary)
        except ProviderError as exc:
            raise ProviderError(
                "GitHub Copilot CLI (`copilot`) not found — install via `brew install copilot-cli` or `npm i -g @github/copilot` and sign in"
            ) from exc

        cwd = str(get_session_dir())
        args = [
            binary,
            "-p",
            "Respond only to the supplied text. Do not use tools.\n\n" + prompt,
            "--silent",
        ]
        if model:
            args.extend(["--model", model])

        result = run_cli(args, cwd=cwd)
        require_success(result, "copilot -p")

        output = result.stdout.strip()
        if not output:
            raise ProviderError("copilot -p returned empty output")
        return output
