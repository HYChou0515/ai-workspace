# Plan: API 少算、少問——內建工具說明快取＋同時的探活只問一次＋每分鐘成效摘要

## 問題（2026-12-29）

線上 API 很慢：打開頁面、看檔案樹都要等，問 AI 時常 500／502／503；已開到一百多個 pod，infra 說不能再加。

## 量到的事實（本機，同一份程式、同一套壓測，`$CLAUDE_JOB_DIR/tmp/perf/`）

兩套 stack 各自一份 app＋一份 sandbox-host（`kind: http`、host 管寫回、本機資料夾當 NFS），Postgres 各一個 DB；
20 個 item（各 300 個原始碼檔、3000 檔的 `node_modules`、800 檔的 `.venv`），40 人同時開 item 頁面 90 秒，
每 5 次從終端機跑一個指令。`perf_trace` 開著，`py-spy` 取樣 20 秒。

| 量到的 | 數字 | 來源 |
|---|---|---|
| #1043 前後（`2eade995` vs `78f3fa53`）的檔案樹 p50 | 3722 ms vs 3450 ms | 壓測輸出 |
| API process 的 CPU | 103–107%（一顆核心滿） | `top`，壓測中取 4 次 |
| sandbox-host process 的 CPU | 19–47% | 同上 |
| host 的 `/healthz`（不做事的路由）在壓測中 | p50 2 ms、max 39 ms | `probe_host.py` |
| `perf_trace` 把請求時間記在 sandbox 的比例 | 91% | `perf_summary.py` |
| API 的 CPU 有多少在 `GET .../tools` | 31.1%（`item_tools`→`picker_units`→`builtin_tool_descriptions`） | `py-spy`（1476 個樣本，其中 533 個取樣失敗、不在分母內） |
| 90 秒內 `perf_trace` 記到的 `exists` 呼叫（只算超過 500 ms 的請求；探活 `exists(h, "/")` 之外也含查單一路徑的） | 4870 | `perf_summary.py` |

讀法：host 早就回了，是 API 這一顆核心忙到沒空處理回應；`perf_trace` 的 sandbox 時間裡大部分是 API 自己在排隊。
#1043 前後沒有差別，所以線上的變慢在 app 的程式碼裡找不到原因（本機沒有線上的 NFS、資料量、網路，那些量不到）。

`builtin_tool_descriptions()`（`agent/tools.py`）每次都對每個內建工具跑 `function_tool(...)`——用 pydantic 重新產生
JSON schema 只為了讀它的 description（同檔 `builtin_tool_names` 的 docstring：約 40 ms）。前端每開一個 item 頁面就呼叫
一次 `GET .../tools`。內建工具在 import 完之後不會再變（兩處改 docstring 的都在模組最外層、`_IMPLS` 只被讀）。

## 目標的順序（user，2026-12-29）

1. **不能搞壞任何東西，尤其是帶進破壞性的機制。**
2. 其次才是解決問題。

所以這次只做「結果跟現在相同，只是少算或少問」的改動（P2 的例外見 D2：共用的答案最多早一次探活），而且**預設關閉**：新版上線、開關不開，行為與現在完全相同。

## 決定

| # | 決定 | 理由 |
|---|---|---|
| D1 | 內建工具說明算一次、之後重用（`WORKSPACE_PERF_TOOLS_CACHE=1` 才開） | 輸入是 import 時就固定的資料；回傳的是一份新的 dict，呼叫端改它不會改到快取 |
| D2 | 同一個 item、同一瞬間的 `exists` 探活共用一個正在進行中的呼叫（`WORKSPACE_PERF_PROBE_COALESCE=1` 才開） | **不記住答案**：呼叫結束就丟，下一個操作重新問。`files/facade.py:345` 記著「每次都問」是刻意的，因為探活也是「沙盒不見就重建」的觸發點；共用同一次「進行中」的探活不改這件事：晚到的操作拿到的是它到之前已經發出、還沒回來的那一次的答案（最早不超過一次探活的時間，等於網路慢一點），`SandboxNotFound` 照樣交給每個操作各自去重建 |
| D3 | 每個 process 每分鐘印一行 `perf-summary`，預設開 | 不開 `perf_trace` 也能比較：開關狀態、這一分鐘用了幾秒 CPU、請求數、5xx 數、幾個主要路由的 p95。只多一行 log，不改任何行為；量測本身失敗不影響請求 |
| D4 | 開關用環境變數（跟 `WORKSPACE_PERF_TRACE` 同一種） | 金絲雀只要在少數 pod 加 env，不必另一份 configmap；拿掉 env 重啟就回到原狀，不必重新發佈 |
| D5 | 上線分兩步：先全部換新版、開關都關（拿到基準）；再開金絲雀 | 舊版沒有 `perf-summary`，兩組沒有同一把尺 |

## 不做的事（這一份）

| 不做 | 理由 |
|---|---|
| 一個 pod 跑多個 worker process | 它不是少算，是新的分流機制。凡是依賴「同一個 item 落在同一個 process」的（同一對話一次一個 turn、插話、notebook kernel、KB 聊天的即時串流——KB 的 turn engine 沒接 event bus），在 process 之間隨機分配時會壞，而且是悄悄寫壞資料的那種壞法（同一對話兩個 turn、訊息存檔互相覆蓋）。線上的路由我看不到，不能假設它是 sticky。先量這份的效果，不夠再另寫計劃 |
| 把同步的 specstar 呼叫移到別的 thread | 有些地方靠「讀和寫之間沒有 `await`」避免互相覆蓋（例如存聊天訊息沒有 CAS）；整批移走會寫壞資料 |
| 快取 `discover_catalog`／`find_work_item`／`schedule_listing` | 它們讀的是 item 自己的資料，會變，不是靜態的 |

## Phases

- **P1** D1：`builtin_tool_descriptions` 的快取＋開關。測試走 `GET /a/{slug}/items/{id}/tools`：開關開時第二次請求不再呼叫
  `function_tool`；開或關，回傳內容都和逐一重算的一樣（重算是對照組）。
- **P2** D2：`WorkspaceFiles._warm` 的探活共用＋開關。測試：同一 item 同時多個操作只打一次 `exists`；探活結束後的下一個操作會再問；
  `SandboxNotFound` 時每個操作仍各自走原本的重建路；開關關時每個操作各問一次（跟現在一樣）。
- **P3** D3：每分鐘一行 `perf-summary`。測試：真的 app 的請求會出現在那一行（開關、CPU 秒數、請求數、5xx）；百分位、5xx 的算法、串流只計次數用單元測試；量測出錯不讓請求、也不讓 app 啟動失敗。
- **P4** 文件：`docs/migrations.md` 條目（兩步上線、金絲雀怎麼開、怎麼比較、怎麼收回）、`docs/configuration.md` 三個環境變數、
  本機用同一套壓測量開關開／關的差別，數字寫進 PR。
