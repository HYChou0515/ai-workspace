# Plan: 備份看得見（`<item>.persisted`）＋環境不備份、每次重建

兩個部分，同一個來源：hosted sandbox（`kind: http`）的東西**哪些跟著 item 走、哪些只屬於一個 sandbox**，
目前既看不到、也沒有一條一致的規則。

- **Part A（P1–P5）**：寫回成功留時間戳記，靜默略過要出聲，檢查腳本進 repo。
- **Part B（P6–P11）**：`node_modules`／`.venv` 這類環境不備份、新 sandbox 依 lock 檔重建（`.venv` 在環境啟動時，`node_modules` 在 `pnpm install` 時）；快取跨 sandbox 交接要正確；快取壞了只會變慢。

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

- 排除清單：任何深度、名字是 `node_modules` 或 `.venv` 的項目（比對名字，檔案或目錄都算，V6）。**只有這兩個**——`.git/` 等照舊備份（app 端舊 mirror 的 `DEFAULT_IGNORES` 排除更多，那是另一個用途，不沿用）。
- 四個地方用**同一個常數**：`persist` 的 rsync、`restore` 的 rsync、打包檔的建立（tar `-cf`）和解開（tar `-xf`）。少一個就破功：打包檔帶著 `node_modules`，重開就把它解回來。解開那一處是 review 第 1 輪補的：部署前由舊 host 打的打包檔裡有環境，而且在下一次 persist 之前一直是「目前世代」，回收過的 item 第一次重開讀的正是它。
- 對齊（`--delete`）時用 `--delete-excluded`：既有存檔裡的 `node_modules` 在下一次對齊時被清掉，不必另外寫搬遷。
- `restore` 也排除：部署當下還沒對齊過的舊存檔，不會把舊的 `node_modules` 還原回來。
- `check_live.py` 的 dry-run 要帶同一份排除，否則每個有 `node_modules` 的 sandbox 永遠顯示「沒備份」。腳本不能 import host，所以清單在腳本裡重複一份，用 **parity test** 釘住（host 的常數是 oracle）。
- 不變的：硬碟額度照樣計入 `node_modules`（它真的佔磁碟，CLAUDE.md #538）；檔案樹照樣列出它。

### 2. pnpm store 依 item 固定（只有 host）

- 每次 exec 設 `npm_config_store_dir=<SANDBOX_HOST_ROOT>/.pnpm-store/<item key>`，和 uv 快取同一個形狀（`_cache_key`：就是 item id）。環境變數優先於 `.npmrc`，所以專案裡寫錯的 `store-dir` 會被蓋過。
- ~~同時設 `npm_config_confirm_modules_purge=false` 當保險~~ **不做**（user 2026-12-02，V1）：pnpm 10.15.0 不從環境變數、也不從專案 `.npmrc` 讀這個設定，只認命令列參數；平台包一層 `pnpm` 加參數是為了罕見情況多一個要維護的機制。觸發條件已被消除：P8 讓舊 `node_modules` 不再被還原，P7 讓 store 路徑固定（環境變數優先於 `.npmrc`，AI 寫的 `store-dir` 也改不動）。剩下的觸發只有「image 升級 pnpm 主版本時，sandbox 裡剛好有活著的 `node_modules`」。
- jail 路徑（host 開了 userns jail 時）：store 放 `/.home` 底下、跟 sandbox 一起消失，和 uv 快取在 jail 裡同一個取捨。
- **只改 `sandbox-host/`**（review 第 1 輪推翻了原本「兩份都改」）：app 端（`kind: local`）的 sandbox 目錄就是 item 的（#345），HOME＝`{root}/{item}/.home`，pnpm 的預設 store 本來就依 item 固定。在那裡改成新路徑，反而讓部署當下還活著的每個 workspace 的 `node_modules` 一次性對不上新路徑，pnpm 卡在「要刪掉重裝嗎？」。app 端有一個測試釘住「不設」。快取交接（P6、第 1 輪修正後看第一層內容）兩份都有。
- pnpm 的預設 store 不一定在 HOME：有 `PNPM_HOME`／`XDG_DATA_HOME` 時跟著它們走，而那裡若和專案不在同一個檔案系統，就改用專案檔案系統的根目錄（實測：開發機上的 pnpm 安裝程式設了 `PNPM_HOME`，沒有平台設定時兩個 sandbox 都記成 `/tmp/.pnpm-store`）。線上 host 的錯誤，代表那裡是「預設落在 per-sandbox 的 HOME」的情況——列在下方待驗證。
- 快取清理：`sweep_uv_cache` 那套（依大小上限、最久沒用的先清、正在用的不清）涵蓋 pnpm store，否則它無限長大。**沒設上限時跟 uv 快取一樣不清**：pnpm store 以前跟著 sandbox 回收，現在依 item 留著，所以沒設上限的部署會多一份只增不減的快取（review 第 2 輪；migrations 的設定框寫明並建議設上限）。

### 3. 快取交接（host）

- `_own_cache`：快取**第一層內容**裡有任何一項的擁有者不是現在的 uid 時，把**整個目錄樹**轉過去；都是現在的 uid 時只動最上層，平常只多一次 `scandir`。最上層目錄本身不算訊號：每次 exec 都會把它轉給現在的 uid（review 第 1 輪）。uv 快取和 pnpm store 用同一段，兩份都有。
- 轉移**由下往上**走，第一層最後才轉：走到一半中斷（pod 死掉、出錯）時第一層還是舊 uid 的，下一次 exec 會重走；由上往下走的話，中斷後看起來已經轉完，深層的檔案永遠轉不過去（review 第 2 輪）。走的途中消失的項目略過，不中斷整次轉移。不跟著連結走，也不轉連結指向的東西。
- 轉移在 `exec` 的前置步驟（`_before_exec`）裡用背景執行緒跑，不在同步的 `_exec_argv` 裡：在那裡走整棵樹會讓同一台 pod 上所有 sandbox 停住（review 第 3 輪）。`_exec_argv` 遇到還沒交接好的快取不走、直接降級。
- `_release_cache`（最後一個 sandbox 結束時交還給服務）對 pnpm store 同樣適用。

### 4. 快取壞了只會變慢（app）

- `ensure_project_env`：`uv sync` 失敗時，用不讀快取的方式重試一次（不是 `--no-cache`，而是指到 workspace 外、先清空用完即刪的 `--cache-dir`——`--no-cache` 的暫存會落在 workspace 裡，review 第 3 輪）；重試成功就繼續，並留一行 WARNING 指出是哪個 item 的快取有問題。兩次都失敗才丟 `ProjectEnvError`，錯誤訊息同時列出兩次的原因。逾時（124）和找不到 `uv`（127）不重試：那兩種不是快取造成的，重試只會讓失敗多等一次（review 第 1 輪）。
- 目的：快取的任何問題（擁有權、損毀、寫到一半）的代價是慢一次，不是「整個 item 不能用、要管理員動手」。

### 5. 讓 AI 知道規則（app）

- `exec` 工具的說明加上（正面寫法）：專案檔（`.npmrc`、`pyproject.toml`／`uv.toml`）跟著 item 保留（`git config` 不列：app 端 mirror 不存 `.git/`，review 第 3 輪）；Python／Node 套件用 `uv add`／`pnpm add` 加進專案才會在下次重建時回來。
- 照 CLAUDE.md，要有 live check 或 `skill_eval` 的對照組證明模型真的照做。

## 動手前要先量／先驗的（結果見下方「實測結果」）

這些是推論，不是量過的事實。任何一項不成立就回來改設計，不硬做。

| # | 假設 | 怎麼驗 |
|---|---|---|
| V1 | pnpm 認 `npm_config_store_dir`、`npm_config_confirm_modules_purge` 這兩個環境變數，而且優先於專案 `.npmrc` | 真的 pnpm：`.npmrc` 寫別的 `store-dir`，看 `.modules.yaml` 記的是哪個 |
| V2 | 重現線上的錯誤：store 換了路徑、沒有 TTY → `ERR_PNPM_ABORTED_REMOVE_MODULES_DIR_NO_TTY` | 真的 pnpm，本機目錄當依賴；這是 P7 的紅燈 |
| V3 | 有快取時重建夠快：沒有 `node_modules`、store 是滿的，`pnpm install --frozen-lockfile` 是秒級；`uv sync` 同理 | 拿一個典型的 WUI 專案和一個典型的 `pyproject.toml` 量 |
| V4 | 換 uid 後整棵 chown 的成本可接受 | 量一個典型大小的快取（檔案數 × 每次 chown） |
| V5 | uv 有「這一次不讀快取」的做法，而且壞掉的快取不會讓它在讀設定階段就失敗 | 真的 uv，用一個擁有者不對的快取重現線上的錯誤，再試重試的指令 |
| V6 | rsync 的 `--exclude` ＋ `--delete-excluded` 對任何深度的 `node_modules/` 行為如預期，tar 的 `--exclude` 寫法等價 | 真的 rsync／tar（`test_nfs_archive_integration.py` 的寫法） |

### 實測結果（2026-12-02，本機 pnpm 10.15.0、uv、rsync、GNU tar）

| # | 結果 | 數字 |
|---|---|---|
| V1 | **一半不成立**。`npm_config_store_dir` 有效且優先於專案 `.npmrc`（✅）；但 `confirm-modules-purge=false` 從環境變數（`npm_config_`、`pnpm_config_`）**和專案 `.npmrc` 都讀不到**，只有命令列 `--config.confirm-modules-purge=false` 有效（❌）。user 線上那份 `.npmrc` 的這一行因此從未生效 | 五種管道各一次，對照組什麼都不設 |
| V2 | 觸發條件重現（store 路徑一變，pnpm 就判定要刪掉重裝）；但本機沒有 TTY 時是跳出確認後卡住或直接結束，**不是**線上的 `ABORTED_REMOVE_MODULES_DIR_NO_TTY`——線上的 pnpm 版本不是 10.15.0（image 是 `pnpm@^10`） | — |
| V3 | ✅ 有快取時重建是秒級 | pnpm（vite＋react，2,272 檔）：沒快取 1.9 s，store 滿、無 `node_modules` 0.43 s、下載 0；uv（numpy＋pandas，3,629 檔）：沒快取 1.1 s，快取滿、無 venv 0.04 s |
| V4 | ✅ 整棵 chown 可接受，而且只有換 uid 那次才做 | 4.6 GB、371,266 個項目約 1.5 s |
| V5 | ✅ 讀不了的快取讓 `uv sync --frozen --inexact` exit 2（`Permission denied (os error 13)`）；`--no-cache` 或換空快取重試都成功 | — |
| V6 | ✅ 任何深度都排除、長得像的保留；**`--delete-excluded` 是必要的**（只有 `--delete` 時存檔裡既有的那份留著）；rsync 的 `node_modules/` 只配目錄、tar 連同名檔案也配——實作改成兩邊都用名稱比對 | — |

另外量到、影響實作位置的一件事：**`uv cache prune` 會刪掉它不認得的子目錄**，所以 pnpm store 不能放進 uv 快取目錄，維持獨立的 `.pnpm-store/<item>`。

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
| P7 | host：pnpm store 依 item 固定（`<root>/.pnpm-store/<item>`）；交接、交還、清理、`cache_keys_present` 涵蓋它。app 端不改（設計 §2）。**不含** `confirm_modules_purge`（見設計 §2，V1） | 紅：真的 pnpm 經真的 exec 路徑（integration），同一個 item 的兩個 sandbox 記下同一個 store、就是平台給的那個；**對照組**：沒有平台的 store、host 環境也沒有 `PNPM_HOME`／`XDG_DATA_HOME` 時記成兩個；exec 環境帶它、同一個 item 字串相同；換 uid 整棵轉移；最後一個 sandbox 結束時交還；清理清得掉沒在用的、不清正在用的；準備失敗時不設、不出例外、有 log；app 端不設、HOME 依 item 相同 |
| P8 | host：`node_modules`、`.venv` 不進存檔——persist／restore／打包檔的建立與解開同一個常數；對齊時清掉存檔裡既有的；`check_live.py` 帶同一份排除 | 紅：persist 後存檔沒有它們（任何深度）；既有存檔對齊後被清掉；舊存檔還原不帶回；pack 不含；**舊 host 打的 pack 解開也不帶回**；四處各自突變（拿掉排除）各恰好紅對應的測試；腳本的清單與 host 常數的 parity |
| P9 | app：`uv sync` 失敗時不讀快取重試一次 | 紅：第一次失敗、重試成功 → 不丟例外、有一行 WARNING；兩次都失敗 → `ProjectEnvError`；第一次就成功 → 只跑一次（對照組） |
| P10 | app：`exec` 工具說明加上規則（`tools.py` 的 `EXEC_SETTINGS_LAST`，live check 直接 import 它）；live check `scripts/check_settings_survive_p10.py` | 對照組（沒有這句說明）不通過、有說明通過，才算量到東西。**結果**（本機 qwen3-14b，兩輪、每組 8 次，要模型「讓 pnpm 改用 mirror，下次啟動還要有效」）：對照組 2/8 留在專案（5 次用 `pnpm config set` 寫進 `~`、1 次沒設定），有說明 8/8 寫進專案 `.npmrc`。review 第 2、3 輪把文字改正（`node_modules` 不是啟動時重裝、拿掉 `git config`）後在最終文字上重量一次（每組 8 次）：對照組 2/8，有說明 5/8 留在專案（1 次寫進 `~`、2 次沒設定）——仍然有效，但比改正前的 8/8 低。單元測試守「說明真的送出去」，突變拿掉套用那一行恰好紅這一條 |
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

PR #1043（branch `feat/host-persist-stamp`，已合併：`78f3fa53`）。P1–P11 全部完成。P1–P3 是同一個 commit（在
這份計劃成形前寫的），之後每個 phase 一個：
P1–P3 `7048a24f`、P4 `a1f839e2`、P5 `c5496216`、P6 `5170f573`、P7 `cc610c8b`、P8 `14b4ab71`、
P9 `035a3d05`、P11 `69084e42`、P10 `0aa19161`；review 修正 `69607c44`（第 1 輪）、`e8907e95`（第 2 輪）、`bf9cc6e2`（第 3 輪）、P10 重量 `9f524a51`。V1–V6 的結果見上方「實測結果」；
V1 一半不成立，user 決定 P7 不加 `confirm_modules_purge` 保險（設計 §2）。

**仍需要 user 在線上驗證的前提**（線上設定看不到，以下都是推論或 user 的口述，不是查證過的事實）：

| 前提 | 影響哪裡 | 怎麼驗證 |
|---|---|---|
| 線上 host 是 host 管的 NFS 存檔（設了 `SANDBOX_HOST_NFS_ROOT`） | Part A 全部、P8 | host pod 裡 `printenv SANDBOX_HOST_NFS_ROOT` 有值；部署後 NFS 根目錄出現 `<item>.persisted` |
| 線上 host 沒有 jail（CLAUDE.md #393 的描述） | P7 才有作用（jail 裡 HOME 本來就固定） | 部署後 sandbox 裡 `printenv npm_config_store_dir` 是 `<root>/.pnpm-store/<item>`（`<root>` 是 `SANDBOX_HOST_ROOT`，沒設時 `<tempdir>/sandbox-host`） |
| host 驗證的 header 是 `x-sandbox-host-token`（user 說的） | `check_live.py` | 腳本不再回 401 |
| host 的 label 是 `app=sandbox-host` | 檢查腳本的指令範例 | `kubectl get pods --show-labels` |
| 有沒有設 uv 快取上限 | 有設的話，pnpm store 套用同一個上限、磁碟上界變兩倍；沒設的話 pnpm store 只增不減 | host 的 `SANDBOX_HOST_UV_CACHE_MAX_BYTES` |
| 線上 sandbox 的 pnpm 版本 | V2：本機 10.15.0 沒 TTY 時是卡住不是中止，線上報中止 → 版本不同 | sandbox 裡 `pnpm --version` |
| 線上 host 的環境沒有 `PNPM_HOME`／`XDG_DATA_HOME` | 有的話，pnpm 的預設 store 本來就不在 per-sandbox 的 HOME，線上錯誤的成因要另找；P7 的修法照樣成立 | host pod 裡 `printenv PNPM_HOME XDG_DATA_HOME` |

**review 第 1 輪（`0aa19161`，四個角度）的發現與修正**：部署前打的舊打包檔解開時會帶回
`node_modules`（解開時也排除）；app 端改 pnpm store 是退化（撤回、改成釘住「不設」）；
快取交接以最上層判斷，被 `_release_cache` 弄成每次重開都整棵走（改看第一層內容）；`uv sync`
逾時／找不到 uv 也重試、兩次都失敗只報第二次（不重試這兩種、兩次原因都報）；`check_live.py`
連不到 host 時什麼都不印（印 error 列）；`check_packs.py` 用 mtime 抓不到備份還原與刪除（改用
ctime、含目錄）；測試補對照組與 log 檢查；使用者說明（`help_content/getting-started.md`）補上
「放棄的兩件事」；migrations 條目補指令與時機。

**review 第 2 輪（`69607c44`）的發現與修正，`e8907e95`**：快取交接由上往下走，走到一半中斷後
第一層已經轉好、下次就以為轉完了（改成由下往上、第一層最後轉；走的途中消失的項目略過）；P9 的
重試讓既有的 CI 單元測試 `test_workflow_run_node_env.py` 變紅（它的替身只讓一模一樣的 `uv sync`
失敗，改成所有 `uv sync` 都失敗）；`test_project_venv_shim.py` 是產生出來的一對，P7 的測試卻分別
手改了兩邊（各搬到兩邊自己的 `test_pnpm_store.py`，產生器重新產生後和 master 一樣）；
`check_live.py` 收到形狀不對的回應時什麼都不印、沒設 `SANDBOX_HOST_ROOT` 時每台都報錯（補上，
預設根目錄以 host 為 oracle 做 parity）；「`node_modules` 在環境啟動時重新安裝」是錯的（只有
`.venv` 會；`node_modules` 要 `pnpm install`）；沒設快取上限時 pnpm store 只增不減，migrations
原本寫「不受影響」。

**review 第 3 輪（`e8907e95`）的發現與修正，`bf9cc6e2`**：第三方工具的 exec 繼承了 agent 的
pnpm store（0700，工具會 EACCES；拿掉）；#492 的空來源保護把只有 `.venv`／`node_modules` 的工作
目錄當成非空，而那些不進存檔，對齊會把存檔清空（環境目錄算空）；`check_live.py` 沒有 sandbox 的
pod 什麼都不印、和 exec 沒跑起來的 pod 分不出來（每台結尾印一列 `checked`，`summarize.py` 列出
跑完的 pod 讓人和 pod 數比對；比對本身失敗另列一段）；`git config` 不加 `--global` 在 `kind: local`
不會保留（app 端 mirror 不存 `.git/`，從說明拿掉）；124／127 只留 `agent/exit_codes.py` 一個名字。
P10 在改正後的文字上重量：對照組 2/8、有說明 5/8（見 Phases 表 P10）。

**三輪之後剩下的兩個 medium**（user 2026-12-03：兩個都修，只針對這些改動再 review 一輪）：
- P9 的 `uv sync --no-cache` 把下載暫存在 `$TMPDIR`，而兩份 isolated 都把 `TMPDIR` 設成 workspace：
  重試中途被打斷（逾時、Stop、SIGTERM）時留下的 `.tmpXXXX` 會寫回存檔、算進額度。**修法**：重試
  改用 `--cache-dir "$SANDBOX_HOME/.uv-retry"`（workspace 旁邊的 per-sandbox home，不走訪、不備份、
  跟 sandbox 一起回收），先清空、用完刪掉。實測（真的 uv，同一份 lock，0.8 秒後 SIGTERM）：
  `--no-cache` 在 workspace 留下約 20 MB 的 `.tmpXXXX`；改用外面的 `--cache-dir` 之後 workspace 裡
  沒有下載檔。兩種都會留一個很小的 `uv-….lock`，那是 uv 平常就有的行為。
- 快取交接在 `_exec_argv`（同步）裡走整棵樹、卡住 host 的 event loop；host 的 uid pool 先發最近
  釋放的 uid，重開時換 uid 是常態（review 第 3 輪在本機量的：2 萬項約 0.4 秒、37 萬項約 2.5 秒；V4 那次量的是 37 萬項約 1.5 秒，不同的機器和量法）。**修法**：`exec`
  在組指令前 `await _before_exec(handle)`，交接在那裡用 `asyncio.to_thread` 跑；`_exec_argv` 裡的
  `_own_cache` 不再走整棵，遇到仍是別的 uid 的快取就拒絕，走既有的降級（這個 sandbox 用自己的
  快取、重新下載）。兩份都改。

**同一天另外加的**：`sandbox-host/scripts/backup_all.py`（user 2026-12-03）——CI 在重啟 API 之後、
重啟 host 之前，對每台 host pod 的每個 sandbox 要求一次含刪除的寫回；同一個 item 有兩份、存檔的
最後寫入者是別的 sandbox、或（沒有 stamp 時）存檔比它新的不寫並讓 CI 失敗。步驟寫在 `docs/deployment.md`。

**review 第 4 輪（`da727207`，只看第 3 輪之後的新程式：上面兩個修法和 `backup_all.py`）的發現與修正**：
- 交接搬到背景執行緒之後，同一個快取可能同時被兩個交接走（同一個 item 的兩個 sandbox；或剛被殺掉
  的 sandbox 的交接還沒跑完）：各自轉給自己的 uid，最後跑完的那個讓第一層是自己的、深層是別人的，
  而檢查只看第一層。每個快取一把鎖（`threading.Lock`，由執行緒持有，exec 被取消也不會提早放開），
  檢查在鎖裡面做——恢復成搬出主迴圈之前「一次一個」的行為。兩份都有。
- `backup_all.py`：存檔只是**多了**別的 sandbox 寫的新檔（沒有同名檔案比較新）時，舊的那一份
  認不出來，寫回會把那些新檔刪掉。第一版修法是「`<item>.persisted` 的最後寫入者不是自己就不寫」，
  確認用的 review 指出它誤擋剛還原、還沒寫回過的 sandbox（restore 不寫 stamp），而「目錄不在就算
  失敗」誤擋跑到一半被回收的 sandbox。於是改成先列判斷表再寫（表在腳本開頭）：問的是「這一份
  含刪除寫回去，會不會弄掉存檔裡它沒有的東西」——最後寫入者是自己就寫；是別人而存檔裡有它沒有
  或比它新的檔案才不寫（`other_writer`）；沒有 stamp 時只看有沒有比它新的（`archive_newer`）。
  每一列一條測試、各自突變驗過。仍然分不出的情況寫在腳本開頭：stamp 記的是最後寫入者，
  舊的那一份如果剛好做了最後一次寫回，照樣會被寫。
  最後一次只看這支腳本的 review 再補兩處（user 2026-12-03 選擇修掉、不再 review）：stamp 在但讀
  不了算失敗而不是「沒有 stamp」；存檔裡是檔案、sandbox 裡同名的是目錄時也算「存檔有它沒有的」。
  同一輪改正一句寫錯的話：host 自己的閒置回收**不**寫回，`gone` 的 sandbox 不一定寫回過。另外：C 語系下非 ASCII 檔名的比對
  失效（rsync 改輸出原始位元組）；host 列出的 sandbox 在腳本看的根目錄底下不存在時算失敗。
- 沒有被測試釘住的幾行補上測試並逐一突變：重試那一行的 PATH 前綴和 `mktemp` 失敗、`_before_exec`
  的錯誤分支（兩份）、`backup_all.py` 的「比對失敗就不寫」「沒有存檔設定」「回應形狀不對」。前兩個
  commit 訊息裡「每個守衛都用突變驗過」寫得比當時做的多，這一輪才補齊。
- `docs/migrations.md` 的 CI 步驟補上 `backup_all.py`。
- 沒有發現行為退化；CI 會跑的測試沒有變紅。


**CI 與合併**：review 期間每次推送觸發的 CI 都依「review 先、CI 後」取消；最終 sha `6fa5fca6` 上跑完全綠（run 47062575781，12 個 job）。2026-12-07 以 merge commit `78f3fa53` 合併進 master。

**不在這份計劃、但這次查到的**：範例 manifest 的 host `preStop` 用 `curl … /drain`，但 host image（`python3.12-bookworm-slim`，apt 沒裝 curl）沒有 curl，user 線上也看到「curl not found」——preStop 的 drain 一直沒跑（SIGTERM 那條路仍會 drain）。零星退回 7 天前的**根因仍未證實**，Part A 只讓下次發生時看得到。
