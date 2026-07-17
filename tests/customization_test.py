#  RSS to Telegram Bot
#  Copyright (C) 2026  Rongrong <i@rong.moe>
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU Affero General Public License as
#  published by the Free Software Foundation, either version 3 of the
#  License, or (at your option) any later version.
#
#  This program is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU Affero General Public License for more details.
#
#  You should have received a copy of the GNU Affero General Public License
#  along with this program.  If not, see <https://www.gnu.org/licenses/>.

import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from telethon.tl.types import KeyboardButtonCallback, KeyboardButtonSwitchInline

from src.processors.models import TranslationConfig

original_argv = sys.argv
sys.argv = sys.argv[:1]
try:
    from src.command.inner.customization import (
        TRANSLATION_TARGET_LANGS,
        get_set_translation_buttons,
    )
    from src.command import customization as command_customization
finally:
    sys.argv = original_argv


class TranslationSettingsButtonsTests(unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def _sub(target_lang=None):
        return SimpleNamespace(
            id=89,
            user_id=-1003958600741,
            processor_config=TranslationConfig(target_lang).to_dict() if target_lang else None,
        )

    async def test_enabled_translation_marks_target_and_offers_disable(self):
        buttons = await get_set_translation_buttons(
            self._sub('ZH-HANS'), lang='en', page=2, tail='%+3958600741',
        )
        flattened_buttons = tuple(button for row in buttons for button in row)

        self.assertEqual(flattened_buttons[0].text, 'Disable translation')
        self.assertEqual(flattened_buttons[0].data, b'set=89,translation,toggle|2%+3958600741')
        self.assertEqual(
            [button.text for button in flattened_buttons if button.text.startswith('✓ ')],
            ['✓ ZH-HANS'],
        )
        custom_button = next(
            button for button in flattened_buttons if isinstance(button, KeyboardButtonSwitchInline)
        )
        self.assertEqual(custom_button.query, '/set_translation -1003958600741 89 ')

    async def test_disabled_translation_offers_enable_and_all_common_languages(self):
        buttons = await get_set_translation_buttons(self._sub(), lang='en')
        flattened_buttons = tuple(button for row in buttons for button in row)
        callback_buttons = tuple(
            button for button in flattened_buttons if isinstance(button, KeyboardButtonCallback)
        )

        self.assertEqual(callback_buttons[0].text, 'Enable translation')
        self.assertFalse(any(button.text.startswith('✓ ') for button in callback_buttons))
        self.assertTrue(set(TRANSLATION_TARGET_LANGS).issubset({button.text for button in callback_buttons}))
        self.assertTrue(all(len(button.data) <= 64 for button in callback_buttons))


class FakeSubQuery:
    def __init__(self, sub):
        self.sub = sub

    def prefetch_related(self, *_):
        return self

    def __await__(self):
        async def get_sub():
            return self.sub

        return get_sub().__await__()


class FakeSub(SimpleNamespace):
    def __init__(self, target_lang=None):
        super().__init__(
            id=89,
            user_id=123,
            processor_config=TranslationConfig(target_lang).to_dict() if target_lang else None,
            saved_update_fields=None,
        )

    async def save(self, update_fields=None):
        self.saved_update_fields = update_fields


class FakeCallbackEvent:
    def __init__(self, data):
        self.data = data
        self.chat_id = 123
        self.chat = SimpleNamespace(id=123)
        self.is_private = True
        self.edits = []
        self.answers = []

    async def edit(self, message, **kwargs):
        self.edits.append((message, kwargs))

    async def answer(self, message, **kwargs):
        self.answers.append((message, kwargs))


class TranslationSettingsCallbackTests(unittest.IsolatedAsyncioTestCase):
    async def _invoke(self, sub, callback_data, translation_available=True):
        event = FakeCallbackEvent(callback_data)
        with (
            patch.object(command_customization.db.Sub, 'get_or_none', return_value=FakeSubQuery(sub)),
            patch.object(command_customization, 'translation_available', translation_available),
        ):
            await command_customization.callback_set.__wrapped__(
                event,
                set_user_default=False,
                lang='en',
                chat_id=123,
            )
        return event

    async def test_toggle_disables_current_translation(self):
        sub = FakeSub('ZH-HANS')

        event = await self._invoke(sub, b'set=89,translation,toggle|2')

        self.assertIsNone(sub.processor_config)
        self.assertEqual(sub.saved_update_fields, ['processor_config'])
        self.assertEqual(event.edits[0][0], 'Translation is disabled.\n\nEnable it or select a target language below.')

    async def test_selecting_language_enables_translation(self):
        sub = FakeSub()

        event = await self._invoke(sub, b'set=89,translation,JA|2')

        self.assertEqual(sub.processor_config, TranslationConfig('JA').to_dict())
        self.assertIn('Target language: <b>JA</b>', event.edits[0][0])

    async def test_unavailable_service_does_not_enable_translation(self):
        sub = FakeSub()

        event = await self._invoke(
            sub,
            b'set=89,translation,toggle|2',
            translation_available=False,
        )

        self.assertIsNone(sub.processor_config)
        self.assertIsNone(sub.saved_update_fields)
        self.assertEqual(event.answers, [('Translation is not configured on this bot.', {'alert': True})])
        self.assertFalse(event.edits)


if __name__ == '__main__':
    unittest.main()
