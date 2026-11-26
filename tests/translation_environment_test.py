import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from scripts import translation_smoke_test as smoke_test


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class RuntimeTranslationEnvironmentTests(unittest.TestCase):
    def effective_setting(self, first_layer: str, second_layer: str,
                          name: str = 'OPENAI_COMPAT_TRANSLATION_API_KEY') -> str:
        with TemporaryDirectory() as directory:
            working_dir = Path(directory)
            config_dir = working_dir / 'config'
            config_dir.mkdir()
            (config_dir / '.env').write_text(first_layer, encoding='utf-8')
            (working_dir / '.env').write_text(second_layer, encoding='utf-8')
            program = (
                "import sys; config, name = sys.argv[1:]; sys.argv = ['env-test', '-c', config]; "
                "from src import env; print(getattr(env, name) or '')"
            )
            result = subprocess.run(
                [sys.executable, '-c', program, str(config_dir), name],
                cwd=working_dir,
                env={'HOME': directory, 'TOKEN': 'test', 'MANAGER': '1',
                     'PYTHONPATH': str(PROJECT_ROOT), 'PYTHONDONTWRITEBYTECODE': '1'},
                capture_output=True,
                text=True,
                check=True,
            )
            return result.stdout.strip()

    def test_later_named_alias_overrides_earlier_raw_value(self):
        self.assertEqual(
            self.effective_setting('earlier-sample\n', 'DEEPSEEK_API_KEY=later-sample\n'),
            'later-sample',
        )

    def test_later_named_alias_overrides_earlier_named_value(self):
        self.assertEqual(self.effective_setting(
            'OPENAI_COMPAT_TRANSLATION_API_KEY=earlier-sample\n',
            'DEEPSEEK_API_KEY=later-sample\n',
        ), 'later-sample')

    def test_same_file_prefers_explicit_openai_alias(self):
        self.assertEqual(self.effective_setting(
            'raw-sample\nOPENAI_COMPAT_TRANSLATION_API_KEY=preferred\nDEEPSEEK_API_KEY=alias\n', '',
        ), 'preferred')

    def test_multiline_prompt_does_not_replace_the_bot_token(self):
        settings = 'OPENAI_COMPAT_TRANSLATION_SYSTEM_PROMPT="First line\nSecond line\nThird line"\n'
        self.assertEqual(self.effective_setting('', settings, 'TOKEN'), 'test')

    def test_second_legacy_line_provides_the_bot_token(self):
        self.assertEqual(
            self.effective_setting('', 'legacy-sample\nsample-bot-token\n', 'TOKEN'),
            'sample-bot-token',
        )

    def test_openai_compatible_endpoint_and_model_have_no_default(self):
        for name in ('OPENAI_COMPAT_TRANSLATION_BASE_URL', 'OPENAI_COMPAT_TRANSLATION_MODEL'):
            with self.subTest(name=name):
                self.assertEqual(self.effective_setting('', '', name), '')


class SmokeTranslationEnvironmentTests(unittest.TestCase):
    def load_config_for_smoke_test(self, provider: str, settings: str, environment: dict[str, str],
                                   options: tuple[str, ...] = ()):
        class ReachedSmokeRequest(Exception):
            pass

        captured = {}

        def capture_environment(*_):
            captured.update(os.environ)
            raise ReachedSmokeRequest

        with TemporaryDirectory() as directory:
            settings_path = Path(directory) / 'test-settings'
            settings_path.write_text(settings, encoding='utf-8')
            with (
                patch.object(smoke_test, 'DOT_ENV_PATH', settings_path),
                patch.object(smoke_test, 'first_feed_from_opml', side_effect=capture_environment),
                patch.object(sys, 'argv', ['translation_smoke_test.py', '--provider', provider, *options]),
                patch.object(sys, 'path', sys.path.copy()),
                patch.dict(os.environ, environment, clear=True),
                self.assertRaises(ReachedSmokeRequest),
            ):
                smoke_test.main()
        return captured

    def test_deepl_loads_its_own_key_without_any_openai_key(self):
        settings = ('DEEPL_AUTH_KEY=deepl-sample\n'
                    'DEEPL_API_URL=https://example.test/translate\n'
                    'DEEPL_TAG_HANDLING_VERSION=v2\n')
        captured = self.load_config_for_smoke_test('deepl', settings, {})
        self.assertEqual(captured['DEEPL_AUTH_KEY'], 'deepl-sample')
        self.assertEqual(captured['DEEPL_API_URL'], 'https://example.test/translate')
        self.assertEqual(captured['DEEPL_TAG_HANDLING_VERSION'], 'v2')
        self.assertNotIn('OPENAI_COMPAT_TRANSLATION_API_KEY', captured)

    def test_explicit_alias_overrides_file_canonical_value(self):
        settings = (
            'OPENAI_COMPAT_TRANSLATION_API_KEY=file-sample\n'
            'OPENAI_COMPAT_TRANSLATION_BASE_URL=https://provider.example.test/v1\n'
            'OPENAI_COMPAT_TRANSLATION_MODEL=sample-model\n'
        )
        captured = self.load_config_for_smoke_test(
            'openai-compatible', settings, {'DEEPSEEK_API_KEY': 'environment-sample'},
        )
        self.assertEqual(
            captured.get('OPENAI_COMPAT_TRANSLATION_API_KEY') or captured.get('DEEPSEEK_API_KEY'),
            'environment-sample',
        )

    def test_openai_compatible_settings_keep_the_endpoint_and_key_together(self):
        settings = {
            'OPENAI_COMPAT_TRANSLATION_API_KEY': 'provider-sample',
            'OPENAI_COMPAT_TRANSLATION_BASE_URL': 'https://provider.example.test/v1',
            'OPENAI_COMPAT_TRANSLATION_MODEL': 'sample-model',
            'OPENAI_COMPAT_TRANSLATION_SYSTEM_PROMPT': 'Translate this sample.',
            'T_PROXY': 'socks5://telegram-proxy.example.test:1080',
            'R_PROXY': 'http://rss-proxy.example.test:8080',
            'https_proxy': 'http://default-proxy.example.test:8080',
        }
        captured = self.load_config_for_smoke_test(
            'openai-compatible', ''.join(f'{key}="{value}"\n' for key, value in settings.items()), {},
        )
        self.assertEqual({key: captured.get(key) for key in settings}, settings)

    def test_cli_and_explicit_environment_override_project_settings(self):
        settings = (
            'DEEPSEEK_API_KEY=project-sample\n'
            'OPENAI_COMPAT_TRANSLATION_BASE_URL=https://file.example.test\n'
            'OPENAI_COMPAT_TRANSLATION_MODEL=file-model\n'
        )
        captured = self.load_config_for_smoke_test(
            'openai-compatible', settings, {'OPENAI_COMPAT_TRANSLATION_BASE_URL': 'https://env.example.test'},
        )
        self.assertEqual(captured['OPENAI_COMPAT_TRANSLATION_BASE_URL'], 'https://env.example.test')
        captured = self.load_config_for_smoke_test(
            'openai-compatible', settings, {'OPENAI_COMPAT_TRANSLATION_BASE_URL': 'https://env.example.test'},
            ('--base-url', 'https://cli.example.test', '--model', 'cli-model'),
        )
        self.assertEqual(captured['OPENAI_COMPAT_TRANSLATION_BASE_URL'], 'https://cli.example.test')
        self.assertEqual(captured['OPENAI_COMPAT_TRANSLATION_MODEL'], 'cli-model')

    def test_missing_generic_settings_are_rejected_before_provider_io(self):
        with (
            patch.object(sys, 'argv', ['translation_smoke_test.py', '--no-dotenv']),
            patch.object(sys, 'path', sys.path.copy()),
            patch.dict(os.environ, {'DEEPSEEK_API_KEY': 'legacy-sample'}, clear=True),
            patch.object(smoke_test, 'first_feed_from_opml') as read_opml,
            self.assertRaisesRegex(
                RuntimeError, r'OPENAI_COMPAT_TRANSLATION_BASE_URL.*OPENAI_COMPAT_TRANSLATION_MODEL',
            ),
        ):
            smoke_test.main()
        read_opml.assert_not_called()

    def test_cli_supplies_generic_endpoint_and_model_before_preflight(self):
        captured = self.load_config_for_smoke_test(
            'openai-compatible', '', {'DEEPSEEK_API_KEY': 'legacy-sample'},
            ('--base-url', 'https://cli.example.test', '--model', 'cli-model'),
        )
        self.assertEqual(captured['OPENAI_COMPAT_TRANSLATION_BASE_URL'], 'https://cli.example.test')
        self.assertEqual(captured['OPENAI_COMPAT_TRANSLATION_MODEL'], 'cli-model')
