"""翻译平台（provider）与接口协议（protocol）进程内注册表。

注册时同步写入 ``xmail.translate`` 的 ``PROVIDER_LABELS`` / ``CUSTOM_PROTOCOLS`` /
``_ENDPOINT_SUFFIXES``，使原有的 ``normalize_provider`` / ``provider_label`` /
``normalize_custom_protocol`` / ``custom_protocol_options`` 等函数自动识别新项。

约定（回调签名）：
- ``entry_builder(svc, include_app_id: bool) -> dict``：单个 provider 状态字典（至少含 configured/has_key/from_env）。
- ``saver(svc, data: dict, protocol: str, current_protocol: str) -> None``：保存凭据，校验失败抛 ``ApiError``。
- ``client_factory(svc, target_lang: str) -> translator``：provider 级客户端工厂（需有 translate/usage_chars/usage_requests）。
- ``ProtocolSpec.client_factory(svc, url, key, model, target_lang, protocol) -> translator``：
  自选平台按 protocol 构造客户端的工厂（provider ``client_factory`` 未自定义时生效）。
- ``quota_fn(config) -> int``：月度字符额度基准。
- ``top_status(svc, include_app_id) -> dict``（或 dict）：附加到 ``translation_status()`` 顶层、不覆盖保留键的额外字段。
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
import re
from typing import Any, Callable

_ID_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,31}$")
BUILTIN_PROVIDER_IDS = ("baidu", "custom")
BUILTIN_PROTOCOL_IDS = ("openai", "anthropic")


@dataclass(frozen=True)
class FieldSpec:
    name: str
    label: str
    input_type: str = "text"
    dom_id: str = ""
    clear_dom_id: str = ""
    required: bool = False
    placeholder: str = ""
    env_flag: str = ""
    env_var: str = ""
    dead_env_flag: str = ""

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        if not data["dom_id"]:
            data["dom_id"] = f"translation-ext-{data['name']}"
        return data


@dataclass(frozen=True)
class ProtocolSpec:
    id: str
    label: str
    client_factory: Callable[..., Any] | None = None
    endpoint_suffix: str = ""


@dataclass(frozen=True)
class ProviderSpec:
    id: str
    label: str
    help: str = ""
    section_title: str = ""
    fields: tuple[FieldSpec, ...] | list[FieldSpec] = field(default_factory=tuple)
    has_protocol_select: bool = False
    cache_hash_extra: bool = True
    entry_builder: Callable[..., dict[str, Any]] | None = None
    saver: Callable[..., None] | None = None
    client_factory: Callable[..., Any] | None = None
    quota_fn: Callable[..., int] | None = None
    top_status: Callable[..., dict[str, Any]] | dict[str, Any] | None = None

    def to_schema(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "label": self.label,
            "help": self.help,
            "section_title": self.section_title or self.label,
            "has_protocol_select": bool(self.has_protocol_select),
            "fields": [
                (f if isinstance(f, FieldSpec) else FieldSpec(**f)).to_dict()
                for f in self.fields
            ],
        }


_PROTOCOLS: dict[str, ProtocolSpec] = {}
_PROVIDERS: dict[str, ProviderSpec] = {}


def _check_id(value: str, kind: str) -> str:
    code = str(value or "").strip().lower()
    if not _ID_RE.fullmatch(code):
        raise ValueError(f"非法{kind}标识: {value!r}")
    return code


def register_protocol(spec: ProtocolSpec, *, replace: bool = False) -> ProtocolSpec:
    from . import translate as _t

    code = _check_id(spec.id, "翻译协议")
    if code in _PROTOCOLS and not replace:
        raise ValueError(f"翻译协议已注册: {code}")
    normalized = ProtocolSpec(
        id=code,
        label=str(spec.label or code),
        client_factory=spec.client_factory,
        endpoint_suffix=str(spec.endpoint_suffix or ""),
    )
    _PROTOCOLS[code] = normalized
    _t.CUSTOM_PROTOCOLS[code] = normalized.label
    if normalized.endpoint_suffix:
        _t._ENDPOINT_SUFFIXES[code] = normalized.endpoint_suffix
    return normalized


def unregister_protocol(pid: str) -> bool:
    from . import translate as _t

    code = str(pid or "").strip().lower()
    if code in BUILTIN_PROTOCOL_IDS:
        raise ValueError(f"内置翻译协议不可注销: {code}")
    existed = code in _PROTOCOLS
    _PROTOCOLS.pop(code, None)
    _t.CUSTOM_PROTOCOLS.pop(code, None)
    _t._ENDPOINT_SUFFIXES.pop(code, None)
    return existed


def register_provider(spec: ProviderSpec, *, replace: bool = False) -> ProviderSpec:
    from . import translate as _t

    code = _check_id(spec.id, "翻译平台")
    if code in _PROVIDERS and not replace:
        raise ValueError(f"翻译平台已注册: {code}")
    normalized = ProviderSpec(
        id=code,
        label=str(spec.label or code),
        help=str(spec.help or ""),
        section_title=str(spec.section_title or ""),
        fields=tuple(
            f if isinstance(f, FieldSpec) else FieldSpec(**f) for f in (spec.fields or ())
        ),
        has_protocol_select=bool(spec.has_protocol_select),
        cache_hash_extra=bool(spec.cache_hash_extra),
        entry_builder=spec.entry_builder,
        saver=spec.saver,
        client_factory=spec.client_factory,
        quota_fn=spec.quota_fn,
        top_status=spec.top_status,
    )
    _PROVIDERS[code] = normalized
    _t.PROVIDER_LABELS[code] = normalized.label
    return normalized


def unregister_provider(pid: str) -> bool:
    from . import translate as _t

    code = str(pid or "").strip().lower()
    if code in BUILTIN_PROVIDER_IDS:
        raise ValueError(f"内置翻译平台不可注销: {code}")
    existed = code in _PROVIDERS
    _PROVIDERS.pop(code, None)
    _t.PROVIDER_LABELS.pop(code, None)
    return existed


def get_provider(pid: Any) -> ProviderSpec | None:
    return _PROVIDERS.get(str(pid or "").strip().lower())


def get_protocol(pid: Any) -> ProtocolSpec | None:
    return _PROTOCOLS.get(str(pid or "").strip().lower())


def provider_ids() -> list[str]:
    return list(_PROVIDERS.keys())


def protocol_ids() -> list[str]:
    return list(_PROTOCOLS.keys())


def schemas() -> list[dict[str, Any]]:
    return [spec.to_schema() for spec in _PROVIDERS.values()]
