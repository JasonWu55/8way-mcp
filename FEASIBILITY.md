# ezorder.8way.com.tw/0321 自動點餐 + AI 助理付款可行性評估

評估日期：2026-12-29

## 結論

- **自動點餐：技術上可行。** ezorder 是 Vue SPA，前台使用一組沒有公開文件的 JSON API，查菜單、選項、取餐時段、建立訂單都不需要會員登入（guest checkout，外帶自取只要手機 + 取餐時間）。但站點前面有 Akamai 防護（一般 curl 會 403，需瀏覽器 TLS/指紋或真實瀏覽器），且這些是內部 API，可能改版或限制流量。
- **信用卡付款：可自動化到「建立付款交易、產生付款頁」，但最後的卡號輸入與 3D Secure OTP 應由使用者在聯合信用卡中心（NCCC）的 hosted 付款頁完成。** 卡號、CVV 不應經過 LLM 或我們的伺服器（PCI DSS），OTP 也會寄到持卡人手機。建議做成「AI 助理點餐 → 使用者確認 → 助理產生付款頁/連結 → 使用者在 NCCC 頁面刷卡+OTP → 助理自動確認並回報取餐號」。

## 門市資訊（`GET /api/store/listBy/0321`）

| 欄位 | 值 |
|---|---|
| 門市 | 八方雲集 新莊中誠店 |
| `storeId` | `2420020` |
| `posid` | `0321` |
| 地址 | 新北市新莊區中港路379號 |
| 電話 | 02-2279-8146 |
| 營業時間 | 每日 10:30–20:30（`currentCookingTime` = 20 分） |
| 付款方式 | `APPLEPAY`, `CREDITCARD`, `EASYPAY`, `GOOGLEPAY`, `JKOPAY`, `LINEPAY`, `PXPAY` |
| 發票 | 支援手機載具 / 統編（`eInvoice`=1） |

## 實際 API 流程（由官網 JS bundle 拆解 + 唯讀實測）

1. `GET /api/store/listBy/0321` → 門市資料、`storeId`、`posid`、付款方式。
2. `GET /api/storeMenu/menu/2420020` → 菜單（`prodId`, `prodName`, `price`, `valueOption`, `isSause`, `isSplit`, ...）。
3. `GET /api/storeMenu/productValueAdd/2420020/{prodId}` → 產品選項群組。
   - `valueOption` 以逗號分隔，每群組一個數字；`1` = 該群必選（例如套餐口味／配菜），`0` = 選填。
4. `GET /api/store/currentCookingTime/2420020`、`GET /api/store/timeOptions/2420020/1` → 可取餐時段（timestamp）。
5. `POST /api/order/discount`，body `{"products":[{"prodId":"PS00000001","amount":10}]}` → 折扣金額。
6. `POST /api/order/add2/2420020` → 建立訂單，回傳 `orderId`。前端送出的欄位大致為：
   `userId`（訪客可為 `null`）、`posid`（`"0321"`）、`storeName`、`userName`、`mobile`（外帶自取必填，09 開頭）、`address`、`tableNo`（內用）、`pickupDate` / `pickupTime`（時段 timestamp）、`pickupType`（`1`=外帶自取）、`mobileVAT`、`companyVAT`、`memo`、`products`（`prodId`, `prodName`, `amount`, `price`, `unit`, `prodValues`）、`totalPrice`、`payType`（`"CREDITCARD"`）。
7. `POST /payment/nccCredit2` `{"type":"REQUEST","storeId":"2420020","orderId":"..."}` → 回傳 `transId`。
8. 瀏覽器以 form POST 到 `https://nccnet-ec.nccc.com.tw/merchant/HppPlugin`，只有一個 hidden `transId`。**信用卡卡號與 OTP 在此 NCCC 頁面（iframe/導頁）完成**，商店端拿不到卡號。
9. `POST /payment/nccCredit2` `{"type":"CONFIRM","storeId":"2420020","orderId":"..."}` → 回傳取餐號 `pickupNo` / `posOrderId` 等訂單結果。
10. `GET /api/order/status/{orderId}`（付款/取餐進度）、`GET /api/order/orderlist/{userId}`（會員訂單）。

> 備註：以上為拆解與唯讀/假 ID 探測結果，**沒有實際送出有效訂單或刷卡**，以免留下未付款訂單。`add2` 與 `nccCredit2` 對假 `orderId` 都回 `{"code":91001,"message":"pay fail"}`，API 呼叫本身沒有帶 Authorization 標頭。

## 建議架構

```text
使用者 (LINE / Telegram / Web AI 助理)
        │ 自然語言：「新莊中誠店，招牌鍋貼 10 顆 + 酸辣湯，20:00 自取」
        ▼
AI 助理 / MCP tools
  ├─ search_menu(store, keyword)
  ├─ get_product_options(prodId)        # 必選/選填選項
  ├─ get_pickup_slots(store, date)
  ├─ quote_cart(items)                  # 自動算折扣、總價
  ├─ create_order(cart, user info, time) # 需使用者明確確認才呼叫
  ├─ start_credit_payment(orderId)      # 取得 transId，產生 NCCC hosted 付款頁
  └─ confirm_payment(orderId) / poll_status
        │
        ▼
我們的付款中轉頁（自動 POST transId 到 NCCC HPP）
        │ 使用者在 NCCC 頁面輸入卡號 + OTP
        ▼
NCCC 授權完成 → CONFIRM → 取餐號回傳給助理
```

### 關鍵設計原則

1. **不要儲存或讓 LLM 看到卡號/CVV**：使用 NCCC hosted page，商店與助理都碰不到卡資料，也避免 PCI 範圍。
2. **OTP 是無法全自動的關卡**：台灣信用卡線上交易多需 3DS 簡訊 OTP；即使有卡片資料，仍需要使用者手機。若真的要到「完全無人介入」，只能走 tokenized wallet（Apple Pay / Google Pay / LINE Pay，但仍需裝置解鎖或 App 確認）或與收單行申請特殊免驗流程，不能保證。
3. **下單前一定要二次確認**：`add2` 會真的在門市產生訂單（未付款可能佔用/被取消），AI 助理應先顯示明細、總價、取餐時間讓使用者確認。
4. **防護與穩定度**：網站有 Akamai，請求要模擬瀏覽器（或使用 Playwright/真實 Chrome）；API 無正式文件，需做快取、錯誤處理、rate limit，並留意官網服務條款是否允許自動化存取。
5. **發票**：可帶 `mobileVAT`（手機載具）或 `companyVAT`（統編），需符合格式驗證。

## Apple Pay 可行性補充

- 門市與官網有啟用 Apple Pay（`payTypes` 含 `APPLEPAY`，merchant ID `merchant.8way.payment`），流程走 `/payment/applepay3`（`GETSESSION` → `PAYBYTOKEN`），`merchantCapabilities: ["supports3DS"]`。
- **Apple Pay 無法「傳一條連結／付款請求」給使用者**：`ApplePaySession` 只存在於 Apple 裝置的 Safari，商家驗證綁定網域（送出 `domainName: window.location.hostname`），且必須在 `ezorder.8way.com.tw` 結帳頁上觸發。官網也沒有「既有訂單的 Apple Pay 付款連結」；`PAYBYTOKEN` 是直接帶 `checkOutData` 與 Apple token 在結帳時一起建單（`orderId` 為 `null`）。
- 官網在 LINE 等 in-app browser 會強制導到外部瀏覽器，Apple Pay 按鈕也只在 Safari + Wallet 有卡時出現。
- 因此可行的是「人機協作」：助理先準備好餐點清單／在可用瀏覽器上把購物車填好，最後由使用者在 iPhone Safari 的 8way 結帳頁按 Apple Pay 並以 Face ID / Touch ID 確認（不需簡訊 OTP）。但 8way 不支援用 URL 預填購物車（購物車存在瀏覽器 localStorage），自動填入需要瀏覽器自動化或 iOS 捷徑／書籤腳本。
- 台灣也沒有像美國 Apple Cash 那樣的訊息轉帳功能，不能用 Apple Pay 直接「傳錢」給對方。

## LINE Pay 可行性補充

- 門市有啟用 LINE Pay（`payTypes` 含 `LINEPAY`），流程：
  1. `POST /api/order/add2/2420020`（`payType: "LINEPAY"`）→ `orderId`
  2. `POST /payment/linepay3`：
     ```json
     {
       "type": "REQUEST",
       "storeId": "2420020",
       "orderId": "...",
       "confirmUrl": "https://ezorder.8way.com.tw/0321?storeId=2420020&paytype=linepay&action=confirm",
       "cancelUrl": "https://ezorder.8way.com.tw/0321?storeId=2420020&paytype=linepay&action=cancel"
     }
     ```
     回傳 `data.info.paymentUrl.web` 與 `paymentUrl.app`。
  3. 使用者開啟 LINE Pay 付款頁（桌機用 `web`，手機可用 `app` scheme）並在 LINE Pay 內完成驗證/付款。
  4. LINE Pay 導回 `confirmUrl`，8way 前端再以 `{type:"CONFIRM", storeId, orderId}` 呼叫 `/payment/linepay3` 完成確認；之後可由 `GET /api/order/status/{orderId}` 查訂單結果與取餐號。
- **LINE Pay 是三者中最適合 AI 助理「傳連結給你」的**：助理可在使用者確認餐點後建單並取得 LINE Pay 付款 URL，直接傳到聊天室，使用者點開付款即可。付款驗證仍由使用者在 LINE Pay 完成，不是無人扣款。
- 注意事項：
  - 一定要先建立真實訂單才能取得付款 URL；未付款訂單會留在店端，需確認逾時/取消機制，且只能在使用者明確確認明細與金額後建單。
  - 付款 URL 有時效（LINE Pay 端與 8way 端的 TTL 需實測），過期需重新請求或重建訂單。
  - 收款方是八方雲集，退款/發票由八方處理；`confirmUrl` 是否能指向自己的網域需實測（官網目前指向 ezorder 自己的 `/0321?...`），較安全做法是讓使用者付完導回官網，助理再用 `status/{orderId}` 輪詢取餐號。
  - 若付款完成但導回確認失敗，需要例外處理（訂單未確認但已扣款），可能要人工向店家/LINE Pay 查詢。
  - 同樣受 Akamai 與內部 API 變動影響；正式使用前應確認服務條款。

### 三種支付方式比較

| 方式 | 可否由助理傳付款連結 | 使用者最後操作 | 卡資料經過助理/我方 | 備註 |
|---|---|---|---|---|
| 信用卡（NCCC HPP） | 可（用 `transId` 做中轉頁） | 輸入卡號 + 3DS OTP | 否（在 NCCC 頁面輸入） | 最通用，但步驟最多 |
| Apple Pay | 不可（無既有訂單付款連結） | 在 iPhone Safari 官網結帳頁按 Apple Pay + Face ID | 否（Apple token） | 限 Apple 裝置/Safari，免 OTP |
| LINE Pay | **可（後端直接回傳 paymentUrl）** | 點連結在 LINE Pay 驗證/付款 | 否 | 最適合聊天助理，需先建單、連結有時效 |

## 下一步選項

- **A（建議）**：做一個 MCP / CLI 原型（Node.js 或 Python），提供上面 tools，付款走 NCCC hosted 頁（人機協作 OTP）；用小額真實訂單驗證一次完整流程。
- **B**：用 Playwright/Chrome 驅動真實網站（可處理 Akamai 與 Apple/Google Pay），使用者在瀏覽器內完成卡號與 OTP。
- **C**：先只做「菜單查詢 + 購物車 + 建立訂單 + 付款連結」，把付款連結丟到 LINE/Telegram 讓使用者點開付款。

需要決定：要接哪個 AI 助理平台（MCP client、LINE Bot、Telegram Bot、或自己的 Web App）、付款頁要嵌入還是外開連結、以及要不要開始做 A 方案原型。
