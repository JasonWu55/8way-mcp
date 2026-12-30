# 八方點 ezorder LINE Pay 工具（MCP Server + CLI）

給 AI 助理（Hermes Agent）用的八方雲集線上點餐工具：查門市、查菜單/選項、取餐時段、試算、建立**真實**外帶自取訂單，並向 8way 後端取得 **LINE Pay 付款連結**，付款後確認訂單與取餐號。

已接入本機 Hermes Agent：`/root/.hermes/config.yaml` 的 `mcp_servers.ezorder`，Hermes `mcp test ezorder` 已通過（10 個 tools），gateway 已重啟載入。

## 快速使用（Hermes）

在 Hermes 對話中直接說要點什麼，例如：

> 幫我用八方 0321 新莊中誠店點 10 顆韭菜鍋貼 + 1 碗酸辣湯，20:00 外帶自取，手機 0912345678，醬 1 辣 2，先給我確認明細，確認後給我 LINE Pay 連結。

Hermes 會依序呼叫：

1. `get_store_info` / `search_menu` / `get_product_options`
2. `get_pickup_slots`
3. `quote_cart`（唯讀試算）
4. 把明細與總價給你確認
5. **你明確確認後**才呼叫 `create_linepay_order(confirm=true)` → 回傳 `payment_url_web` / `payment_url_app`
6. 你打開連結在 LINE Pay 完成驗證付款
7. `confirm_linepay_order` 或 `check_order_status` 取得取餐號 `pickup_no`

Hermes 若已在執行中，於聊天室輸入 `/reload-mcp`（或重啟 gateway）可重新載入 MCP。

## 已接入 Hermes 的設定

`/root/.hermes/config.yaml`：

```yaml
mcp_servers:
  ezorder:
    command: /root/8way-ezorder/.venv/bin/python
    args:
      - -m
      - ezorder.mcp_server
    timeout: 120
    connect_timeout: 60
    enabled: true
```

驗證：

```bash
hermes mcp test ezorder
```

## MCP Tools

| Tool | 說明 |
|---|---|
| `get_store_info` | 門市資訊、營業狀態、是否支援 LINE Pay、可取餐方式 |
| `search_menu` | 搜尋菜單（品名/代碼/分類），回傳 `prod_id`、價格、必選選項數、是否需醬料包 |
| `get_product_options` | 產品選項群組（`required=true` 必選；每群最多選一個 `value_id`） |
| `get_pickup_slots` | 可取餐日期與時段（`pickup_type=1` 外帶自取） |
| `quote_cart` | 唯讀試算：明細、折扣、應付總額、缺哪些欄位 |
| `create_linepay_order` | **建立真實訂單** + LINE Pay 付款連結；`confirm` 非 `true` 會拒絕 |
| `request_linepay_link` | 對既有訂單重取 LINE Pay 付款連結 |
| `confirm_linepay_order` | 使用者付款後向後端 CONFIRM，取得取餐號 |
| `check_order_status` | 查訂單狀態與取餐號 |
| `list_local_orders` | 列出本機建過的訂單紀錄（不含全量手機、無卡號） |

## CLI 使用

所有指令在 `/root/8way-ezorder` 下用 `.venv/bin/ezorder`：

```bash
cd /root/8way-ezorder
.venv/bin/ezorder store --posid 0321
.venv/bin/ezorder menu --search 鍋貼 --limit 10
.venv/bin/ezorder product PS10000384
.venv/bin/ezorder slots --pickup-type 1
.venv/bin/ezorder quote examples/order_example.json
.venv/bin/ezorder create examples/order_example.json            # 只試算（dry-run）
.venv/bin/ezorder create examples/order_example.json --confirm  # 真的建單 + LINE Pay 連結
.venv/bin/ezorder confirm <orderId>
.venv/bin/ezorder status <orderId> --wait 120
.venv/bin/ezorder orders
```

`pickup_date` / `pickup_time` 必須是 `slots` 回傳的日期與時段（台灣時間 `YYYY/MM/DD`、`HH:MM`）。

## Order spec 格式

```json
{
  "posid": "0321",
  "pickup_type": 1,
  "pickup_date": "2026/12/29",
  "pickup_time": "20:00",
  "customer": {"name": "王小明", "phone": "0912345678"},
  "items": [
    {"prod_id": "PS00000002", "amount": 10, "options": {}},
    {"prod_id": "PS10000384", "amount": 1, "options": {"0": "PS98-31", "1": "PS98-01", "2": "PS98-11", "3": "PS98-41"}}
  ],
  "soy": 1,
  "spice": 2,
  "memo": null,
  "mobile_vat": null,
  "company_vat": null
}
```

- 有必選選項的產品：`options` 傳 `{"群組編號": "value_id"}` 或 `[{"group": 0, "value_id": "..."}]`。
- 含 `isSause` 的產品（多數鍋貼/水餃）必須明確傳 `soy`、`spice`（0-10，0=不醬/不辣）。
- `pickup_type`: `1` 外帶自取（需手機、取餐時間）、`0` 內用（需 `table_no`）；`2` 外送不支援。
- 可分裝品項可傳 `memo`（最多 50 字），會依網站格式組成 `醬:x;辣:y;電話:末三碼;備註`。
- 手機載具 `/ABC1234`、統編 8 碼會做格式檢查；載具會依門市電子發票設定送出。

## 注意事項

- `create_linepay_order` 會真的在門市建立訂單；未付款訂單可能留在店端，請在使用者確認後才呼叫並提醒儘快付款。
- LINE Pay 付款連結由 8way 後端向 LINE Pay 申請，**有時效**；過期可用 `request_linepay_link` 重試。付款驗證在 LINE Pay 完成，工具不接觸卡號。
- 目前尚未用真實訂單實測 LINE Pay `REQUEST` 回傳與付款後 `CONFIRM`/`status` 行為（假訂單只驗證到錯誤回應 `91001 pay fail`）；第一次請用小額品項測試。
- 這些是網站內部 API，有 Akamai 防護（需 `curl_cffi` 瀏覽器指紋）且可能改版；請留意服務條款與流量。
- 本機訂單紀錄在 `~/.ezorder/state.json`（權限 600），只存訂單摘要、付款連結與取餐號，不存完整手機與卡號；同一檔案也保存網站所需的訪客 `userId`（UUID v4）與裝置綁定。`userId` 為 `null` 時 `api/order/add2` 會回 HTTP 500，已修正並用真實網站攔截的請求格式比對（`amount` 也改為字串）。
- 若網站回非 JSON 錯誤，工具錯誤訊息會附上 HTTP 狀態與回應內容前面 400 字，方便排查。
- Hermes gateway 環境中 `codegraph` MCP 因 PATH 問題連不上（與本工具無關）。

## 開發 / 測試

```bash
cd /root/8way-ezorder
.venv/bin/python -m pytest -q                 # 離線單元測試
EZORDER_LIVE=1 .venv/bin/python -m pytest -q  # 加測唯讀 API（門市/菜單/選項/時段/試算）
```

主要檔案：

- `ezorder/client.py`：curl_cffi HTTP client、API 端點
- `ezorder/service.py`：菜單/選項/時段/試算/建單/LINE Pay 流程
- `ezorder/state.py`：本機訂單紀錄
- `ezorder/mcp_server.py`：FastMCP MCP server
- `ezorder/cli.py`：CLI
- `tests/test_core.py`：單元與 live 唯讀測試
