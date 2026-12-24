"""凭据静态加密：AES-256-GCM，主密钥保存在数据目录 master.key。"""
from __future__ import annotations

import base64
import os
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_PREFIX = "v1:"


def _b64e(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii")


def _b64d(text: str) -> bytes:
    return base64.urlsafe_b64decode(text.encode("ascii"))


class Crypto:
    def __init__(self, data_dir: Path, master_key: str = ""):
        data_dir.mkdir(parents=True, exist_ok=True)
        key_file = data_dir / "master.key"
        if master_key:
            try:
                key = _b64d(master_key.strip())
            except Exception as exc:  # noqa: BLE001
                raise ValueError("XMAIL_MASTER_KEY 必须是 32 字节密钥的 urlsafe base64") from exc
            if len(key) != 32:
                raise ValueError("XMAIL_MASTER_KEY 必须是 32 字节密钥的 urlsafe base64")
        elif key_file.is_file():
            key = _b64d(key_file.read_text(encoding="ascii").strip())
            if len(key) != 32:
                raise ValueError(f"{key_file} 内容无效，应为 32 字节密钥的 urlsafe base64")
        else:
            key = os.urandom(32)
            key_file.write_text(_b64e(key), encoding="ascii")
            try:
                os.chmod(key_file, 0o600)
            except OSError:
                pass
        self._aead = AESGCM(key)

    def encrypt(self, plaintext: str) -> str:
        if not plaintext:
            return ""
        nonce = os.urandom(12)
        ct = self._aead.encrypt(nonce, plaintext.encode("utf-8"), None)
        return _PREFIX + _b64e(nonce + ct)

    def decrypt(self, token: str) -> str:
        if not token:
            return ""
        if not token.startswith(_PREFIX):
            raise ValueError("凭据格式无效")
        raw = _b64d(token[len(_PREFIX):])
        if len(raw) < 13:
            raise ValueError("凭据数据损坏")
        try:
            pt = self._aead.decrypt(raw[:12], raw[12:], None)
        except Exception as exc:  # noqa: BLE001
            raise ValueError("凭据解密失败：主密钥可能已更换") from exc
        return pt.decode("utf-8")
