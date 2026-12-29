"""Answer the people who write to the bot or press its buttons."""

import asyncio
import html
from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import timedelta

import httpx
from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import (
    BotLocale,
    NotificationChannel,
    NotificationDelivery,
    Printer,
    PrinterRole,
    PrintJobState,
    TelegramAction,
    TelegramButton,
    TelegramChat,
    TelegramChatKind,
    TelegramOutcome,
    TelegramPeriod,
    TelegramTopic,
    TelegramView,
    User,
)
from app.modules.administration import audit
from app.modules.analytics.configuration import DuckDBConfig, analytics_configuration
from app.modules.identity import printer_rbac
from app.modules.notifications.bot_chats import ChatMessage, Keyboard
from app.modules.notifications.notifications import notifications_enabled
from app.modules.printing import cameras
from app.modules.telegram import (
    boards,
    buttons,
    history,
    links,
    messages,
    requests,
)
from app.modules.telegram.api import BotClient, BotError
from app.modules.telegram.cards import Cards, LiveCards, in_session, saved
from app.modules.telegram.links import Person
from app.modules.telegram.pages import Pages
from app.modules.telegram.rich import Page
from app.modules.telegram.screens import Figures, Keys, Overtaken, Place, Turn
from app.modules.telegram.texts import (
    camera_keys,
    fold,
    help_text,
    menu,
    names_menu,
    print_name,
    say,
    speaks,
    topics_menu,
)
from app.modules.telegram.updates import (
    Command,
    Message,
    Press,
    Update,
    command,
    menu_choice,
)

logger = get_logger(__name__)

COMMAND_LIFETIME = timedelta(minutes=5)
_LONGEST_NAME = 60
_ACKNOWLEDGED_WITHIN_SECONDS = 1.0
_BRING_KEYS = frozenset({"camera", "stats", "back"})
_CONTROL = frozenset(
    {
        TelegramAction.PAUSE,
        TelegramAction.RESUME,
        TelegramAction.CANCEL,
        TelegramAction.DISMISS_ALERT,
    }
)
_OF_A_PRINTER = frozenset(
    {TelegramAction.SHOW_PRINTER, TelegramAction.SHOW_CAMERA, TelegramAction.BACK}
)


@dataclass(frozen=True)
class BotFacts:
    telegram_id: int
    username: str
    locale: BotLocale


@dataclass(frozen=True)
class Opened:
    """A press by a linked person on a button of this chat."""

    person: Person
    button: TelegramButton
    locale: BotLocale
    refusal: str | None

    @property
    def reader(self) -> Person:
        """The person, answered in the language of the chat that everybody reads."""
        return replace(self.person, locale=self.locale)


class Conversation:
    def __init__(
        self,
        client: BotClient,
        bot: BotFacts,
        as_person: requests.AsPerson,
        followed: LiveCards,
    ) -> None:
        self._client = client
        self._bot = bot
        self._as_person = as_person
        self._live = followed
        self._pages = Pages(as_person)
        self.cards = Cards(client, as_person, followed)

    async def hear(self, update: Update, *, late: bool) -> None:
        """Answer one update. ``late`` ones waited while PrintStash was away."""
        press = update.callback_query
        message = update.message if press is None else press.message
        topic_id = None if message is None else message.topic_id
        if topic_id is not None:
            client = self._client.within(topic_id)
            within = Conversation(client, self._bot, self._as_person, self._live)
            await within._answer(press, message, late=late)
        else:
            await self._answer(press, message, late=late)

    async def _answer(
        self, press: Press | None, message: Message | None, *, late: bool
    ) -> None:
        try:
            if press is not None:
                await self._pressed(press, late=late)
            elif message is not None:
                await self._written(message)
        except Overtaken:
            logger.debug("telegram answer dropped for a newer one")
        except httpx.HTTPError as exc:
            logger.warning("telegram answer failed: %s", type(exc).__name__)
            await self._excuse(press, message, "busy" if _is_busy(exc) else "other")
        except BotError as exc:
            if exc.status != httpx.codes.BAD_REQUEST:
                raise
            logger.warning("telegram refused an answer: %s", exc)
            await self._excuse(press, message, "other")

    async def _excuse(
        self, press: Press | None, message: Message | None, why: str
    ) -> None:
        text = say(self._bot.locale, f"refused.{why}")
        if press is not None:
            await self._reply(press, text)
        elif message is not None:
            await self._client.send(message.chat.id, text, [])

    async def _written(self, message: Message) -> None:
        moved_to = message.migrate_to_chat_id
        if moved_to is not None:
            await in_session(
                lambda session: links.follow_migration(
                    session, message.chat.id, moved_to
                )
            )
            return
        chat_id, in_group = message.chat.id, message.chat.is_group
        text = (message.text or "").strip()
        printer_id, key = None, None
        if not in_group:
            printer_id = self._live.screens[chat_id].cameras.get(fold(text))
            key = menu_choice(text) if printer_id is None else None
        asked = command(text, self._bot.username) or key
        if message.sender is None or (asked is None and in_group):
            return
        if utcnow().timestamp() - message.date > COMMAND_LIFETIME.total_seconds():
            return
        if printer_id is None and asked is not None and asked.name == "start":
            if asked.argument:
                await self._link(message, asked.argument)
                return
        turn = None
        if not in_group:
            self._live.screens[chat_id].heard(message.message_id)
            turn = self._live.screens[chat_id].turn()
        sender = message.sender.id

        def known(session: Session) -> tuple[Person | None, TelegramChat | None]:
            return links.person_of(session, sender), links.linked_chat(session, chat_id)

        person, chat = await in_session(known)
        if in_group and chat is None:
            return
        if person is None:
            await self._client.send(
                chat_id, say(self._bot.locale, "refused.not_linked"), []
            )
            return
        if chat is not None:
            person = replace(person, locale=chat.locale)
        pressed = printer_id is not None or key is not None
        try:
            if printer_id is not None:
                if not await self.cards.show(
                    person, chat_id, person.locale, printer_id, turn=turn
                ):
                    await self._say(person, chat_id, "refused.permission", turn)
            elif asked is not None:
                if key is not None and turn is not None:
                    await self._set_keys_right(person, chat_id, key, text, turn)
                await self._obey(person, chat_id, asked, turn)
            elif text:
                pressed = await self._status(person, chat_id, text, turn)
            else:
                await self._help(person, chat_id, turn)
        finally:
            if pressed:
                await self._forget_word(message)

    async def _obey(
        self, person: Person, chat_id: int, asked: Command, turn: Turn | None
    ) -> None:
        match asked.name:
            case "status":
                await self._status(person, chat_id, asked.argument, turn)
            case "queue":
                await self.cards.put(chat_id, await self._queue(person), turn=turn)
            case "camera":
                await self._cameras(person, chat_id, turn)
            case "history":
                listed = await self._pages.of_history(person, chat_id, 0)
                await self.cards.put(chat_id, listed, turn=turn)
            case "stats":
                works = isinstance(analytics_configuration(), DuckDBConfig)
                if turn is not None and works:
                    await self._bring_topics(person, chat_id, turn)
                await self._figures(person, chat_id, TelegramTopic.OVERVIEW, turn)
            case "topic" if asked.argument is not None:
                topic = TelegramTopic(asked.argument)
                await self._figures(person, chat_id, topic, turn)
            case "back" if turn is not None:
                await self._bring_main(person, chat_id, "menu.main", turn)
                await self.cards.clear(chat_id, turn)
            case "unknown" if asked.argument is not None:
                word = html.escape(_shortened(asked.argument))
                first = say(person.locale, "command.unknown", name=word)
                await self._help(person, chat_id, turn, first=first)
            case _:
                await self._help(person, chat_id, turn)

    async def _say(
        self, person: Person, chat_id: int, key: str, turn: Turn | None
    ) -> None:
        await self.cards.put(chat_id, Page(say(person.locale, key)), turn=turn)

    async def _help(
        self,
        person: Person,
        chat_id: int,
        turn: Turn | None,
        *,
        first: str | None = None,
    ) -> None:
        text = help_text(person.locale, keys=turn is not None)
        if first is not None:
            text = f"{first}\n\n{text}"
        if turn is None:
            await self._client.send(chat_id, text, [])
        else:
            await self._bring(chat_id, text, menu(person.locale), Keys.MAIN, turn)

    async def _bring(
        self,
        chat_id: int,
        text: str,
        keyboard: Keyboard,
        keys: Keys,
        turn: Turn,
        *,
        cameras: Mapping[str, int] | None = None,
    ) -> None:
        """Change the keys under a private chat, with a message that says so.

        The message before goes only after the new one is there. Telegram may take
        the keys away with the message that brought them.
        """
        screen = turn.screen
        async with self._live.writing(chat_id):
            turn.check()
            helper = await self._client.send(chat_id, text, [], menu=keyboard)
            before, screen.helper = screen.helper, helper
            screen.wrote([helper])
            screen.keys, screen.cameras, screen.figures = keys, cameras or {}, None
            if before is not None:
                await self._forget(chat_id, before)

    async def _bring_main(
        self, person: Person, chat_id: int, key: str, turn: Turn
    ) -> None:
        text = say(person.locale, key)
        await self._bring(chat_id, text, menu(person.locale), Keys.MAIN, turn)

    async def _bring_topics(self, person: Person, chat_id: int, turn: Turn) -> None:
        text = say(person.locale, "stats.pick")
        keyboard = topics_menu(person.locale)
        await self._bring(chat_id, text, keyboard, Keys.TOPICS, turn)

    async def _set_keys_right(
        self, person: Person, chat_id: int, key: Command, word: str, turn: Turn
    ) -> None:
        """Bring the keys that ``key`` belongs to when others are in their place.

        They are others after a language change, or when several keys were pressed so
        fast that one that is not answered had changed them already.
        """
        if key.name in _BRING_KEYS:
            return
        wanted = Keys.TOPICS if key.name == "topic" else Keys.MAIN
        async with self._live.writing(chat_id):
            turn.check()
            there = turn.screen.keys
        if speaks(person.locale, word) and there in {None, wanted}:
            return
        if wanted is Keys.TOPICS:
            await self._bring_topics(person, chat_id, turn)
        else:
            await self._bring_main(person, chat_id, "menu.main", turn)

    async def _forget_word(self, message: Message) -> None:
        """Take a pressed key out of the chat, which keeps only what it asked for."""
        await self._forget(message.chat.id, message.message_id)

    async def _forget(self, chat_id: int, message_id: int) -> None:
        try:
            await self._client.delete(chat_id, message_id)
        except BotError as exc:
            logger.info("telegram kept a message: %s", exc)

    async def _figures(
        self, person: Person, chat_id: int, topic: TelegramTopic, turn: Turn | None
    ) -> None:
        """The statistics of a topic, in place of those that end the chat already."""
        before = None if turn is None else turn.screen.figures
        period = TelegramPeriod.WEEK if before is None else before.period
        page = await self._pages.of_statistics(person, chat_id, topic, period)
        place = None if before is None else before.place
        try:
            place = await self.cards.put(chat_id, page, turn=turn, instead_of=place)
        except BotError as exc:
            if place is None or exc.status != httpx.codes.BAD_REQUEST:
                raise
            place = await self.cards.put(chat_id, page, turn=turn)
        if turn is not None and place.message_id in turn.screen.pages:
            turn.screen.figures = Figures(place, period)

    async def _link(self, message: Message, code: str) -> None:
        in_group = message.chat.is_group
        kind = TelegramChatKind.GROUP if in_group else TelegramChatKind.PERSON

        def redeem(session: Session) -> tuple[TelegramChat, bool] | None:
            chat = links.redeem(
                session,
                self._bot.telegram_id,
                code,
                kind=kind,
                chat_id=message.chat.id,
                title=message.chat.title,
            )
            if chat is None:
                return None
            channel = session.get_one(NotificationChannel, chat.channel_id)
            return chat, notifications_enabled(session) and channel.enabled

        linked = await in_session(redeem)
        keys = None
        if linked is None:
            text = say(self._bot.locale, "link.failed")
        else:
            chat, enabled = linked
            parts = [
                say(chat.locale, f"linked.{kind.value}", name=html.escape(chat.name))
            ]
            if not enabled:
                parts.append(say(chat.locale, "linked.muted"))
            if kind is TelegramChatKind.PERSON:
                parts.append(help_text(chat.locale, keys=True))
            text = "\n\n".join(parts)
            if kind is TelegramChatKind.PERSON:
                keys = menu(chat.locale)
        await self._client.send(message.chat.id, text, [], menu=keys)
        sender = message.sender
        if linked is None or in_group or sender is None:
            return
        person = await in_session(lambda session: links.person_of(session, sender.id))
        if person is not None:
            screen = self._live.screens[message.chat.id]
            screen.keys, screen.cameras = Keys.MAIN, {}
            await self._status(person, message.chat.id, None, None)

    async def _status(
        self, person: Person, chat_id: int, name: str | None, turn: Turn | None
    ) -> bool:
        """The printers, or the one called ``name``. One alone opens at once.

        ``False`` when no printer answers to the name, which the chat is told.
        """
        found = await self.cards.printers(person)
        named = found if name is None else boards.named(found, name)
        if len(named) == 1:
            await self.cards.show(
                person, chat_id, person.locale, named[0].printer_id, turn=turn
            )
        elif name is None:
            await self.cards.show_all(person, chat_id, person.locale, found, turn=turn)
        elif named:
            choice = await in_session(
                lambda session: saved(
                    session, boards.printers(session, chat_id, person.locale, named)
                )
            )
            await self.cards.put(chat_id, choice, turn=turn)
        else:
            await self._say_unknown(person, chat_id, name, turn)
            return False
        return True

    async def _say_unknown(
        self, person: Person, chat_id: int, name: str, turn: Turn | None
    ) -> None:
        shown = html.escape(_shortened(name))
        text = say(person.locale, "status.unknown", name=shown)
        if turn is None:
            await self._client.send(chat_id, text, [])
        else:
            await self._bring(chat_id, text, menu(person.locale), Keys.MAIN, turn)

    async def _turn_to(self, message: Message, opened: Opened) -> None:
        """Show the page a button leads to in place of its message."""
        button, person, chat_id = opened.button, opened.reader, message.chat.id
        if button.topic is not None and button.period is not None:
            page = await self._pages.of_statistics(
                person, chat_id, button.topic, button.period
            )
            place = await self._replace(message, page)
            screen = self._live.screens[chat_id]
            shown = None if screen.figures is None else screen.figures.place
            if shown is not None and shown.message_id == place.message_id:
                screen.figures = Figures(place, button.period)
        elif button.page is not None:
            page = await self._pages.of_history(person, chat_id, button.page)
            await self._replace(message, page)
        else:
            found = await self.cards.printers(person)
            await self.cards.show_all(
                person, chat_id, person.locale, found, instead_of=_place(message)
            )

    async def _replace(self, message: Message, page: Page) -> Place:
        """Turn a message into a page."""
        return await self.cards.put(message.chat.id, page, instead_of=_place(message))

    async def _show_print(
        self,
        message: Message,
        opened: Opened,
        *,
        photograph: bool = False,
        question: TelegramAction | None = None,
        just: boards.Just | None = None,
    ) -> None:
        """One ended print. Without it the history takes its place."""
        person, button, chat_id = opened.reader, opened.button, message.chat.id
        page, job_id = button.page or 0, button.job_id

        def composed(session: Session) -> tuple[ChatMessage, int, int | None] | None:
            user = session.get_one(User, person.user_id)
            job = history.visible_job(session, user, job_id)
            if job is None or job_id is None:
                return None
            shown = history.card(
                session,
                chat_id,
                opened.locale,
                user,
                job,
                page,
                question=question,
                just=just,
            )
            return saved(session, shown), job.file_id, history.photo_id(session, job_id)

        found = await in_session(composed)
        if found is None or job_id is None:
            await self._replace(
                message, await self._pages.of_history(person, chat_id, page)
            )
            return
        shown, file_id, photo_id = found
        photo = (
            await self._pages.print_photo(
                person, button.printer_id, job_id, file_id, photo_id
            )
            if photograph
            else None
        )
        kept = message.photos if button.view is TelegramView.PRINT else ()
        photos = kept if photo is None else [photo]
        await self._replace(message, Page.of(shown, photos))

    async def _queue(self, person: Person) -> Page:
        response = await self._as_person(
            person, "GET", "fleet/queue", params={"history_limit": 0}
        )
        response.raise_for_status()
        waiting = [
            job for job in response.json() if job["state"] == PrintJobState.QUEUED.value
        ]

        def named(session: Session) -> Page:
            ids = {job["printer_id"] for job in waiting if job["printer_id"]}
            names = dict(
                session.exec(
                    select(col(Printer.id), Printer.name).where(
                        col(Printer.id).in_(ids)
                    )
                ).all()
            )
            return boards.queue(
                person.locale,
                [
                    (print_name(job["display_name"]), names.get(job["printer_id"]))
                    for job in waiting
                ],
            )

        return await in_session(named)

    async def _cameras(self, person: Person, chat_id: int, turn: Turn | None) -> None:
        def seen(session: Session) -> list[tuple[int, str]]:
            user = session.get_one(User, person.user_id)
            ids = cameras.visible_camera_printers(session, user)
            rows = session.exec(
                select(col(Printer.id), Printer.name)
                .where(col(Printer.id).in_(ids))
                .order_by(Printer.name)
            ).all()
            return [(printer_id, name) for printer_id, name in rows if printer_id]

        names = await in_session(seen)
        printer_ids = [printer_id for printer_id, _ in names]
        if not names:
            await self._say(person, chat_id, "camera.none", turn)
            return
        if len(names) == 1:
            shown = await self.cards.show(
                person,
                chat_id,
                person.locale,
                printer_ids[0],
                turn=turn,
                needs_photo=True,
            )
        else:
            if turn is not None:
                keys = camera_keys(person.locale, names[: boards.SHOWN_AT_ONCE])
                await self._bring(
                    chat_id,
                    say(person.locale, "camera.pick"),
                    names_menu(person.locale, keys),
                    Keys.CAMERAS,
                    turn,
                    cameras={fold(label): each for label, each in keys.items()},
                )
            shown = await self.cards.album(
                person, chat_id, person.locale, printer_ids, turn
            )
        if not shown:
            await self._say(person, chat_id, "camera.failed", turn)
        if turn is None and len(names) > 1:
            choice = await in_session(
                lambda session: saved(
                    session,
                    boards.camera_choice(session, chat_id, person.locale, names),
                )
            )
            await self.cards.put(chat_id, Page.of(choice))

    async def _pressed(self, press: Press, *, late: bool) -> None:
        message = press.message
        if message is None or press.data is None:
            await self._reply(press, say(self._bot.locale, "refused.expired"))
            return
        token, sender, chat_id = press.data, press.sender.id, message.chat.id
        opened = await in_session(
            lambda session: _open(session, token, sender, chat_id, late=late)
        )
        if isinstance(opened, str):
            await self._reply(press, say(self._bot.locale, f"refused.{opened}"))
            return
        person, button = opened.person, opened.button
        if self._live.follows(chat_id, message.message_id):
            self._live.hold(chat_id)
        if opened.refusal is not None:
            await self._reply(press, say(person.locale, f"refused.{opened.refusal}"))
            if opened.refusal == "expired":
                await self._show(message, opened, photograph=True)
            return
        action = button.action
        if action is TelegramAction.SHOW_CAMERA:
            await self._show_camera(press, message, opened)
            return
        if action in buttons.READING:
            await self._reply(press, None)
            if action is TelegramAction.SHOW_PRINT:
                await self._show_print(message, opened, photograph=True)
            elif action is TelegramAction.SHOW_PRINTER and button.printer_id:
                if not await self.cards.show(
                    person,
                    chat_id,
                    opened.locale,
                    button.printer_id,
                    instead_of=_card_place(message, button),
                ):
                    await self._turn_to(message, opened)
            elif action is TelegramAction.BACK:
                await self._show(message, opened)
            else:
                await self._turn_to(message, opened)
            return
        if action in buttons.CONFIRMED_FIRST and not button.confirmed:
            if not await in_session(
                lambda session: messages.still_stands(session, button)
            ):
                await self._over(press, message, opened)
                return
            await self._reply(press, None)
            await self._show(message, opened, question=action)
            return
        await self._act(press, message, opened)

    async def _over(self, press: Press, message: Message, opened: Opened) -> None:
        """Say that what the button was for has changed, and show what is there now."""
        await self._reply(press, say(opened.person.locale, "refused.over"))
        await self._show(message, opened, photograph=True)

    async def _show_camera(
        self, press: Press, message: Message, opened: Opened
    ) -> None:
        """Photograph a printer. A slow camera does not keep the button waiting."""
        printer_id = opened.button.printer_id
        if printer_id is None:
            raise ValueError("a camera button names its printer")
        done = asyncio.Event()

        async def show() -> bool:
            try:
                return await self.cards.show(
                    opened.person,
                    message.chat.id,
                    opened.locale,
                    printer_id,
                    instead_of=_card_place(message, opened.button),
                    needs_photo=True,
                )
            finally:
                done.set()

        async def acknowledge() -> bool:
            try:
                async with asyncio.timeout(_ACKNOWLEDGED_WITHIN_SECONDS):
                    await done.wait()
            except TimeoutError:
                await self._reply(press, None)
                return True
            return False

        shown, answered = await asyncio.gather(show(), acknowledge())
        if not answered:
            failed = None if shown else say(opened.person.locale, "camera.failed")
            await self._reply(press, failed)
        elif not shown:
            text = say(opened.locale, "camera.failed")
            await self._client.send(message.chat.id, text, [])

    async def _act(self, press: Press, message: Message, opened: Opened) -> None:
        """Do what the button says, once, and show what came of it."""
        person, button, chat_id = opened.person, opened.button, message.chat.id
        asked = await in_session(lambda session: requests.of(session, button))
        if asked is None or not await in_session(
            lambda session: buttons.claim(
                session, button.token, person.user_id, utcnow()
            )
        ):
            if await in_session(
                lambda session: buttons.is_repeated(
                    session, button.token, person.user_id, utcnow()
                )
            ):
                await self._reply(press, None)
                self._live.hurry(chat_id)
                return
            await self._over(press, message, opened)
            return
        try:
            response = await self._as_person(
                person,
                asked.method,
                asked.path,
                json=asked.json,
                params=asked.params,
                headers=asked.headers,
            )
            result = requests.read(button.action, response)
        except httpx.HTTPError as exc:
            logger.warning("telegram action got no answer: %s", type(exc).__name__)
            result = requests.Result(None)
        await in_session(lambda session: _record(session, person, button, result))
        if result.refusal is not None:
            await self._reply(press, say(person.locale, f"refused.{result.refusal}"))
            await self._show(message, opened, photograph=result.refusal == "over")
            return
        state = messages.FOLLOWS.get(button.action)
        if (
            result.outcome is TelegramOutcome.DONE
            and state is not None
            and button.printer_id is not None
        ):
            self._live.asked(button.printer_id, button.job_id, state)
        did = messages.outcome_line(
            person.locale, button.action, person.username, result.outcome
        )
        await asyncio.gather(
            self._reply(press, did, alert=result.outcome is None),
            self._show(
                message, opened, just=boards.Just(button.action, result.outcome)
            ),
        )

    async def _show(
        self,
        message: Message,
        opened: Opened,
        *,
        photograph: bool = False,
        question: TelegramAction | None = None,
        just: boards.Just | None = None,
    ) -> None:
        """Write the pressed message again, as things are now."""
        button, chat_id = opened.button, message.chat.id
        if button.view is TelegramView.PRINT:
            await self._show_print(message, opened, question=question, just=just)
            return
        if button.view is not TelegramView.NOTICE:
            if (
                button.view is TelegramView.PAGE
                or button.printer_id is None
                or not await self.cards.show(
                    opened.person,
                    chat_id,
                    opened.locale,
                    button.printer_id,
                    instead_of=_card_place(message, button),
                    photograph=photograph,
                    question=None if question is None else (question, button.job_id),
                    just=just,
                )
            ):
                await self._turn_to(message, opened)
            return

        def noticed(session: Session) -> ChatMessage | None:
            delivery = session.get(NotificationDelivery, button.delivery_id)
            chat = links.linked_chat(session, chat_id)
            if delivery is None or chat is None:
                return None
            context = messages.context_of(delivery)
            return saved(
                session,
                messages.notice(session, chat, delivery, context, question=question),
            )

        shown = await in_session(noticed)
        if shown is not None:
            await self._edit(message, shown)

    async def _edit(self, message: Message, shown: ChatMessage) -> None:
        await self._client.edit(
            message.chat.id,
            message.message_id,
            shown.text,
            shown.keyboard,
            is_photo=bool(message.photo),
        )

    async def _reply(
        self, press: Press, text: str | None, *, alert: bool = True
    ) -> None:
        """End the press in the person's app. One that took too long has no end."""
        try:
            await self._client.answer(
                press.id, text or "", alert=alert and text is not None
            )
        except BotError as exc:
            logger.info("telegram press not answered status=%s", exc.status)


def _place(message: Message) -> Place | None:
    """Where a page goes instead of ``message``, unless that is not a page itself."""
    if message.rich_message is None:
        return None
    return Place(message.chat.id, message.message_id, message.photos)


def _shortened(words: str) -> str:
    return words if len(words) <= _LONGEST_NAME else f"{words[:_LONGEST_NAME]}…"


def _card_place(message: Message, button: TelegramButton) -> Place | None:
    """Where a card opened from ``message`` goes, with the photo that it shows."""
    place = _place(message)
    if place is None or button.view is TelegramView.PRINTER:
        return place
    return replace(place, photos=())


def _is_busy(exc: httpx.HTTPError) -> bool:
    return (
        isinstance(exc, httpx.HTTPStatusError)
        and exc.response.status_code == httpx.codes.SERVICE_UNAVAILABLE
    )


def _may(session: Session, person: Person, button: TelegramButton) -> bool:
    reads = button.action in buttons.READING
    if reads and (button.action not in _OF_A_PRINTER or button.printer_id is None):
        return True
    if button.printer_id is None:
        return False
    user = session.get_one(User, person.user_id)
    role = printer_rbac.effective_printer_role(session, user, button.printer_id)
    if button.action is TelegramAction.SHOW_CAMERA and not cameras.can_view(
        session, user, button.printer_id
    ):
        return False
    if reads:
        return role is not None
    needed = PrinterRole.CONTROL if button.action in _CONTROL else PrinterRole.PRINT
    return printer_rbac.role_allows(role, needed)


def _open(
    session: Session, token: str, sender: int, chat_id: int, *, late: bool
) -> Opened | str:
    """The press, or why it cannot even be told whose it is or what it is on."""
    person = links.person_of(session, sender)
    if person is None:
        return "not_linked"
    button = session.get(TelegramButton, token)
    if button is None or button.chat_id != chat_id:
        return "expired"
    chat = links.linked_chat(session, chat_id)
    if chat is None:
        return "expired"
    refusal = None
    if buttons.is_expired(button, utcnow()):
        refusal = "expired"
    elif not _may(session, person, button):
        refusal = "permission"
    elif late and button.action not in buttons.READING:
        refusal = "late"
    return Opened(person, button, chat.locale, refusal)


def _record(
    session: Session, person: Person, button: TelegramButton, result: requests.Result
) -> None:
    if result.outcome is not None:
        buttons.settle(session, button.token, result.outcome)
    audit.record(
        session,
        action=f"telegram.{button.action.value}",
        resource_type="printer",
        resource_id=button.printer_id,
        diff={
            "job_id": button.job_id,
            "outcome": ("unknown" if result.outcome is None else result.outcome.value),
        },
        actor_id=person.user_id,
        ip="telegram",
    )
