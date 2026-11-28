from __future__ import annotations

import pytest

from src import db
from src.command.inner.customization import apply_bulk_translation, preview_bulk_translation, set_sub_translation, \
    unset_sub_translation
from src.content_processors.translation import build_translation_config


pytestmark = pytest.mark.sqlite


async def _subscription(user_id, name, *, state=1, processors=None):
    await db.User.get_or_create(id=user_id)
    feed = await db.Feed.create(link=f'https://example.test/{name}', title=name)
    return await db.Sub.create(
        user_id=user_id, feed=feed, state=state, title=f'Title {name}', content_processors=processors,
    )


async def test_bulk_translation_scopes_and_overwrite_count(sqlite_state):
    user_id = 9101
    config = build_translation_config('ZH-HANS', 'google')
    old_translation = build_translation_config('JA', 'google')
    custom = {'type': 'extension', 'settings': [1, {'enabled': False}]}
    empty = await _subscription(user_id, 'empty', processors=[custom])
    unchanged = await _subscription(user_id, 'unchanged', processors=[config, custom])
    replacing = await _subscription(user_id, 'replace', processors=[old_translation, custom])
    inactive = await _subscription(user_id, 'inactive', state=0)
    foreign = await _subscription(9102, 'foreign')

    assert await preview_bulk_translation(user_id, 'untranslated', set(), config) == ({empty.id: [custom]}, 0)
    assert await preview_bulk_translation(user_id, 'selected', set(), config) == ({}, 0)

    plan, overwrite_count = await preview_bulk_translation(user_id, 'all', set(), config)
    assert plan == {empty.id: [custom], replacing.id: [old_translation, custom]}
    assert overwrite_count == 1
    assert await apply_bulk_translation(user_id, 'all', config, plan) == 2
    assert (await db.Sub.get(id=empty.id)).content_processors == [custom, config]
    assert await db.Sub.get(id=empty.id).values_list('title', flat=True) == empty.title
    for sub in (replacing, unchanged):
        assert (await db.Sub.get(id=sub.id)).content_processors == [config, custom]
    assert await preview_bulk_translation(user_id, 'all', set(), config) == ({}, 0)

    selected_plan, selected_overwrites = await preview_bulk_translation(
        user_id, 'selected', {inactive.id, foreign.id}, config,
    )
    assert selected_plan == {inactive.id: None}
    assert selected_overwrites == 0
    assert await apply_bulk_translation(user_id, 'selected', config, selected_plan) == 1
    assert (await db.Sub.get(id=inactive.id)).content_processors == [config]
    assert (await db.Sub.get(id=inactive.id)).state == 0
    assert (await db.Sub.get(id=foreign.id)).content_processors is None


async def test_bulk_translation_skips_rows_that_change_after_preview(sqlite_state):
    user_id = 9103
    config = build_translation_config('EN', 'google')
    newer = build_translation_config('FR', 'google')
    unchanged = await _subscription(user_id, 'untouched')
    changed = await _subscription(user_id, 'changed')
    deactivated = await _subscription(user_id, 'deactivate')
    removed = await _subscription(user_id, 'removed')
    foreign = await _subscription(9104, 'other')

    plan, overwrite_count = await preview_bulk_translation(user_id, 'untranslated', set(), config)
    assert set(plan) == {unchanged.id, changed.id, deactivated.id, removed.id}
    assert overwrite_count == 0
    await db.Sub.filter(id=changed.id).update(content_processors=[newer])
    await db.Sub.filter(id=deactivated.id).update(state=0)
    await removed.delete()
    added = await _subscription(user_id, 'added-after-preview')

    assert await apply_bulk_translation(user_id, 'untranslated', config, {**plan, foreign.id: None}) == 1
    assert (await db.Sub.get(id=unchanged.id)).content_processors == [config]
    assert (await db.Sub.get(id=changed.id)).content_processors == [newer]
    for sub in (deactivated, foreign, added):
        assert (await db.Sub.get(id=sub.id)).content_processors is None
    assert not await db.Sub.filter(id=removed.id).exists()
    assert await apply_bulk_translation(user_id, 'untranslated', config, plan) == 0


async def test_single_translation_changes_read_the_current_processor_chain(sqlite_state):
    user_id = 9105
    original = build_translation_config('EN', 'google')
    bulk_config = build_translation_config('FR', 'google')
    custom = {'type': 'extension', 'value': 'saved'}
    stale = await _subscription(user_id, 'single-writer', processors=[custom, original])
    plan, _ = await preview_bulk_translation(user_id, 'all', set(), bulk_config)
    assert await apply_bulk_translation(user_id, 'all', bulk_config, plan) == 1
    await db.Sub.filter(id=stale.id).update(title='Newest title')

    assert await set_sub_translation(stale, 'EN', 'google') is stale
    assert stale.content_processors == [custom, original]
    saved = await db.Sub.get(id=stale.id)
    assert saved.content_processors == [custom, original]
    assert saved.title == 'Newest title'

    stale.content_processors = None
    assert await unset_sub_translation(stale) is stale
    assert stale.content_processors == [custom]
    assert (await db.Sub.get(id=stale.id)).content_processors == [custom]
