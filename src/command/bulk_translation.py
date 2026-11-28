from __future__ import annotations

import re
from dataclasses import dataclass, field
from secrets import token_hex
from typing import Optional

from cachetools import TTLCache
from telethon import Button

from . import inner
from .types import TypeEventCb
from .utils import command_gatekeeper, get_callback_tail
from .. import db
from ..content_processors.translation import PROVIDER_CHOICES, build_translation_config, is_provider_configured
from ..i18n import i18n


CALLBACK_PATTERN = (
    r'^tr_bulk(?:=(?P<token>[0-9a-f]{12}),(?P<action>scope|pick|page|next|provider|language|back|apply|cancel)'
    r'(?:,(?P<value>[A-Za-z0-9-]+))?)?(?:\|(?P<page>[0-9]{1,8}))?(?:%(?P<target>\+?[0-9]+))?$'
)
_SCOPES = ('untranslated', 'all', 'selected')
_PAGE_SIZE = 8


@dataclass
class BulkTranslation:
    token: str
    return_page: int
    step: str = 'scope'
    scope: str = ''
    selected: set[int] = field(default_factory=set)
    page: int = 1
    provider_choice: str = ''
    config: dict = field(default_factory=dict)
    previous_processors: dict[int, Optional[list]] = field(default_factory=dict)
    overwrite_count: int = 0
    confirmation: str = ''


# A callback cannot carry a paginated selection within Telegram's size limit.
_sessions: TTLCache = TTLCache(maxsize=128, ttl=15 * 60)


def bulk_translation_button(lang: Optional[str], page: int, tail: str):
    return Button.inline(i18n[lang]['bulk_translation_button'], data=f'tr_bulk|{page}{tail}')


async def _render(event: TypeEventCb, lang: Optional[str], chat_id: int, session: BulkTranslation):
    strings = i18n[lang]
    tail = get_callback_tail(event, chat_id)
    prefix = f'tr_bulk={session.token}'

    def button(label: str, action: str, value: str = ''):
        suffix = f',{value}' if value else ''
        return Button.inline(label, data=f'{prefix},{action}{suffix}{tail}')

    cancel = button(strings['cancel'], 'cancel')
    back = button(strings['back'], 'back')
    if session.step == 'scope':
        prompt = strings['bulk_translation_choose_scope']
        buttons = [(button(strings[f'bulk_translation_scope_{scope}'], 'scope', scope),) for scope in _SCOPES]
    elif session.step == 'subscriptions':
        page, count, subs, total = await inner.utils.get_sub_list_by_page(chat_id, session.page, _PAGE_SIZE)
        session.page = page or 1
        prompt = strings['bulk_translation_choose_subs'] % len(session.selected)
        buttons = [
            (button(('✓ ' if sub.id in session.selected else '') + (sub.title or sub.feed.title),
                    'pick', str(sub.id)),)
            for sub in subs
        ]
        if count > 1:
            buttons.append(tuple(inner.utils.get_page_buttons(
                page, count, f'{prefix},page', total_count=total, lang=lang, tail=tail,
            )))
        if session.selected:
            buttons.append((button(strings['bulk_translation_continue'], 'next'),))
    elif session.step == 'provider':
        prompt = strings['translation_choose_provider']
        buttons = [
            (button(label, 'provider', choice),)
            for choice, (provider, label) in PROVIDER_CHOICES.items()
            if is_provider_configured(provider)
        ]
        if not buttons:
            prompt = strings['translation_provider_not_configured']
    elif session.step == 'language':
        prompt = strings['translation_choose_language']
        buttons = list(inner.utils.arrange_grid(
            (button(code, 'language', code) for code in inner.customization.TRANSLATION_LANGUAGES),
            columns=3,
        ))
    else:
        changes = len(session.previous_processors)
        if changes:
            _, label = PROVIDER_CHOICES[session.provider_choice]
            prompt = strings['bulk_translation_confirm_prompt'] % (
                label, session.config['target_lang'], changes, session.overwrite_count,
            )
            buttons = [(button(strings['bulk_translation_apply'], 'apply', session.confirmation),)]
        else:
            prompt = strings['bulk_translation_no_changes']
            buttons = []

    buttons.append((cancel,) if session.step == 'scope' else (back, cancel))
    await event.edit(prompt, buttons=buttons)


@command_gatekeeper(only_manager=False)
async def callback_bulk_translation(event: TypeEventCb, *_, lang: Optional[str] = None,
                                    chat_id: Optional[int] = None, **__):
    chat_id = chat_id or event.chat_id
    strings = i18n[lang]
    match = re.fullmatch(CALLBACK_PATTERN, event.data.decode())
    if not match:
        await event.answer(strings['action_invalid'], alert=True)
        return

    token, action, value, page = (match[name] for name in ('token', 'action', 'value', 'page'))
    owner = (chat_id, event.chat_id, event.message_id, event.sender_id)
    if not token:
        token = token_hex(6)
        session = BulkTranslation(token, max(1, int(page or 1)))
        _sessions[owner] = session
        await _render(event, lang, chat_id, session)
        return

    session = _sessions.get(owner)
    if session is None or session.token != token:
        await event.answer(strings['bulk_translation_expired'], alert=True)
        return

    step = session.step
    if action == 'cancel':
        from .customization import cmd_set_or_callback_get_set_page

        del _sessions[owner]
        await cmd_set_or_callback_get_set_page.__wrapped__(
            event, lang=lang, chat_id=chat_id, page=session.return_page,
        )
        return
    elif step == 'scope' and action == 'scope' and value in _SCOPES:
        session.scope = value
        session.selected.clear()
        session.page = 1
        session.step = 'subscriptions' if value == 'selected' else 'provider'
    elif step == 'subscriptions' and action == 'page' and page:
        session.page = int(page)
    elif step == 'subscriptions' and action == 'pick' and value and value.isdecimal():
        sub_id = int(value)
        if not 0 < sub_id <= 2_147_483_647 or not await db.Sub.filter(id=sub_id, user_id=chat_id).exists():
            await event.answer(strings['subscription_not_exist'], alert=True)
            return
        session.selected.symmetric_difference_update((sub_id,))
    elif step == 'subscriptions' and action == 'next' and session.selected:
        session.step = 'provider'
    elif step == 'provider' and action == 'provider' and value in PROVIDER_CHOICES:
        provider, _ = PROVIDER_CHOICES[value]
        if not is_provider_configured(provider):
            await event.answer(strings['translation_provider_not_configured'], alert=True)
            return
        session.provider_choice = value
        session.step = 'language'
    elif step == 'language' and action == 'language' and value in inner.customization.TRANSLATION_LANGUAGES:
        provider, _ = PROVIDER_CHOICES[session.provider_choice]
        session.config = build_translation_config(value, provider)
        session.previous_processors, session.overwrite_count = await inner.customization.preview_bulk_translation(
            chat_id, session.scope, session.selected, session.config,
        )
        session.confirmation = token_hex(4)
        session.step = 'confirm'
    elif step == 'confirm' and action == 'apply' and value == session.confirmation and session.previous_processors:
        if not is_provider_configured(session.config['provider']):
            await event.answer(strings['translation_provider_not_configured'], alert=True)
            return
        del _sessions[owner]
        changed = await inner.customization.apply_bulk_translation(
            chat_id, session.scope, session.config, session.previous_processors,
        )
        tail = get_callback_tail(event, chat_id)
        await event.edit(strings['bulk_translation_applied'] % (changed, len(session.previous_processors) - changed),
                         buttons=[(Button.inline(strings['back'], data=f'get_set_page|{session.return_page}{tail}'),)])
        return
    elif action == 'back' and step != 'scope':
        session.step = {
            'subscriptions': 'scope',
            'provider': 'subscriptions' if session.scope == 'selected' else 'scope',
            'language': 'provider',
            'confirm': 'language',
        }[step]
    else:
        await event.answer(strings['action_invalid'], alert=True)
        return
    await _render(event, lang, chat_id, session)
