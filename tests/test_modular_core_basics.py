"""B1 地基整理：模块导出兼容、JobRunner 重名保护与图标扩展点。"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent


def test_service_reexports_basics(tmp_path):
    import xmail.errors as errors_mod
    import xmail.limits as limits_mod
    from xmail.patch_compat import svc_global
    from xmail.service import ApiError, MailService

    assert ApiError is errors_mod.ApiError
    assert MailService is not None
    import xmail.service as svc_mod

    assert svc_mod.MAX_UPLOAD == limits_mod.MAX_UPLOAD
    err = ApiError("bad", 422, "invalid")
    assert (err.message, err.status, err.code) == ("bad", 422, "invalid")
    assert svc_global("ZIP_MAX_BYTES", -1) == svc_mod.ZIP_MAX_BYTES
    orig = svc_mod.ZIP_MAX_BYTES
    svc_mod.ZIP_MAX_BYTES = 12345
    try:
        assert svc_global("ZIP_MAX_BYTES", -1) == 12345
    finally:
        svc_mod.ZIP_MAX_BYTES = orig
    assert svc_global("NO_SUCH_NAME", 77) == 77
    assert svc_global("MAX_UPLOAD", -1) == limits_mod.MAX_UPLOAD
    assert tmp_path is not None


def test_job_runner_register_duplicate_protection(tmp_path):
    from xmail.db import Database
    from xmail.worker import JobRunner

    db = Database(tmp_path / "jobs.db")
    runner = JobRunner(db, clock=lambda: 1000)

    def h1(job):
        return None

    def h2(job):
        return None

    runner.register("demo", h1)
    runner.register("demo", h1)  # 同一 handler 幂等
    assert runner._handlers["demo"] is h1
    with pytest.raises(ValueError):
        runner.register("demo", h2)
    assert runner._handlers["demo"] is h1
    runner.register("demo", h2, replace=True)
    assert runner._handlers["demo"] is h2
    db.close()


@pytest.mark.skipif(shutil.which("node") is None, reason="node 不可用")
def test_icons_register_and_identity():
    script = r"""
const fs = require('fs'), vm = require('vm');
const src = fs.readFileSync('xmail/static/icons.js', 'utf8');
const ctx = { window: {} };
vm.createContext(ctx);
vm.runInContext(src, ctx);
const fnBefore = ctx.window.xmIcon;
if (!fnBefore.has('inbox')) throw new Error('has inbox failed');
if (fnBefore.has('no-such-icon')) throw new Error('unexpected has');
if (fnBefore.register('custom-bolt', '<path d="M1 1"/>') !== true) throw new Error('register failed');
if (!fnBefore.has('custom-bolt')) throw new Error('has after register failed');
if (!fnBefore('custom-bolt', 'cls').includes('<path d="M1 1"/>')) throw new Error('render custom failed');
if (ctx.window.XM.registerIcon !== fnBefore.register) throw new Error('XM.registerIcon mismatch');
// 模拟 core.js 随后执行 window.XM = window.XM || {}
vm.runInContext('window.XM = window.XM || {};', ctx);
if (ctx.window.XM.registerIcon !== fnBefore.register) throw new Error('XM lost after ||=');
console.log(JSON.stringify({ ok: true, sameRef: fnBefore === ctx.window.xmIcon }));
"""
    out = subprocess.run(
        [shutil.which("node"), "-e", script],
        cwd=ROOT, capture_output=True, text=True, timeout=30, check=True,
    )
    data = json.loads(out.stdout.strip())
    assert data == {"ok": True, "sameRef": True}
