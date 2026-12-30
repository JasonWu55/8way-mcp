"""Tiny local JSON store for created orders (no card data, no full phone)."""

from __future__ import annotations

import json
import os
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

DEFAULT_STATE_FILE = Path.home() / ".ezorder" / "state.json"


def state_path() -> Path:
    override = os.environ.get("EZORDER_STATE_FILE")
    return Path(override).expanduser() if override else DEFAULT_STATE_FILE


class OrderState:
    def __init__(self, path: Path | None = None) -> None:
        self.path = path or state_path()

    def _load(self) -> dict[str, Any]:
        if not self.path.exists():
            return {"orders": {}}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return {"orders": {}}
        if not isinstance(data, dict):
            return {"orders": {}}
        if not isinstance(data.get("orders"), dict):
            data["orders"] = {}
        return data

    def _save(self, data: dict[str, Any]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(
            dir=str(self.path.parent), prefix=".state-", suffix=".json"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=2)
            os.chmod(tmp, 0o600)
            os.replace(tmp, self.path)
        finally:
            if os.path.exists(tmp):
                os.unlink(tmp)

    def get_or_create_user_id(self) -> str:
        """Guest user id sent to ezorder.

        The website generates a UUID v4 per browser and sends it as ``userId``
        on every order. Sending ``null`` caused ``api/order/add2`` to return
        HTTP 500, so we keep a stable UUID per local installation.
        """
        override = os.environ.get("EZORDER_USER_ID", "").strip()
        if override:
            return override
        data = self._load()
        user_id = data.get("userId")
        if not isinstance(user_id, str) or len(user_id.strip()) < 8:
            user_id = str(uuid.uuid4())
            data["userId"] = user_id
            self._save(data)
        return user_id

    def get(self, order_id: str) -> dict[str, Any] | None:
        return self._load()["orders"].get(str(order_id))

    def upsert(self, order_id: str, **fields: Any) -> dict[str, Any]:
        data = self._load()
        record = data["orders"].get(str(order_id), {})
        record.update(fields)
        record["orderId"] = str(order_id)
        record["updatedAt"] = datetime.now(timezone.utc).isoformat()
        data["orders"][str(order_id)] = record
        self._save(data)
        return record

    def list(self) -> list[dict[str, Any]]:
        orders = self._load()["orders"]
        return sorted(
            orders.values(),
            key=lambda item: item.get("updatedAt", ""),
            reverse=True,
        )
