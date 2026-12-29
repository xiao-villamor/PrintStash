# Simplified Chinese print terms

One word per printing concept in every `zh-CN` catalog. The aim is the word a
person already sees in Bambu Studio and on the printer's screen.

**Status: waiting for native review.** The terms were chosen without a native
speaker and without a printer in Chinese at hand. A reviewer who uses Bambu
Studio in Chinese should confirm each row.

| English | Term | Used before | Note |
| --- | --- | --- | --- |
| Plate of a sliced project | 盘 ("盘 1", "选择盘") | 打印板 | |
| Build plate, the physical sheet | 打印板 | | Only for the sheet on the bed |
| Spool | 料盘 | 料卷 | |
| External spool | 外挂料盘 | 外置料卷 | |
| Slot, tray, feed | 料槽 | 供料口, 供料位, 料位, 进料槽, 进料口, 槽位 | AMS slots show as A1 to D4 |
| Chamber | 机箱 | 腔温, 打印舱 | 腔体 is the common alternative |
| Tool, toolhead | 工具头 | 打印头, 耗材通道, 工具 | |
| LAN Only | 仅局域网模式 | 仅局域网 | Name of the printer's setting |
| Developer Mode | 开发者模式 | | Name of the printer's setting |
| Notification channel | 渠道 | 频道 | |

These were already right: 耗材, 喷嘴, 热床, 热端, 错层, 炒面, 访问码, 合集, 切片软件.

[A test](../frontend/tests/repo/chinese-print-terms.test.ts) keeps the replaced
words from coming back. Change it together with this table.
