"""MCP (stdio) server exposing ezorder + LINE Pay tools to Hermes Agent."""

from __future__ import annotations

import asyncio
import json
import logging
import sys
from typing import Any

from mcp.server.fastmcp import FastMCP

from .service import DEFAULT_POSID, EzorderService

logger = logging.getLogger("ezorder.mcp")


def _json(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2, default=str)


def create_mcp_server(service: EzorderService | None = None) -> FastMCP:
    svc = service or EzorderService()
    mcp = FastMCP(
        "ezorder-linepay",
        instructions=(
            "八方雲集 ezorder (ezorder.8way.com.tw) 點餐 + LINE Pay 付款 MCP。"
            "預設門市 posid=0321（新莊中誠店，storeId=2420020）。"
            "標準流程："
            "1) 用 get_store_info 確認門市/付款方式，search_menu 找產品；"
            "2) 用 get_product_options 看必選/選填選項（required=true 必選）；"
            "3) 用 get_pickup_slots 取得可預約日期/時間；"
            "4) 用 quote_cart 組出明細、折扣、總價、取餐時間與缺少欄位；"
            "5) 把品項、選項、總價、取餐時間完整告訴使用者並取得明確確認；"
            "6) 才呼叫 create_linepay_order(confirm=true) 建立真實訂單並取得 LINE Pay 付款連結；"
            "7) 把 payment_url_web（手機可用 payment_url_app）傳給使用者，提醒連結有時效；"
            "8) 使用者付款後，若官網 callback 未完成，呼叫 confirm_linepay_order 取得取餐號，"
            "或用 check_order_status 查詢。"
            "重要：create_linepay_order 會建立真實訂單，未確認前絕不可呼叫；"
            "不支援外送；不處理信用卡卡號（LINE Pay 付款驗證由使用者在 LINE Pay 完成）；"
            "未付款訂單可能留在門市端，請提醒使用者儘快付款。"
        ),
    )

    @mcp.tool()
    def get_store_info(posid: str = DEFAULT_POSID) -> str:
        """取得門市資訊：店名、地址、電話、營業狀態、可取餐方式、付款方式（含是否支援 LINE Pay）、預估製作時間。posid 是網址上的門市代碼，預設 0321（新莊中誠店）。"""
        return _json(svc.get_store_info(posid))

    @mcp.tool()
    def search_menu(
        query: str | None = None,
        category: str | None = None,
        limit: int = 40,
        offset: int = 0,
        posid: str = DEFAULT_POSID,
    ) -> str:
        """搜尋菜單（唯讀）。query 可用空格分隔多個關鍵字，會比對品名/產品代碼/分類/描述；category 可篩選分類；回傳 prod_id、價格、是否有必選選項、是否需選醬料包、是否支援分裝備註。"""
        return _json(
            svc.search_menu(
                posid, query=query, category=category, limit=limit, offset=offset
            )
        )

    @mcp.tool()
    def get_product_options(prod_id: str, posid: str = DEFAULT_POSID) -> str:
        """取得某產品的選項群組（唯讀）。每個 group 最多選一個 value_id；required=true 的群組必選（例如套餐主食/配菜/飲料）。訂購時在 items[].options 傳 {"群組編號":"value_id"} 或 [{"group":0,"value_id":"..."}]。"""
        return _json(svc.get_product_options(prod_id, posid))

    @mcp.tool()
    def get_pickup_slots(
        pickup_type: int = 1,
        date: str | None = None,
        posid: str = DEFAULT_POSID,
    ) -> str:
        """取得可預約取餐日期與時段（唯讀）。pickup_type: 1=外帶自取（預設），2=外送（本工具暫不支援下單外送）。date 可用 YYYY/MM/DD 或 YYYY-MM-DD 篩選。回傳每天 slots 的 time（如 "18:30"）與 value。"""
        return _json(svc.get_slots(posid, pickup_type=pickup_type, date=date))

    @mcp.tool()
    def quote_cart(
        items: list[dict[str, Any]],
        pickup_type: int = 1,
        pickup_date: str | None = None,
        pickup_time: str | None = None,
        phone: str | None = None,
        name: str | None = None,
        table_no: str | None = None,
        soy: int | None = None,
        spice: int | None = None,
        memo: str | None = None,
        mobile_vat: str | None = None,
        company_vat: str | None = None,
        posid: str = DEFAULT_POSID,
    ) -> str:
        """試算訂單（唯讀、不建單、不付款）。items 範例：[{"prod_id":"PS00000001","amount":10,"options":{}}]；有必選選項的產品 options 需填 {"0":"value_id","1":"value_id"}。pickup_type: 1=外帶自取（需 phone 09xxxxxxxx、pickup_date、pickup_time "HH:MM"），0=內用（需 table_no，不需時間），2=外送（不支援）。若品項含 isSause（醬料包）產品，必須明確傳 soy 與 spice（0-10，0 表示不醬/不辣）。回傳明細、折扣、應付總額、取餐時段、缺少欄位 missing；ready_to_order=true 才可進入建單。"""
        quote = svc.quote_cart(
            posid=posid,
            items=items,
            pickup_type=pickup_type,
            pickup_date=pickup_date,
            pickup_time=pickup_time,
            phone=phone,
            name=name,
            table_no=table_no,
            soy=soy,
            spice=spice,
            memo=memo,
            mobile_vat=mobile_vat,
            company_vat=company_vat,
            pay_type="LINEPAY",
            require_complete=False,
        )
        quote.pop("payload", None)
        return _json(quote)

    @mcp.tool()
    def create_linepay_order(
        items: list[dict[str, Any]],
        pickup_date: str,
        pickup_time: str,
        phone: str,
        confirm: bool = False,
        name: str | None = None,
        pickup_type: int = 1,
        table_no: str | None = None,
        soy: int | None = None,
        spice: int | None = None,
        memo: str | None = None,
        mobile_vat: str | None = None,
        company_vat: str | None = None,
        posid: str = DEFAULT_POSID,
    ) -> str:
        """【會建立真實訂單】建立八方雲集外帶自取（或內用）訂單並向 LINE Pay 取得付款連結。呼叫前必須先用 quote_cart 並取得使用者明確確認品項、選項、總價、取餐時間，然後傳 confirm=true；confirm 非 true 會拒絕。回傳 order_id、payment_url_web、payment_url_app、total_payable。請把付款連結傳給使用者（手機優先 payment_url_web，或用 payment_url_app），提醒連結有時效、需在 LINE Pay 內完成驗證付款；此工具不處理卡號。付款完成後用 confirm_linepay_order 或 check_order_status 取得取餐號。"""
        return _json(
            svc.create_linepay_order(
                items=items,
                pickup_date=pickup_date,
                pickup_time=pickup_time,
                phone=phone,
                confirm=confirm,
                name=name,
                pickup_type=pickup_type,
                table_no=table_no,
                soy=soy,
                spice=spice,
                memo=memo,
                mobile_vat=mobile_vat,
                company_vat=company_vat,
                posid=posid,
            )
        )

    @mcp.tool()
    def request_linepay_link(
        order_id: str,
        posid: str | None = None,
        store_id: str | None = None,
    ) -> str:
        """對已建立但尚未取得付款連結（或連結過期）的訂單，重新呼叫 LINE Pay 取得付款網址。不建立新訂單。"""
        return _json(
            svc.request_linepay(order_id, posid=posid, store_id=store_id)
        )

    @mcp.tool()
    def confirm_linepay_order(
        order_id: str,
        posid: str | None = None,
        store_id: str | None = None,
    ) -> str:
        """使用者完成 LINE Pay 付款後呼叫，向八方後端 CONFIRM 付款並取得取餐號 pickup_no / pos_order_id。若官網導回確認頁已自動確認，這裡也可能回傳相同結果或錯誤；可先用 check_order_status 查詢。"""
        return _json(
            svc.confirm_linepay_order(order_id, posid=posid, store_id=store_id)
        )

    @mcp.tool()
    def check_order_status(order_id: str) -> str:
        """查詢訂單狀態與取餐號（唯讀）。若有 pickup_no / pos_order_id 表示已確認；若尚無資料，代表可能尚未付款或官網尚未完成 CONFIRM，可再呼叫 confirm_linepay_order。"""
        return _json(svc.check_order_status(order_id))

    @mcp.tool()
    def list_local_orders(limit: int = 10) -> str:
        """列出本機工具建立過的訂單紀錄（order_id、門市、金額、取餐時間、付款連結、狀態、取餐號）；不含手機全號與卡號。"""
        return _json(svc.state.list()[: max(1, int(limit))])

    return mcp


def main() -> None:
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    server = create_mcp_server()
    asyncio.run(server.run_stdio_async())


if __name__ == "__main__":
    main()
