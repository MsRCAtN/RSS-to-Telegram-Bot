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
import logging
from collections.abc import Hashable, Mapping
from typing import Optional

from .base import Processor
from .models import PostContent, ProcessorConfig, ProcessorConfigError, parse_processor_config

logger = logging.getLogger('RSStT.processors')


class ProcessorUnavailableError(RuntimeError):
    pass


class ProcessorService:
    def __init__(self, processors: Optional[Mapping[str, Processor]] = None):
        self._processors = dict(processors or {})

    def create_batch(self) -> 'ProcessorBatch':
        return ProcessorBatch(self)

    async def process(self, content: PostContent, config: ProcessorConfig) -> PostContent:
        processor = self._processors.get(config.type_name)
        if processor is None:
            raise ProcessorUnavailableError(f'Processor is not configured: {config.type_name}')
        return await processor.process(content, config)


class ProcessorBatch:
    """Deduplicates processor calls within one feed notification batch."""

    def __init__(self, service: ProcessorService):
        self._service = service
        self._tasks: dict[tuple[Hashable, tuple], asyncio.Task[PostContent]] = {}

    async def process(
            self,
            content: PostContent,
            raw_config,
            cache_namespace: Hashable,
    ) -> PostContent:
        try:
            config = parse_processor_config(raw_config)
        except ProcessorConfigError as e:
            logger.warning('Ignoring invalid subscription processor config: %s', e)
            return content
        if config is None:
            return content

        key = cache_namespace, config.cache_key
        task = self._tasks.get(key)
        if task is None:
            task = asyncio.create_task(
                self._service.process(content, config),
                name=f'content-processor-{config.type_name}-{cache_namespace}',
            )
            self._tasks[key] = task
        try:
            return await asyncio.shield(task)
        except Exception as e:
            logger.warning(
                'Content processor failed; sending the original post: %s, target=%s',
                config.type_name,
                getattr(config, 'target_lang', None),
                exc_info=e,
            )
            return content
