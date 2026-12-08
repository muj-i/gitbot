import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from gitbot.providers import get_provider, ProviderError
from gitbot.providers import cli_support, claude_cli, codex_cli, copilot_cli, gemini_cli


def result(stdout="", stderr="", code=0):
    return subprocess.CompletedProcess([], code, stdout, stderr)


class ProviderTests(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp_dir.cleanup)
        self.session_dir = Path(self.tmp_dir.name) / "session"
        self.session_dir.mkdir(parents=True, exist_ok=True)
        self.sessions_file = Path(self.tmp_dir.name) / "sessions.json"
        for mod in (cli_support, claude_cli, codex_cli, gemini_cli):
            p_dir = patch.object(mod, "get_session_dir", return_value=self.session_dir)
            self.addCleanup(p_dir.stop)
            p_dir.start()
        p_file = patch.object(cli_support, "_sessions_file", return_value=self.sessions_file)
        self.addCleanup(p_file.stop)
        p_file.start()


    def test_api_key_environment_does_not_override_signed_in_accounts(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": "dummy", "OPENAI_API_KEY": "dummy",
                                    "GEMINI_API_KEY": "dummy", "CODEX_HOME": "/account"}):
            env = cli_support.subscription_env()
        self.assertNotIn("ANTHROPIC_API_KEY", env)
        self.assertNotIn("OPENAI_API_KEY", env)
        self.assertNotIn("GEMINI_API_KEY", env)
        self.assertEqual(env["CODEX_HOME"], "/account")

    def test_antigravity_discovered_outside_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / ".gemini/bin/agy"
            binary.parent.mkdir(parents=True)
            binary.write_text("test")
            binary.chmod(0o755)
            with patch.object(cli_support.shutil, "which", return_value=None), \
                    patch.object(cli_support.Path, "home", return_value=Path(tmp)):
                self.assertEqual(cli_support.find_binary("agy"), str(binary))

    def test_codex_discovered_in_vscode_extension_without_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary = Path(tmp) / ".vscode/extensions/openai.chatgpt-26.1007/bin/macos-aarch64/codex"
            binary.parent.mkdir(parents=True)
            binary.write_text("test")
            binary.chmod(0o755)
            with patch.object(cli_support.shutil, "which", return_value=None), \
                    patch.object(cli_support.Path, "home", return_value=Path(tmp)), \
                    patch.object(cli_support.platform, "machine", return_value="arm64"), \
                    patch.object(cli_support.os, "access", side_effect=lambda p, _: p == binary):
                self.assertEqual(cli_support.find_binary("codex"), str(binary))

    def test_process_timeouts_and_launch_errors_become_provider_errors(self):
        for error in [subprocess.TimeoutExpired("codex", 1), FileNotFoundError("missing")]:
            with self.subTest(error=type(error).__name__), \
                    patch.object(cli_support.subprocess, "run", side_effect=error):
                with self.assertRaises(ProviderError):
                    cli_support.run_cli(["codex"], cwd="/tmp")

    def test_claude_checks_subscription_and_disables_tools(self):
        auth = result(json.dumps({"loggedIn": True, "authMethod": "claude.ai"}))
        with patch.object(claude_cli, "find_binary", return_value="claude"), \
                patch.object(claude_cli, "run_cli", side_effect=[auth, result("fix: correct login")]) as run:
            self.assertEqual(get_provider("claude-cli").generate_commit_message("prompt", "sonnet"),
                             "fix: correct login")
        args = run.call_args_list[1].args[0]
        self.assertEqual(args[args.index("--tools") + 1], "")

    def test_claude_reuses_session_across_models(self):
        auth = result(json.dumps({"loggedIn": True, "authMethod": "claude.ai"}))
        with patch.object(claude_cli, "find_binary", return_value="claude"), \
                patch.object(claude_cli, "run_cli", side_effect=[
                    auth, result("feat: first commit"),
                    auth, result("docs: second commit"),
                ]) as run:
            provider = get_provider("claude-cli")
            msg1 = provider.generate_commit_message("prompt 1", "haiku")
            self.assertEqual(msg1, "feat: first commit")
            first_args = run.call_args_list[1].args[0]
            self.assertIn("--session-id", first_args)
            session_id = first_args[first_args.index("--session-id") + 1]

            msg2 = provider.generate_commit_message("prompt 2", "sonnet")
            self.assertEqual(msg2, "docs: second commit")
            second_args = run.call_args_list[3].args[0]
            self.assertIn("--resume", second_args)
            self.assertEqual(second_args[second_args.index("--resume") + 1], session_id)
            self.assertEqual(second_args[second_args.index("--model") + 1], "sonnet")

    def test_claude_api_login_is_not_used_for_subscription_fallback(self):
        auth = result(json.dumps({"loggedIn": True, "authMethod": "api_key"}))
        with patch.object(claude_cli, "find_binary", return_value="claude"), \
                patch.object(claude_cli, "run_cli", return_value=auth) as run:
            with self.assertRaises(ProviderError):
                get_provider("claude-cli").generate_commit_message("prompt", "sonnet")
        self.assertEqual(run.call_count, 1)

    def test_codex_reads_final_response_file_instead_of_progress_output(self):
        def run(args, **kwargs):
            if args[1] == "login":
                return result(stderr="Logged in using ChatGPT")
            self.assertIn("read-only", args)
            self.assertIn("--ignore-user-config", args)
            Path(args[args.index("--output-last-message") + 1]).write_text("feat: add login")
            return result("progress and diagnostics, not the commit message")
        with patch.object(codex_cli, "find_binary", return_value="codex"), \
                patch.object(codex_cli, "run_cli", side_effect=run):
            self.assertEqual(get_provider("codex-cli").generate_commit_message("prompt", "gpt-6.1-sol"),
                             "feat: add login")

    def test_codex_reuses_session_across_models(self):
        def run(args, **kwargs):
            if args[1] == "login":
                return result(stderr="Logged in using ChatGPT")
            output_file = Path(args[args.index("--output-last-message") + 1])
            output_file.write_text("chore: done")
            return result()
        with patch.object(codex_cli, "find_binary", return_value="codex"), \
                patch.object(codex_cli, "run_cli", side_effect=run) as mock_run:
            provider = get_provider("codex-cli")
            provider.generate_commit_message("p1", "gpt-6.1-sol")
            first_exec_args = mock_run.call_args_list[1].args[0]
            self.assertNotIn("resume", first_exec_args)

            provider.generate_commit_message("p2", "gpt-6.1-sol")
            second_exec_args = mock_run.call_args_list[3].args[0]
            self.assertIn("resume", second_exec_args)
            self.assertIn("--last", second_exec_args)

    def test_codex_api_key_login_is_not_used(self):
        with patch.object(codex_cli, "find_binary", return_value="codex"), \
                patch.object(codex_cli, "run_cli", return_value=result(stderr="Logged in using an API key")):
            with self.assertRaises(ProviderError):
                get_provider("codex-cli").generate_commit_message("prompt", "gpt-6.1-sol")

    def test_gemini_uses_antigravity_json_response(self):
        with patch.object(gemini_cli, "find_binary", return_value="agy"), \
                patch.object(gemini_cli, "run_cli", return_value=result(json.dumps({
                    "status": "SUCCESS", "response": "chore: update settings",
                }))) as run:
            self.assertEqual(get_provider("gemini-cli").generate_commit_message("prompt", "flash"),
                             "chore: update settings")
        self.assertIn("prompt", run.call_args.args[0][2])
        self.assertIn("--sandbox", run.call_args.args[0])

    def test_gemini_reuses_conversation_across_models(self):
        with patch.object(gemini_cli, "find_binary", return_value="agy"), \
                patch.object(gemini_cli, "run_cli", side_effect=[
                    result(json.dumps({"status": "SUCCESS", "response": "feat: one", "conversation_id": "conv-42"})),
                    result(json.dumps({"status": "SUCCESS", "response": "fix: two", "conversation_id": "conv-42"})),
                ]) as run:
            provider = get_provider("gemini-cli")
            provider.generate_commit_message("p1", "flash")
            first_args = run.call_args_list[0].args[0]
            self.assertNotIn("--conversation", first_args)

            provider.generate_commit_message("p2", "pro")
            second_args = run.call_args_list[1].args[0]
            self.assertIn("--conversation", second_args)
            self.assertEqual(second_args[second_args.index("--conversation") + 1], "conv-42")
            self.assertEqual(second_args[second_args.index("--model") + 1], "pro")

    def test_gemini_rejects_authentication_errors_empty_output_and_invalid_json(self):
        for output in ['{"status":"ERROR","response":""}',
                       '{"status":"SUCCESS","response":""}', '{"status":"WAITING"}',
                       "not json", "[]"]:
            with self.subTest(output=output), \
                    patch.object(gemini_cli, "find_binary", return_value="agy"), \
                    patch.object(gemini_cli, "run_cli", return_value=result(output)):
                with self.assertRaises(ProviderError):
                    get_provider("antigravity-cli").generate_commit_message("prompt", "flash")

    def test_agy_models_parser_strips_spinner_and_parses_pairs(self):
        raw = "\r⠋ Fetching available models...\rgemini-4-neon-medium\tGemini 4 Neon (Medium)\nclaude-sonnet-5-5-low  Claude Sonnet 5.5 (Low)\n"
        parsed = gemini_cli._parse_agy_models(raw)
        self.assertEqual(parsed, [
            {"id": "gemini-4-neon-medium", "name": "Gemini 4 Neon (Medium)"},
            {"id": "claude-sonnet-5-5-low", "name": "Claude Sonnet 5.5 (Low)"},
        ])

    def test_copilot_runs_silent_prompt_and_parses_help_models(self):
        with patch.object(copilot_cli, "find_binary", return_value="copilot"), \
                patch.object(copilot_cli, "run_cli", return_value=result("feat: add copilot")) as run:
            self.assertEqual(
                get_provider("copilot-cli").generate_commit_message("prompt", "gpt-5"),
                "feat: add copilot",
            )
        args = run.call_args.args[0]
        self.assertIn("--silent", args)
        self.assertEqual(args[args.index("--model") + 1], "gpt-5")

        help_out = '  --model <model>  Set model (choices: "gpt-5", "claude-sonnet-4.5")'
        self.assertEqual(copilot_cli._parse_copilot_models(help_out), [
            {"id": "gpt-5", "name": "gpt-5"},
            {"id": "claude-sonnet-4.5", "name": "claude-sonnet-4.5"},
        ])


if __name__ == "__main__":
    unittest.main()

