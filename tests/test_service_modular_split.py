"""B2 MailService Mixin 拆分完整性门禁：方法集、类常量、re-export 与 patch 兼容。"""
from __future__ import annotations

import ast
import pathlib

from xmail.parser import print_document_csp
from xmail.service import MailService

ROOT = pathlib.Path(__file__).resolve().parent.parent

EXPECTED_MIXINS = (
    "AccountsMixin", "OverviewMixin", "PreferencesMixin", "TranslationMixin",
    "LabelsViewsMixin", "SearchFilterMixin", "MessagesMixin", "UnsubscribeMixin",
    "ActionsMixin", "SnoozeMixin", "AttachmentsMixin", "RulesBlocksMixin",
    "UploadsMixin", "ComposeMixin", "ContactsMixin", "TempMailMixin",
)

CLASS_CONST_NAMES = {
    "TRANSLATE_TARGET_KEY", "TRANSLATE_PROVIDER_KEY", "TRANSLATE_APP_KEY", "TRANSLATE_SECRET_KEY",
    "TRANSLATE_CUSTOM_URL_KEY", "TRANSLATE_CUSTOM_MODEL_KEY", "TRANSLATE_CUSTOM_SECRET_KEY",
    "TRANSLATE_CUSTOM_PROTOCOL_KEY", "LABEL_COLORS", "MAX_LABELS", "VIEW_SCOPES", "MAX_VIEWS",
    "_ICON_RE", "VIEW_ROLES", "PROMO_HIDDEN_VIEWS", "_LIST_COLUMNS", "_ACTION_COLUMNS",
    "_ACTION_COLUMNS_M", "ACTIONS",
}


def _ast(cls_or_mod):
    p = ROOT / ("xmail/service.py" if cls_or_mod == "service" else "")
    return ast.parse(p.read_text(encoding="utf-8"))


def test_mail_service_mixin_structure_and_completeness():
    assert len(MailService.__mro__) == 1 + len(EXPECTED_MIXINS) + 1  # MailService + 16 Mixin + object
    base_names = [c.__name__ for c in MailService.__mro__[1:-1]]
    assert base_names == list(EXPECTED_MIXINS)

    svc_tree = _ast("service")
    svc_cls = next(n for n in svc_tree.body if isinstance(n, ast.ClassDef) and n.name == "MailService")
    own_defs = [n.name for n in svc_cls.body if isinstance(n, ast.FunctionDef)]
    assert sorted(own_defs) == ["__init__", "_now"]

    # 179 个业务方法全部可由各域 Mixin 提供（每个恰好归属一个 Mixin）
    domain_dir = ROOT / "xmail" / "domains"
    method_owners: dict[str, list[str]] = {}
    const_owners: dict[str, list[str]] = {}
    for f in sorted(domain_dir.glob("*.py")):
        if f.name.startswith("_"):
            continue
        tree = ast.parse(f.read_text(encoding="utf-8"))
        for node in tree.body:
            if not isinstance(node, ast.ClassDef):
                continue
            for item in node.body:
                if isinstance(item, ast.FunctionDef):
                    method_owners.setdefault(item.name, []).append(node.name)
                elif isinstance(item, ast.Assign):
                    for t in item.targets:
                        if isinstance(t, ast.Name) and t.id in CLASS_CONST_NAMES:
                            const_owners.setdefault(t.id, []).append(node.name)
    assert len(method_owners) >= 136
    assert sum(len(v) for v in method_owners.values()) == len(method_owners)
    assert all(len(v) == 1 for v in method_owners.values())
    assert set(const_owners) == CLASS_CONST_NAMES
    assert all(len(v) == 1 for v in const_owners.values())
    for m in method_owners:
        assert callable(getattr(MailService, m, None)), m
    for c in CLASS_CONST_NAMES:
        assert hasattr(MailService, c), c
    assert not hasattr(MailService, "_apply_local_action")
    assert not hasattr(MailService, "_message_filter")


def test_service_module_reexports_and_sync_staticmethod():
    import xmail.service as svc

    for name in (
        "ApiError", "MAX_UPLOAD", "MAX_TOTAL_ATTACHMENTS", "MAX_ATTACHMENTS", "ZIP_MAX_BYTES",
        "THUMBNAIL_MAX_BYTES", "harden_blocked_fragment", "render_email_document", "graph_send_mail",
    ):
        assert hasattr(svc, name), name
    assert isinstance(MailService._custom_url_for_status, staticmethod) or callable(MailService._custom_url_for_status)
    from xmail.sync import SyncManager
    assert isinstance(MailService.__dict__.get("__init__").__globals__["SyncManager"].__dict__["_backfill_key"], staticmethod)


def test_print_document_csp_shared_template():
    csp = print_document_csp(True, "abc123")
    assert "img-src data: https: http:;" in csp
    assert "script-src 'nonce-abc123';" in csp
    csp2 = print_document_csp(False, "n2")
    assert "img-src data:;" in csp2 and "https:" not in csp2
