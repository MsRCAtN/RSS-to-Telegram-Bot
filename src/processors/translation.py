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
from html import escape
from typing import Any, Optional, Protocol

from bs4 import BeautifulSoup

from .base import Processor
from .models import PostContent, TranslationConfig

DEEPL_API_FREE_URL = 'https://api-free.deepl.com/v2/translate'
DEEPL_API_PRO_URL = 'https://api.deepl.com/v2/translate'
DEEPL_MAX_REQUEST_SIZE = 128 * 1024
DEEPL_MAX_RESPONSE_SIZE = 512 * 1024
DEEPL_MAX_ATTEMPTS = 2
DEEPL_RETRYABLE_STATUSES = {429, *range(500, 600)}
DEEPL_CONCURRENCY = 4

# This is an undocumented Google web-client protocol. Keep its header, payload, and response shape covered by tests.
GOOGLE_TRANSLATE_URL = 'https://translate-pa.googleapis.com/v1/translateHtml'
# This fixed public web-client key is part of the protocol, not a deployment credential.
GOOGLE_TRANSLATE_API_KEY = 'AIzaSyATBXajvzQLTDHEQbcpq0Ihe0vWDHmO520'
GOOGLE_MAX_REQUEST_SIZE = 100 * 1024
GOOGLE_MAX_RESPONSE_SIZE = 512 * 1024
GOOGLE_CONCURRENCY = 4
TRANSLATION_TITLE_CONTAINER_ID = 'rsstt-translation-title'
TRANSLATION_CONTENT_CONTAINER_ID = 'rsstt-translation-content'

TRANSLATION_PROVIDERS = {'deepl', 'google'}
GOOGLE_TARGET_LANGUAGE_ALIASES = {
    'ZH': 'zh-CN',
    'ZH-CN': 'zh-CN',
    'ZH-HANS': 'zh-CN',
    'ZH-HANT': 'zh-TW',
    'ZH-HK': 'zh-TW',
    'ZH-TW': 'zh-TW',
}


async def _default_request(**kwargs):
    from ..web.req import request

    return await request(**kwargs)


class TranslationError(Exception):
    pass


class TranslationContentTooLargeError(TranslationError):
    pass


class TranslationResponseError(TranslationError):
    def __init__(self, status: int, reason: Optional[str] = None, provider: Optional[str] = None):
        super().__init__(status, reason, provider)
        self.status = status
        self.reason = reason
        self.provider = provider or 'Translation provider'

    def __str__(self) -> str:
        return f'{self.provider} request failed with HTTP {self.status}' + \
            (f' ({self.reason})' if self.reason else '')


class HtmlTranslator(Protocol):
    async def translate_html(self, html: str, target_lang: str) -> str:
        ...


class DeepLTranslator:
    def __init__(
            self,
            auth_key: str,
            timeout: float,
            request_func: Callable[..., Awaitable[Any]] = _default_request,
            sleep_func: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ):
        if not auth_key:
            raise ValueError('DeepL auth key is required')
        self._auth_key = auth_key
        self._timeout = timeout
        self._request = request_func
        self._sleep = sleep_func
        self._endpoint = DEEPL_API_FREE_URL if auth_key.endswith(':fx') else DEEPL_API_PRO_URL
        self._semaphore = asyncio.BoundedSemaphore(DEEPL_CONCURRENCY)

    async def translate_html(self, html: str, target_lang: str) -> str:
        return await asyncio.wait_for(self._translate_html(html, target_lang), timeout=self._timeout)

    async def _translate_html(self, html: str, target_lang: str) -> str:
        payload = {
            'text': [html],
            'target_lang': target_lang,
            'tag_handling': 'html',
            'tag_handling_version': 'v2',
        }
        if len(json.dumps(payload).encode('utf-8')) > DEEPL_MAX_REQUEST_SIZE:
            raise TranslationContentTooLargeError('DeepL request body exceeds 128 KiB')

        for attempt in range(DEEPL_MAX_ATTEMPTS):
            response = await self._request(
                method='POST',
                url=self._endpoint,
                timeout=self._timeout,
                semaphore=self._semaphore,
                headers={
                    'Authorization': f'DeepL-Auth-Key {self._auth_key}',
                    'Content-Type': 'application/json',
                },
                json_data=payload,
                decode=True,
                max_size=DEEPL_MAX_RESPONSE_SIZE,
                intended_content_type='application/json',
                allow_redirects=False,
            )
            if response.status == 200:
                try:
                    translations = json.loads(response.content)['translations']
                    translated_html = translations[0]['text']
                except (KeyError, IndexError, TypeError, json.JSONDecodeError) as e:
                    raise TranslationResponseError(response.status, 'invalid response', 'DeepL') from e
                if not isinstance(translated_html, str) or not translated_html.strip():
                    raise TranslationResponseError(response.status, 'empty translation', 'DeepL')
                return translated_html

            if response.status in DEEPL_RETRYABLE_STATUSES and attempt + 1 < DEEPL_MAX_ATTEMPTS:
                await self._sleep(0.5 * (2 ** attempt))
                continue
            raise TranslationResponseError(response.status, response.reason, 'DeepL')

        raise AssertionError('DeepL retry loop ended without a result')


def _google_target_language(target_lang: str) -> str:
    normalized_target = target_lang.upper()
    return GOOGLE_TARGET_LANGUAGE_ALIASES.get(normalized_target, normalized_target.partition('-')[0].lower())


class GoogleTranslator:
    def __init__(
            self,
            timeout: float,
            request_func: Callable[..., Awaitable[Any]] = _default_request,
    ):
        self._timeout = timeout
        self._request = request_func
        self._semaphore = asyncio.BoundedSemaphore(GOOGLE_CONCURRENCY)

    async def translate_html(self, html: str, target_lang: str) -> str:
        return await asyncio.wait_for(self._translate_html(html, target_lang), timeout=self._timeout)

    async def _translate_html(self, html: str, target_lang: str) -> str:
        payload = [[[html], 'auto', _google_target_language(target_lang)], 'wt_lib']
        if len(json.dumps(payload).encode('utf-8')) > GOOGLE_MAX_REQUEST_SIZE:
            raise TranslationContentTooLargeError('Google Translate request body exceeds the 100 KiB safety limit')

        response = await self._request(
            method='POST',
            url=GOOGLE_TRANSLATE_URL,
            timeout=self._timeout,
            semaphore=self._semaphore,
            headers={
                'X-Goog-API-Key': GOOGLE_TRANSLATE_API_KEY,
                'Content-Type': 'application/json+protobuf',
            },
            json_data=payload,
            decode=True,
            max_size=GOOGLE_MAX_RESPONSE_SIZE,
            intended_content_type='application/json',
            allow_redirects=False,
        )
        if response.status != 200:
            raise TranslationResponseError(response.status, response.reason, 'Google Translate')

        try:
            translations = json.loads(response.content)[0]
            if not isinstance(translations, list) or not all(
                    isinstance(translation, str) for translation in translations
            ):
                raise TypeError('translations must be a list of strings')
            translated_html = ' '.join(translations)
        except (KeyError, IndexError, TypeError, json.JSONDecodeError) as e:
            raise TranslationResponseError(
                response.status, 'invalid response', 'Google Translate',
            ) from e
        if not translated_html.strip():
            raise TranslationResponseError(
                response.status, 'empty translation', 'Google Translate',
            )
        return translated_html


def create_html_translator(
        provider: Optional[str],
        deepl_auth_key: Optional[str],
        timeout: float,
) -> Optional[HtmlTranslator]:
    normalized_provider = provider.strip().lower() if provider else None
    if normalized_provider not in TRANSLATION_PROVIDERS | {None}:
        raise ValueError(f'Unsupported translation provider: {provider}')

    if normalized_provider == 'deepl':
        return DeepLTranslator(deepl_auth_key, timeout) if deepl_auth_key else None
    if normalized_provider == 'google':
        return GoogleTranslator(timeout)
    if deepl_auth_key:
        return DeepLTranslator(deepl_auth_key, timeout)
    return None


def _html_fragment(html: str, protect_code: bool) -> str:
    soup = BeautifulSoup(html, 'lxml')
    if protect_code:
        for tag in soup.find_all(('pre', 'code', 'kbd', 'samp')):
            tag['translate'] = 'no'
    else:
        for tag in soup.find_all(attrs={'translate': 'no'}):
            tag.attrs.pop('translate', None)
    return soup.body.decode_contents() if soup.body else str(soup)


def _translation_source(content: PostContent, has_title: bool) -> str:
    source_html = _html_fragment(content.html, protect_code=True)
    if not has_title:
        return source_html
    return (
        f'<div id="{TRANSLATION_TITLE_CONTAINER_ID}">{escape(content.title)}</div>'
        f'<div id="{TRANSLATION_CONTENT_CONTAINER_ID}">{source_html}</div>'
    )


def _translated_title_and_html(translated_html: str, has_title: bool) -> tuple[Optional[str], str]:
    if not has_title:
        return None, _html_fragment(translated_html, protect_code=False).strip()

    soup = BeautifulSoup(translated_html, 'lxml')
    title_container = soup.find(id=TRANSLATION_TITLE_CONTAINER_ID)
    content_container = soup.find(id=TRANSLATION_CONTENT_CONTAINER_ID)
    if title_container is None or content_container is None:
        raise TranslationResponseError(200, 'translation containers are missing')

    translated_title = title_container.get_text(' ', strip=True)
    translated_body = _html_fragment(content_container.decode_contents(), protect_code=False).strip()
    if not translated_title:
        raise TranslationResponseError(200, 'empty translated title')
    return translated_title, translated_body


class TranslationProcessor(Processor[TranslationConfig]):
    type_name = 'translate'

    def __init__(self, translator: HtmlTranslator):
        self._translator = translator

    async def process(self, content: PostContent, config: TranslationConfig) -> PostContent:
        has_title = bool(content.title and content.title.strip())
        if not content.html.strip() and not has_title:
            return content

        source_html = _translation_source(content, has_title)
        translated_html = await self._translator.translate_html(source_html, config.target_lang)
        translated_title, translated_body = _translated_title_and_html(translated_html, has_title)
        if content.html.strip() and not translated_body:
            raise TranslationResponseError(200, 'empty HTML fragment')

        normalized_original = _html_fragment(content.html, protect_code=False).strip()
        if (
                translated_body == normalized_original
                and (not has_title or translated_title == content.title.strip())
        ):
            return content

        output_parts = []
        if has_title:
            output_parts.append(f'<p>{escape(content.title)}</p>')
        if translated_body:
            output_parts.append(translated_body)
        if content.html.strip():
            if output_parts:
                output_parts.append('<hr>')
            output_parts.append(f'<blockquote expandable>{content.html}</blockquote>')

        return PostContent(
            html=''.join(output_parts),
            title=translated_title if has_title else content.title,
        )
