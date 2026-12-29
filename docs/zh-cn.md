# PrintStash 中文指南

PrintStash 是一个自托管的 3D 打印工作区：管理模型和切片文件，查看打印机状态，
发送和排队打印任务。数据保存在你自己的设备上，默认不需要数据库服务器或云服务。

本指南介绍安装、添加 Bambu Lab 打印机、消息通知，以及如何通过镜像下载。
其他内容请看[英文文档](README.md)。

> 本文和界面中的中文术语还没有经过母语用户审校。发现不准确的地方，欢迎在
> GitHub Issues 中指出。[术语表](zh-cn-print-terms.md)

## 安装

需要一台 AMD64 或 ARM64 的主机，装好 Docker 和 Compose 插件，内存至少 1 GB，
建议 2 GB 或更多。请只在可信的局域网内安装：**第一个注册的账户会成为管理员**。

1. 新建一个目录，从 [Releases](https://github.com/xiao-villamor/PrintStash/releases)
   选择一个版本，把该版本的 `docker-compose.yml` 保存到目录中。
2. 在同一目录新建 `.env`，写入版本号，例如：

   ```dotenv
   PRINTSTASH_VERSION=<版本号，不带 v>
   ```

3. 启动：

   ```bash
   docker compose up -d
   ```

4. 打开 `http://<服务器 IP>:3000`，创建管理员账户。

界面语言可以在 **设置 → 外观** 中切换。数据库、文件、缩略图和备份都保存在
`printstash` 卷里，更新镜像不会删除它们。升级前请先看[升级说明](../UPGRADE.md)。

## 下载镜像很慢或失败

PrintStash 的镜像只发布在 `ghcr.io`。Docker 的 `registry-mirrors`
设置只对 Docker Hub 有效，对 `ghcr.io` 不起作用。

如果你有自己信任的 GHCR 镜像站，在 `.env` 中写上它的地址：

```dotenv
PRINTSTASH_IMAGE=<镜像站地址>/xiao-villamor/printstash
```

镜像站提供的内容有可能与官方发布的不同。为了让 Docker 自动核对，请从
[GitHub 上的软件包页面](https://github.com/xiao-villamor/PrintStash/pkgs/container/printstash)
（不要从镜像站）复制摘要，加在版本号后面：

```dotenv
PRINTSTASH_VERSION=<版本号>@sha256:<摘要>
```

然后运行 `docker compose pull && docker compose up -d`。内容不一致时，Docker
会拒绝下载。PrintStash 不运营也不推荐任何镜像站。

没有镜像站时，可以在能访问 GHCR 的电脑上下载，再复制到服务器。两台机器的处理器
类型要相同，否则请在 `docker pull` 后面加上 `--platform linux/amd64` 或
`--platform linux/arm64`：

```bash
docker pull ghcr.io/xiao-villamor/printstash:<版本号>
docker save -o printstash.tar ghcr.io/xiao-villamor/printstash:<版本号>
# 在服务器上
docker load -i printstash.tar
```

## 添加 Bambu Lab 打印机

PrintStash 通过局域网直接连接打印机，不需要 Bambu 账号，也不使用 Bambu Cloud。

先在打印机屏幕上查到三项信息。菜单名称可能因型号和固件而不同：

| 需要的信息 | 在哪里 |
| --- | --- |
| IP 地址 | 网络设置 |
| 访问码 | 网络设置 |
| 序列号 | 设备信息 |

然后在 PrintStash 中打开 **打印机 → 添加打印机**，选择型号，填入这三项。
建议在路由器中为打印机固定 IP 地址。

### 是否需要开发者模式

| 你想做的事 | 打印机上的设置 |
| --- | --- |
| 只查看状态 | 不需要更改 |
| 从 PrintStash 开始、暂停或取消打印 | 开启 **仅局域网模式** 和 **开发者模式** |

开启这两项后，打印机会断开 Bambu Cloud，Bambu Handy 也无法使用。如果你依赖手机
应用远程查看，请先考虑清楚。没有开启开发者模式时，PrintStash 只能查看，并会在界面
中说明；它不会绕过 Bambu 的授权。

双喷嘴等多喷嘴机型目前只能查看状态和传送文件，不能从 PrintStash 开始打印。各型号的
支持情况见[英文表格](provider-support.md#bambu-lab-models)。这些功能都还没有在真实的
Bambu 打印机上验证过，第一次使用时请守在打印机旁边。

机箱灯、打印速度、开始打印时的选项、AMS 2 Pro 料槽分配，以及存储卡文件的下载和删除
已经实现，但**尚未在打印机上测试**。每条命令只发送一次；打印机状态未知时，PrintStash
不会发送任何命令。详情见[英文说明](provider-support.md#light-speed-start-options-and-memory-card)。

### 连接失败时

- 确认服务器和打印机在同一局域网，或者两个网段可以互相访问。
- 访问码在打印机上更换后，PrintStash 中也要更新。
- 如果机箱摄像头没有画面，请先关闭 Bambu Studio 的实时画面。

## 消息通知

打开 **设置 → 通知**，开启通知，然后选择 **添加渠道**。保存后点一下
**发送测试通知**，确认能收到。

| 渠道 | 需要填写 | 打印照片 |
| --- | --- | --- |
| Bark | 设备密钥；自建服务器时再填服务器地址 | 不支持 |
| 企业微信群机器人 | 机器人 Webhook 地址 | 作为第二条消息发送 |
| 飞书群机器人 | 机器人 Webhook 地址；启用签名校验时再填密钥 | 不支持 |
| 钉钉群机器人 | 机器人 Webhook 地址；启用加签时再填密钥 | 不支持 |

- **设备密钥：** Bark 应用会显示一个测试地址，密钥是服务器地址后面的那一段。
- **安全设置：** 如果机器人使用关键词校验，请把关键词设为 `PrintStash`，每条消息
  的标题都包含它。如果使用签名，服务器时间必须准确。
- **Webhook 地址相当于密码。** 拿到它的人都可以向群里发消息。PrintStash 会加密
  保存，之后不再显示。
- **自建 Bark 服务器：** 地址必须解析到公网 IP，PrintStash 不会向内网地址发送。

消息内容目前是英文。个人微信没有官方接口，暂不支持。这四个渠道按照官方公开文档实现，
只在模拟接口上测试过，还没有用真实服务验证。

## 从 MakerWorld 中国站保存模型

浏览器扩展支持 `makerworld.com.cn`。先在浏览器中登录 MakerWorld 中国站，打开模型
页面，再点击扩展，把模型文件保存到 PrintStash。文件由你的浏览器下载，账号和
Cookie 不会发送给 PrintStash。

中国站与国际站的账号和模型相互独立，所以 PrintStash 把它们当作两个来源。这项功能还
没有在真实的中国站页面上验证过；如果扩展无法读取页面，可以手动下载文件再上传。
