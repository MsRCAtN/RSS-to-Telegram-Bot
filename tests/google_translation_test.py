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

    async def test_does_not_chunk_html_up_to_32_kib(self):
        request = AsyncMock(return_value=SimpleNamespace(status=200, content='[["<p>Translated</p>"]]'))
        article = '<p>' + ('a' * (32 * 1024 - 7)) + '</p>'
        self.assertEqual(len(article.encode('utf-8')), 32 * 1024)

        translated = await google.GoogleTranslator(12, request).translate_html(article, 'DE')

        self.assertEqual(translated, '<p>Translated</p>')
        request.assert_awaited_once()
        self.assertEqual(request.await_args.kwargs['json_data'][0][0], [article])

    async def test_chunks_articles_above_32_kib_into_20_kib_slices_on_paragraph_boundaries(self):
        paragraph = '<p>' + ('Sentence with words. ' * 20) + '</p>'
        article = '<br><br>'.join(paragraph for _ in range(90))
        self.assertGreater(len(article.encode('utf-8')), 32 * 1024)

        sent_chunks = []

        async def fake_request(**kwargs):
            chunk, = kwargs['json_data'][0][0]
            sent_chunks.append(chunk)
            return SimpleNamespace(status=200, content=json.dumps([[f'<p>Part {len(sent_chunks)}</p>']]))

        translated = await google.GoogleTranslator(12, fake_request).translate_html(article, 'ZH-HANS')

        self.assertGreaterEqual(len(sent_chunks), 2)
        for chunk in sent_chunks:
            self.assertLessEqual(len(chunk.encode('utf-8')), 20 * 1024)
        self.assertEqual(''.join(sent_chunks), article)
        self.assertEqual(
            translated,
            '<p>Part 1</p><br><br><p>Part 2</p>' if len(sent_chunks) == 2
            else '<br><br>'.join(f'<p>Part {idx + 1}</p>' for idx in range(len(sent_chunks))),
        )

    async def test_chunks_oversized_single_tag_and_cjk_text_with_balanced_html(self):
        sent_chunks = []

        async def fake_request(**kwargs):
            chunk, = kwargs['json_data'][0][0]
            sent_chunks.append(chunk)
            return SimpleNamespace(status=200, content=json.dumps([[f'<b>译{len(sent_chunks)}</b>']]))

        article = '<blockquote>' + ('你' * 18_000) + '</blockquote>'
        translated = await google.GoogleTranslator(12, fake_request).translate_html(article, 'DE')

        self.assertEqual(len(sent_chunks), 3)
        for chunk in sent_chunks:
            self.assertLessEqual(len(chunk.encode('utf-8')), 20 * 1024)
            self.assertTrue(chunk.startswith('<blockquote>'))
            self.assertTrue(chunk.endswith('</blockquote>'))
        self.assertEqual(sum(chunk.count('你') for chunk in sent_chunks), 18_000)
        self.assertEqual(translated, '<b>译1</b><b>译2</b><b>译3</b>')

    async def test_rejects_oversized_indivisible_tag_without_a_request(self):
        request = AsyncMock()
        oversized_tag = f'<a href="https://example.org/{"a" * (33 * 1024)}">link</a>'
        with self.assertRaisesRegex(google.GoogleTranslationError, '20 KiB'):
            await google.GoogleTranslator(12, request).translate_html(oversized_tag, 'DE')
        request.assert_not_awaited()
