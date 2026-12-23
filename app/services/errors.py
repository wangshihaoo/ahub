"""Typed errors raised by external integrations."""

from __future__ import annotations


class AppServiceError(RuntimeError):
    """Base error with an HTTP-friendly status code."""

    def __init__(self, message: str, *, status_code: int = 500, code: str = "service_error"):
        super().__init__(message)
        self.message = message
        self.status_code = status_code
        self.code = code


class ServiceNotConfigured(AppServiceError):
    def __init__(self, message: str):
        super().__init__(message, status_code=503, code="not_configured")


class UpstreamServiceError(AppServiceError):
    def __init__(self, message: str, *, status_code: int = 502, code: str = "upstream_error"):
        super().__init__(message, status_code=status_code, code=code)


class ValidationError(AppServiceError):
    def __init__(self, message: str):
        super().__init__(message, status_code=400, code="validation_error")


class NotFoundError(AppServiceError):
    def __init__(self, message: str):
        super().__init__(message, status_code=404, code="not_found")
