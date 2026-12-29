# Reach the services people use in China

Discord and Telegram do not work for most people in China, and MakerWorld has a separate site there.

## Give MakerWorld China its own source

`makerworld.com.cn` has its own accounts and designs. The same number names different designs on the two sites, and PrintStash recognizes a design it already has by [source and number](../../backend/packages/printstash-core/src/printstash_core/imports/contracts.py). One shared source would take a new design for one already saved.

## Read the answer, not only its status

WeCom, Feishu and DingTalk answer HTTP 200 to a message they refuse and put a number in the body. Trusting the status would show a wrong secret as delivered. [The body is read](../../backend/packages/printstash-core/src/printstash_core/notifications/answers.py) for these targets and for Bark. Only the number is kept, because the text can repeat the message or an address. An answer without the expected number counts as refused.

When the number means too many messages, the delivery waits as it does after HTTP 429 and spends no attempt. DingTalk blocks a robot for ten minutes, so it waits that long.

## Send WeCom its photo afterwards

WeCom has no message with text and an uploaded image. The photo goes as a second message after the text was accepted. If it fails, the delivery stays sent: trying again would repeat the text.

Bark, Feishu and DingTalk show an image only from a public address or through a registered app. Publishing a photo of someone's home for that is not acceptable, so these channels send text and do not wait for the photo. The form says so instead of offering a switch that does nothing.

## Use plain text

WeCom shows Markdown only inside its own app, not to members who read the group in WeChat. Plain text also needs no escaping of file names. WeCom still turns `<@name>` into a mention, so the sequence is broken up.

The title starts with PrintStash because a robot can be set to accept only messages with a keyword, and one fixed word is easy to configure.

## Name no image mirror

The [deployment guide](../deployment.md#download-through-a-mirror) explains how to use a mirror of GHCR and names none. A mirror can serve a different image, and we cannot vouch for one. The guide shows how to pin the digest so Docker refuses anything else.
