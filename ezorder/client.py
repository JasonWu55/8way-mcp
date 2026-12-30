"""Low level HTTP client for ezorder.8way.com.tw.

The site is protected by Akamai and rejects ordinary Python/requests TLS
fingerprints. curl_cffi with browser impersonation is required.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urljoin

from curl_cffi import requests as curl_requests

DEFAULT_BASE_URL = "https://ezorder.8way.com.tw/"


class EzorderError(Exception):
    """Base error."""


class EzorderNetworkError(EzorderError):
    """Network / timeout / TLS level error."""


class EzorderAPIError(EzorderError):
    """The API returned an error payload or non-2xx response."""

    def __init__(
        self,
        message: str,
        *,
        code: Any = None,
        http_status: int | None = None,
        payload: Any = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.code = code
        self.http_status = http_status
        self.payload = payload


class EzorderClient:
    def __init__(
        self,
        base_url: str = DEFAULT_BASE_URL,
        *,
        timeout: float = 25.0,
        impersonate: str = "chrome",
    ) -> None:
        self.base_url = base_url.rstrip("/") + "/"
        self.timeout = timeout
        self.session = curl_requests.Session(impersonate=impersonate)
        self.session.headers.update(
            {
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "zh-TW,zh;q=0.9,en;q=0.8",
                "Origin": self.base_url.rstrip("/"),
                "Referer": self.base_url,
            }
        )

    def _request(
        self,
        method: str,
        path: str,
        json_body: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        url = urljoin(self.base_url, path.lstrip("/"))
        try:
            resp = self.session.request(
                method,
                url,
                json=json_body,
                timeout=self.timeout,
            )
        except Exception as exc:  # curl_cffi raises various request errors
            raise EzorderNetworkError(f"{method} {path} failed: {exc}") from exc

        text = resp.text
        try:
            payload = resp.json()
        except Exception:
            payload = None

        if isinstance(payload, dict):
            code = payload.get("code")
            # Standard ezorder envelope uses code=0 for success. Some payment
            # endpoints return the result object directly without a code.
            if code is not None and code not in (0, "0"):
                message = (
                    payload.get("message")
                    or payload.get("msg")
                    or f"API error code {code}"
                )
                raise EzorderAPIError(
                    str(message),
                    code=code,
                    http_status=resp.status_code,
                    payload=payload,
                )
            if resp.status_code >= 400:
                raise EzorderAPIError(
                    str(payload.get("message") or f"HTTP {resp.status_code}"),
                    code=code,
                    http_status=resp.status_code,
                    payload=payload,
                )
            return payload

        snippet = " ".join(text.split())[:400]
        raise EzorderAPIError(
            f"{method} {path} returned non-JSON response (HTTP {resp.status_code})"
            + (f": {snippet}" if snippet else ""),
            http_status=resp.status_code,
            payload=text[:1000],
        )

    # ---- read endpoints -------------------------------------------------
    def get_store_by_posid(self, posid: str) -> dict[str, Any]:
        payload = self._request("GET", f"api/store/listBy/{posid}")
        data = payload.get("data") or []
        if not isinstance(data, list) or not data:
            raise EzorderAPIError(
                f"找不到門市 posid={posid}", payload=payload
            )
        # The site pops the last element of the list.
        return data[-1]

    def get_menu(self, store_id: str) -> dict[str, Any]:
        payload = self._request("GET", f"api/storeMenu/menu/{store_id}")
        data = payload.get("data")
        if not isinstance(data, dict):
            raise EzorderAPIError("菜單回應格式異常", payload=payload)
        return data

    def get_product_value_add(
        self, store_id: str, prod_id: str
    ) -> list[list[dict[str, Any]]]:
        payload = self._request(
            "GET", f"api/storeMenu/productValueAdd/{store_id}/{prod_id}"
        )
        data = payload.get("data") or []
        if isinstance(data, dict):
            data = list(data.values())
        if not isinstance(data, list):
            raise EzorderAPIError("加值選項回應格式異常", payload=payload)
        return data

    def get_cooking_time(self, store_id: str) -> Any:
        payload = self._request(
            "GET", f"api/store/currentCookingTime/{store_id}"
        )
        data = payload.get("data") or {}
        return data.get("cookingTime")

    def get_time_options(
        self, store_id: str, pickup_type: int
    ) -> list[dict[str, Any]]:
        payload = self._request(
            "GET", f"api/store/timeOptions/{store_id}/{pickup_type}"
        )
        data = payload.get("data") or []
        if not isinstance(data, list):
            raise EzorderAPIError("取餐時段回應格式異常", payload=payload)
        return data

    def get_discount(self, products: list[dict[str, Any]]) -> Any:
        payload = self._request(
            "POST",
            "api/order/discount",
            {"products": products},
        )
        data = payload.get("data") or {}
        return data.get("discount", 0)

    def get_order_status(self, order_id: str) -> dict[str, Any]:
        return self._request("GET", f"api/order/status/{order_id}")

    # ---- write endpoints ------------------------------------------------
    def add_order(self, store_id: str, order_body: dict[str, Any]) -> dict[str, Any]:
        return self._request("POST", f"api/order/add2/{store_id}", order_body)

    def linepay_request(
        self,
        *,
        store_id: str,
        order_id: str,
        confirm_url: str,
        cancel_url: str,
    ) -> dict[str, Any]:
        body = {
            "type": "REQUEST",
            "storeId": store_id,
            "orderId": order_id,
            "confirmUrl": confirm_url,
            "cancelUrl": cancel_url,
        }
        return self._request("POST", "payment/linepay3", body)

    def linepay_confirm(self, *, store_id: str, order_id: str) -> dict[str, Any]:
        body = {
            "type": "CONFIRM",
            "storeId": store_id,
            "orderId": order_id,
        }
        return self._request("POST", "payment/linepay3", body)
