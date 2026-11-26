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

original_argv = sys.argv
sys.argv = sys.argv[:1]
try:
    from src.web import req
finally:
    sys.argv = original_argv

norm_callback = getattr(req, '__norm_callback')


class ChunkedContent:
    def __init__(self, *chunks: bytes):
        self.chunks = list(chunks)
        self.read_count = 0

    async def read(self, size: int) -> bytes:
        self.read_count += 1
        if not self.chunks:
            return b''
        chunk = self.chunks.pop(0)
        if len(chunk) > size:
            self.chunks.insert(0, chunk[size:])
        return chunk[:size]


class FakeResponse:
    def __init__(self, *chunks: bytes, content_type: str = 'application/json'):
        self.headers = {'Content-Type': content_type}
        self.content = ChunkedContent(*chunks)

    def get_encoding(self) -> str:
        return 'utf-8'


class ResponseBodyTests(unittest.IsolatedAsyncioTestCase):
    async def test_default_limited_read_does_not_wait_for_later_chunks(self):
        response = FakeResponse(b'<title>Article</title>', b'<body>More data</body>')

        body = await norm_callback(response, max_size=1024)

        self.assertEqual(body, b'<title>Article</title>')
        self.assertEqual(response.content.read_count, 1)

    async def test_limited_read_collects_chunks_until_eof(self):
        response = FakeResponse(b'["trans', b'lated"]')

        body = await norm_callback(
            response,
            decode=True,
            max_size=1024,
            intended_content_type='application/json',
            read_to_limit=True,
        )

        self.assertEqual(body, '["translated"]')
        self.assertEqual(response.content.read_count, 3)

    async def test_limited_read_stops_at_the_size_limit(self):
        response = FakeResponse(b'ab', b'cd', b'ef')

        body = await norm_callback(response, max_size=5, read_to_limit=True)

        self.assertEqual(body, b'abcde')
        self.assertEqual(response.content.read_count, 3)
        self.assertEqual(response.content.chunks, [b'f'])


if __name__ == '__main__':
    unittest.main()
