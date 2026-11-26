import json
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

with patch.object(sys, 'argv', sys.argv[:1]):
    from src.content_processors import google


class GoogleTranslatorTests(unittest.IsolatedAsyncioTestCase):
    async def test_sends_bounded_html_request_and_joins_translated_segments(self):
        request = AsyncMock(return_value=SimpleNamespace(
            status=200, content=json.dumps([['<p>Hallo</p>', '<p>Welt</p>'], ['en']]),
        ))
        with patch.object(google, '_GOOGLE_WEB_CLIENT_ID', 'test-web-client-id'):
            html = await google.GoogleTranslator(12, request).translate_html('<p>Hello world</p>', 'DE')

        self.assertEqual(html, '<p>Hallo</p> <p>Welt</p>')
        request.assert_awaited_once_with(
            method='POST',
            url='https://translate-pa.googleapis.com/v1/translateHtml',
            timeout=12,
            headers={
                'X-Goog-API-Key': 'test-web-client-id',
                'Content-Type': 'application/json+protobuf',
            },
            json_data=[[['<p>Hello world</p>'], 'auto', 'de'], 'wt_lib'],
            decode=True,
            max_size=512 * 1024,
            read_to_limit=True,
            intended_content_type='application/json',
            allow_redirects=False,
        )

    async def test_normalizes_target_languages_for_google(self):
        request = AsyncMock(return_value=SimpleNamespace(status=200, content='[["Translated"]]'))
        translator = google.GoogleTranslator(12, request)
        for code, expected in (
            ('ZH', 'zh-CN'), ('zh-cn', 'zh-CN'), ('ZH-HANS', 'zh-CN'),
            ('ZH-HANT', 'zh-TW'), ('ZH-HK', 'zh-TW'), ('ZH-TW', 'zh-TW'),
            ('ZH-HANT-HK', 'zh-TW'), ('ZH-HANS-TW', 'zh-CN'),
            ('EN-US', 'en'), ('PT-BR', 'pt'), ('ja', 'ja'),
        ):
            with self.subTest(code=code):
                await translator.translate_html('<p>Hello</p>', code)
                self.assertEqual(request.await_args.kwargs['json_data'][0][2], expected)

    async def test_rejects_http_failure_without_retrying(self):
        request = AsyncMock(return_value=SimpleNamespace(status=502, content=None))
        with self.assertRaisesRegex(google.GoogleTranslationError, 'HTTP 502'):
            await google.GoogleTranslator(12, request).translate_html('<p>Hello</p>', 'DE')
        request.assert_awaited_once()

    async def test_rejects_malformed_or_empty_translations(self):
        request = AsyncMock()
        translator = google.GoogleTranslator(12, request)
        for content in (None, 'malformed JSON', '{}', '[]', '["wrong shape"]', '[[1]]', '[[]]', '[[" "]]'):
            with self.subTest(content=content):
                request.return_value = SimpleNamespace(status=200, content=content)
                with self.assertRaises(google.GoogleTranslationError):
                    await translator.translate_html('<p>Hello</p>', 'DE')

    async def test_rejects_oversized_encoded_input_without_a_request(self):
        request = AsyncMock()
        with self.assertRaisesRegex(google.GoogleTranslationError, '100 KiB'):
            await google.GoogleTranslator(12, request).translate_html('你' * 18_000, 'DE')
        request.assert_not_awaited()
