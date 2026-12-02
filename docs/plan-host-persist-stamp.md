# Plan: 備份看得見（`<item>.persisted`）＋環境不備份、每次重建

兩個部分，同一個來源：hosted sandbox（`kind: http`）的東西**哪些跟著 item 走、哪些只屬於一個 sandbox**，
目前既看不到、也沒有一條一致的規則。

- **Part A（P1–P5）**：寫回成功留時間戳記，靜默略過要出聲，檢查腳本進 repo。
- **Part B（P6–P11）**：`node_modules`／`.venv` 這類環境不備份、每個新 sandbox 重建；快取跨 sandbox 交接要正確；快取壞了只會變慢。

---

# Part A：備份看得見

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
**退回的根因還沒在線上被證實**，Part A 不修根因，只讓下次發生時看得到。

## 決定（grill，2026-12-02）

| # | 問題 | 決定 | 理由 |
|---|---|---|---|
| A1 | 時間戳記給誰看 | **只給維運**：NFS 上留檔，由檢查腳本讀 | 要解決的是「維運能不能判斷備份成功、是否最新」；使用者端的顯示等這個證明可靠再說 |
| A2 | 要不要順便補靜默略過的 warning | **要**，三種各一行 WARNING | 時間戳記只說「多久沒成功」，說不出為什麼；同一段程式、同一個問題 |
| A3 | 檢查腳本要不要進 repo | **要**，放 `sandbox-host/scripts/`，附 pytest，`docs/deployment.md` 補 rollout 前步驟 | 放在 repo 外會跟程式脫節（當天 token／proxy／symlink 就來回改了好幾版） |
| A4 | token header | 固定 `x-sandbox-host-token`，值從 `HOST_TOKEN` 讀 | user 指定；對不驗證的 host 多送一個 header 無害，所以 master 版和線上版同一支腳本 |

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
| `summarize.py` | 維運自己的電腦 | 彙整各 pod：雙份、會改舊、沒 ready、積壓、最後寫入者不是自己、**查詢失敗的 pod**（帶 `status` / `error` 的列也要列出，第一版漏了這個） |

腳本連自己的 `localhost:8000` 要**略過 proxy**（`ProxyHandler({})`）：線上 pod 設了 `http_proxy`，`urllib` 會連 localhost 都送去 proxy，回 401（2026-12-02 本機重現）。

---

# Part B：環境不備份、每次重建

## 問題（2026-12-02，同一天 user 回報）

三個現象，同一個來源：**跨 sandbox 留下來的東西，記住了只屬於某一個 sandbox 的身分**。

| 現象 | 跨 sandbox 留下來的 | 換 sandbox 就變的 | 來源 |
|---|---|---|---|
| WUI 重新建置／AI 跑 pnpm：`ERR_PNPM_ABORTED_REMOVE_MODULES_DIR_NO_TTY` | `node_modules`（在 workspace 裡，host 的 rsync **沒有任何排除**，所以有備份有還原），裡面的 `.modules.yaml` 用絕對路徑記著 store | store 預設在 HOME 底下，HOME 是 `<SANDBOX_HOST_ROOT>/<rid>/.home`，**路徑帶 rid** | `local_process.py:1236`；線上 AI 的診斷與此一致 |
| `uv sync` 失敗：`…/.uv-cache/<item>/sdists-v9/.git: Permission denied`，該 item 所有 exec 被擋，要管理員手動刪快取 | `.uv-cache/<item>`（依 item 保留） | 執行的 **uid**（從池子借、用完還）；交接時只 chown 最上層目錄，裡面的檔案還是上一個 uid 的 | `local_process.py:1253`、`isolated_process.py:415-421`、`:329` |
| AI 寫的設定「同一個 sandbox 有效，重啟就沒了」 | 無 | `~`（`.home`）整個跟著 sandbox 消失（#393 的設計） | `local_process.py:1226-1236` |

兩個會變的東西要分清楚：**rid** 是目錄名稱的一部分，造成**路徑**問題；**uid** 是檔案擁有者，造成**權限**問題。
還原 workspace 時 uid 不是問題（host 還原後 `reown`）；出問題的是 workspace 外面、跨 sandbox 留下來的快取。

另外兩個事實：

| 事實 | 來源 |
|---|---|
| `.venv` 本來就不備份：在 workspace 外（`UV_PROJECT_ENVIRONMENT=<root>/<rid>/.venv`），每個 turn 的第一次 exec 先跑 `uv sync --frozen --inexact` 重建；sync 失敗就丟 `ProjectEnvError`，所以快取壞掉＝整個 item 不能用 | `local_process.py:1244`、`agent/python_env.py:85-164` |
| WUI 重新建置在 WUI 根目錄跑 `pnpm install`（有 lock 就 `--frozen-lockfile`）再 `pnpm run build`，不帶任何 `--config.*`，環境變數只有 item 的共用變數——所以專案 `.npmrc` 一定被讀到，按鈕本身沒有問題 | `api/wui_routes.py:144-148、398-408` |
| 線上有一份 AI 寫的 `.npmrc` 設了 `store-dir=/tmp/…`。hosted sandbox 沒有 jail，`/tmp` 是整台 host pod 共用的（#393）：跨使用者共用，換 uid 也寫不進去 | user 2026-12-02；CLAUDE.md #393 |

## 走過的死路

| 想法 | 為什麼不 |
|---|---|
| 靠 AI 在專案 `.npmrc` 寫對設定 | 把 WUI 押在模型記不記得；線上那份 `store-dir=/tmp` 就是 AI 寫的而且寫錯。平台自己跑的 `pnpm install`（WUI 建置）和已經壞掉的 item 也都碰不到 |
| 只設 `confirm-modules-purge=false` | 不中止了，但每換一次 sandbox 都刪掉整個 `node_modules` 重裝——備份了幾萬個路徑然後丟掉 |
| 平台把 pnpm store 固定在依 item 的路徑，讓還原的 `node_modules` 繼續有效 | 只解 pnpm 一個工具；`node_modules` 的備份成本照付；`.venv` 仍是另一套規則 |
| **全部備份**（`node_modules` 和 `.venv` 都跟著 workspace） | 好處是真的：「item 裡的東西全部原樣回來」，AI 少一層要理解的東西（user 提的）。但要先解**路徑問題**，而它沒有邊界：pnpm、venv 的 script 只是今天知道的兩個，任何工具都可能記絕對路徑，無法證明處理完了。幾萬個路徑也會拖慢每 5 秒一次的 checkpoint 和還原（plan-archive-pack 實測 NFS 約 0.65 ms／路徑）。**留到路徑固定之後**（見「之後」） |
| 讓 `~`（HOME）也備份 | 推翻 #393；HOME 裡大多是快取 |

## 決定（2026-12-02）

| # | 問題 | 決定 | 理由 |
|---|---|---|---|
| B1 | AI 寫的設定怎麼跨 sandbox 保留 | 寫進 workspace 的專案檔；HOME 維持不保留 | 設定屬於專案，看得到、有備份 |
| B2 | pnpm 由誰處理 | **平台**，不靠 AI | 見死路第一列 |
| B3 | 環境要不要備份 | **不備份，每個新 sandbox 從 lockfile 重建**；快取讓重建變快；快取壞了只會變慢 | 完全不碰路徑問題（舊環境不會被帶到新路徑），範圍小、可以證明是對的。user：「還是走 1 好了」 |

**一條規則**：環境是從 lockfile 算出來的東西。它不跟著 item 走；跟著 item 走的是 lockfile 和快取。

放棄的兩件事（要寫進使用者文件和 `exec` 的說明）：

- 沒寫進 lockfile 的套件，換 sandbox 就沒了（`uv pip install`、手改 `node_modules`）。要留就 `uv add`／`pnpm add`。
- host 重啟後的第一次開啟要重新下載：快取在 host pod 本機磁碟。

## 設計

### 1. 環境目錄不進存檔（host）

- 排除清單：任何深度的 `node_modules/` 和 `.venv/`。**只有這兩個**——`.git/` 等照舊備份（app 端舊 mirror 的 `DEFAULT_IGNORES` 排除更多，那是另一個用途，不沿用）。
- 三個地方用**同一個常數**：`persist` 的 rsync、`restore` 的 rsync、`pack` 的 tar。少一個就破功：打包檔帶著 `node_modules`，重開就把它解回來。
- 對齊（`--delete`）時用 `--delete-excluded`：既有存檔裡的 `node_modules` 在下一次對齊時被清掉，不必另外寫搬遷。
- `restore` 也排除：部署當下還沒對齊過的舊存檔，不會把舊的 `node_modules` 還原回來。
- `check_live.py` 的 dry-run 要帶同一份排除，否則每個有 `node_modules` 的 sandbox 永遠顯示「沒備份」。腳本不能 import host，所以清單在腳本裡重複一份，用 **parity test** 釘住（host 的常數是 oracle）。
- 不變的：硬碟額度照樣計入 `node_modules`（它真的佔磁碟，CLAUDE.md #538）；檔案樹照樣列出它。

### 2. pnpm store 依 item 固定（host，兩份 sandbox 程式同步）

- 每次 exec 設 `npm_config_store_dir=<SANDBOX_HOST_ROOT>/.pnpm-store/<item key>`，和 uv 快取同一個形狀（`_cache_key`：就是 item id）。環境變數優先於 `.npmrc`，所以專案裡寫錯的 `store-dir` 會被蓋過。
- 同時設 `npm_config_confirm_modules_purge=false`：沒有 TTY 的 sandbox 裡，「停下來問」等於失敗。有了第 1 點它平常用不到，是保險。
- jail 路徑（`kind: local` + `isolate`）：store 放 `/.home` 底下、跟 sandbox 一起消失，和 uv 快取在 jail 裡同一個取捨。
- `sandbox-host/` 和 `src/workspace_app/sandbox/` 兩份 `local_process.py`／`isolated_process.py` 都要改（CLAUDE.md：兩份同步）。
- 快取清理：`sweep_uv_cache` 那套（依大小上限、最久沒用的先清、正在用的不清）涵蓋 pnpm store，否則它無限長大。

### 3. 快取交接（host）

- `_own_cache`：最上層目錄的擁有者**不是**現在的 uid 時，把**整個目錄樹**轉過去；擁有者沒變時和現在一樣只動最上層，平常沒有額外成本。uv 快取和 pnpm store 用同一段。
- `_release_cache`（最後一個 sandbox 結束時交還給服務）對 pnpm store 同樣適用。

### 4. 快取壞了只會變慢（app）

- `ensure_project_env`：`uv sync` 失敗時，用不讀快取的方式重試一次；重試成功就繼續，並留一行 WARNING 指出是哪個 item 的快取有問題。兩次都失敗才丟 `ProjectEnvError`。
- 目的：快取的任何問題（擁有權、損毀、寫到一半）的代價是慢一次，不是「整個 item 不能用、要管理員動手」。

### 5. 讓 AI 知道規則（app）

- `exec` 工具的說明加上（正面寫法）：專案檔（`.npmrc`、`pyproject.toml`／`uv.toml`、不加 `--global` 的 `git config`）跟著 item 保留；Python／Node 套件用 `uv add`／`pnpm add` 加進專案才會在下次重建時回來。
- 照 CLAUDE.md，要有 live check 或 `skill_eval` 的對照組證明模型真的照做。

## 動手前要先量／先驗的（都還沒做）

這些是推論，不是量過的事實。任何一項不成立就回來改設計，不硬做。

| # | 假設 | 怎麼驗 |
|---|---|---|
| V1 | pnpm 認 `npm_config_store_dir`、`npm_config_confirm_modules_purge` 這兩個環境變數，而且優先於專案 `.npmrc` | 真的 pnpm：`.npmrc` 寫別的 `store-dir`，看 `.modules.yaml` 記的是哪個 |
| V2 | 重現線上的錯誤：store 換了路徑、沒有 TTY → `ERR_PNPM_ABORTED_REMOVE_MODULES_DIR_NO_TTY` | 真的 pnpm，本機目錄當依賴；這是 P7 的紅燈 |
| V3 | 有快取時重建夠快：沒有 `node_modules`、store 是滿的，`pnpm install --frozen-lockfile` 是秒級；`uv sync` 同理 | 拿一個典型的 WUI 專案和一個典型的 `pyproject.toml` 量 |
| V4 | 換 uid 後整棵 chown 的成本可接受 | 量一個典型大小的快取（檔案數 × 每次 chown） |
| V5 | uv 有「這一次不讀快取」的做法，而且壞掉的快取不會讓它在讀設定階段就失敗 | 真的 uv，用一個擁有者不對的快取重現線上的錯誤，再試重試的指令 |
| V6 | rsync 的 `--exclude` ＋ `--delete-excluded` 對任何深度的 `node_modules/` 行為如預期，tar 的 `--exclude` 寫法等價 | 真的 rsync／tar（`test_nfs_archive_integration.py` 的寫法） |

## 之後（不在這份計劃）

- **路徑固定，再談全部備份**：讓同一個 item 的 sandbox 永遠出現在同一個路徑（線上開 jail——workspace 永遠是 `/root`、HOME 永遠是 `/.home`；或 sandbox 目錄改用 item 命名，但要重新設計 #366 的雙份競爭）。路徑固定之後，「item 裡的東西全部原樣回來」才是簡單而且不會錯的。
- 快取放到跨 host pod 共用的位置，省掉 host 重啟後的重新下載。
- `api/turns.py:1809` 吞掉 turn 結束寫回失敗。
- 防止「舊的那份 sandbox 把 NFS 改舊」的真正修法（warm session 比對共用位址）——等 stamp 在線上抓到證據再決定。
- mirror 週期可調、host 關機時自己寫回。

---

# Phases

| Phase | 內容 | 判準 |
|---|---|---|
| P1 | host：`NfsArchive.persist(..., writer=)` 成功後寫 `<item>.persisted`；controller 傳 `rid` | 紅：成功寫回後 stamp 欄位齊全且在樹外；rsync 失敗時 stamp 不變（**突變**：把寫 stamp 移到 rsync 之前，恰好紅這一條）；經 HTTP 的 persist 帶出 `rid` |
| P2 | host：三種靜默略過各一行 WARNING | 紅：三種各一條；**對照組**：沒設存檔、一般的寫回（`delete` 真／假）不出聲 |
| P3 | app：`purge` 清掉 `.persisted` 和它的 tmp | 紅：host 真正的 `NfsArchive` 產生的 stamp 與「寫到一半掛掉」的 tmp，purge 後根目錄為空；別的 item 的 stamp 不動 |
| P4 | `sandbox-host/scripts/` 三支腳本＋pytest（subprocess 執行腳本本身、假的 host 目錄與 `/sandboxes` 服務） | 紅：四種狀態分得出；沒帶 `x-sandbox-host-token` 時假 host 拒絕；`http_proxy` 指向死位址仍能連到自己；stamp 由 host 真正的 `NfsArchive` 寫出再讀回（parity）；summarize 列出查詢失敗的 pod |
| P5 | `docs/deployment.md` rollout 前確認備份的步驟；`docs/migrations.md` 一筆（行為改變、無 knob） | `mkdocs --strict`、`tests/docs/` |
| P6 | host：快取交接——擁有者不對時整棵轉移 | 紅：兩個不同 uid 依序用同一個 item 的快取，第二個寫得進深層檔案；**突變**：改回只 chown 最上層，恰好紅這一條；擁有者沒變時不走整棵（對照組） |
| P7 | host＋app 兩份 sandbox：pnpm store 依 item 固定、`confirm_modules_purge=false`；清理涵蓋 pnpm store | 紅：V2 的重現（真的 pnpm，integration）在沒設定時中止、設定後通過；exec 的環境帶這兩個變數（兩份程式各一條，parity）；sweep 清得掉沒在用的 store、不清正在用的 |
| P8 | host：`node_modules/`、`.venv/` 不進存檔——persist／restore／pack 同一個常數；對齊時清掉存檔裡既有的；`check_live.py` 帶同一份排除 | 紅：persist 後存檔沒有它們（任何深度）；既有存檔對齊後被清掉；舊存檔還原不帶回；pack 不含；三處各自突變（拿掉排除）各恰好紅一條；腳本的清單與 host 常數的 parity |
| P9 | app：`uv sync` 失敗時不讀快取重試一次 | 紅：第一次失敗、重試成功 → 不丟例外、有一行 WARNING；兩次都失敗 → `ProjectEnvError`；第一次就成功 → 只跑一次（對照組） |
| P10 | app：`exec` 工具說明加上規則；live check | 對照組（沒有這句說明）不通過、有說明通過，才算量到東西 |
| P11 | 文件：`docs/deployment.md`、使用者說明、`docs/migrations.md`；在 `plan-archive-pack.md` 標題下標註被本計劃推翻的決定（「還原整份存檔、不做排除」） | `mkdocs --strict`、`tests/docs/`（標註格式有守衛） |

Part B 的每個 phase 動手前，先做完上面對應的 V 項。

# Rollout 注意

**Part A**

- 不加任何設定、不改 API ↔ host 的協定（`writer` 是 host 內部參數）。
- 新 host ＋ 舊 app 並存時，舊 app 的 purge 不認得 `.persisted`，期間刪掉的 item 會留下一個小的孤兒 stamp。無害；想避免就**先滾 app、再滾 host**——這也正是 sandbox 不掉資料的順序（host 關機不寫回，要讓 API 的 `close_all` 先寫）。

**Part B**（行為改變、沒有 knob，要進 `docs/migrations.md`）

- 部署後，每個 item 下一次開啟時 `node_modules` 不會回來，第一次 `pnpm install` 要完整安裝一次（那時 store 還是空的）。之後才是從 store 重建。
- 既有存檔裡的 `node_modules` 在各 item 下一次對齊時消失；NFS 用量會明顯下降，不需要手動清。
- 線上那些 AI 寫的 `.npmrc` 裡的 `store-dir=/tmp/…` 會被平台的環境變數蓋過，不必逐一修改；`/tmp` 底下留下的舊 store 可以手動刪。
- 壞掉的 uv 快取：P6 上線後下一次 exec 會自己修好，不必再手動刪。

# 執行狀態（2026-12-02）

- P1–P3：已完成並 commit（branch `feat/host-persist-stamp`，`7048a24f`）。
- P4：進行中，**未 commit**。`check_live.py`、`check_packs.py` 與它們的測試已通過；`summarize.py` 的兩個測試已寫好、**是紅的**，腳本還沒寫。
- P5–P11：未開始。Part B 依 user 指示先只寫計劃，不動手。
