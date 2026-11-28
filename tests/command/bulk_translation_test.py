from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.support.models import create_active_subscription


def find_button(event, label):
    return next(
        button.data
        for row in event.edit.await_args.kwargs['buttons']
        for button in row
        if button.text == label
    )


@pytest.mark.sqlite
async def test_batch_translation_selects_across_pages_and_confirms_the_current_preview(sqlite_state, monkeypatch):
    from src import db, env
    from src.command import bulk_translation, customization
    from src.content_processors.translation import build_translation_config

    user_id = 1160
    user, _, oldest = await create_active_subscription(
        user_id=user_id, link='https://example.test/oldest', title='Oldest',
    )
    for number in range(1, 9):
        feed = await db.Feed.create(link=f'https://example.test/feed-{number}', title=f'Feed {number}')
        newest = await db.Sub.create(user=user, feed=feed)
    oldest.content_processors = [build_translation_config('EN', 'google')]
    await oldest.save(update_fields=['content_processors'])

    for variable in ('OPENAI_COMPAT_TRANSLATION_API_KEY', 'OPENAI_COMPAT_TRANSLATION_BASE_URL',
                     'OPENAI_COMPAT_TRANSLATION_MODEL'):
        monkeypatch.setattr(env, variable, None)

    event = SimpleNamespace(
        chat_id=user_id, sender_id=user_id, message_id=123, is_private=True,
        chat=SimpleNamespace(id=user_id), respond=AsyncMock(), edit=AsyncMock(), answer=AsyncMock(),
    )
    await customization.cmd_set_or_callback_get_set_page.__wrapped__(event, lang='en')
    entry = event.respond.await_args.kwargs['buttons'][0][0]
    assert entry.text == 'Batch translation'

    async def click(data):
        event.data = data
        await bulk_translation.callback_bulk_translation.__wrapped__(event, lang='en')

    await click(entry.data)
    await click(find_button(event, 'Select subscriptions manually'))
    await click(find_button(event, 'Feed 8'))
    await click(find_button(event, 'Next page >'))
    await click(find_button(event, 'Oldest'))
    assert 'Selected: 2' in event.edit.await_args.args[0]
    await click(find_button(event, 'Choose translation settings'))
    assert not any(button.text == 'OpenAI-compatible'
                   for row in event.edit.await_args.kwargs['buttons'] for button in row)
    await click(find_button(event, 'Google Translate'))
    await click(find_button(event, 'ZH-HANS'))
    obsolete_confirmation = find_button(event, 'Apply translation settings')
    assert event.edit.await_args.args[0] == (
        'Apply Google Translate (ZH-HANS) to 2 subscriptions. This will replace 1 existing translation settings.'
    )
    assert (await db.Sub.get(id=newest.id)).content_processors is None
    assert (await db.Sub.get(id=oldest.id)).content_processors == [build_translation_config('EN', 'google')]

    await click(find_button(event, 'Back'))
    await click(find_button(event, 'JA'))
    confirmation = find_button(event, 'Apply translation settings')
    await click(obsolete_confirmation)
    event.answer.assert_awaited()
    assert (await db.Sub.get(id=newest.id)).content_processors is None

    event.sender_id += 1
    await click(confirmation)
    assert (await db.Sub.get(id=newest.id)).content_processors is None
    event.sender_id = user_id
    await click(confirmation)
    assert event.edit.await_args.args[0] == 'Updated 2 subscriptions. Skipped 0 that changed since the preview.'
    assert await db.Sub.filter(user_id=user_id, content_processors__isnull=True).count() == 7
    assert (await db.Sub.get(id=newest.id)).content_processors == [build_translation_config('JA', 'google')]
    assert (await db.Sub.get(id=oldest.id)).content_processors == [build_translation_config('JA', 'google')]
    await click(confirmation)
    assert event.answer.await_args.args[0] == 'This selection has expired. Open Batch translation again.'


@pytest.mark.sqlite
async def test_batch_translation_uses_deployed_openai_settings_and_keeps_remote_chat_scope(sqlite_state, monkeypatch):
    from src import db, env
    from src.command import bulk_translation
    from src.content_processors.translation import build_translation_config

    channel_id = -1001234567890
    _, _, sub = await create_active_subscription(user_id=channel_id, link='https://example.test/channel')
    _, _, other = await create_active_subscription(user_id=1170, link='https://example.test/private')
    monkeypatch.setattr(env, 'OPENAI_COMPAT_TRANSLATION_BASE_URL', 'https://example.test/v1')
    monkeypatch.setattr(env, 'OPENAI_COMPAT_TRANSLATION_API_KEY', 'fixture-key')
    monkeypatch.setattr(env, 'OPENAI_COMPAT_TRANSLATION_MODEL', 'fixture-model')
    event = SimpleNamespace(
        chat_id=1170, sender_id=1170, message_id=456, is_private=True,
        chat=SimpleNamespace(id=1170), edit=AsyncMock(), answer=AsyncMock(),
    )

    async def click(data):
        assert data.endswith(b'%+1234567890') and len(data) <= 64
        event.data = data
        await bulk_translation.callback_bulk_translation.__wrapped__(event, lang='en', chat_id=channel_id)

    await click(bulk_translation.bulk_translation_button('en', 2, '%+1234567890').data)
    await click(find_button(event, 'Active subscriptions without translation'))
    await click(find_button(event, 'OpenAI-compatible'))
    await click(find_button(event, 'ZH-HANS'))
    await click(find_button(event, 'Apply translation settings'))
    assert (await db.Sub.get(id=sub.id)).content_processors == [build_translation_config('ZH-HANS', 'openai-compatible')]
    assert (await db.Sub.get(id=other.id)).content_processors is None
