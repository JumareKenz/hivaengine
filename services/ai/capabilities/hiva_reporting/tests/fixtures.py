from typing import Any

from hiva_reporting.upstream import ExportUpstream, UpstreamStatusError


class FakeUpstream(ExportUpstream):
    def __init__(self, content: bytes = b"%PDF-fake", error: Exception | None = None):
        super().__init__("http://fake-upstream:0")
        self._content = content
        self._error = error
        self.calls: list[dict[str, Any]] = []

    async def export_pdf(self, **kwargs: Any) -> bytes:
        self.calls.append({"kind": "pdf", **kwargs})
        if self._error is not None:
            raise self._error
        return self._content

    async def export_pptx(self, **kwargs: Any) -> bytes:
        self.calls.append({"kind": "pptx", **kwargs})
        if self._error is not None:
            raise self._error
        return self._content

    async def export_docx(self, **kwargs: Any) -> bytes:
        self.calls.append({"kind": "docx", **kwargs})
        if self._error is not None:
            raise self._error
        return self._content

    async def probe_health(self) -> tuple[bool, str]:
        return True, "fake upstream"


def status_error(code: int) -> UpstreamStatusError:
    return UpstreamStatusError(code, "synthetic upstream error body")
