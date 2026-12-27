"""演示数据：无需真实邮箱即可体验完整界面。"""
from __future__ import annotations

import struct
import time
import zlib
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formataddr, formatdate, make_msgid
from typing import Any

from .service import MailService
from .store import ingest_message


def _body_html(title: str, intro: str, blocks: list[str], footer: str = "") -> str:
    inner = "".join(blocks)
    return f"""<!doctype html><html><head><meta charset="utf-8"><style>
body{{margin:0;padding:0;background:#f4f1e9;font-family:-apple-system,BlinkMacSystemFont,'Segoe UI','PingFang SC','Microsoft YaHei',sans-serif;color:#22261f}}
.wrap{{max-width:620px;margin:0 auto;padding:28px 16px}}
.card{{background:#fffdf8;border:1px solid #e8e2d4;border-radius:16px;padding:32px 34px}}
.kicker{{font-size:12px;letter-spacing:.12em;text-transform:uppercase;color:#8a7f6c;margin:0 0 10px}}
h1{{font-family:Georgia,'Songti SC',serif;font-size:25px;line-height:1.35;margin:0 0 14px;color:#1c211b}}
p{{font-size:15px;line-height:1.75;margin:0 0 14px;color:#3c423b}}
.btn{{display:inline-block;background:#1f5d4d;color:#fff !important;text-decoration:none;padding:11px 22px;border-radius:999px;font-size:14px;font-weight:600;margin:8px 0 4px}}
.code{{font-family:ui-monospace,Consolas,monospace;font-size:32px;letter-spacing:8px;font-weight:700;color:#1f5d4d;background:#eef4f0;border-radius:12px;padding:16px 22px;display:inline-block;margin:8px 0 14px}}
.muted{{color:#8a8272;font-size:12.5px;line-height:1.7}}
.foot{{margin-top:22px;font-size:12px;color:#9a927f;line-height:1.7}}
hr{{border:0;border-top:1px solid #ece6d9;margin:22px 0}}
</style></head><body><div class="wrap"><div class="card">
<p class="kicker">{title}</p>{inner}
<p class="foot">{footer or '这是一封演示邮件，所有内容均为虚构。'}</p>
</div></div></body></html>"""


def _msg(
    sender_name: str,
    sender_email: str,
    to_email: str,
    subject: str,
    ts: int,
    text: str,
    html: str = "",
    *,
    cc: str = "",
    headers: dict[str, str] | None = None,
    attachments: list[tuple[str, str, bytes]] | None = None,
) -> bytes:
    msg = EmailMessage(policy=SMTP)
    msg["From"] = formataddr((sender_name, sender_email))
    msg["To"] = to_email
    if cc:
        msg["Cc"] = cc
    msg["Subject"] = subject
    msg["Date"] = formatdate(ts, localtime=True)
    msg["Message-ID"] = make_msgid(domain=sender_email.split("@")[-1] or "demo.local")
    for k, v in (headers or {}).items():
        msg[k] = v
    msg.set_content(text)
    if html:
        msg.add_alternative(html, subtype="html")
    for filename, ctype, data in attachments or []:
        maintype, subtype = ctype.split("/", 1)
        msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=filename)
    return msg.as_bytes(policy=SMTP)


def _demo_png(width: int = 64, height: int = 64) -> bytes:
    """生成一张小型合法 PNG，供演示缩略图与图片筛选。"""
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            if 18 <= x + y <= 50:
                r, g, b = 31, 93, 77
            elif (x // 8 + y // 8) % 2 == 0:
                r, g, b = 247, 243, 234
            else:
                r, g, b = 236, 232, 221
            row += bytes((r, g, b, 255))
        rows.append(bytes(row))
    raw = b"".join(rows)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(raw, 9))
        + chunk(b"IEND", b"")
    )


_PNG_DEMO = _demo_png()
_PNG_TALL = _demo_png(720, 1600)
_TIF_DEMO = b"II*\x00" + b"\x00" * 32


def _pdf(lines: list[str]) -> bytes:
    """生成最小但合法的单页 PDF（ASCII 文本），供演示附件预览。"""
    def _esc(s: str) -> str:
        return s.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    body = ["BT", "/F1 15 Tf", "60 780 Td", "24 TL"]
    for i, line in enumerate(lines):
        body.append(("T* " if i else "") + f"({_esc(line)}) Tj")
    body.append("ET")
    stream = "\n".join(body).encode("latin-1", "replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for i, obj in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n".encode() + obj + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode() + b"0000000000 65535 f \n"
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def seed_demo(service: MailService) -> bool:
    """仅当没有任何账户时写入演示数据；返回是否写入。"""
    db = service.db
    if int(db.scalar("SELECT COUNT(*) FROM accounts", default=0)) > 0:
        return False
    now = int(time.time())
    accounts = [
        ("linjian.work@gmail.com", "林间 · 个人", "demo", "#2f6f5e"),
        ("482910336@qq.com", "林间 · QQ", "demo", "#c8553d"),
        ("linjian@studio-north.com", "林间 · 工作", "demo", "#3b6ea8"),
    ]
    ids: list[int] = []
    for email_addr, display, provider, color in accounts:
        cur = db.execute(
            "INSERT INTO accounts(email, display_name, provider, color, auth_type, secret_enc, imap_host, imap_port, "
            "imap_security, smtp_host, smtp_port, smtp_security, username, enabled, created_at) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,1,?)",
            (email_addr, display, provider, color, "none", "", "", 993, "ssl", "", 465, "ssl", email_addr, now - 86400 * 30),
        )
        ids.append(int(cur.lastrowid))
    gmail, qq, work = ids
    now_ts = now
    for aid in ids:
        for fname, role in (("INBOX", "inbox"), ("已发送", "sent"), ("已删除", "trash"), ("垃圾邮件", "junk"), ("归档", "archive")):
            db.execute(
                "INSERT OR IGNORE INTO account_folders(account_id, name, role, delimiter, synced, updated_at) "
                "VALUES(?,?,?,?,1,?)",
                (aid, fname, role, "/", now_ts),
            )
    db.execute(
        "INSERT OR IGNORE INTO account_folders(account_id, name, role, delimiter, synced, updated_at) "
        "VALUES(?,?,?,?,1,?)",
        (work, "官网改版", "custom", "/", now_ts),
    )

    def put(account_id: int, raw: bytes, flags: set[str], category: str | None = None,
            folder: str = "INBOX", role: str = "inbox") -> None:
        ingest_message(
            db, service.data_dir, account_id, folder, raw, uid=None, flags=flags,
            category_override=category, folder_role=role,
        )

    # ---------------- Gmail · 个人 ----------------
    put(gmail, _msg(
        "GitHub", "noreply@github.com", "linjian.work@gmail.com",
        "【GitHub】您的登录验证码", now - 180,
        "您好 linjian：\n\n您的 GitHub 登录验证码是 482913，10 分钟内有效。\n如果这不是您本人的操作，请忽略此邮件并检查账号安全。",
        _body_html("GitHub · 安全验证", "", [
            "<h1>你的登录验证码</h1>",
            "<p>我们收到了来自 Chrome（Windows）的登录请求。请在页面中输入下面的验证码，10 分钟内有效：</p>",
            '<div class="code">482913</div>',
            "<p>如果不是你本人操作，请忽略这封邮件，并建议前往 Security 页面检查近期登录活动。</p>",
        ], "GitHub, Inc. · 88 Colin P Kelly Jr St, San Francisco, CA 94107"),
        headers={"List-Unsubscribe": "<mailto:unsubscribe@github.com>"},
    ), set(), "code")

    put(gmail, _msg(
        "苏禾", "suhe@example.com", "linjian.work@gmail.com",
        "周末的展览，一起去吗？", now - 3600 * 2,
        "林间：\n\n西岸美术馆新开的「纸上的建筑」展这周末最后两天，我留了两张票。周六下午三点怎么样？看完可以顺路去江边那家面包店。\n\n苏禾",
        _body_html("周末计划", "", [
            "<h1>周末的展览，一起去吗？</h1>",
            "<p>林间：</p>",
            "<p>西岸美术馆新开的「纸上的建筑」展这周末最后两天，我留了两张票。周六下午三点怎么样？</p>",
            "<p>看完可以顺路去江边那家面包店，听说秋季的栗子吐司不错。</p>",
            "<p>—— 苏禾</p>",
        ], "发自我的手机"),
    ), set(), "important")

    put(gmail, _msg(
        "Google Workspace", "billing@google.com", "linjian.work@gmail.com",
        "Google Workspace 月度收据 · 2026 年 9 月", now - 86400 * 2 - 3600 * 5,
        "感谢您使用 Google Workspace。本月费用 ¥72.00，已从 Visa •••• 4821 扣款。收据见附件。",
        _body_html("收据 · 2026 年 9 月", "", [
            "<h1>Google Workspace 月度收据</h1>",
            "<p>感谢您使用 Google Workspace。以下为本期账单摘要：</p>",
            "<table cellpadding='8' cellspacing='0' width='100%' style='border:1px solid #e8e2d4;border-radius:10px;font-size:14px'>"
            "<tr><td>Workspace Business Starter × 2</td><td align='right'>¥60.00</td></tr>"
            "<tr><td>额外存储 100 GB</td><td align='right'>¥12.00</td></tr>"
            "<tr><td><strong>合计</strong></td><td align='right'><strong>¥72.00</strong></td></tr></table>",
            "<p>支付方式：Visa •••• 4821。完整收据已随邮件附上。</p>",
        ], "Google Asia Pacific Pte. Ltd."),
        attachments=[("Google_Workspace_收据_2026-09.pdf", "application/pdf", _pdf([
            "Google Workspace - Monthly Receipt", "September 2026", "",
            "Workspace Business Starter x 2        CNY 60.00",
            "Additional storage 100 GB            CNY 12.00",
            "Total                                CNY 72.00", "",
            "Paid with Visa **** 4821",
        ]))],
    ), {"\\Seen"}, "bill")

    put(gmail, _msg(
        "单向空间", "newsletter@owspace.example", "linjian.work@gmail.com",
        "本周精选：独立杂志与秋日书单", now - 3600 * 5,
        "秋天适合读一点慢的东西。本周为你挑选了 6 本独立杂志与 4 本新书，会员下单享 9 折。",
        _body_html("单向空间 · 每周书单", "", [
            "<h1>把秋天读慢一点</h1>",
            "<p>本周为你挑选了 6 本独立杂志与 4 本新书。从京都的纸张作坊到上海的旧书市集，愿你在字里行间找到一点安静。</p>",
            "<img src='https://picsum.photos/seed/xmail-books/720/300' alt='秋日书单' width='600' height='250' style='border-radius:12px;display:block;margin:6px 0 18px'>",
            "<p><strong>本期目录</strong></p>",
            "<ul><li>《Paper》第 48 期：关于装帧的十种可能</li><li>《食帖》：一个人的晚餐</li><li>《建筑学报》特辑：纸上的城市</li></ul>",
            "<p style='margin-top:18px'><a class='btn' href='https://example.com/books/autumn'>查看完整书单</a></p>",
        ], "你收到这封邮件是因为曾订阅单向空间每周书单。"),
        headers={"List-Unsubscribe": "<https://example.com/unsubscribe>", "List-ID": "weekly.owspace.example"},
    ), set(), "promo")

    put(gmail, _msg(
        "Google", "no-reply@accounts.google.com", "linjian.work@gmail.com",
        "账号安全提醒：新设备登录", now - 86400 * 3 - 7200,
        "您的 Google 账号刚刚在 Windows 设备上登录。如果这是您本人，无需操作。",
        _body_html("安全提醒", "", [
            "<h1>新设备登录提醒</h1>",
            "<p>您的 Google 账号刚刚在一台 Windows 设备上登录。</p>",
            "<p>时间：3 天前 09:42（GMT+8）<br>地点：中国 · 宁波</p>",
            "<p>如果这是您本人，无需任何操作；如果不是，请立即更改密码并检查两步验证设置。</p>",
            "<p><a class='btn' href='https://example.com/security'>检查账号活动</a></p>",
        ], "Google LLC"),
    ), {"\\Seen"}, "notice")

    # ---------------- QQ 邮箱 ----------------
    put(qq, _msg(
        "支付宝", "service@mail.alipay.com", "482910336@qq.com",
        "9 月账单已出：本月消费 ¥4,286.50", now - 3600,
        "你的 9 月账单已生成：本月支出 ¥4,286.50，共 63 笔。查看分类明细与月度对比。",
        _body_html("支付宝 · 月度账单", "", [
            "<h1>9 月，你花了 ¥4,286.50</h1>",
            "<p>本月共 63 笔支出，比上月少 12%。其中餐饮 ¥1,260、居家 ¥980、交通 ¥642、文娱 ¥508。</p>",
            "<table cellpadding='8' cellspacing='0' width='100%' style='border:1px solid #e8e2d4;border-radius:10px;font-size:14px'>"
            "<tr><td>餐饮美食</td><td align='right'>¥1,260.00</td></tr>"
            "<tr><td>居家生活</td><td align='right'>¥980.00</td></tr>"
            "<tr><td>交通出行</td><td align='right'>¥642.00</td></tr></table>",
            "<p>账单详情可在支付宝 App「我的 → 账单」中查看。</p>",
        ], "支付宝（中国）网络技术有限公司"),
    ), set(), "bill")

    put(qq, _msg(
        "网易云音乐", "noreply@mail.music.163.com", "482910336@qq.com",
        "【网易云音乐】验证码 739204", now - 720,
        "你的验证码为 739204，用于登录网易云音乐，5 分钟内有效。请勿将验证码告诉他人。",
        _body_html("网易云音乐", "", [
            "<h1>验证你的手机号</h1>",
            "<p>你正在登录网易云音乐，请输入以下验证码：</p>",
            '<div class="code">739204</div>',
            "<p>验证码 5 分钟内有效。为了账号安全，请勿转发给他人。</p>",
        ], "网易云音乐"),
    ), set(), "code")

    put(qq, _msg(
        "豆瓣", "notify@douban.example", "482910336@qq.com",
        "林深 评论了你的动态", now - 3600 * 4,
        "林深：这本书我也在读！第三章那段关于旧书店的描写太好了，周末要不要一起去河边那家二手书店？",
        _body_html("豆瓣 · 新回应", "", [
            "<h1>林深 评论了你的动态</h1>",
            "<blockquote style='margin:0 0 16px;padding:12px 16px;background:#f7f4ec;border-left:3px solid #c8553d;border-radius:0 8px 8px 0'>"
            "这本书我也在读！第三章那段关于旧书店的描写太好了，周末要不要一起去河边那家二手书店？</blockquote>",
            "<p>你发布的动态：「秋日书单：最近读的 5 本小书」</p>",
            "<p><a class='btn' href='https://example.com/douban/reply'>回复林深</a></p>",
        ], "豆瓣 · 让我们保持对世界的好奇"),
    ), set(), "social")

    put(qq, _msg(
        "京东", "edm@mail.jd.com", "482910336@qq.com",
        "双十一预售开启 · 会员专享券已到账", now - 86400 - 3600 * 2,
        "双十一预售今晚 8 点开启，你的会员专享券包已到账：满 300 减 50、满 1000 减 150。",
        _body_html("京东 · 会员专享", "", [
            "<h1>双十一预售，今晚 8 点开启</h1>",
            "<p>你的会员专享券包已到账：</p>",
            "<ul><li>满 300 减 50</li><li>满 1000 减 150</li><li>数码品类 9 折券</li></ul>",
            "<p><a class='btn' href='https://example.com/jd/1111'>立即查看</a></p>",
            "<p class='muted'>优惠券有效期至 11 月 11 日 23:59，部分商品不参与活动。</p>",
        ], "京东 · 只为品质生活"),
        headers={"List-Unsubscribe": "<https://example.com/unsub/jd>", "Precedence": "bulk"},
    ), {"\\Seen"}, "promo")

    put(qq, _msg(
        "妈妈", "mama@example.com", "482910336@qq.com",
        "记得把厚衣服带上", now - 86400 * 2 - 3600 * 3,
        "这两天降温了，你那边晚上冷。厚外套我上次给你塞进行李箱夹层了，记得拿出来穿。周末回来吃饭吗？",
        _body_html("家书", "", [
            "<h1>记得把厚衣服带上</h1>",
            "<p>降温了，你那边晚上冷。厚外套我上次给你塞进行李箱夹层了，记得拿出来穿。</p>",
            "<p>周末回来吃饭吗？你爸买了新鲜的带鱼，说要做你爱吃的干煎。</p>",
            "<p>—— 妈妈</p>",
        ], "发自我的手机"),
    ), {"\\Seen", "\\Flagged"}, "important")

    # ---------------- Outlook · 工作 ----------------
    put(work, _msg(
        "周岚", "zhoulan@studio-north.com", "linjian@studio-north.com",
        "Q4 品牌视觉提案 · 第一轮反馈", now - 2700,
        "林间，附件是视觉组整理的第二版提案。客户对主色和字体的方向基本认可，但希望我们再补充两套户外场景的延展。周五前能给到初稿吗？",
        _body_html("Studio North · 内部邮件", "", [
            "<h1>Q4 品牌视觉提案 · 第一轮反馈</h1>",
            "<p>林间：</p>",
            "<p>附件是视觉组整理的第二版提案。客户对主色和字体的方向基本认可，但希望我们再补充两套户外场景的延展。</p>",
            "<p><strong>需要确认的三件事：</strong></p>",
            "<ol><li>户外场景的拍摄预算是否沿用上一季的额度；</li><li>主色在深色背景下的对比度，需要做一版无障碍检查；</li><li>周五前能否给到初稿，方便周一同步会前内部过一轮。</li></ol>",
            "<p>辛苦了，有任何问题随时电话我。</p>",
            "<p>—— 周岚</p>",
        ], "Studio North · 让好设计发生"),
        cc="design@studio-north.com",
        attachments=[
            ("Q4视觉提案_v2.pdf", "application/pdf", _pdf([
                "Q4 Brand Visual Proposal v2", "",
                "Direction: approved by client",
                "1. Primary palette - approved",
                "2. Typography - approved",
                "3. Add two outdoor scene extensions", "",
                "Draft due: Friday",
            ])),
            ("Q4提案_要点.md", "text/markdown",
             "# Q4 品牌视觉提案 · 要点\n\n- 主色与字体方向：客户已认可\n- 补充两套户外场景延展\n- 周五前提交初稿\n".encode("utf-8")),
            ("Q4_主视觉_草图.png", "image/png", _PNG_DEMO),
            ("Q4_页面长截图.png", "image/png", _PNG_TALL),
            ("Q4_扫描件_合同.tif", "image/tiff", _TIF_DEMO),
        ],
    ), set(), "important")

    put(work, _msg(
        "日历通知", "calendar@studio-north.com", "linjian@studio-north.com",
        "周一 10:00 · 项目同步会（会议室 A / 线上）", now - 3600 * 6,
        "项目同步会将于周一上午 10:00 在会议室 A 举行，线上链接已附在日历邀请中。",
        _body_html("日历邀请", "", [
            "<h1>项目同步会</h1>",
            "<p>时间：周一 10:00 – 11:00<br>地点：会议室 A / 线上会议</p>",
            "<p>议题：Q4 品牌视觉进度、客户反馈、下周排期。</p>",
            "<p class='muted'>接受或拒绝此邀请，请前往日历应用操作。</p>",
        ], "Studio North 日历"),
    ), {"\\Seen"}, "notice")

    put(work, _msg(
        "Cloudflare", "billing@cloudflare.com", "linjian@studio-north.com",
        "发票 #INV-20481 · Pro 计划 9 月", now - 86400 * 4 - 3600,
        "您的 Cloudflare Pro 计划 9 月发票已生成，金额 $25.00，已从 Mastercard •••• 7710 扣款。",
        _body_html("Cloudflare · 发票", "", [
            "<h1>发票 #INV-20481</h1>",
            "<p>感谢您使用 Cloudflare。本期账单明细如下：</p>",
            "<table cellpadding='8' cellspacing='0' width='100%' style='border:1px solid #e8e2d4;border-radius:10px;font-size:14px'>"
            "<tr><td>Pro 计划 · studio-north.com</td><td align='right'>$25.00</td></tr>"
            "<tr><td><strong>合计</strong></td><td align='right'><strong>$25.00</strong></td></tr></table>",
            "<p>付款方式：Mastercard •••• 7710。PDF 发票见附件。</p>",
        ], "Cloudflare, Inc. · 101 Townsend St, San Francisco"),
        attachments=[("Cloudflare_INV-20481.pdf", "application/pdf", _pdf([
            "Cloudflare Invoice INV-20481", "Pro Plan - September 2026", "",
            "Amount: USD 25.00", "Paid with Mastercard **** 7710",
        ]))],
    ), {"\\Seen"}, "bill")

    put(work, _msg(
        "陈可 · 法务", "chenke@studio-north.com", "linjian@studio-north.com",
        "合同修订稿请确认（附件）", now - 86400 - 3600 * 4,
        "林间，客户法务回了修订稿，主要改动了第 4 条交付节点和第 7 条知识产权归属。请重点看这两处，周三前给我反馈即可。",
        _body_html("法务 · 合同修订", "", [
            "<h1>合同修订稿请确认</h1>",
            "<p>林间：</p>",
            "<p>客户法务回了修订稿，主要改动了两个地方：</p>",
            "<ul><li><strong>第 4 条 交付节点：</strong>将最终交付日从 12 月 12 日顺延至 12 月 19 日；</li><li><strong>第 7 条 知识产权归属：</strong>增加了「项目结束后源文件归档」的表述。</li></ul>",
            "<p>其余条款没有实质变化。请重点看这两处，周三前给我反馈即可。</p>",
            "<p>—— 陈可</p>",
        ], "Studio North 法务部"),
        attachments=[("合作合同_修订稿_v3.docx", "application/vnd.openxmlformats-officedocument.wordprocessingml.document", b"PK\x03\x04 demo docx")],
    ), set(), "important")

    put(work, _msg(
        "Figma", "hello@figma.com", "linjian@studio-north.com",
        "Config 2026 早鸟票最后 48 小时", now - 86400 * 2 - 3600 * 6,
        "Config 2026 早鸟票即将结束。和全球设计伙伴一起，探索从想法到产品的下一种方式。",
        _body_html("Figma · Config 2026", "", [
            "<h1>Config 2026，早鸟票最后 48 小时</h1>",
            "<p>和全球设计伙伴一起，探索从想法到产品的下一种方式。今年我们准备了 40+ 场工作坊与 6 条主题轨道。</p>",
            "<p><a class='btn' href='https://example.com/figma/config'>锁定早鸟票</a></p>",
            "<p class='muted'>早鸟票售完即止，团队票可享额外 8 折。</p>",
        ], "Figma, Inc. · 760 Market St, San Francisco"),
        headers={"List-Unsubscribe": "<https://example.com/unsub/figma>"},
    ), set(), "promo")

    put(work, _msg(
        "Linear", "notifications@linear.app", "linjian@studio-north.com",
        "周岚 在「品牌官网改版」中 @ 了你", now - 3600 * 3,
        "周岚：@林间 首页首屏的动效方案我放到文档第 3 节了，麻烦你确认一下节奏，今天下班前需要同步给开发。",
        _body_html("Linear · 提及通知", "", [
            "<h1>周岚 在「品牌官网改版」中 @ 了你</h1>",
            "<blockquote style='margin:0 0 16px;padding:12px 16px;background:#f7f4ec;border-left:3px solid #3b6ea8;border-radius:0 8px 8px 0'>"
            "@林间 首页首屏的动效方案我放到文档第 3 节了，麻烦你确认一下节奏，今天下班前需要同步给开发。</blockquote>",
            "<p>议题：STU-284 · 首页动效节奏确认</p>",
            "<p><a class='btn' href='https://example.com/linear/issue'>在 Linear 中查看</a></p>",
        ], "Linear · 为高效团队打造"),
    ), {"\\Seen"}, "social")

    put(gmail, _msg(
        "Notion", "team@mail.notion.so", "linjian.work@gmail.com",
        "你的每周工作区摘要", now - 86400 * 6 - 3600,
        "本周你的工作区新增了 12 个页面，完成了 8 项任务。查看本周摘要。",
        _body_html("Notion · 每周摘要", "", [
            "<h1>本周工作区摘要</h1>",
            "<p>本周你新增了 12 个页面，完成了 8 项任务，还有 3 项任务即将到期。</p>",
            "<ul><li>「阅读笔记」新增 5 篇</li><li>「旅行计划 · 京都」更新了 2 个数据库条目</li></ul>",
            "<p><a class='btn' href='https://example.com/notion/weekly'>查看完整摘要</a></p>",
        ], "Notion Labs, Inc."),
        headers={"List-Unsubscribe": "<https://example.com/unsub/notion>"},
    ), {"\\Seen"}, "notice")

    put(qq, _msg(
        "国家地理中文网", "newsletter@ngchina.example", "482910336@qq.com",
        "秋日限定：沿着北纬 30 度看候鸟", now - 86400 * 8,
        "每年秋天，数百万只候鸟沿着海岸线南迁。本期带你去看四个最佳观鸟地。",
        _body_html("国家地理 · 每周精选", "", [
            "<h1>沿着北纬 30 度看候鸟</h1>",
            "<p>每年秋天，数百万只候鸟沿着海岸线南迁。本期带你去看四个最佳观鸟地：崇明东滩、盐城条子泥、杭州湾湿地与鄱阳湖。</p>",
            "<img src='https://picsum.photos/seed/xmail-birds/720/300' alt='湿地候鸟' width='600' height='250' style='border-radius:12px;display:block;margin:6px 0 18px'>",
            "<p><a class='btn' href='https://example.com/ng/birds'>阅读全文</a></p>",
        ], "国家地理中文网 · 探索世界"),
        headers={"List-Unsubscribe": "<https://example.com/unsub/ng>"},
    ), {"\\Seen"}, "promo")

    # ---------------- 其他文件夹示例 ----------------
    put(gmail, _msg(
        "林间", "linjian.work@gmail.com", "suhe@example.com",
        "Re: 周末的展览，一起去吗？", now - 3600 * 20,
        "苏禾：\n\n周六下午三点可以，美术馆门口见。看完去江边那家面包店。\n\n林间",
        _body_html("已发送 · 周末计划", "", [
            "<h1>Re: 周末的展览，一起去吗？</h1>",
            "<p>苏禾：</p><p>周六下午三点可以，美术馆门口见。看完去江边那家面包店。</p><p>—— 林间</p>",
        ], "发自我的 X-Mail"),
    ), {"\\Seen"}, "sent", folder="已发送", role="sent")

    put(gmail, _msg(
        "Apple", "no-reply@apple.com", "linjian.work@gmail.com",
        "您的 Apple ID 登录通知", now - 86400 * 5,
        "您的 Apple ID 刚刚在一台新的 Mac 上登录。如非本人操作请立即修改密码。",
        _body_html("Apple · 账户通知", "", [
            "<h1>新的登录</h1><p>您的 Apple ID 刚刚在一台新的 Mac 上登录。</p>",
            "<p class='muted'>如非本人操作，请立即在设备设置中修改密码。</p>",
        ], "Apple · 隐私承诺"),
    ), {"\\Seen"}, "notice", folder="归档", role="archive")

    put(qq, _msg(
        "幸运抽奖", "promo@unknown-mail.example", "482910336@qq.com",
        "恭喜您获得 100 元话费！立即领取", now - 86400 * 3,
        "点击链接立即领取 100 元话费，仅限今日。",
        headers={"List-Unsubscribe": "<https://example.com/unsub/spam>"},
    ), set(), "promo", folder="垃圾邮件", role="junk")

    put(work, _msg(
        "旧版报价单", "sales@old-vendor.example", "linjian@studio-north.com",
        "已作废的报价单", now - 86400 * 12,
        "附件为旧版报价单，已作废，请以最新版本为准。",
    ), {"\\Seen"}, "notice", folder="已删除", role="trash")

    put(work, _msg(
        "周岚", "zhoulan@studio-north.com", "linjian@studio-north.com",
        "官网改版 · 首屏动效评审结论", now - 3600 * 6,
        "评审通过了 A 方案，节奏调整为 240ms，请按此更新设计稿。",
        _body_html("项目 · 官网改版", "", [
            "<h1>首屏动效评审结论</h1>",
            "<p>评审通过了 A 方案，节奏调整为 240ms，请按此更新设计稿。</p>",
        ], "Studio North 设计组"),
    ), {"\\Seen"}, "important", folder="官网改版", role="custom")

    return True
