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

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import re
from collections.abc import Awaitable, Callable

from ..web.req import request
from ..web.utils import WebResponse


# The undocumented browser protocol uses a fixed public web-client identifier.
_GOOGLE_TRANSLATE_URL = 'https://translate-pa.googleapis.com/v1/translateHtml'
_GOOGLE_WEB_CLIENT_ID = 'AIzaSyATBXajvzQLTDHEQbcpq0Ihe0vWDHmO520'
# Larger values allow bigger single-request HTML payloads before splitting into chunks.
_GOOGLE_CHUNK_TRIGGER_SIZE = 32 * 1024
# Larger values send more HTML bytes per chunk request when chunking is triggered.
_GOOGLE_CHUNK_SIZE = 20 * 1024
_GOOGLE_MAX_REQUEST_SIZE = 100 * 1024
_GOOGLE_MAX_RESPONSE_SIZE = 512 * 1024

_VOID_TAGS = frozenset({
    'area', 'base', 'br', 'col', 'embed', 'hr', 'img', 'input',
    'link', 'meta', 'param', 'source', 'track', 'wbr',
})
_BLOCK_TAGS = frozenset({
    'blockquote', 'div', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6',
    'hr', 'li', 'ol', 'p', 'pre', 'section', 'table', 'tr', 'ul',
})
_HTML_TOKEN_RE = re.compile(
    r'<!--[\s\S]*?-->'
    r'|<![^>]*>'
    r'|<\s*(?P<closing>/?)\s*(?P<tag>[a-zA-Z][a-zA-Z0-9]*)\b(?P<attrs>[^>]*)>'
    r'|&(?:#\d+|#x[0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]+);'
    r'|\n\n+'
    r'|\n'
    r'|[。！？；]+|[.!?;]+\s+'
    r'|\s+'
    r'|[^\s<&。！？；.!?;]+'
)
_TRAILING_BR_RE = re.compile(r'(?:<br\s*/?>)+$', re.I)
_ENDS_WITH_BR_RE = re.compile(r'<br\s*/?>\s*$', re.I)


@dataclass(frozen=True)
class _SplitCandidate:
    pos: int
    level: int
    open_tags: tuple[tuple[str, str], ...]
    total_bytes: int


def _closing_tags_html(open_tags: tuple[tuple[str, str], ...] | list[tuple[str, str]]) -> str:
    return ''.join(f'</{name}>' for name, _ in reversed(open_tags))


def _closing_tags_bytes(open_tags: tuple[tuple[str, str], ...] | list[tuple[str, str]]) -> int:
    return sum(len(name) + 3 for name, _ in open_tags)


def _slice_plain_text_by_utf8(text: str, max_bytes: int) -> int:
    used = 0
    for idx, ch in enumerate(text):
        ch_bytes = len(ch.encode('utf-8'))
        if used + ch_bytes > max_bytes:
            return idx
        used += ch_bytes
    return len(text)


def _split_html_chunks(html: str, max_chunk_bytes: int = _GOOGLE_CHUNK_SIZE) -> list[str]:
    if not html or len(html.encode('utf-8')) <= max_chunk_bytes:
        return [html]

    tokens = list(_HTML_TOKEN_RE.finditer(html))
    chunks: list[str] = []
    open_tags: list[tuple[str, str]] = []
    token_idx = 0
    char_offset = 0

    while token_idx < len(tokens):
        chunk_open_tags = tuple(open_tags)
        reopen_prefix = ''.join(raw for _, raw in chunk_open_tags)
        reopen_prefix_bytes = len(reopen_prefix.encode('utf-8'))
        if reopen_prefix_bytes + _closing_tags_bytes(chunk_open_tags) >= max_chunk_bytes:
            raise GoogleTranslationError('Google Translate HTML nesting exceeds 20 KiB chunk limit')

        chunk_start = char_offset if char_offset > tokens[token_idx].start() else tokens[token_idx].start()
        content_bytes = 0
        candidates: list[_SplitCandidate] = []
        prev_was_br = False
        split_done = False

        while token_idx < len(tokens):
            match = tokens[token_idx]
            token_start = max(match.start(), char_offset)
            token_end = match.end()
            token_str = html[token_start:token_end]
            token_bytes = len(token_str.encode('utf-8'))

            tag = match.group('tag') if token_start == match.start() else None
            is_plain_text = tag is None and not token_str.startswith(('<', '&'))
            next_open_tags = open_tags.copy()
            boundary_level = 1

            if tag is not None:
                tag_lower = tag.lower()
                is_closing = bool(match.group('closing'))
                if is_closing:
                    for idx in range(len(next_open_tags) - 1, -1, -1):
                        if next_open_tags[idx][0] == tag_lower:
                            del next_open_tags[idx:]
                            break
                    boundary_level = 4 if tag_lower in _BLOCK_TAGS else 2
                    prev_was_br = False
                elif tag_lower in _VOID_TAGS or match.group('attrs').rstrip().endswith('/'):
                    if tag_lower == 'br':
                        boundary_level = 4 if prev_was_br else 3
                        prev_was_br = True
                    elif tag_lower == 'hr':
                        boundary_level = 4
                        prev_was_br = False
                    else:
                        boundary_level = 2
                        prev_was_br = False
                else:
                    next_open_tags.append((tag_lower, token_str))
                    boundary_level = 0
                    prev_was_br = False
            else:
                prev_was_br = False
                if token_str.startswith('\n\n'):
                    boundary_level = 4
                elif token_str == '\n' or token_str[0] in '。！？；.!?;':
                    boundary_level = 3
                elif token_str[0].isspace():
                    boundary_level = 2
                else:
                    boundary_level = 1

            close_bytes = _closing_tags_bytes(next_open_tags)
            total_bytes = reopen_prefix_bytes + content_bytes + token_bytes + close_bytes

            if total_bytes <= max_chunk_bytes:
                content_bytes += token_bytes
                open_tags = next_open_tags
                if boundary_level > 0:
                    candidates.append(_SplitCandidate(
                        pos=token_end,
                        level=boundary_level,
                        open_tags=tuple(open_tags),
                        total_bytes=total_bytes,
                    ))
                token_idx += 1
                char_offset = 0
                continue

            half_limit = max_chunk_bytes // 2
            second_half = [c for c in candidates if c.total_bytes >= half_limit]
            shallower = [c for c in candidates if len(c.open_tags) < len(open_tags)]

            if second_half:
                best = max(second_half, key=lambda c: (-len(c.open_tags), c.level, c.pos))
            elif shallower:
                best = max(shallower, key=lambda c: (-len(c.open_tags), c.level, c.pos))
            elif is_plain_text:
                avail = max_chunk_bytes - reopen_prefix_bytes - content_bytes - _closing_tags_bytes(open_tags)
                slice_chars = _slice_plain_text_by_utf8(token_str, avail)
                if slice_chars > 0:
                    split_pos = token_start + slice_chars
                    chunks.append(reopen_prefix + html[chunk_start:split_pos] + _closing_tags_html(open_tags))
                    char_offset = split_pos
                    split_done = True
                    break
                best = max(candidates, key=lambda c: (-len(c.open_tags), c.level, c.pos)) if candidates else None
            else:
                best = max(candidates, key=lambda c: (-len(c.open_tags), c.level, c.pos)) if candidates else None

            if best is None:
                raise GoogleTranslationError('Google Translate HTML token exceeds 20 KiB chunk limit')

            chunks.append(reopen_prefix + html[chunk_start:best.pos] + _closing_tags_html(best.open_tags))
            open_tags = list(best.open_tags)
            char_offset = best.pos
            while token_idx > 0 and tokens[token_idx].start() >= best.pos:
                token_idx -= 1
            if tokens[token_idx].end() <= best.pos:
                token_idx += 1
                char_offset = 0
            split_done = True
            break

        if not split_done and chunk_start < len(html):
            chunks.append(reopen_prefix + html[chunk_start:] + _closing_tags_html(open_tags))
            break

    return chunks


def _google_target_language(target_lang: str) -> str:
    language, *subtags = target_lang.lower().split('-')
    if language != 'zh':
        return language
    if 'hans' in subtags:
        return 'zh-CN'
    if {'hant', 'hk', 'mo', 'tw'}.intersection(subtags):
        return 'zh-TW'
    return 'zh-CN'


class GoogleTranslationError(RuntimeError):
    pass


class GoogleTranslator:
    def __init__(self, timeout: float, request_func: Callable[..., Awaitable[WebResponse]] = request):
        self._timeout = timeout
        self._request = request_func

    async def translate_html(self, html: str, target_lang: str) -> str:
        target = _google_target_language(target_lang)
        chunks = (
            _split_html_chunks(html, _GOOGLE_CHUNK_SIZE)
            if len(html.encode('utf-8')) > _GOOGLE_CHUNK_TRIGGER_SIZE
            else [html]
        )
        translated_chunks = []
        for index, chunk in enumerate(chunks):
            translated_chunk = await self._translate_chunk(chunk, target)
            if index < len(chunks) - 1:
                trailing_br = _TRAILING_BR_RE.search(chunk)
                if trailing_br and not _ENDS_WITH_BR_RE.search(translated_chunk):
                    translated_chunk += trailing_br.group(0)
            translated_chunks.append(translated_chunk)
        return ''.join(translated_chunks)

    async def _translate_chunk(self, html: str, target: str) -> str:
        payload = [[[html], 'auto', target], 'wt_lib']
        if len(json.dumps(payload).encode('utf-8')) > _GOOGLE_MAX_REQUEST_SIZE:
            raise GoogleTranslationError('Google Translate request body exceeds 100 KiB')

        response = await asyncio.wait_for(
            self._request(
                method='POST',
                url=_GOOGLE_TRANSLATE_URL,
                timeout=self._timeout,
                headers={
                    'X-Goog-API-Key': _GOOGLE_WEB_CLIENT_ID,
                    'Content-Type': 'application/json+protobuf',
                },
                json_data=payload,
                decode=True,
                max_size=_GOOGLE_MAX_RESPONSE_SIZE,
                read_to_limit=True,
                intended_content_type='application/json',
                allow_redirects=False,
            ),
            timeout=self._timeout,
        )
        if response.status != 200:
            raise GoogleTranslationError(f'Google Translate returned HTTP {response.status}')

        try:
            translations = json.loads(response.content)[0]
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise GoogleTranslationError('Invalid Google Translate response') from error
        if not isinstance(translations, list) or not all(isinstance(part, str) for part in translations):
            raise GoogleTranslationError('Invalid Google Translate response')
        translated = ' '.join(translations)
        if not translated.strip():
            raise GoogleTranslationError('Empty Google Translate response')
        return translated
