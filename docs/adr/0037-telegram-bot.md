# Let the Telegram bot act as the person who pressed

PrintStash sends print notices to Telegram with buttons that pause a printer, release a bed or queue a print again. A chat is a weaker place than the web app: a message stays on a phone for months, a group has members PrintStash does not know, and a press can arrive hours late. The bot is therefore only another way to reach the same API, never a second set of rules.

## Sign in as one person

A press carries the Telegram account that made it. The [private chat](../../backend/app/db/models/telegram.py) linked to that account names one PrintStash user. The [caller](../../backend/app/bootstrap/telegram.py) mints a token for that user that lasts two minutes and calls the HTTP API inside the process, as the MCP server does. Permissions, validation, maintenance and the audit trail are the ones the web gets.

A group can receive notices, but it grants nothing. Each member acts with their own linked account, and a member without one is told how to link it.

An administrator does not type chat IDs. A person proves which chat is theirs by opening a link with a random code, which PrintStash stores only as a hash. It works once, within ten minutes, in the kind of chat it was made for.

## Say what is known

A [button](../../backend/app/modules/telegram/buttons.py) that changes something works once. PrintStash marks it as used before it asks the printer. If the process stops in between, or the printer fails to answer, the message says that nobody knows and asks to check the printer. Showing "failed" would invite a second press.

Pausing, reviewing and dismissing an alert happen at once, because each can be undone or does no harm. Resuming, cancelling, releasing the bed and printing again ask first. The confirmation lasts a minute.

A button belongs to the print that its message showed. Before it asks for a confirmation, PrintStash checks that this print still runs or still holds the bed. A card left in a chat overnight would otherwise ask about the print that came after, and people confirm without reading twice.

A press that waited while PrintStash was away is not executed. The printer may be doing something else by then, and the person has no way to see it. The button stays usable.

A printer takes a few seconds to report what it was told. Until it does, for at most half a minute, every card and list shows the state it was asked for and looks again soon. A second tap of the same person on a button is a double tap: it is answered with nothing and writes nothing. Otherwise the second answer, read from a printer that had not reported yet, would show it printing with a Pause button when it was paused.

The bot asks the API inside the same process. A request that began runs to its end even if the bot stops waiting for it, as it does for a slow camera. Cancelling one closes its database session while a worker thread may still read from it, which crashes the process on SQLite.

## Read from the API process

The [reader](../../backend/app/modules/telegram/reader.py) asks Telegram for updates and waits up to 25 seconds for an answer. This works behind a home router without a public address, which a webhook would need. The wait never ends by itself, so it is a live connection like a printer's and not a Job. Telegram accepts one reader per bot, so processes that share a vault agree on one through a lease.

The reader keeps its connection to Telegram open between answers, because opening one can take longer than everything PrintStash does for a press.

Sending stays in the notification Jobs, with their retries. The [composer](../../backend/app/modules/telegram/messages.py) writes the message when it is sent, and again after each press, from the state the print has then.

## Show few things, and keep them true

A private chat has keys under the messages and no command list, so that nothing has to be remembered. Statistics and Camera replace those keys with their own, the topics or the printers, and Back returns. A key sends its word as a message, which the bot deletes so that the chat keeps only the answers. A group has the commands, because its keys would appear to everybody. The printers behind the camera keys are remembered by [chat](../../backend/app/modules/telegram/screens.py), so two printers with one name, or one called like a command, still open. At most one button of a message is blue, the one a person most likely wants or the period being shown, and only a confirmed cancel is red.

PrintStash keeps its language in each browser, so the server has none to give the bot. Choosing a language in the menu or in Settings also sends it to the bot. The private chat of that person follows it. The bot has one more language, for groups and for people it does not know, and it follows only the administrator who set the bot up.

With one printer, the bot opens it. With several, it lists them by who needs somebody, because a farm is read by exception. Both are [boards](../../backend/app/modules/telegram/boards.py) of the same fleet summary the web shows.

The last [card](../../backend/app/modules/telegram/cards.py) or list opened in a private chat follows the printers once a minute for an hour. There is one per chat and it lives in memory: a chat full of live messages would meet Telegram's limits, and a restart only stops the updates, which the message then says. The updates reuse the stored buttons while they say the same.

A private chat also keeps one answer at a time. A new page deletes the one before, because a phone shows little and an old card with buttons invites mistakes. Notices stay. Updates are answered side by side, so each key takes a number when it arrives and an answer that is no longer the last is dropped. Otherwise a slow chart could land after **Back** and bring its keys with it. A dropped answer may have changed the keys already, so an answer also checks that the keys it belongs to are there, and Back takes the last answer away. When a notice arrived below the statistics, the next topic is a new message at the end instead of an edit above it. Telegram numbers the messages of a bot one after another, so a gap tells that something came in between. A group keeps everything, because others may be reading.

A list, a printer, the history and the statistics are [pages](../../backend/app/modules/telegram/rich.py): rich messages in which Telegram itself lays out the photos, a table and the buttons. A page is edited in place, and a photo it already has is named and not sent again. The keys travel in a short message of their own, because Telegram refuses to edit a message that brought keys. A notice stays a photo with a caption, which is what a locked phone shows. HTML widgets would allow more, but Telegram has refused them from bots since November 2026.

[History](../../backend/app/modules/telegram/history.py) and [statistics](../../backend/app/modules/telegram/statistics.py) read the same API as their pages in the web, so a chat never shows a figure the web would not.

## Draw the charts here

Telegram has no charts, so PrintStash [draws](../../backend/app/modules/telegram/charts.py) them with Pillow, which it already uses for thumbnails. A browser or a plotting library would cost more memory than the rest of the bot. A picture is drawn at its final size, one at a time in a thread of its own, so several people asking at once cannot occupy the server. The font is Inter, as in the web, shipped with the module. Chinese and Japanese need a system font, which the image installs.

A [camera](../../backend/app/modules/telegram/frames.py) can take seconds to answer. Its last frame stays in memory for ten minutes, two people who look at once ask it once, and in a private chat a list or a card is sent without a slow camera and completed a moment later. When the camera fails, the old photo goes away: next to fresh figures it would pass for a new one. The frame lives in the process on purpose: storing it would keep photos nobody asked to keep.

## Check access twice

A private chat hears about a printer only while its person can see it. This is checked when the event is recorded and again when it is sent, because a grant can be revoked in between. Photos follow the camera permission.

After a restore, a linked chat survives only if the replaced database had the same link, as in [restored access](0007-restored-access.md). Buttons and codes never survive.
