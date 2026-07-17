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

from bs4 import BeautifulSoup
from telethon.tl.types import (
    MessageEntityBlockquote,
    MessageEntityBold,
    MessageEntityCode,
    MessageEntityTextUrl,
)

original_argv = sys.argv
sys.argv = sys.argv[:1]
try:
    from src.parsing.html_parser import Parser
    from src.parsing.splitter import html_to_telegram_split
finally:
    sys.argv = original_argv


class TelegramHtmlParserTests(unittest.IsolatedAsyncioTestCase):
    def test_expandable_blockquote_becomes_collapsed_entity(self):
        chunks = html_to_telegram_split(
            'Translated body\n<blockquote expandable>Original body</blockquote>',
        )

        self.assertEqual(len(chunks), 1)
        plain_text, entities = chunks[0]
        blockquotes = [entity for entity in entities if isinstance(entity, MessageEntityBlockquote)]
        self.assertEqual(plain_text, 'Translated body\nOriginal body')
        self.assertEqual(len(blockquotes), 1)
        self.assertTrue(blockquotes[0].collapsed)

    def test_regular_blockquote_remains_expanded(self):
        _, entities = html_to_telegram_split('<blockquote>Quoted text</blockquote>')[0]
        blockquote = next(entity for entity in entities if isinstance(entity, MessageEntityBlockquote))

        self.assertFalse(blockquote.collapsed)

    def test_expandable_blockquote_drops_unsupported_nested_entities(self):
        _, entities = html_to_telegram_split(
            '<blockquote expandable>'
            '<b>Bold</b> <a href="https://example.com">Link</a> <code>Code</code>'
            '</blockquote>',
        )[0]

        self.assertTrue(any(isinstance(entity, MessageEntityBold) for entity in entities))
        self.assertFalse(any(isinstance(entity, MessageEntityTextUrl) for entity in entities))
        self.assertFalse(any(isinstance(entity, MessageEntityCode) for entity in entities))

    def test_nested_blockquote_keeps_text_under_the_outer_collapsed_entity(self):
        plain_text, entities = html_to_telegram_split(
            '<blockquote expandable>'
            'Original <blockquote>Quoted text</blockquote> tail'
            '</blockquote>',
        )[0]

        blockquotes = [entity for entity in entities if isinstance(entity, MessageEntityBlockquote)]
        self.assertEqual(plain_text, 'Original Quoted text tail')
        self.assertEqual(len(blockquotes), 1)
        self.assertTrue(blockquotes[0].collapsed)

    async def test_html_normalization_preserves_expandable_blockquote(self):
        parser = Parser('<p>Translated body</p><blockquote expandable><p>Original body</p></blockquote>')
        parser.soup = BeautifulSoup(parser.html, 'lxml')
        parser.html_tree.content = await parser._parse_item(parser.soup)
        parser.parsed = True

        normalized_html = parser.get_parsed_html()
        _, entities = html_to_telegram_split(normalized_html)[0]
        blockquote = next(entity for entity in entities if isinstance(entity, MessageEntityBlockquote))

        self.assertIn('expandable', normalized_html)
        self.assertTrue(blockquote.collapsed)

    def test_split_expandable_blockquote_keeps_each_chunk_collapsed(self):
        chunks = html_to_telegram_split(
            f'<blockquote expandable>{"original " * 700}</blockquote>',
            length_limit_head=512,
        )

        self.assertGreater(len(chunks), 1)
        for _, entities in chunks:
            blockquote = next(entity for entity in entities if isinstance(entity, MessageEntityBlockquote))
            self.assertTrue(blockquote.collapsed)


if __name__ == '__main__':
    unittest.main()
