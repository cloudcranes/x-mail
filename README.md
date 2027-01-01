# X-Mail · 聚合邮箱 Web 应用

把多个邮箱账号（QQ、网易、Gmail、Outlook、iCloud、企业邮等）汇总到一个自托管的网页里：三栏式阅读、统一收件箱、验证码/账单/通知自动分类、全文检索、标签与智能视图、退订与稍后提醒、多账户发信。后端只依赖 Python 标准库 + `cryptography`，前端零构建（原生 JS/CSS），数据全部保存在本机 SQLite 与磁盘；仅在你主动点击翻译时，邮件主题与正文才会发送到所选翻译平台。

## 功能

- **多账户聚合**：主流服务商预设（QQ、163、126、Yeah、139、Gmail、Outlook / Microsoft 365、iCloud、Yahoo、腾讯企业邮、阿里邮箱、新浪、自定义 IMAP），一个页面查看全部未读。
- **增量同步**：后台线程按 UID 增量拉取收件箱、已发送、归档、垃圾邮件、废纸篓与自定义文件夹，处理 UIDVALIDITY 变化、同步服务器端已读/星标与删除，网易系邮箱自动发送 IMAP `ID` 命令。
- **三栏阅读**：侧栏（视图 / 文件夹 / 标签 / 智能视图 / 分类 / 账户）— 列表 — 阅读窗格；支持搜索、分类筛选、分页加载、星标/已读/删除、移动端自适应；移动端支持左滑归档、右滑星标，系统返回键先关闭阅读窗格；按主题与会话键自动聚合会话（可切回单封），阅读器支持上一封 / 下一封，并可管理标签、稍后提醒、退订、屏蔽发件人与静音会话。星标视图汇总收件箱、归档、已发送与自定义文件夹中的星标邮件（不含垃圾邮件、废纸篓、稍后提醒与推广）。
- **搜索与检索**：搜索框支持 `from:` `to:` `subject:` `body:` `has:attachment` `is:unread|read|starred|flagged|unstarred` 与双引号短语；高级筛选面板可组合发件人、收件人、主题、正文、全文、日期、大小、附件、已读状态、星标、账户、文件夹、文件夹角色、分类与标签等条件（全部/任一，最多 12 个），按日期或相关度排序，并保存为智能视图。SQLite FTS5 可用时优先使用 trigram 全文索引，短词或索引不可用时自动回退参数化 `LIKE`。
- **整理与批量操作**：列表支持按当前筛选范围一键「全部已读」、全选已加载、选择全部匹配项，并批量标为已读 / 未读、星标、添加或移除标签、稍后提醒、归档、移到垃圾邮件 / 移动到自定义文件夹 / 删除（废纸篓内为永久删除）。
- **标签与智能视图**：本地标签支持自定义颜色，可在阅读器、批量栏与规则中添加或移除，侧栏显示各标签计数；智能视图保存结构化筛选条件与排序，作为侧栏入口实时重新查询；标签被删除后相关视图标记为条件失效，不会破坏列表。
- **过滤规则 v2 与屏蔽**：在设置中创建规则，可设置「全部满足 / 任一满足」条件组（发件人、收件人、主题、正文、附件、分类）与多个动作（设置分类、星标、已读状态、添加标签、不提醒、移动到），支持调整优先级与命中后停止；可预览命中数量并分批应用到现有收件箱邮件。发件人屏蔽名单按完整地址或精确域名生效，先于规则判断，新邮件直接进入垃圾邮件且不提醒（仅本地策略，不修改邮箱服务商的阻止名单）；可静音单个会话，抑制站内与桌面新邮件提醒而不改变已读状态。
- **收件箱治理**：带退订头的邮件在阅读器显示退订入口 — `mailto` 打开预填草稿由用户发送，普通链接在新窗口打开，RFC 8058 一键退订需确认并显示目标主机与固定请求，由服务端按已保存的邮件头提交（不接收客户端 URL）。稍后提醒可设今天晚些时候、明天、周末、下周或自定义时间，提醒中的邮件从收件箱与未读计数隐藏并进入「稍后提醒」视图，到期由后台任务运行器恢复显示，不偷偷改已读状态；支持单封、批量设置与取消。
- **即时提醒**：页面通过 SSE 实时接收同步完成与数据变更事件并自动刷新列表、计数与规则；前端操作保持乐观更新，SSE 不可用时仍由定时轮询兜底。
- **外观与提醒**：多套主题（米白 / 羊皮纸 / 晨雾 / 深林 / 纯黑）与跟随系统（首屏无闪烁），页面打开时的新邮件桌面通知（需在设置中授权），未读数量 favicon 角标与标签页标题计数。
- **安全渲染**：HTML 邮件经白名单清洗后在沙箱 iframe 中展示；远程图片默认加载并支持 `cid:` 内嵌图片；附件支持图片 / PDF / 文本在线预览、多附件打包 ZIP 下载、导出 `.eml` 与按当前主题打印；正文按需加载，纯文本或无自带配色的正文随当前主题渲染，自带配色/背景的 HTML 邮件在深色主题下保持原设计。
- **邮件翻译**：支持百度翻译 API 与自选 OpenAI / Anthropic 兼容翻译平台，在「设置 → 邮件翻译」切换平台并配置凭据与目标语言（简体中文、繁体中文、英语、日语、韩语、法语、德语、西班牙语、俄语）。自选平台可选择接口协议（OpenAI 兼容 / Anthropic 兼容）、填写 HTTPS 接口地址（内网 HTTP 需显式放行）、模型与 API Key（也可用环境变量配置）。阅读器按需点击「翻译」后展示译文主题与译文正文（HTML 邮件保留原排版、图片与链接，仅替换文本节点），可一键在原文 / 译文间切换；译文与本地字符用量按平台分别缓存、分别统计，缓存随「邮件 + 平台 + 目标语言 + 源内容哈希」失效，正文超过 20,000 字时只翻译前部并明确提示。设置页展示当前平台的本月用量进度条（按北京时间统计成功请求的源字符数与请求次数，缓存命中不计；百度默认按标准版 5 万字符/月估算，自选平台默认未设额度，可用环境变量指定，仅供参考而不代表平台官方余额）。
- **远程图片隐私**：在「设置 → 外观与偏好」选择始终加载、询问或全部阻止，并按发件地址维护白名单；隐私模式下阅读器显示被阻止的远程资源数量，可选择本次显示或始终允许该发件地址；服务端在详情与打印输出中一并改写图片、响应式图片、视频封面、样式背景与外链 SVG 引用。
- **临时邮箱**：侧栏「临时邮箱」视图接入 Cloudflare 上的 temp-mail 服务（默认 `api.mail.mintmac.com`），在 X-Mail 内直接新建 / 备注 / 删除一次性或长期邮箱、查看收件与验证码、下载附件；访问密码与令牌只保存在服务端（AES-256-GCM 加密存数据库，或用环境变量提供），浏览器不直连上游；邮件列表每 10 秒静默轮询，打开邮件自动标为已读，正文沿用 X-Mail 的 HTML 清洗、远程图片策略与主题渲染（「显示本次图片」只对本次生效）；默认上游请求沿用出站网络护栏。关闭 `temp_mail` 功能开关后入口与 API 一并隐藏。
- **智能分类**：启发式识别验证码（并提取验证码）、账单、通知、推广、社交、重要，共六类；推广识别需出现明确营销文案或来自群发营销发件人，退订链接与 List-Unsubscribe 等群发头本身不视为推广；标记为「推广」的邮件不显示在收件箱 / 未读 / 星标 / 有附件等主视图（侧栏计数、账户计数、会话与新邮件提醒同样排除），仍可在「推广」分类中查看与整理。
- **多账户发信**：富文本/纯文本撰写、回复/全部回复/转发（带引用，可勾选附带原邮件附件）、抄送密送、附件上传（并发 2）、SMTP 发送并保存本地已发送副本（下次同步按 Message-ID 去重合并）；发送前 5 秒可撤销，草稿自动保存在本机浏览器，支持签名与收件人自动补全。
- **性能与迁移**：静态资源 ETag / 304 / gzip 与 `HEAD`；列表静默刷新保留已加载页数并做行级更新，单封操作乐观更新；数据库为常用筛选与线程键建立索引。结构版本记录在 `schema_migrations`，升级前通过 SQLite backup API 在数据目录 `backups/` 生成快照（保留最近 3 份），迁移以新增表 / 列 / 索引为主，必要时重建派生表并回填旧数据；用量表按翻译平台重建时先备份旧表，完成后删除旧表；FTS 索引、后台任务等派生数据可重建。
- **鉴权与 OAuth**：Google / Microsoft OAuth2 授权登录（授权码 + 刷新令牌轮换 + XOAUTH2）；可选的访问密码登录；登录限速、CSRF 来源校验。
- **演示模式**：`--demo` 使用独立数据目录并预置演示账户与邮件，不连接邮箱服务器，方便先看效果。

## 快速开始

要求 Python 3.10+。

```bash
pip install -r requirements.txt

# 1) 先看演示（独立 data-demo 目录，演示账户不发信、不联网）
python app.py --demo
# 打开 http://127.0.0.1:8790

# 2) 正式使用（数据保存在 ./data）
python app.py
```

正式使用时打开页面 → 侧栏「添加邮箱账户」按向导选择服务商并填写授权码，或在「设置 → 邮箱账户」中管理。所有配置也可通过 `.env` 或环境变量提供，见 `.env.example`。

### 命令行参数

| 参数 | 说明 |
| --- | --- |
| `--demo` | 演示模式：默认使用 `./data-demo`，写入演示数据，跳过真实同步与发信 |
| `--host` | 监听地址，默认 `127.0.0.1`；非回环地址必须设置 `XMAIL_PASSWORD` |
| `--port` | 监听端口，默认 `8790` |
| `--data-dir` | 数据目录，默认 `./data`（演示模式 `./data-demo`） |
| `--no-sync` | 不启动后台定时同步 |

## 环境变量

| 变量 | 默认 | 说明 |
| --- | --- | --- |
| `XMAIL_PASSWORD` | 空 | 访问密码。设置后需登录；不设置时无需登录但只允许监听回环地址 |
| `XMAIL_HOST` / `XMAIL_PORT` | `127.0.0.1` / `8790` | 监听地址与端口 |
| `XMAIL_DATA_DIR` | `./data` | 数据目录（SQLite、原始邮件、附件上传、主密钥） |
| `XMAIL_MASTER_KEY` | 空 | 32 字节密钥的 urlsafe base64；留空则自动生成 `data/master.key` |
| `XMAIL_PUBLIC_URL` | 空 | 对外基地址，用于生成 OAuth 回调地址（反向代理后必填） |
| `XMAIL_SYNC_INTERVAL` | `300` | 后台同步间隔（秒，最小 30） |
| `XMAIL_IDLE` | `1` | 用 IMAP IDLE 实时监听新邮件，到达后立即同步；服务器不支持时自动退回定时同步 |
| `XMAIL_INITIAL_SYNC` | `80` | 首次同步每个文件夹拉取的最新邮件数（10–500）；收件箱更早的邮件会在对账时按批自动补齐 |
| `XMAIL_SYNC_ON_START` | `1` | 启动后是否立即同步一次 |
| `XMAIL_SYNC_RECONCILE_INTERVAL` | `900` | 全文件夹完整对账间隔（秒，最小 60）；其余同步只查新增邮件 |
| `XMAIL_SYNC_WORKERS` | `3` | 后台定时同步的并发账户数（1–8） |
| `XMAIL_GOOGLE_CLIENT_ID` / `XMAIL_GOOGLE_CLIENT_SECRET` | 空 | Google OAuth 应用凭据（也可在页面设置中填写） |
| `XMAIL_MICROSOFT_CLIENT_ID` / `XMAIL_MICROSOFT_CLIENT_SECRET` | 空 | Microsoft OAuth 应用凭据（也可在页面设置中填写） |
| `XMAIL_BAIDU_APP_ID` / `XMAIL_BAIDU_KEY` | 空 | 百度翻译 API 凭据（也可在「设置 → 邮件翻译」中填写）；密钥加密保存，环境变量优先且设置页不再允许修改凭据 |
| `XMAIL_BAIDU_MONTHLY_QUOTA` | `50000` | 百度翻译本地本月用量进度条使用的每月字符额度估算（默认标准版 5 万字符/月，个人认证高级版为 100 万）；仅用于页面进度展示，不改变实际 API 限额 |
| `XMAIL_TRANSLATE_PROVIDER` | 空 | 初始默认翻译平台：`baidu` 或 `custom`；仅未在设置页选择过平台时生效。设置页可随时热切换平台并持久化到数据库，数据库中的选择优先于该环境变量 |
| `XMAIL_TRANSLATE_PROTOCOL` | 空 | 自选平台接口协议：`openai` 或 `anthropic`；留空则使用设置页中选择的协议。设置后锁定协议切换 |
| `XMAIL_TRANSLATE_API_URL` / `XMAIL_TRANSLATE_MODEL` / `XMAIL_TRANSLATE_API_KEY` | 空 | 自选翻译平台的接口地址、模型与 API Key；环境变量优先于设置页，任一变量设置后页面不再允许修改该平台凭据与地址（未设置 `XMAIL_TRANSLATE_PROTOCOL` 时仍可在设置页切换协议） |
| `XMAIL_TRANSLATE_MONTHLY_QUOTA` | `0` | 自选翻译平台本地本月用量进度条的每月字符额度；`0` 表示未设置额度（页面不显示进度条） |
| `XMAIL_TEMPMAIL_API_BASE` | 空 | 临时邮箱上游接口地址；留空使用默认 `https://api.mail.mintmac.com`（仅自建同款服务时填写，必须 HTTPS 443 端口、不带路径）。设置后设置页不可修改 |
| `XMAIL_TEMPMAIL_PASSWORD` | 空 | 临时邮箱服务的访问密码（也可在「设置 → 临时邮箱」中填写并加密保存）；设置后设置页不可修改或清除 |
| `XMAIL_LOG_LEVEL` | `INFO` | 日志级别 |
| `XMAIL_NET_ALLOW_HOSTS` | 空 | 出站网络护栏显式放行内网的精确域名列表（逗号分隔，以 `.` 开头表示后缀），仅由运维配置 |
| `XMAIL_NET_ALLOW_CIDRS` | 空 | 出站网络护栏显式放行内网的 CIDR 网段列表（逗号分隔），仅由运维配置 |
| `XMAIL_FEATURES_DISABLED` | 空 | 强制关闭的功能开关（逗号分隔）：`labels`、`views`、`rules_v2`、`sender_blocks`、`unsubscribe`、`snooze`、`privacy_images`、`translation`、`temp_mail`。关闭后对应 API 返回 403 `feature_disabled`、前端入口隐藏；环境变量禁用的项优先于数据库中的功能开关 |

## Docker 部署

仓库推送 `main` 后，GitHub Actions（`.github/workflows/ci.yml`）先运行离线测试，再构建镜像并推送到 `ghcr.io/cloudcranes/x-mail`（标签 `latest`、`sha-<短哈希>`，推送 `v*` 标签时附带版本号）。

在 NAS / 服务器上：

```bash
git clone https://github.com/cloudcranes/x-mail.git && cd x-mail
cat > .env <<'EOF'
XMAIL_PASSWORD=请换成一个强密码
# XMAIL_PUBLIC_URL=http://192.168.1.170:8790
EOF
# 若挂载已有数据目录（容器以 uid 10001 运行）
# sudo chown -R 10001:10001 data
docker compose pull
docker compose up -d
```

- 访问 `http://<主机>:8790`，使用 `.env` 中的 `XMAIL_PASSWORD` 登录；`XMAIL_HOST_PORT` 可改宿主机端口（容器内固定 8790）。
- 数据持久化在 `./data`（SQLite、原始邮件、上传附件、`master.key`），备份该目录即可。
- 镜像内置健康检查（`/api/health`），`docker compose ps` 可查看状态；`docker compose logs -f` 查看日志。
- 更新：`git pull && docker compose pull && docker compose up -d`。

## 各邮箱的登录方式

| 服务商 | 认证方式 | 说明 |
| --- | --- | --- |
| QQ 邮箱 / Foxmail | 授权码 | 网页端「设置 → 账户」开启 IMAP/SMTP 后生成 16 位授权码，不是 QQ 密码 |
| 网易 163 / 126 / Yeah | 授权码 | 设置中开启 IMAP/SMTP，使用「客户端授权密码」 |
| 139 邮箱 | 授权码 | 网页版「设置 → 账户与安全 → 邮箱协议设置」开启 IMAP/SMTP 并生成客户端授权码（90 天有效），不是登录密码 |
| Gmail | OAuth2 或应用专用密码 | 推荐 OAuth 登录；也可开启两步验证后生成应用专用密码 |
| Outlook / Microsoft 365 | OAuth2 | 微软已停用基本认证，必须配置 Azure 应用后授权登录 |
| iCloud | App 专用密码 | 在 Apple ID 账户安全设置中生成 |
| Yahoo | 应用密码 | 在账号安全设置中生成 |
| 腾讯企业邮 / 阿里邮箱 / 新浪 | 密码或专用密码 | 需在邮箱设置中开启 IMAP/SMTP |
| 其他 | 自定义 IMAP/SMTP | 需服务商支持标准 IMAP 与 SMTP |

### 配置 Google OAuth

1. 在 [Google Cloud Console](https://console.cloud.google.com/) 创建项目，启用 **Gmail API**。
2. 配置 OAuth 同意屏幕（外部 / 测试用户中加入自己的邮箱）。
3. 创建「OAuth 客户端 ID」→ 应用类型 **Web 应用**，在「已获授权的重定向 URI」中加入页面显示的 `http(s)://<你的地址>/api/oauth/callback`。
4. 把 Client ID 与 Client Secret 填入页面「设置 → 授权登录 → Google」（或写入环境变量），然后在「添加邮箱账户 → Gmail → 使用 Google 授权登录」完成授权。

### 配置 Microsoft OAuth

1. 在 [Azure Portal](https://portal.azure.com/) → Microsoft Entra ID → 应用注册，新建应用。
2. 支持的账户类型选择 **任何组织目录中的账户和个人 Microsoft 账户**，添加 **Web** 平台重定向 URI：`http(s)://<你的地址>/api/oauth/callback`。
3. 在 API 权限中添加委托权限：`offline_access`、`openid`、`email`、`profile`，Microsoft Graph 的 `Mail.Send`、`Mail.ReadWrite`，以及 Office 365 Exchange Online 的 `IMAP.AccessAsUser.All`、`SMTP.Send`，并授予管理员同意。
4. 在「证书和密码」创建客户端密码，把应用程序(客户端) ID 与密码值填入页面「设置 → 授权登录 → Microsoft」（或环境变量）。
5. 在「添加邮箱账户 → Outlook → 使用 Microsoft 授权登录」完成授权。收信走 IMAP XOAUTH2；Outlook OAuth 账户发信走 Microsoft Graph `sendMail`，不依赖本机 SMTP 端口。

> OAuth 回调地址由当前请求的 `Host`（或 `XMAIL_PUBLIC_URL`）生成，可在「设置 → 授权登录」顶部看到并复制。

### 配置百度翻译

1. 登录 [百度翻译开放平台](https://fanyi-api.baidu.com/)，选择「通用文本翻译」，获取 APPID 与密钥（个人版有免费额度与限速）。
2. 在页面「设置 → 邮件翻译」填写 APPID、密钥并选择目标语言；或在环境中设置 `XMAIL_BAIDU_APP_ID` / `XMAIL_BAIDU_KEY`。密钥以 AES-256-GCM 加密保存，保存后不回显。
3. 打开任意邮件，在阅读器工具栏点击「翻译」；翻译完成后可随时在「原文 / 译文」间切换，HTML 邮件的译文保留原排版、图片与链接。译文按目标语言缓存，重复打开不重复消耗接口额度。
4. 若返回「当前服务器 IP 不在百度翻译允许范围内」，请到百度翻译开放平台检查应用的 IP 白名单设置；若提示额度不足或频率受限，请降低操作频率或查看平台账户额度。
5. 「设置 → 邮件翻译」中的本地字符用量按北京时间（UTC+8）统计本机实际成功发往百度翻译的源字符数与请求次数：缓存命中、失败请求和 HTML 标签不计入，批量请求包含换行符；该数字仅供本地参考，不代表百度官方余额或控制台账单。本月进度条默认按百度标准版免费额度 50,000 字符/月估算，若账户为个人/企业认证或其他额度，可用 `XMAIL_BAIDU_MONTHLY_QUOTA` 调整显示基准。

### 配置自选翻译平台（OpenAI / Anthropic 兼容）

1. 在「设置 → 邮件翻译」将翻译平台切换为「自选平台」，选择接口协议（OpenAI 兼容 / Anthropic 兼容），填写接口地址、模型与 API Key（API Key 可留空，但多数平台需要），选择目标语言并保存。
2. 接口地址支持 `https://`（默认 443 端口）与 `http://`；不能包含用户名 / 密码、查询串或片段；若未写路径，会自动补全为 `/v1/chat/completions`（OpenAI）或 `/v1/messages`（Anthropic）；若粘贴了另一协议的完整路径，会替换为当前协议的标准路径。例如 `https://api.deepseek.com/v1`、`https://api.openai.com/v1`、`https://api.anthropic.com`，或自建兼容网关（如 `http://192.168.1.10:3425`，HTTP 需显式放行且可使用自定义端口）。
3. OpenAI 兼容：服务端以 `POST <接口地址>` 发送 JSON（`model`、`messages`、`stream: false`），有 API Key 时附带 `Authorization: Bearer <密钥>`；兼容返回 `choices[0].message.content`（字符串或内容数组）的 Chat Completions 响应。Anthropic 兼容：以 `POST <接口地址>` 发送 JSON（`model`、`max_tokens`、`system`、`messages`），有 API Key 时附带 `x-api-key` 与 `anthropic-version: 2023-06-01`；兼容返回 `content` 文本块数组的 Messages 响应（忽略 `thinking` 等非文本块），`stop_reason: refusal` 视为拒绝翻译。API Key 以 AES-256-GCM 加密保存，保存后不回显。
4. 也可用环境变量配置：`XMAIL_TRANSLATE_PROVIDER=custom`、`XMAIL_TRANSLATE_PROTOCOL`、`XMAIL_TRANSLATE_API_URL`、`XMAIL_TRANSLATE_MODEL`、`XMAIL_TRANSLATE_API_KEY`；任一自选平台凭据环境变量设置后，该平台凭据区由环境变量接管，设置页不再允许修改对应凭据。`XMAIL_TRANSLATE_PROVIDER` 仅作初始默认平台，不锁定切换：在设置页切换平台下拉即热生效并写入数据库，之后以数据库选择为准（删除数据库记录或重置偏好可恢复 env 默认）。设置 `XMAIL_TRANSLATE_PROTOCOL` 后协议切换被锁定。
5. 自选平台的本地用量独立统计，默认未设额度、不显示月度进度条；设置 `XMAIL_TRANSLATE_MONTHLY_QUOTA` 后按该字符数额度展示进度条。切换平台或协议不会复用另一平台 / 协议的译文缓存。若接口位于内网或使用 HTTP，需要运维通过 `XMAIL_NET_ALLOW_HOSTS` 或 `XMAIL_NET_ALLOW_CIDRS` 显式放行；HTTPS 仍仅允许 443 端口，HTTP 仅允许访问显式放行列表内的主机/CIDR，API Key 会以明文经该链路发送，请仅在可信网络使用。
6. 出错时页面会显示对应原因：401/403 为密钥无效，429 为频率或额度受限，404/400 多与接口地址、模型名或额度有关；请核对平台控制台与接口兼容性。

### 配置临时邮箱

1. 临时邮箱来自 Cloudflare 上的 temp-mail 服务（默认接口 `https://api.mail.mintmac.com`，对应站点 `mail.mintmac.com`）。在「设置 → 临时邮箱」填写该服务的访问密码并保存；也可用环境变量 `XMAIL_TEMPMAIL_PASSWORD` 提供（设置后设置页不再允许修改或清除）。
2. 保存后侧栏出现「临时邮箱」视图：左侧管理邮箱（新建、备注、删除、置顶、搜索，显示地址二维码，到期邮箱带剩余时间徽标），中间列出邮件（顶部显示共 N 封 · 未读 · 含验证码统计；支持按主题/发件人/验证码搜索与「未读」「含验证码」筛选，可切换紧凑列表；验证码点一下即复制），右侧阅读正文（附件下载失败会在页面提示原因）。删除当前邮箱后会自动选中下一个；首屏请求 `/api/temp-mail/bootstrap`（一次聚合域名、邮箱列表与当前邮箱邮件页）；手动刷新、每 10 秒静默轮询、切换邮箱与翻页（`before` 游标）走 `/api/temp-mail/sync`（邮箱列表 + 当前邮箱邮件页，并发重复请求会合并、连续失败会退避，页面回到前台立即刷新；迟到的响应不会覆盖更新的状态，已加载超过 200 封时保留已加载的旧页）；打开邮件会自动调用已读接口。顶部同步按钮在临时邮箱视图下显示为「刷新临时邮箱」，只刷新临时邮箱数据。
3. 接口地址默认 `https://api.mail.mintmac.com`，只有自建同款服务时才需要修改：必须 HTTPS 443 端口、不带路径与查询；也可用 `XMAIL_TEMPMAIL_API_BASE` 指定并锁定。
4. 临时邮箱正文同样走 X-Mail 的 HTML 清洗、远程图片策略与主题渲染；被阻止时可点「显示本次图片」仅对本次生效，或到「设置 → 外观与偏好」调整策略与白名单。
5. 访问密码与上游会话令牌都只保存在服务端（密码 AES-256-GCM 加密存数据库，令牌只在内存缓存并自动重登）；浏览器只与 X-Mail 通信，不直连上游。上游请求统一走出站网络护栏（HTTPS 443），并限制响应大小（附件 20 MB、邮件正文 4 MB）。

## 安全说明

- **凭据加密**：邮箱授权码/密码、OAuth 刷新令牌、OAuth 客户端密钥、百度翻译密钥与自选翻译平台 API Key 均以 AES-256-GCM 加密后存入 SQLite；主密钥位于 `data/master.key`（或 `XMAIL_MASTER_KEY`），请妥善备份并限制数据目录访问权限。
- **访问控制**：监听非回环地址时必须设置 `XMAIL_PASSWORD`，否则拒绝启动；会话 Cookie 为 HttpOnly、SameSite=Lax，经 HTTPS 反向代理（`X-Forwarded-Proto: https`）时自动加 `Secure`；同一 IP 连续 8 次密码错误后限制 5 分钟。
- **CSRF**：所有写操作校验 `Origin` 与 `Sec-Fetch-Site`；`Origin` 需匹配请求 `Host` 或已配置的对外地址（`XMAIL_PUBLIC_URL` / 设置中的回调基地址），以便 CDN 回源改写 `Host` 时仍可正常登录。
- **出站请求护栏**：退订接口只接收邮件 ID 与方式，由服务端从已保存邮件头取目标地址，不接收客户端 URL；一键退订仅允许 HTTPS 443、无凭据、固定 POST 体，禁用代理与重定向，先解析校验目标 IP 再固定连接到已校验地址（防 DNS 重绑定），默认拒绝私网、回环、链路本地、组播与保留地址（仅运维可通过 `XMAIL_NET_ALLOW_HOSTS` / `XMAIL_NET_ALLOW_CIDRS` 显式放行），按邮件与全局限速，审计只记录目标主机、方式、状态与时间而不保存可能含令牌的完整地址。
- **邮件内容隔离**：邮件 HTML 经白名单清洗（移除脚本、事件属性、iframe、表单、危险 URL 与 CSS），在 `sandbox` iframe 的 `srcdoc` 中渲染并附带严格 CSP；远程图片按隐私策略加载（默认加载，带 `referrerpolicy="no-referrer"`），隐私模式阻止未授权远程资源，详情与打印接口传 `images=0` 仍可返回占位图版本。
- **第三方翻译边界**：翻译默认不联网，仅在用户点击阅读器的「翻译」按钮时，服务端才把邮件主题与正文文本（HTML 邮件仅发送文本节点，最多 20,000 字）发送到用户选择的翻译平台：百度固定接口走 HTTPS 443，或用户配置的自选平台接口（OpenAI 兼容附 Bearer API Key，Anthropic 兼容附 `x-api-key` 与 `anthropic-version`）；公网地址建议使用 HTTPS 443，任何 HTTP 地址都必须由运维显式放行主机/CIDR（仅建议可信内网），且 API Key 会明文传输；不发送发件人、收件人、附件或登录凭据，不跟随重定向、不使用代理，且复用统一出站护栏（解析校验并固定公网 IP，自选内网接口需运维显式放行）。译文缓存保存在本机 SQLite，按平台与目标语言隔离，删除邮件时随外键级联清理。
- **临时邮箱边界**：浏览器只调用 X-Mail 的 `/api/temp-mail/*`，不直连上游；访问密码加密保存于服务端，上游会话令牌只在内存中缓存；正文 HTML 经同一白名单清洗后以 `sandbox` iframe 渲染，附件按上游文件名做安全转义后下载；所有上游请求走统一出站护栏（HTTPS 443）并限制响应大小（附件 20 MB、正文 4 MB）。
- **上传与路径**：附件上传限制单个 20 MB、总计 25 MB、最多 20 个，24 小时后自动清理；静态文件与原始邮件路径均做目录穿越校验。
- **部署建议**：对外提供服务时请置于 HTTPS 反向代理之后，设置强 `XMAIL_PASSWORD` 与 `XMAIL_PUBLIC_URL`，并确保代理转发 `Host` 与 `X-Forwarded-Proto`。本应用为单用户设计，请勿作为多租户服务公开给不可信用户。

## 快捷键与搜索语法

按 `?` 可在页面内查看快捷键与搜索语法速查。常用快捷键：`j` / `k` 下一封 / 上一封，`Enter` 打开，`r` 回复，`a` 回复全部，`f` 转发，`c` 写邮件，`s` 星标，`u` 切换已读，`e` 归档当前邮件，`x` 勾选 / 取消勾选当前邮件，`#` 或 `Delete` 删除当前邮件，`/` 搜索，`Esc` 关闭弹窗或返回列表，`Ctrl / ⌘ + Enter` 发送。

搜索示例：`from:周岚 is:unread`、`subject:"季度预算 评审" has:attachment`、`to:me is:starred`。`from:` `to:` `subject:` `body:` 支持引号短语；`is:` 取值 `unread`、`read`、`starred`、`flagged`、`unstarred`；`has:` 取值为 `attachment`。未知操作符按普通关键词处理，最多 8 个条件。点击搜索框右侧的筛选按钮可展开高级筛选面板，组合发件人、收件人、主题、正文、日期、大小、附件、标签、已读与星标等结构化条件（最多 12 个），保存后成为侧栏中的智能视图。

## 测试

```bash
pip install -r requirements-dev.txt
python -m pytest -q
```

测试覆盖 25 个测试文件、281 个测试函数（参数化展开后 294 个用例），全部离线运行：

- `tests/test_core.py`：加解密、IMAP 修改版 UTF-7、分类与验证码提取、HTML 清洗与 CSP、MIME 解析（含非 UTF-8 原始头清洗）、主题规范化与线程键、旧库迁移（含文件夹与规则表）、迁移版本表 / 快照 / 中断与回滚保护、落库去重。
- `tests/test_features.py`：Reply-To 与退订头元数据、会话键重算、结构化查询与搜索索引（trigram / unicode61 / 损坏回退）、键集快照分页、标签与智能视图、规则 v2 预览与批量应用、发件人屏蔽、图片隐私策略、一键退订护栏与限速审计、稍后提醒与后台任务租约重试、相关 HTTP 接口。
- `tests/test_imap_sync.py`：基于本机假 IMAP 服务器的首次/增量同步、文件夹归类、UIDVALIDITY 重置、标记同步、远端操作（STORE/MOVE 与批量 UID STORE）、服务器端删除同步、演示账户跳过。
- `tests/test_smtp_send.py`：基于本机假 SMTP 服务器的发信、附件、回复头、转发附带原附件（跳过内嵌图片）、本地已发送副本、上传清理与校验。
- `tests/test_oauth.py`：OAuth 授权 URL、state 生命周期、换取/刷新令牌、令牌缓存与轮换、错误处理（网络调用打桩）。
- `tests/test_translate.py`：翻译文本分块与还原、百度翻译表单签名与响应解析、自选平台（OpenAI / Anthropic 兼容）端点规范化 / 鉴权头 / 响应解析 / 批处理回退与错误映射、协议切换与 URL 改写、成功请求字符用量计数、凭据加密与环境变量覆盖、平台 / 协议切换与用量 / 缓存隔离、旧百度译文缓存升级兼容、译文缓存与源内容失效、长正文截断、HTML 文本节点翻译（保留标签 / 图片 / 链接与跳过样式代码）、按北京时间日 / 月聚合、删除级联、设置与邮件翻译 HTTP 接口。
- `tests/test_organize.py`：文件夹角色解析与移动、批量归档 / 垃圾邮件 / 移动 / 永久删除、过滤规则校验与执行（新邮件与应用到现有）、事件总线广播、附件 ZIP / `.eml` 导出 / 打印页面。
- `tests/test_api.py`：静态资源（ETag / 304 / gzip / HEAD）与安全响应头、鉴权/CSRF/限速、账户与邮件 API、高级搜索与批量范围操作、会话聚合、联系人补全、按需主题正文、附件下载、上传、规则 API、SSE、OAuth 配置与回调。
- `tests/test_temp_mail.py`：临时邮箱后端（设置与令牌缓存、401 重试、bootstrap/sync 聚合、正文渲染与图片策略、已读与附件、限流与错误映射、功能开关）与前端 vm 测试（视图/设置页、搜索/置顶/筛选/二维码、轮询退避与竞态守卫、详情保持、移动端面板、附件提示）。

## 目录结构

```
app.py                  启动入口（参数解析、演示数据、启动服务）
xmail/
  config.py             配置与 .env 读取
  db.py                 SQLite 结构与数据访问（WAL）
  crypto.py             AES-256-GCM 凭据加密
  providers.py          邮箱服务商预设
  imap_utf7.py          IMAP 修改版 UTF-7
  imap_client.py        IMAP 连接、文件夹发现、拉取与操作
  smtp_client.py        SMTP 发信
  oauth.py              OAuth2 流程与客户端（PROVIDERS / OAUTH_META 注册表，内置 Google / Microsoft）
  translate.py          翻译客户端实现、文本分块与错误映射（内置 baidu / custom 与 openai / anthropic 在此自注册）
  translate_registry.py 翻译平台（ProviderSpec / FieldSpec）与接口协议（ProtocolSpec）进程内注册表
  parser.py             邮件解析、HTML 清洗、正文文档渲染
  meta.py               邮件元数据（Reply-To / 退订头）读取与旧邮件懒解析
  classifier.py         启发式分类与验证码提取
  store.py              邮件落库与去重
  query.py              结构化过滤条件定义、校验与 SQL 编译
  search.py             可降级 FTS5 全文索引（trigram / unicode61 / LIKE 回退）
  rules.py              过滤规则 v2、屏蔽与静音、校验与执行引擎
  net_guard.py          出站网络护栏（SSRF 防护、固定 IP 连接、禁代理/重定向）
  worker.py             单线程持久后台任务运行器（jobs 表与租约）
  events.py             进程内事件总线（SSE 推送）
  sync.py               后台同步引擎
  service.py            MailService 组合入口（仅 __init__ 与 _now），re-export ApiError、上传/压缩包上限与 patch 兼容符号
  domains/              业务域 Mixin（accounts、overview、preferences、translation、labels_views、search_filter、
                        messages、unsubscribe、actions、snooze、attachments、rules_blocks、uploads、compose、contacts、
                        temp_mail；各 Mixin 共用同一 self，不写 __init__）
  errors.py             ApiError(message, status=400, code='')
  limits.py             上传、附件与 ZIP 大小上限常量
  patch_compat.py       svc_global(name, fallback)：兼容测试对 xmail.service 模块级符号的 monkeypatch
  router.py             声明式路由表 Route / Router / Ctx（公开白名单硬编码、统一鉴权与 Origin 校验、feature 开关守卫）
  api/                  按域拆分的 HTTP 路由（core、rules、organize、accounts、messages、attachments、compose、settings、
                        temp_mail），build_router() 组装默认 Router
  auth.py               访问密码会话与限速
  server.py             HTTP 服务、Handler 基础能力（响应头/Cookie/静态文件/SSE）与 XMailApp（挂载 self.router）
  demo.py               演示数据
  static/               前端零构建原生 JS/CSS：
                        icons.js        图标字典 + xmIcon.register / XM.registerIcon
                        js/core.js      状态 S、工具函数、XM.events 多播总线与 XM.onXxx 兼容桥、XM.views、XM.settingsTabs、
                                        XM.featureEnabled、SSE 分派（核心 scope 内建，其余广播 sse:<scope>）
                        js/app.js       启动流程与全局键盘快捷键（按视图 caps.keyboardMail 守卫）
                        js/mail.js      邮件主视图族 manifest、侧栏/列表/阅读器与弹窗外壳
                        js/dashboard.js 数据看板（顶层 XM.views.register('dashboard') 自注册）
                        js/attachments.js 附件中心（顶层 XM.views.register('files') 自注册）
                        js/temp-mail.js 临时邮箱（顶层 XM.views.register('temp-mail') 与 temp-mail 设置 Tab 自注册）
                        js/labels.js    标签与智能视图（注册 organize 设置 Tab）
                        js/search.js / governance.js / compose.js / settings.js
tests/                  离线测试与假 IMAP/SMTP 服务器
Dockerfile              镜像构建（python:3.12-slim，非 root 运行，数据卷 /data）
docker-compose.yml      自托管部署（ghcr.io/cloudcranes/x-mail）
.github/workflows/ci.yml  测试 + 构建推送 GHCR
```


## 进程内扩展点开发指南

X-Mail 的「插件」指**源码树内的可插拔功能模块**（进程内注册表扩展，不是从外网动态下载执行 Python/JS 的沙箱）：

- 坚持零第三方运行依赖（仅标准库 + `cryptography`）与前端零构建（IIFE + `window.XM`，不使用 ES modules / npm / 打包器）。
- **不新增 `<script>` 文件与 `<script>` 标签**：现有 Node `vm` 前端测试按固定清单加载脚本；新前端模块在既有脚本文件内顶层注册即可。
- **顶层 IIFE 不得有 DOM / `requestAnimationFrame` / `IntersectionObserver` 副作用**：只做函数声明、`XM.*` 导出与注册表写入。
- **跨模块调用一律 `if (XM.xxx)` 守卫**：部分测试只加载部分脚本文件。
- 进程内后端注册（新增 `app.router` 路由、`register_provider` / `register_protocol` / `register_oauth_provider`）需在**应用启动前（进程 import 阶段或启动脚本里）完成**，对当前进程生效；DB 迁移由 `db.py` 统一管理，扩展代码不写 `user_version`。

### 1. 后端路由扩展 `xmail/router.py` 与 `app.router`

```python
# app 为 xmail.server.XMailApp 实例（启动 HTTP 服务前调用）
from xmail.errors import ApiError

def list_items(ctx, group_id):
    # ctx.svc 是 MailService；ctx.qs / ctx.q1(key, default) 读 query；ctx._read_json() 读请求体
    ctx.json({"group": int(group_id), "items": []})

def create_item(ctx, group_id):
    body = ctx._read_json()
    ctx.json({"group": int(group_id), "name": body.get("name", "")}, status=201)

app.router.add("GET", r"/api/ext/groups/(\d+)/items", list_items)
app.router.add("POST", r"/api/ext/groups/(\d+)/items", create_item, feature="my_feature")
```

- 未登录访问业务路由返回 **401**；写方法（`POST/PATCH/PUT/DELETE`）自动先过 `_check_origin()`（跨站 **403**），无需 handler 自己校验。
- `feature="my_feature"`：仅当 `ctx.svc.feature_enabled(feature)` 为 False 时返回 403 `code=feature_disabled`。
- `auth=False` 被硬编码限制在 4 个公开白名单（`/api/health`、`/api/auth/status`、`/api/auth/login`、`/api/oauth/callback`），其余传 `auth=False` 抛 `ValueError`——插件无法绕过登录。
- 重复注册同一 `(method, pattern)` 抛 `ValueError`，显式 `replace=True` 才可覆盖；HTTP 方法不匹配落 404（非 405）。
- 给 `MailService` 加跨域共用的公开业务方法：写到 `xmail/domains/` 对应 Mixin 文件里（普通方法即可被 `MailService` 继承；不要覆盖同名方法，也不要在 Mixin 里写 `__init__`）。新模块函数若需兼容测试 `monkeypatch.setattr("xmail.service.XXX", ...)`，用 `from xmail.patch_compat import svc_global` 在函数开头读取 `svc_global("XXX", 本地默认值)`。

### 2. 翻译平台与协议 `xmail/translate_registry.py`

```python
from xmail.errors import ApiError
from xmail.translate_registry import FieldSpec, ProviderSpec, register_provider, register_protocol

# 1) 可选：给自选平台（custom）新增一种接口协议（出现在「接口协议」下拉中）
register_protocol(ProtocolSpec(id="myproto", label="My 协议", client_factory=make_proto_client))

# 2) 新增并列翻译平台（出现在「邮件翻译」平台下拉与 schemas 中，前端自动按字段渲染表单）
register_provider(ProviderSpec(
    id="mytrans",
    label="我的翻译",
    help="说明文案",
    fields=(
        FieldSpec(name="app_id", label="App ID", dom_id="translation-mytrans-app-id"),
        FieldSpec(name="api_key", label="API Key", input_type="password",
                  dom_id="translation-mytrans-key", clear_dom_id="translation-mytrans-clear-key"),
    ),
    entry_builder=build_entry,      # (svc, include_app_id) -> dict，含 configured / has_key / app_id 等展示字段
    saver=save_credentials,         # (svc, data, protocol, current_protocol) -> None，失败抛 ApiError
    client_factory=make_translator, # (svc, target_lang) -> translator（须实现 translate_lines/translate）
    quota_fn=lambda cfg: 100000,    # 可选：月度字符额度基准
))
```

- 回调签名固定为：`entry_builder(svc, include_app_id)`、`saver(svc, data, protocol, current_protocol)`、`client_factory(svc, target_lang)`、`ProtocolSpec.client_factory(svc, url, key, model, target_lang, protocol)`。
- 注册时同步写入 `translate.PROVIDER_LABELS` / `translate.CUSTOM_PROTOCOLS`，`translation_status()` 自动把新平台放进 `providers` 与 `schemas`（内置 `baidu`/`custom` 在前、新平台按注册顺序追加）。前端有 `schemas` 时按 `FieldSpec` 自动渲染输入框（`input_type="password"` 留空表示不修改、勾选 `clear_dom_id` 清除；非内置平台提交时由前端按 schema 组装 payload），**保存逻辑始终由 `saver` 决定**。测试后清理用 `unregister_provider(id)` / `unregister_protocol(id)`（内置项不可注销）。
- 出站 HTTP 必须复用 `xmail.translate` / `xmail.net_guard` 的护栏（禁止绕过 SSRF 校验直连内网）。

### 3. OAuth 提供方 `xmail/oauth.py`

```python
from xmail.oauth import register_oauth_provider

register_oauth_provider(
    "myhub",
    {
        "label": "MyHub", "authorize_url": "https://hub.example/oauth/authorize",
        "token_url": "https://hub.example/oauth/token", "scope": "mail.read mail.send",
        "imap_host": "imap.hub.example", "imap_port": "993", "imap_security": "ssl",
        "smtp_host": "smtp.hub.example", "smtp_port": "465", "smtp_security": "ssl",
        "userinfo_url": "https://hub.example/oauth/me",
    },
    {
        "account_provider_key": "myhub",      # 建账户时写入 accounts.provider
        "config_id_attr": "myhub_client_id",  # Config 上的属性名（非内置键 config.py 会从 env_id 自动补）
        "config_secret_attr": "myhub_client_secret",
        "env_id": "XMAIL_MYHUB_CLIENT_ID", "env_secret": "XMAIL_MYHUB_CLIENT_SECRET",
        "send_via_graph": False,              # True 时发信走 Graph（内置 Microsoft），False 走 SMTP
    },
)
```

- 设置页「授权登录」自动按 `status().providers` 的 key 渲染新卡片（无需改前端）；`Config.from_env` 会自动为非内置项从 `env_id` / `env_secret` 读取凭据（用 docker compose 部署时记得在 `environment:` 里透传该变量）。测试清理用 `unregister_oauth_provider(key)`（`google`/`microsoft` 不可注销）。

### 4. 前端事件总线 `XM.events` 与 9 个兼容桥

- `XM.events.on(name, fn)` 返回解绑函数 `off()`；`XM.events.off(name, fn)`；`XM.events.emit(name, payload)` 同步遍历监听器快照（单个监听器抛错不影响其余）；`await XM.events.emitAsync(name, payload)` 并发等待异步监听器。
- 常用内建事件：`'app:ready'`、`'overview:updated'`、`'list:flush'`、`'theme:changed'`、`'settings:theme-changed'`、`'translation:event'`、`'capabilities:changed'`（功能开关变化）、`'sse:<scope>'`（服务端 SSE `change` 中非 `messages` 的 scope，如 `'sse:preferences'`、`'sse:rules'`、`'sse:myplugin'`）。
- 9 个旧单槽钩子 `XM.onOverviewUpdated` / `XM.onAppReady` / `XM.flushListRefresh` / `XM.onThemeChanged` / `XM.onSettingsThemeChanged` / `XM.onTranslationEvent` / `XM.onBlocksEvent` / `XM.onPreferencesEvent` / `XM.onSearchEvent` 默认指向总线派发器：**新代码请用 `XM.events.on` 多播订阅，不要直接给 `XM.onXxx` 赋值**（直接赋值仍会覆盖默认派发器，仅保留给旧测试与外部兼容）。

### 5. 前端视图 `XM.views` 与设置 Tab `XM.settingsTabs`、图标

- 图标：`XM.registerIcon('rocket', '<path d="..."/>')`（传入 `<svg viewBox="0 0 24 24">` 内部片段，不含外层 `<svg>`），随后 `icon: 'rocket'` 即可在 manifest 中使用。

```js
// 注册一个自定义主区域视图（无需改 core.js / mail.js）
XM.registerIcon && XM.registerIcon('kanban', '<rect x="4" y="4" width="5" height="16" rx="1"/><rect x="11" y="4" width="5" height="10" rx="1"/>');
XM.views.register({
  key: 'kanban', label: '看板扩展', icon: 'kanban', order: 15,
  feature: '',                                  // 可选：绑定 XM.featureEnabled(key) 开关
  sidebar: { group: 'main', order: 15, showCount: false }, // 省略则不进侧栏主导航（仍可 ?view=kanban 访问）
  layout: { modeClass: 'kanban-mode', appClass: '', containerId: 'kanban-center', ariaLabel: '看板扩展' },
  caps: { listLoad: false, readerPane: 'hidden', listChrome: false, keyboardMail: false },
  hooks: {
    load() { /* 拉取数据；listLoad:false 时不会请求 /api/messages */ },
    renderHeader() { /* 渲染列表区头部 */ },
    render() { /* readerPane:'external-list' 时渲染右侧列表；普通模式渲染到阅读器容器 */ },
    bind() { /* 事件绑定，框架保证只调一次 */ },
    readUrl(p) {}, writeUrl(p) {},
    onEnter() {}, onExit() {},
  },
});
```

- 视图 `layout.containerId` 指向的元素需自行放进页面（或在 `hooks.load`/`bind` 里按需挂载容器）；`.list-pane` 上的 `modeClass` 与 `#app` 上的 `appClass` 由 `mail.js` 自动切换；无 `modeClass` 且 `caps.listChrome === false` 时自动加 `.custom-view-mode` 隐藏列表工具栏。
- 设置 Tab：`XM.settingsTabs.register({ key: 'my-stats', label: '统计扩展', icon: 'chart', order: 45, render() { return '<div class="settings-pane">…</div>'; }, load({ initial }) {}, onAction(action, btn, id) { /* 处理 data-settings-action，返回 true 表示已消费 */ return false; }, onInput(target, e) {}, onChange(target, e) {}, onKeydown(e, root) {} })`。
  - 同一 `key` 再次 `register` 为**按字段浅合并**（内置模块用此机制合并兜底 manifest）；`order` 决定排序，`feature` 与 `visible`（布尔或函数）决定可见性；当前 Tab 被功能开关隐藏时 `openSettings` / `capabilities:changed` 自动回退 `'accounts'`。
  - 全局 `data-settings-action="close"`、遮罩关闭与左侧 tab 切换由 `settings.js` 统一处理，插件只需关心自己的 action。

### 6. 功能启停开关（零 DB 迁移）

- 9 个内建可开关键：`labels`、`views`、`rules_v2`、`sender_blocks`、`unsubscribe`、`snooze`、`privacy_images`、`translation`、`temp_mail`。
- 运行时存于 `settings` 表 JSON 键 `feature_flags`（不新增列、不改 `SCHEMA_VERSION`/`user_version`），环境变量 `XMAIL_FEATURES_DISABLED`（逗号分隔）优先级最高且不可在页面覆盖。
- HTTP：`GET /api/settings/features` 与 `PUT /api/settings/features` 返回 `{"features": {…9 键布尔…}}`；`PUT` 接受部分键更新（原子校验：含未知键或非布尔值整体 400，不落库），也兼容 `{"features": {...}}` 包装。状态变化经 `preferences` SSE 触发其它已打开页面调用 `loadCapabilities()` 并广播 `capabilities:changed`。
- 关闭语义：对应后端 API 返回 403 `feature_disabled`；前端隐藏入口并回退非法 URL 视图/Tab；**`snooze` 关闭时已入队的到期提醒任务照常执行**；`privacy_images` 关闭只关掉发件人白名单管理，**远程图片拦截策略绝不因此放开**；后台存量规则 ingest 不受 `rules_v2` 开关影响。

## 已知限制

- 同步范围为收件箱、已发送、归档、垃圾邮件、废纸篓与自定义文件夹；草稿、所有邮件、标星、重要及「同步问题」等系统目录不拉取。服务器端删除的邮件在下次同步时从本地移除；移动 / 归档依赖服务器的 IMAP MOVE 或 COPY+STORE+EXPUNGE，缺少归档文件夹时会在服务器上尝试创建。
- 过滤规则只作用于收件箱里的邮件（含新同步与「应用到现有邮件」，每批最多 200 封，可重复执行直到完成）；规则按从上到下的顺序匹配启用规则，默认命中后停止（可关闭）；「移动到」仅在目标账户存在对应自定义文件夹时生效。附件预览由浏览器直接渲染（图片 ≤ 25 MB、PDF ≤ 30 MB、文本 ≤ 5 MB 且仅显示前 30 万字符），Office 等格式请下载后查看。
- 搜索在 SQLite FTS5 可用时优先使用 trigram 全文索引（三字符以上支持子串与中文），短词、索引不可用或损坏时回退本地参数化 `LIKE`；首次同步之前的旧邮件不在本地。
- 标签、智能视图、发件人屏蔽、静音会话、稍后提醒与图片隐私策略均为本地状态（不写入 IMAP 关键词或服务商设置）；稍后提醒到期只恢复显示，不修改已读状态；屏蔽只影响之后到达的新邮件，不移动历史邮件。
- 一键退订仅使用邮件头中已保存的退订地址；`mailto` 与普通链接只是打开草稿或新窗口，不产生服务端请求；一键退订需要本机能够直接访问目标 HTTPS 地址（默认拒绝内网目标）。
- 草稿仅保存在当前浏览器的 `localStorage`（最多 5 份），不跨设备、不在服务端保存；「撤销发送」是发送前 5 秒的前端倒计时，不是服务端撤回；不提供定时发送、富文本内嵌图片（正文图片以附件形式发送）等高级撰写功能。
- 新邮件桌面通知只在页面打开时触发（同步/SSE 或轮询），不是系统级 Web Push；需要浏览器授予通知权限并在设置中开启。SSE 实时刷新依赖长连接，若反向代理或 CDN 缓冲/中断 `text/event-stream`，会自动退回 15 秒轮询。
- 邮件正文远程图片默认加载，可在「设置 → 外观与偏好」切换为询问或全部阻止，并按发件地址维护白名单；远程图片可能被发件人用于追踪阅读状态，详情与打印接口也可传 `images=0` 获取拦截占位版。
- 深色主题只作用于界面与纯文本/无自带配色的正文；自带配色或背景的 HTML 邮件（多数通知与营销邮件）保持发件人原设计（通常为浅色），不强制反色，以免深底深字或破坏版式。
- 仅支持标准 IMAP/SMTP 的邮箱；仅提供 POP3/Exchange Web Service 的服务无法使用。
- OAuth 登录需自行申请并配置 Google / Microsoft 应用凭据；未配置时 Gmail 仍可用应用专用密码登录，Outlook 无法登录。
- 邮件翻译需自行申请百度翻译或兼容 OpenAI / Anthropic 的平台凭据并受其额度与频率限制；自选平台支持 Chat Completions 或 Messages 兼容接口，公网地址建议使用 HTTPS 443；HTTP 地址须运维显式放行主机/CIDR（API Key 明文传输，仅建议可信内网），默认拒绝私网 / 内网地址，不支持自定义鉴权方式或代理；HTML 译文逐文本节点翻译并保留原排版、图片与链接，可能出现断句或语序受原标签限制、`alt` 等属性不翻译；正文仅翻译前 20,000 字；按平台与目标语言分别缓存，不会自动翻译新邮件。
