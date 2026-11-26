#  RSS to Telegram Bot
#  Copyright (C) 2026  Rongrong <i@rong.moe>
#
#  This program is free software: you can redistribute it and/or modify
#  it under the terms of the GNU Affero General Public License as
#  published by the Free Software Foundation, either version 3 of the
#  License, or (at your option) any later version.

from os import environ

from tortoise import BaseDBAsyncClient


async def upgrade(db: BaseDBAsyncClient) -> str:
    columns = await db.execute_query_dict('PRAGMA table_info("sub");')
    if not any(column['name'] == 'processor_config' for column in columns):
        return 'SELECT 1;'

    # Legacy rows only stored the language. The provider came from the deployment.
    provider = 'google' if environ.get('TRANSLATION_PROVIDER', '').strip().lower() == 'google' else 'deepl'
    return f"""
        WITH candidates AS (
            SELECT "id",
                   json_extract("processor_config", '$.target_lang') AS target_lang,
                   CASE WHEN json_valid("content_processors") THEN
                       CASE WHEN json_type("content_processors") = 'array' THEN "content_processors"
                            ELSE '[]' END
                       ELSE '[]' END AS processors
            FROM "sub"
            WHERE CASE WHEN json_valid("processor_config") THEN
                json_type("processor_config") = 'object'
                AND json_extract("processor_config", '$.type') = 'translate'
                AND json_extract("processor_config", '$.version') = 1
                AND json_type("processor_config", '$.target_lang') = 'text'
                ELSE 0 END
        ), legacy AS (
            SELECT *, instr(target_lang, '-') AS separator
            FROM candidates
            WHERE target_lang NOT GLOB '*[^A-Z-]*'
        ), updates AS (
            SELECT legacy."id", json_insert((
                SELECT json_group_array(CASE item.type
                    WHEN 'object' THEN json(item.value)
                    WHEN 'array' THEN json(item.value)
                    WHEN 'true' THEN json('true')
                    WHEN 'false' THEN json('false')
                    ELSE item.value END)
                FROM (
                    SELECT item.type, item.value
                    FROM json_each(legacy.processors) AS item
                    WHERE CASE WHEN item.type = 'object' THEN
                        json_extract(item.value, '$.type') IS NOT 'translation'
                        ELSE 1 END
                    ORDER BY item.key
                ) AS item
            ), '$[#]', json_object(
                'type', 'translation', 'provider', '{provider}', 'target_lang', legacy.target_lang
            )) AS processors
            FROM legacy
            WHERE (
                (legacy.separator = 0 AND length(legacy.target_lang) BETWEEN 2 AND 3)
                OR (legacy.separator IN (3, 4)
                    AND length(legacy.target_lang) - legacy.separator BETWEEN 2 AND 8
                    AND instr(substr(legacy.target_lang, legacy.separator + 1), '-') = 0)
            )
            AND NOT EXISTS (
                SELECT 1
                FROM json_each(legacy.processors) AS item
                WHERE CASE WHEN item.type = 'object' THEN
                    json_extract(item.value, '$.type') = 'translation'
                    AND json_type(item.value, '$.target_lang') = 'text'
                    AND (
                        coalesce(json_extract(item.value, '$.provider'), '') = ''
                        OR lower(trim(json_extract(item.value, '$.provider'))) IN (
                            'deepseek', 'deepl', 'google', 'openai-compatible'
                        )
                    )
                    AND NOT EXISTS (
                        SELECT 1
                        FROM json_each(replace(json_array(replace(
                            upper(trim(json_extract(item.value, '$.target_lang'))), '_', '-'
                        )), '-', '","')) AS part
                        WHERE length(part.value) < 2
                           OR CASE WHEN part.key = 0 THEN
                               length(part.value) > 3 OR part.value GLOB '*[^A-Z]*'
                           ELSE length(part.value) > 8 OR part.value GLOB '*[^A-Z0-9]*' END
                    )
                    ELSE 0 END
            )
        )
        UPDATE "sub"
        SET "content_processors" = (SELECT processors FROM updates WHERE "id" = "sub"."id")
        WHERE "id" IN (SELECT "id" FROM updates);
    """


async def downgrade(db: BaseDBAsyncClient) -> str:
    # Existing and migrated entries share the same layout. Leave the data intact.
    return ''
