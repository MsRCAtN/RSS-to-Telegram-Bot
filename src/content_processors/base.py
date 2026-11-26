#  RSS to Telegram Bot
#  Copyright (C) 2026  Rongrong <i@rong.moe>
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU Affero General Public License as
#  published by the Free Software Foundation, either version 3 of the
#  License, or (at your option) any later version.

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Optional, Protocol


ProcessorConfig = dict[str, Any]
ProcessorChain = list[ProcessorConfig]


@dataclass(frozen=True)
class ContentProcessorContext:
    user_id: int
    sub_id: Optional[int]
    feed_link: Optional[str]
    post_link: Optional[str]


class ContentProcessor(Protocol):
    async def process(self, html: str, context: ContentProcessorContext) -> Optional[str]:
        pass


class ContentProcessingError(RuntimeError):
    pass


class ContentProcessorConfigError(ContentProcessingError):
    pass
