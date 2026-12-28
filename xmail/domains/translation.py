"""业务域 Mixin：TranslationMixin（由 xmail.service.MailService 组合继承）。"""
from __future__ import annotations

import hashlib

from .. import translate as translate_mod
from .. import translate_registry as tr_registry
from ..errors import ApiError
from ..parser import strip_html, text_to_html
from ..patch_compat import svc_global
from ._shared import _translation_day
from typing import Any

from ..parser import harden_blocked_fragment as _DEFAULT_harden_blocked_fragment
from ..parser import render_email_document as _DEFAULT_render_email_document


class TranslationMixin:
    TRANSLATE_TARGET_KEY = "translate_target_lang"
    TRANSLATE_PROVIDER_KEY = "translate_provider"
    TRANSLATE_APP_KEY = "translate.baidu.app_id"
    TRANSLATE_SECRET_KEY = "translate.baidu.key_enc"
    TRANSLATE_CUSTOM_URL_KEY = "translate.custom.url"
    TRANSLATE_CUSTOM_MODEL_KEY = "translate.custom.model"
    TRANSLATE_CUSTOM_SECRET_KEY = "translate.custom.key_enc"
    TRANSLATE_CUSTOM_PROTOCOL_KEY = "translate.custom.protocol"

    def _translation_provider_from_env(self) -> bool:
        """XMAIL_TRANSLATE_PROVIDER 仅作初始默认平台（未在设置页保存过平台选择时生效），不锁定前端切换。"""
        raw = str(getattr(self.config, "translate_provider", "") or "").strip().lower()
        return raw in translate_mod.PROVIDER_LABELS

    def _translation_provider(self) -> str:
        saved = str(self.get_preference(self.TRANSLATE_PROVIDER_KEY, "") or "").strip().lower()
        if saved in translate_mod.PROVIDER_LABELS:
            return saved
        raw = str(getattr(self.config, "translate_provider", "") or "").strip().lower()
        if raw in translate_mod.PROVIDER_LABELS:
            return raw
        return translate_mod.DEFAULT_PROVIDER

    def _baidu_translation_env_flags(self) -> tuple[bool, bool]:
        env_app = str(getattr(self.config, "baidu_app_id", "") or "").strip()
        env_key = str(getattr(self.config, "baidu_key", "") or "").strip()
        return bool(env_app), bool(env_key)

    def _custom_translation_env_flags(self) -> tuple[bool, bool, bool]:
        env_url = str(getattr(self.config, "translate_api_url", "") or "").strip()
        env_model = str(getattr(self.config, "translate_model", "") or "").strip()
        env_key = str(getattr(self.config, "translate_api_key", "") or "").strip()
        return bool(env_url), bool(env_model), bool(env_key)

    def _baidu_translation_credentials(self) -> tuple[str, str, bool]:
        env_app = str(getattr(self.config, "baidu_app_id", "") or "").strip()
        env_key = str(getattr(self.config, "baidu_key", "") or "").strip()
        app_id = env_app or str(self.db.get_meta(self.TRANSLATE_APP_KEY, "") or "").strip()
        key = env_key
        if not key:
            enc = self.db.get_meta(self.TRANSLATE_SECRET_KEY, "")
            if enc:
                try:
                    key = self.crypto.decrypt(enc)
                except ValueError:
                    key = ""
        return app_id, str(key or "").strip(), bool(env_app or env_key)

    def _custom_translation_credentials(self) -> tuple[str, str, str, bool]:
        env_url = str(getattr(self.config, "translate_api_url", "") or "").strip()
        env_model = str(getattr(self.config, "translate_model", "") or "").strip()
        env_key = str(getattr(self.config, "translate_api_key", "") or "").strip()
        url = env_url or str(self.db.get_meta(self.TRANSLATE_CUSTOM_URL_KEY, "") or "").strip()
        model = env_model or str(self.db.get_meta(self.TRANSLATE_CUSTOM_MODEL_KEY, "") or "").strip()
        if env_key:
            key = env_key
        elif env_url:
            # 接口地址由环境变量指定但未提供 XMAIL_TRANSLATE_API_KEY：
            # 不能回落到数据库里的密钥，否则会把本地保存的密钥发往 env 指定的另一个主机。
            key = ""
        else:
            key = ""
            enc = self.db.get_meta(self.TRANSLATE_CUSTOM_SECRET_KEY, "")
            if enc:
                try:
                    key = self.crypto.decrypt(enc)
                except ValueError:
                    key = ""
        return url, model, str(key or "").strip(), bool(env_url or env_model or env_key)

    def _custom_translation_protocol_from_env(self) -> bool:
        raw = str(getattr(self.config, "translate_protocol", "") or "").strip().lower()
        return raw in translate_mod.CUSTOM_PROTOCOLS

    def _custom_translation_protocol(self) -> str:
        raw = str(getattr(self.config, "translate_protocol", "") or "").strip().lower()
        if raw in translate_mod.CUSTOM_PROTOCOLS:
            return raw
        saved = str(self.get_preference(self.TRANSLATE_CUSTOM_PROTOCOL_KEY, "") or "").strip().lower()
        if saved in translate_mod.CUSTOM_PROTOCOLS:
            return saved
        return translate_mod.DEFAULT_CUSTOM_PROTOCOL

    def _translation_credentials(self) -> tuple[str, str, bool]:
        return self._baidu_translation_credentials()

    def translation_target_lang(self) -> str:
        raw = str(self.get_preference(self.TRANSLATE_TARGET_KEY, translate_mod.DEFAULT_LANGUAGE) or "")
        return translate_mod.normalize_language(raw)

    def translation_usage(self, *, provider: str | None = None, now: int | None = None) -> dict[str, Any]:
        ts = self._now() if now is None else int(now)
        active_provider = translate_mod.normalize_provider(provider or self._translation_provider())
        today = _translation_day(ts)
        month = today[:7]
        month_start = month + "-01"
        month_end = month + "-31"
        row = self.db.query_one(
            "SELECT "
            "COALESCE(SUM(chars),0) AS total_chars, "
            "COALESCE(SUM(requests),0) AS total_requests, "
            "COALESCE(SUM(CASE WHEN day=? THEN chars ELSE 0 END),0) AS today_chars, "
            "COALESCE(SUM(CASE WHEN day=? THEN requests ELSE 0 END),0) AS today_requests, "
            "COALESCE(SUM(CASE WHEN day>=? AND day<=? THEN chars ELSE 0 END),0) AS month_chars, "
            "COALESCE(SUM(CASE WHEN day>=? AND day<=? THEN requests ELSE 0 END),0) AS month_requests, "
            "COALESCE(MAX(updated_at),0) AS last_used_at "
            "FROM translation_usage WHERE provider=?",
            (today, today, month_start, month_end, month_start, month_end, active_provider),
        )
        quota = self.config.translation_monthly_quota(active_provider)
        return {
            "provider": active_provider,
            "today_chars": int(row["today_chars"]),
            "today_requests": int(row["today_requests"]),
            "month_chars": int(row["month_chars"]),
            "month_requests": int(row["month_requests"]),
            "month_quota": int(quota),
            "total_chars": int(row["total_chars"]),
            "total_requests": int(row["total_requests"]),
            "last_used_at": int(row["last_used_at"]),
            "month": month,
            "timezone": "UTC+8",
        }

    def _record_translation_usage(
        self, provider: str, chars: int, requests: int, *, now: int | None = None
    ) -> bool:
        provider = translate_mod.normalize_provider(provider)
        chars = int(chars or 0)
        requests = int(requests or 0)
        if chars <= 0 or requests <= 0:
            return False
        ts = self._now() if now is None else int(now)
        day = _translation_day(ts)
        self.db.execute(
            "INSERT INTO translation_usage(provider, day, chars, requests, updated_at) VALUES(?,?,?,?,?) "
            "ON CONFLICT(provider, day) DO UPDATE SET "
            "chars=translation_usage.chars+excluded.chars, "
            "requests=translation_usage.requests+excluded.requests, "
            "updated_at=MAX(translation_usage.updated_at, excluded.updated_at)",
            (provider, day, chars, requests, ts),
        )
        return True

    def _translation_provider_entry(self, provider: str, include_app_id: bool) -> dict[str, Any]:
        provider = translate_mod.normalize_provider(provider)
        spec = tr_registry.get_provider(provider)
        if spec is not None and spec.entry_builder is not None:
            return spec.entry_builder(self, include_app_id)
        return self._builtin_provider_entry(provider, include_app_id)

    def _builtin_provider_entry(self, provider: str, include_app_id: bool) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "id": provider,
            "label": translate_mod.provider_label(provider),
        }
        if provider == "custom":
            url, model, key, from_env = self._custom_translation_credentials()
            url_env, model_env, key_env = self._custom_translation_env_flags()
            protocol = self._custom_translation_protocol()
            shown_url, usable = self._custom_url_for_status(url, protocol)
            entry.update({
                "configured": bool(usable and model),
                "has_key": bool(key),
                "from_env": from_env,
                "base_url_from_env": url_env,
                "model_from_env": model_env,
                "key_from_env": key_env,
                "protocol": protocol,
                "protocol_label": translate_mod.custom_protocol_label(protocol),
            })
            if include_app_id:
                entry["base_url"] = shown_url
                entry["model"] = model
        else:
            app_id, key, from_env = self._baidu_translation_credentials()
            app_env, key_env = self._baidu_translation_env_flags()
            entry.update({
                "configured": bool(app_id and key),
                "has_key": bool(key),
                "from_env": from_env,
                "app_id_from_env": app_env,
                "key_from_env": key_env,
            })
            if include_app_id:
                entry["app_id"] = app_id
        return entry

    def translation_status(self, *, include_app_id: bool = True) -> dict[str, Any]:
        active = self._translation_provider()
        pids = tr_registry.provider_ids() or ["baidu", "custom"]
        providers = [
            self._translation_provider_entry(pid, include_app_id)
            for pid in pids
        ]
        active_entry = next(
            (item for item in providers if item["id"] == active), providers[0] if providers else {}
        )
        baidu_app_id, _, _ = self._baidu_translation_credentials()
        protocol = self._custom_translation_protocol()
        custom_url, custom_model, _, _ = self._custom_translation_credentials()
        shown_url, _ = self._custom_url_for_status(custom_url, protocol)
        target_lang = self.translation_target_lang()
        out: dict[str, Any] = {
            "provider": active,
            "provider_label": translate_mod.provider_label(active),
            "providers": providers,
            "provider_from_env": self._translation_provider_from_env(),
            "configured": bool(active_entry.get("configured")),
            "has_key": bool(active_entry.get("has_key")),
            "from_env": bool(active_entry.get("from_env")),
            "protocol": protocol,
            "protocol_label": translate_mod.custom_protocol_label(protocol),
            "protocols": translate_mod.custom_protocol_options(),
            "protocol_from_env": self._custom_translation_protocol_from_env(),
            "target_lang": target_lang,
            "target_label": translate_mod.language_label(target_lang),
            "languages": translate_mod.language_options(),
            "usage": self.translation_usage(provider=active),
            "schemas": tr_registry.schemas(),
        }
        if include_app_id:
            out["app_id"] = baidu_app_id
            out["base_url"] = shown_url
            out["model"] = custom_model
        reserved = frozenset(out.keys())
        for spec in tr_registry._PROVIDERS.values():
            extra = spec.top_status
            if extra is None:
                continue
            extra_dict = extra(self, include_app_id) if callable(extra) else dict(extra)
            if isinstance(extra_dict, dict):
                for key, value in extra_dict.items():
                    if key not in reserved:
                        out[key] = value
        return out

    @staticmethod
    def _custom_url_for_status(raw: str, protocol: str | None = None) -> tuple[str, bool]:
        raw = str(raw or "").strip()
        if not raw:
            return "", False
        try:
            return translate_mod.normalize_custom_endpoint(
                raw, protocol or translate_mod.DEFAULT_CUSTOM_PROTOCOL
            ), True
        except translate_mod.TranslateError:
            return raw, False

    def _convert_custom_translation_url(self, protocol: str) -> None:
        raw = str(self.db.get_meta(self.TRANSLATE_CUSTOM_URL_KEY, "") or "").strip()
        if not raw:
            return
        try:
            normalized = translate_mod.normalize_custom_endpoint(raw, protocol)
        except translate_mod.TranslateError:
            return
        self.db.set_meta(self.TRANSLATE_CUSTOM_URL_KEY, normalized)

    def _save_baidu_translation_credentials(self, data: dict[str, Any]) -> None:
        current_app, current_key, _ = self._baidu_translation_credentials()
        app_env, key_env = self._baidu_translation_env_flags()
        has_key = bool(current_key)
        clear = bool(data.get("clear_key"))
        raw_key = data.get("key")
        new_key = None if raw_key is None else str(raw_key).strip()
        if clear and new_key:
            raise ApiError("不能同时填写新密钥和清除密钥")
        app_given = "app_id" in data
        next_app = str(data.get("app_id") or "").strip() if app_given else current_app
        if len(next_app) > 128:
            raise ApiError("APPID 过长")
        if new_key is not None and len(new_key) > 256:
            raise ApiError("密钥过长")
        # 环境变量逐字段锁定：只拒绝与生效值不同的修改，同值提交与其它字段仍可保存。
        if app_env and app_given and next_app != current_app:
            raise ApiError("百度翻译 APPID 由环境变量 XMAIL_BAIDU_APP_ID 提供，不能在此修改")
        if key_env and (clear or new_key):
            raise ApiError("百度翻译密钥由环境变量 XMAIL_BAIDU_KEY 提供，不能在此修改")
        if clear:
            if app_given and not app_env:
                self.db.set_meta(self.TRANSLATE_APP_KEY, next_app)
            self.db.delete_meta(self.TRANSLATE_SECRET_KEY)
            return
        if not next_app:
            raise ApiError("请填写 APPID")
        if not new_key and not has_key:
            raise ApiError("请填写密钥")
        if app_given and not app_env:
            self.db.set_meta(self.TRANSLATE_APP_KEY, next_app)
        if new_key:
            self.db.set_meta(self.TRANSLATE_SECRET_KEY, self.crypto.encrypt(new_key))

    def _save_custom_translation_credentials(
        self, data: dict[str, Any], protocol: str | None = None
    ) -> None:
        current_url, current_model, _current_key, _ = self._custom_translation_credentials()
        url_env, model_env, key_env = self._custom_translation_env_flags()
        protocol = translate_mod.normalize_custom_protocol(protocol)
        clear = bool(data.get("clear_key"))
        raw_key = data.get("key")
        new_key = None if raw_key is None else str(raw_key).strip()
        if clear and new_key:
            raise ApiError("不能同时填写新密钥和清除密钥")
        url_given = "base_url" in data
        raw_url = data.get("base_url") if url_given else current_url
        try:
            next_url = translate_mod.normalize_custom_endpoint(str(raw_url or ""), protocol)
        except translate_mod.TranslateError as exc:
            raise ApiError(exc.message, exc.status, exc.code) from None
        model_given = "model" in data
        next_model = str((data.get("model") or "") if model_given else (current_model or "")).strip()
        if not next_model:
            raise ApiError("请填写模型名称")
        if len(next_model) > 128:
            raise ApiError("模型名称过长")
        if new_key is not None:
            if len(new_key) > 512 or any(ord(c) < 32 or ord(c) == 127 for c in new_key):
                raise ApiError("API Key 过长或包含无效字符")
            try:
                new_key.encode("latin-1")
            except UnicodeEncodeError:
                raise ApiError("API Key 包含无效字符") from None
        # 环境变量逐字段锁定：只拒绝与生效值不同的修改，同值提交与其它字段仍可保存。
        if url_env and url_given:
            try:
                env_norm = translate_mod.normalize_custom_endpoint(current_url, protocol)
            except translate_mod.TranslateError:
                env_norm = current_url
            if next_url != env_norm:
                raise ApiError("自选翻译平台接口地址由环境变量 XMAIL_TRANSLATE_API_URL 提供，不能在此修改")
        if model_env and model_given and next_model != current_model:
            raise ApiError("自选翻译平台模型由环境变量 XMAIL_TRANSLATE_MODEL 提供，不能在此修改")
        if key_env and (clear or new_key):
            raise ApiError("自选翻译平台 API Key 由环境变量 XMAIL_TRANSLATE_API_KEY 提供，不能在此修改")
        if url_env and not key_env and (clear or new_key):
            raise ApiError(
                "接口地址由环境变量 XMAIL_TRANSLATE_API_URL 提供且未设置 XMAIL_TRANSLATE_API_KEY，"
                "本地保存的 API Key 不会发送到该地址"
            )
        if url_given and not url_env:
            self.db.set_meta(self.TRANSLATE_CUSTOM_URL_KEY, next_url)
        if model_given and not model_env:
            self.db.set_meta(self.TRANSLATE_CUSTOM_MODEL_KEY, next_model)
        if clear:
            self.db.delete_meta(self.TRANSLATE_CUSTOM_SECRET_KEY)
        elif new_key:
            self.db.set_meta(self.TRANSLATE_CUSTOM_SECRET_KEY, self.crypto.encrypt(new_key))

    def save_translation_settings(self, data: dict[str, Any]) -> dict[str, Any]:
        if not isinstance(data, dict):
            raise ApiError("请求内容格式错误")
        lang: str | None = None
        if "target_lang" in data:
            raw = str(data.get("target_lang") or "").strip().lower()
            if raw not in translate_mod.LANGUAGE_LABELS:
                raise ApiError("不支持的目标语言")
            lang = raw
        current_provider = self._translation_provider()
        current_protocol = self._custom_translation_protocol()
        provider = current_provider
        protocol = current_protocol
        if "protocol" in data:
            raw_protocol = str(data.get("protocol") or "").strip().lower()
            if raw_protocol not in translate_mod.CUSTOM_PROTOCOLS:
                raise ApiError("不支持的翻译接口协议")
            if self._custom_translation_protocol_from_env() and raw_protocol != current_protocol:
                raise ApiError("翻译接口协议由环境变量 XMAIL_TRANSLATE_PROTOCOL 指定，不能在此修改")
            protocol = raw_protocol
        if "provider" in data:
            raw_provider = str(data.get("provider") or "").strip().lower()
            if raw_provider not in translate_mod.PROVIDER_LABELS:
                raise ApiError("不支持的翻译平台")
            provider = raw_provider

        spec = tr_registry.get_provider(provider)
        if spec is not None and spec.saver is not None:
            spec.saver(self, data, protocol, current_protocol)
        if "provider" in data and provider != current_provider:
            self._set_preference_raw(self.TRANSLATE_PROVIDER_KEY, provider)
        if "protocol" in data and protocol != current_protocol:
            self._set_preference_raw(self.TRANSLATE_CUSTOM_PROTOCOL_KEY, protocol)
        if lang is not None:
            self._set_preference_raw(self.TRANSLATE_TARGET_KEY, lang)
        self.events.publish("change", {"scope": "translation", "action": "settings"})
        return self.translation_status()

    def _make_translation_client(self, provider: str, target_lang: str) -> Any:
        provider = translate_mod.normalize_provider(provider)
        spec = tr_registry.get_provider(provider)
        if spec is not None and spec.client_factory is not None:
            return spec.client_factory(self, target_lang)
        if provider == "custom":
            url, model, key, _ = self._custom_translation_credentials()
            if not url or not model:
                raise ApiError(
                    "请先在「设置 → 邮件翻译」中配置自选翻译平台", 400, "translation_not_configured"
                )
            protocol = self._custom_translation_protocol()
            translator_cls = (
                translate_mod.AnthropicCompatibleTranslator
                if protocol == "anthropic"
                else translate_mod.OpenAICompatibleTranslator
            )
            try:
                return translator_cls(
                    url, key, model, target_lang,
                    resolver=self.net_resolver, connector=self.net_connector, timeout=30.0,
                    min_interval=self.translate_interval, sleep=self.translate_sleep,
                )
            except translate_mod.TranslateError as exc:
                raise ApiError(exc.message, exc.status, exc.code) from None
        app_id, key, _ = self._baidu_translation_credentials()
        if not app_id or not key:
            raise ApiError(
                "请先在「设置 → 邮件翻译」中配置百度翻译 API", 400, "translation_not_configured"
            )
        return translate_mod.BaiduTranslator(
            app_id, key, target_lang,
            resolver=self.net_resolver, connector=self.net_connector, timeout=15.0,
            min_interval=self.translate_interval, sleep=self.translate_sleep,
        )

    def _translation_result(
        self, row: Any, stored: Any, target_lang: str, *, cached: bool, theme: str = "light",
        images_loaded: bool = True,
    ) -> dict[str, Any]:
        harden_blocked_fragment = svc_global("harden_blocked_fragment", _DEFAULT_harden_blocked_fragment)
        render_email_document = svc_global("render_email_document", _DEFAULT_render_email_document)
        html_fragment = str(stored["body_html"] or "") if "body_html" in stored.keys() else ""
        if html_fragment:
            html_doc = render_email_document(
                harden_blocked_fragment(html_fragment), allow_remote=False, theme=theme
            )
            html_images = (
                render_email_document(html_fragment, allow_remote=True, theme=theme)
                if images_loaded else ""
            )
        else:
            plain_fragment = text_to_html(str(stored["body_text"] or ""))
            html_doc = render_email_document(plain_fragment, allow_remote=False, theme=theme)
            html_images = html_doc if images_loaded else ""
        provider = translate_mod.normalize_provider(stored["provider"] if "provider" in stored.keys() else "")
        out = {
            "ok": True,
            "message_id": int(row["id"]),
            "provider": provider,
            "provider_label": translate_mod.provider_label(provider),
            "target_lang": target_lang,
            "target_label": translate_mod.language_label(target_lang),
            "subject": str(stored["subject"] or ""),
            "body_text": str(stored["body_text"] or ""),
            "html": html_doc,
            "theme": theme,
            "cached": bool(cached),
            "truncated": bool(stored["truncated"]) if "truncated" in stored.keys() else False,
            "translated_at": int(stored["updated_at"] or 0),
        }
        if images_loaded:
            out["html_images"] = html_images
        return out

    def translate_message(self, message_id: int, data: Any = None) -> dict[str, Any]:
        if data is None:
            data = {}
        if not isinstance(data, dict):
            raise ApiError("请求内容格式错误")
        theme = str(data.get("theme") or "light").strip().lower()
        if theme not in ("light", "dark"):
            raise ApiError("无效的主题")
        raw_images = data.get("images")
        if raw_images is None:
            images: bool | None = None
        elif isinstance(raw_images, bool):
            images = raw_images
        else:
            images = str(raw_images).strip().lower() not in ("", "0", "false", "no")
        target_lang = self.translation_target_lang()
        if "target_lang" in data and str(data.get("target_lang") or "").strip():
            raw = str(data.get("target_lang") or "").strip().lower()
            if raw not in translate_mod.LANGUAGE_LABELS:
                raise ApiError("不支持的目标语言")
            target_lang = raw
        row = self._message_row(message_id)
        images_loaded, _ = self._image_loading(row, images)
        provider = self._translation_provider()
        translator = self._make_translation_client(provider, target_lang)
        cache_identity = str(getattr(translator, "cache_identity", "") or "")
        subject = str(row["subject"] or "")
        raw_plain = row["body_text"] or strip_html(row["body_html"] or "")
        body_source = raw_plain[:translate_mod.MAX_BODY_CHARS]
        html_source = str(row["body_html_images"] or row["body_html"] or "").strip()
        if (
            not subject.strip()
            and not body_source.strip()
            and not strip_html(html_source).strip()
        ):
            raise ApiError("这封邮件没有可翻译的内容", 400)
        hash_parts: list[str] = []
        spec = tr_registry.get_provider(provider)
        if spec is None or spec.cache_hash_extra:
            hash_parts.extend((provider, cache_identity))
        hash_parts.extend((subject, body_source, html_source))
        source_hash = hashlib.sha1(
            b"\0".join(part.encode("utf-8", "replace") for part in hash_parts)
        ).hexdigest()
        existing = self.db.query_one(
            "SELECT * FROM message_translations WHERE message_id=? AND provider=? AND target_lang=?",
            (int(row["id"]), provider, target_lang),
        )
        if (
            existing is not None
            and existing["source_hash"] == source_hash
            and (not html_source or existing["body_html"])
        ):
            return self._translation_result(
                row, existing, target_lang, cached=True, theme=theme, images_loaded=images_loaded
            )
        try:
            translated_subject = translator.translate(subject) if subject.strip() else ""
            if html_source:
                translated_html, truncated = translate_mod.translate_html(
                    translator, html_source, max_chars=translate_mod.MAX_BODY_CHARS
                )
                translated_body = strip_html(translated_html)
            else:
                translated_html = ""
                translated_body = translator.translate(body_source) if body_source.strip() else ""
                truncated = len(raw_plain) > translate_mod.MAX_BODY_CHARS
        except translate_mod.TranslateError as exc:
            raise ApiError(exc.message, exc.status, exc.code) from None
        finally:
            try:
                if self._record_translation_usage(provider, translator.usage_chars, translator.usage_requests):
                    self.events.publish("change", {"scope": "translation"})
            except Exception:  # noqa: BLE001
                pass
        now = self._now()
        self.db.execute(
            "INSERT INTO message_translations(message_id, provider, target_lang, source_hash, subject, body_text, "
            "body_html, truncated, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(message_id, provider, target_lang) DO UPDATE SET "
            "source_hash=excluded.source_hash, subject=excluded.subject, body_text=excluded.body_text, "
            "body_html=excluded.body_html, truncated=excluded.truncated, updated_at=excluded.updated_at",
            (
                int(row["id"]), provider, target_lang, source_hash, translated_subject, translated_body,
                translated_html, 1 if truncated else 0, now, now,
            ),
        )
        stored = self.db.query_one(
            "SELECT * FROM message_translations WHERE message_id=? AND provider=? AND target_lang=?",
            (int(row["id"]), provider, target_lang),
        )
        if stored is None:
            raise ApiError("译文缓存写入失败", 500)
        return self._translation_result(
            row, stored, target_lang, cached=False, theme=theme, images_loaded=images_loaded
        )


def _builtin_entry_builder(provider: str):
    def _build(svc: Any, include_app_id: bool) -> dict[str, Any]:
        return svc._builtin_provider_entry(provider, include_app_id)

    return _build


def _builtin_saver(provider: str):
    def _save(
        svc: Any, data: dict[str, Any], protocol: str, current_protocol: str
    ) -> None:
        if provider == "baidu":
            if any(k in data for k in ("app_id", "key", "clear_key")):
                svc._save_baidu_translation_credentials(data)
            return
        if any(k in data for k in ("base_url", "model", "key", "clear_key")):
            svc._save_custom_translation_credentials(data, protocol=protocol)
        elif protocol != current_protocol:
            url_env, _, _ = svc._custom_translation_env_flags()
            if not url_env:
                svc._convert_custom_translation_url(protocol)

    return _save


def _builtin_custom_client(svc: Any, target_lang: str) -> Any:
    url, model, key, _ = svc._custom_translation_credentials()
    if not url or not model:
        raise ApiError(
            "请先在「设置 → 邮件翻译」中配置自选翻译平台", 400, "translation_not_configured"
        )
    protocol = svc._custom_translation_protocol()
    pspec = tr_registry.get_protocol(protocol)
    if pspec is not None and pspec.client_factory is not None:
        try:
            return pspec.client_factory(svc, url, key, model, target_lang, protocol)
        except translate_mod.TranslateError as exc:
            raise ApiError(exc.message, exc.status, exc.code) from None
    translator_cls = (
        translate_mod.AnthropicCompatibleTranslator
        if protocol == "anthropic"
        else translate_mod.OpenAICompatibleTranslator
    )
    try:
        return translator_cls(
            url, key, model, target_lang,
            resolver=svc.net_resolver, connector=svc.net_connector, timeout=30.0,
            min_interval=svc.translate_interval, sleep=svc.translate_sleep,
        )
    except translate_mod.TranslateError as exc:
        raise ApiError(exc.message, exc.status, exc.code) from None


def _builtin_baidu_client(svc: Any, target_lang: str) -> Any:
    app_id, key, _ = svc._baidu_translation_credentials()
    if not app_id or not key:
        raise ApiError(
            "请先在「设置 → 邮件翻译」中配置百度翻译 API", 400, "translation_not_configured"
        )
    return translate_mod.BaiduTranslator(
        app_id, key, target_lang,
        resolver=svc.net_resolver, connector=svc.net_connector, timeout=15.0,
        min_interval=svc.translate_interval, sleep=svc.translate_sleep,
    )


def _builtin_top_status(svc: Any, include_app_id: bool) -> dict[str, Any]:
    return {}
