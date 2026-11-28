import asyncio
import re
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiographfix.utils.exceptions import TelegraphError
from aiographfix.utils.html import html_to_json
from bs4 import BeautifulSoup
from telethon.tl.types import MessageEntityBlockquote, MessageEntityCode, MessageEntityTextUrl
from tortoise import Tortoise

with patch.object(sys, 'argv', sys.argv[:1]):
    from src import db
    from src.command import customization as handlers
    from src.command.inner import customization
    from src.command.utils import parse_command, parse_customization_callback_data
    from src.content_processors.base import ContentProcessorConfigError
    from src.content_processors import translation
    from src.content_processors.translation import build_translation_config
    from src.parsing import post
    from src.parsing import html_parser, tgraph
    from src.parsing.medium import Media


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
        self.assertEqual(result, '<b>译文</b>')
        translate.assert_awaited_once_with('<b>Source</b>', 'ZH-HANS')

    async def test_sends_translated_article_in_one_message_without_original_body(self):
        entry = post.Post(
            '<p>First paragraph.</p><p>Second paragraph.</p><blockquote><p>A quote.</p></blockquote>'
            '<p><strong>Last paragraph.</strong> <code>sample()</code> <a href="https://example.org/ref">link</a></p>',
            title='Original & title',
            feed_title='Original Feed',
            link='https://example.org/article',
            author='Original Author',
        )
        config = build_translation_config('ZH-HANS', 'google')

        async def translate(html, language):
            self.assertEqual(language, 'ZH-HANS')
            if html == 'Original &amp; title':
                return '中文标题'
            self.assertIn('First paragraph.<br><br>Second paragraph.', html)
            self.assertIn('<blockquote>', html)
            self.assertNotIn('Original Feed', html)
            self.assertNotIn('Original Author', html)
            return ('译文第一段。<br><br>译文第二段。<blockquote>译文引用。</blockquote>'
                    '<b>译文最后一段。</b> <code>sample()</code> <a href="https://example.org/ref">链接</a>')

        with (
            patch.object(translation.env, 'loop', asyncio.get_running_loop()),
            patch.object(translation._google_translator, 'translate_html', side_effect=translate),
            patch.object(post.MessageDispatcher, 'send_messages', autospec=True) as send,
        ):
            await entry.send_formatted_post(user_id=42, content_processors=[config])

        send.assert_awaited_once()
        dispatcher = send.await_args.args[0]
        html = dispatcher.html
        self.assertTrue(html.startswith('<b><u>中文标题 (Original &amp; title)</u></b>\n\n译文第一段。'))
        self.assertIn('译文第一段。\n\n译文第二段。', html)
        self.assertIn('<blockquote>译文引用。</blockquote>', html)
        self.assertNotIn('First paragraph.', html)
        self.assertNotIn('A quote.', html)
        self.assertEqual(html.count('sample()'), 1)
        self.assertTrue(html.endswith('via <a href="https://example.org/article">Original Feed</a> (author: Original Author)'))
        await dispatcher.generate_messages()
        message, = dispatcher.messages
        entities = message.format_entities
        self.assertEqual(sum(isinstance(entity, MessageEntityBlockquote) for entity in entities), 1)
        self.assertEqual(sum(isinstance(entity, MessageEntityCode) for entity in entities), 1)
        self.assertEqual([entity.url for entity in entities if isinstance(entity, MessageEntityTextUrl)],
                         ['https://example.org/ref', 'https://example.org/article'])

        with (
            patch.object(translation.env, 'loop', asyncio.get_running_loop()),
            patch.object(post.MessageDispatcher, 'send_messages', autospec=True) as send,
        ):
            await entry.send_formatted_post(user_id=43)
        original_html = send.await_args.args[0].html
        self.assertTrue(original_html.startswith('<b><u>Original &amp; title</u></b>\n\nFirst paragraph.'))
        self.assertIn('<blockquote>A quote.</blockquote>', original_html)
        self.assertNotIn('译文', original_html)

    async def test_translation_failure_still_sends_original_article(self):
        entry = post.Post('<p>Original article.</p>', title='Article title')
        config = build_translation_config('ZH-HANS', 'google')
        with (
            patch.object(translation.env, 'loop', asyncio.get_running_loop()),
            patch.object(translation._google_translator, 'translate_html', side_effect=TimeoutError),
            patch.object(post.MessageDispatcher, 'send_messages', autospec=True) as send,
            self.assertLogs('RSStT.content_processors', level='ERROR'),
        ):
            await entry.send_formatted_post(user_id=42, content_processors=[config])

        send.assert_awaited_once()
        html = send.await_args.args[0].html
        self.assertEqual(html, '<b><u>Article title</u></b>\n\nOriginal article.')

    async def test_invalid_translated_html_still_sends_original_article(self):
        entry = post.Post('<p>Original article.</p>', feed_link='https://example.org/rss')
        config = build_translation_config('ZH-HANS', 'google')
        with (
            patch.object(translation.env, 'loop', asyncio.get_running_loop()),
            patch.object(translation._google_translator, 'translate_html', return_value='<a href="//[">译文</a>'),
            patch.object(post.MessageDispatcher, 'send_messages', autospec=True) as send,
            self.assertLogs('RSStT.parsing', level='WARNING'),
        ):
            await entry.send_formatted_post(user_id=42, content_processors=[config])
        send.assert_awaited_once()
        self.assertEqual(send.await_args.args[0].html, 'Original article.')

    async def test_translated_html_does_not_fetch_embed_titles(self):
        entry = post.Post('<p>Original article.</p>')
        config = build_translation_config('ZH-HANS', 'google')
        with (
            patch.object(translation.env, 'loop', asyncio.get_running_loop()),
            patch.object(translation.env, 'TRAFFIC_SAVING', False),
            patch.object(translation._google_translator, 'translate_html',
                         return_value='译文<iframe src="https://example.org/clip"></iframe>'),
            patch.object(html_parser.web, 'get_page_title', new_callable=AsyncMock) as fetch_title,
        ):
            formatter = await entry.get_translated_formatter(42, [config], raise_errors=True)
        fetch_title.assert_not_awaited()
        self.assertEqual(formatter.translated_html, '译文')

    async def test_auto_telegraph_failure_falls_back_to_original_message(self):
        entry = post.Post(f"<p>{'Original paragraph. ' * 120}</p>", link='https://example.org/article')
        config = build_translation_config('ZH-HANS', 'google')
        with (
            patch.object(translation.env, 'loop', asyncio.get_running_loop()),
            patch.object(translation._google_translator, 'translate_html', return_value='译文。' * 1500),
            patch.object(tgraph, 'apis', None),
            patch.object(post.MessageDispatcher, 'send_messages', autospec=True) as send,
        ):
            original_html, *_ = await entry.post_formatter.get_formatted_post()
            self.assertIn('Original paragraph.', original_html)
            await entry.send_formatted_post(user_id=42, content_processors=[config])
        send.assert_awaited_once()
        self.assertEqual(send.await_args.args[0].html, original_html)

    async def test_auto_uses_telegraph_for_short_text_with_large_link_entities(self):
        links = ' '.join(f'<a href="https://example.org/{index}?item={"x" * 850}">link</a>' for index in range(12))
        entry = post.Post(f'<p>{links}</p><p>End</p>')
        config = build_translation_config('ZH-HANS', 'google')
        account = SimpleNamespace(create_page=AsyncMock(return_value=SimpleNamespace(url='https://telegra.ph/test')))
        with (
            patch.object(translation.env, 'loop', asyncio.get_running_loop()),
            patch.object(translation._google_translator, 'translate_html', side_effect=lambda html, lang: html),
            patch.object(tgraph, 'apis', SimpleNamespace(get_account=lambda: account)),
            patch.object(post.MessageDispatcher, 'send_messages', autospec=True) as send,
        ):
            await entry.send_formatted_post(user_id=42, content_processors=[config])
        account.create_page.assert_awaited_once()
        self.assertIn('https://telegra.ph/test', send.await_args.args[0].html)

    async def test_auto_title_keeps_bilingual_title_even_when_body_repeats_it(self):
        entry = post.Post('<p>Source title</p>', title='Source title')
        config = build_translation_config('ZH-HANS', 'google')
        with (
            patch.object(translation.env, 'loop', asyncio.get_running_loop()),
            patch.object(translation._google_translator, 'translate_html', return_value='中文标题'),
        ):
            formatter = await entry.get_translated_formatter(42, [config], raise_errors=True)
            html, _, _ = await formatter.get_formatted_post()
            hidden_title_html, _, _ = await formatter.get_formatted_post(display_title=-1)
        self.assertTrue(html.startswith('<b><u>中文标题 (Source title)</u></b>\n\n'))
        self.assertEqual(hidden_title_html, '中文标题')

    async def test_translated_body_above_telegram_limit_uses_telegraph(self):
        entry = post.Post(
            f"<p>{'Original body. ' * 140}</p>",
            title='English & original title',
            feed_title='Original Feed',
            link='https://example.org/article',
        )
        config = build_translation_config('ZH-HANS', 'google')

        async def translate(html, language):
            if html == 'English &amp; original title':
                return '中文标题'
            return ('<a href="https://example.org/lead">译文开头</a>内容。<br><br>'
                    '<blockquote>引用。</blockquote><br><br>' + '这是翻译后的长段落。' * 500)

        account = SimpleNamespace(create_page=AsyncMock(return_value=SimpleNamespace(url='https://telegra.ph/test')))
        with (
            patch.object(translation.env, 'loop', asyncio.get_running_loop()),
            patch.object(translation._google_translator, 'translate_html', side_effect=translate),
            patch.object(tgraph, 'apis', SimpleNamespace(get_account=lambda: account)),
            patch.object(post.MessageDispatcher, 'send_messages', autospec=True) as send,
        ):
            await entry.send_formatted_post(user_id=42, content_processors=[config])

        account.create_page.assert_awaited_once()
        page = account.create_page.await_args.kwargs
        self.assertEqual(page['title'], '中文标题')
        first_node, *_ = html_to_json(page['content'])
        self.assertEqual(first_node['tag'], 'p')
        self.assertEqual(first_node['children'][0]['children'], ['译文开头'])
        html = BeautifulSoup(page['content'], 'lxml')
        self.assertEqual(html.find('p').get_text(), '译文开头内容。')
        self.assertEqual(html.find('p').a['href'], 'https://example.org/lead')
        self.assertEqual(html.blockquote.get_text(), '引用。')
        self.assertIsNone(html.h3)
        self.assertNotIn('Original body', page['content'])
        self.assertIsNone(html.find('hr'))
        send.assert_awaited_once()
        notification = send.await_args.args[0].html
        self.assertIn('href="https://telegra.ph/test">中文标题</a>', notification)
        self.assertNotIn('English &amp; original title', notification)

    def image_article(self, closing_text):
        return post.Post(
            '<p>Intro paragraph.</p>'
            '<p><a href="https://example.org/full"><img src="https://img.example.org/first.png" '
            'width="800" height="600"></a></p>'
            '<p>Middle paragraph.</p>'
            '<p><img src="https://img.example.org/second.png?a=1&amp;b=2" width="800" height="600"></p>'
            f'<p>{closing_text}</p>',
            title='Original English Title',
            feed_title='Original Feed',
            link='https://example.org/article',
        )

    async def test_telegraph_article_keeps_images_inside_translated_text_without_original_body(self):
        entry = self.image_article('Closing paragraph. ' * 300)
        config = build_translation_config('ZH-HANS', 'google')
        sources = []

        async def translate(html, language):
            if html == 'Original English Title':
                return '中文标题'
            sources.append(html)
            first, second = re.findall(r'<img src="[^"]*">', html)
            return f'译文开头。<br><br>{first}<br><br>译文中段。<br><br>{second}<br><br>' + '译文结尾。' * 900

        account = SimpleNamespace(create_page=AsyncMock(return_value=SimpleNamespace(url='https://telegra.ph/test')))
        with (
            patch.object(translation.env, 'loop', asyncio.get_running_loop()),
            patch.object(Media, 'estimate_message_counts', return_value=1),
            patch.object(translation._google_translator, 'translate_html', side_effect=translate),
            patch.object(tgraph, 'apis', SimpleNamespace(get_account=lambda: account)),
            patch.object(post.MessageDispatcher, 'send_messages', autospec=True) as send,
        ):
            await entry.send_formatted_post(user_id=42, content_processors=[config])

        source, = sources
        first_marker, second_marker = re.findall(r'<img src="([^"]*)">', source)
        self.assertNotEqual(first_marker, second_marker)
        self.assertLessEqual(len(first_marker), 24)
        self.assertLessEqual(len(second_marker), 24)
        self.assertNotIn('img.example.org', source)
        account.create_page.assert_awaited_once()
        page = account.create_page.await_args.kwargs
        self.assertEqual(page['title'], '中文标题')
        self.assertNotIn('Intro paragraph', page['content'])
        self.assertNotIn('Original English Title', page['content'])
        html = BeautifulSoup(page['content'], 'lxml')
        first_figure, second_figure = html.find_all('figure')
        self.assertEqual(first_figure.find_previous_sibling('p').get_text(), '译文开头。')
        self.assertEqual(first_figure.find_next_sibling('p').get_text(), '译文中段。')
        self.assertIn('img.example.org', first_figure.img['src'])
        self.assertEqual(second_figure.find_previous_sibling('p').get_text(), '译文中段。')
        self.assertIn('img.example.org', second_figure.img['src'])
        self.assertIn('<p><a href="https://example.org/article">Source</a></p>', page['content'])
        send.assert_awaited_once()
        self.assertIn('href="https://telegra.ph/test">中文标题</a>', send.await_args.args[0].html)

    async def test_telegraph_article_restores_dropped_images_and_preserves_source_video(self):
        entry = self.image_article('Closing paragraph. ' * 300 + '<video src="https://example.org/source.mp4"></video>')
        config = build_translation_config('ZH-HANS', 'google')

        async def translate(html, language):
            if html == 'Original English Title':
                return '中文标题'
            return '译文。' * 1500 + '<img src="https://example.com/provider-added.png">'

        account = SimpleNamespace(create_page=AsyncMock(return_value=SimpleNamespace(url='https://telegra.ph/test')))
        with (
            patch.object(translation.env, 'loop', asyncio.get_running_loop()),
            patch.object(Media, 'estimate_message_counts', return_value=1),
            patch.object(translation._google_translator, 'translate_html', side_effect=translate),
            patch.object(tgraph, 'apis', SimpleNamespace(get_account=lambda: account)),
            patch.object(post.MessageDispatcher, 'send_messages', autospec=True),
        ):
            await entry.send_formatted_post(user_id=42, content_processors=[config])

        html = BeautifulSoup(account.create_page.await_args.kwargs['content'], 'lxml')
        figures = html.find_all('figure')
        self.assertEqual(len(figures), 2)
        self.assertTrue(figures[0].find_previous_sibling('p').get_text().startswith('译文。'))
        self.assertIn('first.png', figures[0].img['src'])
        self.assertIn('second.png', figures[1].img['src'])
        self.assertIsNotNone(html.video)
        self.assertTrue(html.video['src'].endswith('https://example.org/source.mp4'))

    async def test_telegraph_size_failure_keeps_translated_title_and_images_on_link_fallback(self):
        entry = self.image_article('Closing paragraph. ' * 300)
        config = build_translation_config('ZH-HANS', 'google')
        account = SimpleNamespace(create_page=AsyncMock(side_effect=TelegraphError('CONTENT_TOO_BIG')))

        async def translate(html, language):
            return '中文标题' if html == 'Original English Title' else '译文。' * 1500

        with (
            patch.object(translation.env, 'loop', asyncio.get_running_loop()),
            patch.object(Media, 'estimate_message_counts', return_value=1),
            patch.object(translation._google_translator, 'translate_html', side_effect=translate),
            patch.object(tgraph, 'apis', SimpleNamespace(get_account=lambda: account)),
            patch.object(post.MessageDispatcher, 'send_messages', autospec=True) as send,
        ):
            await entry.send_formatted_post(user_id=42, content_processors=[config])
            self.assertEqual(account.create_page.await_count, 2)
            await entry.send_formatted_post(user_id=43)

        translated_dispatch, original_dispatch = (call.args[0] for call in send.await_args_list)
        self.assertIn('中文标题 (Original English Title)', translated_dispatch.html)
        self.assertIn('https://example.org/article', translated_dispatch.html)
        self.assertNotIn('Closing paragraph.', translated_dispatch.html)
        self.assertEqual(len(translated_dispatch.media), 2)
        self.assertIn('Original English Title', original_dispatch.html)
        self.assertNotIn('中文标题', original_dispatch.html)

    async def test_message_translation_leaves_images_to_media_attachments(self):
        entry = self.image_article('Closing.')
        config = build_translation_config('ZH-HANS', 'google')

        async def translate(html, language):
            if html == 'Original English Title':
                return '中文标题'
            first, second = re.findall(r'<img src="[^"]*">', html)
            return f'译文开头。<br><br>{first}<br><br>译文中段。<br><br>{second}<br><br>译文结尾。'

        with (
            patch.object(translation.env, 'loop', asyncio.get_running_loop()),
            patch.object(Media, 'estimate_message_counts', return_value=1),
            patch.object(translation._google_translator, 'translate_html', side_effect=translate),
            patch.object(post.MessageDispatcher, 'send_messages', autospec=True) as send,
        ):
            await entry.send_formatted_post(user_id=42, content_processors=[config])

        dispatcher = send.await_args.args[0]
        self.assertNotIn('<img', dispatcher.html)
        self.assertIn('译文开头。\n\n译文中段。\n\n译文结尾。', dispatcher.html)
        self.assertEqual(len(dispatcher.media), 2)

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
