"""业务服务层：账户、邮件查询、操作、发信、附件。

MailService 由 xmail/domains/ 下的 16 个业务域 Mixin 组合而成，共享同一 self。
模块级符号（ApiError、MAX_UPLOAD、THUMBNAIL_MAX_BYTES 等）在此 re-export 以兼容既有引用与 monkeypatch。
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

from . import imap_client, net_guard, query as querymod, render_cache, smtp_client, translate as translate_mod  # noqa: F401
from .classifier import CATEGORIES, CATEGORY_LABELS  # noqa: F401
from .config import Config
from .crypto import Crypto
from .db import Database
from .domains.accounts import AccountsMixin
from .domains.actions import ActionsMixin
from .domains.attachments import AttachmentsMixin
from .domains.compose import ComposeMixin
from .domains.contacts import ContactsMixin
from .domains.labels_views import LabelsViewsMixin
from .domains.messages import MessagesMixin
from .domains.overview import OverviewMixin
from .domains.preferences import PreferencesMixin
from .domains.rules_blocks import RulesBlocksMixin
from .domains.search_filter import SearchFilterMixin
from .domains.snooze import SnoozeMixin
from .domains.temp_mail import TempMailMixin
from .domains.translation import TranslationMixin
from .domains.unsubscribe import UnsubscribeMixin
from .domains.uploads import UploadsMixin
from .domains._shared import (  # noqa: F401
    COLOR_RE, CTYPE_RE, EMAIL_RE, TRANSLATION_UTC_OFFSET, _parse_tz, _translation_day, log,
)
from .errors import ApiError  # noqa: F401
from .events import EventBus
from .imap_client import MailError, describe_error  # noqa: F401
from .limits import (  # noqa: F401
    MAX_ATTACHMENTS, MAX_TOTAL_ATTACHMENTS, MAX_UPLOAD, ZIP_MAX_BYTES,
)
from .meta import message_meta  # noqa: F401
from .oauth import (  # noqa: F401
    PROVIDERS as OAUTH_PROVIDERS, GraphError, OAuthError, OAuthManager, graph_send_mail,
)
from .parser import (  # noqa: F401
    ATTACHMENT_KINDS, THUMBNAIL_MAX_BYTES, can_thumbnail, extract_attachment,
    extract_attachments, force_img_no_referrer, harden_blocked_fragment, print_document_csp,
    remote_resource_count, render_email_document, sanitize_email_html, sniff_inline_image,
    strip_html, text_to_html,
)
from .providers import ACCOUNT_COLORS, PROVIDERS, detect_provider, provider_public  # noqa: F401
from .rules import RuleEngine, RuleNotFound  # noqa: F401
from .search import SearchIndex
from .store import _remove_raw, delete_message_rows, ingest_message, raw_abs  # noqa: F401
from .sync import SyncManager
from .worker import (  # noqa: F401
    JobRunner, cancel_job, cancel_jobs, enqueue as enqueue_job, enqueue_many as enqueue_jobs,
)

class MailService(
    AccountsMixin, OverviewMixin, PreferencesMixin, TranslationMixin, LabelsViewsMixin,
    SearchFilterMixin, MessagesMixin, UnsubscribeMixin, ActionsMixin, SnoozeMixin,
    AttachmentsMixin, RulesBlocksMixin, UploadsMixin, ComposeMixin, ContactsMixin,
    TempMailMixin,
):
    def __init__(self, config: Config):
        self.config = config
        self.data_dir = Path(config.data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "mail").mkdir(exist_ok=True)
        (self.data_dir / "uploads").mkdir(exist_ok=True)
        self.db = Database(self.data_dir / "xmail.db")
        self.crypto = Crypto(self.data_dir, config.master_key)
        self.oauth = OAuthManager(self.db, self.crypto, config)
        self.events = EventBus()
        self.rules = RuleEngine(self.db, self._action_auth)
        self.sync = SyncManager(self.db, self.crypto, self.oauth, self.data_dir, config)
        self.sync.rules = self.rules
        self.sync.events = self.events
        self.clock = time.time
        self.worker = JobRunner(self.db, clock=self._now)
        self.worker.register("snooze", self._handle_snooze_due)
        self.search = SearchIndex(self.db, clock=self._now)
        self._unsub_hits: dict[str, list[float]] = {}
        self._unsub_lock = threading.Lock()
        self.net_resolver = None
        self.net_connector = None
        self.translate_sleep = time.sleep
        self.translate_interval = 0.15
        self._contacts_lock = threading.Lock()
        self._contacts_cache: tuple[float, list[dict[str, Any]]] | None = None
        self.cleanup_uploads()

    def _now(self) -> int:
        try:
            return int(self.clock())
        except Exception:  # noqa: BLE001
            return int(time.time())
