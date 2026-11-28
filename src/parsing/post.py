#  RSS to Telegram Bot
#  Copyright (C) 2021-2024  Rongrong <i@rong.moe>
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
from typing import Optional

from .. import db
from ..content_processors import process_post_content
from ..content_processors.base import ContentProcessingError, ContentProcessorContext
from ..errors_collection import MediaSendFailErrors
from .html_node import ImageMarker
from .html_parser import parse
from .utils import parse_entry, ensure_plain, logger, Enclosure
from .post_formatter import AUTO, DISABLE, FORCE_LINK, FORCE_TELEGRAPH, ONLY_MEDIA_NO_CONTENT, PostFormatter
from .message import MessageDispatcher


async def get_post_from_entry(entry, feed_title: str, feed_link: str = None) -> 'Post':
    entry_parsed = await parse_entry(entry, feed_link)
    return Post(
        html=entry_parsed.content,
        title=entry_parsed.title,
        feed_title=feed_title,
        link=entry_parsed.link,
        author=entry_parsed.author,
        tags=entry_parsed.tags,
        feed_link=feed_link,
        enclosures=entry_parsed.enclosures
    )


def _restore_article_images(article_html: str, source_urls: dict[str, str]) -> str:
    remaining = source_urls.copy()

    def restore_marker(match: re.Match) -> str:
        url = remaining.pop(match.group(1), None)
        return ImageMarker(url).get_html() if url else ''

    # ImageMarker renders every parsed image in this form. Accept only references from the source.
    article_html = re.sub(r'<img src="([^"]*)">', restore_marker, article_html)
    return '\n\n'.join(filter(None, (article_html, *(ImageMarker(url).get_html() for url in remaining.values()))))


class Post:
    def __init__(self,
                 html: str,
                 title: Optional[str] = None,
                 feed_title: Optional[str] = None,
                 link: Optional[str] = None,
                 author: Optional[str] = None,
                 tags: Optional[list[str]] = None,
                 feed_link: Optional[str] = None,
                 enclosures: list[Enclosure] = None):
        """
        :param html: HTML content
        :param title: post title
        :param feed_title: feed title
        :param link: post link
        :param author: post author
        :param tags: post tags
        :param feed_link: the url of the feed where the post from
        """
        self.html = html
        self.title = title
        self.feed_title = feed_title
        self.link = link
        self.author = author
        self.tags = tags
        self.feed_link = feed_link
        self.enclosures = enclosures

        self.post_formatter = self._new_formatter()

    def _new_formatter(self, *, translated_html: str = '', translated_title: str = '',
                       translated_article_html: str = '') -> PostFormatter:
        return PostFormatter(
            html=self.html,
            title=self.title,
            feed_title=self.feed_title,
            link=self.link,
            author=self.author,
            tags=self.tags,
            feed_link=self.feed_link,
            enclosures=self.enclosures,
            translated_html=translated_html,
            translated_title=translated_title,
            translated_article_html=translated_article_html,
        )

    async def send_formatted_post_according_to_sub(self, sub: db.Sub):
        if not isinstance(sub.feed, db.User):
            await sub.fetch_related('user')
        user: db.User = sub.user
        await self.send_formatted_post(
            user_id=sub.user_id,
            sub_title=sub.title,
            tags=sub.tags.split(' ') if sub.tags else [],
            send_mode=sub.send_mode if sub.send_mode != -100 else user.send_mode,
            length_limit=sub.length_limit if sub.length_limit != -100 else user.length_limit,
            link_preview=sub.link_preview if sub.link_preview != -100 else user.link_preview,
            display_author=sub.display_author if sub.display_author != -100 else user.display_author,
            display_via=sub.display_via if sub.display_via != -100 else user.display_via,
            display_title=sub.display_title if sub.display_title != -100 else user.display_title,
            display_entry_tags=sub.display_entry_tags if sub.display_entry_tags != -100 else user.display_entry_tags,
            style=sub.style if sub.style != -100 else user.style,
            display_media=sub.display_media if sub.display_media != -100 else user.display_media,
            silent=not (sub.notify if sub.notify != -100 else user.notify),
            content_processors=sub.content_processors,
            sub_id=sub.id,
        )

    async def get_translated_formatter(self,
                                       user_id: int,
                                       content_processors: list[dict],
                                       sub_id: Optional[int] = None,
                                       raise_errors: bool = False) -> PostFormatter:
        await self.post_formatter.ensure_parsed()
        # Short placeholders preserve image positions without sending the image URLs to the provider.
        source = await parse(self.post_formatter.html, feed_link=self.feed_link, image_markers=True)
        body = source.html if source.html_tree.get_html(plain=True).strip() else ''
        processed = await process_post_content(
            body.replace('\n', '<br>'),
            self.title,
            content_processors,
            ContentProcessorContext(user_id, sub_id, self.feed_link, self.link),
            raise_errors=raise_errors,
        )
        if processed:
            translated_body, translated_title = processed
            translated_article = ''
            try:
                if translated_body:
                    article = await parse(
                        translated_body, feed_link=self.feed_link, text_only=True, image_markers=True,
                    )
                    translated_article = _restore_article_images(article.html, source.parser.marker_urls)
                    source_soup = source.parser.soup
                    embeds = (
                        str(source_soup.new_tag(embed.name, src=embed['src']))
                        for embed in source_soup.find_all(('iframe', 'video'), src=True)
                    )
                    translated_article = '\n\n'.join((translated_article, *embeds))
                    translated_body = (
                        await parse(translated_body, feed_link=self.feed_link, text_only=True)
                    ).html
                translated_title = await ensure_plain(translated_title)
            except Exception as error:
                if raise_errors:
                    raise
                logger.warning('Could not parse translated article %s for user %s', self.link, user_id, exc_info=error)
                return self.post_formatter
            if (not body or translated_body) and (not self.title or translated_title):
                return self._new_formatter(
                    translated_html=translated_body,
                    translated_title=translated_title,
                    translated_article_html=translated_article,
                )
        if raise_errors:
            raise ContentProcessingError('No usable translation was returned')
        return self.post_formatter

    async def send_formatted_post(self,
                                  user_id: int,
                                  sub_title: Optional[str] = None,
                                  tags: Optional[list[str]] = None,
                                  send_mode: int = 0,
                                  length_limit: int = 0,
                                  link_preview: int = 0,
                                  display_author: int = 0,
                                  display_via: int = 0,
                                  display_title: int = 0,
                                  display_entry_tags: int = -1,
                                  style: int = 0,
                                  display_media: int = 0,
                                  silent: bool = False,
                                  content_processors: Optional[list[dict]] = None,
                                  sub_id: Optional[int] = None,
                                  raise_content_processor_errors: bool = False):
        """
        Send formatted post.

        :param user_id: user id
        :param sub_title: Sub title, overriding feed title if set
        :param tags: Tags of the sub
        :param send_mode: -1=force link, 0=auto, 1=force Telegraph, 2=force message
        :param length_limit: Telegraph length limit, valid when send_mode==0. If exceeded, send via Telegraph; If is 0,
            send via Telegraph when a post cannot be sent in a single message
        :param link_preview: 0=auto, 1=force enable
        :param display_author: -1=disable, 0=auto, 1=force display
        :param display_via: -2=completely disable, -1=disable but display link, 0=auto, 1=force display
        :param display_title: -1=disable, 0=auto, 1=force display
        :param display_entry_tags: -1=disable, 1=force display
        :param style: 0=RSStT, 1=flowerss
        :param display_media: -1=disable, 0=enable
        :param silent: whether to send with notification sound
        :param content_processors: per-sub processors to run on the article before formatting
        :param sub_id: subscription id, used by content processors for logging
        :param raise_content_processor_errors: raise processor errors for smoke tests
        """
        formatter = self.post_formatter
        if (
                content_processors
                and not (send_mode == FORCE_LINK and self.link)
                and (display_media != ONLY_MEDIA_NO_CONTENT or send_mode == FORCE_TELEGRAPH)
        ):
            formatter = await self.get_translated_formatter(
                user_id, content_processors, sub_id, raise_errors=raise_content_processor_errors,
            )
        format_options = dict(
            sub_title=sub_title,
            tags=tags,
            send_mode=send_mode,
            length_limit=length_limit,
            link_preview=link_preview,
            display_author=display_author,
            display_via=display_via,
            display_title=display_title,
            display_entry_tags=display_entry_tags,
            style=style,
            display_media=display_media,
        )
        translated_telegraph_failed = False
        for _ in range(3):
            try:
                formatted_post_tuple = await formatter.get_formatted_post(**format_options)
                if not translated_telegraph_failed and formatter is not self.post_formatter \
                        and formatter.telegraph_link is False:
                    translated_telegraph_failed = True
                    if send_mode == AUTO:
                        # The original body can use the translated title without changing the shared formatter.
                        formatter = (self._new_formatter(translated_title=formatter.translated_title)
                                     if formatter.translated_title else self.post_formatter)
                        formatted_post_tuple = await formatter.get_formatted_post(**format_options)

                if formatted_post_tuple is None:
                    logger.debug(f'Post {self.link} is not sent to user {user_id} due to empty content')
                    return  # skip

                formatted_post, need_media, need_link_preview = formatted_post_tuple
                if translated_telegraph_failed and formatter.telegraph_link is False and display_media != DISABLE:
                    need_media = bool(formatter.media)

                message_dispatcher = MessageDispatcher(user_id=user_id,
                                                       html=formatted_post,
                                                       media=formatter.media if need_media else None,
                                                       link_preview=need_link_preview,
                                                       silent=silent)

                return await message_dispatcher.send_messages()
            except MediaSendFailErrors as e:
                media = formatter.media
                log_header = f'Failed to send post to user {user_id} (feed: {self.feed_link}, post: {self.link}) ' \
                             f'due to {type(e).__name__}'
                msg_count_prev = await media.estimate_message_counts()
                if media.allow_mixing_images_and_videos:
                    media.allow_mixing_images_and_videos = False
                    msg_count_new = await media.estimate_message_counts()
                    if msg_count_new != msg_count_prev:
                        # the videos may not be able to mixed with images split them and try again
                        logger.debug(f'{log_header}, disallowed mixing images and videos and retrying')
                        continue
                if not media.consider_videos_as_gifs:
                    media.consider_videos_as_gifs = True
                    msg_count_new = await media.estimate_message_counts()
                    if msg_count_new != msg_count_prev:
                        logger.debug(f'{log_header}, let each video occupy a single message and retrying')
                        continue
                if media.allow_files_sent_as_album:
                    media.allow_files_sent_as_album = False
                    msg_count_new = await media.estimate_message_counts()
                    if msg_count_new != msg_count_prev:
                        logger.debug(f'{log_header}, disallowed files sent as album and retrying')
                        continue
                logger.error(f'{log_header}, dropped all media and retrying...')
                media.invalidate_all()
            except (SystemExit, KeyboardInterrupt) as e:
                raise SystemExit(self.feed_link, self.feed_title, self.link, self.title) from e

    async def test_format(self, user_id: int):
        sub = await db.Sub.filter(feed__link=self.feed_link, user_id=user_id).get_or_none()
        if sub is None:
            user = await db.User.get_or_none(id=user_id)
            if user is None:
                return await self.send_formatted_post(user_id=user_id)
            return await self.send_formatted_post(
                user_id=user_id,
                send_mode=user.send_mode,
                length_limit=user.length_limit,
                link_preview=user.link_preview,
                display_author=user.display_author,
                display_via=user.display_via,
                display_title=user.display_title,
                style=user.style,
                display_media=user.display_media,
                silent=not user.notify,
                display_entry_tags=user.display_entry_tags,
            )
        return await self.send_formatted_post_according_to_sub(sub=sub)
