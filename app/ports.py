from typing import Protocol

from app.models import AccessRequest, ChangeRequest


class CyberArkPort(Protocol):
    def get_request(self, request_id: str) -> AccessRequest: ...
    def list_pending(self) -> list[AccessRequest]: ...
    def approve(self, request_id: str, comment: str) -> None: ...
    def reject(self, request_id: str, comment: str) -> None: ...


class ChangeRequestPort(Protocol):
    def get(self, cr_id: str) -> ChangeRequest | None:
        """Trả None nếu CR không tồn tại."""
