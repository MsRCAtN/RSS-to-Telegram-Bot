#!/usr/bin/env python3

#  RSS to Telegram Bot
#  Copyright (C) 2026  Rongrong <i@rong.moe>
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU Affero General Public License as
#  published by the Free Software Foundation, either version 3 of the
#  License, or (at your option) any later version.

from __future__ import annotations

import argparse
import html as html_utils
import os
import sys
import tempfile
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Optional

DEFAULT_OPML_URL = (
    'https://gist.github.com/emschwartz/e6d2bf860ccc367fe37ff953ba6de66b/raw/'
    '426957f043dc0054f95aae6c19de1d0b4ecc2bb2/hn-popular-blogs-2025.opml'
)
PROJECT_ROOT = Path(__file__).resolve().parents[1]
MANAGER_SPLIT_CHARS = ',; \n\t'
DOT_ENV_PATH = PROJECT_ROOT / '.env'
OPENAI_COMPAT_KEYS = ('OPENAI_COMPAT_TRANSLATION_API_KEY', 'DEEPSEEK_API_KEY')
PROVIDER_CONFIGURATION = {
    'google': (),
    'openai-compatible': (
        OPENAI_COMPAT_KEYS,
        ('OPENAI_COMPAT_TRANSLATION_BASE_URL',),
        ('OPENAI_COMPAT_TRANSLATION_MODEL',),
    ),
    'deepl': (('DEEPL_AUTH_KEY',),),
}
DOTENV_SETTINGS = {
    *OPENAI_COMPAT_KEYS,
    'OPENAI_COMPAT_TRANSLATION_BASE_URL', 'OPENAI_COMPAT_TRANSLATION_MODEL',
    'OPENAI_COMPAT_TRANSLATION_SYSTEM_PROMPT',
    'DEEPL_AUTH_KEY', 'DEEPL_API_URL', 'DEEPL_TAG_HANDLING_VERSION',
    'TOKEN', 'MANAGER', 'API_ID', 'API_HASH',
    'T_PROXY', 'R_PROXY', 'SOCKS_PROXY', 'socks_proxy',
    'HTTP_PROXY', 'http_proxy', 'HTTPS_PROXY', 'https_proxy',
}


def load_project_dotenv():
    from src.translation_env import dotenv_settings

    settings = dotenv_settings(DOT_ENV_PATH)
    if any(key in os.environ for key in OPENAI_COMPAT_KEYS):
        for key in OPENAI_COMPAT_KEYS:
            settings.pop(key, None)
    for key in DOTENV_SETTINGS & settings.keys():
        os.environ.setdefault(key, settings[key])


def missing_provider_settings(provider: str) -> tuple[str, ...]:
    return tuple(
        ' or '.join(keys)
        for keys in PROVIDER_CONFIGURATION[provider]
        if not any(os.environ.get(key) for key in keys)
    )


def env_help(
        provider: str,
        mode: str,
        chat_id: Optional[int] = None,
        telegram_backend: str = 'bot-api',
        read_dotenv: bool = True,
) -> str:
    help_lines = []
    if settings := missing_provider_settings(provider):
        help_lines.append(
            f"Set {', '.join(settings)} in the environment or project .env before running this script."
        )
    if mode == 'bot':
        required_bot_vars = ['TOKEN']
        if chat_id is None:
            required_bot_vars.append('MANAGER')
        missing_bot_vars = [key for key in required_bot_vars if not os.environ.get(key)]
        if missing_bot_vars:
            help_lines.append(f"Bot mode also requires {', '.join(missing_bot_vars)} in the environment or project .env.")
        if telegram_backend == 'telethon' and not (os.environ.get('API_ID') and os.environ.get('API_HASH')):
            help_lines.append(
                'Set API_ID and API_HASH to avoid Telegram rejecting the built-in sample API credentials.'
            )
        if chat_id is None and not os.environ.get('MANAGER'):
            help_lines.append('Pass --chat-id when the first MANAGER value is not the target chat.')
        if os.environ.get('Token') and not os.environ.get('TOKEN'):
            help_lines.append('TOKEN is case-sensitive; Token is ignored.')
    if read_dotenv:
        help_lines.append('The script reads supported named entries and the first two raw lines from the project .env when present.')
    else:
        help_lines.append('The script did not read .env because --no-dotenv was passed.')
    return ' '.join(help_lines)


def parse_args():
    parser = argparse.ArgumentParser(
        description='Smoke-test translation providers using environment variables or the project .env file.',
    )
    parser.add_argument(
        '--mode',
        choices=('translation', 'bot'),
        default='translation',
        help='translation only calls the provider; bot also sends through Telegram.',
    )
    parser.add_argument('--target-lang', default='ZH-HANS')
    parser.add_argument('--provider', type=str.lower, choices=PROVIDER_CONFIGURATION, default='openai-compatible')
    parser.add_argument('--base-url', default=None, help='OpenAI-compatible base URL.')
    parser.add_argument('--model', default=None, help='OpenAI-compatible chat completion model.')
    parser.add_argument('--opml-url', default=DEFAULT_OPML_URL)
    parser.add_argument('--chat-id', type=int, default=None, help='Telegram chat id used in bot mode.')
    parser.add_argument(
        '--no-dotenv',
        action='store_true',
        help='Do not read translation or bot credentials from the project .env.',
    )
    parser.add_argument(
        '--telegram-backend',
        choices=('bot-api', 'telethon'),
        default='bot-api',
        help='Telegram send backend used in bot mode.',
    )
    return parser.parse_args()


def first_feed_from_opml(opml_url: str) -> tuple[str, str]:
    with urllib.request.urlopen(opml_url, timeout=12) as response:
        content = response.read()
    root = ET.fromstring(content)
    for outline in root.iter('outline'):
        xml_url = outline.attrib.get('xmlUrl')
        if xml_url:
            return outline.attrib.get('title') or outline.attrib.get('text') or xml_url, xml_url
    raise RuntimeError('No feed found in OPML')


def first_manager_id() -> int:
    manager = os.environ.get('MANAGER') or ''
    for separator in MANAGER_SPLIT_CHARS:
        manager = manager.replace(separator, ' ')
    for item in manager.split():
        return int(item)
    raise RuntimeError('MANAGER is empty')


def prepare_rsstt_env(
        provider: str,
        mode: str,
        base_url: Optional[str],
        model: Optional[str],
        chat_id: Optional[int],
        telegram_backend: str = 'bot-api',
        read_dotenv: bool = True,
):
    if base_url is not None:
        os.environ['OPENAI_COMPAT_TRANSLATION_BASE_URL'] = base_url
    if model is not None:
        os.environ['OPENAI_COMPAT_TRANSLATION_MODEL'] = model
    if missing_provider_settings(provider):
        raise RuntimeError(env_help(provider, mode, chat_id, telegram_backend, read_dotenv))

    if mode == 'translation':
        os.environ.setdefault('TOKEN', 'test')
        os.environ.setdefault('MANAGER', '1')
    elif not os.environ.get('TOKEN'):
        raise RuntimeError(env_help(provider, mode, chat_id, telegram_backend, read_dotenv))
    elif not os.environ.get('MANAGER'):
        if chat_id is None:
            raise RuntimeError(env_help(provider, mode, chat_id, telegram_backend, read_dotenv))
        os.environ['MANAGER'] = str(chat_id)

    temp_config_dir = tempfile.TemporaryDirectory(prefix='rsstt-translation-smoke-')
    config_dir = Path(temp_config_dir.name)
    os.chdir(config_dir)
    sys.argv = [sys.argv[0], '--config', str(config_dir)]
    return temp_config_dir


async def run_translation(provider: str, target_lang: str, html: str):
    from src.content_processors.base import ContentProcessorContext
    from src.content_processors.translation import TranslationProcessor, build_translation_config

    processor = TranslationProcessor(build_translation_config(target_lang, provider))
    result = await processor.process(
        html,
        ContentProcessorContext(user_id=0, sub_id=0, feed_link=None, post_link=None),
    )
    if not result:
        raise RuntimeError('Translation provider returned no result')
    print(result)


async def send_bot_api_message(token: str, chat_id: int, html: str, proxy_url: Optional[str] = None):
    import aiohttp
    from aiohttp_socks import ProxyConnector

    endpoint = f'https://api.telegram.org/bot{token}/sendMessage'
    timeout = aiohttp.ClientTimeout(total=30)
    connector = ProxyConnector.from_url(proxy_url.replace('socks5h', 'socks5')) if proxy_url else None
    try:
        async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
            async with session.post(endpoint, data={
                'chat_id': str(chat_id),
                'text': html,
                'parse_mode': 'HTML',
                'disable_web_page_preview': 'true',
            }) as response:
                if response.status != 200:
                    raise RuntimeError(f'Telegram Bot API returned HTTP {response.status}')
                response_json = await response.json()
    except RuntimeError:
        raise
    except Exception as e:
        raise RuntimeError(f'Telegram Bot API request failed: {type(e).__name__}') from e
    if not response_json.get('ok'):
        raise RuntimeError('Telegram Bot API returned ok=false')


async def run_bot_api(provider: str, target_lang: str, html: str, chat_id: Optional[int]):
    from src import env
    from src.content_processors.base import ContentProcessorContext
    from src.content_processors.translation import TranslationProcessor, build_translation_config
    from src.parsing.post import Post

    chat_id = chat_id or first_manager_id()
    post = Post(
        html=html,
        title='Translation smoke test',
        feed_title='Translation smoke test',
        feed_link='translation-smoke-test',
    )
    formatted_post_tuple = await post.post_formatter.get_formatted_post(send_mode=2)
    if formatted_post_tuple is None:
        raise RuntimeError('Post formatter returned no message')
    formatted_post = formatted_post_tuple[0]

    processor = TranslationProcessor(build_translation_config(target_lang, provider))
    translated_html = await processor.process(
        formatted_post,
        ContentProcessorContext(user_id=chat_id, sub_id=0, feed_link=post.feed_link, post_link=post.link),
    )
    if not translated_html:
        raise RuntimeError('Translation provider returned no result')

    await send_bot_api_message(env.TOKEN, chat_id, formatted_post, env.TELEGRAM_PROXY)
    await send_bot_api_message(env.TOKEN, chat_id, translated_html, env.TELEGRAM_PROXY)
    print(f'Sent original and translated messages to {chat_id} via Telegram Bot API')


async def run_bot_telethon(provider: str, target_lang: str, html: str, chat_id: Optional[int]):
    from telethon import TelegramClient

    from src import env
    from src.parsing.post import Post

    chat_id = chat_id or first_manager_id()
    api_id = env.API_ID or next(iter(env.SAMPLE_APIS))
    api_hash = env.API_HASH or env.SAMPLE_APIS[api_id]
    client = TelegramClient(
        os.path.join(env.config_folder_path, 'translation_smoke_bot'),
        api_id,
        api_hash,
        proxy=env.TELEGRAM_PROXY_DICT,
        request_retries=2,
        flood_sleep_threshold=60,
        raise_last_call_error=True,
        loop=env.loop,
    )
    try:
        await client.start(bot_token=env.TOKEN)
    except Exception as e:
        if (
                (not env.API_ID or not env.API_HASH)
                and (
                    'API id was published' in str(e)
                    or 'API_ID_PUBLISHED_FLOOD' in str(e)
                )
        ):
            raise RuntimeError(
                'Telegram rejected the built-in sample API credentials. '
                'Set API_ID and API_HASH before running bot smoke test.'
            ) from e
        raise
    env.bot = client
    try:
        post = Post(
            html=html,
            title='Translation smoke test',
            feed_title='Translation smoke test',
            feed_link='translation-smoke-test',
        )
        await post.send_formatted_post(
            user_id=chat_id,
            send_mode=2,
            content_processors=[{
                'type': 'translation',
                'provider': provider,
                'target_lang': target_lang,
            }],
            raise_content_processor_errors=True,
        )
    finally:
        await client.disconnect()
    print(f'Sent original and translated messages to {chat_id}')


async def run_smoke(args, body_html: str):
    if args.mode == 'translation':
        await run_translation(args.provider, args.target_lang, body_html)
    else:
        if args.telegram_backend == 'bot-api':
            await run_bot_api(args.provider, args.target_lang, body_html, args.chat_id)
        else:
            await run_bot_telethon(args.provider, args.target_lang, body_html, args.chat_id)


def main():
    args = parse_args()
    sys.path.insert(0, str(PROJECT_ROOT))
    if not args.no_dotenv:
        load_project_dotenv()
    original_cwd = Path.cwd()
    temp_config_dir = prepare_rsstt_env(
        args.provider,
        args.mode,
        args.base_url,
        args.model,
        args.chat_id,
        args.telegram_backend,
        not args.no_dotenv,
    )

    try:
        feed_title, feed_url = first_feed_from_opml(args.opml_url)
        body_html = (
            f'<p>Smoke test feed: <a href="{html_utils.escape(feed_url, quote=True)}">'
            f'{html_utils.escape(feed_title)}</a></p>'
            '<p>This message verifies Telegram-compatible HTML translation.</p>'
        )

        from src import env

        env.loop.run_until_complete(run_smoke(args, body_html))
    finally:
        os.chdir(original_cwd)
        temp_config_dir.cleanup()


if __name__ == '__main__':
    try:
        main()
    except Exception as e:
        print(f'ERROR: {e}', file=sys.stderr)
        sys.exit(1)
