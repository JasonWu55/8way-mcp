from __future__ import annotations

import os
from pathlib import Path

import pytest

from ezorder.client import EzorderClient
from ezorder.service import (
    EzorderService,
    is_valid_business_number,
    is_valid_phone,
    normalize_date,
)
from ezorder.state import OrderState


class FakeClient:
    base_url = "https://ezorder.8way.com.tw/"

    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple, dict]] = []

    def get_store_by_posid(self, posid):
        return {
            "storeId": "2420020",
            "posid": "0321",
            "storeName": "新莊中誠店",
            "brand": "8WAY",
            "address": "新北市新莊區中港路379號",
            "phone": "02-2279-8146",
            "status": "7",
            "eInvoice": "1",
            "payTypes": ["LINEPAY", "CREDITCARD"],
            "hasDelivery": True,
            "workingTime": [
                {"weekno": str(i), "beginTime": "00:00:00", "endTime": "23:59:00", "closed": False}
                for i in range(7)
            ],
        }

    def get_cooking_time(self, store_id):
        return 20

    def get_menu(self, store_id):
        return {
            "products": [
                {
                    "prodId": "PS04000001",
                    "prodName": "酸辣湯",
                    "cateName": "湯品飲料",
                    "price": "35.00",
                    "unit": "碗",
                    "enabled": "1",
                    "valueOption": "",
                    "isSause": "0",
                    "isSplit": "0",
                    "description": "",
                },
                {
                    "prodId": "PS00000002",
                    "prodName": "韭菜鍋貼",
                    "cateName": "鍋貼水餃",
                    "price": "7.00",
                    "unit": "顆",
                    "enabled": "1",
                    "valueOption": "",
                    "isSause": "1",
                    "isSplit": "1",
                    "description": "",
                },
                {
                    "prodId": "P-COMBO",
                    "prodName": "測試套餐",
                    "cateName": "套餐",
                    "price": "100.00",
                    "unit": "份",
                    "enabled": "1",
                    "valueOption": "1,0",
                    "isSause": "0",
                    "isSplit": "0",
                    "description": "",
                },
                {
                    "prodId": "P-SOLDOUT",
                    "prodName": "售完品項",
                    "cateName": "套餐",
                    "price": "50.00",
                    "unit": "份",
                    "enabled": "2",
                    "valueOption": "",
                    "isSause": "0",
                    "isSplit": "0",
                    "description": "",
                },
            ]
        }

    def get_product_value_add(self, store_id, prod_id):
        if prod_id == "P-COMBO":
            return [
                [
                    {"valueId": "G0", "valueName": "選項A ", "price": ".00", "status": "1"},
                    {"valueId": "G0B", "valueName": "選項A2", "price": ".00", "status": "1"},
                ],
                [
                    {"valueId": "G1", "valueName": "選項B", "price": "5.00", "status": "1"},
                ],
            ]
        return []

    def get_time_options(self, store_id, pickup_type):
        return [
            {
                "date": 1798511460000,
                "timeOptions": [
                    {"name": "18:00", "value": 1798545600000},
                    {"name": "20:00", "value": 1798545600001},
                ],
                "deliveryTimeOptions": [],
            }
        ]

    def get_discount(self, products):
        return 5 if any(p["prodId"] == "PS00000002" and str(p["amount"]) == "10" for p in products) else 0

    def add_order(self, store_id, body):
        self.calls.append(("add_order", (store_id,), {"body": body}))
        return {"code": 0, "message": "success", "data": {"orderId": "TESTORDER1"}}

    def linepay_request(self, *, store_id, order_id, confirm_url, cancel_url):
        self.calls.append(
            (
                "linepay_request",
                (store_id, order_id),
                {"confirm_url": confirm_url, "cancel_url": cancel_url},
            )
        )
        return {
            "code": 0,
            "message": "success",
            "info": {
                "paymentUrl": {"web": "https://web-pay.example/x", "app": "linepay://x"},
                "transactionId": "TX-1",
            },
        }

    def linepay_confirm(self, *, store_id, order_id):
        return {"code": 0, "message": "success", "data": {"pickupNo": "A123", "posOrderId": "POS1"}}

    def get_order_status(self, order_id):
        return {"code": 0, "message": "success", "data": {"pickupNo": "A123"}}


@pytest.fixture()
def service(tmp_path: Path):
    client = FakeClient()
    state = OrderState(tmp_path / "state.json")
    svc = EzorderService(client=client, state=state)
    svc._get_time_options_raw = lambda store_id, pickup_type: client.get_time_options(store_id, pickup_type)
    return svc


def test_validators():
    assert is_valid_phone("0912345678")
    assert not is_valid_phone("091234567")
    assert normalize_date("2026-12-29") == "2026/12/29"
    assert is_valid_business_number("15779077")
    assert not is_valid_business_number("12345678")


def test_quote_no_sauce(service: EzorderService):
    quote = service.quote_cart(
        items=[{"prod_id": "PS04000001", "amount": 2}],
        pickup_date="2026/12/29",
        pickup_time="20:00",
        phone="0912345678",
        name="測試",
    )
    assert quote["ready_to_order"] is True
    assert quote["subtotal"] == 70
    assert quote["total_payable"] == 70
    assert quote["pickup"]["time"] == "20:00"
    assert quote["payload"]["pickupDate"] == "2026/12/29"
    assert quote["payload"]["pickupTime"] == 1798545600001
    assert quote["payload"]["totalPrice"] == 70
    assert quote["payload"]["memo"] == "電話:678"
    assert quote["payload"]["products"][0]["prodValues"] == ""
    assert quote["payload"]["products"][0]["amount"] == "2"
    assert quote["payload"]["payType"] == "LINEPAY"
    import re
    assert re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}",
        quote["payload"]["userId"],
    )


def test_quote_required_options_and_sparse_prod_values(service: EzorderService):
    quote = service.quote_cart(
        items=[{"prod_id": "P-COMBO", "amount": 1, "options": {"0": "G0"}}],
        pickup_date="2026/12/29",
        pickup_time="18:00",
        phone="0912345678",
    )
    item = quote["items"][0]
    assert item["prod_values"] == "G0,選項A,.00;"
    assert item["line_total"] == 100
    assert quote["payload"]["products"][0]["prodValues"] == "G0,選項A,.00;"

    quote2 = service.quote_cart(
        items=[{"prod_id": "P-COMBO", "amount": 2, "options": [{"group": 0, "value_id": "G0B"}, "G1"]}],
        pickup_date="2026/12/29",
        pickup_time="18:00",
        phone="0912345678",
    )
    item2 = quote2["items"][0]
    assert item2["unit_price"] == 105
    assert item2["line_total"] == 210
    assert item2["prod_values"] == "G0B,選項A2,.00;G1,選項B,5.00"
    assert quote2["payload"]["products"][0]["totalPrice"] == 200


def test_required_option_missing_raises(service: EzorderService):
    with pytest.raises(ValueError, match="必選選項"):
        service.quote_cart(
            items=[{"prod_id": "P-COMBO", "amount": 1}],
            pickup_date="2026/12/29",
            pickup_time="18:00",
            phone="0912345678",
        )


def test_sauce_required_and_memo(service: EzorderService):
    with pytest.raises(ValueError, match="soy"):
        service.quote_cart(
            items=[{"prod_id": "PS00000002", "amount": 10}],
            pickup_date="2026/12/29",
            pickup_time="18:00",
            phone="0912345678",
            require_complete=True,
        )

    quote = service.quote_cart(
        items=[{"prod_id": "PS00000002", "amount": 10}],
        pickup_date="2026/12/29",
        pickup_time="18:00",
        phone="0912345678",
        name="王小明",
        soy=1,
        spice=2,
        memo="分開裝",
    )
    assert quote["subtotal"] == 70
    assert quote["discount"] == 5
    assert quote["total_payable"] == 65
    assert quote["payload"]["totalPrice"] == 70  # before discount, like website
    assert quote["payload"]["memo"] == "醬:1;辣:2;電話:678;分開裝"
    assert quote["payload"]["userName"] == "王小明"


def test_sold_out_product_rejected(service: EzorderService):
    with pytest.raises(ValueError, match="未販售"):
        service.quote_cart(
            items=[{"prod_id": "P-SOLDOUT", "amount": 1}],
            pickup_date="2026/12/29",
            pickup_time="18:00",
            phone="0912345678",
        )


def test_mobile_vat_and_company_vat(service: EzorderService):
    quote = service.quote_cart(
        items=[{"prod_id": "PS04000001", "amount": 1}],
        pickup_date="2026/12/29",
        pickup_time="18:00",
        phone="0912345678",
        mobile_vat="/ABC1234",
        company_vat="15779077",
    )
    assert quote["payload"]["mobileVAT"] == "/ABC1234"
    assert quote["payload"]["companyVAT"] == "15779077"
    with pytest.raises(ValueError, match="mobile_vat"):
        service.quote_cart(
            items=[{"prod_id": "PS04000001", "amount": 1}],
            pickup_date="2026/12/29",
            pickup_time="18:00",
            phone="0912345678",
            mobile_vat="ABC",
        )


def test_create_requires_confirm(service: EzorderService):
    with pytest.raises(ValueError, match="confirm=true"):
        service.create_linepay_order(
            items=[{"prod_id": "PS04000001", "amount": 1}],
            pickup_date="2026/12/29",
            pickup_time="18:00",
            phone="0912345678",
            confirm=False,
        )
    assert service.client.calls == []


def test_create_and_confirm_linepay_flow(service: EzorderService, tmp_path: Path):
    result = service.create_linepay_order(
        items=[{"prod_id": "PS04000001", "amount": 2}],
        pickup_date="2026/12/29",
        pickup_time="18:00",
        phone="0912345678",
        name="測試",
        confirm=True,
    )
    assert result["order_id"] == "TESTORDER1"
    assert result["total_payable"] == 70
    assert result["payment_url_web"] == "https://web-pay.example/x"
    assert result["payment_url_app"] == "linepay://x"
    call_names = [c[0] for c in service.client.calls]
    assert call_names == ["add_order", "linepay_request"]
    add_body = service.client.calls[0][2]["body"]
    assert add_body["payType"] == "LINEPAY"
    assert add_body["posid"] == "0321"
    assert add_body["storeName"] == "新莊中誠店"
    assert add_body["products"][0]["prodId"] == "PS04000001"
    assert add_body["products"][0]["amount"] == "2"
    assert add_body["userId"] and add_body["userId"] != "null"
    lp_kwargs = service.client.calls[1][2]
    assert "storeId=2420020&paytype=linepay&action=confirm" in lp_kwargs["confirm_url"]
    assert "/0321?" in lp_kwargs["confirm_url"]

    saved = service.state.get("TESTORDER1")
    assert saved["status"] == "awaiting_payment"
    assert saved["totalPayable"] == 70
    assert "0912345678" not in tmp_path.joinpath("state.json").read_text(encoding="utf-8")

    confirmed = service.confirm_linepay_order("TESTORDER1")
    assert confirmed["confirmed"] is True
    assert confirmed["pickup_no"] == "A123"
    assert service.state.get("TESTORDER1")["status"] == "confirmed"

    status = service.check_order_status("TESTORDER1")
    assert status["confirmed"] is True
    assert status["pickup_no"] == "A123"


@pytest.mark.skipif(os.environ.get("EZORDER_LIVE") != "1", reason="set EZORDER_LIVE=1 for live read-only checks")
def test_live_readonly():
    svc = EzorderService()
    info = svc.get_store_info("0321")
    assert info["store_id"] == "2420020"
    assert info["linepay_available"] is True
    menu = svc.search_menu("0321", query="鍋貼", limit=5)
    assert menu["total_matched"] > 0
    assert menu["products"]
    options = svc.get_product_options("PS10000384", "0321")
    assert options["required_option_groups"] == 4
    slots = svc.get_slots("0321", pickup_type=1)
    assert slots["dates"]
    quote = svc.quote_cart(
        items=[{"prod_id": "PS04000001", "amount": 1}],
        pickup_date=slots["dates"][0]["date"],
        pickup_time=slots["dates"][0]["slots"][0]["time"],
        phone="0912345678",
        name="測試",
        require_complete=True,
    )
    assert quote["ready_to_order"] is True
    assert quote["total_payable"] == 35
