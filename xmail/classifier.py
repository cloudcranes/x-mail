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
    r"优惠|促销|折扣|特惠|限时|上新|活动|领取|红包|代金券|优惠券|秒杀|抢购|会员日|满减|包邮|抽奖|邀请有礼|"
    r"退订|unsubscribe|coupon|\bsale\b|discount|\boffer\b|\bdeal\b|newsletter|webinar|promotion|save\s+\d+%|free\s+trial|limited\s+time",
    re.I,
)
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
    # 只取正文前 3000 字判断，避免长邮件尾部退订文案干扰
    sample = (subject + "\n" + body)[:4000]
    code = extract_code(subject, body[:4000])
    if _CODE_WORDS.search(sample):
        return "code", code
    if _BILL.search(sample):
        return "bill", ""
    if _SOCIAL.search(sample) and not _PROMO.search(sample):
        return "social", ""
    has_bulk = bool(
        headers.get("list-unsubscribe")
        or headers.get("list-id")
        or headers.get("precedence", "").lower() in ("bulk", "list", "junk")
    )
    promo_hits = len(_PROMO.findall(sample))
    if promo_hits >= 1 and (has_bulk or promo_hits >= 2 or _PROMO.search(subject)):
        if not _TRANSACTIONAL.search(sample):
            return "promo", ""
    if has_bulk and not _TRANSACTIONAL.search(sample):
        return "promo", ""
    if _NOTICE.search(sample):
        return "notice", ""
    return "important", ""
