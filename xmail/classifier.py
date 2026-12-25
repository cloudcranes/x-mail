"""邮件启发式分类与验证码提取。"""
from __future__ import annotations

import re

CATEGORIES = ["important", "code", "bill", "notice", "promo", "social"]
CATEGORY_LABELS = {
    "important": "重要",
    "code": "验证码",
    "bill": "账单",
    "notice": "通知",
    "promo": "推广",
    "social": "社交",
    "sent": "已发送",
}

_CODE_WORDS = re.compile(
    r"验证码|校验码|动态码|安全码|确认码|登录码|激活码|verification\s*code|verify\s+(?:your\s+)?(?:email|account|identity)|"
    r"security\s*code|one[\s-]*time\s*(?:code|passcode|pin)|passcode|\botp\b|\b2fa\b|sign[\s-]*in\s*code|login\s*code|confirmation\s*code",
    re.I,
)
_CODE_NEAR = re.compile(
    r"(?:验证码|校验码|动态码|安全码|确认码|登录码|激活码|verification\s*code|security\s*code|one[\s-]*time\s*(?:code|passcode|pin)|passcode|\botp\b|\b2fa\b|sign[\s-]*in\s*code|login\s*code|confirmation\s*code)"
    r"[^A-Za-z0-9]{0,16}([A-Za-z0-9]{4,8})\b",
    re.I,
)
_CODE_GENERIC = re.compile(r"(?<![A-Za-z0-9])([A-Za-z0-9]{4,8})(?![A-Za-z0-9])")

_BILL = re.compile(
    r"账单|发票|订单|支付|付款|退款|扣款|收款|收据|银行|信用卡|还款|消费|交易|余额|对账|电子发票|报销|"
    r"invoice|receipt|\border\b|payment|refund|billing|statement|transaction|bank|credit\s*card|payout|charged",
    re.I,
)
_PROMO = re.compile(
    r"优惠|促销|折扣|特惠|(?<!无)限时(?!间)|(?<![马线加赶])上新(?!闻|增)|红包|代金券|优惠券|秒杀|抢购|会员日|满减|包邮|抽奖|邀请有礼|大促|"
    r"免费试用|免费体验|立即试用|立即体验|免费[^，。！!\n]{0,12}(?:会员|试用|体验|领取)|"
    r"\b(?:coupon|discount|promotion|promo|voucher)\b|"
    r"save\s+\d+%|free\s+trial|limited\s+time|black\s+friday|cyber\s+monday|last\s+chance|"
    r"(?:\$\s*\d+(?:\.\d+)?|\d+\s*%)\s*off\b",
    re.I,
)
# 仅主题出现的弱推广词，需要配合群发信号才算推广
_PROMO_SUBJECT = re.compile(r"\b(?:offer|deal|sale|gift)\b", re.I)
# 群发邮件中常见的营销发件人；纯 noreply 地址不按本地部分判断，避免误伤服务通知
_MARKETING_LOCAL = re.compile(
    r"(?:^|[._+-])(?:news|newsletters?\d*|marketing|promo|promotions?|offers?|updates?|announcements?|events?|hello|products?|community)(?:[._+-]|$)",
    re.I,
)
_MARKETING_DOMAIN_LABELS = {"news", "newsletter", "newsletters", "marketing", "promo", "mkt", "email"}
_SOCIAL = re.compile(
    r"评论|回复了你|关注了你|点赞|提到了你|好友|邀请你|私信|@你|"
    r"commented|replied to|followed you|mentioned you|liked your|connection request|new message from|sent you a message",
    re.I,
)
_NOTICE = re.compile(
    r"通知|公告|维护|更新|升级|安全提醒|登录提醒|异地登录|账号|系统|告警|状态|"
    r"maintenance|\balert\b|notification|\breminder\b|security alert|new login|new sign-in|account update|scheduled",
    re.I,
)
_TRANSACTIONAL = re.compile(
    r"订单|支付|付款|退款|扣款|发票|收据|验证码|验证|安全码|"
    r"order|payment|refund|invoice|receipt|verification|security code|password reset",
    re.I,
)


def extract_code(subject: str, body: str) -> str:
    text = (subject or "") + "\n" + (body or "")
    if not _CODE_WORDS.search(text):
        return ""
    for source in (subject or "", body or ""):
        for m in _CODE_NEAR.finditer(source):
            cand = m.group(1).strip()
            if not any(c.isdigit() for c in cand):
                continue
            if cand.isalpha():
                continue
            # 排除年份、日期片段
            if re.fullmatch(r"(?:19|20)\d{2}", cand):
                continue
            return cand.upper() if any(c.isalpha() for c in cand) else cand
    # 关键词附近没匹配到：找独立的 6 位数字，再退到 4-8 位数字
    for pat in (r"(?<!\d)(\d{6})(?!\d)", r"(?<!\d)(\d{4,8})(?!\d)"):
        m = re.search(pat, body or "")
        if m and not re.fullmatch(r"(?:19|20)\d{2}", m.group(1)):
            return m.group(1)
    return ""


def _marketing_sender(sender_email: str) -> bool:
    local, sep, domain = (sender_email or "").rpartition("@")
    if not sep:
        return False
    low_local = local.lower()
    if "noreply" not in low_local and "no-reply" not in low_local and _MARKETING_LOCAL.search(low_local):
        return True
    labels = domain.strip(".").lower().split(".")
    return any(label in _MARKETING_DOMAIN_LABELS for label in labels[:-2])


def classify(
    subject: str,
    body_text: str,
    sender_email: str = "",
    sender_name: str = "",
    headers: dict[str, str] | None = None,
) -> tuple[str, str]:
    """返回 (category, code)。"""
    headers = headers or {}
    subject = subject or ""
    body = body_text or ""
    # 只取正文前 4000 字判断，避免长邮件尾部退订文案干扰
    sample = (subject + "\n" + body)[:4000]
    code = extract_code(subject, body[:4000])
    if _CODE_WORDS.search(sample):
        return "code", code
    if _BILL.search(sample):
        return "bill", ""
    has_bulk = bool(
        headers.get("list-unsubscribe")
        or headers.get("list-id")
        or headers.get("precedence", "").lower() in ("bulk", "list", "junk")
    )
    promo_hits = len(_PROMO.findall(sample))
    subject_promo = bool(_PROMO.search(subject) or _PROMO_SUBJECT.search(subject))
    promo = (subject_promo and has_bulk) or (
        promo_hits >= 1 and (has_bulk or promo_hits >= 2 or subject_promo)
    )
    transactional = bool(_TRANSACTIONAL.search(sample))
    # 退订链接/群发头本身不是推广信号；账单、交易与验证码优先于推广
    if promo and not transactional:
        return "promo", ""
    if _SOCIAL.search(sample):
        return "social", ""
    if _NOTICE.search(sample):
        return "notice", ""
    # 群发营销发件人兜底识别（如产品更新、活动通讯），服务通知类发件人不受影响
    if has_bulk and not transactional and _marketing_sender(sender_email):
        return "promo", ""
    return "important", ""
