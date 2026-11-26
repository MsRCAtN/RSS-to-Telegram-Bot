from contextlib import closing
import json
from pathlib import Path
import runpy
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from aerich import Command
from tortoise import Tortoise, fields, models


MIGRATIONS = Path(__file__).resolve().parents[1] / 'src' / 'db' / 'migrations_sqlite'
DEV_VERSION = '5_20260514000000_content_processors.py'
LEGACY_VERSION = '5_20260717000000_processor_config.py'
IMPORT_VERSION = '6_20261126000000_import_legacy_translation.py'


class MigrationSubscriber(models.Model):
    id = fields.IntField(primary_key=True)
    content_processors = fields.JSONField(null=True)

    class Meta:
        table = 'sub'


def translation(provider, target_lang):
    return {'type': 'translation', 'provider': provider, 'target_lang': target_lang}


class TranslationMigrationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.database = Path(directory.name) / 'test.db'

    async def install_history(self, *, dev=False, legacy=False):
        with closing(sqlite3.connect(self.database)) as connection, connection:
            for file in sorted((MIGRATIONS / 'models').glob('[0-4]_*.py')):
                sql = await runpy.run_path(str(file))['upgrade'](None)
                connection.executescript(sql)
                connection.execute(
                    'INSERT INTO "aerich" ("version", "app", "content") VALUES (?, ?, ?)',
                    (file.name, 'models', '{}'),
                )
            if dev:
                file = MIGRATIONS / 'models' / DEV_VERSION
                connection.executescript(await runpy.run_path(str(file))['upgrade'](None))
                connection.execute(
                    'INSERT INTO "aerich" ("version", "app", "content") VALUES (?, ?, ?)',
                    (DEV_VERSION, 'models', '{}'),
                )
            if legacy:
                connection.execute('ALTER TABLE "sub" ADD "processor_config" JSON')
                connection.execute(
                    'INSERT INTO "aerich" ("version", "app", "content") VALUES (?, ?, ?)',
                    (LEGACY_VERSION, 'models', '{}'),
                )

    async def upgrade(self, provider=None):
        config = {
            'connections': {'default': f'sqlite://{self.database}'},
            'apps': {'models': {'models': [__name__, 'aerich.models']}},
        }
        command = Command(tortoise_config=config, location=str(MIGRATIONS))
        with patch.dict('os.environ', {'TRANSLATION_PROVIDER': provider or ''}):
            await command.init()
            try:
                versions = await command.upgrade()
                self.assertEqual(await command.upgrade(), [])
                return versions
            finally:
                await Tortoise.close_connections()

    def insert_sub(self, *, processors=None, legacy=None, has_dev=True, has_legacy=True):
        with closing(sqlite3.connect(self.database)) as connection, connection:
            connection.execute('INSERT OR IGNORE INTO "user" ("id") VALUES (42)')
            feed_count = connection.execute('SELECT COUNT(*) FROM "feed"').fetchone()[0]
            feed_id = connection.execute(
                'INSERT INTO "feed" ("link", "title") VALUES (?, ?)',
                (f'https://example.test/feed/{feed_count}', 'Test feed'),
            ).lastrowid
            columns = ['user_id', 'feed_id']
            params = [42, feed_id]
            if has_dev:
                columns.append('content_processors')
                params.append(json.dumps(processors) if processors is not None else None)
            if has_legacy:
                columns.append('processor_config')
                params.append(json.dumps(legacy) if legacy is not None else None)
            placeholders = ', '.join('?' for _ in columns)
            connection.execute(f'INSERT INTO "sub" ({", ".join(columns)}) VALUES ({placeholders})', params)

    def processors(self):
        with closing(sqlite3.connect(self.database)) as connection, connection:
            return [json.loads(val) if val is not None else None for (val,) in connection.execute(
                'SELECT "content_processors" FROM "sub" ORDER BY "id"',
            )]

    def assert_no_legacy_column(self):
        with closing(sqlite3.connect(self.database)) as connection, connection:
            columns = {column[1] for column in connection.execute('PRAGMA table_info("sub")')}
            self.assertNotIn('processor_config', columns)

    async def test_fresh_database_gets_canonical_column_only(self):
        versions = await self.upgrade()
        self.assertEqual(versions[-2:], [DEV_VERSION, IMPORT_VERSION])
        self.assertEqual(self.processors(), [])
        self.assert_no_legacy_column()

    async def test_dev_database_keeps_current_settings(self):
        await self.install_history(dev=True)
        settings = [translation('openai-compatible', 'PT-BR')]
        self.insert_sub(processors=settings, has_legacy=False)
        self.assertEqual(await self.upgrade(), [IMPORT_VERSION])
        self.assertEqual(self.processors(), [settings])
        self.assert_no_legacy_column()

    async def test_legacy_database_imports_google_and_keeps_legacy_data(self):
        await self.install_history(legacy=True)
        legacy = {'type': 'translate', 'version': 1, 'target_lang': 'ZH-HANT'}
        self.insert_sub(legacy=legacy, has_dev=False)
        self.insert_sub(legacy={**legacy, 'target_lang': 'INVALID'}, has_dev=False)
        self.assertEqual(await self.upgrade(provider=' Google '), [DEV_VERSION, IMPORT_VERSION])
        self.assertEqual(self.processors(), [[translation('google', 'ZH-HANT')], None])
        with closing(sqlite3.connect(self.database)) as connection, connection:
            (saved,) = connection.execute('SELECT "processor_config" FROM "sub" ORDER BY "id"').fetchone()
            self.assertEqual(json.loads(saved), legacy)

    async def test_legacy_defaults_to_deepl_and_keeps_current_valid_translation(self):
        await self.install_history(dev=True, legacy=True)
        legacy = {'type': 'translate', 'version': 1, 'target_lang': 'FR'}
        current = [translation('deepseek', 'zh_Hant'), {'type': 'custom', 'value': [1, False]}]
        unrelated = [{'type': 'other', 'config': {'foo': 'bar'}}, 'other', [1, 2], True, False, None]
        self.insert_sub(processors=current, legacy=legacy)
        self.insert_sub(processors=unrelated + [translation('deepl', 'THIS IS INVALID')], legacy=legacy)
        self.insert_sub(processors=unrelated, legacy={**legacy, 'version': 2})
        self.assertEqual(await self.upgrade(), [IMPORT_VERSION])
        self.assertEqual(self.processors(), [current, unrelated + [translation('deepl', 'FR')], unrelated])
