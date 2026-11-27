#  RSS to Telegram Bot
#  Copyright (C) 2026  Rongrong <i@rong.moe>
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU Affero General Public License as
#  published by the Free Software Foundation, either version 3 of the
#  License, or (at your option) any later version.

from __future__ import annotations

import asyncio
from collections.abc import Iterable
from html import escape
from typing import Optional

from ..log import getLogger
from .base import ContentProcessingError, ContentProcessorContext, ProcessorChain, ProcessorConfig
from .translation import TYPE as TRANSLATION, TranslationProcessor, summarize_translation_config

logger = getLogger('RSStT.content_processors')


def _normalize_chain(chain: Optional[Iterable[ProcessorConfig]]) -> ProcessorChain:
    if not chain:
        return []
    return [config for config in chain if isinstance(config, dict) and config.get('type')]


def _build_processor(config: ProcessorConfig):
    processor_type = config.get('type')
    if processor_type == TRANSLATION:
        return TranslationProcessor(config)
    raise ValueError(f'Unknown content processor: {processor_type}')


def summarize_processor_chain(chain: Optional[Iterable[ProcessorConfig]]) -> str:
    summaries = []
    for config in _normalize_chain(chain):
        summary = summarize_translation_config(config)
        if summary:
            summaries.append(summary)
    return ', '.join(summaries)


async def process_post_content(
        html: str,
        title: Optional[str],
        chain: Optional[Iterable[ProcessorConfig]],
        context: ContentProcessorContext,
        raise_errors: bool = False,
) -> Optional[tuple[str, str]]:
    if not (html or title):
        return None
    for config in _normalize_chain(chain):
        try:
            processor = _build_processor(config)
            if html and title:
                processed_html, processed_title = await asyncio.gather(
                    processor.process(html, context),
                    processor.process(escape(title), context),
                )
            elif html:
                processed_html, processed_title = await processor.process(html, context), ''
            else:
                processed_html, processed_title = '', await processor.process(escape(title), context)
            if (html and not processed_html) or (title and not processed_title):
                raise ContentProcessingError('Content processor returned empty content')
            return processed_html or '', processed_title or ''
        except Exception as e:
            logger.error(
                f'Content processor failed for user {context.user_id}, sub {context.sub_id}, '
                f'feed {context.feed_link}, post {context.post_link}',
                exc_info=e,
            )
            if raise_errors:
                raise
    return None
