# Plan: 寫回成功留時間戳記（`<item>.persisted`）＋靜默略過要出聲

## 問題（2026-12-02，master `2eade995`）

user 回報：**零星**有 item 整個退回到大約 7 天前的狀態；大部分 item 正常。線上用的是 hosted sandbox
（`kind: http`）＋ host 管的 NFS 存檔（`SANDBOX_HOST_NFS_ROOT`）。

查下來，「備份到底有沒有成功、是不是最新的」這兩個問題**目前沒有任何東西能回答**：

| 事實 | 來源 |
|---|---|
| live 檔案在 host pod 自己的磁碟（`SANDBOX_HOST_ROOT/<rid>/root`），NFS 只是存檔；host 重啟 live 就沒了 | `deploy/sandbox-host.example.yaml`、`nfs_archive.py` 模組說明 |
| host 收到 SIGTERM / `/drain` 只拒絕新建，**不寫回** | `sandbox-host/src/sandbox_host/__main__.py:138`、`app.py` 的 `/drain` |
| 寫回全由 API 驅動：每 5 秒 `mirror_warm`（只加不刪）、turn 結束 `flush`（`--delete`）、API 關機 `close_all` | `api/app.py:546`、`api/registry.py` |
| 寫回**成功不留任何紀錄**：app 端只有寫回**之前**的 INFO / DEBUG，host 的 rsync 成功不出聲 | `sandbox/http_client.py:551`、`registry.py` 的 `_writeback`、`nfs_archive.py` 的 `persist` |
| 三種情況回 204、實際上什麼都沒寫、**一行 log 都沒有**：沒有 `.ready`、host 不知道 rid 屬於哪個 item、`--delete` 因來源是空的被降級成只加不刪 | `app.py` 的 `_HostController.persist`、`nfs_archive.py` 的 `_would_wipe` |
| turn 結束那次寫回（唯一會同步刪除的那次）失敗被 `contextlib.suppress(Exception)` 吞掉 | `api/turns.py:1809` |
| warm session 只檢查快取的 handle 活不活，**不比對它是不是目前的共用位址**；舊的那份 sandbox 若還活著，會繼續被拿來寫回 | `api/registry.py` 的 `ensure_handle` |

線上 2026-12-02 用 `check_live.py` 實測：當下所有活著的 sandbox 都正常（沒有雙份、沒有會改舊的、都有 ready、沒有積壓）。
**退回的根因還沒在線上被證實**，這份計劃不修根因，只讓下次發生時看得到。

## 決定（grill，2026-12-02）

| # | 問題 | 決定 | 理由 |
|---|---|---|---|
| Q1 | 時間戳記給誰看 | **只給維運**：NFS 上留檔，由檢查腳本讀 | 要解決的是「維運能不能判斷備份成功、是否最新」；使用者端的顯示等這個證明可靠再說 |
| Q2 | 要不要順便補靜默略過的 warning | **要**，三種各一行 WARNING | 時間戳記只說「多久沒成功」，說不出為什麼；同一段程式、同一個問題 |
| Q3 | 檢查腳本要不要進 repo | **要**，放 `sandbox-host/scripts/`，附 pytest，`docs/deployment.md` 補 rollout 前步驟 | 放在 repo 外會跟程式脫節（今天 token／proxy／symlink 就來回改了好幾版） |
| — | token header | 固定 `x-sandbox-host-token`，值從 `HOST_TOKEN` 讀 | user 指定；對不驗證的 host 多送一個 header 無害，所以 master 版和線上版同一支腳本 |

## 設計

### `<item>.persisted`（host 寫）

- **位置**：NFS 根目錄、`<item>.gen` 旁邊，**不在** `<item>/` 樹裡。放在樹裡會被還原進使用者的 workspace、出現在檔案樹，下一次 `--delete` 對齊還會把它刪掉。
- **時機**：`NfsArchive.persist` 的 rsync **成功之後**才寫；rsync 失敗時保留上一次成功的內容。stamp 回答的是「最後一次**成功**」，不是「最後一次嘗試」（`.gen` 的 mtime 已經是「最後一次開始」）。
- **內容**（JSON）：`ts`（UTC ISO）、`rid`（寫入的 sandbox）、`pod`（host 的 hostname）、`delete`（是否要求對齊）、`reconciled`（是否真的帶 `--delete`）、`gen`。
- **寫法**：tmp ＋ `os.replace`，tmp 名字帶 uuid（`<item>.persisted.<uuid>.tmp`）。同一個 item 的兩次寫回沒有排序，共用 tmp 名會讓第二個 rename 找不到檔（`.gen` 在 plan-archive-pack P7 踩過）。
- `_HostController.persist` 把 `rid` 當 `writer` 傳進去。雙份 sandbox 交替寫存檔正是要抓的情況，只有寫入者的 rid 分得出來。

### 三種靜默略過的 WARNING（host）

| 情況 | 位置 |
|---|---|
| sandbox 沒有 `.ready` | `_HostController.persist` |
| 有存檔、但 host 對不出這個 rid 的 item（匿名建立，或不認得的 handle） | `_HostController.persist`；**沒設存檔不記**——那是部署的選擇，不是掉了寫回 |
| 要求 `--delete` 但被安全閥降級（live 是空的、存檔不是） | `NfsArchive.persist` |

host 不設 log level，WARNING 以下進不了 pod log，所以用 WARNING。卡在這種狀態的 sandbox 會每 5 秒（mirror 週期）記一行：只有壞掉的才會出聲，接受。

### 刪除 item（app 端）

`NfsTreeFileStore.purge` 的 `_BESIDE_RE` 加上 `.persisted` 和它的 tmp，否則刪掉 item 會留下孤兒檔。oracle 照舊是 host 真正的 `NfsArchive`（`tests/filestore/test_nfs_tree_purge_pack.py`）。

### 檢查腳本（`sandbox-host/scripts/`）

只用標準函式庫、單一檔案，在 host pod 裡以 `python - < script` 執行（不 import `sandbox_host`，因為線上的 host 是另一個版本）。

| 腳本 | 在哪跑 | 回答什麼 |
|---|---|---|
| `check_live.py` | 每台 host pod 各一次 | 每個活著的 sandbox：`ready`、`unbacked`（live 比存檔新）、`would_roll_back`（live 比存檔舊）、stamp 的年紀、最後寫入者是不是自己 |
| `check_packs.py` | 任一台 host pod 一次 | 冷 item：目前 gen 的 pack 是否比樹舊（重開會解出舊版） |
| `summarize.py` | 維運自己的電腦 | 彙整各 pod：雙份、會改舊、沒 ready、積壓、stamp 太舊或寫入者不是自己、**查詢失敗的 pod**（帶 `status` / `error` 的列也要列出，第一版漏了這個） |

腳本連自己的 `localhost:8000` 要**略過 proxy**（`ProxyHandler({})`）：線上 pod 設了 `http_proxy`，`urllib` 會連 localhost 都送去 proxy，回 401（2026-12-02 本機重現）。

## 不在這次範圍

- `api/turns.py:1809` 吞掉 turn 結束寫回失敗——API 端、另一段程式，另外處理。
- 防止「舊的那份 sandbox 把 NFS 改舊」的真正修法（warm session 比對共用位址）——等 stamp 在線上抓到證據再決定。
- mirror 週期可調、host 關機時自己寫回。

## Phases

| Phase | 內容 | 判準 |
|---|---|---|
| P1 | host：`NfsArchive.persist(..., writer=)` 成功後寫 `<item>.persisted`；controller 傳 `rid` | 紅：成功寫回後 stamp 欄位齊全且在樹外；rsync 失敗時 stamp 不變（**突變**：把寫 stamp 移到 rsync 之前，恰好紅這一條）；經 HTTP 的 persist 帶出 `rid` |
| P2 | host：三種靜默略過各一行 WARNING | 紅：三種各一條；**對照組**：沒設存檔、一般的寫回（`delete` 真／假）不出聲 |
| P3 | app：`purge` 清掉 `.persisted` 和它的 tmp | 紅：host 真正的 `NfsArchive` 產生的 stamp 與「寫到一半掛掉」的 tmp，purge 後根目錄為空；別的 item 的 stamp 不動 |
| P4 | `sandbox-host/scripts/` 三支腳本＋pytest（subprocess 執行腳本本身、假的 host 目錄與 `/sandboxes` 服務） | 紅：四種狀態分得出；沒帶 `x-sandbox-host-token` 時假 host 拒絕；`http_proxy` 指向死位址仍能連到自己；stamp 年紀與寫入者；summarize 列出查詢失敗的 pod |
| P5 | `docs/deployment.md` rollout 前確認備份的步驟；`docs/migrations.md` 一筆（行為改變、無 knob） | `mkdocs --strict`、`tests/docs/` |

## Rollout 注意

- 不加任何設定、不改 API ↔ host 的協定（`writer` 是 host 內部參數）。
- 新 host ＋ 舊 app 並存時，舊 app 的 purge 不認得 `.persisted`，期間刪掉的 item 會留下一個小的孤兒 stamp。無害；想避免就**先滾 app、再滾 host**——這也正是 sandbox 不掉資料的順序（host 關機不寫回，要讓 API 的 `close_all` 先寫）。

## 執行狀態

- P1–P3：已完成（branch `feat/host-persist-stamp`）。
- P4–P5：進行中。
