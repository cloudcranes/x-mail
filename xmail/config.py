"""运行配置：读取 .env 与环境变量。"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BAIDU_MONTHLY_QUOTA = 50000


def load_dotenv(path: Path) -> None:
    """极简 .env 读取；已存在的环境变量优先。"""
    if not path.is_file():
        return
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key:
            os.environ.setdefault(key, value)


def _int_env(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, "") or default)
    except ValueError:
        return default


def _bool_env(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() not in ("0", "false", "no", "off", "")


def is_loopback(host: str) -> bool:
    return host in ("127.0.0.1", "localhost", "::1")


@dataclass
class Config:
    data_dir: Path
    host: str = "127.0.0.1"
    port: int = 8790
    password: str = ""
    master_key: str = ""
    public_url: str = ""
    sync_interval: int = 300
    sync_reconcile_interval: int = 900
    sync_workers: int = 3
    initial_sync: int = 80
    demo: bool = False
    sync_on_start: bool = True
    idle_enabled: bool = True
    google_client_id: str = ""
    google_client_secret: str = ""
    microsoft_client_id: str = ""
    microsoft_client_secret: str = ""
    baidu_app_id: str = ""
    baidu_key: str = ""
    baidu_monthly_quota: int = DEFAULT_BAIDU_MONTHLY_QUOTA
    translate_provider: str = ""
    translate_protocol: str = ""
    translate_api_url: str = ""
    translate_api_key: str = ""
    translate_model: str = ""
    translate_monthly_quota: int = 0
    root: Path = ROOT
    features_disabled: str = ""
    tempmail_api_base: str = ""
    tempmail_password: str = ""

    @property
    def auth_required(self) -> bool:
        return bool(self.password)

    def translation_monthly_quota(self, provider: str = "baidu") -> int:
        key = str(provider or "").strip().lower()
        if key == "custom":
            try:
                value = int(self.translate_monthly_quota)
            except (TypeError, ValueError):
                return 0
            return max(0, value)
        if key not in ("", "baidu"):
            from . import translate_registry as _reg

            spec = _reg.get_provider(key)
            if spec is not None and spec.quota_fn is not None:
                try:
                    return max(0, int(spec.quota_fn(self)))
                except (TypeError, ValueError):
                    return 0
            try:
                value = int(self.translate_monthly_quota)
            except (TypeError, ValueError):
                return 0
            return max(0, value)
        try:
            value = int(self.baidu_monthly_quota)
        except (TypeError, ValueError):
            return DEFAULT_BAIDU_MONTHLY_QUOTA
        return max(1, value)

    @classmethod
    def from_env(cls, root: Path | None = None) -> "Config":
        root = root or ROOT
        load_dotenv(root / ".env")
        data_raw = os.environ.get("XMAIL_DATA_DIR", "").strip()
        data_dir = Path(data_raw).expanduser() if data_raw else root / "data"
        if not data_dir.is_absolute():
            data_dir = (root / data_dir).resolve()
        host = os.environ.get("XMAIL_HOST", "127.0.0.1").strip() or "127.0.0.1"
        cfg = cls(
            data_dir=data_dir,
            host=host,
            port=_int_env("XMAIL_PORT", 8790),
            password=os.environ.get("XMAIL_PASSWORD", ""),
            master_key=os.environ.get("XMAIL_MASTER_KEY", "").strip(),
            public_url=os.environ.get("XMAIL_PUBLIC_URL", "").strip().rstrip("/"),
            sync_interval=max(30, _int_env("XMAIL_SYNC_INTERVAL", 300)),
            sync_reconcile_interval=max(60, _int_env("XMAIL_SYNC_RECONCILE_INTERVAL", 900)),
            sync_workers=max(1, min(8, _int_env("XMAIL_SYNC_WORKERS", 3))),
            initial_sync=max(10, min(500, _int_env("XMAIL_INITIAL_SYNC", 80))),
            sync_on_start=_bool_env("XMAIL_SYNC_ON_START", True),
            idle_enabled=_bool_env("XMAIL_IDLE", True),
            google_client_id=os.environ.get("XMAIL_GOOGLE_CLIENT_ID", "").strip(),
            google_client_secret=os.environ.get("XMAIL_GOOGLE_CLIENT_SECRET", "").strip(),
            microsoft_client_id=os.environ.get("XMAIL_MICROSOFT_CLIENT_ID", "").strip(),
            microsoft_client_secret=os.environ.get("XMAIL_MICROSOFT_CLIENT_SECRET", "").strip(),
            baidu_app_id=os.environ.get("XMAIL_BAIDU_APP_ID", "").strip(),
            baidu_key=os.environ.get("XMAIL_BAIDU_KEY", "").strip(),
            baidu_monthly_quota=max(1, _int_env("XMAIL_BAIDU_MONTHLY_QUOTA", DEFAULT_BAIDU_MONTHLY_QUOTA)),
            translate_provider=os.environ.get("XMAIL_TRANSLATE_PROVIDER", "").strip().lower(),
            translate_protocol=os.environ.get("XMAIL_TRANSLATE_PROTOCOL", "").strip().lower(),
            translate_api_url=os.environ.get("XMAIL_TRANSLATE_API_URL", "").strip(),
            translate_api_key=os.environ.get("XMAIL_TRANSLATE_API_KEY", "").strip(),
            translate_model=os.environ.get("XMAIL_TRANSLATE_MODEL", "").strip(),
            translate_monthly_quota=max(0, _int_env("XMAIL_TRANSLATE_MONTHLY_QUOTA", 0)),
            root=root,
            features_disabled=os.environ.get("XMAIL_FEATURES_DISABLED", "").strip(),
            tempmail_api_base=os.environ.get("XMAIL_TEMPMAIL_API_BASE", "").strip(),
            tempmail_password=os.environ.get("XMAIL_TEMPMAIL_PASSWORD", "").strip(),
        )
        from .oauth import OAUTH_META as _OAUTH_META

        for _key, _meta in _OAUTH_META.items():
            if _key in ("google", "microsoft"):
                continue
            _env_id = str(_meta.get("env_id") or f"XMAIL_{_key.upper()}_CLIENT_ID")
            _env_secret = str(_meta.get("env_secret") or f"XMAIL_{_key.upper()}_CLIENT_SECRET")
            if os.environ.get(_env_id):
                setattr(cfg, _meta["config_id_attr"], os.environ[_env_id].strip())
            if os.environ.get(_env_secret):
                setattr(cfg, _meta["config_secret_attr"], os.environ[_env_secret].strip())
        return cfg
