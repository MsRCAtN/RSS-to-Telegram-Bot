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
    columns = await db.execute_query_dict("""
        SELECT 1 FROM pg_attribute
        WHERE attrelid = 'sub'::regclass AND attname = 'processor_config' AND NOT attisdropped;
    """)
    if not columns:
        return 'SELECT 1;'

    # Legacy rows only stored the language. The provider came from the deployment.
    provider = 'google' if environ.get('TRANSLATION_PROVIDER', '').strip().lower() == 'google' else 'deepl'
    return f"""
        WITH legacy AS (
            SELECT "id", "processor_config"->>'target_lang' AS target_lang,
                   CASE WHEN jsonb_typeof("content_processors") = 'array' THEN "content_processors"
                        ELSE '[]'::jsonb END AS processors
            FROM "sub"
            WHERE jsonb_typeof("processor_config") = 'object'
              AND "processor_config"->>'type' = 'translate'
              AND "processor_config"->'version' = '1'::jsonb
              AND jsonb_typeof("processor_config"->'target_lang') = 'string'
              AND "processor_config"->>'target_lang' ~ '^[A-Z]{{2,3}}(-[A-Z]{{2,8}})?$'
        )
        UPDATE "sub" AS subscription
        SET "content_processors" = coalesce((
            SELECT jsonb_agg(item.value ORDER BY item.position)
            FROM jsonb_array_elements(legacy.processors) WITH ORDINALITY AS item(value, position)
            WHERE item.value->>'type' IS DISTINCT FROM 'translation'
        ), '[]'::jsonb) || jsonb_build_array(jsonb_build_object(
            'type', 'translation', 'provider', '{provider}', 'target_lang', legacy.target_lang
        ))
        FROM legacy
        WHERE subscription."id" = legacy."id"
          AND NOT EXISTS (
              SELECT 1
              FROM jsonb_array_elements(legacy.processors) AS item(value)
              WHERE item.value->>'type' = 'translation'
                AND jsonb_typeof(item.value->'target_lang') = 'string'
                AND (
                    coalesce(item.value->>'provider', '') = ''
                    OR lower(trim(item.value->>'provider')) IN ('deepseek', 'deepl', 'google', 'openai-compatible')
                )
                AND replace(upper(trim(item.value->>'target_lang')), '_', '-') ~
                    '^[A-Z]{{2,3}}(-[A-Z0-9]{{2,8}})*$'
          );
    """


async def downgrade(db: BaseDBAsyncClient) -> str:
    # Existing and migrated entries share the same layout. Leave the data intact.
    return ''
