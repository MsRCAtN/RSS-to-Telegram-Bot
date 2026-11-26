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
import json
from collections.abc import Awaitable, Callable

from ..web.req import request
from ..web.utils import WebResponse


# The undocumented browser protocol uses a fixed public web-client identifier.
_GOOGLE_TRANSLATE_URL = 'https://translate-pa.googleapis.com/v1/translateHtml'
_GOOGLE_WEB_CLIENT_ID = 'AIzaSyATBXajvzQLTDHEQbcpq0Ihe0vWDHmO520'
_GOOGLE_MAX_REQUEST_SIZE = 100 * 1024
_GOOGLE_MAX_RESPONSE_SIZE = 512 * 1024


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
