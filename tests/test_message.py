import contextlib
import io
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from gitbot import config, message
from gitbot.providers import ProviderError


class MessageActiveModelTests(unittest.TestCase):
    def setUp(self):
        self.cfg = dict(config.DEFAULTS)
        self.cfg["provider_models"] = dict(config.DEFAULT_PROVIDER_MODELS)
        self.enterContext(patch.multiple(
            message.git_ops, staged_numstat=Mock(return_value=(1, 10)),
            staged_diff=Mock(return_value="+new content"), recent_subjects=Mock(return_value=[]),
            staged_files=Mock(return_value=["file.py"]),
        ))
        self.enterContext(patch.object(message, "spin", side_effect=lambda *_: contextlib.nullcontext()))
        self.enterContext(contextlib.redirect_stdout(io.StringIO()))

    def providers(self, outputs):
        providers = {name: SimpleNamespace(generate_commit_message=Mock(side_effect=values))
                     for name, values in outputs.items()}
        resolver = self.enterContext(patch.object(message, "get_provider", side_effect=providers.__getitem__))
        return providers, resolver

    def test_active_model_success(self):
        providers, resolver = self.providers({"claude-cli": ["feat: add login"]})
        self.assertEqual(message.generate("repo", self.cfg), ("feat: add login", "claude-cli / sonnet"))
        resolver.assert_called_once_with("claude-cli")
        self.assertEqual(providers["claude-cli"].generate_commit_message.call_args.args[1], "sonnet")

    def test_active_model_failure_raises_exact_error_without_fallback(self):
        providers, resolver = self.providers({
            "claude-cli": [ProviderError("quota exhausted: limit reached")],
            "codex-cli": ["fix: should never be called"],
        })
        with self.assertRaises(ProviderError) as ctx:
            message.generate("repo", self.cfg)
        self.assertIn("claude-cli / sonnet failed", str(ctx.exception))
        self.assertIn("quota exhausted: limit reached", str(ctx.exception))
        resolver.assert_called_once_with("claude-cli")
        self.assertEqual(providers["codex-cli"].generate_commit_message.call_count, 0)

    def test_invalid_response_retries_same_model_then_raises_exact_error(self):
        providers, resolver = self.providers({
            "claude-cli": ["explanation", "still explanation"],
        })
        with self.assertRaises(ProviderError) as ctx:
            message.generate("repo", self.cfg)
        self.assertIn("Conventional Commits", str(ctx.exception))
        self.assertIn("still explanation", str(ctx.exception))
        resolver.assert_called_once_with("claude-cli")
        self.assertEqual(providers["claude-cli"].generate_commit_message.call_count, 2)

    def test_generate_or_fallback_surfaces_exact_error_string(self):
        self.providers({"claude-cli": [ProviderError("claude -p exited 1: OAuth token expired")]})
        _, label, error = message.generate_or_fallback("repo", self.cfg)
        self.assertEqual(label, "fallback")
        self.assertIn("OAuth token expired", error)

    def test_model_override_applies_to_active_provider(self):
        self.cfg.update(provider="codex-cli", active_model="gpt-6.2-sol", model_override="gpt-6-sol")
        providers, _ = self.providers({"codex-cli": ["chore: update configuration"]})
        self.assertEqual(message.generate("repo", self.cfg)[1], "codex-cli / gpt-6-sol")
        self.assertEqual(providers["codex-cli"].generate_commit_message.call_args.args[1], "gpt-6-sol")

    def test_legacy_gemini_alias_resolves_to_antigravity(self):
        self.cfg.update(provider="gemini-cli", active_model="gemini-4-neon-medium")
        providers, resolver = self.providers({"antigravity-cli": ["feat: add widget"]})
        self.assertEqual(message.generate("repo", self.cfg), ("feat: add widget", "antigravity-cli / gemini-4-neon-medium"))
        resolver.assert_called_once_with("antigravity-cli")

    def test_copilot_active_provider(self):
        self.cfg.update(provider="copilot-cli", active_model="gpt-5")
        providers, resolver = self.providers({"copilot-cli": ["fix: resolve crash"]})
        self.assertEqual(message.generate("repo", self.cfg), ("fix: resolve crash", "copilot-cli / gpt-5"))
        resolver.assert_called_once_with("copilot-cli")

    def test_grouping_uses_active_model_only_and_raises_on_error(self):
        self.providers({"claude-cli": [ProviderError("rate limited")]})
        with patch.object(message.git_ops, "dirty_files", return_value=["a.py", "b.py"]), \
                patch.object(message.git_ops, "run", return_value="diff"):
            with self.assertRaises(ProviderError) as ctx:
                message.group_changes("repo", self.cfg)
        self.assertIn("rate limited", str(ctx.exception))

    def test_grouping_parses_groups_from_active_model(self):
        self.providers({"claude-cli": ['[{"title":"update one","files":["a.py"]}]']})
        with patch.object(message.git_ops, "dirty_files", return_value=["a.py", "b.py"]), \
                patch.object(message.git_ops, "run", return_value="diff"):
            self.assertEqual(message.group_changes("repo", self.cfg), [
                {"title": "update one", "files": ["a.py"]},
                {"title": "update remaining files", "files": ["b.py"]},
            ])


if __name__ == "__main__":
    unittest.main()
