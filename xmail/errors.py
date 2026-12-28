"""业务异常类型（供 service、domains、router、server 共用，避免循环依赖）。"""
from __future__ import annotations


class ApiError(Exception):
    def __init__(self, message: str, status: int = 400, code: str = ""):
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
