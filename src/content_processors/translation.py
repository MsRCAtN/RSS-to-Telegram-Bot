#  RSS to Telegram Bot
#  Copyright (C) 2026  Rongrong <i@rong.moe>
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU Affero General Public License as
#  published by the Free Software Foundation, either version 3 of the
#  License, or (at your option) any later version.

from __future__ import annotations

import re
from typing import Optional

import aiohttp
from aiohttp_socks import ProxyConnector

from .. import env
from ..compat import ssl_create_default_context
from ..log import getLogger
from ..web.req import PROXY
from .base import ContentProcessorContext, ContentProcessorConfigError
from .google import GoogleTranslator

logger = getLogger('RSStT.content_processors.translation')

TYPE = 'translation'
PROVIDER_DEEPL = 'deepl'
PROVIDER_GOOGLE = 'google'
PROVIDER_OPENAI_COMPATIBLE = 'openai-compatible'
DEFAULT_PROVIDER = PROVIDER_OPENAI_COMPATIBLE
PROVIDER_CHOICES = {
    'o': (PROVIDER_OPENAI_COMPATIBLE, 'OpenAI-compatible'),
    'l': (PROVIDER_DEEPL, 'DeepL'),
    'g': (PROVIDER_GOOGLE, 'Google Translate'),
}
TRANSLATION_PROVIDERS = {provider for provider, _ in PROVIDER_CHOICES.values()}
TARGET_LANGUAGE = re.compile(r'[A-Z]{2,3}(?:-[A-Z0-9]{2,8})*')
SSL_CONTEXT = ssl_create_default_context() if env.VERIFY_TLS else False
_google_translator = GoogleTranslator(env.HTTP_TIMEOUT)


def is_provider_configured(provider: str) -> bool:
    if provider == PROVIDER_GOOGLE:
        return True
    if provider == PROVIDER_DEEPL:
        return bool(env.DEEPL_AUTH_KEY and env.DEEPL_API_URL)
    if provider == PROVIDER_OPENAI_COMPATIBLE:
        return bool(env.OPENAI_COMPAT_TRANSLATION_API_KEY
                    and env.OPENAI_COMPAT_TRANSLATION_BASE_URL
                    and env.OPENAI_COMPAT_TRANSLATION_MODEL)
    return False


def build_translation_config(target_lang: str, provider: str = DEFAULT_PROVIDER) -> dict[str, str]:
    target_lang = target_lang.strip().upper().replace('_', '-')
    provider = provider.strip().lower()
    if not TARGET_LANGUAGE.fullmatch(target_lang):
        raise ContentProcessorConfigError('Invalid target language code')
    if provider not in TRANSLATION_PROVIDERS:
        raise ContentProcessorConfigError(f'Unknown translation provider: {provider}')
    return {
        'type': TYPE,
        'provider': provider,
        'target_lang': target_lang,
    }


def parse_translation_config(config: dict) -> dict[str, str]:
    target_lang = config.get('target_lang')
    provider = config.get('provider') or DEFAULT_PROVIDER
    if provider == 'deepseek':
        provider = DEFAULT_PROVIDER
    if not isinstance(target_lang, str) or not isinstance(provider, str):
        raise ContentProcessorConfigError('Translation provider and target language must be strings')
    return build_translation_config(target_lang, provider)


def summarize_translation_config(config: dict) -> Optional[str]:
    if config.get('type') != TYPE:
        return None
    try:
        normalized = parse_translation_config(config)
    except ContentProcessorConfigError:
        return None
    return f"{normalized['provider']}:{normalized['target_lang']}"


class TranslationProcessor:
    def __init__(self, config: dict):
        normalized = parse_translation_config(config)
        self.provider = normalized['provider']
        self.target_lang = normalized['target_lang']

    async def process(self, html: str, context: ContentProcessorContext) -> Optional[str]:
        if self.provider == PROVIDER_DEEPL:
            translated_html = await self._translate_with_deepl(html)
        elif self.provider == PROVIDER_GOOGLE:
            translated_html = await _google_translator.translate_html(html, self.target_lang)
        elif self.provider == PROVIDER_OPENAI_COMPATIBLE:
            translated_html = await self._translate_with_openai_compatible(html)
        else:
            raise ContentProcessorConfigError(f'Unknown translation provider: {self.provider}')
        if not translated_html:
            return None
        return f'<b>Translation ({self.target_lang})</b>\n{translated_html}'

    async def _translate_with_deepl(self, html: str) -> str:
        if not env.DEEPL_AUTH_KEY or not env.DEEPL_API_URL:
            raise ContentProcessorConfigError('DeepL is not configured')

        payload = {
            'text': [html],
            'target_lang': self.target_lang,
            'tag_handling': 'html',
        }
        if env.DEEPL_TAG_HANDLING_VERSION:
            payload['tag_handling_version'] = env.DEEPL_TAG_HANDLING_VERSION

        headers = {
            'Authorization': f'DeepL-Auth-Key {env.DEEPL_AUTH_KEY}',
            'Content-Type': 'application/json',
            'User-Agent': env.USER_AGENT,
        }
        timeout = aiohttp.ClientTimeout(total=env.HTTP_TIMEOUT)
        connector = ProxyConnector.from_url(PROXY, ssl=SSL_CONTEXT) if PROXY else aiohttp.TCPConnector(ssl=SSL_CONTEXT)
        async with aiohttp.ClientSession(headers=headers, timeout=timeout, connector=connector) as session:
            async with session.post(env.DEEPL_API_URL, json=payload) as response:
                if response.status != 200:
                    raise RuntimeError(f'DeepL returned HTTP {response.status}')
                response_json = await response.json()

        translations = response_json.get('translations')
        if not translations or not isinstance(translations, list):
            raise RuntimeError('DeepL response does not contain translations')
        translated_text = translations[0].get('text')
        if not isinstance(translated_text, str):
            raise RuntimeError('DeepL response translation text is invalid')
        return translated_text

    async def _translate_with_openai_compatible(self, html: str) -> str:
        if not is_provider_configured(self.provider):
            raise ContentProcessorConfigError(f'{self.provider} translation provider is not configured')

        payload = {
            'model': env.OPENAI_COMPAT_TRANSLATION_MODEL,
            'messages': [
                {
                    'role': 'system',
                    'content': env.OPENAI_COMPAT_TRANSLATION_SYSTEM_PROMPT,
                },
                {
                    'role': 'user',
                    'content': (
                        f'Target language: {self.target_lang}\n\n'
                        f'HTML:\n{html}'
                    ),
                },
            ],
            'temperature': 0,
        }
        headers = {
            'Authorization': f'Bearer {env.OPENAI_COMPAT_TRANSLATION_API_KEY}',
            'Content-Type': 'application/json',
            'User-Agent': env.USER_AGENT,
        }
        endpoint = env.OPENAI_COMPAT_TRANSLATION_BASE_URL.rstrip('/') + '/chat/completions'
        timeout = aiohttp.ClientTimeout(total=env.HTTP_TIMEOUT)
        connector = ProxyConnector.from_url(PROXY, ssl=SSL_CONTEXT) if PROXY else aiohttp.TCPConnector(ssl=SSL_CONTEXT)
        async with aiohttp.ClientSession(headers=headers, timeout=timeout, connector=connector) as session:
            async with session.post(endpoint, json=payload) as response:
                if response.status != 200:
                    raise RuntimeError(
                        f'OpenAI-compatible translation provider returned HTTP {response.status}'
                    )
                response_json = await response.json()

        choices = response_json.get('choices')
        if not choices or not isinstance(choices, list):
            raise RuntimeError('OpenAI-compatible translation response does not contain choices')
        content = choices[0].get('message', {}).get('content')
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, list):
            text_parts = [
                item.get('text')
                for item in content
                if isinstance(item, dict) and item.get('type') == 'text' and isinstance(item.get('text'), str)
            ]
            if text_parts:
                return ''.join(text_parts).strip()
        raise RuntimeError('OpenAI-compatible translation response content is invalid')
