"""High level ordering helpers for ezorder (八方點) + LINE Pay.

All money is handled with Decimal. Writes only happen in
:meth:`EzorderService.create_linepay_order` (after explicit confirmation) and
in the payment confirmation / retry helpers.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timedelta
from decimal import ROUND_FLOOR, Decimal
from typing import Any
from zoneinfo import ZoneInfo

from .client import EzorderAPIError, EzorderClient, EzorderError
from .state import OrderState

TZ_TW = ZoneInfo("Asia/Taipei")
DEFAULT_POSID = "0321"
WEEKDAY_ZH = "日一二三四五六"
PICKUP_TYPE_LABEL = {0: "內用", 1: "外帶自取", 2: "外送"}

MOBILE_RE = re.compile(r"^09\d{8}$")
LANDLINE_RE = re.compile(
    r"^(?=(?:\D*\d){10}$)(?!09)(\(0\d{1,2}\)|0\d{1,2})?-?\d{3,4}-?\d{4}$"
)
MOBILE_VAT_RE = re.compile(r"^/[A-Z0-9.+-]{7}$")
TABLE_NO_RE = re.compile(r"^\d{1,2}$")

ZERO = Decimal("0")


def dec(value: Any) -> Decimal:
    if value is None or value == "":
        return ZERO
    return Decimal(str(value).strip() or "0")


def floor_int(value: Decimal) -> int:
    return int(value.to_integral_value(rounding=ROUND_FLOOR))


def money(value: Decimal) -> int | float:
    if value == value.to_integral_value():
        return int(value)
    return float(value.quantize(Decimal("0.01")))


def is_valid_phone(phone: str) -> bool:
    phone = phone.strip()
    return bool(MOBILE_RE.match(phone) or LANDLINE_RE.match(phone))


def is_valid_business_number(vat: str) -> bool:
    """Taiwan unified business number checksum (same as the website)."""
    if not re.fullmatch(r"\d{8}", vat):
        return False
    digits = [int(c) for c in vat]
    weights = [1, 2, 1, 2, 1, 2, 4, 1]
    total = 0
    for digit, weight in zip(digits, weights):
        product = digit * weight
        total += product // 10 + product % 10
    return total % 5 == 0 or ((total + 1) % 5 == 0 and digits[6] == 7)


def normalize_date(value: str) -> str:
    return value.strip().replace("-", "/")


class EzorderService:
    def __init__(
        self,
        client: EzorderClient | None = None,
        state: OrderState | None = None,
        *,
        cache_ttl: float = 300.0,
    ) -> None:
        self.client = client or EzorderClient()
        self.state = state or OrderState()
        self.cache_ttl = cache_ttl
        self._cache: dict[str, tuple[float, Any]] = {}

    # ---- small TTL cache ------------------------------------------------
    def _cache_get(self, key: str) -> Any | None:
        hit = self._cache.get(key)
        if not hit:
            return None
        expires, value = hit
        if time.monotonic() > expires:
            self._cache.pop(key, None)
            return None
        return value

    def _cache_set(self, key: str, value: Any, ttl: float | None = None) -> Any:
        self._cache[key] = (
            time.monotonic() + (ttl if ttl is not None else self.cache_ttl),
            value,
        )
        return value

    # ---- catalogue ------------------------------------------------------
    def get_store_raw(self, posid: str = DEFAULT_POSID) -> dict[str, Any]:
        key = f"store:{posid}"
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        store = self.client.get_store_by_posid(str(posid))
        return self._cache_set(key, store)

    def _get_menu_data(self, store_id: str) -> dict[str, Any]:
        key = f"menu:{store_id}"
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        menu = self.client.get_menu(str(store_id))
        return self._cache_set(key, menu)

    def _get_option_groups_raw(
        self, store_id: str, prod_id: str
    ) -> list[list[dict[str, Any]]]:
        key = f"options:{store_id}:{prod_id}"
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        groups = self.client.get_product_value_add(str(store_id), str(prod_id))
        return self._cache_set(key, groups)

    def _get_cooking_time(self, store_id: str) -> int | None:
        key = f"cooking:{store_id}"
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        raw = self.client.get_cooking_time(str(store_id))
        try:
            minutes = int(raw)
        except (TypeError, ValueError):
            minutes = None
        return self._cache_set(key, minutes, ttl=60)

    def _get_time_options_raw(
        self, store_id: str, pickup_type: int
    ) -> list[dict[str, Any]]:
        key = f"slots:{store_id}:{pickup_type}"
        cached = self._cache_get(key)
        if cached is not None:
            return cached
        data = self.client.get_time_options(str(store_id), pickup_type)
        return self._cache_set(key, data, ttl=30)

    def _availability(self, store: dict[str, Any]) -> dict[str, Any]:
        now = datetime.now(TZ_TW)
        raw_status = str(store.get("status", "")).strip()
        try:
            effective_status = 7 if raw_status == "1" else int(raw_status or 0)
        except ValueError:
            effective_status = 0

        js_weekday = (now.weekday() + 1) % 7  # 0=Sunday like JS getDay()
        working = store.get("workingTime") or []
        entry = None
        for item in working:
            if str(item.get("weekno")) == str(js_weekday):
                entry = item
                break
        if entry is None and isinstance(working, list) and js_weekday < len(working):
            entry = working[js_weekday]

        open_message = "無法取得營業時間"
        within_hours = False
        today_hours = None
        if isinstance(entry, dict):
            begin = str(entry.get("beginTime") or "")[:5]
            end = str(entry.get("endTime") or "")[:5]
            today_hours = {"begin": begin, "end": end, "closed": bool(entry.get("closed"))}
            if entry.get("closed"):
                open_message = "今日沒有營業"
            else:
                try:
                    begin_h, begin_m = [int(x) for x in begin.split(":")]
                    end_h, end_m = [int(x) for x in end.split(":")]
                    start_dt = now.replace(
                        hour=begin_h, minute=begin_m, second=0, microsecond=0
                    )
                    end_dt = now.replace(
                        hour=end_h, minute=end_m, second=0, microsecond=0
                    )
                    if end_dt <= start_dt:
                        end_dt += timedelta(days=1)
                    if now < start_dt:
                        open_message = "還沒開始營業"
                    elif now >= end_dt:
                        open_message = "營業時間已過"
                    else:
                        within_hours = True
                        open_message = "營業中"
                        rest_begin = str(entry.get("restBegin") or "")[:5]
                        rest_end = str(entry.get("restEnd") or "")[:5]
                        if rest_begin and rest_end:
                            try:
                                rb_h, rb_m = [int(x) for x in rest_begin.split(":")]
                                re_h, re_m = [int(x) for x in rest_end.split(":")]
                                rb = now.replace(hour=rb_h, minute=rb_m, second=0, microsecond=0)
                                re_dt = now.replace(hour=re_h, minute=re_m, second=0, microsecond=0)
                                if re_dt <= rb:
                                    re_dt += timedelta(days=1)
                                if rb <= now <= re_dt:
                                    open_message = "休息時間"
                                    within_hours = False
                            except ValueError:
                                pass
                except ValueError:
                    open_message = "營業時間格式異常"

        pay_types = list(store.get("payTypes") or [])
        ordering_enabled = bool(effective_status & 1) and bool(pay_types)
        is_open_now = within_hours and ordering_enabled and open_message == "營業中"
        return {
            "now_taipei": now.isoformat(timespec="seconds"),
            "effective_status": effective_status,
            "is_open_now": is_open_now,
            "open_message": open_message,
            "today_hours": today_hours,
            "ordering_enabled": ordering_enabled,
            "dine_in_available": bool(effective_status & 2),
            "takeout_available": bool(effective_status & 4),
            "delivery_available": bool(effective_status & 8),
            "pay_types": pay_types,
            "linepay_available": "LINEPAY" in pay_types,
        }

    def get_store_info(self, posid: str = DEFAULT_POSID) -> dict[str, Any]:
        store = self.get_store_raw(posid)
        availability = self._availability(store)
        try:
            cooking = self._get_cooking_time(str(store["storeId"]))
        except EzorderError:
            cooking = None
        return {
            "posid": store.get("posid"),
            "store_id": store.get("storeId"),
            "store_name": store.get("storeName"),
            "brand": store.get("brand"),
            "address": store.get("address"),
            "phone": store.get("phone"),
            "e_invoice": str(store.get("eInvoice")) == "1",
            "cooking_time_minutes": cooking,
            "has_delivery": bool(store.get("hasDelivery")),
            **availability,
        }

    def _menu_index(self, store: dict[str, Any]) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, dict[str, Any]]]:
        menu = self._get_menu_data(str(store["storeId"]))
        products = menu.get("products") or []
        return menu, products, {str(p.get("prodId")): p for p in products}

    def _product_summary(self, product: dict[str, Any]) -> dict[str, Any]:
        pattern = str(product.get("valueOption") or "")
        digits = [x.strip() for x in pattern.split(",") if x.strip() != ""]
        return {
            "prod_id": product.get("prodId"),
            "name": product.get("prodName"),
            "price": money(dec(product.get("price"))),
            "price_raw": product.get("price"),
            "category": product.get("cateName"),
            "unit": product.get("unit"),
            "option_group_count": len(digits),
            "required_option_groups": sum(1 for x in digits if x == "1"),
            "requires_sauce": str(product.get("isSause")) == "1",
            "supports_split_memo": str(product.get("isSplit")) == "1",
            "description": str(product.get("description") or "").strip(),
        }

    def search_menu(
        self,
        posid: str = DEFAULT_POSID,
        *,
        query: str | None = None,
        category: str | None = None,
        limit: int = 40,
        offset: int = 0,
    ) -> dict[str, Any]:
        store = self.get_store_raw(posid)
        _, products, _ = self._menu_index(store)
        active = [p for p in products if str(p.get("enabled", "1")) == "1"]

        categories: dict[str, int] = {}
        for product in active:
            cate = str(product.get("cateName") or "")
            categories[cate] = categories.get(cate, 0) + 1

        filtered = active
        if category:
            needle = category.strip().casefold()
            filtered = [
                p
                for p in filtered
                if needle in str(p.get("cateName") or "").casefold()
            ]
        if query:
            tokens = [t.casefold() for t in str(query).split() if t.strip()]
            def matches(product: dict[str, Any]) -> bool:
                haystack = " ".join(
                    str(product.get(k) or "")
                    for k in ("prodName", "prodId", "cateName", "description")
                ).casefold()
                return all(token in haystack for token in tokens)
            filtered = [p for p in filtered if matches(p)]

        total = len(filtered)
        offset = max(0, int(offset))
        limit = max(1, min(int(limit), 200))
        page = filtered[offset : offset + limit]
        return {
            "store": {
                "posid": store.get("posid"),
                "store_id": store.get("storeId"),
                "store_name": store.get("storeName"),
            },
            "total_products": len(active),
            "total_matched": total,
            "categories": [
                {"name": name, "count": count} for name, count in categories.items()
            ],
            "offset": offset,
            "limit": limit,
            "truncated": offset + len(page) < total,
            "products": [self._product_summary(p) for p in page],
        }

    def _normalized_groups(
        self, store_id: str, product: dict[str, Any]
    ) -> list[dict[str, Any]]:
        raw_groups = self._get_option_groups_raw(store_id, str(product.get("prodId")))
        pattern = str(product.get("valueOption") or "")
        digits = [x.strip() for x in pattern.split(",") if x.strip() != ""]
        groups: list[dict[str, Any]] = []
        for index, raw_options in enumerate(raw_groups):
            options = []
            for opt in raw_options or []:
                status = str(opt.get("status", "1"))
                if status in ("0", "false", "False"):
                    continue
                options.append(
                    {
                        "value_id": opt.get("valueId"),
                        "name": str(opt.get("valueName") or "").strip(),
                        "price": money(dec(opt.get("price"))),
                        "price_raw": opt.get("price"),
                    }
                )
            required = index < len(digits) and digits[index] == "1"
            groups.append(
                {
                    "group": index,
                    "required": required,
                    "options": options,
                    # keep raw active options for payload building
                    "_raw_options": {
                        str(o.get("valueId")): o
                        for o in (raw_options or [])
                        if str(o.get("status", "1")) not in ("0", "false", "False")
                    },
                }
            )
        return groups

    def get_product_options(
        self, prod_id: str, posid: str = DEFAULT_POSID
    ) -> dict[str, Any]:
        store = self.get_store_raw(posid)
        _, _, index = self._menu_index(store)
        product = index.get(str(prod_id))
        if not product:
            raise ValueError(f"找不到產品 prod_id={prod_id}（門市 {store.get('storeName')}）")
        groups = self._normalized_groups(str(store["storeId"]), product)
        public_groups = [
            {
                "group": g["group"],
                "required": g["required"],
                "options": g["options"],
            }
            for g in groups
        ]
        return {
            "store": {
                "posid": store.get("posid"),
                "store_id": store.get("storeId"),
                "store_name": store.get("storeName"),
            },
            **self._product_summary(product),
            "option_groups": public_groups,
            "selection_rule": (
                "每個 group 最多選一個 value_id；required=true 的 group 必選。"
                "在 items[].options 可用 {\"0\":\"value_id\"} 或 "
                "[{\"group\":0,\"value_id\":\"value_id\"}]。"
            ),
        }

    # ---- pickup slots ---------------------------------------------------
    def get_slots(
        self,
        posid: str = DEFAULT_POSID,
        *,
        pickup_type: int = 1,
        date: str | None = None,
    ) -> dict[str, Any]:
        store = self.get_store_raw(posid)
        pickup_type = int(pickup_type)
        if pickup_type not in (1, 2):
            raise ValueError("pickup_type 只支援 1（外帶自取）或 2（外送）；內用不需要時段")
        raw = self._get_time_options_raw(str(store["storeId"]), pickup_type)
        now_date = datetime.now(TZ_TW).date()
        wanted = normalize_date(date) if date else None
        option_key = "timeOptions" if pickup_type == 1 else "deliveryTimeOptions"
        dates = []
        for group in raw:
            try:
                ts = int(group.get("date"))
            except (TypeError, ValueError):
                continue
            dt = datetime.fromtimestamp(ts / 1000, TZ_TW).date()
            date_str = dt.strftime("%Y/%m/%d")
            if wanted and date_str != wanted:
                continue
            weekday = WEEKDAY_ZH[(dt.weekday() + 1) % 7]
            if dt == now_date:
                prefix = "今天"
            elif dt == now_date + timedelta(days=1):
                prefix = "明天"
            else:
                prefix = date_str
            slots = []
            for item in group.get(option_key) or []:
                try:
                    value = int(item.get("value"))
                except (TypeError, ValueError):
                    continue
                slots.append({"time": str(item.get("name")), "value": value})
            dates.append(
                {
                    "date": date_str,
                    "weekday": weekday,
                    "label": f"{prefix}({weekday})",
                    "slots": slots,
                }
            )
        return {
            "store": {
                "posid": store.get("posid"),
                "store_id": store.get("storeId"),
                "store_name": store.get("storeName"),
            },
            "pickup_type": pickup_type,
            "pickup_type_label": PICKUP_TYPE_LABEL[pickup_type],
            "today": now_date.strftime("%Y/%m/%d"),
            "dates": dates,
        }

    def _resolve_pickup(
        self,
        posid: str,
        pickup_type: int,
        pickup_date: str | None,
        pickup_time: str | int | None,
    ) -> dict[str, Any]:
        slots_payload = self.get_slots(posid, pickup_type=pickup_type, date=pickup_date)
        dates = slots_payload["dates"]
        if not dates:
            available_dates = [
                d["date"] for d in self.get_slots(posid, pickup_type=pickup_type)["dates"]
            ]
            raise ValueError(
                f"取餐日期 {pickup_date} 沒有可預約時段；可用日期：{available_dates}"
            )

        if pickup_time is None or str(pickup_time).strip() == "":
            raise ValueError(
                f"請提供 pickup_time（例如 \"18:30\"）。{dates[0]['date']} 可選時段："
                f"{[s['time'] for s in dates[0]['slots']]}"
            )

        time_wanted = pickup_time
        if isinstance(pickup_time, str) and ":" in pickup_time:
            parts = pickup_time.strip().split(":")
            try:
                time_wanted = f"{int(parts[0]):02d}:{int(parts[1]):02d}"
            except (ValueError, IndexError):
                raise ValueError(f"pickup_time 格式錯誤：{pickup_time}") from None

        if pickup_date is None and isinstance(pickup_time, (int, str)) and not (
            isinstance(pickup_time, str) and ":" in pickup_time
        ):
            # numeric time value without a date: find the date that contains it
            matches = []
            for d in self.get_slots(posid, pickup_type=pickup_type)["dates"]:
                for slot in d["slots"]:
                    if str(slot["value"]) == str(pickup_time):
                        matches.append((d, slot))
            if len(matches) == 1:
                d, slot = matches[0]
                return {
                    "date": d["date"],
                    "date_label": d["label"],
                    "time": slot["time"],
                    "time_value": slot["value"],
                }
            if not matches:
                raise ValueError(f"找不到 pickup_time={pickup_time} 的時段，請先查 get_pickup_slots")

        if isinstance(time_wanted, str) and not time_wanted.replace(":", "").isdigit():
            raise ValueError(f"pickup_time 格式錯誤：{pickup_time}")

        candidates = []
        for d in dates:
            for slot in d["slots"]:
                if isinstance(time_wanted, str) and ":" in time_wanted:
                    if slot["time"] == time_wanted:
                        candidates.append((d, slot))
                elif str(slot["value"]) == str(time_wanted):
                    candidates.append((d, slot))
        if not candidates:
            date_key = pickup_date or dates[0]["date"]
            all_dates = self.get_slots(posid, pickup_type=pickup_type, date=date_key)["dates"]
            available = [s["time"] for s in all_dates[0]["slots"]] if all_dates else []
            raise ValueError(f"{date_key} 沒有時段 {pickup_time}；可選：{available}")
        if len(candidates) > 1 and pickup_date is None:
            # Same label on multiple dates: default to the first (earliest) date.
            candidates = candidates[:1]
        d, slot = candidates[0]
        return {
            "date": d["date"],
            "date_label": d["label"],
            "time": slot["time"],
            "time_value": slot["value"],
        }

    # ---- cart building / quote -----------------------------------------
    def _resolve_options(
        self, groups: list[dict[str, Any]], options_input: Any
    ) -> dict[int, dict[str, Any]]:
        selections: dict[int, dict[str, Any]] = {}
        if options_input is None:
            options_input = {}
        entries: list[tuple[int | None, str | None, str | None]] = []
        if isinstance(options_input, dict):
            for key, value in options_input.items():
                try:
                    group_index = int(key)
                except (TypeError, ValueError):
                    raise ValueError(f"options 的 group key 必須是數字：{key!r}") from None
                entries.append((group_index, str(value), None))
        elif isinstance(options_input, list):
            for entry in options_input:
                if isinstance(entry, str):
                    entries.append((None, entry, None))
                elif isinstance(entry, dict):
                    group_raw = entry.get("group", entry.get("group_index"))
                    value_id = entry.get("value_id") or entry.get("valueId") or entry.get("id")
                    name = entry.get("name") or entry.get("value_name")
                    group_index = int(group_raw) if group_raw is not None else None
                    entries.append(
                        (group_index, str(value_id) if value_id is not None else None, str(name) if name is not None else None)
                    )
                else:
                    raise ValueError(f"options 格式錯誤：{entry!r}")
        else:
            raise ValueError("options 必須是 dict 或 list")

        def find_by_id(value_id: str) -> list[tuple[int, dict[str, Any]]]:
            found = []
            for g in groups:
                raw = g["_raw_options"].get(value_id)
                if raw is not None:
                    found.append((g["group"], raw))
            return found

        def find_by_name(name: str) -> list[tuple[int, dict[str, Any]]]:
            wanted = name.strip()
            found = []
            for g in groups:
                for raw in g["_raw_options"].values():
                    if str(raw.get("valueName") or "").strip() == wanted:
                        found.append((g["group"], raw))
            return found

        for group_index, value_id, name in entries:
            if group_index is not None:
                group = next((g for g in groups if g["group"] == group_index), None)
                if not group:
                    raise ValueError(f"選項群組 {group_index} 不存在；共有 {len(groups)} 組")
                raw = None
                if value_id is not None:
                    raw = group["_raw_options"].get(value_id)
                if raw is None and name is not None:
                    raw = next(
                        (
                            o
                            for o in group["_raw_options"].values()
                            if str(o.get("valueName") or "").strip() == name.strip()
                        ),
                        None,
                    )
                if raw is None:
                    choices = [
                        f"{o.get('valueId')}={str(o.get('valueName') or '').strip()}"
                        for o in group["_raw_options"].values()
                    ]
                    raise ValueError(
                        f"選項群組 {group_index} 找不到 {value_id or name}；可選：{choices}"
                    )
                if group_index in selections:
                    raise ValueError(f"選項群組 {group_index} 只能選一個")
                selections[group_index] = raw
            else:
                found = []
                if value_id:
                    found = find_by_id(value_id)
                elif name:
                    found = find_by_name(name)
                else:
                    raise ValueError("選項必須提供 value_id 或 name")
                if not found:
                    raise ValueError(f"找不到選項 {value_id or name}")
                if len(found) > 1:
                    group_ids = [g[0] for g in found]
                    raise ValueError(
                        f"選項 {value_id or name} 同時存在於多個群組 {group_ids}，請指定 group"
                    )
                group_index, raw = found[0]
                if group_index in selections:
                    raise ValueError(f"選項群組 {group_index} 只能選一個")
                selections[group_index] = raw

        missing = []
        for group in groups:
            if not group["required"]:
                continue
            if group["group"] in selections:
                continue
            choices = [
                f"{o.get('valueId')}={str(o.get('valueName') or '').strip()}"
                for o in group["_raw_options"].values()
            ]
            if choices:
                missing.append(f"group {group['group']}：{choices}")
        if missing:
            raise ValueError("必選選項尚未選擇 → " + "；".join(missing))
        return selections

    def _build_checkout_item(
        self,
        store: dict[str, Any],
        product: dict[str, Any],
        item: dict[str, Any],
    ) -> tuple[dict[str, Any], dict[str, Any], Decimal, bool, bool]:
        prod_id = str(item.get("prod_id") or item.get("prodId") or "")
        if not prod_id:
            raise ValueError("item 缺少 prod_id")
        if str(product.get("enabled", "1")) != "1":
            raise ValueError(f"產品 {prod_id} 目前未販售")
        try:
            amount = int(item.get("amount", 1))
        except (TypeError, ValueError):
            raise ValueError(f"{prod_id} 的 amount 必須是整數") from None
        if amount < 1 or amount > 99:
            raise ValueError(f"{prod_id} 的 amount 必須介於 1 到 99")

        groups = self._normalized_groups(str(store["storeId"]), product)
        selections = self._resolve_options(groups, item.get("options"))

        product_price = dec(product.get("price"))
        option_total = ZERO
        option_breakdown = []
        segments: list[str] = []
        for g in groups:
            raw = selections.get(g["group"])
            if raw is None:
                segments.append("")
                continue
            opt_price = dec(raw.get("price"))
            option_total += opt_price
            option_breakdown.append(
                {
                    "group": g["group"],
                    "value_id": raw.get("valueId"),
                    "name": str(raw.get("valueName") or "").strip(),
                    "price": money(opt_price),
                }
            )
            raw_price_field = raw.get("price")
            price_field = raw_price_field if raw_price_field else 0
            segments.append(
                f"{raw.get('valueId') or ''},{str(raw.get('valueName') or '').strip()},{price_field}"
            )

        unit_price = product_price + option_total
        line_total = unit_price * amount
        prod_values = ";".join(segments) if groups else ""
        checkout_item = {
            "prodId": prod_id,
            "prodName": product.get("prodName"),
            # The website sends the cart quantity as a string (e.g. "10").
            "amount": str(amount),
            "price": product.get("price"),
            "canCheckOut": True,
            "unit": product.get("unit"),
            "totalPrice": floor_int(product_price * amount),
            "prodValues": prod_values,
        }
        breakdown = {
            "prod_id": prod_id,
            "name": product.get("prodName"),
            "amount": amount,
            "unit_price": money(unit_price),
            "product_price": money(product_price),
            "options": option_breakdown,
            "line_total": money(line_total),
            "prod_values": prod_values,
        }
        has_sause = str(product.get("isSause")) == "1"
        has_split = str(product.get("isSplit")) == "1"
        return checkout_item, breakdown, line_total, has_sause, has_split

    def _build_memo(
        self,
        *,
        phone: str | None,
        soy: int | None,
        spice: int | None,
        memo: str | None,
        has_split: bool,
        is_split_mark: bool | None,
    ) -> tuple[str, str | None]:
        """Return (payload_memo, split_text) mirroring the website."""
        split_text = None
        if memo is not None and str(memo).strip() != "":
            if not has_split:
                raise ValueError("購物車沒有可分裝品項，不能使用 memo（分裝方式）")
            clean = str(memo).strip()
            if len(clean) > 50:
                raise ValueError("memo（分裝方式）最多 50 字")
            if is_split_mark is False:
                raise ValueError("memo 需要 is_split_mark=true 才會送出")
            split_text = clean
        elif is_split_mark:
            # toggle on but empty text behaves like the website (nothing added)
            split_text = None

        parts: list[str] = []
        if soy is not None and soy > 0:
            parts.append(f"醬:{soy}")
        if spice is not None and spice > 0:
            parts.append(f"辣:{spice}")
        if phone:
            parts.append(f"電話:{phone[-3:]}")
        if split_text:
            parts.append(split_text)
        return ";".join(parts), split_text

    def quote_cart(
        self,
        *,
        posid: str = DEFAULT_POSID,
        items: list[dict[str, Any]],
        pickup_type: int = 1,
        pickup_date: str | None = None,
        pickup_time: str | int | None = None,
        phone: str | None = None,
        name: str | None = None,
        table_no: str | None = None,
        soy: int | None = None,
        spice: int | None = None,
        memo: str | None = None,
        is_split_mark: bool | None = None,
        mobile_vat: str | None = None,
        company_vat: str | None = None,
        pay_type: str = "LINEPAY",
        require_complete: bool = False,
    ) -> dict[str, Any]:
        if not isinstance(items, list) or not items:
            raise ValueError("items 不能是空的")
        pickup_type = int(pickup_type)
        if pickup_type not in PICKUP_TYPE_LABEL:
            raise ValueError("pickup_type 必須是 0(內用)、1(外帶自取)、2(外送)")
        if pickup_type == 2:
            raise ValueError("暫不支援外送（外送需要 canSend2 距離/地址驗證流程），請用外帶自取 pickup_type=1")

        store = self.get_store_raw(posid)
        store_id = str(store["storeId"])
        availability = self._availability(store)
        pay_type = str(pay_type).upper()
        if pay_type not in availability["pay_types"]:
            raise ValueError(
                f"門市 {store.get('storeName')} 不支援付款方式 {pay_type}；"
                f"支援：{availability['pay_types']}"
            )

        _, _, index = self._menu_index(store)
        checkout_items = []
        breakdowns = []
        subtotal = ZERO
        has_sause = False
        has_split = False
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("items 的每個元素必須是物件")
            prod_id = str(item.get("prod_id") or item.get("prodId") or "")
            product = index.get(prod_id)
            if not product:
                raise ValueError(f"找不到產品 prod_id={prod_id}")
            ci, breakdown, line_total, item_sause, item_split = self._build_checkout_item(
                store, product, item
            )
            checkout_items.append(ci)
            breakdowns.append(breakdown)
            subtotal += line_total
            has_sause = has_sause or item_sause
            has_split = has_split or item_split

        # discount is computed by the backend (same call the website makes)
        discount = ZERO
        try:
            raw_discount = self.client.get_discount(
                [{"prodId": ci["prodId"], "amount": ci["amount"]} for ci in checkout_items]
            )
            discount = dec(raw_discount)
            if discount < 0:
                discount = ZERO
        except EzorderError as exc:
            raise EzorderError(f"計算折扣失敗：{exc}") from exc

        payable = subtotal - discount
        if payable < ZERO:
            payable = ZERO

        # customer / pickup validation
        missing: list[str] = []
        notes: list[str] = []
        phone_clean = phone.strip() if isinstance(phone, str) and phone.strip() else None
        name_clean = name.strip() if isinstance(name, str) and name.strip() else None

        if phone_clean is not None and not is_valid_phone(phone_clean):
            raise ValueError("手機/電話格式錯誤（手機需 09xxxxxxxx）")
        if pickup_type == 1:
            if phone_clean is None:
                if require_complete:
                    raise ValueError("外帶自取需要 customer.phone（手機 09xxxxxxxx）")
                missing.append("phone")
            if pickup_date is None or pickup_time is None or str(pickup_time).strip() == "":
                if require_complete:
                    raise ValueError("外帶自取需要 pickup_date 與 pickup_time")
                missing.append("pickup_date/pickup_time")
        elif pickup_type == 0 and require_complete and not table_no:
            raise ValueError("內用需要 table_no")

        pickup_info = None
        if pickup_type > 0 and pickup_date is not None and pickup_time is not None and str(pickup_time).strip() != "":
            pickup_info = self._resolve_pickup(
                posid, pickup_type, pickup_date, pickup_time
            )
            if pickup_info["date"] != normalize_date(str(pickup_date)):
                raise ValueError(
                    f"pickup_date 不一致：要求 {pickup_date}，解析到 {pickup_info['date']}"
                )

        table_clean = None
        if pickup_type == 0:
            if table_no is not None:
                table_clean = str(table_no).strip()
                if not TABLE_NO_RE.match(table_clean) or int(table_clean) == 0:
                    raise ValueError("table_no 必須是 1-2 位數字桌號")
            elif require_complete:
                raise ValueError("內用需要 table_no")

        # sauce (醬油包 / 辣椒包)
        if soy is not None:
            try:
                soy = int(soy)
            except (TypeError, ValueError):
                raise ValueError("soy 必須是 0-10 的整數") from None
            if not 0 <= soy <= 10:
                raise ValueError("soy 必須是 0-10 的整數")
        if spice is not None:
            try:
                spice = int(spice)
            except (TypeError, ValueError):
                raise ValueError("spice 必須是 0-10 的整數") from None
            if not 0 <= spice <= 10:
                raise ValueError("spice 必須是 0-10 的整數")
        if has_sause and (soy is None or spice is None):
            if require_complete:
                raise ValueError(
                    "此訂單含需選醬料包的品項，請指定 soy 與 spice（0-10，0 表示不醬/不辣）"
                )
            missing.append("soy/spice")

        built_memo, _ = self._build_memo(
            phone=phone_clean,
            soy=soy,
            spice=spice,
            memo=memo,
            has_split=has_split,
            is_split_mark=is_split_mark,
        )

        # invoice (統編 / 手機載具)
        mobile_vat_clean = (
            mobile_vat.strip()
            if isinstance(mobile_vat, str) and mobile_vat.strip()
            else ""
        )
        if mobile_vat_clean and not MOBILE_VAT_RE.match(mobile_vat_clean):
            raise ValueError("mobile_vat 手機載具格式錯誤（需為 / 加上 7 碼英數符號，例如 /ABC1234）")
        company_vat_clean = (
            company_vat.strip()
            if isinstance(company_vat, str) and company_vat.strip()
            else None
        )
        if company_vat_clean and not is_valid_business_number(company_vat_clean):
            raise ValueError("company_vat 統編格式或檢查碼錯誤（需 8 碼數字）")

        payload = {
            "userId": self.state.get_or_create_user_id(),
            "posid": store.get("posid"),
            "storeName": store.get("storeName"),
            "userName": name_clean,
            "mobile": phone_clean,
            "address": None,
            "tableNo": table_clean if pickup_type == 0 else None,
            "pickupDate": pickup_info["date"] if (pickup_type > 0 and pickup_info) else None,
            "pickupTime": pickup_info["time_value"] if (pickup_type > 0 and pickup_info) else None,
            "pickupType": pickup_type,
            "mobileVAT": mobile_vat_clean
            if str(store.get("eInvoice")) in ("1", "True", "true")
            else "",
            "companyVAT": company_vat_clean,
            "memo": built_memo,
            "products": checkout_items,
            "totalPrice": floor_int(subtotal),
            "payType": pay_type,
        }

        if (pickup_info is None and pickup_type > 0) and "pickup_date/pickup_time" not in missing:
            missing.append("pickup_date/pickup_time")

        return {
            "store": {
                "posid": store.get("posid"),
                "store_id": store_id,
                "store_name": store.get("storeName"),
                "address": store.get("address"),
                "phone": store.get("phone"),
            },
            "pickup_type": pickup_type,
            "pickup_type_label": PICKUP_TYPE_LABEL[pickup_type],
            "pickup": pickup_info,
            "customer": {"name": name_clean, "phone": phone_clean},
            "table_no": table_clean,
            "items": breakdowns,
            "subtotal": money(subtotal),
            "discount": money(discount),
            "total_payable": money(payable),
            "total_price_payload": floor_int(subtotal),
            "sauce": {
                "has_sauce_item": has_sause,
                "soy": soy,
                "spice": spice,
                "memo": built_memo,
            },
            "invoice": {
                "mobile_vat": mobile_vat_clean or None,
                "company_vat": company_vat_clean,
            },
            "pay_type": pay_type,
            "store_availability": {
                "is_open_now": availability["is_open_now"],
                "open_message": availability["open_message"],
                "linepay_available": availability["linepay_available"],
                "takeout_available": availability["takeout_available"],
            },
            "missing": missing,
            "ready_to_order": len(missing) == 0,
            "notes": notes,
            "payload": payload,
        }

    # ---- LINE Pay flow --------------------------------------------------
    def _linepay_urls(self, posid: str, store_id: str) -> tuple[str, str]:
        base = f"{self.client.base_url.rstrip('/')}/{posid}"
        confirm = (
            f"{base}?storeId={store_id}&paytype=linepay&action=confirm"
        )
        cancel = f"{base}?storeId={store_id}&paytype=linepay&action=cancel"
        return confirm, cancel

    @staticmethod
    def _extract_linepay_payment(payload: dict[str, Any]) -> dict[str, Any]:
        info: dict[str, Any] = {}
        top_info = payload.get("info")
        if isinstance(top_info, dict):
            info = top_info
        else:
            data = payload.get("data")
            if isinstance(data, dict):
                if isinstance(data.get("info"), dict):
                    info = data["info"]
                else:
                    info = data
        payment_url = (
            info.get("paymentUrl")
            or info.get("payment_url")
            or payload.get("paymentUrl")
            or {}
        )
        if not isinstance(payment_url, dict):
            payment_url = {}
        web = payment_url.get("web")
        app = payment_url.get("app")
        if web is None:
            web = info.get("paymentUrlWeb") or payload.get("paymentUrlWeb")
        if app is None:
            app = info.get("paymentUrlApp") or payload.get("paymentUrlApp")
        transaction_id = (
            info.get("transactionId")
            or info.get("transaction_id")
            or payload.get("transactionId")
        )
        return {
            "web": web,
            "app": app,
            "transaction_id": transaction_id,
            "info": info,
        }

    def request_linepay(
        self,
        order_id: str,
        *,
        posid: str | None = None,
        store_id: str | None = None,
    ) -> dict[str, Any]:
        record = self.state.get(order_id) or {}
        posid = str(posid or record.get("posid") or DEFAULT_POSID)
        if not store_id:
            store_id = record.get("storeId")
        if not store_id:
            store = self.get_store_raw(posid)
            store_id = store.get("storeId")
        store_id = str(store_id)
        confirm_url, cancel_url = self._linepay_urls(posid, store_id)
        payload = self.client.linepay_request(
            store_id=store_id,
            order_id=order_id,
            confirm_url=confirm_url,
            cancel_url=cancel_url,
        )
        parsed = self._extract_linepay_payment(payload)
        web, app = parsed["web"], parsed["app"]
        if not web and not app:
            raise EzorderAPIError(
                "LINE Pay 回應中沒有付款網址（paymentUrl.web/app）",
                payload=payload,
            )
        self.state.upsert(
            order_id,
            posid=posid,
            storeId=store_id,
            status="awaiting_payment",
            paymentUrlWeb=web,
            paymentUrlApp=app,
            transactionId=parsed["transaction_id"],
        )
        return {
            "order_id": order_id,
            "store_id": store_id,
            "posid": posid,
            "payment_url_web": web,
            "payment_url_app": app,
            "transaction_id": parsed["transaction_id"],
            "confirm_url": confirm_url,
            "cancel_url": cancel_url,
            "next_steps": [
                "把付款連結傳給使用者（手機可用 payment_url_web 或 payment_url_app，桌機用 payment_url_web）。",
                "提醒連結有時效，請儘快在 LINE Pay 完成付款（需使用者在 LINE Pay 內驗證）。",
                "付款後若官網導回確認頁會自動完成；否則呼叫 confirm_linepay_order 完成確認。",
                "可用 check_order_status 查取餐號。",
            ],
        }

    def create_linepay_order(
        self,
        *,
        items: list[dict[str, Any]],
        pickup_date: str | None = None,
        pickup_time: str | int | None = None,
        phone: str | None = None,
        name: str | None = None,
        posid: str = DEFAULT_POSID,
        pickup_type: int = 1,
        table_no: str | None = None,
        soy: int | None = None,
        spice: int | None = None,
        memo: str | None = None,
        is_split_mark: bool | None = None,
        mobile_vat: str | None = None,
        company_vat: str | None = None,
        confirm: bool = False,
    ) -> dict[str, Any]:
        if confirm is not True:
            raise ValueError(
                "建立真實訂單前必須先用 quote_cart 給使用者確認明細、總價與取餐時間，"
                "並傳 confirm=true"
            )
        quote = self.quote_cart(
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
            is_split_mark=is_split_mark,
            mobile_vat=mobile_vat,
            company_vat=company_vat,
            pay_type="LINEPAY",
            require_complete=True,
        )
        store = self.get_store_raw(posid)
        store_id = str(store["storeId"])
        availability = self._availability(store)
        if not availability["linepay_available"]:
            raise ValueError("此門市未啟用 LINE Pay")
        if not availability["takeout_available"] and pickup_type == 1:
            raise ValueError("此門市目前未開放外帶自取")
        if pickup_type == 0 and not availability["dine_in_available"]:
            raise ValueError("此門市目前未開放內用")

        response = self.client.add_order(store_id, quote["payload"])
        data = response.get("data") if isinstance(response.get("data"), dict) else response
        order_id = data.get("orderId") or response.get("orderId")
        if not order_id:
            raise EzorderAPIError("建立訂單回應中沒有 orderId", payload=response)
        order_id = str(order_id)

        self.state.upsert(
            order_id,
            storeId=store_id,
            posid=str(store.get("posid") or posid),
            storeName=store.get("storeName"),
            pickupType=pickup_type,
            pickup=pickup_info_summary(quote.get("pickup")),
            items=[
                {
                    "prod_id": item["prod_id"],
                    "name": item["name"],
                    "amount": item["amount"],
                    "options": [o["name"] for o in item["options"]],
                    "line_total": item["line_total"],
                }
                for item in quote["items"]
            ],
            subtotal=quote["subtotal"],
            discount=quote["discount"],
            totalPayable=quote["total_payable"],
            status="order_created",
        )

        try:
            payment = self.request_linepay(order_id, posid=posid, store_id=store_id)
        except Exception as exc:
            self.state.upsert(order_id, status="payment_link_failed", error=str(exc))
            raise EzorderError(
                f"訂單已建立（order_id={order_id}），但取得 LINE Pay 付款連結失敗：{exc}。"
                f"可稍後用 request_linepay_link 重試（不要把未付款訂單當成成功）。"
            ) from exc

        return {
            "order_id": order_id,
            "store": quote["store"],
            "pickup": quote["pickup"],
            "items": quote["items"],
            "subtotal": quote["subtotal"],
            "discount": quote["discount"],
            "total_payable": quote["total_payable"],
            "payment_url_web": payment["payment_url_web"],
            "payment_url_app": payment["payment_url_app"],
            "transaction_id": payment["transaction_id"],
            "next_steps": payment["next_steps"],
            "warning": (
                "這是真實訂單，尚未付款。請把付款連結傳給使用者並儘快完成 LINE Pay 付款；"
                "未付款訂單可能會留在門市端。"
            ),
        }

    def confirm_linepay_order(
        self,
        order_id: str,
        *,
        posid: str | None = None,
        store_id: str | None = None,
    ) -> dict[str, Any]:
        record = self.state.get(order_id) or {}
        posid = str(posid or record.get("posid") or DEFAULT_POSID)
        if not store_id:
            store_id = record.get("storeId")
        if not store_id:
            store = self.get_store_raw(posid)
            store_id = store.get("storeId")
        store_id = str(store_id)
        payload = self.client.linepay_confirm(store_id=store_id, order_id=order_id)
        result = payload.get("data") if isinstance(payload.get("data"), dict) else payload
        if not isinstance(result, dict):
            result = {}
        # pickupNo may be top-level or nested
        pickup_no = result.get("pickupNo") or payload.get("pickupNo")
        pos_order_id = result.get("posOrderId") or payload.get("posOrderId")
        if not pickup_no and isinstance(payload.get("data"), dict):
            pickup_no = payload["data"].get("pickupNo")
            pos_order_id = pos_order_id or payload["data"].get("posOrderId")
        if pickup_no or pos_order_id:
            self.state.upsert(
                order_id,
                status="confirmed",
                pickupNo=pickup_no,
                posOrderId=pos_order_id,
            )
        else:
            self.state.upsert(order_id, status="confirm_called")
        return {
            "order_id": order_id,
            "pickup_no": pickup_no,
            "pos_order_id": pos_order_id,
            "confirmed": bool(pickup_no or pos_order_id),
            "result": result,
            "raw": payload,
        }

    def check_order_status(self, order_id: str) -> dict[str, Any]:
        payload = self.client.get_order_status(order_id)
        data = payload.get("data")
        info = data if isinstance(data, dict) else {}
        pickup_no = info.get("pickupNo") or payload.get("pickupNo")
        pos_order_id = info.get("posOrderId") or payload.get("posOrderId")
        if pickup_no or pos_order_id:
            self.state.upsert(
                order_id,
                status="confirmed",
                pickupNo=pickup_no,
                posOrderId=pos_order_id,
            )
        record = self.state.get(order_id)
        return {
            "order_id": order_id,
            "has_status_data": bool(info),
            "pickup_no": pickup_no,
            "pos_order_id": pos_order_id,
            "confirmed": bool(pickup_no or pos_order_id),
            "data": data,
            "local": record,
            "hint": (
                "已有取餐號。"
                if (pickup_no or pos_order_id)
                else "尚無取餐號：可能還沒付款完成。若使用者已完成 LINE Pay 付款，可呼叫 confirm_linepay_order。"
            ),
        }


def pickup_info_summary(pickup: dict[str, Any] | None) -> dict[str, Any] | None:
    if not pickup:
        return None
    return {
        "date": pickup.get("date"),
        "time": pickup.get("time"),
        "time_value": pickup.get("time_value"),
    }
