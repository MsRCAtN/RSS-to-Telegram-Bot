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

import asyncio
import json
import unittest
from types import SimpleNamespace

from src.processors.models import (
    PostContent,
    ProcessorConfigError,
    TranslationConfig,
    parse_processor_config,
)
from src.processors.service import ProcessorService
from src.processors.translation import (
    DEEPL_API_FREE_URL,
    DEEPL_MAX_REQUEST_SIZE,
    GOOGLE_MAX_REQUEST_SIZE,
    GOOGLE_TRANSLATE_API_KEY,
    GOOGLE_TRANSLATE_URL,
    DeepLTranslator,
    GoogleTranslator,
    TranslationContentTooLargeError,
    TranslationProcessor,
    TranslationResponseError,
    create_html_translator,
)


class FakeProcessor:
    type_name = 'translate'

    def __init__(self, result=None, error=None):
        self.calls = 0
        self.result = result
        self.error = error

    async def process(self, content, config):
        self.calls += 1
        await asyncio.sleep(0)
        if self.error:
            raise self.error
        return self.result or content


class ProcessorConfigTests(unittest.TestCase):
    def test_translation_config_round_trip_and_normalization(self):
        config = TranslationConfig('zh-Hans')

        self.assertEqual(config.target_lang, 'ZH-HANS')
        self.assertEqual(parse_processor_config(config.to_dict()), config)

    def test_translation_config_rejects_unknown_schema(self):
        with self.assertRaises(ProcessorConfigError):
            parse_processor_config({'type': 'translate', 'version': 2, 'target_lang': 'DE'})
        with self.assertRaises(ProcessorConfigError):
            parse_processor_config({
                'type': 'translate',
                'version': 1,
                'target_lang': 'DE',
                'unexpected': True,
            })
        with self.assertRaises(ProcessorConfigError):
            TranslationConfig('invalid target')
        with self.assertRaises(TypeError):
            TranslationConfig('DE', type_name='other')


class ProcessorBatchTests(unittest.IsolatedAsyncioTestCase):
    async def test_same_post_and_config_are_processed_once(self):
        original = PostContent('<p>Hello</p>', 'Title')
        translated = PostContent('<p>Hello</p><hr><p>Hallo</p>', 'Title')
        processor = FakeProcessor(result=translated)
        batch = ProcessorService({'translate': processor}).create_batch()
        config = TranslationConfig('DE').to_dict()

        first, second = await asyncio.gather(
            batch.process(original, config, cache_namespace=1),
            batch.process(original, config, cache_namespace=1),
        )

        self.assertEqual(first, translated)
        self.assertEqual(second, translated)
        self.assertEqual(processor.calls, 1)
        self.assertEqual(original.html, '<p>Hello</p>')

    async def test_different_configs_are_not_deduplicated(self):
        original = PostContent('<p>Hello</p>')
        processor = FakeProcessor()
        batch = ProcessorService({'translate': processor}).create_batch()

        await asyncio.gather(
            batch.process(original, TranslationConfig('DE').to_dict(), cache_namespace=1),
            batch.process(original, TranslationConfig('FR').to_dict(), cache_namespace=1),
        )

        self.assertEqual(processor.calls, 2)

    async def test_processor_failure_falls_back_to_original(self):
        original = PostContent('<p>Hello</p>')
        processor = FakeProcessor(error=RuntimeError('provider failed'))
        batch = ProcessorService({'translate': processor}).create_batch()

        with self.assertLogs('RSStT.processors', level='WARNING'):
            result = await batch.process(
                original,
                TranslationConfig('DE').to_dict(),
                cache_namespace=1,
            )

        self.assertIs(result, original)

    async def test_unconfigured_processor_falls_back_to_original(self):
        original = PostContent('<p>Hello</p>')
        batch = ProcessorService().create_batch()

        with self.assertLogs('RSStT.processors', level='WARNING'):
            result = await batch.process(
                original,
                TranslationConfig('DE').to_dict(),
                cache_namespace=1,
            )

        self.assertIs(result, original)


class TranslationProcessorTests(unittest.IsolatedAsyncioTestCase):
    async def test_translated_title_and_body_precede_the_original_content(self):
        class FakeTranslator:
            async def translate_html(self, html, target_lang):
                self.html = html
                self.target_lang = target_lang
                return html.replace('Original title', 'Translated title').replace('<p>Hello</p>', '<p>Hallo</p>')

        translator = FakeTranslator()
        processor = TranslationProcessor(translator)
        original = PostContent(
            '<p>Hello</p><pre><code>print("Hello")</code></pre><a href="https://example.com">Link</a>',
            'Original title',
        )

        result = await processor.process(original, TranslationConfig('DE'))

        self.assertIn('translate="no"', translator.html)
        self.assertEqual(translator.target_lang, 'DE')
        self.assertEqual(result.title, 'Translated title')
        self.assertTrue(result.html.startswith('<p>Original title</p><p>Hallo</p>'))
        self.assertLess(result.html.index('<p>Hallo</p>'), result.html.index('<hr>'))
        self.assertLess(result.html.index('<hr>'), result.html.index('<blockquote expandable>'))
        self.assertIn(
            '<hr><blockquote expandable><p>Hello</p>',
            result.html,
        )
        self.assertEqual(result.html.count('print("Hello")'), 2)
        self.assertEqual(result.html.count('href="https://example.com"'), 2)
        self.assertNotIn('translate="no"', result.html)
        self.assertNotIn('rsstt-translation-title', result.html)
        self.assertNotIn('rsstt-translation-content', result.html)

    async def test_original_title_is_escaped_in_the_body(self):
        class FakeTranslator:
            async def translate_html(self, html, target_lang):
                return (
                    '<div id="rsstt-translation-title">Translated title</div>'
                    '<div id="rsstt-translation-content"><p>Translated body</p></div>'
                )

        original = PostContent('<p>Original body</p>', '<Original & title>')

        result = await TranslationProcessor(FakeTranslator()).process(original, TranslationConfig('DE'))

        self.assertTrue(result.html.startswith('<p>&lt;Original &amp; title&gt;</p>'))

    async def test_missing_translation_containers_are_rejected(self):
        class FakeTranslator:
            async def translate_html(self, html, target_lang):
                return '<p>Translated without containers</p>'

        with self.assertRaises(TranslationResponseError):
            await TranslationProcessor(FakeTranslator()).process(
                PostContent('<p>Original body</p>', 'Original title'),
                TranslationConfig('DE'),
            )


class DeepLTranslatorTests(unittest.IsolatedAsyncioTestCase):
    async def test_uses_free_endpoint_and_html_v2(self):
        calls = []

        async def fake_request(**kwargs):
            calls.append(kwargs)
            return SimpleNamespace(
                status=200,
                content=json.dumps({'translations': [{'text': '<p>Hallo</p>'}]}),
                reason='OK',
            )

        translator = DeepLTranslator(
            'test-key:fx',
            timeout=12,
            request_func=fake_request,
        )

        result = await translator.translate_html('<p>Hello</p>', 'DE')

        self.assertEqual(result, '<p>Hallo</p>')
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['url'], DEEPL_API_FREE_URL)
        self.assertEqual(calls[0]['json_data']['tag_handling'], 'html')
        self.assertEqual(calls[0]['json_data']['tag_handling_version'], 'v2')
        self.assertFalse(calls[0]['allow_redirects'])

    async def test_retries_rate_limit_once(self):
        responses = iter((
            SimpleNamespace(status=429, content=None, reason='Too Many Requests'),
            SimpleNamespace(
                status=200,
                content=json.dumps({'translations': [{'text': '<p>Hallo</p>'}]}),
                reason='OK',
            ),
        ))
        sleep_calls = []

        async def fake_request(**_):
            return next(responses)

        async def fake_sleep(seconds):
            sleep_calls.append(seconds)

        translator = DeepLTranslator(
            'test-key',
            timeout=12,
            request_func=fake_request,
            sleep_func=fake_sleep,
        )

        result = await translator.translate_html('<p>Hello</p>', 'DE')

        self.assertEqual(result, '<p>Hallo</p>')
        self.assertEqual(sleep_calls, [0.5])

    async def test_rejects_request_over_128_kib(self):
        async def unused_request(**_):
            self.fail('oversized content must not make a request')

        translator = DeepLTranslator(
            'test-key',
            timeout=12,
            request_func=unused_request,
        )

        with self.assertRaises(TranslationContentTooLargeError):
            await translator.translate_html('x' * DEEPL_MAX_REQUEST_SIZE, 'DE')

    async def test_timeout_bounds_the_whole_translation(self):
        async def blocking_request(**_):
            await asyncio.Event().wait()

        translator = DeepLTranslator(
            'test-key',
            timeout=0.01,
            request_func=blocking_request,
        )

        with self.assertRaises(asyncio.TimeoutError):
            await translator.translate_html('<p>Hello</p>', 'DE')


class GoogleTranslatorTests(unittest.IsolatedAsyncioTestCase):
    async def test_uses_api_key_header_and_html_format(self):
        calls = []

        async def fake_request(**kwargs):
            calls.append(kwargs)
            return SimpleNamespace(
                status=200,
                content=json.dumps([['<p>Hallo</p>'], ['en']]),
                reason='OK',
            )

        translator = GoogleTranslator(
            timeout=12,
            request_func=fake_request,
        )

        result = await translator.translate_html('<p>Hello</p>', 'DE')

        self.assertEqual(result, '<p>Hallo</p>')
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['url'], GOOGLE_TRANSLATE_URL)
        self.assertNotIn(GOOGLE_TRANSLATE_API_KEY, calls[0]['url'])
        self.assertEqual(calls[0]['headers']['X-Goog-API-Key'], GOOGLE_TRANSLATE_API_KEY)
        self.assertEqual(calls[0]['headers']['Content-Type'], 'application/json+protobuf')
        self.assertEqual(calls[0]['json_data'], [[['<p>Hello</p>'], 'auto', 'de'], 'wt_lib'])
        self.assertFalse(calls[0]['allow_redirects'])

    async def test_maps_provider_specific_target_languages(self):
        calls = []

        async def fake_request(**kwargs):
            calls.append(kwargs)
            return SimpleNamespace(
                status=200,
                content=json.dumps([['<p>Translated</p>'], ['en']]),
                reason='OK',
            )

        translator = GoogleTranslator(timeout=12, request_func=fake_request)

        await translator.translate_html('<p>Hello</p>', 'ZH-HANS')
        await translator.translate_html('<p>Hello</p>', 'EN-US')
        await translator.translate_html('<p>Hello</p>', 'ZH-HANT')

        self.assertEqual([call['json_data'][0][2] for call in calls], ['zh-CN', 'en', 'zh-TW'])

    async def test_joins_multiple_response_segments(self):
        async def fake_request(**_):
            return SimpleNamespace(
                status=200,
                content=json.dumps([['<p>Hello</p>', '<p>world</p>'], ['en', 'en']]),
                reason='OK',
            )

        translator = GoogleTranslator(timeout=12, request_func=fake_request)

        result = await translator.translate_html('<p>Hallo Welt</p>', 'EN')

        self.assertEqual(result, '<p>Hello</p> <p>world</p>')

    async def test_does_not_retry_http_errors(self):
        calls = 0

        async def fake_request(**_):
            nonlocal calls
            calls += 1
            return SimpleNamespace(status=502, content=None, reason='Bad Gateway')

        translator = GoogleTranslator(
            timeout=12,
            request_func=fake_request,
        )

        with self.assertRaises(TranslationResponseError):
            await translator.translate_html('<p>Hello</p>', 'DE')

        self.assertEqual(calls, 1)

    async def test_rejects_request_over_100_kib(self):
        async def unused_request(**_):
            self.fail('oversized content must not make a request')

        translator = GoogleTranslator(
            timeout=12,
            request_func=unused_request,
        )

        with self.assertRaises(TranslationContentTooLargeError):
            await translator.translate_html('x' * GOOGLE_MAX_REQUEST_SIZE, 'DE')


class TranslatorFactoryTests(unittest.TestCase):
    def test_preserves_deepl_as_the_default_provider(self):
        translator = create_html_translator(None, 'deepl-key', timeout=12)

        self.assertIsInstance(translator, DeepLTranslator)

    def test_selects_google_explicitly_without_a_deployment_key(self):
        translator = create_html_translator('google', 'deepl-key', timeout=12)

        self.assertIsInstance(translator, GoogleTranslator)

    def test_explicit_deepl_without_its_key_is_unavailable(self):
        translator = create_html_translator('deepl', None, timeout=12)

        self.assertIsNone(translator)

    def test_no_provider_or_deepl_key_is_unavailable(self):
        translator = create_html_translator(None, None, timeout=12)

        self.assertIsNone(translator)

    def test_rejects_unknown_provider(self):
        with self.assertRaises(ValueError):
            create_html_translator('unknown', 'deepl-key', timeout=12)


if __name__ == '__main__':
    unittest.main()
