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

import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Optional, Union

PROCESSOR_CONFIG_VERSION = 1
TRANSLATION_PROCESSOR_TYPE = 'translate'
TARGET_LANGUAGE_PATTERN = re.compile(r'^[A-Z]{2,3}(?:-[A-Z]{2,8})?$')


class ProcessorConfigError(ValueError):
    pass


@dataclass(frozen=True)
class PostContent:
    html: str
    title: Optional[str] = None


@dataclass(frozen=True)
class TranslationConfig:
    target_lang: str
    type_name: str = field(init=False, default=TRANSLATION_PROCESSOR_TYPE)
    version: int = field(init=False, default=PROCESSOR_CONFIG_VERSION)

    def __post_init__(self):
        normalized_target = self.target_lang.strip().upper()
        if not TARGET_LANGUAGE_PATTERN.fullmatch(normalized_target):
            raise ProcessorConfigError('Invalid translation target language')
        object.__setattr__(self, 'target_lang', normalized_target)

    @property
    def cache_key(self) -> tuple[str, int, str]:
        return self.type_name, self.version, self.target_lang

    def to_dict(self) -> dict[str, Union[str, int]]:
        return {
            'type': self.type_name,
            'version': self.version,
            'target_lang': self.target_lang,
        }

    @classmethod
    def from_dict(cls, raw_config: Mapping[str, Any]) -> 'TranslationConfig':
        if set(raw_config) != {'type', 'version', 'target_lang'}:
            raise ProcessorConfigError('Unexpected processor config fields')
        if raw_config.get('type') != TRANSLATION_PROCESSOR_TYPE:
            raise ProcessorConfigError('Unsupported processor type')
        if raw_config.get('version') != PROCESSOR_CONFIG_VERSION:
            raise ProcessorConfigError('Unsupported processor config version')
        target_lang = raw_config.get('target_lang')
        if not isinstance(target_lang, str):
            raise ProcessorConfigError('Translation target language must be a string')
        return cls(target_lang=target_lang)


ProcessorConfig = TranslationConfig


def parse_processor_config(raw_config: Any) -> Optional[ProcessorConfig]:
    if raw_config is None:
        return None
    if not isinstance(raw_config, Mapping):
        raise ProcessorConfigError('Processor config must be an object')
    processor_type = raw_config.get('type')
    if processor_type == TRANSLATION_PROCESSOR_TYPE:
        return TranslationConfig.from_dict(raw_config)
    raise ProcessorConfigError('Unsupported processor type')
