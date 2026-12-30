"""Command line interface for the ezorder LINE Pay tools."""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from .client import EzorderError
from .service import DEFAULT_POSID, EzorderService


def _print(data: Any) -> None:
    print(json.dumps(data, ensure_ascii=False, indent=2, default=str))


def _load_spec(path: str) -> dict[str, Any]:
    text = sys.stdin.read() if path == "-" else Path(path).read_text(encoding="utf-8")
    spec = json.loads(text)
    if not isinstance(spec, dict):
        raise ValueError("spec 必須是 JSON object")
    return spec


def _merge_spec_args(spec: dict[str, Any], args: argparse.Namespace) -> dict[str, Any]:
    customer = spec.get("customer") if isinstance(spec.get("customer"), dict) else {}
    kwargs = {
        "posid": args.posid or spec.get("posid") or DEFAULT_POSID,
        "items": spec.get("items"),
        "pickup_type": args.pickup_type
        if args.pickup_type is not None
        else spec.get("pickup_type", 1),
        "pickup_date": args.pickup_date
        if args.pickup_date is not None
        else spec.get("pickup_date"),
        "pickup_time": args.pickup_time
        if args.pickup_time is not None
        else spec.get("pickup_time"),
        "phone": args.phone
        if args.phone is not None
        else (spec.get("phone") or customer.get("phone")),
        "name": args.name
        if args.name is not None
        else (spec.get("name") or customer.get("name")),
        "table_no": args.table_no
        if args.table_no is not None
        else spec.get("table_no"),
        "soy": args.soy if args.soy is not None else spec.get("soy"),
        "spice": args.spice if args.spice is not None else spec.get("spice"),
        "memo": args.memo if args.memo is not None else spec.get("memo"),
        "mobile_vat": args.mobile_vat
        if args.mobile_vat is not None
        else spec.get("mobile_vat"),
        "company_vat": args.company_vat
        if args.company_vat is not None
        else spec.get("company_vat"),
    }
    return kwargs


def _add_order_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("spec", help="order spec JSON path (or - for stdin)")
    parser.add_argument("--posid", help="門市 posid（預設 0321）")
    parser.add_argument("--pickup-type", type=int)
    parser.add_argument("--pickup-date")
    parser.add_argument("--pickup-time")
    parser.add_argument("--phone")
    parser.add_argument("--name")
    parser.add_argument("--table-no")
    parser.add_argument("--soy", type=int)
    parser.add_argument("--spice", type=int)
    parser.add_argument("--memo")
    parser.add_argument("--mobile-vat")
    parser.add_argument("--company-vat")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ezorder",
        description="八方點 ezorder LINE Pay 自動點餐工具（查菜單/試算/建單/付款連結）",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("store", help="門市資訊與營業狀態")
    p.add_argument("--posid", default=DEFAULT_POSID)

    p = sub.add_parser("menu", help="查菜單")
    p.add_argument("--posid", default=DEFAULT_POSID)
    p.add_argument("--search", "-s")
    p.add_argument("--category")
    p.add_argument("--limit", type=int, default=40)
    p.add_argument("--offset", type=int, default=0)

    p = sub.add_parser("product", help="產品選項（必選/選填）")
    p.add_argument("prod_id")
    p.add_argument("--posid", default=DEFAULT_POSID)

    p = sub.add_parser("slots", help="可取餐時段")
    p.add_argument("--posid", default=DEFAULT_POSID)
    p.add_argument("--pickup-type", type=int, default=1)
    p.add_argument("--date")

    p = sub.add_parser("quote", help="試算訂單（不建單）")
    _add_order_args(p)

    p = sub.add_parser("create", help="建立真實訂單並取得 LINE Pay 付款連結")
    _add_order_args(p)
    p.add_argument(
        "--confirm",
        action="store_true",
        help="確認建立真實訂單（沒有這個旗標只會印出試算）",
    )

    p = sub.add_parser("request-link", help="對既有訂單重新取得 LINE Pay 付款連結")
    p.add_argument("order_id")
    p.add_argument("--posid")
    p.add_argument("--store-id")

    p = sub.add_parser("confirm", help="確認 LINE Pay 付款並取得取餐號")
    p.add_argument("order_id")
    p.add_argument("--posid")
    p.add_argument("--store-id")

    p = sub.add_parser("status", help="查詢訂單狀態")
    p.add_argument("order_id")
    p.add_argument("--wait", type=float, default=0, help="輪詢秒數")
    p.add_argument("--interval", type=float, default=5)

    sub.add_parser("orders", help="列出本機記錄建立的訂單")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    service = EzorderService()
    try:
        if args.command == "store":
            _print(service.get_store_info(args.posid))
        elif args.command == "menu":
            _print(
                service.search_menu(
                    args.posid,
                    query=args.search,
                    category=args.category,
                    limit=args.limit,
                    offset=args.offset,
                )
            )
        elif args.command == "product":
            _print(service.get_product_options(args.prod_id, args.posid))
        elif args.command == "slots":
            _print(
                service.get_slots(
                    args.posid, pickup_type=args.pickup_type, date=args.date
                )
            )
        elif args.command == "quote":
            spec = _load_spec(args.spec)
            quote = service.quote_cart(**_merge_spec_args(spec, args))
            _print(quote)
        elif args.command == "create":
            spec = _load_spec(args.spec)
            kwargs = _merge_spec_args(spec, args)
            if not args.confirm:
                quote = service.quote_cart(**kwargs)
                quote.pop("payload", None)
                _print(
                    {
                        "dry_run": True,
                        "message": "尚未建立訂單。確認明細後再加上 --confirm 才會建立真實訂單。",
                        **quote,
                    }
                )
                return 2
            _print(service.create_linepay_order(**kwargs, confirm=True))
        elif args.command == "request-link":
            _print(
                service.request_linepay(
                    args.order_id, posid=args.posid, store_id=args.store_id
                )
            )
        elif args.command == "confirm":
            _print(
                service.confirm_linepay_order(
                    args.order_id, posid=args.posid, store_id=args.store_id
                )
            )
        elif args.command == "status":
            deadline = time.monotonic() + max(0.0, args.wait)
            while True:
                result = service.check_order_status(args.order_id)
                if result["confirmed"] or time.monotonic() >= deadline:
                    _print(result)
                    return 0 if result["confirmed"] else 1
                time.sleep(max(1.0, args.interval))
        elif args.command == "orders":
            _print(service.state.list())
        else:
            parser.print_help()
            return 1
    except (ValueError, EzorderError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
