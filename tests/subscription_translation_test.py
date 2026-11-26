import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from tortoise import Tortoise

with patch.object(sys, 'argv', sys.argv[:1]):
    from src import db
    from src.command import customization as handlers
    from src.command.inner import customization
    from src.command.utils import parse_command, parse_customization_callback_data
    from src.content_processors.base import ContentProcessorConfigError
    from src.content_processors import translation
    from src.content_processors.translation import build_translation_config


class TranslationConfigTests(unittest.TestCase):
    def test_only_language_codes_are_accepted(self):
        self.assertEqual(build_translation_config(' zh_Hant ', 'deepl')['target_lang'], 'ZH-HANT')
        for invalid in ('not a language', '<b>en</b>', 'not_a_language'):
            with self.subTest(invalid=invalid), self.assertRaises(ContentProcessorConfigError):
                build_translation_config(invalid, 'deepl')

    def test_custom_openai_endpoint_does_not_offer_deepseek(self):
        with patch.multiple(
            translation.env,
            OPENAI_COMPAT_TRANSLATION_API_KEY='test',
            OPENAI_COMPAT_TRANSLATION_BASE_URL='https://translation.example',
            OPENAI_COMPAT_TRANSLATION_MODEL='translate',
        ):
            self.assertTrue(translation.is_provider_configured('openai-compatible'))
            self.assertFalse(translation.is_provider_configured('deepseek'))

    def test_legacy_deepseek_setting_uses_configured_compatible_endpoint(self):
        config = translation.parse_translation_config({'provider': 'deepseek', 'target_lang': 'zh-Hans'})
        self.assertEqual(config['provider'], 'openai-compatible')
        self.assertEqual(config['target_lang'], 'ZH-HANS')


class SubscriptionTranslationTests(unittest.IsolatedAsyncioTestCase):
    async def test_setting_translation_updates_only_the_processor_field(self):
        prior_processor = {'type': 'test-extension', 'value': 1}
        sub = SimpleNamespace(id=9, user_id=42, content_processors=[prior_processor], save=AsyncMock())
        with patch.object(customization, 'is_provider_configured', return_value=True, create=True):
            await customization.set_sub_translation(sub, 'EN-US', 'deepl')
        self.assertEqual(sub.content_processors, [prior_processor, {
            'type': 'translation', 'provider': 'deepl', 'target_lang': 'EN-US',
        }])
        sub.save.assert_awaited_once_with(update_fields=['content_processors'])

    async def test_google_is_selectable_and_dispatched_without_an_operator_key(self):
        sub = SimpleNamespace(id=9, content_processors=None)
        with patch.multiple(
            translation.env, DEEPL_AUTH_KEY=None, OPENAI_COMPAT_TRANSLATION_API_KEY=None,
        ):
            buttons = customization.get_translation_settings_buttons(sub, lang='en', page=1, tail='')
        self.assertIn(('Google Translate', b'set=9,tr,g|1'), [
            (button.text, button.data) for row in buttons for button in row
        ])

        processor = translation.TranslationProcessor(build_translation_config('zh-Hans', 'google'))
        with patch.object(translation._google_translator, 'translate_html', new_callable=AsyncMock,
                          return_value='<b>译文</b>') as translate:
            result = await processor.process('<b>Source</b>', SimpleNamespace())
        self.assertEqual(result, '<b>Translation (ZH-HANS)</b>\n<b>译文</b>')
        translate.assert_awaited_once_with('<b>Source</b>', 'ZH-HANS')

    async def test_provider_selection_keeps_remote_target_in_custom_command(self):
        sub = SimpleNamespace(id=9, content_processors=None)
        with patch.object(customization, 'is_provider_configured', return_value=True, create=True):
            buttons = customization.get_translation_settings_buttons(
                sub, lang='en', page=2, tail='%+42', provider_choice='l',
            )
        flat = [button for row in buttons for button in row]
        custom = next(button for button in flat if hasattr(button, 'query'))
        self.assertEqual(parse_command(custom.query), ['/set_translation', '9', 'ZH-HANS', 'deepl'])
        self.assertIn('+42', custom.query)
        language = next(button for button in flat if button.text == 'ZH-HANS')
        self.assertEqual(parse_customization_callback_data(language.data), (9, 'tr', 'l-ZH-HANS', 2))
        self.assertTrue(language.data.endswith(b'%+42'))

    async def test_callback_checks_provider_before_persisting_remote_selection(self):
        sub = SimpleNamespace(id=9, user_id=42, content_processors=None, save=AsyncMock())
        query = SimpleNamespace(prefetch_related=AsyncMock(return_value=sub))
        event = SimpleNamespace(
            chat_id=1, data=b'set=9,tr,l-ZH-HANS|2%+42', answer=AsyncMock(), edit=AsyncMock(),
        )
        with (
            patch.object(handlers.db.Sub, 'get_or_none', return_value=query) as find_sub,
            patch.object(handlers, 'get_callback_tail', return_value='%+42'),
            patch.object(handlers, 'is_provider_configured', side_effect=[False, True]),
            patch.object(customization, 'get_sub_info', new_callable=AsyncMock, return_value='Subscription'),
        ):
            await handlers.callback_set.__wrapped__(event, False, lang='en', chat_id=42)
            sub.save.assert_not_called()
            event.answer.assert_awaited_once()

            await handlers.callback_set.__wrapped__(event, False, lang='en', chat_id=42)

        find_sub.assert_called_with(id=9, user=42)
        self.assertEqual(sub.content_processors, [{
            'type': 'translation', 'provider': 'deepl', 'target_lang': 'ZH-HANS',
        }])
        sub.save.assert_awaited_once_with(update_fields=['content_processors'])
        event.edit.assert_awaited_once()

    async def test_legacy_off_command_clears_google_provider(self):
        sub = SimpleNamespace(id=9, content_processors=[build_translation_config('JA', 'google')], save=AsyncMock())
        query = SimpleNamespace(prefetch_related=AsyncMock(return_value=sub))
        event = SimpleNamespace(chat_id=42, raw_text='/set_translation 9 off', respond=AsyncMock())
        with (
            patch.object(handlers.db.Sub, 'get_or_none', return_value=query),
            patch.object(handlers, 'get_callback_tail', return_value=''),
            patch.object(customization, 'get_sub_info', new_callable=AsyncMock, return_value='Subscription'),
        ):
            await handlers.cmd_set_translation.__wrapped__(event, lang='en')

        self.assertIsNone(sub.content_processors)
        sub.save.assert_awaited_once_with(update_fields=['content_processors'])
        self.assertIn('Translation has been disabled.', event.respond.await_args.args[0])


class SubscriptionDatabaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_editing_a_stale_title_preserves_translation(self):
        await Tortoise.init(db_url='sqlite://:memory:', modules={'models': ['src.db.models']})
        self.addAsyncCleanup(Tortoise.close_connections)
        await Tortoise.generate_schemas()
        user = await db.User.create(id=42)
        feed = await db.Feed.create(link='https://example.test/feed', title='Test feed')
        original = await db.Sub.create(user=user, feed=feed)
        stale = await db.Sub.get(id=original.id)

        await customization.set_sub_translation(original, 'ZH-HANS', 'deepl')
        await customization.set_sub_title(stale, 'Updated title')

        updated = await db.Sub.get(id=original.id)
        self.assertEqual(updated.title, 'Updated title')
        self.assertEqual(updated.content_processors, original.content_processors)
