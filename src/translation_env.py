#  RSS to Telegram Bot
#  Copyright (C) 2026  Rongrong <i@rong.moe>
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU Affero General Public License as
#  published by the Free Software Foundation, either version 3 of the
#  License, or (at your option) any later version.

from __future__ import annotations

from pathlib import Path

from dotenv import dotenv_values

OPENAI_COMPAT_KEYS = ('OPENAI_COMPAT_TRANSLATION_API_KEY', 'DEEPSEEK_API_KEY')


def _is_legacy_value(line: str) -> bool:
    return bool(line) and not any(character.isspace() or character in "#=\"'" for character in line)


def dotenv_settings(path: str | Path) -> dict[str, str]:
    """Read one configuration layer and normalize its translation credential aliases."""
    try:
        with Path(path).open(encoding='utf-8') as stream:
            first_line = stream.readline().strip()
            second_line = stream.readline().strip()
            stream.seek(0)
            named_values = dotenv_values(stream=stream)
    except FileNotFoundError:
        return {}

    settings = {key: value for key, value in named_values.items() if value is not None}
    has_legacy_header = _is_legacy_value(first_line)
    if any(key in settings for key in OPENAI_COMPAT_KEYS):
        # A later file can replace either spelling of an earlier file's credential.
        translation_key = next((settings[key] for key in OPENAI_COMPAT_KEYS if settings.get(key)), '')
        settings.update(dict.fromkeys(OPENAI_COMPAT_KEYS, translation_key))
    elif has_legacy_header:
        settings.update(dict.fromkeys(OPENAI_COMPAT_KEYS, first_line))

    # The second physical line of a named value can belong to a quoted multiline string.
    if has_legacy_header and _is_legacy_value(second_line):
        settings.setdefault('TOKEN', second_line)
    return settings
