# muse2tgbot · Muse 托管 TG 发布机器人

> 📢 **欢迎加入少年歌行 Telegram 频道：[@sngxpost](https://t.me/sngxpost)**
>
> 频道持续更新 iOS 开源项目、IPA 分享、工具资讯与教程，点链接或扫码即可加入，欢迎来玩！
>
> <img src="tg-channel-qr.png" alt="少年歌行 Telegram 频道二维码 @sngxpost" width="220">

用自然语言对话驱动 Telegram 频道/群组发帖与群管的完整方案：你在 Muse 里丢一个链接或文件，Muse 负责查证、做主题横幅图、写引用块正文，先把样本发到你与机器人的私聊，你在 Telegram 里点「✅ 确认发布」即可发布到频道和群组，不用来回切换 App。

```
你 ──对话──▶ Muse（编辑/查证/做图）──HTTPS+密钥──▶ 你的服务器（机器人）──Bot API──▶ Telegram 频道/群组
                                                      ▲
你 ◀──样本私聊（✅确认/❌取消按钮）───────────────────┘
```

## 功能

### 五类发帖（对话触发，Muse 全包编辑）

| 类别 | 你提供 | Muse 完成 |
|---|---|---|
| 1 GitHub 项目 | 仓库链接 | 查最新 Release 与 IPA 资产 → 主题横幅 → 引用块正文 → 横幅帖 + IPA 文件帖 |
| 2 非 GitHub 应用 | IPA 文件 / 下载链接 / 发布页 | 解析 IPA 内部信息（应用名/图标/版本/最低系统）识别后同上发布；识别不了先问你，不编造 |
| 3 资讯/教程/公告 | 主题 / 素材 / 链接 | 查证后横幅 + 引用块图文帖，可定时 |
| 4 转发再加工 | 其他频道消息链接 | 抓原文改写、去引流、换版式、注明来源 |
| 5 其他 | 任意需求 | 先讨论方案再执行 |

### 预览确认（所有类别统一）

样本先发到机器人私聊，最后一条带「✅ 确认发布到频道和群 / ❌ 取消」按钮。点确认自动发布并删除样本、回正式帖链接；点取消删除样本。

### 大文件通道（文件仓）

机器人上传上限 50MB。更大的文件先发到一个「文件仓」群（config 填 `warehouse_chat_id`），机器人自动记录每条消息（保留最近 200 条，含转发来源），发布时按消息编号用 copyMessage 复制到频道（上限 2GB），无需消息链接，普通群组即可；多文件可合并为一个媒体组气泡（2–10 个，说明与按钮落在最后一项）。文件仓接口可查最新/历史、标记已发布、下载 ≤20MB 文件回本地解析。

### 频道搜索

群里或私聊发 `/search 关键词`（或 `@机器人 关键词`）搜频道已发布帖子：新帖自动入索引（只索引标题与功能简介，同软件多版本只显示最新），支持别名（如推特→X），最多 5 条；群里命令与关键词立即删除，无关键词时的引导提示在收到关键词后立即删除（60 秒未回复自动删），结果 120 秒自动销毁（销毁队列持久化，机器人重启不失效），结果不引用已删消息，不刷屏。公开频道名取 config 的 `search_channel`，不填则用 `targets` 中第一个 `@` 目标。

### 发帖可靠性

- 正文 `text` / `caption` 两字段等价兼容；主贴正文为空直接拒绝发送，杜绝无字主贴。
- 文件帖可带 logo 缩略图，接口返回 `thumbnail_ok` 供调用方验证缩略图是否真正生效。
- 频道帖自动同步到关联讨论群的消息（Telegram 官方同步账号）不走群管审核，避免媒体组误触发防刷屏；管理员处置通知 5 分钟后自动删除，保持群内纯净。

### 群管

新人欢迎、入群验证（禁言 + 按钮，超时踢出）、广告拦截（内置分类词库 100+：兼职刷单/博彩/加密货币资金盘/引流加微/色情/诈骗黑产/推广营销，文本归一化防分隔符变体，正则拦短链与日赚话术，累计 3 次禁言 1 小时；config 可加自定义词与豁免词）、新人链接拦截、防刷屏（10 秒 8 条或连续重复 4 条自动禁言）、防炸群入群监测告警、警告累计系统、内容锁（贴纸/动图/语音/视频消息）、夜间模式、转发频道拦截、入退群系统消息清理、举报通知群主、FAQ 自动回复、私聊 /newpost 发帖流程、定时发布、每日统计。

群主命令（群里回复目标消息）：`/pin` `/del` `/mute 30m` `/unmute` `/kick` `/ban` `/tban 2h` `/unban` `/warn` `/unwarn`；设置类：`/addad 词` `/delad 词` `/adlist` `/addfaq 词=答` `/delfaq 词` `/setwelcome 文` `/setrules 文` `/lock sticker` `/unlock sticker` `/night on|off` `/purge 20`。成员命令：`/rules` 看群规、回复消息 `/report` 举报、`/chatid` 查群 ID。

### 版式

1280×720 主题横幅 + 加粗主标题 + 引用块简介 + 小节标题 + 可展开引用块 + 底部 URL 按钮。图片与文件受 Telegram 协议限制不能混排同一气泡，采用横幅帖 + 文件帖双条相邻。

## 部署

### 准备

1. **Telegram 机器人**：找 @BotFather 发 `/newbot` 创建，拿到 Token；把机器人加为频道和群组管理员；另建一个仓库群放超大文件，机器人同样设管理员。
2. **服务器**：任意能访问 Telegram 的海外 VPS，1 核 512MB 即可，Ubuntu 22.04/24.04 或 Debian 12。服务商自选；注意部分厂商防火墙会挡 Let's Encrypt 的 HTTP 验证，届时用 DNS 验证签证书。
3. **域名**：任意域名或免费子域名均可，把子域名（如 `bot.example.com`）的 A 记录指向服务器 IP。域名商自选。

### 安装

```bash
git clone https://github.com/<你的账号>/muse2tgbot.git
cd muse2tgbot
bash install.sh bot.example.com
```

脚本会：装 Python/Nginx/Certbot → 部署机器人到 `/opt/tgbot` → 交互输入 Token 并生成发帖接口密钥 `POST_API_KEY` → 注册 systemd 服务自启 → 配置 Nginx 反代与 HTTPS 证书。

然后编辑 `/opt/tgbot/config.json`：填 `owner_ids`（私聊机器人发 `/myid` 查看）和 `targets`（频道 `@用户名`、群组数字 ID，群里发 `/chatid` 查看），重启服务：

```bash
systemctl restart tgbot && systemctl is-active tgbot
curl https://bot.example.com/health   # 返回 {"ok": true} 即成功
```

### 接入 Muse

在 Muse 里把发帖接口存为自定义连接器：主机填你的域名，鉴权为 Bearer 头，值填安装时生成的 `POST_API_KEY`（通过 Muse 安全存储录入，不要把密钥或 Token 发到聊天里）。之后在对话里丢素材即可，Muse 调用接口完成样本预览与发布。

## 发帖接口

所有请求带 `Authorization: Bearer <POST_API_KEY>`，JSON  body。

| 接口 | 说明 |
|---|---|
| `GET /health` | 健康检查（免鉴权） |
| `POST /post` | 发帖：`chat_id`、`text`（HTML）、`photo`、`document`、`buttons`（inline keyboard 行）、`schedule_at`（定时） |
| `POST /post` + `document_upload_url` + `filename` | 服务器下载文件后上传挂载（≤50MB；Telegram 抓不了 GitHub 等重定向链接时用这个） |
| `POST /post` + `photo_b64` / `document_b64` | base64 直传图片/文件（≤50MB；`document_b64` 可带 `thumbnail_b64` 缩略图，返回 `thumbnail_ok`） |
| `POST /post` + `copy_latest_warehouse: true` / `copy_warehouse_message_id` | 复制文件仓最新/指定编号文件到目标（大文件通道） |
| `POST /post` + `media_group_warehouse_ids` / `media_group_files` | 多文件合并一个媒体组气泡（说明与按钮在最后一项） |
| `POST /post` + `copy_from` | 复制指定源消息 |
| `POST /warehouse` | 查文件仓最新/历史/日志、`download` 拉回 ≤20MB 文件、`mark_published` 标记已发布 |
| `POST /index` | 频道搜索索引维护（补录条目、`prune` 清理已删帖） |
| `POST /exec` | 服务器命令执行（Bearer 鉴权，等效 SSH；请妥善保管密钥） |
| `POST /post` + `preview_messages` | 样本预览：消息数组先发 owner 私聊，末条带确认/取消按钮，确认后发到 `targets` 并删样本 |
| `POST /edit` | 编辑已发消息的文字/说明与按钮 |
| `POST /delete` / `POST /pin` | 删除 / 置顶消息 |

正文支持 Telegram HTML：`<b>`、`<blockquote>`、`<blockquote expandable>`（可展开引用块）等。带图/文件时正文为 caption，上限 1024 字；纯文字上限 4096 字。

## 配置

`config.json` 字段：`owner_ids`、`targets`、`search_channel`（频道搜索的公开频道，不填取 targets 第一个 @ 目标）、`bot_username`（不填启动时自动获取）、`warehouse_chat_id`（文件仓群 ID）、`welcome_text`、`verify_enabled`、`verify_timeout_min`、`ad_keywords`、`block_links_from_new`、`faq`、`timezone_offset_hours`。横幅图 `banner.py` 的频道签名通过 `make_banner(..., signature='我的频道 @mychannel')` 传入，不传不画。安装脚本的 Nginx 模板已含 `client_max_body_size 64m`，base64 直传大文件不会被 413 拦截。改完重启服务生效。更新机器人代码时重跑 `install.sh` 不会覆盖已有配置与密钥。

## 安全

- Token 与接口密钥只存服务器 `/opt/tgbot/env`（权限 600），不进代码仓库、不进聊天。
- 接口仅接受 Bearer 密钥；建议域名只做此用途。
- 证书 90 天到期，certbot 自动续期；若 HTTP 验证被挡，改 DNS TXT 验证手动续期。

## 许可

MIT
