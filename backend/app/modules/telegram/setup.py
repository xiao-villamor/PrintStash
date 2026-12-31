"""Check a bot's token with Telegram and tell it which commands to offer."""

from app.core.errors import ErrorKind, OperationError
from app.core.logging import get_logger
from app.db.models import BotLocale, TelegramBotProblem
from app.modules.telegram.api import BotClient, BotError, BotIdentity, is_token
from app.modules.telegram.texts import COMMANDS, say

logger = get_logger(__name__)


def _refused(problem: TelegramBotProblem) -> OperationError:
    if problem is TelegramBotProblem.UNAUTHORIZED:
        return OperationError("telegram_token_refused", kind=ErrorKind.UNPROCESSABLE)
    if problem is TelegramBotProblem.WEBHOOK:
        return OperationError("telegram_bot_in_use", kind=ErrorKind.CONFLICT)
    return OperationError("telegram_unreachable", kind=ErrorKind.UPSTREAM)


async def identify(token: str) -> BotIdentity:
    """The bot behind ``token``. One that another program answers for is refused."""
    if not is_token(token):
        raise _refused(TelegramBotProblem.UNAUTHORIZED)
    client = BotClient(token)
    try:
        identity = await client.identity()
        webhook = await client.has_webhook()
    except BotError as exc:
        raise _refused(exc.problem) from None
    if webhook:
        raise _refused(TelegramBotProblem.WEBHOOK)
    return identity


async def introduce(token: str) -> None:
    """List the commands in groups. In private the keys under the chat replace them."""
    client = BotClient(token)
    try:
        for locale in BotLocale:
            language = None if locale is BotLocale.ENGLISH else locale.value[:2]
            await client.clear_commands(language)
            await client.set_group_commands(
                language,
                [
                    (say(locale, f"name.{name}"), say(locale, f"command.{name}"))
                    for name in COMMANDS
                ],
            )
    except BotError as exc:
        logger.warning("telegram commands not set: %s", exc.problem.value)
