# Notification channels

Turn notifications on under **Settings → Notifications**, then choose **Add
channel**. **Send a test notification** says whether the receiver took the
message. Only administrators manage channels. Everybody can connect their own
Telegram once there is a bot.

| Channel | What you paste | Photo of the print |
| --- | --- | --- |
| Webhook | The address that receives the JSON, and an optional signing secret | A description of it, never the image |
| Discord | The webhook URL of the Discord channel | In the message |
| Telegram bot | The bot token, once. People connect with a QR code | In the message, with buttons |
| Telegram, text only | A bot token and a chat ID | In the message |
| ntfy | The topic, and optionally your server and token | In the message |
| Bark | The device key, and optionally your server | No |
| WeCom group robot | The robot's webhook address | In a second message |
| Feishu group robot | The robot's webhook address, and its signing secret if it has one | No |
| DingTalk group robot | The robot's webhook address, and its signing secret if it has one | No |

Bark and the Feishu and DingTalk robots show an image only from a public web
address or from an app registered with the service. PrintStash never puts your
photos on a public address, so these channels send text.

Messages are in English, except those of the Telegram bot, which speaks the
language each person uses in PrintStash. Set `VAULT_PUBLIC_URL` to the address where you open
PrintStash to get a link to the print in each one.

A print has the name its queue entry shows. One started at the printer has the
name the printer gives it.

When a Bambu Lab or Elegoo Centauri printer stops a print because of an error,
the message has the error's code. It adds the cause, and for Bambu Lab the part
that reported a failure, when PrintStash knows them.

"Print outcome unknown" means that PrintStash did not see how a print ended, for
example after a power cut, or that the printer did not say how it ended. Look at the printer: the part may be fine. The message
comes with the **Print failed** event, so there is nothing else to turn on.

## Webhook fields

The body is `{"event": …, "data": {…}}`. For a print, `data` includes:

| Field | Value |
| --- | --- |
| `display_name` | The name PrintStash shows for the print |
| `filename` | The name of the file on the printer |
| `error` | The error as the printer or PrintStash recorded it |
| `outcome_unknown` | With `print_failed`: `true` when nobody saw the print end, or the printer did not say how it ended |
| `fault_code` | The printer's code, written as its maker writes it |
| `cause` | What the code means, in words, or `null` |
| `fault` | The same cause as a fixed identifier, or `null` |
| `fault_part` | With `print_failed`: the part that reported it, in words, or `null` |

`fault_code` and `fault_part` are absent when the printer gave no code. `cause` can
also come without a code when a printer pauses.

## Telegram bot

An administrator sets it up once:

1. In Telegram, open **@BotFather**, send `/newbot` and choose a name.
2. Paste the token it gives into **Settings → Telegram bot**.

Then each person presses **Connect my Telegram** and scans the code with their
phone. Administrators can also connect a group.

A private chat gets news only about the printers that person can see, with a photo
if they can also see the camera. The buttons depend on the print:

| When | Buttons |
| --- | --- |
| A print ends | Came out well, Came out badly, Print again |
| A print fails or is cancelled | Print again, See camera |
| A print may be failing | Pause, Not a failure, Cancel print, See camera |
| A print is paused | Resume, Cancel print, See camera |
| The bed waits for the next print | Bed is empty, next |

Each button does what that person may do in PrintStash and nothing more. Resume,
Cancel print, Bed is empty and Print again ask first. In a group, each member
acts with their own connected Telegram.

In a private chat, five keys stay under the messages. The word a key sends
disappears and each answer takes the place of the last one, so the chat keeps its
notices and what you looked at last:

| Key | What it shows |
| --- | --- |
| Printers | The cameras of up to six printers and what each one does, those that need you first. Press a name to open it. With one printer, its photo, progress and buttons |
| Camera | A photo of each printer, up to ten, and a key for each one |
| Queue | The prints that wait |
| History | Your ended prints, six at a time. Press one to see its photo, say how it came out or print it again |
| Statistics | A chart of your prints, printers, Models, filament, failures or costs, for 7 days, 30 days, a year or all time |

Statistics and Camera change the keys to their topics or printers. **Back**
returns to the five and takes the last answer out of the chat.

Write a printer's name, or how it starts, to open that printer. If several fit,
the bot asks which one. While something prints, the last list or printer you opened
updates itself every minute for an hour. A slow camera does not hold the answer:
the photo appears a moment later.

In a group, write the commands instead, such as `/status` or `/status Voron`.
Telegram offers them in the language of each phone. With several bots in the group,
add the name of yours, as in `/status@your_bot`, or Telegram may give the command to
another one. In a group with topics, the bot answers in the topic you wrote in.

Connecting a chat or a group again keeps the events, printers and photos you chose
for it.

A private chat uses the language you choose in PrintStash and changes with it.
Groups use the language of the administrator who set up the bot.

PrintStash asks Telegram for messages, so it needs no public address and no open
port, only a connection to `api.telegram.org`. A bot serves one program: do not
share its token with another PrintStash or another tool. If a button was pressed
while PrintStash was off, nothing happens later, and you can press it again.

Messages and photos pass through Telegram, whose bot chats are not end-to-end
encrypted.

## Bark

Open the Bark app on the iPhone and copy its test address. In
`https://api.day.app/<key>/…` the device key is the part after the server. Leave
**Server URL** empty for Bark's own server, or enter yours.

A failed print, a suspected failure, an offline printer and a printer that needs
you are sent as time-sensitive, so iOS can show them during a Focus.

## Group robots

Add a custom robot to the group and copy the webhook address it shows. Treat the
address as a password: anyone who has it can post to the group. PrintStash
encrypts it and never shows it again.

Feishu and DingTalk let you protect the robot:

- **Signature.** Copy the secret into **Signing secret**. The server's clock must
  be right, because both services refuse a signature that is an hour old.
- **Keyword.** Use `PrintStash`. The title of every message contains it.
- **IP address.** Allow the public address your network uses to reach the internet.

The limits are the service's own: WeCom and DingTalk take 20 messages a minute
from one robot, Feishu takes 100. When a robot says it is over its limit,
PrintStash waits and sends the message later.

"The receiver refused the notification" means the service answered and did not
take the message. Check the address, the signing secret and the keyword. The
server log has the number the service gave.

## Private addresses

PrintStash refuses to send to a private network address. A Bark or ntfy server
of yours needs an address that resolves to a public IP.

## What has been checked

The messages follow the public documentation of
[Bark](https://github.com/Finb/bark-server/blob/master/docs/API_V2.md),
[WeCom](https://developer.work.weixin.qq.com/document/path/91770),
[Feishu](https://open.feishu.cn/document/client-docs/bot-v3/add-custom-bot) and
[DingTalk](https://open.dingtalk.com/document/orgapp/custom-robots-send-group-messages).
They were tested against emulated endpoints, not yet against the services. The
Telegram bot follows the [Bot API](https://core.telegram.org/bots/api) and was
tested with a real bot and emulated printers.
