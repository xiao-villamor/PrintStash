"""Answer the people who write to the bot or press its buttons."""

import asyncio
import html
from dataclasses import dataclass, replace
from datetime import timedelta

import httpx
from sqlmodel import Session, col, select

from app.core.logging import get_logger
from app.core.time import utcnow
from app.db.models import (
    BotLocale,
    NotificationDelivery,
    Printer,
    PrinterRole,
    PrintJobState,
    TelegramAction,
    TelegramButton,
    TelegramChat,
    TelegramChatKind,
    TelegramPeriod,
    TelegramTopic,
    TelegramView,
    User,
)
from app.modules.administration import audit
from app.modules.identity import printer_rbac
from app.modules.notifications.bot_chats import ChatMessage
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
from app.modules.telegram.cards import (
    Cards,
    Figures,
    LiveCards,
    Place,
    in_session,
    saved,
)
from app.modules.telegram.links import Person
from app.modules.telegram.pages import Pages
from app.modules.telegram.rich import Page
from app.modules.telegram.texts import (
    help_text,
    menu,
    names_menu,
    print_name,
    say,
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
_CONTROL = frozenset(
    {
        TelegramAction.PAUSE,
        TelegramAction.RESUME,
        TelegramAction.CANCEL,
        TelegramAction.DISMISS_ALERT,
    }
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
        press, message = update.callback_query, update.message
        try:
            if press is not None:
                await self._pressed(press, late=late)
            elif message is not None:
                await self._written(message)
        except httpx.HTTPStatusError as exc:
            busy = exc.response.status_code == httpx.codes.SERVICE_UNAVAILABLE
            text = say(self._bot.locale, "refused.busy" if busy else "refused.other")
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
        key = None if message.chat.is_group else menu_choice(message.text)
        asked = command(message.text, self._bot.username) or key
        if message.sender is None or (asked is None and message.chat.is_group):
            return
        if utcnow().timestamp() - message.date > COMMAND_LIFETIME.total_seconds():
            return
        if asked is not None and asked.name == "start" and asked.argument:
            await self._link(message, asked.argument)
            return
        sender = message.sender.id
        person = await in_session(lambda session: links.person_of(session, sender))
        chat_id = message.chat.id
        if message.chat.is_group and not await in_session(
            lambda session: links.linked_chat(session, chat_id) is not None
        ):
            return
        if person is None:
            await self._client.send(
                chat_id, say(self._bot.locale, "refused.not_linked"), []
            )
            return
        named = asked is None and await self._status(
            person, chat_id, message.text or ""
        )
        if not named:
            await self._obey(person, chat_id, asked)
        if named or key is not None:
            await self._forget_word(message)

    async def _obey(self, person: Person, chat_id: int, asked: Command | None) -> None:
        before = self._live.figures.pop(chat_id, None)
        match asked.name if asked is not None else "help":
            case "status":
                name = None if asked is None else asked.argument
                if not await self._status(person, chat_id, name):
                    await self._status(person, chat_id, None)
            case "queue":
                await self.cards.write(chat_id, None, await self._queue(person))
            case "camera":
                await self._cameras(person, chat_id)
            case "history":
                listed = await self._pages.of_history(person, chat_id, 0)
                await self.cards.write(chat_id, None, listed)
            case "stats":
                if chat_id > 0:
                    await self._client.send(
                        chat_id,
                        say(person.locale, "stats.pick"),
                        [],
                        menu=topics_menu(person.locale),
                    )
                await self._figures(person, chat_id, TelegramTopic.OVERVIEW, None)
            case "topic" if asked is not None and asked.argument is not None:
                topic = TelegramTopic(asked.argument)
                await self._figures(person, chat_id, topic, before)
            case "back":
                text = say(person.locale, "menu.main")
                await self._client.send(chat_id, text, [], menu=menu(person.locale))
            case _:
                await self._client.send(
                    chat_id,
                    help_text(person.locale, keys=chat_id > 0),
                    [],
                    menu=menu(person.locale) if chat_id > 0 else None,
                )

    async def _forget_word(self, message: Message) -> None:
        """Take a pressed key out of the chat, which keeps only what it asked for."""
        try:
            await self._client.delete(message.chat.id, message.message_id)
        except BotError as exc:
            logger.info("telegram kept the word of a key: %s", exc)

    async def _figures(
        self,
        person: Person,
        chat_id: int,
        topic: TelegramTopic,
        before: Figures | None,
    ) -> None:
        """The statistics of a topic, in place of those that end the chat already."""
        period = TelegramPeriod.WEEK if before is None else before.period
        page = await self._pages.of_statistics(person, chat_id, topic, period)
        place = None if before is None else before.place
        try:
            place = await self.cards.write(chat_id, place, page)
        except BotError as exc:
            if place is None or exc.status != httpx.codes.BAD_REQUEST:
                raise
            place = await self.cards.write(chat_id, None, page)
        if chat_id > 0:
            self._live.figures[chat_id] = Figures(place, period)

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
            return None if chat is None else (chat, notifications_enabled(session))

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
            await self._status(person, message.chat.id, None)

    async def _status(self, person: Person, chat_id: int, name: str | None) -> bool:
        """The printers, or the one called ``name``. One alone opens at once.

        ``False`` when no printer answers to the name. Nothing is written then.
        """
        found = await self.cards.printers(person)
        only = found[0] if len(found) == 1 and name is None else None
        board = only or boards.named(found, name)
        if board is not None:
            await self.cards.show(person, chat_id, person.locale, board.printer_id)
            return True
        if name is not None:
            return False
        await self.cards.show_all(person, chat_id, person.locale, found)
        return True

    async def _turn_to(self, message: Message, opened: Opened) -> None:
        """Show the page a button leads to in place of its message."""
        button, person, chat_id = opened.button, opened.person, message.chat.id
        if button.topic is not None and button.period is not None:
            page = await self._pages.of_statistics(
                person, chat_id, button.topic, button.period
            )
            place = await self._replace(message, page)
            shown = self._live.figures.get(chat_id)
            if shown is not None and shown.place.message_id == place.message_id:
                self._live.figures[chat_id] = Figures(place, button.period)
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
        chat_id = message.chat.id
        async with self._live.writing(chat_id):
            if self._live.follows(chat_id, message.message_id):
                self._live.drop(chat_id)
            return await self.cards.write(chat_id, _place(message), page)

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
        person, button, chat_id = opened.person, opened.button, message.chat.id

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
        await self.cards.write(chat_id, _place(message), Page.of(shown, photos))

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

    async def _cameras(self, person: Person, chat_id: int) -> None:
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
        if not names:
            await self._client.send(chat_id, say(person.locale, "camera.none"), [])
        elif len(names) == 1:
            if not await self.cards.show(
                person, chat_id, person.locale, names[0][0], needs_photo=True
            ):
                text = say(person.locale, "camera.failed")
                await self._client.send(chat_id, text, [])
        elif chat_id > 0:
            await self._client.send(
                chat_id,
                say(person.locale, "camera.pick"),
                [],
                menu=names_menu(
                    person.locale, [name for _, name in names[: boards.SHOWN_AT_ONCE]]
                ),
            )
            await self.cards.album(
                person, chat_id, person.locale, [printer_id for printer_id, _ in names]
            )
        else:
            await self.cards.album(
                person, chat_id, person.locale, [printer_id for printer_id, _ in names]
            )
            choice = await in_session(
                lambda session: saved(
                    session,
                    boards.camera_choice(session, chat_id, person.locale, names),
                )
            )
            await self.cards.write(chat_id, None, Page.of(choice))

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
                await self._show(message, opened)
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
                await self.cards.show(
                    person,
                    chat_id,
                    opened.locale,
                    button.printer_id,
                    instead_of=_card_place(message, button),
                )
            elif action is TelegramAction.BACK:
                await self._show(message, opened)
            else:
                await self._turn_to(message, opened)
            return
        if action in buttons.CONFIRMED_FIRST and not button.confirmed:
            await self._reply(press, None)
            await self._show(message, opened, question=action)
            return
        await self._act(press, message, opened)

    async def _show_camera(
        self, press: Press, message: Message, opened: Opened
    ) -> None:
        printer_id = opened.button.printer_id
        if printer_id is not None and await self.cards.show(
            opened.person,
            message.chat.id,
            opened.locale,
            printer_id,
            instead_of=_card_place(message, opened.button),
            needs_photo=True,
        ):
            await self._reply(press, None)
        else:
            await self._reply(press, say(opened.person.locale, "camera.failed"))

    async def _act(self, press: Press, message: Message, opened: Opened) -> None:
        """Do what the button says, once, and show what came of it."""
        person, button = opened.person, opened.button
        asked = await in_session(lambda session: requests.of(session, button))
        if asked is None:
            await self._reply(press, say(person.locale, "refused.over"))
            await self._show(message, opened)
            return
        if not await in_session(
            lambda session: buttons.claim(
                session, button.token, person.user_id, utcnow()
            )
        ):
            await self._reply(press, say(person.locale, "refused.over"))
            await self._show(message, opened)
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
            await self._show(message, opened)
            return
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
                    photograph=False,
                    question=question,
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


def _card_place(message: Message, button: TelegramButton) -> Place | None:
    """Where a card opened from ``message`` goes, with the photo that it shows."""
    place = _place(message)
    if place is None or button.view is TelegramView.PRINTER:
        return place
    return replace(place, photos=())


def _may(session: Session, person: Person, button: TelegramButton) -> bool:
    if button.action in buttons.READING:
        return True
    if button.printer_id is None:
        return False
    needed = PrinterRole.CONTROL if button.action in _CONTROL else PrinterRole.PRINT
    user = session.get_one(User, person.user_id)
    role = printer_rbac.effective_printer_role(session, user, button.printer_id)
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
