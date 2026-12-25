"""Message-ID / References 归一化，供入库与迁移共用。"""
from __future__ import annotations

KIND_MESSAGE_ID = 0
KIND_REFERENCE = 1
MAX_REFS = 30


def normalize_ref(value: str) -> str:
    return (value or "").strip().lower()


def own_message_ref(message_id: str) -> str:
    return normalize_ref(message_id)


def reference_tokens(refs: str = "", in_reply_to: str = "") -> list[str]:
    """按空白切分、小写、去重，保持原有 resolve_thread_key 的匹配语义。"""
    out: list[str] = []
    seen: set[str] = set()
    for token in f"{refs or ''} {in_reply_to or ''}".split():
        low = normalize_ref(token)
        if low and low not in seen:
            seen.add(low)
            out.append(low)
            if len(out) >= MAX_REFS:
                break
    return out


def rows_for_message(
    account_id: int, msg_id: int, message_id: str, refs: str = "", in_reply_to: str = "",
) -> list[tuple[int, int, str, int]]:
    rows: list[tuple[int, int, str, int]] = []
    own = own_message_ref(message_id)
    if own:
        rows.append((int(account_id), KIND_MESSAGE_ID, own, int(msg_id)))
    for token in reference_tokens(refs, in_reply_to):
        rows.append((int(account_id), KIND_REFERENCE, token, int(msg_id)))
    return rows
