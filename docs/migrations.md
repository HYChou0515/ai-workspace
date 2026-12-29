# 升級手冊（Migrations）

這份文件回答一個問題：**我要把線上從 master 的某個 commit 升到最新，除了部署新映像之外，
還要改什麼設定、跑什麼指令、k8s 那側要加什麼。** 它按 master 的合併順序排、由舊到新，
每一條標 `日期 · merge commit · PR`。

## 怎麼用

1. **找到你線上現在的 commit**（日期 + hash），從那一條**往下**做到底。閱讀順序就是執行順序。
   要精確知道中間合了哪些 PR，一行就夠（PR 編號就是條目的鍵）：
   ```bash
   git log --first-parent --oneline <你線上的 commit>..origin/master | grep -o '#[0-9]*'
   ```
2. **沒列的 PR 不用做事。** 這裡只列「運營方得動手」或「不動設定，行為或成本就會變」的 PR：
   資料回填、拿掉／搬家的設定 key（loader 對未知 key 嚴格，設了就**拒絕開機**）、預設值改變
   或預設就開的新行為、k8s／CI 那側要自己加的東西。純粹 opt-in 的新旋鈕不列，那是
   [configuration.md](configuration.md) 的事。
3. **同一個 model 的回填在好幾條裡出現時，最後跑一次就夠。** migrate 把每一列帶到「這顆 pod
   認得的最新版」，已在最新版的列回 `skipped`，重跑無害（機制見附錄 A）。唯一例外是
   `workspace-file`：它**一定要打新 pod**，見 [#668](#pr-668)。
4. **指令一律寫成現在的跑法**（`scripts/run_migrate.py`），舊條目也是——你升級到的是現在的程式碼。
5. 每個動作標**何時**：`rollout 前` / `rollout 後` / `擋 readiness`（新 pod 在做完前不會 ready）。
6. 條目固定四格，只列非空的：**設定**（fork 的 config.yaml）/ **資料**（回填、重讀）/
   **k8s · CI 側**（他們自己維護的 manifests 與 CI 要跟著加的）/ **確認做完**。
   每個動作寫**指令 + 何時 + 為什麼 + 漏跑的症狀**。標題是 `日期 · merge commit · #PR 標題`；
   新條目在合併前寫，merge commit 還不知道時可以省略，日期與 PR 編號一定要有。

一次盤點所有會回填的 model（dry-run 不寫回，安全）：

```bash
uv run python scripts/run_migrate.py --dry-run \
  workspace-file doc-chunk cluster-member source-doc card-gen-run \
  graph-claim graph-mention graph-entity graph-entity-link graph-relationship
```

已在最新版的 model 回一整排 `skipped`。dry-run 顯示有待遷移、但這份手冊沒列它的 model
（例如 `kb-chat`），跑了無害、不跑也不影響行為。**`notification` 不在清單裡是故意的**——
它是「不要回填」的那一種，見 [#803](#pr-803)。

---

## 條目

### 2026-06-18 · 3371253c · #120 VLM 描述完再用 LLM 整理一次 {#pr-120}

**設定**

- `kb.vlm_format_llm`（新；預設 `null` = 沿用 `kb.retrieval_llm`）。
  為什麼：小 VLM 讀圖準，但吐出來的是散文，chunker 會截掉；現在圖片／PDF 視覺頁／投影片經 VLM
  描述後，再用文字 LLM 整理成 Markdown 才切塊。
  不動設定：`kb.vlm_llm` 與 `kb.retrieval_llm` 預設都是內建 preset，所以**每張圖的索引多一次 LLM
  呼叫**。沒有單獨關掉這一段的值——只有 `kb.retrieval_llm: null`（連帶關掉 multi-query／HyDE／rerank）
  才會跳過。

### 2026-06-24 · d23c4c1f · #211 Postgres 連不上時 10 秒內開機失敗 {#pr-211}

**設定**

- `filestore.pg_connect_timeout`（新；預設 `10` 秒；`0` = 舊行為）。
  為什麼：specstar 的 engine 沒設 timeout，PG 不通時第一次連線會安靜地卡幾分鐘；現在 10 秒就以
  明確錯誤結束。`pg_dsn` 裡自己寫的 `connect_timeout=` 優先。

### 2026-06-25 · cb82a1a5 · #212 sticky routing 的 key 換成新 URL {#pr-212}

**k8s · CI 側**（多 pod 且用 ingress-nginx sticky routing 的部署）

- ingress 的 snippet 從抓 `/investigations/<id>` 改抓 `/a/<app>/items/<id>` 與 `/kb/chats/<id>`，
  照 `kubernetes/base/ingress.yaml`。
  為什麼：路由改版後舊 regex 不再命中，同一個 item 的請求散到不同 pod（#202 聊天空白）。
  漏改的症狀：多 pod 下聊天偶爾空白、檔案「時有時無」。

### 2026-06-25 · e21e2031 · #213 KB agent 每回合最多搜 3 次 {#pr-213}

**設定**

- `kb.max_searches_per_turn`（新；預設 `3`；`null` = 不限）。
  不動設定：KB 聊天與 `ask_knowledge_base` 每回合 `kb_search` 最多 3 次（以前不限），用完會被要求
  用手上的資料作答。

### 2026-06-26 · ec07eb77 · #257 單檔上傳上限 2 GiB {#pr-257}

**設定**

- `filestore.max_file_size`（新；預設 2 GiB；`0` = 不限）。不動設定：超過 2 GiB 的單檔上傳被拒。
  ⚠️ ingress 自己的 body 上限是另一回事（預設 1 MB），見 [#563](#pr-563)。

### 2026-06-26 · 7b82131f #238 + d3beaefb #260 · hosted sandbox：獨立的 `sandbox-host` 服務（opt-in） {#pr-260}

**k8s · CI 側**（只在 `sandbox.kind: http` 時——production 用的就是這種）

- 多一個要自己部署的服務：`sandbox-host`（獨立的 uv 專案 `sandbox-host/`，自己的 Dockerfile 與映像），
  範例在 `deploy/sandbox-host.example.yaml`（Deployment + Service，`SANDBOX_HOST_*` 環境變數，
  `/readyz` / `/healthz` 探針）。app 這邊設 `sandbox.kind: http` + `sandbox.http.base_url` 指向它。
  之後每個動到 `sandbox-host/` 的 PR，兩邊都要一起升（CI 永遠重建兩個映像）；不為版本歪斜設計相容模式。
  不用 hosted sandbox 的部署：什麼都不用做。

### 2026-06-26 · 26406008 · #266 `kb.embedder.num_retries` 拿掉了 {#pr-266}

**設定**（⚠️ 拒絕開機）

- 設過 `kb.embedder.num_retries` 的 config，升級後開機失敗、訊息點名這個 key：**刪掉它**。
  為什麼：embedding 的重試改成內建的退避後切換下一個 replica（`kb.embedder.fallbacks`），不再是旋鈕。

### 2026-06-27 · 9600ef3f · #276 位置過濾與檔名索引（doc-chunk v3、source-doc v3） {#pr-276}

**資料**（rollout 後）

1. `uv run python scripts/run_migrate.py --dry-run doc-chunk source-doc` → 沒 `failed` 再去掉 `--dry-run`。
   為什麼：`DocChunk.provenance`（page／slide／sheet／row／line）與 `SourceDoc.path` 進索引，
   「分析某檔第 N 頁」的過濾與「檔名 → 文件」的解析改走索引；索引只在寫入當下抽取，舊列沒有。
   漏跑的症狀：對舊文件指定頁碼的搜尋回空；用檔名找舊文件找不到。

**確認做完**：dry-run 兩個 model 全 `skipped`。

### 2026-06-27 · b982f065 · #278 workspace 額度 20 GiB、孤兒 blob 回收、workspace-file v2 {#pr-278}

**設定**

- `filestore.workspace_quota`（新；預設 20 GiB；`0` = 不限）。不動設定：一個 workspace 的檔案總量
  超過 20 GiB 時，上傳／編輯回 **507**。
- `filestore.gc_interval_sec`（`3600`）／`gc_t1`（`1h`）／`gc_t2`（`24h`）。不動設定：每小時掃一次
  孤兒 blob（已刪檔案的內容），新於 `gc_t1` 的不動、先隔離 `gc_t2` 再永久刪除。`gc_interval_sec: 0` 不掃。
  （#813 起這件事改由 worker 做，見 [#813](#pr-813)。）

**資料**（rollout 後）

1. `uv run python scripts/run_migrate.py workspace-file`。
   為什麼：v2 把 `content.size` 進索引，耐久儲存那邊的用量加總用它（#538 之後用量先問活著的 sandbox，
   sandbox 冷的時候才退回這個加總）。漏跑的症狀：sandbox 冷的時候，升級前的檔案不計入用量，額度低估。
   ⚠️ 今天跑會直接帶到 v3，而 v3 有「必須打新 pod」的規矩——照 [#668](#pr-668) 的做法跑。

### 2026-06-27 · cfa12349 · #293 source-doc v4：`token_count` {#pr-293}

**資料**（rollout 後）

1. `uv run python scripts/run_migrate.py source-doc`。
   為什麼：每份文件記 token 數並進索引，collection 頁的 `token_total` 用索引加總；這個 step 會真的替
   舊列算出 `token_count`（不是 no-op）。漏跑的症狀：舊文件不計入 collection 的 token 總量。

### 2026-06-28 · 94fc5b75 · #314 job worker 可以拆出 API {#pr-314}

**設定**

- `server.run_consumers`（新；預設 `true` = 跟以前一樣，API 自己消化所有 job）。

**k8s · CI 側**

- repo 的 base manifests 從這版起是 `RUN_CONSUMERS: "false"` + `workers.yaml`（每個 JobType 一個
  Deployment：`index` / `wiki` / `card-gen` / `sanity`）。**照抄 base 的部署要一併加 worker
  Deployments**；不拆的部署什麼都不用做。
  漏加的症狀：**沒有任何錯誤**——那類 job 被接受、入列，然後永遠 pending。
  之後每新增一種 JobType 都有自己的一條：[#540 eval](#pr-540)、[#553 graph](#pr-553)、
  [#706 kb-import](#pr-706)、[#813 blob-gc](#pr-813)。

**確認做完**：`run_consumers: false` 時，`kubectl get deploy | grep rca-worker-` 每種 JobType 各一個。

### 2026-07-01 · b9b7dd0a · #359 code collection 每天 03:00 自動同步 {#pr-359}

**設定**

- `kb.git.daily_sync`（新；預設 `"03:00"`，伺服器本地時間；`""`／`null` = 關）。
  不動設定：每個有 `git_url` 的 collection 每天 03:00 重新 sync。取代原本每個 collection 自己的
  `sync_interval_hours`（那個欄位還在，但不再生效）。

### 2026-07-01 · 6cb1c19d · #360 sticky snippet 改成 server-snippet {#pr-360}

**k8s · CI 側**（多 pod 且用 ingress-nginx sticky routing 的部署）

- `configuration-snippet` → `server-snippet`，`$uri` → `$request_uri`，照 `kubernetes/base/ingress.yaml`。
  為什麼：sub-path 部署的 overlay 會在 location 裡 `rewrite … break;`，`break` 之後的 `set`／`if`
  都不會跑，key 停在 `$host`，每個 item 靜默退回 round-robin（root 部署沒有 rewrite，所以看不出來）。
  server-snippet 在選 location 之前執行、`$request_uri` 是原始請求行，不受 rewrite 影響。
  確認：`kubectl exec -n ingress-nginx <controller> -- cat /etc/nginx/nginx.conf | grep -n -E 'rca_ws_key|rewrite .* break'`
  ——`set $rca_ws_key` 要在 server 層、key 是 item／chat id 不是 `$host`。

### 2026-07-03 · b6a12d41 · #406 source-doc v6：狀態與內容欄位進索引 {#pr-406}

**資料**（rollout 後）

1. `uv run python scripts/run_migrate.py source-doc`。
   為什麼：文件列表改成只查索引、不撈整列（`status` / `status_detail` / `content.content_type` /
   `content.file_id`），狀態摘要用 `status` 分組計數。
   漏跑的症狀：升級前的文件在 `documents/status` 的摘要裡沒有狀態、被少算；wiki 重建回報的
   「涵蓋幾份」也少算。

### 2026-07-04 · bee5c29f · #420 source-doc v7：權限鏡像 {#pr-420}

**資料**（rollout 後，⚠️ **盡快**）

1. `uv run python scripts/run_migrate.py source-doc`。
   為什麼：文件在 storage 層的可見性改由文件自己帶的 collection 權限鏡像決定
   （`collection_visibility` / `collection_read_meta` / `collection_created_by`），因為 auto-CRUD 的
   `GET /api/source-doc/{id}` 沒有路由守衛，只靠這一層。
   漏跑的症狀：沒有鏡像的舊列在 storage 層**被當成 public**——私有 collection 裡升級前就存在的
   文件，透過 auto-CRUD 路由對沒權限的人可讀（走 `/api/kb/...` 的入口有 collection 層檢查，不受影響）。

**確認做完**：dry-run `source-doc` 全 `skipped`。

### 2026-07-06 · be6cb3bd · #486 wiki 每天 04:00 沉思 {#pr-486}

**設定**

- `kb.wiki.reflect_daily`（新；預設 `"04:00"`；`""`／`null` = 關）。
  不動設定：每個 prose wiki collection 每天 04:00 跑一次 reflection（用 `kb.wiki.llm`——LLM 成本）。

### 2026-07-07 · 880d1d9e · #490 doc-chunk v4：內容 hash {#pr-490}

**資料**（可選）

- 不需要 migrate（step 只會把舊列的 hash 重抽成空字串）。去重回收與「同內容多路徑」的展開只涵蓋
  升級後索引的 chunk；要涵蓋舊的，重讀 collection（`POST /api/kb/collections/<id>/reindex`）。

### 2026-07-08 · 3c5efadb #496 + 3e3f20f0 #502 · sandbox durable 走 NFS（opt-in），設定 key 搬家 {#pr-502}

**設定**（⚠️ 拒絕開機）

- #496 短暫加在 `filestore.migrate_from` / `filestore.nfs_root` 的兩個 key，#502 搬到
  `sandbox.durable.migrate_from` / `sandbox.durable.nfs_root`（並加 `sandbox.durable.kind`）。
  設在舊位置的 config 升級後開機失敗、訊息點名 key。

**k8s · CI 側**（只在採用 host-managed durable 時）

- sandbox-host 要 `SANDBOX_HOST_NFS_ROOT` 並掛同一個 workspaces PVC；app 設
  `sandbox.http.host_managed_durable: true` + `sandbox.durable.kind: nfs_tree` 指同一棵樹。範例的 host
  timeout 一併調大（`SANDBOX_HOST_EXEC_TIMEOUT=3600` / `LOG_TIMEOUT=1500` / `IDLE_TTL=36000`），ingress
  `proxy-read-timeout: "3600"`。不採用：什麼都不用做。

### 2026-07-13 · a88aee2f · #507 待審核 inbox 的分群、card-gen-run v2 {#pr-507}

**設定**

- `kb.cluster.*`（新：`cluster_tau` 0.9 / `merge_tau` 0.95 / `suppress_tau` 0.92 / `update_tau` 0.8 /
  `sweep_interval_seconds` 900）。不動設定：每 900 秒對每個 collection 跑一次 cluster sweep（補投影
  候選 + 折疊分群）——在這版到 [#804](#pr-804) 之間它跑在 **API pod** 上、每顆 pod 各跑一遍並打
  embedding，正是 API OOM 的來源；#804 起改由 card-gen worker 做。

**資料**（rollout 後）

1. `uv run python scripts/run_migrate.py card-gen-run`。
   為什麼：`collection_id` 新進索引，每個 collection 的待審核分頁改查 `(collection_id, status)` 而不是
   掃全部。漏跑的症狀：全域 inbox 看得到、但 **collection 分頁看不到升級前的待審 run**（少列，不是遺失）。

### 2026-07-17 · 297f5fa1 · #524 specstar 0.12.1：向量不再進 `indexed_data`（doc-chunk v5、cluster-member v1） {#pr-524}

**資料**（rollout 後、低流量時段）

1. `uv run python scripts/run_migrate.py --dry-run doc-chunk cluster-member` → 正式跑。
   為什麼：0.12.1 起 `Vector` 欄位不再複製進 `indexed_data`（它有自己的 pgvector 欄），但只對新寫入生效；
   舊列的 JSONB 還帶著整條向量、被 GIN 逐元素索引，這就是文件列表慢的元凶。
   漏跑的症狀：文件列表慢；`cluster-member` 以前完全沒有 `Schema`，這版補上 `None → v1`。
2. 回收索引空間（腳本會印出來）：`REINDEX TABLE CONCURRENTLY doc_chunk_meta;` /
   `REINDEX TABLE CONCURRENTLY cluster_member_meta;`——migrate 完查詢就快了，但索引檔要 REINDEX 才縮。
   範圍：清的是 `indexed_data` 這個 JSONB 欄；每列完整 meta（含向量）在 `data` BYTEA 欄還有一份，刻意不動。

### 2026-07-20 · 495f6c9c #536 + 05d6f9fb #540 · 檢索品質 eval：`eval` JobType {#pr-540}

**k8s · CI 側**（只在 `run_consumers: false` 且要用 eval 時）

- 多一種 JobType `eval` → `rca-worker-eval` Deployment（`python -m workspace_app.worker eval`）。
  `cronjob-eval.yaml` 是每天 02:00 UTC 對 `POST /api/eval-job` 打一次的 CronJob，要不要排是你的事
  （功能本身要先有 eval 資料集，見 deployment.md §13）。漏加 worker 的症狀：eval job 永遠 pending。

### 2026-07-20 · e2335bd6 · #539 doc-chunk v6：關鍵字檢索走 `text` 三連字索引 {#pr-539}

**資料**（rollout 後、低流量時段）

1. `uv run python scripts/run_migrate.py --dry-run doc-chunk` → 正式跑。
   為什麼：檢索不再整包載入整個 collection，BM25 那半改用 `DocChunk.text` 上的 pg_trgm 索引先縮小候選集；
   `text` 要先被抽進該列的 `indexed_data` 索引才看得到它。
   漏跑的症狀：**舊 chunk 對關鍵字檢索隱形**——語意（向量）檢索照常、新上傳的立即正常，所以不會噴錯，
   只是舊文件的關鍵字命中率安靜地掉下去。
2. 之後可跑 `REINDEX TABLE CONCURRENTLY doc_chunk_meta;` 讓重寫後的索引緊實（這次 `indexed_data` 是變大的，
   不是為了回收空間）。

**DB**：pg_trgm 擴充與 GIN 由 specstar **每次開機**確保存在（`CREATE EXTENSION IF NOT EXISTS pg_trgm`），
DB role 要有建擴充的權限，或事先由 DBA 建好。

### 2026-07-20 · ed0a0af1 · #552 單一工具結果的絕對上限 {#pr-552}

**設定**

- `exec.tool_output_max_chars`（新；預設 `200_000`）。不動設定：任何一個工具的單次結果超過 20 萬字元
  一律截斷（以前只有各工具自己的上限）。小窗口模型可以調低。

### 2026-07-20 · 6765401e · #553 knowledge graph：`graph` JobType {#pr-553}

**k8s · CI 側**（只在 `run_consumers: false` 且有 collection 開 `use_graph` 時）

- 多一種 JobType `graph` → `rca-worker-graph` Deployment；`cronjob-graph.yaml` 是每週六 03:00
  （Asia/Taipei，[#627](https://github.com/HYChou0515/ai-workspace/pull/627) 起）對 `POST /api/graph-job`
  打一次的 CronJob。漏加 worker 的症狀：graph job 永遠 pending。同版把 specstar 釘到 `0.13.0a1`。

### 2026-07-20 · 87b4dbe5 · #563 ingress 的上傳 body 上限 {#pr-563}

**k8s · CI 側**（ingress-nginx）

- `nginx.ingress.kubernetes.io/proxy-body-size: "2g"` + `proxy-request-buffering: "off"`，照
  `kubernetes/base/ingress.yaml`。為什麼：ingress-nginx 預設 1 MB，幾 MB 的附件會被 proxy 以 413 擋掉、
  永遠到不了 app——使用者看到「超過大小上限」，伺服器 log 什麼都沒有，而 app 以為自己在管的是 2 GiB。
  buffering 關掉是讓 app 能邊收邊擋，不必先把 2 GB 整包吐到 proxy 的磁碟。

### 2026-07-20 · c1c5d9e9 · #566 `sandbox.max_workspace_bytes` 拿掉了 {#pr-566}

**設定**（⚠️ 拒絕開機）

- 設過 `sandbox.max_workspace_bytes` 的 config，升級後開機失敗：**刪掉它**（`SANDBOX_MAX_WORKSPACE_BYTES`
  這個 configmap key 也一併拿掉）。為什麼：#538 之後 workspace 大小只有一個上限——`filestore.workspace_quota`。

### 2026-07-21 · e37fe7d2 · #586 graph-claim v2：比對鍵重算 {#pr-586}

**資料**（rollout 後；沒有 collection 開 `use_graph` 的部署這張表是空的，跑一次當確認即可）

1. `uv run python scripts/run_migrate.py graph-claim`。step 是**重算衍生欄位**（`_renormalize_claim`），
   不是 no-op：依當前規則重算 `norm_*` 比對鍵。漏跑的症狀：舊列還帶舊規則的鍵，本該視為同一件事的兩列
   可能還是兩件。（[#631](#pr-631) 再升 v3、[#689](#pr-689) 一起跑就好。）

### 2026-07-22 · 8f02c7bd · #595 graph-mention v1：比對鍵重算 {#pr-595}

**資料**（rollout 後；同上，空表跑一次即可）

1. `uv run python scripts/run_migrate.py graph-mention`。`None → v1` 是 `_renormalize_mention`，
   重算 `norm_surface` / `norm_kind`。（[#689](#pr-689) 再升 v2，一起跑就好。）

### 2026-07-22 · b1f7155e · #606 「有答案但你沒權限」預設開 {#pr-606}

**設定**

- `kb.disclosure.enabled`（新；預設 `true`）。不動設定：每個 KB 回合多跑一次只算分數的探測，對使用者
  看不到的 collection 若有相關內容，回答會列出「被保留的來源」與申請存取的入口。`false` = 整個關掉
  （每次 `kb_search` 少一次 ANN 查詢；聊天內的開關只能再縮，不能反過來打開）。

### 2026-07-24 · eafba245 · #632 對話記憶不再硬切 40 則／24k token {#pr-632}

**設定**（⚠️ 不動設定行為就變）

- `history.max_messages` 預設 `40 → 0`（關）、`history.max_context_tokens` 預設 `24_000 → 0`（關），
  新增 `history.context_limit`（預設 `null` = 每回合自己解析端點的窗口）。
  為什麼：舊預設是替假想的 32K 窗口寫的，而且用 `chars // 4` 估算、對繁中低估 3.6 倍——實測一場帶工具
  輸出的工作只記得住最後 ~3 回合。現在預算從端點真實窗口扣掉 system prompt 與工具 schema 後推得。
  自己設過這兩個值的部署不受影響（仍是硬上限）。
  ⚠️ 解不出窗口的部署（自架模型掛在 proxy 後面、用別名）**歷史永不裁切、自動壓縮永不執行**——怎麼分辨、
  什麼時候該手動設 `history.context_limit`，見
  [deployment.md §11「上下文窗口與自動壓縮」](deployment.md#上下文窗口與自動壓縮誰決定怎麼確認什麼時候才需要你出手)
  與 [#767](#pr-767)。

### 2026-07-24 · 1c7f83f7 · #631 graph-claim v3 {#pr-631}

**資料**（rollout 後）：`uv run python scripts/run_migrate.py graph-claim`——仍是重算比對鍵的 step
（`norm_subject` / `norm_attribute` / `norm_period` / `norm_unit`）。[#689](#pr-689) 一起跑。

### 2026-07-29 · 876b8e81 · #668 workspace-file v3：`path` 索引 — 🚨 這一條會擋住 rollout {#pr-668}

檔案樹和每一份 entity 列表都走 `ls(prefix=…)`，它把查詢下推到 `WorkspaceFile.path` 索引（不下推的話
3000 檔的 workspace 列一次 796 ms，一次互動叫十次）。沒回填的舊列答不出 `path` 述詞——**檔案樹、entity
列表在資料完好的情況下讀成空的**，三個 replica 滾動時新舊 pod 答案不同、畫面閃爍。所以：

- **`/api/readyz` 在回填完成前一律 503**（`prefix_index_ready()`），readinessProbe 指著它。忘記跑不會看到
  「慢」，會看到**新 pod 永遠不 ready、rollout 停住**。liveness 故意不看它，讓那些 pod 活著給你跑回填。

**k8s · CI 側**

- Deployment 的 readinessProbe 從 `/openapi.json` 改成 **`/api/readyz`**（照 `kubernetes/base/deployment.yaml`）。
  沒改的症狀：新 pod 一 ready 就端出空的檔案樹。

**資料**（rollout 後、**擋 readiness**）

1. 先 rollout。新 pod 起來但不 ready，舊 pod 繼續服務，沒有中斷。
2. ⚠️ **回填必須打新 pod，不能打 Service**：Service 只導流量給 ready 的 pod，卡住時 ready 的全是舊 pod；
   舊 pod 認得的最新版是 v2（沒有 `path`），migrate 只把列帶到「該 pod 認得的最新版」——打 Service
   會**回報一整排成功、什麼都沒改**。
   ```bash
   kubectl get pods -l app=rca-app                      # 找一個新的、還沒 ready 的
   kubectl port-forward pod/<新 pod> 8000:8000           # 不經過 Service，不 ready 也連得到
   uv run python scripts/run_migrate.py --dry-run --base-url http://localhost:8000 workspace-file
   uv run python scripts/run_migrate.py           --base-url http://localhost:8000 workspace-file
   ```
3. 新 pod 自己會變 ready，rollout 走完，不用重啟。

**確認做完**：`curl -i http://localhost:8000/api/readyz` → `200 ok`（`503 workspace-file path index not
backfilled` = 還沒）。全新安裝不受影響（沒有舊列時 readyz 一開始就綠）。

### 2026-08-03 · 4f8019ac · #689 graph 的五個 model {#pr-689}

**資料**（rollout 後；沒開 `use_graph` 的部署五張表都是空的，跑一次當確認）

```bash
uv run python scripts/run_migrate.py --dry-run graph-claim graph-mention graph-entity graph-entity-link graph-relationship
uv run python scripts/run_migrate.py           graph-claim graph-mention graph-entity graph-entity-link graph-relationship
```

| model | 這版 | step 的形狀 | 漏跑的症狀 |
| --- | --- | --- | --- |
| `graph-claim` | v3 | 重算比對鍵 | 舊列停在舊規則，本該同一件事的兩列可能還是兩件 |
| `graph-mention` | v2 | `None → v1` 重算比對鍵、`v1 → v2` 重抽索引 | 同上；走訪也得逐列解 blob |
| `graph-entity` / `graph-entity-link` / `graph-relationship` | v1 | 重抽索引 | 週期 pass 走訪要逐列解 blob，**慢但不錯**——讀取端對沒回填的列會退回讀 blob，這三個是加速不是正確性閘門 |

### 2026-08-25 · 6d1e67e3 · #706 大封存包非同步匯入：`kb-import` JobType {#pr-706}

**k8s · CI 側**（只在 `run_consumers: false` 時）

- 多一種 JobType `kb-import` → `rca-worker-kb-import` Deployment（`python -m workspace_app.worker kb-import`）。
  漏加的症狀：`POST /api/kb/collections/imports` 回 202 之後永遠 `written == 0`。同步匯入那條路
  （`/kb/collections/import`）不受影響、網頁目前也只打同步那條。

### 2026-09-03 · 6ba0cbeb · #759 碰到 429 改成等，不是燒完重試 {#pr-759}

**設定**（⚠️ 不動設定行為就變）

- `failover.rate_limit_budget_s`（新；預設 `7200`）。不動設定：agent 碰到 429 從「快速燒完重試然後放棄」
  變成「在原端點等它聲明的窗口」，同一次 agent run 共用一池、上限 2 小時；畫面出現「請求過於頻繁，N 秒後
  自動重試」。單一端點（沒設 `fallbacks`）的部署也適用。設 `0` 回到舊行為。

### 2026-09-04 · 941476f9 · #776 profile 自帶 python 環境：uv 快取活得比 sandbox 久 {#pr-776}

**設定**

- `sandbox.uv_cache_max_bytes`（新；預設 `null` = **無上限、不淘汰**）。不動設定：profile 帶
  `pyproject.toml` 時，每個 item 一份 uv 下載快取放在 sandbox 目錄旁、冷啟動不必重抓；代價是**磁碟只增不減**
  （app 端那份在共用 scratch 磁碟區，連 rollout 都不會清）。設一個數字，idle tick 就按最近最少使用淘汰，
  活著的 sandbox 正在用的那份永遠不動。app 端這顆只對 `kind: local` 且沒套 userns jail 時有作用。

**k8s · CI 側**（`kind: http`）

- host 那份快取由 `SANDBOX_HOST_UV_CACHE_MAX_BYTES` 管（`deploy/sandbox-host.example.yaml`），不設同樣無上限，
  而它落在 host pod 的 ephemeral 磁碟——塞爆會被 kubelet 驅逐。

### 2026-09-07 · edd875d3 · #788 工作流單步 10 分鐘上限；頁面排程 {#pr-788}

**設定**（⚠️ 不動設定行為就變）

- `server.workflow_step_timeout_sec`（新；預設 `600`）。不動設定：工作流裡單一 agent 步驟從「沒有上限」
  變成 **10 分鐘就中止那一步**（訊息寫出秒數）。機制本來就在，但從沒有地方把值傳進去，所以每個部署
  實際上都跑在無上限。有合法長於十分鐘步驟的部署要調大，或 `0` 回到舊行為。
- `server.trigger_check_interval_sec`（既有，語意擴大）：現在同時決定頁面自己寫的 `schedules.json`
  會不會被掃到。預設仍 `0` = **完全不掃、沒有錯誤訊息**——「頁面排程」在沒開這顆的部署上存在但永遠不動。
  要用就設個秒數（60 是合理起點）。
- `server.max_page_schedules`（1000）與 `server.notification_channel`（`""`）：不設完全不變。

### 2026-09-09 · dce082a0 · #767 proxy 後面也能推出窗口上限 {#pr-767}

**設定**（⚠️ 不動設定行為就變）

- `history.max_tokens_window_ratio`（新；預設 `0.8`）。不動設定：窗口解析多了一段「問 proxy 的
  `/model/info`」。原本前四段全滅、上限只能是 `unknown` 的部署（自架模型掛 litellm proxy 後面、用任意別名），
  `unknown` 的意思是歷史從不裁切、自動壓縮從不執行；現在若 proxy 只答得出 `max_tokens`，用它 × 0.8 推出一個
  標記為估計的上限，裁切與壓縮開始運作。推導值裝不下已知開銷時退回 `unknown`（舊行為）。
  ⚠️ 沒有「設 0 回到舊行為」——載入要求 `0 < ratio <= 1`；要完全不走推導就明確設 `history.context_limit`。

### 2026-09-14 · 91bb0fdd · #803 WUI：`notification.outbound` — ⚠️ **不要回填** {#pr-803}

`Notification` 多了 `outbound` 索引（`""` 待送 / `sent` / 無法送達），外送掃描查 `outbound == ""`。
這個欄位出現之前寫下的每一列都對不上任何值，掃描永遠看不到它們——**這正是要的**：一個部署第一次接上
email 通道（`server.notification_channel`）時，平台歷史上每一則通知不會在那一分鐘被寄出去一遍。
所以 `notification` 不在盤點清單裡；dry-run 看到它有待遷移的列，**不要跑**。真要補送某段期間的通知，
那是一次有明確時間範圍的一次性動作，不是 `migrate/execute`。

### 2026-09-15 · 09bbfb54 · #804 API 上不再做 cluster sweep 與開機索引 {#pr-804}

**設定**（⚠️ 不動設定行為就變——而且是 API OOM 的修法）

- `kb.cluster.sweep_interval_seconds` / `merge_tau`（既有，語意改變）：待審核 inbox 的 cluster sweep
  **不再在 API pod 上執行**。以前每顆 API pod 各自每 900 秒把每個 collection 的全部 `ClusterMember`
  讀進記憶體、逐候選打 embedding——零流量也照跑、N 顆 pod 跑 N 遍。現在 API 每個 interval 只 **enqueue**
  一個 card-gen job（fleet-wide 一個 window 一顆 pod 問；同 collection 已有 queued/running 的合併；每次
  sweep 前硬刪同 collection 其他終態列，job row 不隨 uptime 長），工作在 **card-gen worker** 上跑。
- `server.trigger_check_interval_sec`（既有）：多 pod 時它也是掃描的 window——每個 window 只有第一顆 tick
  的 pod 真的重讀所有 `triggers.json` / `schedules.json`。單 pod 完全不變；事後調大這個值是安全的。
- （無選項）開機的 help collection：文件只 **store**，變動的交給 index queue（`system` 名下一份一個 job），
  不再在 API 上 inline chunk + embed。

**k8s · CI 側**（`run_consumers: false` 的部署）

- **最少要跑 `rca-worker-index` 與 `rca-worker-card-gen`**。漏跑的症狀：help 文件停在 `indexing`、
  `/help` 的 KB chat 搜不到它們；cluster sweep job 永遠 pending（以前 API 默默做掉）。

### 2026-09-15 · d50c7229 · #806 RAG 前後文、資料夾範圍搜尋、讀原文（source-doc v10） {#pr-806}

**設定**

- `kb.retrieval.context_chars`（新；預設 `2000`；`0` = 關；`null`／負數**拒絕開機**）。
  ⚠️ 不動設定行為就變：每個檢索命中前後各至少多帶 2000 字元原文（整塊 chunk、可跨到文件樹上的鄰居檔案），
  rerank 的 prompt 隨之變長、agent 看到的段落變寬；引用 `[n]` 仍指命中處。
- `kb.retrieval.rerank_context_chars`（新；預設 `4000`；`null` = 不封頂；`0` = 只看命中）：rerank 每個候選
  最多看到的前後文。不設它 `context_chars` 會讓 rerank prompt 長 4×（英）／27×（中）。
- 自訂 kb preset 若釘死 `allowed_tools`：加 `kb_grep`、`read_page`、`read_lines`（內建 `kb-*` 已含）。
  漏加的症狀：kb prompt 無條件描述這三個工具，模型被告知能用卻呼叫不到。

**資料**（rollout 後）

1. `uv run python scripts/run_migrate.py --dry-run source-doc` → 正式跑（v10：`path` 索引正式上帳）。
   為什麼：「限定資料夾」搜尋用 `path.starts_with` 解析範圍。漏跑的症狀：舊文件不在任何資料夾裡——是**少列**
   不是排錯。
2. **每個 collection 重讀一次**：`POST /api/kb/collections/<id>/reindex`（#390 的 index cache 會先被丟掉）。
   為什麼：管線路徑的 chunk 位移一直是相對於該頁／該列的 Document、又用 `text.find`（第一次出現）定位，
   master 上沒人拿位移切原文所以沒發現；這版起位移正確，但**舊索引的位移仍是錯的**。
   漏跑的症狀：`read_page(N≥2)` 顯示第 1 頁的文字、`kb_grep` 找不到第 2 頁起的字、引用卡的前後文接錯段、
   P6 切出的長 Markdown 視窗沒有頁碼。`DocChunk.unit_start` 是新欄位（msgspec 預設值），**不需要** migrate。

**確認做完**：dry-run `source-doc` 全 `skipped`；任一多頁 PDF 的 `read_page(2)` 顯示第 2 頁。

### 2026-09-15 · ced4659d · #805 item 層級排程：AI 把自製 workflow 放上時鐘 {#pr-805}

**設定**（沒有新旋鈕，兩顆既有旋鈕的作用面變大）

- `server.trigger_check_interval_sec` 現在也決定 **AI 用 `save_schedules` 設的排程**會不會跑（預設 `0` 仍不掃，
  但工具回覆和 Workflows 面板會大聲說「這個部署沒開排程」）；`server.max_page_schedules` 同一個上限也套在
  item 層級那份檔案、AI 存檔時就擋。
- ⚠️ 不在 config 的行為改變：頁面 `startRun` 與排程的 `run` 從「只認 profile 宣告的 workflow」變成
  「profile ∪ item 自己 `.workflows/` 的」；沒有設定能回到舊判準。

### 2026-09-16 · e096f463 · #810 workflow.json 的 `agent` / `sandbox` 步驟 `cache` 必填 {#pr-810}

**行為**（⚠️ 破壞性，改不到的是使用者 workspace 裡的檔案）

- 既有省略 `cache` 的 `.workflows/*.json` 部署後**解析失敗**——不再靜默消失：Workflows 面板列出它和原因
  （`steps[N]: \`cache\` is required — …`，沒有 Run）、排程列標「解析失敗」不開火、`save_schedules` 拒絕。
  修法是由 AI／人用 `save_workflow` 補上每步的 `cache`（`false` 給會碰外界／有副作用的，`true` 給輸入全在
  arguments 的）。起因：排程跑的 workflow 每步預設 `true`，第二次開火每步拿收據、什麼都不做。
  repo 內的範本與 playground `dsl` profile 已補齊。

### 2026-09-16 · a4b890b7 · #809 沒有 request 的 turn 要憑證：`IRequestEnv.env_without_request` {#pr-809}

**k8s · CI 側**（只在部署有自訂 `server.request_env` 實作時）

- 介面多了 `env_without_request(user_id, item_id)`，給**沒有人按送出**的 turn（排程、事件觸發、頁面按鈕
  起的 workflow、goal 續跑）要變數。預設回空 = 那些 turn 跟以前一樣拿不到 request env；要讓它們有憑證就實作它。
  ⚠️ `user_id` 是**歸屬**不是在場（排程與 WUI 按鈕的 run 記在 item **owner** 名下，owner 是可改的自由文字）：
  按 `user_id` 發個人憑證等於把 owner 的憑證交給每個能寫排程／能按按鈕的人；用共用服務帳號，或自己依
  `item_id` 加規則。

### 2026-09-18 · cd96c6ef · #813 孤兒 blob 回收改成 job：`blob-gc` JobType {#pr-813}

**行為**（⚠️ 不動設定行為就變——API OOM 的另一個修法）

- reconcile（specstar `gc(mode="reconcile")`）**不再在 API pod 上執行**。以前搶到 lease 的那顆 API pod 每
  `gc_interval_sec` 把每個 blob-capable model 的全部 ResourceMeta（含向量）一次載進記憶體——pod 死前最後一行
  就是 `blob-gc: won lease`。現在 API 每個 window 只 enqueue 一個 `BlobGcJob`，工作在 `blob-gc` worker 上跑。
- **跑完的 pass 會回收 job log**：specstar 把每個 job 的 log 存成沒人引用的 keyed blob，reconcile 把它當孤兒，
  超過 `gc_t1` 隔離、`gc_t2` 後刪（約 25h）；`GET /api/<job-model>/<id>/logs` 對更舊的 job 回 204。
  master 上 pass 在 prod 從沒跑完（OOM），log 活著是意外。

**k8s · CI 側**（`run_consumers: false` 的部署）

- 多一種 JobType `blob-gc` → `rca-worker-blob-gc` Deployment（`python -m workspace_app.worker blob-gc`）。
  **這個 worker 開機組的是 API 自己那整套**（`workspace_app.__main__.build_app`，只組不 serve）：reconcile 只從
  已註冊的 model 算 live 集合，拿部分註冊表跑會把缺的 model 引用的 blob 隔離、`gc_t2` 後刪掉；每次 enqueue
  都帶 API 端的 model 清單，runner 少任何一個就**拒跑**（job FAILED、log 點名）。記憶體要照「一次持有單一
  model 的全部 ResourceMeta（doc-chunk / cluster-member 每一列都帶向量）」給，`workers.yaml` 的註解有寫；
  它同時掛 `data` 與 `scratch` 兩個磁碟區。
  漏加的症狀：孤兒 blob 不再回收（只長不消，不掉資料）；`/monitor/summary` 的 `blob_gc` / `ws_census` 趨勢停住。
- 同 PR 順手修的既有 bug：刪「從沒宣告 schedule 的 item」在 lifespan 有跑的部署會 500「failed partway」
  （2026-09-09 的 48f09a55 起）；現在不會。另外四個協調 model 改在 `create_app` 無條件註冊——Postgres 上多兩個
  永遠空的 model（各三張表），無害。

### 2026-09-18 · d94f6b77 · #811 WUI 總覽：`/wui` 列出 Deploy 過的頁面（`deployed-wui`） {#pr-811}

**設定** — 不動。沒有新旋鈕。

**資料**

- 新 specstar model **`deployed-wui`**（`api/wui_deploy.py`，post-`spec.apply` 註冊、沒有 auto-CRUD 路由）。
  **不用回填**：新表，上線時沒有任何列；一列只在有人按 Deploy 時寫入。**在這之前 Deploy 過的頁面不會
  出現在總覽，要到頁面上再按一次 Deploy**——這是設計（plan-wui-overview：Deploy 是「上架」的唯一一扇門，
  平台不掃 workspace 找 `view: wui`），不是遺漏。`icon` / `color` 兩個欄位（同一 PR 後半加的）都有預設值
  `""`，加欄位之前的列讀出來就是「沒有」、總覽畫預設圓圈和 App 的顏色；要用就在 view 檔加 `icon:` /
  `color:` 再 Deploy 一次。
- 我的最愛、卡片/表格的選擇都在瀏覽器的 `localStorage`（`rca.wuiFavourites`、`rca.wuiView`），
  不上伺服器：沒東西要遷、沒東西跨裝置。
- `GET /wui` 每一列多帶 `item_owner`（和 `item_title` 同一次讀取），前端靠它畫 owner 和「我的」篩選。

**行為**（⚠️ 不動設定行為就變）

- 工具列的 **Deploy** 多做第四步：build、確認頁面打得開之後，把這一頁**列上總覽**，四步都成才端出網址；
  上架失敗（最常見是沒有這個 item 的 `edit_content`）Deploy 就整個算失敗，不會端出網址。
- 導覽多一個入口 **WUI**（`/wui`），人人可見；列表按 item 的 `read_content` 過濾，**下架**只給有
  `edit_content` 的人。

**k8s · CI 側** — 不動。`sandbox-host/`、`kubernetes/` 沒改。

**確認做完**

- `GET /api/wui` 回 `{"pages": []}`（新部署）或已列的頁面；任一頁按 Deploy 後出現在裡面。
- `/wui` 開得出來、卡片模式預設；沒有 `edit_content` 的人看不到「下架」。
### 2026-09-18 · bc5c8cce · #815 SIGTERM 真的 graceful；app 聊天的 turn 換 pod 接手 {#pr-815}

**行為**（⚠️ 不動設定行為就變）

- 以前 uvicorn 在 SIGTERM 後**無限等**所有連線結束才跑 lifespan shutdown，而聊天／monitor 的 SSE 永不結束：
  只要收到信號時有人開著串流（rollout 幾乎一定有），turn drain 與 sandbox 拆除就跑不到、pod 在
  `terminationGracePeriodSeconds`（k8s 預設 30 秒）到期被 SIGKILL（本機探針 + uvicorn 原始碼推得；線上 log 沒看過）。
  現在 SIGTERM 當下 `/api/readyz` 回 503、所有 SSE 送 EOF（前端重連到活的 pod）、lifespan 在**一個 deadline**
  （`server.shutdown_budget_sec`，預設 20）內 drain：跑完的 turn 存檔；**app 聊天**跑不完的（在跑、排隊、還在準備
  的都算）先放掉認領再 cancel，**不存** partial、**不寫**「interrupted」，由別的 pod 乾淨重跑；**KB 聊天沒有認領**，
  超過預算的照舊 cancel、存 partial、寫標記。
- **app 聊天的 turn 換 pod 接手**：`ChatSendService` 每次 send 在存下問題的同時開一列耐久認領（新 model `turn-claim`，
  post-apply 註冊、無 CRUD 路由、**不需回填**；帶完整 send 配方，**不含**從 request 組出來的 env——重跑問
  `env_without_request`，`user_id` 是提問的人）。fleet 裡一顆 pod（`ScanLease`）每 `server.turn_reclaim_interval_sec`
  （預設 5 秒）掃孤兒認領，以對話為單位、整把拿或整把不拿：原 pod 放手的立刻接；心跳過期（30 秒）**且**那把 key 上
  沒有任何認領在 30 秒內剛開或剛被接（剛開、剛接的心跳還沒落地，不算孤兒）的整把接下、推一次 `TurnEpoch`、
  照順序重跑；重跑上限 2 次，再孤兒就寫一則 error 結尾（使用者看得到、可以重送）。兩個沒解、只明說的縫：
  兩顆 pod 的 tick 都先列表再各自 take、又在心跳過期兩側各讀一次，仍可能分著拿（一邊重跑被當 interrupted）；
  specstar 的 CAS 是 check-then-set，同一毫秒兩個 take 都會「贏」（後寫的擁有，另一份 `is_mine` 為 False）。
  認領就是帳本（回覆存進去才刪、不看對話尾巴猜）；代價：pod 恰好死在「回覆已存、認領還沒刪」那一毫秒時會多一個答案。
  升版當下在跑的 turn 沒有認領列，那一批仍是舊行為（pod 死就停在問題上）。
- shutdown 的 sandbox 拆除改用 `kill_idle` 的規則：先 write-back，整個 fleet 閒置超過 idle 門檻的才 kill，否則只丟掉
  本 pod 的 session（sandbox 是共用的，無條件 kill 會砍掉 peer 剛接手的那個）。`kind: local` 單機重啟後最近用過的
  item dir 會留在 scratch 上（跟以前 crash 一樣），碰到才被 idle reap。
- `read_image` / `read_page` / 畫圖審圖 / doc-question 回答的同步 LLM 呼叫從 event loop 搬到 thread——這是 liveness
  probe 失敗被殺的元凶。boot 失敗的 exit code 回到 3（`Server.run` 取代 `uvicorn.run` 後曾變 0）。

**設定**

- `server.shutdown_budget_sec`（新；預設 20；也是 uvicorn 的 `timeout_graceful_shutdown`）、
  `server.turn_reclaim_interval_sec`（新；預設 5；`0` = 關）。都有預設，不設即生效。`run_consumers: false` 不影響
  （sweeper 產出的是 turn，只有 API pod 能跑，留在 API）。

**k8s · CI 側**

- **rollout 前（跟新映像同一次 apply）**：`rca-app` 加 `terminationGracePeriodSeconds: 90`（≥ uvicorn 等待 ≤ budget + lifespan drain ≤ budget + 每個還有
  turn 的 engine 各 4 秒 + `preStop` 5 秒 + 拆除；預設值 20 + 28 + 5 = 53 秒進拆除）與
  `lifecycle.preStop.exec: sleep 5`（pod 刪除時 k8s 同時拿掉 endpoint 與送 SIGTERM，sleep 讓移除先傳開）。
  漏加的症狀：跟以前一樣——rollout 時 30 秒到期 SIGKILL，在跑的 turn 沒交接、對話停在問題上。
  範例見 `kubernetes/base/deployment.yaml`。

**確認做完**

- **rollout 後**：看任一 API pod 的結束 log（`kubectl logs <api-pod> --previous | grep -E 'drain: begun|shutdown complete'`）：`drain: begun` → `lifespan: shutdown complete` 在 budget 內出現（這些是 INFO
  行，app 沒設 root logger 時只有 WARNING 以上會印——本機可用 `scripts/check_sigterm_drain.sh` 驗，它自己包了
  `basicConfig`）。另外 `terminationGracePeriodSeconds` 已生效：`kubectl get pod <api-pod> -o jsonpath='{.spec.terminationGracePeriodSeconds}'` 回 `90`。

---

### 2026-09-18 · 06131733 · #818 skill hub：使用者之間分享 skill，不經過 dev 的版本庫（`skill-hub-entry`） {#pr-818}

**設定** — 不動。沒有新旋鈕。

**資料**

- 新 specstar model **`skill-hub-entry`**（`apps/skill_hub.py`，post-`spec.apply` 註冊、**沒有 auto-CRUD 路由**：
  寫入只走會先審查的 `publish_skill`）。`owner` / `name` / `forked_from` 有索引。**不用回填**：新表，上線時
  沒有任何列。檔案是 FileStore 裡 `skill-hub:<entry id>:<version>` 命名空間下的 blob，一個發布版本一個命名空間；
  列只在新版本寫完後才指過去，舊版本的命名空間在那之後才清——中途失敗留下的是沒人指的孤兒 blob，不是指向空的列。
- `SkillOrigin`（副本的 `.origin` manifest）多了 `entry` 欄位，預設 `""`；既有的 package skill 副本照舊解碼，不用動。
  ⚠️ **回滾**（`回滾前`）：`source: "hub"` 的 `.origin` 有**兩種**來源——從 skill hub **裝過**的副本，以及
  **發布過**的那個資料夾（發布方自己寫的、或本來就是 hub 副本的 `.skill/<name>/`：`publish_skill` 發完會把它的
  `.origin` 改寫成指向剛發的條目，讓面板不會對它自己提「有新版」；本來是 package skill 副本的資料夾**不改**，
  發布不動它在這個 item 裡的來源與預設開關）——舊碼的 enum 都不認得。漏做的症狀：**回滾後那個 item 的
  `GET …/skills` 與 Refresh 會 500**。package skill 的副本不受影響。要回滾就先把那些 `.skill/<name>/.origin`
  刪掉（副本本身照常可用，只是不再知道上游；發布方的資料夾則變回一般 workspace skill）。

**行為**（⚠️ 不動設定行為就變）

- 出貨的四個 app（`rca` / `pm` / `playground` / `topic-hub`）在 `agent.tools` 加了 `publish_skill` / `install_skill` /
  `search_skill_hub`，在 `agent.skills` 加了 `skill-hub`（`pm/default` profile 也列入）。**部署方自己的 app 若有
  `save_skill`，比照加**（`rollout 前`，改 fork 裡的 `app.json` / profile 再 build；為什麼：tool 的授權表
  是 App 的 ceiling，沒列就不會建給 agent；漏做的症狀：Skills 面板兩顆按鈕都在，「從 skill hub 裝」走 route
  照常能用，「發布」放進對話框的那句話會讓 agent 回答它沒有 `publish_skill`）。`TOOL_VERBS`：`publish_skill` /
  `install_skill` 吃 `edit_content`（和 `save_skill` 同）；自訂 preset 的 ceiling 照推。`publish_skill` 對
  sub-agent 是禁的（`SUBAGENT_FORBIDDEN_TOOLS`）。
- Skills 面板的 `GET …/skills` 多了 `upstream` 欄位（`live` / `unpublished` / `deleted` / `null`）；既有 package
  副本讀 `live`（上游從 package 移除時 `deleted`，`update_available` 照舊 `false`）。舊 API pod 沒帶這欄時前端
  照今天的行為。
- AI 審查走發布那個 turn 的 runner，**等不到就不上架**（tool 回錯誤、對話窗看到「審查服務無法連線」），沒有
  「未審」狀態。429 的等待走 turn 既有的規則：preset 有 `fallbacks` 時是 `failover.rate_limit_budget_s`
  （preset 可覆寫、預設 7200 秒）；單一 endpoint 時是 runner 自己迴圈的 120 秒（`LitellmAgentRunner` 的
  `rate_limit_budget_s`，`get_runner` 目前**沒有**從設定帶入）——發布那個 turn 可能因此等很久，這是刻意的。
  一個條目上限 20 MiB（`SKILL_HUB_MAX_BYTES`），發布前先量大小、超過就不讀。
- 前端多了 `/skill-hub` 與 `/skill-hub/:id` 兩頁、導覽多一個入口「Skill hub」。

**k8s · CI 側** — 不動。`sandbox-host/`、`kubernetes/` 沒改。

**確認做完**

- `GET /api/skill-hub/entries` 回 `{"entries": []}`（新部署）；在任一 item 的 Skills 面板按「發布到 skill hub」、
  送出那句話後，對話窗看到審查結果，`/skill-hub` 列出那一條。
- 另一個 item 的 Skills 面板「從 skill hub 裝」看得到它、裝進去後那一列有「可在此編輯」、下一輪 `read_skill` 讀得到。
- 部署方自己的 app：`agent.tools` 有那三個、`agent.skills` 有 `skill-hub`，否則 agent 會說沒有 `publish_skill`。

### 2026-09-19 · 61bf533b · #827 onboarding 的文字改成 markdown、App 可以放圖（`GET /apps/{slug}/assets/{name}`） {#pr-827}

**設定** — 不動。沒有新旋鈕。

**資料** — 不動。沒有新 model、沒有索引、沒有 Schema 版本變動；`app.json` 的 `onboarding` 多一個選填 `footer`
（預設 `""`），舊的 `app.json` 一字不改照常載入。

**行為**（⚠️ 不動設定行為就變）

- 歡迎卡（`OnboardingModal`：Launcher 的平台層 + 每個 App 的 dashboard）的 `intro`、每個 point 的 `body`
  與新的 `footer` 現在當 **markdown**（GFM）渲染，不再是純文字；point 的 `title` 仍是純文字。內建五個 App 的
  文字掃過：只有 `pm` 一處反引號（`` `issues/N.md` ``）會變成行內程式碼，正是作者原意；沒有別的變化。
  **部署方自己的 App**（fork 裡的 `app.json`）若 onboarding 文字含 `*` `_` `#` `[` `` ` `` `$`，畫面會變排版
  （`rollout 前` 掃一次：`grep -n '"body"\|"intro"\|"footer"' apps/<slug>/app.json`；為什麼：純文字是合法
  markdown，但這幾個字元在 markdown 裡有意思——`$` 是因為這條管線含數學（`$5 and $10` 之間會被畫成公式）；
  `<` 不在清單裡：沒有 raw HTML，`<b>` 就照字面顯示（唯一例外是 GFM 的 `<https://…>` 自動連結，正是作者要的）；漏做的症狀：歡迎卡裡出現粗體／標題／連結／公式不是作者要的）。
- `rca` 的 onboarding **版本號 1 → 2**（第一個 point 多了建立表單的截圖）：每個使用者會**再看到一次** RCA 的
  歡迎卡，按「永遠不顯示」後就不再出現——這是 #161 定義的語意（教學內容變了就重新顯示），不是 bug。
- 新的唯讀路由 `GET /apps/{slug}/assets/{name}`：吐 App 目錄下 `assets/<name>` 的圖（副檔名白名單同 icon：
  png / svg / jpg / jpeg / webp / gif；純檔名；其他一律 404），**沒有額外授權**——跟 `/apps/{slug}` 同級，
  圖是 App 的公開說明。fork 裡的 App 要放圖就放 `apps/<slug>/assets/`，markdown 寫 `![](assets/<name>)`；
  寫法見 `docs/adding-an-app.md` 的 `onboarding` 欄位。

**k8s · CI 側** — 不動。`sandbox-host/`、`kubernetes/` 沒改；映像照常把 `assets/` 一起包（hatch 包整個
`src/workspace_app`，跟 profile 的 `*.tpl` 一樣）。

**確認做完**

- `GET /api/apps/rca/assets/create-investigation.png` 回 `200` + `image/png`；`GET /api/apps/rca` 的
  `onboarding.version` 是 `"2"`、`onboarding.footer` 存在（`""`）。
- 開 RCA 的 dashboard：歡迎卡第一個 point 底下有「Start an investigation」表單的截圖；390px 寬也是滿版一張、
  三個 point 都在（卡片會捲）。
- 部署方自己的 App：歡迎卡的字沒有多出粗體／標題／連結。

---
### 2026-09-19 · cd28f838 · #824 author-skill 存檔前先照 writing-for-agents 整理一遍（`references/` 隨 skill 出貨） {#pr-824}

**設定** — 不動。沒有新旋鈕。

**資料** — 不動。沒有新 model、沒有回填。

**行為**（⚠️ 不動設定行為就變）

- 內建的 `author-skill` 從此**帶著檔案**出貨（`references/writing-for-agents.md`，Matt Pocock 的規則，MIT）。
  依 #589 的機制，帶檔案的 skill 在每個 workspace **第一次** `read_skill` / Apply 時會被複製成該 workspace 自己的
  `.skill/author-skill/`（之前它只有 `SKILL.md`，所以從不複製、永遠讀出貨版）。從那一刻起，dev 之後改出貨的
  `sample-skills/author-skill/SKILL.md`，**既有的 workspace 不會自動跟上**——要在那個 item 的 Skills 面板按
  「更新為出貨版本」（`rollout 後`，不用一次做完；只在你希望某個既有 item 拿到新版 guide 時逐 item 按）。
  漏做的症狀：部署了新版 guide，某些 item 的 agent 還照舊步驟走——不是沒部署到，是那個 item 有自己的副本。
  新 item、以及部署前從沒在該 item 用過 `author-skill` 的 item，第一次讀到的就是新版，不用動。
- `author-skill` 本身的步驟從六步變七步：草擬前先讀那份規則、審閱後多一步「整理」（只改措辭不改內容、告訴使用者
  收緊了什麼）、skill 的 `name` 改成在第一步就以 kebab-case 定下（因為內文指向 `.skill/<name>/references/…` 要在
  存檔前就寫得出來）。agent 幫使用者做 skill 時會多一輪對話與一次 `read_file`；沒有旋鈕可關。

**k8s · CI 側** — 不動。`sandbox-host/`、`kubernetes/` 沒改。

**確認做完**

- 在任一 item 跟助理說「幫我做一個 skill」：對話裡看得到它 `read_file` 讀 `.skill/author-skill/references/writing-for-agents.md`，
  草稿給你看之後、存檔之前多一段「整理」。
- 那個 item 的 Skills 面板裡 `author-skill` 這一列從此是副本（多了「還原成出貨版本」）；改了出貨 guide 之後那一列才會出現
  「更新為出貨版本」，按了才換新。

---
### 2026-09-19 · d0ba5d2d · #823 從聊天視窗匯出文字（json / md）與影片：`chat-video` JobType、自己的映像 {#pr-823}

**行為**（不動設定也會多出來的東西）

- chat header 的 Export 開一個對話框：文字 JSON（照舊）、文字 Markdown（`?format=md`）、影片；三者都可以選訊息範圍
  （`?start=&end=`，絕對位置、半開）。影片排一個 `ChatVideoJob`，**寫進 item 的 workspace** `/exports/chat-video/…`
  （算 workspace 額度），旁邊的 `<輸出檔>.progress.json` 是進度也是取消把手（刪掉 = 取消，worker 最慢十來秒停：心跳 10 秒 + 錄影切片 2 秒），`<輸出檔>.chat.json`
  是那次的輸入（留著，改了再送就重生）。也能直接打 `POST /a/{slug}/items/{item_id}/chat-video`
  `{transcript, options, output_path?}` 用手寫的 transcript 生影片；gate 是 `read_content` + `add_content`。

**設定**

- 新段 `chat_video:`（`max_pixels` 1920×1080、`max_seconds` 180、`max_output_bytes` 100 MB、`heartbeat_seconds` 10、
  `stale_after_seconds` 60）。都有預設，不設即生效；表單只給上限內的值、伺服端照這段擋（422 點名哪個上限）。五個值都要正整數（留空 = null 也不行）、
  `stale_after_seconds` 要大於 `heartbeat_seconds`，否則開不了機（0 秒的心跳是每秒上萬次寫檔；不比心跳長的規則把在做的當死掉）。
  `max_output_bytes` 也是素材預讀的上限（請求的素材預算超過它會被夾到它，不是拒絕）。
  **改大 `max_pixels` 要重量 worker 的記憶體**（[chat-video.md 要多少資源](chat-video.md#要多少資源量的41-秒的範例1080p)）。
- `server.run_consumers: true`（單機 all-in-one）時 API 進程自己吃 `chat-video` job：那台要裝 `uv sync --extra chat-video`
  + `playwright install --with-deps chromium` + `ffmpeg` + `fonts-noto-cjk`；沒裝的話 job 失敗、進度檔寫那句安裝提示，API 不受影響。

**資料** — 不動。新 model `chat-video-job`（job 列，索引 `status` / `partition_key`）是新表，上線時沒有列，不用回填。

**k8s · CI 側**（`run_consumers: false` 的部署）

- **rollout 前**：多一種 JobType `chat-video` → `rca-worker-chat-video` Deployment（`python -m workspace_app.worker chat-video`），
  **用自己的映像 `rca-app-chat-video`**（`docker/Dockerfile` 的 `chat-video` stage：app + `chat-video` extra + Chromium + ffmpeg +
  `fonts-noto-cjk`；多出來的是 Chromium 與它的共用函式庫 + ffmpeg，那一層 **+1.63 GB**（#834 量的）。不塞進 `rca-app`，每顆 API pod 沒理由多這些；
  **build 一定帶 `--target chat-video`**，不帶 target 做出來的是 API image——見 [#834](#pr-834)）。這個 worker 和 blob-gc 一樣是**從 API 自己那整套組的**
  （`build_app`，只組不 serve）——它要寫 workspace，所以要掛 `data` 與 `scratch` 兩個磁碟區、用同一個 configMap，能連到
  sandbox-host（`kind: http`）。記憶體照量到的給：request 1 Gi / limit 2 Gi（轉檔峰值 gif 640 MB、mp4 320 MB；
  `workers.yaml` 的註解有數字）。`terminationGracePeriodSeconds: 900`：SIGTERM 進來時在做的那支會做完才退，最壞是它自己的三個期限相加
  （錄影 `預估 × 1.5 + 30 s` = 300 s、ffmpeg 每段 300 s、gif 兩段）；排隊的比 grace 還長的話會被 SIGKILL，那支由 queue 重送——
  但要等 specstar 的 stale sweep（每 60 秒一次、15 秒沒心跳算死）先把它的列標掉才會真的交給下一顆 worker，從頭再做（同一個 token）；
  最多重做 3 次，之後列 FAILED、進度檔留著、膠囊一直說「worker 沒有回應」直到人刪掉它或下一次請求取代它。CI 要多 build / push 這個映像。
  漏加的症狀：前端按了「開始做影片」後進度膠囊停在「影片排隊中 0 / 約 N 秒」，`stale_after_seconds`（60 秒）後多一句
  「排隊 N 秒，還沒有 worker 接手」（排隊中的檔沒人改寫心跳，前端只說它知道的事；「worker 沒有回應」是錄到一半心跳停了才說）；
  job 永遠 pending；檔案樹裡的 `.progress.json` 的 `heartbeat_at` 停在排隊的那一刻。

**確認做完**

- `kubectl get deploy rca-worker-chat-video` 有 1 顆 ready；從任一 item 的 chat header 匯出 → 影片 → 開始做影片，
  進度列每 10 秒前進、幾十秒後 `/exports/chat-video/` 出現 `.mp4`。用 curl 送一份三則的手寫 transcript 也應出檔
  （[chat-video.md 從 API 出固定字句的影片](chat-video.md#從-api-出固定字句的影片)）。

---

### 2026-09-20 · a61886bb · #828 工具 modal 按套件折疊；整包授權在 picker 變成逐指令列 {#pr-828}

**行為**（沒有新設定；運營方不用做事，但要知道以下幾件事）

- item 的「助理可用的工具」modal 改成按套件折疊，而且 **app 授整包的套件（`tools[]` 寫 `rca-tools` 這種）現在一個指令
  一列**，每列可各自預設／開啟／關閉；agent 拿到的工具集也改成逐指令算——config 在「packages 齊了」的那一點定案
  （`apps/catalog.py:finalize_tool_grants`），chat／workflow／排程 turn、WUI 頁面的 `callTool`、picker、replay 讀的是同一份答案。
  `app.json` 不用改。
- 既有 item 存的整包鍵（`attached_tool_prefs` 裡的 `"rca-tools": false`）**繼續有效**：讀的時候當成該套件每個指令都釘成那個值
  （指令鍵優先）。使用者在 modal 第一次（有改動的）儲存時，那把整包鍵會被拆成逐指令鍵寫回——資料在 item 列上，沒有 migrate 要跑。
  漏知道的症狀：無。沒有指令的套件（`python-stack`，它是 sandbox 的 Python 載體）仍是一列。
- 隨之而來、沒有開關的幾個語意（都是「picker 關掉的指令就是關掉」）：workflow step 的 `tools:` 寫 `rca-tools` 時拿到的是
  **這個 item 持有的那幾個指令**（被釘掉的不在），寫 `rca-tools:spc` 這種指令名也可以（驗證器認得部署有的套件指令：拼錯的指令名會被拒；解不出的套件或沒有指令的套件寫 `pkg:x` 驗證器擋不了，執行時丟掉並在 log 留一行 `workflow node: tools not held by this item, dropped`）；sub-agent 定義的 `tools`
  可以寫整包名或指令名（`save_subagent` 接受、載入與委派時縮成持有的指令；它拒絕時的「Available」清單從此列的是指令名）；
  WUI 頁面叫一個被釘掉的指令會 403（訊息指向 tool picker）。一個整包鍵現在也管到 app 只授部分指令的套件（以前那種鍵是 no-op）。

**確認做完**：開任一 rca item 的工具 modal，`Rca Tools` 是一個可展開的組（10 列）；`GET /api/a/rca/items/<id>/tools`
的 `rca-tools:*` 列 `group` 都是 `rca-tools`。

---

### 2026-09-21 · ca9d33a8 · #834 docker：不帶 `--target` 的 build 又回到 API image；`chat-video` 層量到 +1.63 GB {#pr-834}

**設定** — 不動。**資料** — 不動。

**k8s · CI 側**

- Docker 不帶 `--target` 就 build 檔案裡**最後一個** stage。#823 把 `chat-video` stage 放在最後，所以 #823 之後照文件的
  `docker build -t rca-app … -f docker/Dockerfile .` 做出來的 `rca-app` 其實是 worker image：多 Chromium + ffmpeg（+1.63 GB）、
  `CMD` 是 `python -m workspace_app.worker chat-video`——而 `kubernetes/base/deployment.yaml` 的 API 容器**沒有**自己的 `command`，
  所以用那顆 image 起的「API pod」跑的是 worker 進程，不 serve HTTP：`/api/readyz` 永遠不 ready、rollout 卡住、舊 pod 繼續撐著。
  這版在最後補一個 `api` stage 把預設拉回 API。**`rollout 前`**：如果你們 CI 在 #823 之後 build 過 `rca-app`，用這版**重 build 一次**
  就瘦回去；worker image 一律 `--target chat-video`（`docs/deployment.md` §11 兩條指令）。
  漏做的症狀：新的 API pod 永遠不 ready，`kubectl logs` 裡是 worker 在消費 job、沒有 uvicorn；image 3 GB 級；
  `docker image inspect rca-app --format '{{.Config.Cmd}}'` 印的是 worker。

**確認做完**

- `docker image inspect rca-app:<tag> --format '{{.Config.Cmd}}'` 是 `[python -m workspace_app]`（不是 `workspace_app.worker chat-video`）；
  `docker run --rm rca-app:<tag> sh -c 'which ffmpeg; ls /ms-playwright'` 兩個都空。
- `docker run --rm rca-app-chat-video:<tag> sh -c 'which ffmpeg; ls /ms-playwright'` 有 `/usr/bin/ffmpeg` 與 `chromium-*`。

---

### 2026-09-22 · 86890da3 · #840 `server.run_consumers` 可以填清單；`${RUN_CONSUMERS}` 給的字串從此會被正確解析 {#pr-840}

**設定**（純 opt-in 的部分不用動；但要知道一個**行為改變**）

- 新形狀：`server.run_consumers: [index, card-gen, …]` = 只消費列出的 JobType（單機全包但跳過 `chat-video` 這種）。
  `true` / `false` 照舊。名字對 worker CLI 那張表驗證，拼錯**開機就拒絕**。不改設定的部署，行為不變——**除了下面兩條**。
- **行為改變、沒有開關**：以前 loader 不做型別轉換，`run_consumers: ${RUN_CONSUMERS}` 配 configmap 的 `RUN_CONSUMERS: "false"`
  到手的是**字串** `'false'`（truthy），所以用 `${RUN_CONSUMERS}` 接線的 API pod **一直在消費所有 JobType**，
  不是文件說的純 producer。這版起 `"false"` 就是 `false`。**`rollout 前`確認 worker Deployment 真的在跑**
  （base 的 `workers.yaml` 每種 JobType 一個；`kubectl get deploy | grep rca-worker-`）：worker 是冪等的 durable-queue 消費者，
  和舊 API pod 並存是安全的，先起再滾。如果你們的 `config.yaml` 寫的是字面 `false`，這條對你們沒有影響。
  漏做的症狀（哪種 job 沒 worker 就出哪種）：help 文件停在 `indexing`（`index`）、wiki 不再更新（`wiki`）、
  上傳的封存包一直 `pending`（`kb-import`）、blob GC 不再跑（`blob-gc`）、聊天影片匯出停在排隊（`chat-video`）。
  新版 API 的 stdout 會有一行 `⚠ consumers: NOT consumed on this process: …` 點名沒人消費的 JobType。
- **從「靜默接受」變「拒絕開機」**：YAML 的 `run_consumers:`（空值 / `null`）、`0` / `1`、`""`、mapping，和 `${RUN_CONSUMERS}`
  給的 `no` / `0` / `1` / `,` 以前都被吞掉（`null`、`0`、`""` 是 falsy → 純 producer；`1` 和 mapping → 全消費；env 給的
  `no` / `0` / `1` / `,` 是非空字串 → truthy → 全消費），這版起開機拒絕。`rollout 前` 看一眼你們的 `config.yaml` 這個 key
  是不是上面三種形狀之一（YAML 的 `yes` / `no` / `on` / `off` 是 PyYAML 布林，照常算 true / false）；漏做的症狀：新 pod
  CrashLoop，log 裡沒有 `config:` 那行也沒有 config dump（load 在它們之前跑；前面只有 nltk / LiteLLM 的 import 雜訊），
  最後一行是 `ValueError: server.run_consumers: …`。

**資料** — 不動。**k8s · CI 側** — manifest 沒改；configmap 的註解補了清單寫法，並把示範改成 block form
（原本的 `server: { run_consumers: ${RUN_CONSUMERS} }` 是 YAML parse error，照抄的 pod 從來起不來）。

**確認做完**

- 純 producer：`kubectl logs deploy/rca-app | grep 'run_consumers:'` 印的是 `run_consumers: false  # ← env`（舊版是帶引號的
  `run_consumers: "false"  # ← env`——引號就是字串沒被解析的證據），且 log 裡沒有任何 `→ start … consumer …` 這種 boot step。
  worker 那邊：`kubectl get deploy | grep rca-worker-` 列出你要的每一種（base 的 `workers.yaml` 九種都有）。
- 單機清單寫法：stdout 有 `→ start index consumer …`（你列的每一種一步）和一行 `⚠ consumers: NOT consumed on this process: …`
  （你沒列的那幾種，排序）。

### 2026-09-25 · e2758724 · #854 runtime view plugin 平台；`csv-table` 搬出 SPA、改由 plugin 目錄提供 {#pr-854}

**設定** — 不用動。新增選用的 `view_plugins.dir`（空 ⇒ `$WORKSPACE_VIEW_PLUGINS_DIR` ⇒ `<repo>/.view-plugins`，
映像裡是 `/app/.view-plugins`）。目錄不存在 = 沒有 plugin；**目錄裡任何一個 plugin 壞掉就拒絕開機**，
log 最後一行是 traceback 的 `workspace_app.view_plugins.discovery.ViewPluginError: …`，
後面點名是哪個 plugin 或哪個 kind（stdout 那行 `✗ discover view plugins (failed after …s): ViewPluginError` 不帶原因）。點開頭的目錄與 `lost+found` 會被略過。

**資料** — 不動。

**k8s · CI 側**

- **映像要經過新的 `view-plugins` stage 建出來**（`rollout 前`，build 時）。`docker/Dockerfile` 不帶 `--target`
  的 build 已經包含它（它排在 `app` 之前，`app` 把產物 `COPY` 到 `/app/.view-plugins`）；**自己寫 Dockerfile
  或自訂 build 流程的**要照做：`node view-plugins/build-web.mjs view-plugins/<name> <目錄>`（需要 node 與 pnpm），
  再跑 `python -m workspace_app.view_plugin check`。
  為什麼：`csv-table` 不再編進 SPA bundle，而是 SPA 開機時從 `GET /api/view-plugins` 載入。
  漏做的症狀：每個 `view: csv-table` 的面板顯示 `Unsupported view kind: csv-table`，其他畫面正常。
- **自己掛 plugin 目錄的**（設了 `view_plugins.dir` 或 `WORKSPACE_VIEW_PLUGINS_DIR` 指到 volume）要把
  `csv-table` 也建進去（`rollout 前`）：`uv run python -m workspace_app.view_plugin build view-plugins/csv-table <目錄>`。
  為什麼：映像裡的 `/app/.view-plugins` 只在沒改目錄時被讀到。漏做的症狀同上。
- **不走容器、`sandbox.kind: local` 直接跑 repo 的部署**：`rollout 前`跑 `make view-plugins`（寫到 `<repo>/.view-plugins`）。
  漏做的症狀同上。
- 反向代理 / CDN：SPA 的 `/shared/*.js`（import map 的目標，固定檔名）回 `Cache-Control: no-cache`；
  **不要**另外設規則把它們長期快取——重 build 之後舊的 `shared/*.js` 會配到新的雜湊 chunk，
  plugin 面板顯示 `view plugin "<名字>" is unavailable: …`。
- sandbox-host 這版**不用動**：本 PR 沒有任何 plugin 帶沙盒半邊。
- 這個 PR **無需動作**，只先講好規則（本 PR 的 plugin 都沒有沙盒半邊；#855 的 chart 會有）：`sandbox.kind: local`
  跑這個映像時，帶 `bundle` 沙盒半邊的 plugin **不會**擋開機——映像只裝 web 半邊，開機印
  `⚠ view plugin <名字>: sandbox.bundle … is not in this plugin dir…`，那個 plugin 需要沙盒的畫面逐次顯示錯誤
  （runner 502 說明兩種後端各自的修法）。為什麼不擋：預設部署就是 `kind: local`，擋了每個 API pod 都起不來。
  要它能算，在裝那種 plugin 的版本 `rollout 前` 掛一個用 `view_plugin build` 裝好的 plugin 目錄。
- **本機 / VM 的 `.workspace-tools` 快取會全部重建一次**（`uv run python scripts/prebuild_tools.py`，下次跑時自動發生）：
  工具包的建置標記納入了新的隔離 launcher 樣板。正式映像在 build 時就重建，沒有執行期成本；
  本機第一次會比平常久。

**確認做完**

- `kubectl logs deploy/rca-app | grep 'view plugins:'` 看到 `view plugins: csv-table ← /app/.view-plugins`
  （你改過目錄就是你的路徑）。
- 登入後 `GET /api/view-plugins` 回
  `[{"name": "csv-table", "sdk": "1", "kinds": ["csv-table"], "entry_url": "/view-plugins/csv-table/index.js"}]`。
- 在任一 item 開一個 `view: csv-table` + `source:` 指向 CSV 的 `*.ai.yaml`，畫出表格。

---

### 2026-09-27 · e45a8e6b · #855 chart view plugin：AI 用 `show_file` 秀出可互動圖表（`view: chart`） {#pr-855}

**設定** — 沒有新 key。但有一個**行為改變，沒有開關**：預設映像帶 `chart` plugin。

- 凡是同時擁有 `write_file` 與 `show_file` 的 app，每一輪 prompt 都會多這些：
  - `## Available views` 整段，約 610 字元（實測 606）：標題、一句說明，加上 chart 的四行（圖表、grid、
    `facet:` 縮圖牆、疊圖與相減）與 csv-table 的一行（接 `marking:` 的表格）；
  - skill 索引的 `chart` 一行，約 230 字元；
  - chart 的 SKILL.md 本文**不是每輪的成本**：和其他 skill 一樣，只在 AI `read_skill('chart')` 時才載入。
- AI 主張資料關係時，會寫 `views/*.ai.yaml` 再 `show_file`。
- **要關掉它**：從 plugin 目錄（`view_plugins.dir`）移除 `chart`。在某個 item 的 skill 偏好把 `chart`
  關掉，只拿掉那份 skill，`## Available views` 裡 chart 的那幾行仍在。
- **為你們的模型重調**：`uv run python -m workspace_app.view_plugin tune chart`，改
  `<plugin 目錄>/chart/skill/SKILL.md` 再重跑。下一輪對話就生效。

- 以下是 [#856](#pr-856)、[#857](#pr-857) 合進本分支之後、隨本 PR 一起進 master 的收尾
  （`docs/plan-view-plugins-pr5-finish.md`），同樣是**行為改變，沒有開關**：
  - **表格會依 marking 過濾**：內建的 entity `table` 與 `csv-table` 寫了 `marking:` 的，只剩被點亮的列
    （上方有「show all」可切換）；勾選列也會寫進 marking。沒寫 `marking:` 的表格和以前一樣。
  - **圖表不再在畫布裡畫 `title:`**，由 view 標頭顯示（標頭本來就有同一個標題）。
  - **使用者按「Save as table」會在 workspace 寫 `markings/<名字>-<yyyymmdd-hhmm>.csv`**：出現在檔案樹、
    會備份、**算進 workspace 額度**，需要新增檔案的權限；刪掉沒有副作用。
  - 帶時區的時間欄位照**欄位自己的時區**顯示並寫出時區名稱，不再隨看的人的瀏覽器時區改變。
  - `sandbox.kind: local` 開 jail 時，同一個沙盒同時跑的指令不再互相拆掉 `/dev`（[#859](https://github.com/HYChou0515/ai-workspace/issues/859)）：
    以前在 live check 裡，一個五圖版面 30 次查詢壞 5 次（壓測 300 次壞 9 次），壞的那格面板顯示 traceback。沙盒根目錄下的 `dev/` 不再在每個指令後刪除
    （留下一個空目錄），運營方不用做事。
  - 前端量元素寬度的共用 hook（`useContainerWidth`）改成一律回報含 padding 與邊框的寬度（第一次量本來就是）。
    原本只有 view 面板會受影響：內容寬度剛好在 480 px 上下時，面板在寬、窄兩種 padding 之間來回切換不停
    （實測約 10 秒 777 次 resize 回呼），面板標頭跟著上下跳。workspace 版面、分頁列、skills 視窗底列量的元素沒有
    左右 padding 或邊框，數值不變；對話面板標頭（決定標頭按鈕收進「⋯」的那個）左右各有 14 px padding，讀數大 28 px，
    但它只拿自己前後的讀數互相比，行為不變。運營方不用做事。

細節見 [chart：互動圖表 view plugin](view-plugin-chart.md)。

**資料** — 不動。沒有 `Schema` 升版。

- 縮圖牆的快取鍵與檔頭變了（加了排序統計、欄位清單與來源資訊），**每面縮圖牆在換版後第一次打開會重建一次快取**，
  時間與記憶體見 [#857](#pr-857) 的表；舊快取之後照 `cache_mb` 的上限被清掉。不用手動刪。
- 訊息上的 marking chip 多記一個內容摘要（`SentMarking.digest`，有預設值，舊訊息讀得出來）。換版**之前**送出的 chip
  按「Save as table」會被拒絕並說明「再送一次」，因為沒有摘要就無法確認檔案還是當時送出的值。

**k8s · CI 側**

- **sandbox-host 映像要重 build，時機是 `rollout 前`**。
  - 做什麼：它的 tools stage 現在會把 `view-plugins/*/sandbox-src` 建進 `builtin/chart`。圖表的聚合，
    以及 `show_file` 的 `validate`，都在沙盒裡跑這個 bundle。
  - 順序：sandbox-host 先上、API 後上。
  - 映像會變大：`builtin/chart` 自帶一份 Python 與 pandas、pyarrow（isolated launcher 的前提，
    使用者 `pip install` 的套件碰不到它）。
  - 漏做的症狀：
    - 打開任何 chart 檔，面板顯示 `view plugin "chart" could not run "query"`（502，沒有 `.tools/chart/launch`）；
    - AI 的 `show_file` 對 chart 檔的回覆多一句 `(view plugin 'chart' could not check this view: …)`：
      卡片照樣出現，但檔案沒經過檢查，打開後就是上一條的錯誤。
- **`sandbox.kind: local` 跑 API 映像的部署**（`kubernetes/base` 的預設 `SANDBOX_KIND: "local"` 就是），
  時機是 `rollout 前`：
  - 做什麼：用 `uv run python -m workspace_app.view_plugin build view-plugins/chart <目錄>` 把 chart 完整裝進
    一個 plugin 目錄（含 `sandbox/`），掛進 pod，並讓 `view_plugins.dir` 或 `WORKSPACE_VIEW_PLUGINS_DIR`
    指到它。記得連 `csv-table` 一起裝，見 #854 的條目。
  - 前提：在 **Linux、和 pod 相同的 CPU 架構**上 build。bundle 裡帶的是 build 機器上的那份 CPython，
    `launch` 經由 Linux 的動態載入器執行它；在 Mac 上 build 的目錄掛進去，開機不會警告（`sandbox/` 在），
    但每次呼叫都會失敗，面板顯示的是那個執行錯誤。
  - 為什麼：API 映像只裝 plugin 的 web 半邊。`kind: local` 的沙盒要從 plugin 目錄拿 chart 的 bundle，而映像裡
    沒有這份 bundle。
  - 漏做的症狀：開機照常，但 log 有一行
    `⚠ view plugin chart: sandbox.bundle 'sandbox' is not in this plugin dir, …`。之後每個 chart 面板顯示
    `view plugin "chart" could not run "query"`（502），AI 的 `show_file` 則附上 `could not check this view`。
  - 不走容器、直接跑 repo 的部署：`make view-plugins` 就會連 `sandbox/` 一起裝到 `<repo>/.view-plugins`。
- API 映像的 plugin stage（前端 `index.js` + skill）見 #854 的條目。
- **收尾（pr5）加了沙盒指令、改了 renderer 呼叫沙盒的方式，所以 sandbox-host 與 API 要照「sandbox-host 先上、API 後上」
  這個順序，而且兩者都是這一版**（`rollout` 時）。
  - 做什麼：用這一版重 build sandbox-host（上面第一條的同一件事），它的 chart bundle 會有 `lit_rows`、`facet_progress`、
    `facet_stack`，而且 `query` / `facet_build` 收 view 檔的路徑。
  - 為什麼：新的 renderer 傳給沙盒的是 view 檔路徑（spec 超過 128 KB 也畫得出來），舊的沙盒只收 spec 全文。
    新沙盒兩種都收，所以先上沙盒不會壞舊的前端。
  - 漏做的症狀：從 master 升上來、沒換 sandbox-host，症狀就是上面第一條的（沒有 `launch`，502）。
    **只有部署過這個分支較早的 build** 的環境，才會看到舊 bundle 的訊息：打開 chart，面板顯示
    `argument must be {'spec': <string>}`；打開縮圖牆顯示 `facet_build takes exactly ['spec'] (and an optional epoch)`；
    按「Save as table」得到 `unknown command: lit_rows`；縮圖牆的疊圖面板與建置進度出錯；`stack: true` 的圖在同一個位置、
    同一個顏色有多列時只畫出其中一列、疊出的高度少算（加總改在沙盒做了，舊 bundle 不加）；計數用的圓餅圖在 `keys:` 含被計數的欄位時，
    把計數值當成 key 寫進 marking（舊 bundle 的回應沒有告訴前端哪些欄位是聚合出來的）。
- **`sandbox.kind: local` 掛自己 plugin 目錄的部署**，`rollout 前`把 `chart` **與 `csv-table`** 用這一版重新
  `view_plugin build` 進那個目錄（做法同上）。
  - 為什麼：chart 的 `plugin.json` 多了 `provides` 與兩行 views，沙盒 bundle 多了指令；csv-table 的前端改成會接 marking，
    `plugin.json` 也多了一行 views。
  - 漏做的症狀：「Save as table」回 501「saving a marking as a table is not available in this deployment」；
    `csv-table` 的表格不跟著 marking 過濾；chart 面板的症狀同上一條。

**確認做完**

- `kind: http`：在 sandbox-host pod 裡，`/opt/tools/builtin/chart/launch` 沒帶參數，印出含 `validate` 與 `query` 的 JSON 清單。
- `kind: local`：API pod 的開機 log **沒有** `⚠ view plugin chart:` 那一行，而且在 pod 裡執行
  `<plugin 目錄>/chart/sandbox/launch` 沒帶參數，也印出同一份清單（這一步才證明 bundle 能在這台機器上跑）。
- `GET /api/view-plugins` 列出 `chart`。
- 在一個 workspace 放一份 CSV，叫 AI「用圖表說明 X 和 Y 的關係」：
  - 回覆出現一行 `… rows; <欄位> <最小>–<最大>` 摘要與一張卡片；
  - 點開卡片是可以框選的圖表；
  - 有 `highlight:` 時，被點亮的點保持原色，其餘變淡。
- 收尾（pr5）：`launch` 不帶參數印出的清單有 9 個指令：`validate`、`query`、`lit_rows`、`facet_build`、`facet_progress`、
  `facet_index`、`facet_page`、`facet_exact`、`facet_stack`。在一張有 `keys:` 與 `marking:` 的圖上框選幾個點，
  標頭的「Save as table」寫出 `markings/<名字>-<時間>.csv`，打開是被點亮的列；同一個 `marking:` 的 `csv-table`
  只剩那幾列。

---

### 2026-09-27 · e45a8e6b · #856 view 之間的連動選取（markings）隨訊息送給 AI；`show_file` 可以一次秀一組分割版面 {#pr-856}

隨 [#855](#pr-855) 進 master：#856 合進 #855 的分支，分支再 rebase 到 master，所以沒有自己的 merge commit。

**設定** — 沒有新 key。以下是**行為改變，沒有開關**（運營方不用做事，但要知道）：

- **使用者的 workspace 會多出 `.markings/` 資料夾。** 使用者在 `chart` view（#855）上框選、寫進有名字的 marking
  （同一個 `marking:` 的圖彼此連動，見 [chart 說明](view-plugin-chart.md)）之後送訊息，composer 上方會列出
  這些 marking 的 chip；留著的那幾個隨訊息寫成 `.markings/<name>.json`（marking 的值），AI 讀這個檔案。
  為什麼寫檔而不是塞進 prompt：值可以上千個，每輪都塞進 prompt 太大；prompt 只放一行摘要（名稱、每欄幾個值、路徑），值留在檔案裡。
  沒送出的選取什麼都不寫。檔案出現在檔案樹、會被備份、**算進 workspace 額度**，和使用者自己寫的檔一樣；刪掉沒有副作用
  （下次送同一個 marking 會再寫一次）。
- workspace 還有空間、但放不下某個 marking 檔時，那個 chip 會標成「未送出」並附原因（檔案層拒絕寫入的那句，例如
  `workspace is full: … bytes used, and this write does not fit`），**訊息本身照送**。workspace **已經滿了**的話，
  和以前一樣整則訊息在送出時就被 507 擋下（#538 的 `admit_turn`），不會走到寫 marking 這一步。
- 寫 marking 檔要的權限和其他寫檔路徑一樣：新檔要 `add_content`、覆寫要 `edit_content`。只有 `converse`（能聊天、不能寫檔）
  的成員送 marking，那個 chip 會標成「未送出」，訊息照送。
  漏知道的症狀：使用者回報「我框的東西 AI 說沒看到」——看那則訊息上的 chip 是不是紅的。
- 聊天模式（workspace 收起來）點 `show_file` 秀出的檔案卡，改成在新分頁開 `/a/<app>/<item>/view?path=…`
  （只有編輯區的頁面），不再是原始檔案的下載網址——`.ai.yaml` 從此顯示成 view 而不是 YAML 原文。
  圖片縮圖仍直接讀檔案本身。這個網址不是授權：打不開 item 的人照樣被 API 擋。

- chart 的 `SKILL.md` 多了 `marking:` 與「幾張連動圖用 `show_file(layout=…)` 一起秀」兩段；只在 AI
  `read_skill('chart')` 時載入，每輪 prompt 的固定成本不變。

- 瀏覽器每個分頁對同一個 item 的 `/stream` 長連線從「每個開著的 `.ai.yaml` view 各一條」變成共用一條，另外 agent 一條、
  聊天一條——工作區頁面 3 條、純編輯區頁面（沒有聊天）2 條，不再隨開著的 view 增加。以前一個版面開 4 張圖要 7 條，
  瀏覽器對同一 host 只開 6 條，第 7 條和之後送訊息的請求就永遠排隊（live check 實測）。
  運營方不用做事；ingress 看到的長連線數會變少。

**資料** — 不用 migrate：`Message` 多了一個有預設值的 `markings` 欄位（舊訊息讀出來是空清單），
沒有 `Schema` 升版。

**k8s · CI 側** — 不動（新頁面是 SPA 路由，同一個 image）。

**確認做完**

- 在一個有兩個 `chart` view 共用 `marking:` 的 item 裡框選、送一則訊息：composer 上方出現 chip；送出後那則訊息下面有同樣的 chip，
  重新整理還在；檔案樹多了 `.markings/<name>.json`，內容是 `{"name", "sources", "columns"}`。
- 聊天模式點一張 `show_file` 卡：新分頁的網址是 `…/view?path=…`，畫面只有編輯區（沒有檔案樹、沒有聊天）。

---

### 2026-09-27 · e45a8e6b · #857 chart 的 `facet:`：上千個群組的縮圖牆，疊圖與相減，依排名選取寫進 marking {#pr-857}

隨 [#855](#pr-855) 進 master：#857 合進 #855 的分支，分支再 rebase 到 master，所以沒有自己的 merge commit。

**設定** — 沒有新 config key。`facet.cache_mb` 是 **spec 裡**的旋鈕（寫在 `.ai.yaml`），不是部署設定。
以下是**行為改變，沒有開關**（運營方要知道的是沙盒的 scratch 磁碟，以及建快取在沙盒指令的時間與記憶體上限之內）：

- **每個沙盒的 `.home/.cache/views/` 會出現縮圖牆的快取檔（`*.vcache`）。** `facet:` 的 chart 第一次打開時，
  沙盒讀一次來源檔、建一份快取，之後捲動、換排序、放大都從快取取，不再讀來源。
  - 位置在沙盒的 infra 區（`.home`，和 workspace 並列）：**不算 workspace 額度、不出現在檔案樹、不備份**，
    沙盒被回收時一起刪掉。
  - 大小：連續值每格約 9 bytes（1 byte 量化色碼 + 8 bytes 精確值），類別值每格 1 byte。
    例：200 組 × 50,000 格的連續值約 90 MB。
  - 上限：每次建快取時，沙盒依 spec 的 `facet.cache_mb`（預設 500 MB）把整個 `.home/.cache/views/`
    修到上限內，最久沒用的先刪。這個目錄是**同一個沙盒裡所有縮圖牆共用**的，所以一份 spec 設的上限管的是全部。
  - **scratch 容量要這樣估（rollout 前）**：同時活著的沙盒數 × 500 MB（或你們預期的 `cache_mb`），
    再加上原本 workspace 與 `.home` 的用量。為什麼在 rollout 前：換版之後第一個打開縮圖牆的人就開始寫快取；
    沒估的症狀是 scratch 卷寫滿，連帶所有沙盒的寫檔一起失敗，不只縮圖牆。
- **建快取的成本在沙盒的 cgroup 裡。** 在開發機（32 核，量測時 load average 1.4–3.5）用 bundle 的 `facet_build`
  指令端到端實測（`launch` 照 runner 的方式呼叫、`SANDBOX_HOME` 指向全新的 `.home`），不是 CI 數字。
  時間是從啟動 `launch` 到它結束的 wall clock，峰值記憶體是那個程序的 `ru_maxrss`，每格跑三次取中位數。
  來源是隨機產生的測試資料（每列一個 group 字串、兩個整數座標 x / y、兩個 float），所以檔案大小只是這組資料的；
  spec 是 `mark: grid`、`color` 為 quantitative 的 float、依每組一個值的 float 欄位排序，x / y 分別宣告成
  `quantitative` 與 `ordinal` 各量一次。成本跟著列數與格數走，不跟檔案大小：

  | 來源 | 列數 | x / y | 第一次開啟 | 峰值記憶體 | 快取大小 |
  |---|---|---|---|---|---|
  | 1000 組 × 5041 格，CSV（128.6 MB） | 5.04M | quantitative | 4.0 秒 | 1.02 GB | 45.5 MB |
  | 同上 | 5.04M | ordinal | 3.7 秒 | 1.02 GB | 45.4 MB |
  | 同上，parquet（9.7 MB） | 5.04M | quantitative | 3.4 秒 | 1.33 GB | 45.5 MB |
  | 同上 | 5.04M | ordinal | 3.1 秒 | 1.35 GB | 45.4 MB |
  | 200 組 × 50,176 格，parquet（19.0 MB） | 10.0M | quantitative | 6.2 秒 | 2.43 GB | 90.9 MB |
  | 同上 | 10.0M | ordinal | 5.8 秒 | 2.44 GB | 90.7 MB |

  之後再打開（重用快取）約 0.3–0.4 秒、0.12 GB；捲動與放大（`facet_index` / `facet_page` / `facet_exact`）每次約 0.05–0.07 秒、
  約 25 MB，不載入 pandas。峰值記憶體大約和列數成正比（約每百萬列 0.2–0.27 GB）。
  - **時間上限（rollout 前檢查）**：建快取是一個沙盒指令，受每個指令的總時間上限管（`kind: http` 是
    sandbox-host 的 `SANDBOX_HOST_EXEC_TIMEOUT`，`kind: local` 是 `sandbox.exec_timeout`，預設都是 60 秒）。
    預設值離上表很遠，不用動；**你們若把它調低到接近上表的秒數（依你們機器與預期最大來源估），rollout 前調回來**。
    為什麼在 rollout 前：換版後第一個打開大縮圖牆的人就會撞到；AI 用 `show_file` 秀一份 `facet:` 檔也會，因為
    `show_file` 的 `validate` 就是建一次快取，受同一個上限管。沒做的症狀：那面縮圖牆的面板顯示建置已印出的進度行，
    最後一行是 `timed out after 60s (total) and was killed`（數字是你們設的上限），重開也一樣，因為沒建完就不會留下快取；
    AI 那邊則是 `show_file` 回 `error: view plugin 'chart' refused <檔案> — nothing was shown:`，下一行是同一句
    timed out，**卡片不出現**。
    另一個上限是 idle（`SANDBOX_HOST_LOG_TIMEOUT` / `sandbox.log_timeout`，預設也是 60 秒，沒有輸出多久就殺）：
    建置在讀檔前、讀完（`read N rows`）、分組完、寫完快取各印一行進度；上表每一列都量過相鄰兩行進度之間的空檔，最長的是 200 組那兩列的寫快取
    （quantitative 與 ordinal 都約 3.2–3.4 秒）；**若你們把它調低到接近這個秒數，rollout 前調回來**，
    沒做的症狀是最後一行變成 `no output for 60s; assumed hung and killed`（數字是你們設的上限）。
  - **記憶體上限（rollout 前檢查）**：沙盒的記憶體上限低於上表的量級時，大來源的第一次打開會被 OOM 殺掉；
    為什麼在 rollout 前：和時間上限一樣，換版後第一個打開大縮圖牆的人、或第一次 `show_file` 一份大 `facet:` 檔的 AI
    就會撞到。沒做的症狀：面板顯示那次建置已經印出的進度行（通常是 `read N rows`）或它的 exit code，重試也一樣；
    AI 的 `show_file` 回 `error: view plugin 'chart' refused <檔案> — nothing was shown:` 加上 exit code，卡片不出現。
    這兩個症狀沒有實際觀察過，是依指令的輸出方式與 `show_file` 處理非 0 結束的方式推的。
- `facet:` 的來源必須是 workspace 裡的表格檔（CSV / TSV / parquet）。`source: {entity: …}` 會被拒絕，
  畫面顯示原因：它沒有檔案版本，無法判斷快取是否過期。
- chart 的 `SKILL.md` 多了 `facet` 一段與一條「很多組長得一樣」的用法；只在 AI `read_skill('chart')` 時載入，
  每輪 prompt 的固定成本不變（`## Available views` 沒有改）。

**資料** — 不用 migrate，沒有 `Schema` 升版。

**k8s · CI 側**

- **rollout 前：scratch 容量估算與沙盒指令時間上限的檢查**，做法、為什麼與沒做的症狀見上面「行為」的
  「scratch 容量要這樣估」與「時間上限」兩條。
- **sandbox-host 用這一版重 build，順序照 [#855](#pr-855) 那條：sandbox-host 先上、API 後上。** 縮圖牆的沙盒指令
  （`facet_build` / `facet_progress` / `facet_index` / `facet_page` / `facet_exact` / `facet_stack`）在 chart 的沙盒
  bundle 裡，而那個 bundle 由 sandbox-host image 的 tools stage 建進 `builtin/chart`（同一個機制，做一次就夠）。
  從 master 升上來、沒換 sandbox-host 的症狀是 #855 那條的（沒有 `launch`，502）；只有部署過這個分支較早、
  還沒有縮圖牆的 build 的環境，才會看到 `unknown command: facet_build. available: validate, query`。

**確認做完**

- 在 sandbox-host pod 裡：`/opt/tools/builtin/chart/launch` 不帶參數，印出的清單含 `facet_build`、`facet_index`、
  `facet_page`、`facet_exact`。
- 打開一份 `facet:` 的 chart（寫法見 chart 的 `SKILL.md` 的 Facet 段落）：先出現「Opening the gallery…」；
  建置跑超過約一秒時，會換成「Building the gallery in the sandbox…」加上建置印出的進度行。接著是縮圖牆與「N groups」；
  捲動會載入後面的縮圖；只換排序方向立刻重排、不重建；換排序的欄位或統計會重建一次快取（小來源一閃而過）。
- 在那個 item 的沙盒目錄裡看得到 `.home/.cache/views/<64 個 hex>.vcache`。

---

### 2026-09-27 · 7a65ed6d · #862 marking 記整組：多欄位的選取只亮被選到的那幾組（#861） {#pr-862}

**設定** — 沒有新 key。**行為改變，沒有開關**（`docs/plan-marking-tuples.md`）：

- marking 記的是被選到的那幾列在 key 欄位上的值，一列一組。兩個以上欄位的 marking 只亮被選到的那幾組，
  不再亮各欄位值的所有組合：縮圖牆框 4 張就是「4 of 48 marked」，不再是 9。訊息上的 chip 數的是選到幾組
  （「m1 · 4 · by group, item」，zh-TW 是「依 group、item」，不再是「by group (2), item (2)」）；圖表的「N selected」
  與表格數被選到、被點亮的列（一列靠它的 key 值認得：兩層畫同一批列的圖，例如折線加點，以前每列算兩次，
  現在只算一次）。
- 彙總後的長條亮出被選到的部分：整根變暗，前面疊一根三分之一寬、靠左（橫向長條靠上緣）的亮長條，值是只算被選到的列的同一種彙總
  （平均值比整根高時就高出去），tooltip 多一行「picked: N」。
- 只有部分 key 欄位的 view（例如每個 group 一列的彙總表）照舊：包含被選到的列的那一格整個亮。
- 表格的 `keys:` 和 marking 的欄位不同（多一個或換一個欄位）時，在表格上勾選會整個取代 marking，
  不再保留這張表沒顯示的值（寫的是另一組欄位，就是另一個 marking）。欄位相同或是其中幾個時照舊保留。

**資料** — 沒有 `Schema` 升版，也沒有要跑的指令。

- `.markings/<名字>.json` 的格式改成 `{"name", "sources", "keys", "rows"}`。換版**之前**寫下的檔案還在 workspace 裡：
  AI 讀到的是舊格式；拿它「Save as table」會得到「the marking's file does not hold a marking」。同名 marking 再送一次就會覆寫成新格式。
- 換版之前送出的訊息 chip 讀回來沒有計數與欄位，只顯示名字；按「Save as table」會失敗：同名 marking 還沒在新版送過時，
  檔案還是舊格式，得到上一條的「the marking's file does not hold a marking」；送過之後，得到
  「… has changed since this message was sent」。兩種都是把 marking 再送一次，從那則新訊息的 chip 存。
- 升級進行中（新舊 pod 或新舊分頁並存時），帶 marking 送出的訊息會被拒絕（422，兩版的送出格式不同）；
  換完版、重新整理頁面就好。沒帶 marking 的訊息不受影響。

**k8s · CI 側**

- **view SDK 升到 2**（marking 的形狀是 SDK 的一部分）。**`sandbox.kind: local` 掛自己 plugin 目錄的部署**，
  `rollout 前`把 `chart` 與 `csv-table` 都用這一版重新 `view_plugin build` 進那個目錄（做法見 [#855](#pr-855)）。
  - 為什麼：瀏覽器的 loader 只載入和自己同一個 SDK 大版本的 plugin；舊的 bundle 讀的是舊形狀的 marking，載入了也會亮錯。
  - 漏做的症狀：每個 chart 與 csv-table 面板顯示
    `it was built for view SDK 1, and this app provides SDK 2`，畫不出來。
- **你們自己寫的 view plugin**（不論用哪一種 `sandbox.kind`），`rollout 前`把它的 `plugin.json` 改成 `"sdk": "2"`、
  重新 build 並裝回 plugin 目錄；有用到 marking 的，改用 `markingFrom` / `markingRows` / `isLit`（見
  [寫一個 view kind](view-kind-authoring.md) 4.4）。
  - 為什麼：loader 拒絕所有大版本不同的 plugin，不管它有沒有用到 marking。
  - 漏做的症狀：那個 plugin 的每個面板顯示同一句 `it was built for view SDK 1, and this app provides SDK 2`。
- **sandbox-host 映像要重 build，`rollout 前`，順序照舊是 sandbox-host 先上、API 後上。**
  - 做什麼：chart 的沙盒 bundle 多了 `partials` 指令，`lit_rows` 改收 `keys` + `rows`。
  - 為什麼：新前端拆長條時問沙盒 `partials`；「Save as table」送的是新形狀的 marking。
  - 漏做的症狀：長條**不會**亮一段，被選到時整根亮，而且**沒有任何錯誤訊息**（前端把問不到當成不拆）；
    「Save as table」失敗，顯示沙盒對舊參數的拒絕。

**確認做完**

- `launch` 不帶參數印出的清單多了 `partials`（共 10 個指令）。
- 在一張 `keys: [group, item]`、`marking: m1` 的縮圖牆上框 4 張不同 group、不同 item 的縮圖：計數是「4 of N marked · by group, item」，
  而不是各 group 與各 item 的所有組合；旁邊一張依 group 計數、來源和縮圖牆相同的長條圖，每根亮的那段是那個 group 裡
  被框到的縮圖的**列數**（每張縮圖由很多列組成，所以通常比張數大）。
- 送出一則帶這個 marking 的訊息：chip 寫「m1 · 4 · by group, item」；`.markings/m1.json` 裡是 `keys` 與 4 列 `rows`。

### 2026-09-27 · 5ae1131e · #865 app 裡的 AI 讀得到平台的 docs 與設計計畫（readonly skill） {#pr-865}

**設定** — 沒有新 key。**行為改變，沒有開關**（`docs/plan-ai-reads-docs.md`）：

- 每個內建 app 多一個 shared skill `system-help`，預設開啟。使用者問「這個系統怎麼運作、為什麼這樣」時，
  AI 會讀平台自己的 docs 與設計計畫來回答，不再憑印象說。
- 新的 **readonly skill**：`SKILL.md` 標 `readonly: true` 的 shared skill（目前只有 `system-help`）。它的複本每次
  `read_skill` 都和這次部署附帶的版本比對，不同就整份重新複製；AI 的檔案工具與檔案 API 都不能改它——檔案 API 回
  **403**（`readonly_skill`），AI 的檔案工具收到一句說明。沙盒裡的 shell（`exec`）擋不到：被它改掉的檔案會留到下一次
  改版、複本整份重新複製為止。workspace 的全域搜尋與取代會跳過這份複本。
- 讀過這個 skill 的 workspace 會多約 3.6 MB（`docs/` 全部的文件與計畫），照算 workspace 容量；容量不夠時整份不複製，
  AI 的 `read_skill` 回報容量已滿。
- workspace 裡**原本就有使用者自己的 `.skill/system-help/`**（名字撞到）：那個資料夾原封不動保留，不會被刪，但名字已被
  保留，之後寫不進去；AI 的 `read_skill("system-help")` 讀到的不是平台的文件——資料夾裡有 `SKILL.md` 就讀到它，
  沒有就讀到平台的說明、但說明裡指的文件不在那裡。症狀：這個 workspace 的 AI 答不出系統設計的問題。處理：把那個資料夾
  改名。檔案樹的搬移與刪除都會被擋（兩端都檢查），請 AI 在 workspace 裡用 `exec` 改名（`exec` 不經過唯讀檢查）：
  - 要繼續當 skill 用：`mv .skill/system-help .skill/my-design`（`.skill/my-design` 不能已存在，否則會被搬進它裡面），並把 `.skill/my-design/SKILL.md` 開頭的
    `name:` 改成 `my-design`（skill 以資料夾名稱為準，名字對不上的會被略過）。
  - 只是要留著檔案：`mv .skill/system-help my-design`。
  改名後下一次 `read_skill("system-help")` 會複製平台的版本。該 app 若沒有開 `exec`，就只能靠在 sandbox 裡跑的
  程式（workflow 或 WUI 頁面的程式碼）改名；檔案樹與檔案操作都做不到。
- 升級時要知道的：日後若把一個**已經有人用過的**一般 skill 改成 readonly，AI 改過的複本會在下一次 `read_skill`
  被整份覆蓋。這一版的 `system-help` 是新的 skill，沒有舊複本。

**資料** — 沒有 `Schema` 升版，也沒有要跑的指令。

**k8s · CI 側**

- **image 要重 build，`rollout 前`。** `.dockerignore` 不再排除 `docs/`，Dockerfile 把 `docs/` 與 `mkdocs.yml`
  複製到 `/app`。
  - 為什麼：`system-help` skill 的 `docs` 與 `mkdocs.yml` 是指向 `../../docs` 與 `../../mkdocs.yml` 的連結，
    image 裡沒有它們，連結就是斷的。
  - 漏做的症狀：AI 呼叫 `read_skill("system-help")` 時工具本身失敗，錯誤是
    `FileNotFoundError … /app/sample-skills/system-help/docs`（斷掉的連結讀不到）；AI 拿不到任何文件。
- **自己維護 Dockerfile 或 `.dockerignore` 的部署**（例如另建 image 的版本），`rollout 前`比照上一條：build context
  要帶 `docs/`，image 要把 `docs/` 與 `mkdocs.yml` 放在 `sample-skills/` 的上一層。

**確認做完**

- `kubectl exec <api-pod> -- ls /app/sample-skills/system-help/docs/ | head` 列得出文件（`design-history.md`、
  `architecture.md`…），`ls /app/mkdocs.yml` 存在。
- 在任一 item 問 AI 一個系統怎麼運作的問題（例如「workflow 的 cache 是什麼意思」）：agent log 裡看得到它
  `read_skill("system-help")`，接著讀 `.skill/system-help/` 底下的文件或交給 `docs-reader`，回答附上文件名。
- 該 item 的 Skills 面板：`system-help` 那一列沒有「可在此編輯」，也沒有 Update / Reset。

---

### 2026-10-01 · 24e951d8 · #867 沙盒 chown 不再跟著 symlink 走：有斷掉連結的 item 打得開了 {#pr-867}

**設定** — 沒有新 key。**行為改變，沒有開關**：沙盒把 workspace 裡的檔案交給沙盒使用者時（sandbox-host 還原後的
`reown` 與 `_own`；app 在 `sandbox.isolation` 開啟時的 `_own`），路徑**最後一段**是 symlink 的話，改的是連結本身，
不再是連結指到的東西。

- 修的是：workspace 裡有一個**斷掉的 symlink**，這個 item 的沙盒被回收之後就再也建不起來，檔案樹回 500、使用者看起來
  像是資料不見了。prod 遇到的是 pnpm 的 `node_modules/.pnpm/node_modules/fsevents`（只在 macOS 安裝的套件，在 Linux
  上指向不存在的目錄）。資料一直在備份裡：還原失敗發生在標記 ready 之前，備份不會被覆寫。
- 同時關掉的：以 root 執行的 chown 跟著「最後一段就是連結」的路徑，把 workspace **外面**的檔案改成沙盒使用者所有。
  路徑**中間**的資料夾是連結時仍會被解析——那是寫入路徑本身的舊缺口，不在這次修正範圍。

**資料** — 沒有 `Schema` 升版，也沒有要跑的指令。已經打不開的 item，新版上線後重新開啟就會恢復。

**k8s · CI 側**

- **合併時 `sandbox-host/src/sandbox_host/isolated_process.py` 要一起進，`rollout 前`。**
  - 為什麼：prod 的 `kind: http` 由 sandbox-host 做還原後的 chown；API 這邊只改了 `kind: local` 用的那一份。
    `sandbox-host/` 是根目錄旁的獨立 uv 專案，fork 合併時最容易漏或解錯衝突。
  - 確認：`git diff <合併前> <合併後> -- sandbox-host/src/sandbox_host/isolated_process.py` 看得到
    `os.chown(path, uid, -1, follow_symlinks=False)`。
  - 漏做的症狀：有斷掉連結的 item 仍然打不開。
- 等不及上線的止血（可選，`rollout 前`，不做的話這些 item 一直打不開到新版上線）：在 sandbox-host pod 裡刪掉**所有 item**
  備份裡斷掉的連結，包含使用者自己建的。「斷掉」是從 sandbox-host pod 看備份路徑判定的，所以一個絕對路徑的連結
  在沙盒裡指得到、從備份位置指不到時也會被刪。先看清單再刪：
  ```bash
  find "$SANDBOX_HOST_NFS_ROOT" -xtype l -print          # 先看會刪哪些
  find "$SANDBOX_HOST_NFS_ROOT" -xtype l -print -delete  # 確認後再刪
  ```

**確認做完**

- 打開原本打不開的 item：檔案樹正常載入。
- 該時段的 **API pod** log 沒有 `sandbox-http: create refused for item <id> -> FileNotFoundError`
  （`kubectl logs <api-pod> --since=15m | grep "create refused"`）。sandbox-host 自己的 log 在修正前後都只有一行
  `POST /sandboxes` 的存取紀錄（修正前是 404），看它分不出有沒有修好。

> [#872](#pr-872) 上線之後再跑上面的止血：刪完連結要接著刪打包檔，否則被回收的 item 會從打包檔把刪掉的連結還原回來。命令在 #872。

---

### 2026-10-07 · bdb3f43a · #872 沙盒回收時多存一個打包檔：再開時讀一個檔，不再逐檔複製 {#pr-872}

**設定** — sandbox-host 新 env **`SANDBOX_HOST_ARCHIVE_PACK`，預設開**。只認 `1`/`0`、`true`/`false`、`yes`/`no`、
`on`/`off`；其他值 host **開不了機**（`ValueError` 會點名這個 key）。`0` = 不打包，也不讀已經存在的打包檔。
另一個新 env **`SANDBOX_HOST_PACK_DRAIN_S`，預設 `300`**：回收要打包時，等沙盒上已經在跑的請求結束的上限秒數（見下）；
host log 常出現 `no pack for … still running` 時再調大。兩個值都印在 host 開機那行 echo 裡。app 端沒有新 key。

行為改變（預設開）：

- app 判定一個 item **全域閒置**（8 小時，`create_app` 的預設，沒有設定 key）、要回收它的沙盒時，送給 host 的 `persist`
  多帶 `pack: true`。turn 結束、回合中的 checkpoint、關機、使用者關閉環境都**不**帶。
- host 收到之後：照舊把沙盒 rsync 回 `$SANDBOX_HOST_NFS_ROOT/<item>/`，並記下這個沙盒「砍的時候要打包」；
  app 緊接著送的 kill（`DELETE /sandboxes/{rid}`）在拆掉沙盒之前，在樹旁邊寫
  `<item>.pack.<gen>-<位元組數>.tar`（整個 workspace 的一個 tar）。下次開這個 item 時，host 解開這一個檔，
  不再逐個路徑從 NFS 複製——還原的成本從「路徑數 × 一次 NFS 往返」變成「一次讀一個大檔」。
  回報的那個 item 有 88,889 個路徑，逐路徑複製花了 58 秒，壓在 ingress 預設的 60 秒上。
- 每一次 `persist`（不論有沒有打包）**先**把 `$SANDBOX_HOST_NFS_ROOT/<item>.gen` 換成新的值，並刪掉這個 item
  舊的打包檔。打包檔名字裡的 `<gen>` 不等於現在的 `.gen`、或檔案大小不等於名字上的位元組數，就不會被用——
  所以打包檔只會在「回收之後、下次寫回之前」那段時間存在並被讀到。
- 要打包的那次 kill 期間這個沙盒**不接任何請求**：host 先把它關起來，之後進來的請求（任何 app pod 的 checkpoint、
  檔案寫入、exec）直接得到「沙盒不見了」——它本來就要不見了。關起來之前就在跑的請求（例如一個 checkpoint 的 rsync）
  會等它跑完，最多 `SANDBOX_HOST_PACK_DRAIN_S`（預設 300 秒）；等不到（例如一個還在跑的長 exec）就不打包，host log 會有 `no pack for … still running` 的 warning。
  不打包的 kill（開關關著、沒有 NFS、不是回收）和以前一樣，砍完之前照常回應。
  打包失敗只印 warning，沙盒照砍；下次開就照舊逐檔複製。這個 PR 自己的失敗都只會「慢」，不會「錯」：樹永遠是真相。
  會「錯」的只有下面兩條規則沒做到的情況。

**資料** — 沒有 `Schema` 升版，沒有要跑的 migrate。NFS 上多兩種檔，都在 item 目錄**旁邊**，不在裡面：
`<item>.gen`（幾十個位元組，每個寫過的 item 都有，開關關掉也會寫）與 `<item>.pack.*.tar`。

- **空間**：每個「已回收、還沒再開過」的 item 多一份大約等於它 workspace 大小的 tar（不壓縮）——最壞約 2×。
  再開之後的第一次寫回就會刪掉它；刪除 item 時也會一起刪掉它的 `.gen` 與打包檔。
  - 量現在用了多少：`du -ch "$SANDBOX_HOST_NFS_ROOT"/*.pack.*.tar | tail -1`
  - 不想要這份空間（任何時候，可選）：設 `SANDBOX_HOST_ARCHIVE_PACK=0` 滾一次，滾完再
    `find "$SANDBOX_HOST_NFS_ROOT" -maxdepth 1 -name '*.pack.*.tar' -delete`。順序反過來的話，還開著的 pod 會在你刪完之後再打新的包；
    不做只是多佔空間。
- **從今以後的規則：不經過 host、直接改 `$SANDBOX_HOST_NFS_ROOT/<item>/` 的任何操作，做完都要刪那個 item 的打包檔。**
  包括手動 rsync、[#867](#pr-867) 那條 `find -delete`、從備份還原 NFS 樹。
  ```bash
  rm -f "$SANDBOX_HOST_NFS_ROOT/<item>".pack.*.tar                                # 一個 item
  find "$SANDBOX_HOST_NFS_ROOT" -maxdepth 1 -name '*.pack.*.tar' -print -delete   # 全部
  ```
  - 為什麼：host 只看名字判斷打包檔還有沒有效，而名字只有經過 host 的寫入才會作廢。逐一比對打包檔和樹是否一致，
    本身就是逐路徑的 NFS 往返，等於沒做——所以這一條擋不了，只能靠規則。
  - 漏做的症狀：那個 item 下次打開時是**改之前**的內容，而且 turn 結束的寫回會把樹也對齊成改之前的樣子——你的修改被**無聲地撤銷**。
    刪打包檔永遠安全：最壞是下次開回到逐檔複製的速度。
- **沒有這個 PR 的 sandbox-host 也算「不經過 host」**：它寫樹不換 `.gen`、也不刪打包檔。所以新舊版本的 host 同時在跑的期間
  （rollout 途中、回滾之後），新版打的包可能被舊版的寫入繞過。處理方式在下面「k8s · CI 側」的第二項。

**k8s · CI 側**

- **sandbox-host 要重 build、重 deploy 才有效果**（`sandbox-host/` 是獨立的 uv 專案和 image）。
  - 什麼時候：照下一項的三步驟滾（**第一次滾上時開關要設 `0`**）；和 app 誰先上都可以：舊 host 不認得 `pack` 欄位、照舊 204；舊 app 從來不送。
  - 不需要新權限、新 volume、新 manifest：`tar` 是 base image（Debian bookworm）本來就有的 GNU tar 1.34，打包檔寫在既有的 NFS 掛載上。
  - 漏做的症狀：沒有壞處，只是還原照舊逐檔複製。
- **新舊版 sandbox-host 同時在跑的期間，打包必須是關的。** 每次從「沒有這個 PR 的版本」滾到「有的版本」（第一次上線、
  回滾之後再上線）分三步：
  1. **rollout 前**：在 sandbox-host 的 env 設 `SANDBOX_HOST_ARCHIVE_PACK=0`，用它滾上新 image。
  2. **rollout 完成**（`kubectl rollout status` 說所有 sandbox-host pod 都是新版）**後**：刪掉所有打包檔
     ```bash
     find "$SANDBOX_HOST_NFS_ROOT" -maxdepth 1 -name '*.pack.*.tar' -print -delete
     ```
  3. 把 `SANDBOX_HOST_ARCHIVE_PACK` 拿掉（或設 `1`），再滾一次。
  - 為什麼：舊版 host 寫樹不換 `.gen`。新舊並存時，新版 pod 回收某個 item 時打的包，可能接著被舊版 pod 重開、修改、
    寫回而**不作廢**；舊 pod 被輪替掉之後，新 pod 從那個過期的打包檔還原。這整串都可能發生在 rollout 途中，所以「事後刪」
    擋不住，只能讓新版在並存期間不打包、不讀打包檔（開關關著時仍然照樣換 `.gen`，所以第 3 步之後不會撿到舊的）。
    第 2 步清掉的是回滾前留下、gen 又沒被舊版換掉的打包檔；第一次上線時它什麼都不會刪。
  - 漏做的症狀：在新舊並存期間被回收又被重開的 item，下次打開時回到修改前的內容，修改被無聲地撤銷。
  - **回滾**（滾回沒有這個 PR 的版本）反過來：先設 `SANDBOX_HOST_ARCHIVE_PACK=0` 滾一次，再換回舊 image。
    舊版不讀打包檔，但回滾途中還在跑的新版 pod 會讀。漏做的症狀同上：回滾途中被回收又被重開的 item 回到修改前的內容。

**確認做完**

- host 開機那一行 echo 帶 `archive_pack=1`，**而且同一行的 `nfs_root=` 不是 `None`**（沒有 NFS 封存就什麼都不打包）：
  `kubectl logs <sandbox-host-pod> | grep archive_pack`。
- 一個 item 被回收（閒置 8 小時）之後：`ls -la "$SANDBOX_HOST_NFS_ROOT/<item>".pack.*.tar` 有一個檔。
- 再打開那個 item：等待時間比之前短；host log 裡**沒有** `did not extract`
  （`kubectl logs <sandbox-host-pod> --since=15m | grep "did not extract"`）。有的話 host 退回逐檔複製，訊息裡有 tar 的錯誤。
- 打開後跑一個 turn：那個打包檔不見了（寫回把它作廢並刪除）。

---

### 2026-10-07 · ef298bde · #869 看頁面的人用自己的登入：環境變數分 shared / private 兩層、每個變數一種政策、排程「用我的身分執行」 {#pr-869}

**設定** — 沒有新 key。**行為改變，沒有開關**（`docs/plan-wui-viewer-login.md`）：

- **`IRequestEnv.env_for` 回的值現在會存下來**，存在「那個人、那個 item」自己的一列（新 model `PrivateSeam`），
  每次變化就**整份取代**，不再只活一輪。為什麼：pod 死掉後被接手重跑的 turn、那個人自己的 goal 續跑、他按下起的
  run，都沒有 request 可問。別人的值不會用在另一個人的 turn。`env_without_request` 的值仍然不存。
  - ⚠️ **憑證因此落在資料庫裡**（明文，和 item 的 `env_vars` 一樣）。DB 的備份與能直接讀 DB 的人都拿得到；透過 API
    只有本人讀得到，superuser 也不行。每次寫入都是取代後刪掉舊 revision，**不留舊值的歷史**；刪除 item 會一併清掉所有人的列。
  - ⚠️ **沒有人在場的 turn，那個人存的值同名時蓋過 `env_without_request` 的服務帳號**（那條路是替他跑的）。
    已經靠 #809 服務帳號跑 goal / 重跑 / 手動 run 的部署：同一個人送過一次聊天之後，這些路徑改用他自己的值。
    - **要做的事（`rollout 前`）**：想維持服務帳號，就改你的 `IRequestEnv` impl，讓 `env_for` 與
      `env_without_request` **不要回同一個變數名**。
    - 為什麼：同名時個人值贏；這是把個人登入帶進背景 run 的設計本身。
    - 漏做的症狀：goal 續跑 / 重跑 / 手動 run 開始用某個人最後一次的 cookie 值打外部系統；那個 cookie 過期後
      這些路徑失敗（401），而不是像以前一樣用服務帳號成功。
  - **要做的事（`rollout 前`）**：檢查你的 impl 回的值——它們現在會**存進資料庫**（那個人自己的列）。
    - 為什麼：存下來才能在沒有人在場時用。
    - 漏做的症狀：impl 回了不該落地的東西（例如一次性的 session secret），它會出現在 DB 與 DB 備份裡。
  - ⚠️ **存下的值只在那個人於該 item 聊天送出或按頁面工具時更新**（只有這兩條路問 `env_for`）。他登出 SSO
    之後，到他下一次在那裡操作前，替他跑的 goal 續跑 / 重跑 / 他按的 run / 他綁定的排程用的仍是舊值。
    - 為什麼：沒有人在場的路徑沒有 request 可問，只能用最後一次存下的。
    - 你會看到的：這段期間外部系統收到已登出的 session；它若已失效就回 401，和這個 PR 之前用服務帳號時不同。
  - 部署**拿掉** `server.request_env` 之後，先前存下的 seam 值**不再被使用**（啟動時就不讀），要清掉可請使用者在
    Env 面板「只有我」按「清除我的值」，或刪除 item。
- **有人在場、沒設政策、沒有人自己存值的 item，行為不變**：預設 `shared_first` 就是舊的 `{**request_env, **item_env}`。
- **`IEnvProvider` 的兩條路由從 `write_meta` 改成 `read_meta`**：能打開 item 的人都能用登入鈕，換出的值進他自己的
  「只有我」。存成共用值仍然要 `write_meta`。
  - **要做的事（`rollout 前`）**：你的 provider impl 會被更多人呼叫——它自己的 rate limit / 鎖帳號規則照這個量檢查。
  - 漏做的症狀：參與者一起登入時觸發你那邊的鎖帳號或 429，登入框回「取得失敗」。
- 聊天的「環境變數」鈕現在**有 `converse` 的人也看得到**，而且**預設開在「只有我」分頁**；存共用值仍要 `write_meta`，
  其他人「所有參與者」分頁唯讀。原本的 tool 下拉選單換成依 tool 分段的清單；**沒宣告任何變數的 tool 不再列出**，#750 的「某工具沒有宣告它需要哪些變數」提示也拿掉了（畫面上把沒宣告當作不需要；核心仍分「沒宣告」與「不需要」）。
  缺值時鈕旁有琥珀色點、tooltip 寫出缺什麼。
- 頁面按鈕起的 `wui/run` 與 workflow 面板的 `POST …/run`：run 照舊記在原本的人名下（計費不變），但 tool 另外拿到
  **按的人**自己的值（新 model `RunIdentity`，沒有 API 路由可以改它；run 之後不再是他按下的那個——`workflow_id`
  被改後重新組、在別的 item / profile 上重新組、重新組出 run 時讀到的 workflow 檔和他同意的不同（開始、gate 決定、續跑、steer 都會重新組）、steer 被核准——就不再帶他的值）。頁面排程只有在有人按「用我的身分執行」後
  才帶那個人的值；那個人被移出 item、排程列或它的 workflow 檔被改（每次觸發前比對即時檔案）、排程檔被刪，
  綁定就取消並通知他。**只比對 `.workflows/<run>.json`**：workflow 呼叫的腳本或 agent 讀的其他檔案被改不會取消。
- **run 的 gate 決定、steer、steer 確認，只接受 run 所屬 item 的網址**：從別的 item 的網址送來回 404（以前會在
  網址那個 item 裡接著跑那個 run，只檢查網址 item 的權限）。同一類的另外三條——取消 run、讀 run、看 run 串流——
  **這個 PR 沒有改**，見 #870。
  - **要做的事（`rollout 前`）**：查你們有沒有腳本或 bot 用 `POST …/runs/{run_id}/decisions`、`…/steer`、
    `…/steer/confirm` 回應 gate；網址裡的 item 必須是 run 所屬的那個。
  - 為什麼：網址的 item 和 run 對不上時，run 會在錯的 item 裡接著跑；現在一律當作找不到。
  - 漏做的症狀：那些呼叫拿到 404，gate 一直停在等人決定。
- **「用我的身分執行」遇到 workflow 檔解析不了時回 422**（修好檔案再按）。
  - 你會看到的：排程面板那一列按下去出現「won't parse」的錯誤，那一列不會綁定。
- **workflow id 含 `/` 的不再當作工作區 workflow 讀取**（例如 `sub/x`、`../notes`），改找同名的 profile workflow——以前
  `../notes` 會拿資料夾外的 `/notes.json` 來跑。只認 `.workflows/` 底下平的 `<id>.json`；正常流程（存 workflow 時的
  id 一律 slugify）不會產生這種 id。
- WUI bridge 多一個動詞 `openLogin`（頁面請平台打開它自己的登入框）；`/w/` 頁面在需要時於 iframe **上方**多一條
  約 32px 的平台列。
- 成本（沒有要做的事）：每次聊天送出與頁面 `callTool` 多一次 private 讀取；有 seam 時再多一次 seam 列讀取，值變了
  再多一次取代與刪舊 revision。每個 goal 續跑 / 重跑 / 帶 `env_user` 的 run 的 agent turn 多一次存取確認
  （`user_may`：重讀 item 的存取資料與使用者群組，不快取）與 private 讀取（有 seam 時兩列）；帶 `env_user` 的 run
  若是有人按下的 run，開始時另外讀一次 workflow 檔（排程觸發的 run 用綁定記下的，不讀）；每次組出 run（開始、gate 決定、續跑、steer）與每個 agent 節點各多一次身分列讀取（沒有身分的 run 也是，
  查不到就結束；對不上時再多一次刪除）。
  seam 回的名字順序若每次不同（例如從 set 組出來），每次聊天送出與頁面 `callTool` 都會多一次寫入——順序本身
  就是 tool 看到的值，所以算變化。排程 sweep 每個排程檔多一次綁定查詢；要觸發的每一列
  多一次綁定讀取，有綁定時再多一次存取確認與一次（即時）workflow 檔讀取。前端：聊天標頭顯示「環境變數」鈕時，
  打開 item 就發 3 個 GET（tool 清單、登入方法、自己的值；以前要打開面板才發）；`/w/` 頁面與 WUI 分頁的工具列
  打開時各發 5 個 GET（再加 `env/layers` 與排程綁定），同一個 item 共用快取。

**資料** — 沒有 `Schema` 升版、沒有要跑的指令。新 model `PrivateEnv`、`PrivateSeam`、`ScheduleBinding`、`RunIdentity`
在啟動時註冊（沒有 auto-CRUD 路由）；item 多一個欄位 `env_policy`，預設 `{}`，舊資料讀出來就是空的。

**k8s · CI 側** — 沒有新 manifest、env、probe 或 JobType。image 照常重 build 即可。

**確認做完**

- 在一個 item 的「環境變數」→「所有參與者」把某個變數設成「各人自己填」並儲存；換一個有 `converse` 的參與者打開，
  「只有我」分頁看得到那一列、能填、存完再打開值還在（遮罩，按「顯示」看得到）。
- 部署有接 `server.request_env` 的話：那個人送一則聊天後，`GET /api/a/{slug}/items/{id}/env/private`（以他的身分）
  的 `auto` 回得到 `env_for` 給的值；以**別人**的身分打同一個網址，回的是別人自己的（通常是空的）。
- 有 `IEnvProvider` 的部署：以只有 `read_meta` 的參與者身分打開 Env 面板，「只有我」分頁看得到登入鈕，登入後值出現在
  他自己的欄位。
- 對一個停在 gate 的 run，用**另一個 item** 的網址打 `POST /api/a/{slug}/items/{另一個 item}/runs/{run_id}/decisions`
  回 `404`，run 仍停在原本的 gate。
- 一個有 `schedules.json` 的 WUI 頁面用 `/w/...` 打開：上方有平台列，「這一頁的排程」列得出每一列、按「用我的身分
  執行」後那一列顯示用你的身分。

---

### 2026-10-07 · 469c36de · #876 第三方工具：AI 與工具選單說的是沙盒裡實際在跑的版本 {#pr-876}

**設定** — 沒有新 key。**行為改變，沒有開關**（`docs/plan-tool-running-version.md`）：

- 沙盒建立時掛上的第三方工具 bundle 會一直用到沙盒關閉，但以前 AI 的工具說明和工具選單顯示的都是 manifest 上
  的**最新版**。所以作者發版後、舊沙盒還在時，畫面說新版、實際跑舊版，而且沒有任何地方說出來。
- 現在沙盒在建立那一刻，會把每個第三方工具的 `{sha, 版本}` 跟沙盒位址寫在同一列（`_SandboxAddress.tools`）。
  每一輪對話與每次開工具選單都拿它和最新版比 sha：
  - **不同**（比 sha，只知道不一樣，不說哪邊新）：AI 的工具說明寫沙盒實際的版本，多一句「沙盒跑的是 v1，不是
    最新版（v2）；關閉沙盒後下一輪就會用最新版」；工具選單該列多一行「執行中 v1 · 最新 v2」，清單上方一行說明；
    有權關閉沙盒的人（與「我的資源」頁的關閉同一道權限：擁有者、superuser、有 `change_permission` 的人）多一顆
    「關閉沙盒以更新」。
  - **沙盒裡根本沒有某個工具**（沙盒建好之後才加進 app）：該列寫「目前的沙盒裡沒有這個工具」，同一顆按鈕。
  - **相同、沒有活著的沙盒、或查不到**：畫面與 AI 的文字與以前一字不差。
- 多一點呼叫（只在 `sandbox.kind: http`、而且 app 有宣告第三方工具時）：每一輪對話與每次開工具選單最多多讀一次
  共用的那一列、探一到兩次沙盒是否還活著——這個 pod 自己有帶著紀錄的 session 時先探它（0 次讀取），它已不在才讀那一列再探
  一次；沒有這樣的 session 時讀一次、有紀錄才探一次。工具選單的資料也被 WUI 頁首與 Env 面板共用，所以開這些
  畫面時同樣算一次。整段限時 3 秒；主機出錯或逾時時，這個 pod 自己建的紀錄照用，
  只能從共用那一列得知的當「查不到」（照最新版顯示），不會讓選單或對話失敗。沒有宣告第三方工具的 app、以及
  `kind: local`，不多任何一次呼叫。
- 不會自動回收沙盒，也不會拒絕執行舊版：只告知，關不關由人決定。
- 多 pod 的部署多一個變化：別的 pod 建的沙盒，以前這個 pod 不知道它掛了什麼；現在從共用的那一列讀得到。所以一個
  在沙盒建好**之後**才加進 app 的第三方工具，在任何 pod 上（`sandbox.kind: http`）都會被拒絕並附上理由（目前的
  沙盒裡沒有它；關閉沙盒或閒置回收後，新的沙盒會照最新設定建立），不再交給模型一個不存在的 launcher。

**資料** — 沒有 `Schema` 升版，沒有回填，沒有要跑的指令。

- `_SandboxAddress` 多一個有預設值的欄位，舊列照常讀，視為「查不到」——照最新版顯示，與以前相同。
- 這種狀態只出現在這一版上線前建的沙盒，以及 rollout 期間由舊 pod 建的沙盒；它們被回收（idle 或手動關閉）後，
  下一次建立就會寫進紀錄。
- sandbox-host 不用改。

**k8s · CI 側** — 沒有新的 manifest、env、probe 或 JobType；image 照常重 build。sandbox-host 這次沒有改動，
不需要為它另外部署（照常一起部署也無妨）。

**確認做完**（`rollout 後`）

- 找一個 app 有宣告第三方工具、而且沙盒還開著的 item，讓作者發一版（或等下一次發版），**不要**關沙盒：
  - 工具選單那一列出現「執行中 舊 · 最新 新」，上方有說明；用擁有者身分看時有「關閉沙盒以更新」。
  - API 直接看：`curl -s <api>/api/a/<slug>/items/<item>/tools` 的 `update_needs_close` 是 `true`，那一列的
    `running_version` 是舊版號。
  - 問 AI 這個工具是哪一版，它答沙盒裡實際的版本，並提到關閉沙盒。
- 按「關閉沙盒以更新」後重新打開選單：那一行與按鈕消失，版本是新版。
- 沒部署到這一版的症狀就是以前的樣子：選單永遠沒有「執行中」那一行，AI 說的永遠是最新版。

### 2026-10-07 · 02f9a1fc · #879 排程總表：上次／下次、改時間、現在執行；新排程從下一個時間點開始 {#pr-879}

**設定** — 沒有新 key。**行為改變，沒有開關**（`docs/plan-schedule-overview.md`）：

- **新增或改了時間的排程，從下一個時間點才開始跑。** 14:00 存一條「每天 09:00」→ 明天 09:00 第一次跑；
  以前是一分鐘內就跑（被當成漏掉的時間窗補跑）。為什麼：改時間等於換一個排程身分，舊規則會讓「把 09:00 改成
  10:00」在下午立刻多跑一次，寄出一份沒人要的報表。排程**存在時**錯過的時間窗（例如 sweep 在 09:00 停機、10:00
  才起來）照舊補跑。AI 的回覆與 `author-workflow` skill 也改成這樣說。
  **例外**：host-managed 部署上由 `exec`（或 workflow 的 sandbox 步驟）寫的排程檔，是在那一輪對話結束時才登記，
  而且**不記寫入時間**——這種檔照舊補跑（已經有時間的檔則沿用之前一次 façade 寫入的時間）。workflow 的 sandbox
  步驟寫的檔，要等那個 item 下一輪聊天結束才登記。AI 用 `save_schedules`、頁面存檔、面板改時間都有記，規則都適用。
- **全域導覽多一個「排程」**（`/schedules`），所有人都看得到：列出你讀得到（`read_meta`）的每個 item 的排程——
  item 自己的 `.workflows/schedules.json` 與每個頁面資料夾的 `schedules.json`——每列有下一次、上一次（狀態與時間，
  點進去是那條排程自己的對話）。有權限的人看得到「現在執行」（`execute`：跑進排程自己的對話、記在按的人名下、
  不改排好的時間——但它還沒跑完時到點的那一次會被當成重疊而**跳過**，同一條排程一次只跑一個）、「改時間」與
  「移除」（`edit_content`）。只有 `read_meta`、沒有 `read_content` 的人看得到排程，但看不到每列帶給 workflow 的
  `with` 內容。改時間與移除會記一筆 `file_written` 活動，並通知正開著那個檔的人重新讀取（跟檔案 PUT 一樣）。
- **Workflows 面板的排程區**多了「現在執行」「改時間」，「移除」改走伺服器路由（以前是瀏覽器整份重寫檔案）；
  沒有權限的人不再看到這些按鈕。
- 多一點讀取：只有在**有人打開排程頁**時。每個列出的排程檔：讀檔、列 `.workflows/`、讀它用到的每個 workflow 檔
  （http 部署：這個 pod 沒有該 item 的 session 時，每一次都多一次位址讀取——不論有沒有發布位址——有位址或 session 的再多一次存活探測；kind: local：每個 item 每一次都多一次本機存活探測；live 讀不到時再讀一次 durable）、每列一次帳本讀取，以及每列兩次點讀查上一次 run；每個 item 另有
  四次權限判斷（read_meta、edit_content、execute、read_content）與標題／擁有者／profile 查詢；整頁一次排程索引的全表讀取與一次已 Deploy 頁面的列表。**不會叫醒或重建任何沙盒**：沒有開著
  沙盒的 item（包括閒置被回收的）讀 durable 那一份。sweep 本身不多讀：只有「到點了、而且帳本上從沒跑過」的那一列
  多讀一次索引。

**資料** — 沒有 `Schema` 升版，沒有回填，沒有要跑的指令。

- `_ScheduleIndex` 多一個有預設值的欄位 `landed`（每個排程檔最後一次寫入的時間）。舊列照常讀，視為「不知道」——
  沿用舊的補跑規則，直到那個檔下一次被存（存的那一刻就記下時間）。rollout 期間舊 pod 存檔不會記時間：存一個
  已登記的檔，它保留之前的時間；替同一個 item 登記一個**新**的排程檔，會把那個 item 其他檔的時間一起清掉（它們回到
  「不知道」＝舊的補跑），下一次存檔時再記上；舊 pod 的 sweep 把已刪除的排程檔移出索引、或對話結束時登記新
  路徑，也一樣。只在 rollout 那段時間，影響是退回舊行為。
- `wui` skill 的 `reference.md` 改了一句（「改了一列今天可能再跑一次」→「改了的列從下一個時間點開始」）。這個
  skill 帶附屬檔，**已經在某個 item 用過 `wui` skill 的，那個 item 有自己的副本，不會自動跟上**——想讓它拿到新版，
  在那個 item 的 Skills 面板按「更新為出貨版本」（`rollout 後`，不必一次做完）。漏做的症狀：那個 item 的 AI 跟作者
  說「改時間今天可能會再跑一次」，實際上不會。`author-workflow` 只有 `SKILL.md`，一直讀出貨版，不用動。

**k8s · CI 側** — 沒有新的 manifest、env、probe 或 JobType；照常重 build、照常部署。

**確認做完**（`rollout 後`）

- 打開導覽的「排程」：你讀得到、而且有排程的 item 都列在上面；讀不到的 item 不出現。API 直接看：
  `curl -s <api>/api/schedules | jq '.rows | length'`。
- 在某個 item 請 AI 把一個 workflow 排成「每天」、時間選**今天已經過了**的：回覆與排程頁都說**明天**那個時間，
  item 裡沒有立刻多出一個 run。
- 在那一列按「現在執行」：排程自己的對話裡開始一個 run，「上一次」顯示它，「下一次」不變；跑完前再按一次，
  那一列的動作按鈕下方出現伺服器的說明 "This schedule's previous run is still going (or waiting for a review) — it can run
  again once that one finishes."（英文原句）。
- 「改時間」改成今天稍晚的時間：這一列顯示新時間、不會當場跑，到點才跑。
- 沒部署到這一版的症狀：導覽沒有「排程」；14:00 存一條 09:00 的排程一分鐘內就跑。

---

### 2026-10-07 · e1e1a0f9 · #875 skill hub 有版本歷史：每個條目一個 git repo，可回到舊版、看差異 {#pr-875}

**設定** — 新 key **`skill_hub.git_root`**：skill hub 版本歷史放的目錄（每個條目一個 bare git repo，
`<git_root>/<條目 id>.git`）。

- **要做的事（`rollout 前`）**：設成一個**所有 API pod 都掛得到的持久目錄**，並納入備份。`kubernetes/base/configmap.yaml`
  的範例是 `SKILL_HUB_GIT_ROOT: "/data/skill-hub-git"`（`rca-data`，RWX），在 config.yaml 對應成
  `skill_hub: { git_root: ${SKILL_HUB_GIT_ROOT} }`。`blob-gc` 與 `chat-video` worker 用的是 API 的同一份組裝，
  也要讀得到這個設定（同一份 config.yaml / configmap）。
  - 為什麼：每個條目的列只記一個 commit，檔案在 repo 裡；目錄不在了，列就指向不存在的版本。
  - 漏做的症狀：`filestore.kind` 不是 `memory` 時**開不了機**，`ValueError` 點名 `skill_hub.git_root`。設了但不是
    共用目錄：在 A pod 發布的版本，B pod 讀不到（安裝、詳情頁出錯）。沒備份：還原 DB 後條目指向不存在的 commit。
- `filestore.kind: memory` 且沒設時用一個暫存目錄（重開就沒了，和其他資料一樣）。

**資料** — 沒有 `Schema` 升版。`SkillHubEntry` 多了 `commit`、`pending` 兩個欄位（有預設值，舊列照讀）。
新 model `SkillHubUsage`（安裝 / 使用次數，每個條目每天每個 pod 一列，沒有 CRUD 路由），從零開始，不補算。

- **要做的事（`rollout 後`）**：用 superuser 帳號打一次 `POST /api/admin/skill-hub/migrate`。
  - 做什麼：把這個 PR 之前發布的條目搬進 git——每個條目建 repo，第一個 commit 是它現在的檔案，列寫上 `commit`。
    回傳 `{"migrated": [...], "duplicates": [[...], ...], "gitattributes_dropped": [...]}`。可重跑，已搬過的跳過；
    多個 pod 同時打也只會有一個第一版。
  - 為什麼：沒搬的條目照舊能看、能裝（從舊的檔案位置讀），但沒有版本紀錄可看、可回復。沒搬就重新發布的條目，
    發布時會先把舊版搬進去當第一版，不會遺失。
  - 漏做的症狀：舊條目的版本紀錄是空的、不能回復。
  - 也修得好 rollout 期間舊 pod 寫壞的列（見下面「rollout 期間」）：跑完之後那些條目指回 repo 裡的版本。
  - `duplicates` 不是空的：同一個人有兩個同名條目（以前的競態留下的）。這個指令**不合併**，兩個都搬；請那位擁有者決定留哪一個，
    在 skill hub 頁面刪掉另一個（刪除只有擁有者能按）。
  - `gitattributes_dropped` 不是空的：那些舊條目最上層有自己的 `.gitattributes`，搬進 git 時拿掉了（rollout 後才第一次重新發布、順帶搬進去的條目不在回報裡，只在 API pod 的 warning log：`moved into git without its own top-level .gitattributes`）（那個位置是
    skill hub 的 LFS 規則）。舊檔案位置裡的原件還在；需要的話請擁有者把它移到子資料夾後重新發布。
  - 舊的檔案位置（FileStore 裡 `skill-hub:<id>:…` 的 namespace）**不再刪除**：搬完、重新發布、刪除條目都不刪
    （以前重新發布與刪除會釋放舊版的檔案）。新 pod 寫的新版本都進 git，所以佔的空間在 rollout 結束後就不再增加（rollout 期間舊 pod 重新發布仍會寫進新的舊位置）。
- **rollout 期間（新舊 pod 同時在跑）**：
  - 舊 pod 讀不到新 pod **首次發布**的條目（詳情頁 500、安裝出一個只有 `.origin` 的資料夾）；搬過的條目，舊 pod 讀到的是
    搬移前的版本（舊檔案位置還在）。
  - 舊 pod 改權限 / 轉移 / 下架時會把列寫回沒有 `commit` 的樣子：首次發布在 git 的條目之後新 pod 也 500；搬過的條目
    新 pod 讀到的是搬移前的版本。
  - 舊 pod **重新發布**一個已在 git 的條目：它把檔案寫到舊的檔案位置、列上沒有 `commit`；之後的 migrate 會把列指回
    repo 的 master——**那次發布的內容不會進 git**（列上的說明與審查意見是那次的，檔案是之前的版本）。只能請擁有者再發布一次。
  - 也看得到：聊天裡的 skill hub 卡片若是新版前端配上舊 pod 的回應，已安裝的 skill 會顯示「已有同名 skill」而不是「已安裝」。
  - **要做的事（`rollout 前`）**：請大家在 rollout 期間別在 skill hub 發布或管理條目；或用一次換完的 rollout。
  - 漏做的症狀：上面那些 500 與錯的版本；**rollout 後**跑一次上面的 migrate，沒有 `commit` 的列都會指回 repo 的
    master（500 與搬移前的版本就修回來了；舊 pod 重新發布的內容除外，見上）。
  - 降版（回到這個 PR 之前的 image）：首次發布在 git 的條目讀不到（500）；搬過的條目讀得到，但是是搬移前的版本——之後在
    git 裡發布的版本都看不到。
- 不是 superuser 打這條路由回 404。

**k8s · CI 側** — API image 多裝 `git`（`docker/Dockerfile`）；不需要 `git-lfs`（大檔由平台自己寫成 LFS 格式）。
沒有新 JobType、probe 或 manifest；configmap 多一個 `SKILL_HUB_GIT_ROOT`。

行為改變，沒有開關：

- 一個 skill 最多 **1000 個檔案**，超過就發布不了（原本的大小上限不變）。最上層放了自己的 `.gitattributes` 的 skill
  也發布不了（那個位置是 skill hub 自己用的；放在子資料夾裡可以）。
- 比對兩版時，任一邊超過 256 KiB 的文字檔只比對是否相同，不顯示逐行差異。逐行差異由 git 算：每個有變的文字檔
  一個 `git diff` 子行程，每次比對同時最多 8 個（兩個人同時比對就是 16 個）。檔案結尾沒有換行時，差異裡多一行
  `\ No newline at end of file`（以前兩行會黏在一起）；git 對齊 hunk 的方式和以前不完全一樣，差異內容一樣正確。
- skill hub 詳情頁多「版本紀錄」：看得到這個 skill 的人能看任一版、和另一版比對、〔從這一版 fork〕到自己的 item；
  owner 能〔回復到這一版〕（不重新 AI 審查）。改可見範圍的紀錄只有 owner 看得到。
- 列表與詳情頁顯示「安裝 N 次 · 使用 M 次」與「自 <第一次寫出那天> 起」，列表多「最常使用」排序。安裝 = Skills 面板或
  `install_skill` 裝進 item；使用 = `read_skill` 讀到 skill hub 副本。owner 編輯時補回資料夾、從舊版 fork 都不算。
- `rca` / `pm` / `playground` / `topic-hub` 的 agent 多一個 tool **`show_skill_hub_entry`**（聊天裡一張可以按安裝的卡片），
  `search_skill_hub` 每筆多回次數、這個 item 是否已裝、最後更新日、審查意見。
  - 成本（沒有要做的事）：這四個 App 每個 turn 的 tool 清單多一個 tool 的說明，系統提示的 `## Available views` 多一段
    （沒有裝 view plugin 時是整個段落）；每次 `search_skill_hub` 多一次次數查詢、讀一次這個 item 的 `.skill/` 索引與
    `.origin`，每筆 hit 多一次 `git show`（同時跑）。
  - 「最後更新」是目前版本的 commit 時間：搬移進來的條目，在下一次發布前顯示的是搬移那天。
- Skills 面板裡 skill hub 副本的「有新版」改成「skill 已變更」，更新鈕叫〔同步〕。
- 刪除條目後 repo **保留**（只有列被 soft delete）；同名再發布是新條目、新 repo。
- 已安裝副本的 `.origin` 改成記來源的 commit（`files` 留空），不再記每個檔案的雜湊。舊副本照舊能比對「有沒有更新」，
  條目搬進 git 之後同步一次就換成新格式。
- 成本（沒有要做的事，在 API pod 上量的 git 子行程數）：首次發布 6 個、重新發布 7 個、改權限 / 轉移 / 下架 1 個、
  詳情頁 3 個（skill 裡有圖片 / PDF / 壓縮檔等 LFS 路徑上的檔案時 5 個：多讀那些小檔來辨認指標）、版本紀錄 1 個加上每個
  revision 一次資料庫讀取。
  `read_skill` 讀 `SKILL.md` 時同一批多讀那個資料夾的 `.origin`。每個 API pod 每 2 小時、以及關機時（算在關機預算內），
  對有累積次數的條目各寫一列（讀一次條目確認它還在、讀一次計數列、寫一次、刪舊 revision；第一次是建立，不用刪）。查看大小與整理見 [deployment.md](deployment.md) §16。

**確認做完**

- `POST /api/admin/skill-hub/migrate` 回 200，`migrated` 列出舊條目；再打一次 `migrated` 是 `[]`。
- skill hub 上每個條目在 `<git_root>` 都有 `<條目 id>.git`（反過來不成立：刪掉的條目、發布失敗留下的 repo 也在）。
- 在一個 pod 發布新版，從另一個 pod（或重開後）打開詳情頁，看得到新版的檔案。

---

### 2026-10-08 · 62b2fe85 · #882 排程總表整修：時間用看的人的時區、名稱用標題、手動執行有標記 {#pr-882}

**設定** — 沒有新 key。**行為改變，沒有開關**（`docs/plan-schedule-overview-polish.md`）：

- **排程頁與 Workflows 面板的時間都換成看的人瀏覽器的時區，不再標時區。** 「下一次」「上一次」寫成「15 分鐘後」
  「今天 23:34」「10/12（週一）08:30」，滑過去看完整日期；「週期」也換算過去（UTC 的每天 09:00 在台北顯示
  「每天 17:00」；每週的跨到別天會換成別的星期）。換算後規則會變的照原設定顯示，後面加一般人看得懂的時區名稱
  （例如「台北標準時間」），不顯示 `Asia/Taipei` 這種代號：每月某日的、換算後落到別天的；每小時／每 N 分鐘的、
  在差半小時或一刻鐘的時區（例如印度）裡會在別的分鐘跑的。沒寫 `tz` 的排程照 sweep 的規則當 UTC。**排程實際
  幾點跑沒有變**——變的只是怎麼寫給人看。
- **「改時間」存檔時，排程會改寫成表單上灰字寫的那個時區**：換算得乾淨的列是存檔那個人瀏覽器的時區；上面那種
  照原設定顯示的列，是它原本的時區。時區不能選。例：原本 `09:00` UTC，台北的人打開改成 18:00 存檔，檔案裡變成
  `"at": "18:00", "tz": "Asia/Taipei"`。為什麼：表單用他的時鐘顯示與輸入，存回原時區就得替他換算回去，他看到的
  和存進去的會不一樣。沒改任何東西不會存檔。
- 「工作流程」欄顯示 workflow 的標題、頁面的排程顯示頁面標題；「上一次」由「現在執行」啟動的會標「手動」；
  「現在執行」之後的提示可點進那條排程的對話；從「上一次」點進對話時，對話上方有「這是排程「…」的執行紀錄」與
  「回到排程」，進度自動展開。
- **多一點讀取（沒有要做的事）**：排程頁開著時，每 60 秒自動重抓一次；頁上有 run 正在跑（準備中／執行中）時
  改成每 5 秒，跑完就回到 60 秒。每一次重抓的成本跟打開排程頁一樣（見 [#879](#pr-879)）。另外排程頁與 Workflows 面板每列出一個
  排程檔，多讀一次 App 套件裡那個 profile 的 `_profile.json`（本機檔案，不經沙盒或資料庫），拿 profile workflow
  的標題；item 自己的 workflow 檔原本就讀一次，標題從同一次讀取來，不多讀。

**資料** — 沒有 `Schema` 升版，沒有回填，沒有要跑的指令。

- `WorkflowRun` 多一個有預設值的欄位 `by_hand`（是不是「現在執行」啟動的）。舊的 run 讀成 `false`，也就是
  這一版之前按「現在執行」跑的 run，不會補上「手動」標記。rollout 期間舊 pod 處理的「現在執行」也不會標記。

**k8s · CI 側** — 沒有新的 manifest、env、probe 或 JobType；照常重 build、照常部署。

**確認做完**（`rollout 後`）

- 打開「排程」：表格裡沒有 `UTC`、`Asia/Taipei` 這類字；「下一次」是相對於現在的說法。API 直接看：
  `curl -s <api>/api/schedules | jq '.rows[0] | {run_title, page_title, last_run}'`，`last_run` 有 `by_hand`。
- 在一列按「現在執行」：幾秒內「上一次」變成「執行中 手動」，跑完自己變「完成」，不用重新整理。
- 「改時間」：時、分是兩個 24 小時制下拉，下面灰字「時區：…（你的時區）」，沒有時區選單。
- 沒部署到這一版的症狀：表格裡出現 `UTC` / `Asia/Taipei`，「上一次」沒有「手動」。

---

### 2026-10-08 · 5cdc4889 · #884 cron 排程：一列寫完原本要拆成好幾列的排程 {#pr-884}

**設定** — 沒有新 key。**行為改變，沒有開關**（`docs/plan-schedule-cron.md`）：

- `schedules.json` 的一列可以寫 `{"cron": "0 9 * * 1-5", "tz": "Asia/Taipei", "run": "..."}`（標準 5 欄）。原本的
  `every` 五種週期、欄位、身分（`trigger_id`）都不變——既有排程照舊跑，帳本與「用我的身分執行」都還在。
- **AI 會開始寫 cron 列**：一列 `every` 說不出來的（「平日 9 點」「每 2 小時」）寫成一列 cron，不再拆成好幾列。
- 排程總表與 Workflows 面板用 `cronstrue` 的中文描述 cron 列；「改時間」多了「簡單／cron」兩種模式。

**資料** — 沒有 `Schema` 升版，沒有回填，沒有要跑的指令。

- **`rollout 前` 決定：這一版要一次換完，不要讓新舊 pod 並存跑很久。** 為什麼：舊 pod 不認得 `cron`——舊的檢查
  不看不認得的欄位，照樣放行；舊的讀法把 `every` 沒寫讀成 daily、`at` 沒寫讀成 00:00（`tz` 沒寫就是 UTC）——所以
  舊 pod 的 sweep 把 cron 列當成「每天 00:00、列的時區」來跑。新 pod 上的 AI 一寫出 cron 列，還在跑的舊 pod 就可能
  在那個時區的午夜多跑一次。同理，**有了 cron 列之後不要回滾**到
  這一版之前——回滾後所有 cron 列都會變成每天在列的時區 00:00 跑一次。漏看的症狀：cron 排程在午夜多出一次執行
  （`tz` 沒寫的是 UTC 午夜，台灣早上 8 點）。
- `wui` skill 的 `reference.md` 改了（schedules 表格多一列 `cron`、範例多一列 cron、拿掉「平日要寫五列」）。
  **已經在某個 item 用過 `wui` skill 的，那個 item 有自己的副本，不會自動跟上**——在那個 item 的 Skills 面板按
  「更新為出貨版本」（`rollout 後`，不必一次做完）。漏做的症狀：那個 item 的 AI 在頁面裡還是把「平日」拆成五列。
  `author-workflow` 只有 `SKILL.md`，一直讀出貨版，不用動。

**k8s · CI 側** — 沒有新的 manifest、env、probe 或 JobType。後端多一個依賴 `croniter`、前端多一個 `cronstrue`，
都在 lockfile 裡，照常重 build image 就會裝。

**確認做完**（`rollout 後`）

- 在某個 item 請 AI「平日早上 9 點跑 <workflow>」：`.workflows/schedules.json` 只有一列 `{"cron": "0 9 * * 1-5", ...}`，
  回覆說下一次的時間。
- 打開「排程」：那一列的週期是「在 09:00, 星期一 到 星期五」，下一次是下一個平日 09:00；「改時間」開在 cron 模式。
- 沒部署到這一版的症狀：AI 還是寫五列；手寫的 cron 列在總表上顯示成「每天 00:00」那種每天的排程（舊版當成每天
  00:00、列的時區）。

---

### 2026-10-08 · 6e1666c6 · #888 兩支第三方工具有同名 command 也都能用：模型看到 `<本地名>__<command>` {#pr-888}

**設定** — 沒有新 key，`app.json` 不用改。**行為改變，沒有開關**（`docs/plan-third-party-tool-names.md`）：

- **第三方工具的 command 在模型與頁面面前改名為 `<本地名>__<command>`**（本地名是 `agent.external_tools`
  的 key），例如 `mes__lot-status`。第一方工具（vendor 進 repo 的）名字不變。為什麼：兩支第三方工具都有
  `list-files` 時，整個 turn 的 tool 清單組不起來，那個 App 的聊天每一句都失敗。
- **舊名照舊能叫**：模型、skill 內文或已部署的 WUI（`tools:` / `callTool`）用 `list-files` 或 `mes:list-files`，
  只要這個 App 授權的工具裡只有一支有它，就照常轉過去。兩支都有時，**那一次呼叫**失敗，訊息是
  `` cross-package tool name collision: command 'list-files' appears in packages ['a', 'b'] — call `a__list-files` or `b__list-files` instead ``
  （頁面拿到 409，同一句）；turn 不失敗。第三方工具的卡片照舊是「使用工具」加上呼叫時的名字：新 turn 顯示 `a__list-files`，舊 turn 顯示當時的 `list-files`。
- **名字不合規的 command 不會給模型**：`<本地名>__<command>` 必須只用英數、`_`、`-`，最多 64 字，且本地名不能含
  `__`。以前模型只看到 command 名，本地名裡有 `.`、空白或中文也能用；現在那支工具的 command 會被略過——模型拿不到，
  頁面的 `callTool` 也回 403——第一次有 turn 或頁面用到這個 App 的工具時，log 有一行
  `registry: <本地名>:<command> is not offered to the model — …`。不檢查的症狀：模型說它沒有那個工具。

**資料** — 沒有 `Schema` 升版，沒有回填。聊天紀錄存的 `tool_name` 不改寫：舊 turn 是舊名，新 turn 是新名。

**k8s · CI 側** — 沒有新的 manifest、env、probe 或 JobType；照常重 build、照常部署。

**確認做完**

- `rollout 前`：檢查每個 App 的本地名都合規（沒有輸出就是都合規；App 不在 repo 裡的部署，把路徑換成你的 `app.json`）：
  `jq -r '.agent.external_tools // {} | keys[] | select((test("^[A-Za-z0-9_-]+$") | not) or contains("__"))' src/workspace_app/apps/*/app.json`。
  `<本地名>__<command>` 整串超過 64 字的，這個指令看不出來：rollout 後在那個 App 開一次對話，再看 log 有沒有那行。
  有輸出的話，改名要連 `agent.tools` 裡同一個名字一起改，並重發那支工具的憑證（憑證綁的是本地名）。
- `rollout 後`：在有第三方工具的 App 問 AI「你有哪些工具」，清單裡第三方的是 `<本地名>__<command>`；兩支工具有同名
  command 的 App，聊天不再整句失敗。
- 沒部署到這一版的症狀：兩支第三方工具同名時，那個 App 每一句都回 `cross-package tool name collision`。

---

### 2026-10-08 · d70dc49e · #883 skill hub 版面重做：緊湊列表、skill 頁分頁＋側欄、從 skill 頁安裝 {#pr-883}

**設定** — 沒有。

**資料** — 沒有 `Schema` 升版。`SkillHubEntry` 多一個有預設值的欄位 `content_at`（內容最後一次改變的時間，
發布與回復時寫入），**不回填**。

- **要做的事**：沒有。
  - 為什麼不回填：舊條目只是沒有日期——列表不顯示它的更新時間、「最近更新」排序排在最後；下一次發布或回復就有了。
  - **rollout 期間**：舊 pod 寫回同一個條目的任何動作（發布、回復、改權限、轉移、下架）都會把整列寫回沒有
    `content_at` 的樣子（舊程式不認得這個欄位，讀進來再寫回去就沒了）。症狀：那個條目的更新時間不見、排到最後；下一次發布或回復就回來。

**k8s · CI 側** — 沒有新 JobType、probe、manifest、env。

**rollout 期間（新前端配舊 API pod）**——不用做事，知道就好：

- 列表一次全部列出、不分頁；原作那列不顯示 fork 數；一個 fork 和它的原作都符合搜尋時，fork 不顯示
  （舊 pod 把它巢狀放在原作底下，新頁面不畫巢狀）。排序選「最近更新」時列表出錯（舊 pod 回 422）；owner 篩選沒有作用
  （列出所有人的）；workspace 的「從 skill hub 裝」看不到 fork。skill 頁的檔案分頁只列檔名、不列大小、點了打不開；側欄沒有更新時間；
  版本紀錄沒有 v 編號，只有時間。
- skill 頁側欄「你裝在這些 workspace」是空的，「安裝到 workspace…」對話框讀不到 workspace 清單（舊 pod 沒有這兩條路由，
  回 404）。rollout 完就好。

行為改變，沒有開關：

- **skill hub 列表** `GET /api/skill-hub/entries`：一次回 50 筆（`offset` / `limit`，上限 200），多回 `total`；
  只瀏覽（沒有 `q`、`mine`、`owner`）時**只列原作**，每列帶 `fork_count`；有任一篩選時 fork 與原作平列、帶
  `forked_from` 與 `origin`。**不再巢狀回 `forks`**。新參數 `owner`、`sort=updated`。
  `forks=true` 不篩選也把 fork 平列（workspace 的「從 skill hub 裝」用）。
  有程式（腳本、外部整合）直接讀這條路由的，要改讀新形狀；agent 的 `search_skill_hub` 不受影響。
- **skill 頁**：說明／檔案／版本紀錄／fork 四個分頁（`?tab=`）＋右側欄；owner 的動作收進「管理 ▾」；
  「可見範圍」改名「權限設定」；下架前會先確認。詳情多回 `updated_at`、`revision`、`scripts`，`files` 從
  檔名清單改成 `[{path, size}]`（版本 `versions/{rev}` 同）。版本紀錄每筆發布 / 回復多回 `version`（v1、v2…）。
- **從 skill 頁直接安裝**：新路由 `GET …/entries/{id}/installs`、`GET …/entries/{id}/targets?app=`。
  - 成本（沒有要做的事）：`/installs` 在每次打開 skill 頁時，讀每個已註冊 App 的整張 workspace 表（每個 App 一次
    查詢），對這個人能編輯的每個 workspace 讀一次 `.skill/<name>/.origin`（同時最多 16 個）。`/targets` 只讀選定 App
    的表，每個能編輯的 workspace 讀一次 `.origin`；不是已裝的，再用安裝路由同一個判斷列一次 `.skill/<name>/`。
    兩條都**不喚醒沙盒**：已被回收的 workspace 讀它的持久副本，不會因為有人打開 skill 頁就重建。一個人能編輯的
    workspace 越多，skill 頁側欄越慢出來。讀不到的（沙盒忙）在對話框裡標「現在讀不到」。
- **workspace 的 Skills 面板**：每列兩行、固定「套用／預設・開啟・關閉／⋯」，下載 / 發布 / 還原 / 更新收進 ⋯；
  來源顯示成文字（App 內建、範本內建、這個 workspace 的、從 skill hub 裝的）；「從 skill hub 裝」改成面板內的一頁。
- **`publish_skill` 的回覆**最後多一行 `[skill-hub-entry]{"entry_id": …}`（和 `show_skill_hub_entry` 同一個標記），
  聊天裡畫成那個條目的卡片，原本的工具卡片留在卡片下面。成本：每次發布的 tool 回覆多幾十個字元給模型。
- 畫面上指 workspace 的「item」「項目」改成「workspace」（審核清單、待辦、workflow 的「項目」是清單上的一項，不變）；
  「技能」→「Skills／skill」、「擁有者」→「owner」。

**確認做完**

- 打開 `/skill-hub`：看到「共 N 個 skill」，超過 50 個時有「載入更多」；有 fork 的原作那列寫「N 個 fork」。
- 打開任一 skill 頁，右側欄「安裝到 workspace…」→ 選 App 後列得出你能編輯的 workspace。
- `curl -s '<host>/api/skill-hub/entries?limit=1'` 回的 JSON 有 `total`。

---

### 2026-10-08 · 6a2aeba6 · #878 我的環境變數：登入一次，所有 item 都用到新的 token {#pr-878}

**設定** — 沒有新 key、沒有要改的設定。**行為改變，沒有開關**（設計：[plan-personal-env](plan-personal-env.md)）：

- 每個人多一份「我的環境變數」（新頁面 `/my-env`，平台選單裡「我的資源」的下一個）：所有 item 通用的個人值。
- 一個變數只有在 item 把它的提供方式設成 **Private first** 或 **Private only** 時，才會拿到這裡的值；設成
  Shared 或沒設的 item 拿不到。某個 item 裡另外填的值仍然優先。
- **item 的環境變數面板改成三個分頁**：原本的「所有參與者」改名 **Shared**、「只有我」改名 **Private**（仍是預設打開的那個），
  另外多一個 **Private(跨workspace)**：就是「我的環境變數」，列出這個 item 的工具要的、以及這個 item 設成 Private first／Private only 的名稱。
  分頁畫成底線式（和分享視窗同一個元件），三個分頁都有可展開的 `.env` 文字框（貼上、匯入、匯出；Private 兩個分頁的框不保留註解）。
- 面板與「我的環境變數」頁的文字統一說 **workspace**（原本混用 item、工作區）；「使用中」直接寫分頁名，例如「使用中：Shared」。
- 「清除我在這個 workspace 的值」改成紅色、確定沒有值時不能按（讀不到值時仍可按）；它和「我的環境變數」頁的「移除」按下去都先問一次，確認鈕是紅色，確認了才刪。
- **在哪個分頁登入（部署設定的 `server.env_providers`）或填值，就寫進哪一層：**
  - 「我的環境變數」頁、「Private(跨workspace)」分頁 → 登入**立刻存進「我的環境變數」**，所有把那個變數設成
    Private first／Private only 的 item 都用它。
  - 「Private」分頁 → 和以前一樣填進這個 item 的表單、按儲存才存，只給這個 item。
  - 「Shared」分頁 → 不變（填共用值的表單）。
  - 所以**要「登入一處、全部更新」，兩件事都要做到：item 擁有者把那個變數的提供方式設成 Private first 或 Private only；
    使用者在「我的環境變數」或「Private(跨workspace)」登入。** 在「Private」分頁登入的值只給那個 item，而且會蓋過
    「我的環境變數」（那一列會顯示「使用中：Private」）。
- 提供方式的三個選項文字改成 **Shared／Private first／Private only**（中英文介面都是），意思不變。
- 一個用了某人憑證的 workflow run（綁定的排程、頁面按鈕、workflow 面板的 Run）失敗時：
  - 代理的人不是 item 擁有者 → 另外通知他，連到「我的環境變數」，提示若是登入過期就去那裡重新登入；這一封同人、同 item、
    同 workflow、同一個 UTC 日只發一封。他若已被移出這個 item，就不通知。
  - 代理的人就是擁有者 → 只有原本那一封，但內文帶上同樣的提示。
  - 擁有者原本那一封照舊，每次失敗一封。

**資料** — 沒有 `Schema` 升版，沒有要跑的 migrate。新的資料表 `PersonalEnv` 隨程式建立，沒有 auto-CRUD 路由。

- **#869 時期在各 item 登入留下的 token，要不要清，由你決定（可選，rollout 之後；可以隔一段時間再跑一次）**：
  ```bash
  uv run python scripts/clear_item_sign_ins.py                 # 先 dry run：列出（人、item、變數名），不印值、不改任何東西
  uv run python scripts/clear_item_sign_ins.py --apply         # 確認後才刪
  uv run python scripts/clear_item_sign_ins.py --base-url https://<你的 API> --header "<你的閘道讀的身分 header>: <值>"
  ```
  - 為什麼：#869 之後到這一版之前，系統登入是寫進「那一個 item」。在把變數設成 Private first／Private only 的 item 裡，
    item 的值優先，所以這些舊 token 會蓋過使用者之後在「我的環境變數」重新登入的新值。腳本**只清真的蓋住另一個值的那些**（看有沒有，不比新舊——事後刻意在 item 裡另填的同名值、以及這一版之後在 Env 面板「Private」分頁登入留下的同名值，也都會被清，所以每次 `--apply` 前先看 dry run）：
    那個 item 把變數設成 Private first／Private only，**而且**那個人在「我的環境變數」也有同名的值。Shared 的 item 本來就不讀
    「我的環境變數」，留在裡面的值正是它在用的，所以不動；那個人還沒在「我的環境變數」登入的話，item 裡的舊值是他的 tool 唯一
    拿得到的，清掉反而壞掉，所以也不動。因此剛 rollout 時多半清不到幾筆；使用者陸續在「我的環境變數」重新登入之後再跑一次，
    才會清到他們的。腳本打的路由這一版才有，所以要在 rollout 之後跑。名單是「某個系統登入會產生的變數名」，取自 API 實際載入的
    `server.env_providers`，不是手抄的。手打的其他變數、「我的環境變數」、共用值、SSO 自動帶入的值都不動。
  - 執行的身分要在 `server.superusers` 裡（它會改到所有人的值）。不帶 header 時，身分是部署給「沒帶身分的請求」的那個
    （一般部署是 `server.default_user`）；前面有 SSO 閘道就用 `--header` 帶上閘道讀的東西。被拒絕（HTTP 403，不在 superusers
    或閘道擋下）時腳本印出 `refused`、結束碼 1；其他非 200 的回應（例如閘道回 401 或轉址）印出 `failed: HTTP <碼>`、結束碼 1。`--apply` 之後馬上再跑會是 0 筆。
  - 不做的症狀：使用者在「我的環境變數」重新登入了，某些設成 Private first／Private only 的 item 還是用過期的 token 失敗；那些 item 的 Env 面板
    「Private」分頁會顯示「使用中：Private」。不清也可以讓使用者自己在那個 workspace 按「清除我在這個 workspace 的值」。

**k8s · CI 側** — 沒有新的 manifest、probe、env、JobType。

**確認做完**

- 打開 `/my-env`：新增一個值，列表出現、值是遮蔽的、標示「今天設定」。
- 找一個工具宣告了某變數、而 item 把它設成 Private first 的 item：Env 面板「Private」分頁那一列顯示
  「✓ 使用中：Private(跨workspace)」（在 `/my-env` 新增的值要和那個變數同名）；在 Private 分頁另外填值後變成「✓ 使用中：Private」。
- 「清除我在這個 workspace 的值」是紅色，按下去先跳確認，按「取消」值還在。
- 部署有 `server.env_providers` 時：在「Private(跨workspace)」分頁登入一次，`GET /api/me/env` 裡出現那個變數；在「Private」
  分頁登入，值出現在表單裡、按儲存後只存進這個 item，`/api/me/env` 不變。
- 清理腳本 dry run 跑得動（以 superuser 身分），列出的是你預期的人與 item。

---

### 2026-10-08 · 6b652320 · #893 儲存空間列出名下所有項目，沒設上限的人也記帳 {#pr-893}

**設定** — 新 key **`resources.disk_reconcile_interval_sec`**（預設 `21600`＝6 小時；`0`＝不對帳）。
多久把每個 item 的儲存用量重新對一次帳（`docs/plan-storage-all-items.md`）。**預設就開**，不用動也會跑。

- **行為改變：每人的儲存總量開始把以前漏算的 item 算進去。** 以前帳本只記「帳本上線後、有被平台寫過或
  sandbox 開著被掃到」的 item，而且只記有設 `per_user.disk` 的人；很久沒碰的 item 不列也不算。上線後第一次
  對帳（開機後第一個 tick 就送出請求；排在進行中的 blob 回收之後，跑多久看 item 數）會把每個 item 用耐久儲存的大小補進帳本，**總量和上限一起變正確**。
  - **`rollout 前`**：有設 `resources.per_user.disk`（或個人特例）的部署，先想好要不要調高上限——真實用量
    超過上限的人，第一次對帳後**寫入會被拒絕**（刪除永遠可以）。為什麼：以前漏算的 item 本來就佔著空間，
    只是沒被算到；這一版讓帳本跟事實一致。還沒準備好可以先設 `disk_reconcile_interval_sec: 0`，等調好再開。
    漏看的症狀：一上線就有人被告知「你所有 workspace 的空間總量已滿」，但他最近什麼都沒加。
- **行為改變：沒設 `per_user.disk` 的人，`/my-resources` 也會顯示儲存用量**（以前顯示「這個部署沒有設定
  個人儲存空間上限,因此不統計用量。」）。每個 item 一列、附刪除鈕。
- **多一點寫入（沒有要做的事）**：沒設上限的部署，以前檔案變大時不寫帳本，現在每次「讓 workspace 變大的寫入」
  多一次帳本 upsert、每次刪檔多一次（有上限的部署本來就有）。對帳本身在 `blob-gc` worker 上：每個 App 的 item
  表各讀一次、每個沒開 sandbox 的 item 讀一次耐久儲存的大小（`nfs_tree` 是走一遍那個 item 的目錄、specstar
  是一次加總查詢）、帳本整張讀一次；只寫有變的列。

**資料** — 沒有 `Schema` 升版，沒有要跑的指令。`_WorkspaceDisk` 會在第一次對帳時為每個 item 長出一列（以前
只有被量過的 item 有）。項目已經不存在的帳本列會被刪掉（`plan-delete-item-cascade` 當時延後的幽靈列；
`find_work_item` 確認項目不在才刪）。sandbox 被回收的 item，數字最多晚一個對帳間隔才更新。

**k8s · CI 側**

- **`rca-worker-blob-gc` 要跟 API 一起（或先）換成這一版（`rollout 前` 排好順序）。** 為什麼：舊版 worker 不認得
  `disk-ledger` 這種 job，會記一行 `blob-gc: unknown job kind 'disk-ledger'` 然後把它當作完成——開機第一個 tick
  送出的那次補帳就被吃掉，要等下一個對帳時窗（預設 6 小時）才補。漏做的症狀：上線後 worker log 出現上面那一行，
  「我的資源」幾個小時都還只列出最近碰過的 item。
- **`nfs_tree` 耐久儲存的部署（`rollout 前`）**：`rca-worker-blob-gc` 要掛上 `/mnt/workspaces`——
  `kubernetes/base/workers.yaml` 裡那組註解掉的 `workspaces` volume / volumeMount 取消註解，跟 `rca-app` 一樣。
  為什麼：對帳要量每個 item 在耐久儲存裡的大小，沒掛就看不到那棵樹。漏做的症狀：`blob-gc` worker 的
  `disk-ledger` job 一直 FAILED，log 有 `durable store's tree is not reachable`；`/my-resources` 的儲存列表照舊
  不完整（對帳**拒絕執行**，不會把 item 記成 0）。
- 其他部署：沒有新的 manifest、env、probe 或 JobType（對帳是 `blob-gc` 既有 job 的第二種 kind）；照常重 build。
  `run_consumers` 全開（單機）的部署在 API 自己身上跑，不用動。

**確認做完**（`rollout 後`）

- 第一次對帳跑完時，`blob-gc` worker（或單機的 API）log 出現
  `disk-ledger: reconcile complete recorded=… forgotten=… live=… failed=0`。
- 用一個有很久沒開過的 item 的帳號打開「我的資源」：那些 item 都列出來、有大小、有刪除鈕；上面的總量等於
  各列加總。沒設上限的帳號也看得到這一區。
- 沒部署到這一版的症狀：「我的資源」只列出最近碰過的 item；沒設上限的帳號看到「不統計用量」。

### 2026-10-08 · 2fe02fbd · #892 工具缺環境變數時，AI 在聊天裡出「登入 / 設定」卡片 {#pr-892}

**設定** — 沒有新 key，`app.json` 不用改。**行為改變，沒有開關**（`docs/plan-env-request-card.md`）：

- **新的內建工具 `request_env`，不必授權**：一個 turn 拿得到 `ask_user`、又至少有一支套件工具時自動給（sub-agent 不給，
  config 裡直接寫它也不算授權）。套件工具 exit 3 並在輸出裡寫出缺的變數名時，AI 呼叫它，聊天裡出一張卡片：
  有登入方式產生這個變數就是「登入 X」，否則「設定 Y」。「設定 Y」打開環境變數面板的 **Private** 頁，停在那一格（工具沒宣告
  的名字也會多出一列）；「登入 X」打開只有登入表單的頁面（和面板裡的登入同款），登入後列出取得的變數，按「儲存」存進
  Private。**turn 停在卡片**（和 `ask_user` 一樣）；設好之後使用者按「重試」送出一則訊息，
  AI 才重跑工具。不自動重試。那則訊息標記為回應這張卡片，所以重新整理後卡片顯示「已請 AI 重試」，不會再出「重試」。
- **卡片只接受工具真的提到的名字**：這個 turn 裡那支工具最後一次輸出出現過的完整名字，或它 `env.json` 宣告的名字。
  其他的、以及 `exec` 或內建工具的失敗，不出卡片，AI 會在同一個 turn 裡讀到為什麼不行，繼續回答。
- **exit 3 給模型的提示改了**：拿得到 `request_env` 的 turn 叫它呼叫；拿不到的照舊指向環境變數面板；**`exec` 跑的
  指令 exit 3 不再叫使用者去面板設定**——`exec` 拿不到 item 的環境變數，設了也沒用（之前的提示是錯的）。
- **空白值視為沒設定（所有層）**：Shared、Private、Private(跨workspace) 任何一層的值是空字串或只有空白時，不算有值，
  往下一層找；每一層都空白時，工具**拿不到這個名字**（以前拿到那個空白值）。為什麼：Shared 頁留著一個空白的名字，原本會
  蓋過每個人自己填的值，填了也沒用，卡片也永遠不會變「已設定」。「空白」只算空格、tab、換行、CR、FF、VT（其他像全形
  空白、NBSP 都算有值）。三個後果要知道：
  - 工具若用「名字存在但是空字串」表示某種設定，現在會改成「名字不存在」——這種工具要改成兩種都當沒設定。
  - **不能再用空白值刻意擋掉下一層**：以前某一層存著空白（例如 Shared 的 `KEY=`，或只有空格的值），工具就拿到那個空白、
    不往下一層找；現在會往下找。要不讓工具拿到某個名字，請把每一層的它都刪掉，或改 policy。
  - **WUI 頁面 build**：Shared 頁的 `VITE_X=`（空白）以前會以空字串蓋過 repo 裡 `.env` 的值，現在不傳，`.env` 的值生效。
- 多一點讀取（沒有要做的事）：每張卡片畫出時讀登入方式清單、這個人的 Private 值，以及（item 有要個人值的變數時）
  他的跨 workspace 值——和聊天標頭 Env 按鈕讀的是同一組 query，同一頁裡不會重複打。

**資料** — 沒有 `Schema` 升版，沒有回填。卡片的狀態每次畫時重算，不存。

**k8s · CI 側** — 沒有新的 manifest、env、probe 或 JobType；照常重 build、照常部署。

**確認做完**（`rollout 後`）

- 在一個有套件工具、會因缺變數 exit 3 的 App 裡，讓 AI 跑那支工具：聊天裡出現卡片，標題是 AI 寫的原因，每個變數
  一顆按鈕，turn 停在那裡。按「設定 X」打開面板的 Private 頁並停在 X；有登入方式的按「登入 Y」，出現登入頁、游標在
  第一個欄位，登入後按「儲存」。每一列都變「✓ 已設定」後出現「重試」；
  按下後變「已請 AI 重試」，AI 重跑那支工具。
- 沒部署到這一版的症狀：AI 只用文字說「請到環境變數面板設定 X」，沒有卡片。

### 2026-10-09 · 4cffcd8d · #897 AI 請使用者去外面查，結果存成檔案帶回來 {#pr-897}

**設定** — 一個新 key，預設值就能用：`server.lookup_targets`（卡片上的搜尋按鈕，`{name, url}` 清單，`url` 含 `{q}`）。
沒設 = 只有 Google；**有設就整份取代**，還要 Google 要自己列進去。每筆要 `name` + `url`、`url` 是 `http(s)://` 且含
`{q}`、名字不重複（前後空白不算），**空清單也不行**（不設就是 Google）；否則**啟動失敗**，錯在某一筆時說出是第幾筆。`rollout 前`
檢查 `config.yaml`——為什麼：設錯的部署起不來，pod 會 crashloop。細節見 [設定](configuration.md)。

另外三件行為改變，沒有開關（`docs/plan-outside-lookup.md`），不用做事，但要知道：

- **新的內建工具 `ask_outside`，不必授權**：**聊天**裡拿得到 `ask_user` 就有它（四個 App——playground、pm、rca、
  topic-hub——的聊天都有）；KB 聊天、workflow 步驟（包括排程跑的）、sub-agent 都**沒有**，就算步驟的工具清單含
  `ask_user`。AI 需要公開的外部資料時呼叫它，聊天裡出「請幫我查」卡片——查詢模式（每個 `lookup_targets` 一顆按鈕，
  在**使用者的瀏覽器**開新分頁搜尋；查詢可以先改）或開網址模式（只接受 http/https）。**turn 停在卡片**，和 `ask_user`
  一樣。不分是否斷網：能上網的部署，AI 一樣可能請使用者幫忙查。
- **回覆會在 workspace 寫檔**：送出時存成 `lookups/<使用者當地日期>-<摘要>.md`（附件放同名資料夾），算進 workspace
  容量；滿了整個回覆被擋（507），不會留下半套。存檔要 `add_content` 權限；只能聊天的成員照樣能回，內容只在訊息裡、
  不存檔、卡片上沒有附檔區。「查不到／不查了」不寫檔。同一顆 pod 上同一張卡只收一個回覆，第二個回 409；多顆 pod 剛好同時送出同一張卡的回覆，仍可能兩個都收下。
- **聊天廣播的 `user_message` 事件多一個 `answers` 欄位**（這則訊息回應哪張卡）。另一個分頁裡的同一張卡會當下收起，
  `ask_user`／`request_env` 的卡也一樣。舊版前端忽略這個欄位，不會壞。

**k8s · CI 側** — 前端 lockfile 多四個套件：`turndown@7.2.0`、`turndown-plugin-gfm@1.0.2`、`@mixmark-io/domino@2.2.0`
（turndown 的相依）、`@types/turndown@5.0.5`（dev；image build 也會裝）——版本以 `web/pnpm-lock.yaml` 為準。
**`rollout 前`（build image 前）**：離線 build 環境要先把這四個套件放進你的 npm 套件鏡像——為什麼：image build 時
`pnpm install --frozen-lockfile` 從 lockfile 裝，鏡像裡沒有就裝不到。漏了的症狀：前端 build 階段 `pnpm install` 失敗，
image 做不出來。能連公開 registry 的 build 不用做事。沒有新的 manifest、env、probe 或 JobType。

**確認做完**（`rollout 後`）

- `GET /api/lookup-targets` 回你設定的清單（沒設就是 Google 一筆）。
- 在任一 App 的聊天問一個需要外部資料的問題：出現「請幫我查」卡片，turn 停住；按「Google ↗」在新分頁搜尋改過的查詢；
  把網頁內容貼回卡片是 Markdown；送出後 `lookups/` 多一個檔案，AI 下一輪引用它。
- 沒部署到這一版的症狀：卡片不會出現；`GET /api/lookup-targets` 是 404。

### 2026-10-09 · 820ca296 · #899 聊天卡片的登入頁整理：只剩表單、不再跳動、用詞對齊 Private {#pr-899}

**設定** — 沒有新 key，沒有要做的事。**行為改變（只有畫面），沒有開關**：從 #892 的卡片按「登入 X」打開的登入頁，
不再在表單上方多畫一顆只有一個選項的登入方式按鈕；對話框改成貼頂，登入後換成「取得以下變數」時上緣不動（之前置中，
變矮時整個往下跳到游標底下）；說明改成「存進 Private（你在這個 workspace 的值）」，和環境變數面板的分頁同名。

**資料** — 沒有。

**k8s · CI 側** — 沒有新的 manifest、env、probe 或 JobType；照常重 build、照常部署。

**確認做完**（`rollout 後`）：在出現卡片的對話按「登入 X」——只看到帳號密碼表單，沒有上面那顆按鈕；登入後對話框不跳動，
說明裡寫「Private」。沒部署到這一版的症狀：表單上方有一顆登入方式按鈕。

### 2026-10-09 · 8e4629b7 · #902 workspace 裡的簡報可以直接看：沙盒轉成 PDF、快取在沙盒旁 {#pr-902}

**設定** — 沒有新 key。**行為改變，沒有開關**（`docs/plan-pptx-preview.md`）：

- **pptx / ppt / odp 在檔案檢視裡顯示成 PDF**（預覽 / 編輯切換照舊，編輯 = 以前的顯示）。轉檔在**該 item 的沙盒裡**
  跑 `soffice`（正式環境的 host 是該 item 的 uid 與 cgroup；時限 180 秒），PDF 存在沙盒旁的 `.preview/<內容 hash>.pdf`
  （0700 / 0600，別的 item 讀不到）：不進檔案樹、不算容量、隨沙盒回收。簡報一改 hash 就變、自動重轉。PDF 不經 exec 的
  stdout，host 只回 hash，API 讀一次 PDF 轉給瀏覽器。
- **看得到檔案就能預覽**（`read_content`）：只有讀權限的人打開也會觸發轉檔，必要時**喚醒沙盒**。喚醒前會先過**每人的沙盒上限**
  （跟 terminal 同一道關卡）：超過上限時回 `507`，畫面說「這個 workspace 擁有者同時開啟的沙盒已達上限」與數字、擁有者到「我的資源」關掉不用的再試（額度算在擁有者身上，不是打開的人），並給「下載原檔」。
- **知識庫的檔案檢視**（沒有沙盒）打開簡報，改成顯示「這裡無法預覽簡報」，能下載的檔案再加「下載原檔」按鈕；切到「編輯」是以前的顯示。
- **超過 20 MiB 的簡報先問**（「這份簡報有 N MB」），按「轉成預覽」才轉；已經轉好的直接顯示。
- 多一點負載（沒有要做的事）：每份簡報（每個版本）第一次被打開時，在那個 item 的沙盒裡跑一次 LibreOffice，用的是那個沙盒的額度。

**資料** — 沒有 `Schema` 升版，沒有回填。

**k8s · CI 側** — **sandbox-host 與 API 兩個 image 都要換這一版**（sandbox-host 多了 `GET/POST /sandboxes/{rid}/preview…`，
見 `docs/sandbox-host-wire.md`）。沒有新的 manifest、env、probe 或 JobType。

- `rollout 前／同時`：**先換 sandbox-host，或兩個一起換**。為什麼：新 API 遇到舊 host，`POST /preview` 是 host 不認得的路由。
  症狀：開簡報顯示「暫時無法預覽」（「請稍後再試，或先下載原檔。」），API log / 回應是 `503 sandbox_gone`，訊息寫著 `POST /preview is not implemented by this
  sandbox-host`；其他功能不受影響，host 換上後自己好。
- sandbox-host image 本來就裝 `libreoffice-impress`（`make_deck` 在用），不用改。

**確認做完**（`rollout 後`）

- 在一個 item 上傳一份 .pptx，點開：先顯示「正在轉成預覽…」與進度條，幾秒後是 PDF；切到「編輯」是以前的顯示；再點開一次直接出現（快取）。
- `kubectl exec` 進 sandbox-host：`ls <sandbox root>/<id>/.preview/` 有一個 64 位 hex 檔名的 `.pdf`；workspace 檔案樹裡看不到。
- 沒部署到這一版的症狀：pptx 點開是一堆亂碼（文字編輯器）。

### 2026-10-09 · 7578b4d1 · #904 WUI 可以是多頁網站（例如 mkdocs 文件站）：頁面改從自己的網址載入 {#pr-904}

**設定** — 沒有新 key，沒有要做的事。**行為改變，沒有開關**：

- WUI 的 iframe 改從 `/api/wui-content/<通行證>/<資料夾>/…` 載入（之前是把整個資料夾組成一份 `srcdoc`）。
  通行證是 pane 用登入身分向 `POST /api/a/{slug}/items/{id}/wui/pass` 要的，存成 specstar 列（`WuiPass`，
  12 小時；同一人同一資料夾還剩一半以上就沿用，所以開著的頁面至少能用 6 小時；每次要新的時候順手清掉最多 50 張過期的）。
- **所有 `/api/*`（內容路由除外）拒絕帶 `Origin: null` 的請求（403）。** 那是 null origin 頁面的 CORS 模式 `fetch` / XHR / 非 GET
  請求才會帶的標記（`no-cors` 的 GET 不帶）；平台自己的前端送的是真的 origin 或不送。如果你們有別的客戶端會送 `Origin: null`（例如從本機
  `file://` 打開的工具頁面呼叫 API），它會開始拿到 403。
- **所有 WUI**（不只文件站）：頁內連到別的網站的連結，改成平台在頁面外畫的確認框、按「Open」才開新分頁；
  之前是點了沒反應（iframe 變成瀏覽器錯誤頁）。頁內的 `#錨點` 之前會把 iframe 導航成平台自己的 app（壞掉），
  現在正常捲動。

**資料** — 沒有回填。`WuiPass` 是新 model，註冊在 `spec.apply` 之後（沒有 auto-CRUD 路由，列不出別人的通行證）。

**k8s · CI 側**（`rollout 前`，**只在前面有 gateway 的部署**）：

- **指令**：在 gateway / ingress 上讓 `/api/wui-content/` 這個前綴**不經 SSO cookie 驗證**直接放行到 app
  （部署在子路徑下時是 `<子路徑>/api/wui-content/`）。
- **為什麼**：iframe 是 null origin，它發出的每一個請求都**不帶 SameSite=Lax 的 cookie**（實測：腳本、樣式、
  `fetch`、連它自己的換頁都是 `Sec-Fetch-Site: cross-site`、`Cookie` 為空）。一道每個請求都驗 cookie 的 gateway
  會把頁面的每個檔案都轉去登入頁。這條路由自己用通行證驗權限：通行證要存在、沒過期、路徑在它的資料夾內，
  而且**每個請求**都重新檢查發通行證的那個人對 item 還有沒有讀取權。
- **漏做的症狀**：沒有東西壞——pane 載入前會先用一個**不帶 cookie** 的請求試 `…/__wui/ping`，不通就退回原本的
  單頁組裝，跟升級前一樣能用；只是多頁網站的連結點不過去（作者的錯誤面板會說這裡只能顯示單頁，讀者點了沒反應），
  mkdocs 主題的 JavaScript（搜尋、深色模式）不會動。
- **前端映像**：`pnpm build` 現在多輸出一個 `web/dist/wui-runtime.js`，app 從 SPA 的 dist 目錄讀它注入每一頁；
  照常 build 就有。少了它，`__wui/ping` 回 503，所有 WUI 走單頁組裝。
- **mkdocs 頁面的 build** 跑 `uvx --with mkdocs-material mkdocs build`：sandbox 要能連到 PyPI（或你們的套件鏡像）。
  只影響有人做 mkdocs 頁面的時候；連不到時 Rebuild 的輸出會寫出 uv 的錯誤。
  `sandbox.kind: local` 的部署上這個 build 會失敗（`path segment contains separator ':'`：sandbox 的 HOME 在 item
  目錄底下，目錄名帶 `:`，uv 不接受）——跟那種部署上 npm 指令的既有限制同一類；`kind: http` 不受影響。

**確認做完**（`rollout 後`）：

1. 在任一 item 開一個 WUI，瀏覽器開發者工具看 iframe 的網址是 `/api/wui-content/…`（不是 `about:srcdoc`）。
   是 `about:srcdoc` 就是 ping 沒通——在 pod 外用 `curl -s -o /dev/null -w '%{http_code}' <網址>/__wui/ping`
  （**不帶 cookie**）應該回 200；回 302/401 就是 gateway 還沒放行；放行了卻回 500，見 [#912](#pr-912)。
2. 把 `sample-skills/wui/examples/docs/` 複製進一個 item，按 Rebuild，打開：側欄能換頁、搜尋有結果、網址列的
   `?page=` 跟著變，錯誤面板沒有任何「not allowed to load」。
3. 在任一 WUI 點一個外部連結：出現確認框、按 Cancel 不開、按 Open 開新分頁。

### 2026-10-12 · 46227a02 · #907 job tool template；第三方工具多拿到一個 `WORKSPACE_ITEM_ID` {#pr-907}

**設定** — 沒有新 key，沒有要做的事。**行為改變，沒有開關**：平台派送第三方工具的 command 時（聊天與 workflow
agent 步驟裡 AI 的呼叫、WUI 的工具呼叫、view plugin、圖表重畫）都多帶一個環境變數 `WORKSPACE_ITEM_ID`，值是那個 item 的 id
（`docs/tool-authoring.md`）。使用者或 item 自己設了同名變數也會被平台的值蓋過，而且不會被 launcher 還原回去。
既有工具不讀它就沒有任何差別。新的 `sample-tools/job-tool-template/` 靠它判斷「同一個 item 送了同一份工作」。

**資料** — 沒有 `Schema` 升版，沒有回填。

**k8s · CI 側** — 沒有新的 manifest、env、probe 或 JobType；照常重 build、照常部署。只換 API image 就生效
（變數是 API 在派送時帶進 exec 的，sandbox-host 不用動）。

**確認做完**（`rollout 後`）：在一個 item 裡讓 AI 呼叫任何一支會印出環境的第三方工具，輸出裡有
`WORKSPACE_ITEM_ID=<那個 item 的 id>`（示範後端不在任何 image 裡，上線環境用不到）。沒部署到這一版的症狀：
工具讀不到 `WORKSPACE_ITEM_ID`；用 job template 做的工具會把同一份工作當成跟 item 無關（只以欄位判斷是否相同），
回答裡每個 job 的 `"from_this_item"` 都是 `false`。

### 2026-10-12 · 5dc3c2ea · #908 瀏覽器存的登入只填回登入對話框；「前往我的環境變數設定」帶上部署前綴 {#pr-908}

**設定** — 沒有新 key，沒有要做的事。**行為改變（只有畫面），沒有開關**：

- 環境變數面板的 Private／Private(跨workspace) 值欄、「我的環境變數」頁的值欄、知識庫的 git access token
  不再是瀏覽器眼中的密碼欄：改成一般文字欄，用樣式畫成圓點（`-webkit-text-security`），「顯示」照舊。
  為什麼：瀏覽器存過「系統登入」對話框的帳密後，會把它填進這個網站**每一個**密碼欄，並把前面最近的文字欄
  （搜尋框、變數名稱）當成帳號一起填。登入對話框本身照舊讓瀏覽器記住、填回。
- 遮罩中的值不能複製、剪下、拖曳出去（按「顯示」之後可以），手機上不會自動大寫或校正。
- 部署在子路徑下時，Private(跨workspace) 分頁的「前往我的環境變數設定」之前會跳到網域根目錄的 `/my-env`（離開 app），
  現在留在子路徑底下。

**資料** — 沒有。

**k8s · CI 側** — 沒有新的 manifest、env、probe 或 JobType；照常重 build、照常部署。

**確認做完**（`rollout 後`）：

- 在一個存過登入對話框帳密的瀏覽器打開環境變數面板：搜尋框、變數名稱是空的，值是圓點；打開登入對話框，
  瀏覽器仍會帶入存過的帳密。沒部署到這一版的症狀：搜尋框裡出現存過的帳號。
- **Firefox 114 以前的版本畫不出圓點，值會以明碼顯示**（Chrome、Edge、Safari 都支援）。使用者若還在用舊版 Firefox，
  請他們升級。

### 2026-10-12 · 675eb6bc · #912 WUI 多頁在真的 gateway 後面能載入：內容路由以通行證的主人身分讀檔 {#pr-912}

**設定** — 沒有新 key，沒有要做的事。**修 #904 的 bug，沒有開關**：

- #904 之後，`/api/wui-content/` 在 gateway 放行（不驗 cookie）的部署上**每個請求都回 500**：路由驗過通行證之後，
  裡面讀通行證那一列、檢查權限、讀 workspace 檔案的 specstar 呼叫，仍去問部署接在 `get_spec(settings,
  get_user_id=…)` 的 cookie 讀取器，而 iframe 的請求沒有 cookie。現在內容路由在驗過通行證後，整個請求以
  **發通行證的人**的身分執行；讀取器不用改（`make_spec` 會先看路由宣告的身分，沒宣告才問讀取器）。
- 其他路由照舊只認 cookie；身分只在那一個內容請求裡有效。

**資料** — 沒有。

**k8s · CI 側** — 沒有新的 manifest、env、probe 或 JobType。#904 要求的 gateway 放行照舊需要
（`/api/wui-content/` 前綴不驗 SSO cookie）；放行了而頁面仍是單頁（`about:srcdoc`）、或 `…/__wui/ping` 回 500，
且讀取器在沒有 cookie 時會丟錯，就是還沒部署這一版。

**確認做完**（`rollout 後`）：

- 不帶 cookie：`curl -s -o /dev/null -w '%{http_code}' '<網址>/api/wui-content/<通行證>/__wui/ping'` 回 200
  （通行證從開發者工具 Network 裡任一個 `…/api/wui-content/…` 請求複製；回 404 是通行證過期，重開 WUI 再拿）。
- 打開一個多頁 WUI（例如 mkdocs 文件站）：iframe 網址是 `…/api/wui-content/…`，側欄能換頁。

### 2026-10-12 · 40d53264 · #910 AI 回完話，檔案樹會自己更新——不論是哪個聊天 {#pr-910}

**設定** — 沒有新 key，沒有要做的事。**行為改變，沒有開關**：

- AI 的一個回合結束（成功、出錯、按停止都算），後端在這個 item 的串流上送出 `turn_ended`，開著這個 item 的
  畫面就重新讀檔案樹、已開的檔案、沒有未存改動的編輯器分頁。和重新整理按鈕不同的是它**不要求伺服器先寫回**：
  一般聊天的回合在送出 `turn_ended` 之前已經試著寫回過，而且檔案樹讀的是活著的沙盒；一連串回合結束（例如
  workflow 的 map 每個元素一個回合）任何時候最多只有一次重新讀取在跑、一次在排隊。重新讀取不會動到
  正在存檔中的編輯器分頁。
  為什麼：之前只有 item 的**預設聊天**（通常是第一個）結束時才會自動整理；第二個以後的聊天、workflow 的聊天、
  AI 還在跑時又送出的第二則訊息，結束後檔案樹都不動，要使用者自己按重新整理。
- 串流斷線重連時也會重新讀一次（斷線期間結束的回合不會補送給接到另一顆 pod 的畫面）。
- 在 chat mode 從卡片另開的「只有編輯區」分頁，現在也會在回合結束時重新讀檔。
- 一個人存檔、搬移、刪除檔案的 `file_changed` 廣播，過去在「這顆 pod 從沒服務過這個 item」時不會送到其他 pod；
  現在照常跨 pod 送達（`turn_ended` 也一樣；其他事件照舊要發出事件的那顆 pod 服務過這個 item 才會跨 pod）。

**資料** — 沒有。

**k8s · CI 側** — 沒有新的 manifest、env、probe 或 JobType；照常重 build、照常部署。滾動更新途中，
跑在舊 pod 上的回合不會送 `turn_ended`，那段期間的回合結束後檔案樹不會自己更新（按重新整理即可）；
舊版畫面收到 `turn_ended` 會忽略它。全部 pod 換完之後就沒有這個縫。

**確認做完**（`rollout 後`）：

- 在一個 item 開**第二個**聊天，請 AI 建一個新檔案：AI 回完話，檔案樹不用按重新整理就出現那個檔案。
  沒部署到這一版的症狀：要按重新整理才看得到。

### 2026-10-12 · 26cbe6c1 · #917 提供方式 Shared 也會用到「我的環境變數」 {#pr-917}

**設定** — 沒有新 key。**行為改變，沒有開關**（`docs/plan-personal-env.md` D2 更正）：

- 提供方式 Shared（也就是**沒設**）的變數，在 item 的共用值沒填時，會依序用：這個 item 的 Private 值 →
  **「替誰跑」那個人在「我的環境變數」裡的值** → 服務帳號。之前到「這個 item 的 Private 值」就停了（[#878](#pr-878)
  寫的「Shared 或沒設的 item 拿不到」不再成立）。「替誰跑」照舊：聊天是送出的人、頁面按鈕是按的人、
  **綁定的排程是綁定的人**（沒人在場也一樣）、goal 是設定的人、workflow run 是按 Run 的人。WUI 的 build 仍然不帶任何人的值。
- 為什麼：「個人值」的定義是這個 item 的值或「我的環境變數」的值；沒寫 `env.json` 的工具（例如 MCP），
  面板不會為它的變數畫提供方式，變數停在 Shared，「我的環境變數」永遠進不來——使用者回報「設了沒套用」。
- **要知道的後果**：沒設提供方式的 item，它的工具（包括別人上架的第三方工具）會拿到「替誰跑」那個人在
  「我的環境變數」裡、這個 item 共用值沒填的那些名稱；共用值有填的名稱仍然用共用值。
  - `rollout 前`（只在你們有這種 item 時）：在那個 item 的共用值填上同名的值（例如服務帳號的），它會一直優先。
    為什麼：rollout 之後，第一次替某人跑的工具就會拿到他自己的 token。漏做的症狀：那個 item 的工具開始以使用者的身分呼叫外部系統。
- 工具看到的變數**順序**（`SANDBOX_USER_ENV_KEYS`）：和 item 同名的變數位置由 item 決定；Private first 的變數順序也因此可能不同（值不變）。
- 畫面：WUI 頁面上方的登入條、聊天的 Env 按鈕與登入卡片，會把這些值算成「已有」，不再要人重填。
- 清理腳本（[#878](#pr-878) 的 `scripts/clear_item_sign_ins.py`）現在也會清「Shared 而共用值沒填」的 item 裡、
  被舊登入留下、會擋住「我的環境變數」的值。`rollout 後`、想清時再跑：先 dry run 看清單，再 `--apply`。
  為什麼：這種舊值在新規則下會蓋過使用者重新登入的值。不跑的症狀：使用者重新登入了，那個 item 的工具還是用過期的 token。

**資料** — 沒有 schema 升版、沒有回填。

**k8s · CI 側** — 沒有新的 manifest、env、probe 或 JobType；照常重 build、照常部署。

**確認做完**（`rollout 後`）：在「我的環境變數」設一個名稱 X，找一個沒設 X 的提供方式、共用值也沒填 X 的 item，
在它的聊天請 AI 跑一個讀 X 的工具——它拿得到你的值。再到那個 item 的共用值填上 X，同一個工具改拿共用值。
沒部署到這一版的症狀：工具拿不到 X。

### 2026-10-13 · 94771422 · #927 小幫手：使用者電腦上的小程式用自己的 Chrome 代查,「請幫我查」只剩按一下「查」 {#pr-927}

**設定** — 一個新 key,**opt-in**:`server.ai_workspace_helper_dir`(預設空 = 不發布)。不設什麼都不會壞:
「小幫手」頁寫「還沒有發布」,卡片照舊讓使用者自己查([設定](configuration.md))。
**行為改變,沒有開關**:

- 左側選單多一項「小幫手」(`/ai-workspace-helper`),永遠看得到:下載、安裝步驟、你的小幫手連線了沒。
- 「請幫我查」卡片在**這個人自己的**小幫手連線時,搜尋改成按「查」交給它(「自己查」收在展開區);
  開網址時,這個聊天先前查回來的內容裡出現過的網址直接交給它,不再問。小幫手沒連線時卡片和以前一樣,
  只多一行「小幫手未連線」和一個「怎麼安裝」連結(新分頁開「小幫手」頁)——這一行只在
  `ai_workspace_helper_dir` 有發布版本時出現,沒發布的部署卡片和以前一模一樣。
- 小幫手的請求會帶 `X-AI-Workspace-Helper-Version` / `X-AI-Workspace-Helper-Protocol`;低於 `ai-workspace-helper.json` 的
  `min_version`、或低於程式裡的最低協定號,回 **426** 要它更新。卡片自己的請求不受影響。

**資料** — 三個新的 specstar model(`OutsideJob`、`_AiWorkspaceHelperPresence`、`_OutsideSeenUrls`),在
`spec.apply` 之後註冊(沒有 CRUD 路由),第一次寫入時建表。沒有 `Schema` 升版,沒有回填。

**k8s · CI 側** — 沒有新的 JobType、probe 或必填 env;照常重 build、照常部署。**要讓使用者下載時**(`rollout 後`,
隨時):

1. 在 dev server 打包:`python3 scripts/pack_ai_workspace_helper.py --version 0.1.0`(要 PyPI、`pnpm`、`uv`、
   一個裝了 pip 的 Python)。它最後會對 Python 3.10–3.14 各跑一次只靠安裝包的 `pip install --dry-run`,
   有一個解不出來就失敗、不產出檔案。
2. 給 API pod 掛一個 volume(放得下約 40 MB 的 zip;多 pod 時每顆都要看得到同一份),設
   `server.ai_workspace_helper_dir` 指向它,把 `dist/ai-workspace-helper/` 裡的兩個檔放進去。之後換版只換這兩個檔,
   **不用重新部署**。為什麼要 volume:後端每個請求都重讀這個資料夾,檔案不在 image 裡。
3. 要強迫所有人升級:改 json 的 `min_version`。

小幫手走的是部署原本的登入(使用者在小幫手自己的 Chrome 設定檔裡登入一次),gateway 不用改。
登入過期時 gateway 把請求導去 SSO(3xx),小幫手當成「要重新登入」,不會誤以為連上了。

**IT 側**(每台裝的電腦,`裝之前`):安裝**不需要系統管理員權限**(只寫 `%LOCALAPPDATA%\AIWorkspaceHelper\`
與自己的桌面捷徑),但要被允許**執行**:

- `%LOCALAPPDATA%\AIWorkspaceHelper\` 底下的程式——venv 的 Python 與 Playwright 自帶的 `node.exe`。AppLocker 預設只放行
  Program Files 與 Windows 資料夾;沒放行的症狀:安裝在「建 venv」或試跑那一步失敗,或裝好了卻「開不了 Chrome」。
- 下載的 zip 裡包著 `node.exe`(在 Playwright 套件裡);擋 exe 的代理或防毒可能擋下載或刪掉它。
- Chrome 政策不能停用自動化/遠端偵錯(`RemoteDebuggingAllowed`);停用的症狀:「開不了 Chrome」。
- PowerShell 受限語言模式只會讓桌面捷徑建不起來(安裝照樣完成,改雙擊 `launch.pyw`)。

**每台先跑一次 `precheck.pyw`**(zip 裡,和 `install.pyw` 並排):不安裝任何東西,把上面每一項真的試一次、列表,
「複製結果」可以直接交給 IT。見[小幫手 §IT 要放行的](ai-workspace-helper.md#it-要放行的)。

**確認做完**(`rollout 後`):

- 打開「小幫手」頁:有版本號與 `ai-workspace-helper-<版本>.zip(ZIP,約 38 MB)` 的下載連結。
  沒放檔案或 `ai_workspace_helper_dir` 沒設的症狀:頁面寫「還沒有發布小幫手」。
- 在一台 Windows 電腦先雙擊 `precheck.pyw`:六項都 ✔(沒通過的照它寫的找 IT);再照頁面裝起來、登入,小視窗顯示「已連線，等待查詢」;在一個 item 請 AI 查外面的東西,卡片出現「查」,
  按下去不用再經手,`lookups/` 出現存檔、AI 接著讀。這一步是 Windows 上唯一的驗證(plan D14)。


### 2026-10-14 · 7bd8bbd8 · #933 小幫手連得上公司憑證的 AI Workspace、更新改成只通知；解壓縮資料夾裡的 launch.pyw 不再說沒有安裝 {#pr-933}

**設定** — 無。

**資料** — 無。

**k8s · CI 側** — 後端沒有改,照常重 build、部署。**要做的是重新發布小幫手**(`rollout 後`,隨時):

1. 在 dev server 打包新版:`python3 scripts/pack_ai_workspace_helper.py --version 0.1.1`,把 `dist/ai-workspace-helper/` 的兩個檔
   換進 `server.ai_workspace_helper_dir`(不用重新部署)。為什麼:修正在小幫手那邊,不在後端。
   沒做的症狀:「小幫手」頁還是 0.1.0,下一步重裝的人裝回同一個連不上的版本。
2. 第 1 步之後:**小視窗第二行是憑證錯誤(`unable to verify the first certificate`)的 0.1.0 要手動重裝**——從「小幫手」頁
   下載 0.1.1、解壓縮、雙擊 `install.pyw`。為什麼:0.1.0 檢查新版和下載新版走的也是那條驗不過的連線,這種 0.1.0 自己更新不了;
   連得上的 0.1.0 會照它自己的舊做法在背景準備好 0.1.1(開啟時或之後每 6 小時看一次),下次開啟時換上,0.1.1 一啟動就接手。沒重裝的症狀:小視窗一直
   「連不上 AI Workspace，會自動重試」,卡片一直「小幫手未連線」。重裝時舊的 0.1.0 還開著:它看不懂「請結束」,`install.pyw`
   等 20 秒後會請使用者在舊視窗按「結束」。
3. **之後每一版都一樣要使用者自己重裝**(沒有自動更新了):發布新版後,使用者的小視窗在啟動後第一次連上 AI Workspace 時(以及被停用後恢復連線時)、或之後 6 小時內
   顯示「有新版 X」與「開啟下載頁」;要強迫升級就改 `ai-workspace-helper.json` 的 `min_version`(低於它的小幫手停止接工作)。
   為什麼:小幫手對 AI Workspace 不驗憑證,更新若走那條連線,能攔截它的人就能讓小幫手執行別的程式,所以下載交給會驗憑證的瀏覽器、
   安裝交給人。沒做(只放檔、不提醒)的症狀:舊版照常跑,只是一直顯示「有新版」。

**行為改變,沒有開關**(plan D20、D21):

- 小幫手對 AI Workspace 的請求(報到、領工作、交結果、讀版本資訊)**不驗憑證**——那些請求由 Playwright 自帶的 Node 送出,它不讀
  Windows 憑證庫,Chrome 驗得過的公司憑證它驗不過;依這個部署的慣例 verify=false。它替使用者開的外面網頁仍由 Chrome 照常驗。
  **代價**:能在公司網路上攔截這條連線的人,看得到登入 cookie、可以假造工作與版本資訊。
- 所以**小幫手不再自己下載、安裝、換版**:有新版或這一版被停用時,小視窗只顯示一行說明和「開啟下載頁」(用使用者的預設瀏覽器
  開「小幫手」頁,下載由瀏覽器驗憑證),使用者自己重跑 `install.pyw`;它會把正在跑的小幫手關掉、換成新版。假造的版本資訊最多
  把人帶去下載頁或讓小幫手停止接工作,不會讓它執行任何東西。心跳不再送「上一次更新結果」(後端欄位留著,照 §3.7.3 只加不刪)。
- 連不上/被拒的原因(不含 cookie)現在會寫進 `helper.log`;在解壓縮資料夾雙擊 `launch.pyw` 會開已安裝的小幫手。

**確認做完**(`rollout 後`):

- 「小幫手」頁顯示版本 0.1.1。
- 一台重裝過的 Windows 電腦:小視窗「已連線，等待查詢」、頁面「小幫手已連線」,卡片出現「查」。
- 在解壓縮資料夾雙擊 `launch.pyw`:開的是已安裝的小幫手(已開著就把它叫到前面),不再說沒有安裝。
- 之後發布下一版(例如 0.1.2)時:開著的小幫手顯示「有新版 0.1.2」與「開啟下載頁」,按下去開的是「小幫手」頁;
  開著小幫手時重跑 0.1.2 的 `install.pyw`、按「是」,舊視窗關掉、新版開起來(視窗標題 0.1.2)。

### 2026-10-14 · 956c5f51 · #936 小幫手等網頁跳轉停下來才讀，不再把轉址途中的空白頁交給 AI {#pr-936}

**設定** — 無。

**資料** — 無。

**k8s · CI 側** — 後端沒有改,照常重 build、部署。**要做的是發布新版小幫手**(`rollout 後`,隨時):

1. 在 dev server 打包:`python3 scripts/pack_ai_workspace_helper.py --version <比目前發布的大,例如 0.1.2>`,把
   `dist/ai-workspace-helper/` 的兩個檔換進 `server.ai_workspace_helper_dir`(不用重新部署)。為什麼:修正在小幫手那邊。
   沒做的症狀:經過腳本跳轉或自動送出表單(例如公司登入)才到的網頁,小幫手照舊回「沒查到：nothing to send — paste or attach」。
2. 第 1 步之後:使用者的小視窗會顯示「有新版」與「開啟下載頁」,照「小幫手」頁重裝(#933 起不會自動更新)。為什麼:更新只通知
   (plan D21)。沒重裝的症狀同上。

**行為改變,沒有開關**(plan D22):小幫手開網頁後,等頁面停下來才讀——沒有頁面正在路上、`load` 等到了(每頁最多 5 秒,和以前一樣)、
之後網址連續 1.5 秒沒變;腳本跳轉、自動送出的登入表單、伺服器轉址都會重新計時,最多 30 秒。所以一般網頁多花約 1.5 秒;`load` 一直不來的
網頁和以前一樣約 5 秒再加 1.5 秒;真的空白的頁面要等滿 30 秒才回報。讀到的頁面沒有任何文字時回報「這一頁轉出來沒有文字(可能還在跳轉、
是 PDF 或內嵌框架、或要登入)」,一直跳不停時回報「這一頁一直在跳轉,30 秒內沒有停下來」,不再把空頁交給後端;訊息裡的網址不含查詢字串。

**確認做完**(`rollout 後`):

- 「小幫手」頁顯示新版本號;一台重裝過的電腦小視窗標題是那個版本。
- 請 AI 開一個要經過公司登入或轉址的網址(先前回「nothing to send」的那種):卡片拿到的是最後那一頁的內容,`lookups/` 有存檔。

### 2026-10-14 · db78fa2b · #934 WUI 頁面可以讓讀者下載它做出來的檔案 {#pr-934}

**設定** — 沒有新 key，沒有要做的事。**行為改變，沒有開關**：

- WUI 頁面的 iframe sandbox 從 `allow-scripts` 變成 `allow-scripts allow-downloads`；從網址載入的頁面，伺服器回應的
  CSP 裡 `sandbox` 指令也一樣多了 `allow-downloads`（瀏覽器取兩者的交集，兩邊都要有）。頁面用 `<a download>` 指向
  `blob:` / `data:` 網址（匯出 CSV、圖表的「存成 PNG」）現在會存進讀者的下載資料夾；之前 Chrome 擋下並在主控台寫
  「the flag 'allow-downloads' is not set」。
- 為什麼：頁面做出來的檔案沒辦法交給讀者。不需要點擊就能觸發（實測 Chromium：頁面打開 7 秒後自己下載也成立），
  所以頁面可以在任何時候讓讀者的瀏覽器存一個檔案；它**送不出去任何東西**——沒有 `allow-same-origin`，
  頁面 CSP 的 `connect-src 'self'`、`form-action 'none'` 都沒變，外層頁面 CSP（`SPA_CSP`）的 `frame-src` 也沒變——
  指向別台主機的下載會被它擋下，請求送不出去（實測 Chromium）。

**資料** — 沒有。

**k8s · CI 側** — 沒有新的 manifest、env、probe 或 JobType；照常重 build、照常部署（只有 API image 的前端與
回應 header 改變）。如果前面有 gateway 或 proxy 會**改寫** `Content-Security-Policy` header，要讓它保留
`sandbox allow-scripts allow-downloads`——被改回 `sandbox allow-scripts` 的話，多頁版頁面的下載仍會被擋（症狀同上，
單頁版不受影響，因為它的 sandbox 只寫在 iframe 上）。

**確認做完**（`rollout 後`）：

- 開一個 WUI 頁面，按它的匯出按鈕（或在頁面裡放一個 `<a download="x.csv" href="data:text/csv,a,b">`）：
  瀏覽器存下檔案。沒部署到這一版的症狀：什麼都沒發生（多頁版的頁面，瀏覽器主控台會有上面那句
  `allow-downloads`；單頁版不一定有訊息）。

### 2026-10-14 · b64bd2a4 · #940 小幫手支援 Python 3.9 {#pr-940}

**設定** — 無。

**資料** — 無。

**k8s · CI 側** — 後端沒有改,照常重 build、部署(「小幫手」頁那一行改寫成 3.9–3.14,隨前端出去)。**要做的是發布新版小幫手**
(`rollout 後`,隨時):

1. 在 dev server 打包:`python3 scripts/pack_ai_workspace_helper.py --version <比目前發布的大>`(要用有 pip 的 Python),把
   `dist/ai-workspace-helper/` 的兩個檔換進 `server.ai_workspace_helper_dir`(不用重新部署)。為什麼:3.9 用的 wheel
   (greenlet 3.2.4、Playwright 1.60.0)要在安裝包裡,`install.pyw` 才會接受 3.9。打包的輸出要看得到一行
   `--python-version 3.9 … greenlet==3.2.4` 的下載,以及包括 3.9 在內每個 Python 一次 `--dry-run`。
   沒做的症狀:只有 Python 3.9 的人雙擊 `install.pyw` 或 `precheck.pyw`,看到「需要 Python 3.10 以上」。
2. 第 1 步之後:已經裝好的人小視窗會顯示「有新版」,照「小幫手」頁重裝(更新只通知,plan D21)。不重裝也能照常用。

**行為改變,沒有開關**(plan D23):

- 安裝包接受 Python 3.9–3.14(原本 3.10–3.14)。
- 每個人重裝後,小幫手的 Playwright 從 1.63.0 換成 **1.60.0**(1.60.0 是最後一個裝得上 3.9 的版本,所有 Python 用同一版)。
  小幫手回報的版本資訊裡 Playwright 會顯示 1.60.0。
- Python 3.9 已在 2025-10 停止官方支援(不再有安全性更新);能用 3.10 以上的電腦還是建議用 3.10 以上。

**確認做完**(`rollout 後`):

- 「小幫手」頁顯示新版本號,說明那一行寫 3.9–3.14。
- 一台只有 Python 3.9 的電腦:`precheck.pyw` 第一列「Python 3.9 以上」通過;`install.pyw` 裝得起來;卡片上按「查」拿得到內容。
- 一台 3.10 以上的電腦重裝後:小視窗標題是新版本,按「查」照常。

### 2026-10-14 · f25eabb8 · #941 「請幫我查」:AI 用檔名＋編號開連結,不再照抄網址 {#pr-941}

**設定** — 無。

**資料** — 無。已經存好的 `lookups/` 檔不會被改寫;新的回答才會在最下面帶編號清單。舊檔沒有清單,AI 要開那些舊連結時照舊用 `url`。

**k8s · CI 側** — 只改後端,照常重 build、部署。**小幫手不用重新打包**,使用者也不用重裝。

**行為改變,沒有開關**(plan-outside-helper D24):

- 「請幫我查」的回答(你貼上的、小幫手抓的)存檔時**內容原樣不動**,最下面多一段「## 查到的連結」:每行 `- [n] <網址> 標題`;同一頁一個編號;
  Google 搜尋結果的跳轉連結(`google.*/url?q=…`)列成它導向的那一頁。
- AI 收到的那則訊息在內容摘要之前列出這些編號(最多 50 個),並寫著「ask_outside(file=…, link=編號)」;AI 給檔名和編號,
  後端讀那個檔取網址,不必照抄。
- **搜尋**的回答:清單不列搜尋引擎自己網站的連結(登入、圖片、地圖、下一頁),結果排在最前面;訊息和工具說明都請 AI 回答前
  打開最相關的結果讀原文(以前它常只看搜尋結果頁的摘要就回答)。
- 能不能不點頭就由小幫手開,規則照舊(D12:網址要是這個聊天查回來過的);記下的連結多了「跳轉連結導向的那一頁」,
  跳轉連結本身也照舊記著;含括號的網址(例如維基百科)記的是完整的,不再在第一個 `)` 被切斷。

**確認做完**(`rollout 後`):

- 在聊天裡請 AI 查一個要搜尋的問題,回答之後打開存下來的 `lookups/….md`:內容和以前一樣,最下面有「查到的連結」一段,
  列的是真正的網址(沒有 `google.com/url`)。
- 再請 AI 打開其中一個結果:卡片上顯示的是那個網頁的真正網址;小幫手在線時不用按「查」就會開。

### 2026-10-14 · b697fd67 · #938 「請幫我查」:小幫手送出後,聊天自己跟上 AI 的回答;跨 pod 即時事件斷線會重連並寫 log {#pr-938}

**設定** — 無。

**資料** — 無。

**k8s · CI 側** — 後端沒有改,照常重 build、部署(「小幫手」頁那一行改寫成 3.9–3.14,隨前端出去)。**要做的是發布新版小幫手**
(`rollout 後`,隨時):

1. 在 dev server 打包:`python3 scripts/pack_ai_workspace_helper.py --version <比目前發布的大>`(要用有 pip 的 Python),把
   `dist/ai-workspace-helper/` 的兩個檔換進 `server.ai_workspace_helper_dir`(不用重新部署)。為什麼:3.9 用的 wheel
   (greenlet 3.2.4、Playwright 1.60.0)要在安裝包裡,`install.pyw` 才會接受 3.9。打包的輸出要看得到一行
   `--python-version 3.9 … greenlet==3.2.4` 的下載,以及包括 3.9 在內每個 Python 一次 `--dry-run`。
   沒做的症狀:只有 Python 3.9 的人雙擊 `install.pyw` 或 `precheck.pyw`,看到「需要 Python 3.10 以上」。
2. 第 1 步之後:已經裝好的人小視窗會顯示「有新版」,照「小幫手」頁重裝(更新只通知,plan D21)。不重裝也能照常用。

**行為改變,沒有開關**(plan D23):

- 安裝包接受 Python 3.9–3.14(原本 3.10–3.14)。
- 每個人重裝後,小幫手的 Playwright 從 1.63.0 換成 **1.60.0**(1.60.0 是最後一個裝得上 3.9 的版本,所有 Python 用同一版)。
  小幫手回報的版本資訊裡 Playwright 會顯示 1.60.0。
- Python 3.9 已在 2025-10 停止官方支援(不再有安全性更新);能用 3.10 以上的電腦還是建議用 3.10 以上。

**確認做完**(`rollout 後`):

- 「小幫手」頁顯示新版本號,說明那一行寫 3.9–3.14。
- 一台只有 Python 3.9 的電腦:`precheck.pyw` 第一列「Python 3.9 以上」通過;`install.pyw` 裝得起來;卡片上按「查」拿得到內容。
- 一台 3.10 以上的電腦重裝後:小視窗標題是新版本,按「查」照常。

**k8s · CI 側** — 照常重 build、部署,沒有要另外做的事。`event_bus.kind: rabbitmq` 的部署在 `rollout 後`看每個 API pod 的 log:

```
kubectl logs <api-pod> | grep "event_bus:"
```

- 每個 API pod 都要有一行 `event_bus: connected — exchange <event_bus.exchange,預設 rca_turn_events>, this pod's queue amq.gen-…`。
  為什麼:這條佇列是別的 pod 跑的 AI 回答送到這個 pod 上瀏覽器的唯一路。沒有這行的症狀:接在這個 pod 上的人要重新整理才看得到
  別的 pod 跑的回答(只剩一個 pod 時正常)。(部署過 `patch-b8134d72` 的看不到這行是正常的:那一版的這些行在 INFO,而這個 app
  沒有設定 logging,INFO 會被丟掉;這一版讓它們一定印出來。)
- 一直出現 `event_bus: cannot reach the broker — trying again in N s` → 這個 pod 從沒連上 RabbitMQ(網址、vhost、帳密、
  NetworkPolicy)。以前這種 pod 啟動時連一次失敗就永遠不再試,只在當下由 asyncio 印一次 `Task exception was never retrieved`;
  現在會每 1→30 秒重試一次,連上就恢復,不用重啟。想確認舊版是不是這個原因:在換版前的 pod log 找那一行(帶 `ConnectionError` 或
  aio_pika 的錯誤)。
- `event_bus: lost the broker — trying again in N s`:連上之後斷了,會自己重連。`event_bus: dropping frames on send` 之後接
  `event_bus: sending again — N frame(s) were dropped`:那段時間的即時事件沒送出(畫面靠資料庫補);一次斷線各一行,偶爾出現不用處理。

**行為改變,沒有開關**:

- 「請幫我查」卡片顯示「小幫手已送給 AI」,或使用者手動貼上答案送出後,若聊天裡還沒出現 AI 的回答(這一頁沒收到那一輪的即時事件),
  聊天會自己讀資料庫直到 AI 的回答存好,不用重新整理。這條路不會跳出「連線中斷,這裡可能少了一段」。
- 每一輪對話的開始與結束,API pod 會寫一行 `live: published <事件> key=… pod=… viewers_here=N`;收到別的 pod 的事件寫
  `live: from bus <事件> key=… origin=… pod=… viewers_here=N`;瀏覽器接上/離開串流寫 `live: viewer joined|left key=… pod=…`。
  只記事件種類、對話 key 與 pod,不記內容;一輪約幾行。用來追「誰跑的、誰收到、那裡有沒有人在看」。

**確認做完**(`rollout 後`):

- 每個 API pod 的 log 都有 `event_bus: connected`;`rabbitmqctl list_bindings -p <vhost> source_name destination_name | grep <exchange>`
  (vhost 是 `event_bus.url` 裡的那個,預設 `/`;exchange 預設 `rca_turn_events`)列出的佇列數不少於 API pod 數。
- 多個 pod 時:請 AI 查外面的東西、按「查」;卡片出現「小幫手已送給 AI」後**不重新整理**,幾秒內聊天出現送出的內容與 AI 的回答。

### 2026-10-14 · 3e00a83d · #943 小幫手遇到 Cloudflare 驗證會等人完成,封鎖頁直接說 {#pr-943}

**設定** — 無。

**資料** — 無。

**k8s · CI 側** — 後端沒有改,照常重 build、部署。**要做的是發布新版小幫手**(`rollout 後`,隨時):

1. 在 dev server 打包:`python3 scripts/pack_ai_workspace_helper.py --version <比目前發布的大>`,把 `dist/ai-workspace-helper/`
   的兩個檔換進 `server.ai_workspace_helper_dir`(不用重新部署)。為什麼:修正在小幫手那邊。沒做的症狀:Cloudflare 保護的網站
   (例如 GoodInfo)照舊一開就失敗(「the page answered 403」),分頁馬上關掉。
2. 第 1 步之後:使用者的小視窗顯示「有新版」,照「小幫手」頁重裝(更新只通知,plan D21)。沒重裝的症狀同上。
   和 #940(Python 3.9)同一版打包就好。

**行為改變,沒有開關**(plan D25):小幫手開網頁遇到 Cloudflare 的驗證頁(「Just a moment…」,回 403 帶 `cf-mitigated: challenge`,
或頁上有 Cloudflare 的驗證標記),不再當成失敗:把 Chrome 視窗叫到前面、卡片顯示「請在小幫手的 Chrome 視窗裡完成驗證」,最多等 5 分鐘,
驗證過了讀跳到的那一頁。Cloudflare 的封鎖頁(錯誤 1020 等,人也過不去)立刻回報「這個網站擋住了自動瀏覽(Cloudflare 封鎖),請自己開瀏覽器查,
把內容貼到卡片上」(只認 403;同樣樣式的 522 等「網站掛了」頁照一般錯誤處理)。其他不是驗證頁的錯誤狀態照舊失敗;回 429 的 Google「異常流量」頁現在也會等人完成驗證。

**確認做完**(`rollout 後`,重裝後):請 AI 查一個要看 GoodInfo 的問題、按「查」:小幫手的 Chrome 停在 Cloudflare 那頁並跳到前面,
卡片顯示「請在小幫手的 Chrome 視窗裡完成驗證」;完成驗證後,卡片拿到 GoodInfo 的內容。

### 2026-10-14 · 8a05ed63 · #932 管理者看得到 AI 用了哪些工具與 skill、誰用、在哪、失敗幾次、多慢 {#pr-932}

**設定** — 沒有新 key，不用改任何設定。行為改變，沒有開關（`docs/plan-tool-usage-stats.md`）：升級後 AI 的**每一次
工具呼叫都會被計數**——工具、來源（內建／第一方套件／第三方）、成功或失敗、耗時、是誰、在哪個場合（聊天、KB 聊天、
工作流程、排程、子代理、KB 子代理、背景工作）、哪個 App、哪個 item。**每一次 skill 被載入也會被計數**——AI 用
`read_skill` 讀到內容，或使用者在 skill 選單套用，都算一次；記 skill 名稱、來源（平台內建／App 內建／skill hub／
自己寫的）與同樣的誰、場合、App、item，沒有失敗與耗時。superuser 在 Diagnostics 頁的新分頁「使用統計」看得到
（同一頁上下兩區：工具與 Skill，各有橫條圖與表格；工具區可以勾選要顯示哪些、切換「每個 command／依套件」；
兩區都能下載原始資料 CSV）；其他人看不到這個分頁，`GET /api/admin/tool-usage`（`?kind=skill` 看 skill、
`?group=package` 依套件）與 `GET /api/admin/tool-usage.csv` 回 403。skill 的來源「item 內自建」指存在該 item
工作區、沒有來源標記的 skill，以及從 skill hub fork 出來的那份。
Diagnostics 頁的分頁條改成底線樣式（和分享面板同款），內容不變。

**資料** — 一張新表 `ToolUsageDay`（索引 `day`、`tool`、`kind`、`package`），不用做事，但要知道它的大小：每個行程（API 和每個
worker 各算一個，名稱是「主機名-pid」）每個被用過的工具或 skill 每天一列（同名但來源或套件不同的各算一列），所以上限是
「（工具的「名稱＋來源＋套件」數 ＋ skill 的「名稱＋來源」數）× 每天出現過的行程數 × 91 天」——重啟、
rollout、HPA 擴張可能會在當天多出新的行程名稱。API 與 worker 每 5 分鐘、以及正常停止時寫一次（worker 在排空完工作之後
才寫最後一次）；行程被直接殺掉（沒收到 SIGTERM）會掉最後不到 5 分鐘的計數。**超過 90 天的列每天自動永久刪除**（依 `day` 索引，不掃
全表）。`WorkflowRun` 多一個 `from_schedule` 欄位（有預設值，舊的 run 讀成 `false`），不用回填；升級前就開始的 run
一律算「工作流程」。升級後，item 的排程與 profile `triggers.json` 宣告的排程都算「排程」。skill hub 的「使用 N 次」
計數器改用同樣的「主機名-pid」當寫入者（原本用 `HOSTNAME`，同一台 VM 上多個行程會共用一列、互相蓋掉）：升級後寫的是
新的列，總數是所有列相加，舊列照算，面板上的數字不會跳。

**k8s · CI 側** — 沒有新的 manifest、env、probe 或 JobType。要知道的一點：worker 的最後一次寫入排在排空工作之後，
所以排空要在各 worker 的 `terminationGracePeriodSeconds`（`kubernetes/base/workers.yaml`：多數 60 秒，有的 120、900 秒）內做完；超過就被 SIGKILL，
即使收到了 SIGTERM，也會掉最後不到 5 分鐘加上排空期間的計數。只影響統計，工作本身照原本的重派機制。

**確認做完**（`rollout 後`）

- 用 superuser 開 Diagnostics →「使用統計」：在任一 App 聊天裡讓 AI 用過工具，約 5 分鐘內出現該工具與次數；點工具
  看得到人、場合、item。
- 同一頁切到「Skill」：在聊天裡套用一個 skill 送出，約 5 分鐘內出現那個 skill、它的來源與次數。
- 非 superuser 開 Diagnostics：沒有「使用統計」分頁。
- 沒部署到這一版的症狀：Diagnostics 沒有「使用統計」分頁；`GET /api/admin/tool-usage` 是 404。

### 2026-10-15 · 254ffaf8 · #945 WUI 頁面可以問 subagent，工具與 subagent 都能「等結果」或「起成工作」 {#pr-945}

**設定** — 兩個新 key，都有預設值，不設也能開機（`docs/configuration.md`「頁面同時能跑幾件工作、每件最多多久」）：

- `server.wui_page_job_limit`（預設 `4`）：一個 item 同時進行中的頁面工作上限。超過的那一件被拒（429，訊息寫出
  數字），不排隊。
- `server.wui_page_job_timeout_sec`（預設 `3600`）：一件頁面工作的總時間。工具工作的命令拿它當期限，取代沙盒的
  一分鐘；過了期限再加 60 秒還顯示進行中的紀錄，會被當成「跑它的 pod 已經不在了」，在下一次有人讀它、或這個 item 再開工作時標成失敗。

**行為改變，沒有開關**：頁面多了 `callAgent` / `startAgent` / `startTool` 三個動詞（`callTool`、`startRun` 不變）。
AI 讀 `wui` skill 時會看到「這個 item 能讓頁面問的 subagent」清單與「要馬上拿結果用 `call…`、可能跑久用 `start…`」
的規則，所以**升級後 AI 寫的新頁面可能會叫 subagent**——每叫一次就是一個 LLM turn，算在 item 擁有者頭上
（跟頁面按 `startRun` 一樣）；舊頁面不受影響。subagent 在頁面工作裡的工具呼叫，在「使用統計」記成新的場合「頁面」(算在點的人頭上)。每件頁面工作會在 item 的對話清單多一筆（標題「頁面：subagent X」/
「頁面：工具 X」）；跟頁面的 `startRun` 一樣，對話還在，那筆紀錄就留著（`keep_last_runs` 不會清掉被對話指著的紀錄），要清就刪那個對話。

**資料** — 沒有。`WorkflowRun` 多一個選填欄位 `page_job`（沒有版本、舊紀錄讀成空），不用回填。

**k8s · CI 側** — 沒有新的 manifest、env、probe 或 JobType；照常重 build、部署。頁面工作在**接到請求的那顆 API pod**
上跑（跟 `startRun` 一樣），不需要 worker。

**確認做完**（`rollout 後`）：

- 在一個有 `.agent/<名稱>/AGENT.md` 的 item，請 AI 做一個頁面「按一下就問那個 subagent」，打開頁面按下去：
  頁面顯示 subagent 的回答，對話清單多一筆「頁面：subagent <名稱>」，點進去看得到問題與回答。沒部署到這一版的症狀：
  AI 不會寫出 `callAgent`（舊的 `wui` skill 沒提過它）；硬寫進去的話，頁面錯誤面板寫
  `workspace.callAgent is not a function`（字樣依瀏覽器而定）。
- 同一個頁面連按五次會跑很久的 `startAgent`：第五次被拒，訊息寫「already has 4 page jobs running」。沒部署到這一版
  的症狀同上一條（`workspace.startAgent is not a function`）；部署了但設定值沒生效的症狀是數字不是你設的那個。

### 2026-10-15 · 462774ef · #951 使用統計在 Postgres 上不再 500 {#pr-951}

**設定** — 無。

**資料** — 無。之前的使用次數都已經存好(寫入從沒受影響),部署後就看得到。

**k8s · CI 側** — 照常重 build、部署。

**行為改變,沒有開關**:Diagnostics 的「使用統計」(#932)在 Postgres 上,表格、明細、下載 CSV 都回 500
(`invalid input syntax for type numeric`,日期字串被當成數字比大小);每天清理 90 天前的資料也一直失敗,只記一行
`tool usage: prune failed`。現在三者都正常;清理只刪過期的日子,時鐘比較慢的 pod 不會刪到別的 pod 寫的新資料。

**確認做完**(`rollout 後`):以 superuser 打開「使用統計」:表格出得來、點一列看得到明細、下載得到 CSV;隔天 API pod 的 log
沒有 `tool usage: prune failed`。

### 2026-10-15 · 8bf7ffa4 · #954 「請幫我查」:AI 的搜尋限 10 個詞 / 40 字 {#pr-954}

**設定** — 無。

**資料** — 無。

**k8s · CI 側** — 只改後端,照常重 build、部署。小幫手不用重新打包。

**行為改變,沒有開關**(plan-outside-lookup D12):AI 送出的搜尋(`ask_outside(query=…)`)超過 10 個詞,或中日韓文字超過 40 個字,
會被退回請 AI 精簡成關鍵字再送(不截斷)。人在卡片上自己改查詢不受限。

**確認做完**(`rollout 後`):請 AI 查一個要搜尋的問題,「請幫我查」卡片上的查詢是幾個關鍵字,不是一整句話。

### 2026-10-15 · 73f7c73d · #957 「請幫我查」:搜尋的關鍵字由人自己填,AI 只給建議 {#pr-957}

**設定** — 無。

**資料** — 無。

**k8s · CI 側** — 前後端都改,照常重 build、部署。小幫手不用重新打包。`rollout 後`請使用者把開著的分頁重新整理:部署前就載入的舊頁面,卡片還是把 AI 的查詢預先填好,後端分不出那是人打的還是預填的(只擋空白)。

**行為改變,沒有開關**(plan-outside-lookup D13):「請幫我查」的搜尋卡片,搜尋框一開始是空的;AI 的查詢顯示在上方「AI 建議的關鍵字」,
旁邊有「複製建議」。框是空的時按 Google 等目的地或「查」不會送出,會說「先在搜尋框輸入或貼上關鍵字」。後端同樣把關:交給小幫手的搜尋
一定要帶關鍵字,沒有就拒絕,不再改用 AI 的原文。新版卡片上,送到搜尋引擎的每個字都是人自己放進框裡的。開網址的卡片不變。

**確認做完**(`rollout 後`):請 AI 查一個要搜尋的問題:卡片上搜尋框是空的、上方有 AI 建議的關鍵字;框空著按「查」會提示要先填;
按「複製建議」、貼進框、再按「查」,搜尋用的就是框裡的字。

### 2026-10-15 · e0c1a6f9 · #928 superuser 在網頁上改模型設定：草稿、套用、版本、回復 {#pr-928}

**設定** — 沒有新 key，沒有要做的事。**行為改變，沒有開關**：

- 新增只有 superuser 看得到的「模型設定」頁（`/api/admin/model-settings`，其他人一律 404）。頁面改的是
  preset、每個 App 的 `app.json`、profile、平台自己的模型選擇（完整清單見 `docs/configuration.md` §1 第四層）；改動存在資料庫，**蓋過** `config.yaml` / `app.json`。
  沒有人按過「套用」時，每個行程跑的就是 `config.yaml` —— 和這一版之前一模一樣。
- **頁面改過的值，之後在 `config.yaml` 再改不會生效**（頁面的值贏）；要讓 `config.yaml` 的值回來，在頁面上把那個值
  「重設」、儲存草稿，再套用。頁面沒碰過的值，`config.yaml` 照舊說了算（照舊要重啟）。
  為什麼：頁面只存跟預設不同的部分（JSON Merge Patch），預設仍是部署帶的檔案。
- 套用後，API 與每個 worker 在**一秒內**改用新設定，不用重啟：每個行程每秒最多讀一次「目前版本」（一筆小資料），
  版本變了才重建；讀不到資料庫或新版本建不起來，就繼續用上一個好的版本並記 log
  （`model settings: could not read the version` / `does not build`）。已經開始的一次模型呼叫用舊設定跑完；之後的每次呼叫都用新的。一個進行中的 agent 回合（聊天、wiki 維護的一輪）保留它開始時的模型，但回合裡的重試（等 rate limit、修壞掉的 tool call、超出 context 縮短）會重讀端點與備援鏈，所以可能換到新的端點；一個正在跑的 job 下一次呼叫或下一輪就換，所以同一個 job 可能前後用到兩版。
- 頁面**不收**只在開機時讀的值：其他 config key、角色的開／關（例如把 `health.judge_llm` 從 null 改成某個 preset）、
  `infer_modules` 的 `enhancements` / `reasoning_effort` / `parallelism` / `collection`、App 的 `resources` / `slug`
  —— 套用時直接拒絕並說「去改 config.yaml」，不存一個重啟前不生效的值。同樣拒絕：沒有出貨的 App 或 profile
  （頁面只能改，不能新增；profile 是 App 裡的資料夾）、`apps` / `profiles` 底下的 `null`、config 部分裡的 `${…}`
  （頁面的文字照字面使用，不讀伺服器的環境變數；App 文字裡的 `${` 就是字）、
  用途清單（例如 `kb_chat`）裡開機會拒絕的條目，以及會把 `config.yaml` 的金鑰送到別的端點的改動（端點＝模型名稱的提供者、`base_url`、模型名稱裡帶的網址；同一個提供者換模型照常可以；
  preset、角色、用途條目都算；要換端點，到 API 金鑰分頁替新端點設一把金鑰），
  以及指向別的檔案的 `prompt_file`（只收 `pkg:…` 或 `config.yaml` 本來就寫過的值——其他路徑會把伺服器上的檔案讀進
  聊天的 system prompt）。
- **金鑰保護只認 `config.yaml` 寫出來的金鑰**（`rollout 前` 決定）：preset 沒寫 `api_key`、靠伺服器環境變數
  （例如 `OPENAI_API_KEY`）的，superuser 在頁面改它的 `base_url` 時，那把環境變數金鑰會跟著送到新位址，頁面擋不住
  （分不出環境變數裡哪個是金鑰）。要它也受保護：rollout 前在 `config.yaml` 寫明 `llm.api_key: ${OPENAI_API_KEY}`。
  不做的症狀：沒有——直到有人把這種 preset 指到別的位址。
- 頁面上設定或清除的 API key **按下套用才生效**：在那之前，連新起來的 pod 也照舊用上一次套用的 key；
  「回復」只帶回那一版的值，金鑰維持目前生效的，還沒套用的金鑰改動繼續等。
- **開機時印出的設定（config dump）多遮了一些值**：每個 preset 的 `env` 值、任何大小寫的 `*_token`，以及 `event_bus.url`（amqp 網址裡帶帳密，和早就遮的 `message_queue.rabbitmq.url` 同一類），
  現在都印成 `"*** set (N chars) ***"`（遮罩加上引號，讓整份 dump 是合法的 YAML，可以直接貼進模型設定頁）；用途清單也改照 `config.yaml` 的寫法印在 `agents.kb_chat` 等底下，不再是 `agents.sub_agents`——在 log 裡找 `sub_agents` 的，改找 `kb_chat`。為什麼：頁面和開機 dump 用同一個判斷哪些是秘密的規則（M7），
  token 常放在 env 裡、名字又認不出來。症狀：升級後在開機 log 裡找 preset 的 env 值，看到的是遮罩。
- 診斷頁的模型檢查（`/health/checks`）照舊在開機時建好，套用後要重啟才會檢查新模型；它是診斷，不在對話的路徑上。
- **`kb.quality_judge` 開始生效**：以前 loader 檢查了這個值卻沒建出來，文件品質評分永遠用 `kb.retrieval_llm`。
  升級後，`config.yaml` 裡設了 `kb.quality_judge` 的部署，評分改用它指的模型（成本與結果可能跟著變）。
  沒設的部署不變。不想換：rollout 前把它從 `config.yaml` 拿掉。
- **workflow id 只能是一般名稱**（英數字、`-`、`_`）：id 就是路徑（`workflows/<id>/run.py`），
  開機會拒絕其他寫法（例如 `daily.v2`、`../x`），`workflow check` 與 `workflow new` 用同一條規則先擋。
  出貨的 App 都符合；自己寫的 profile 在 rollout 前跑 `uv run python -m workspace_app.workflow check`，
  症狀是開機失敗並說 `workflow id '…' must be a plain name`。

**資料** — 新增五個 specstar model（`_SettingsDraft` / `_SettingsVersion` / `_SettingsCurrent` / `_SettingsKey` /
`_SettingsAppliedKey`），
在 `spec.apply` 之後註冊（沒有 CRUD 路由）；沒有要回填、沒有要打的 migrate。**頁面上輸入的 API key 以明碼存在資料庫**
（和既有的 Private 環境變數一樣），只有 superuser 能寫、任何路由都讀不回來，歷史只記「哪個 key 改了」。

**k8s · CI 側** — 沒有新的 manifest、env、probe 或 JobType；照常重 build、照常部署，**API 與所有 worker 一起換**：

- `blob-gc` worker 以 API 的組合建起（`__main__.build_app`），兩邊都註冊這五個 model。滾動更新途中，新的 API
  問到舊的 `blob-gc` worker 時，worker 會拒絕那一輪（`blob-gc` job FAILED，log 列出這五個 model 名稱）——這是
  `_check_registry` 該做的事，worker 換完就好；舊的 worker 不會刪任何東西。
- 還沒換的 worker 不會跟著頁面的套用走（它跑的是開機時的 `config.yaml`）。全部換完之前不要套用。

**確認做完**（`rollout 後`）：

- superuser：`curl -s -o /dev/null -w '%{http_code}' -b '<cookie>' '<網址>/api/admin/model-settings'` 回 200；一般使用者回 404。
- 在頁面上把一個 KB 聊天用的 preset 換成另一個模型、套用：一秒後
  `curl -s -b '<cookie>' '<網址>/api/kb/agent'` 的 `model` 欄位是新模型，不用重啟任何 pod
  （聊天畫面的模型選單只列名稱，不列模型，看不出差別）。再按「回復」到前一版，`model` 回到原本的模型。沒部署到這一版的症狀：`/api/admin/model-settings` 回 404 給 superuser。

### 2026-10-16 · 6a7c27ac · #959 skill 頁「安裝到 workspace…」清單先列出、每列再各自檢查 {#pr-959}

**設定** — 無。

**資料** — 無。

**k8s · CI 側** — 前後端都改,照常重 build、部署。`rollout 後`請使用者把開著的 skill 頁重新整理:部署前載入的舊頁面讀不到
每列的狀態,清單上**每一列都選不了**(圓鈕是灰的、旁邊沒有任何說明),重新整理就好。

滾動更新途中,新頁面若打到還沒更新的 API pod,那一列會顯示「現在讀不到,安裝時會再檢查」(舊 pod 沒有逐列檢查的路由);仍然
可以選、可以安裝(安裝時後端照樣檢查),rollout 完成後重新整理就正常。

**行為改變,沒有開關**(plan-skill-install-picker D1、D3–D6):清單只問資料庫,不再等每個 workspace 的 `.skill/` 都讀完才出現,
所以幾乎立即出現;以前一個忙碌的沙盒就能卡住整張清單。每一列接著各自檢查,先顯示「檢查中…」,再顯示「可以安裝」「已經裝了」
「已有同名的 skill(誰的)」「已有同名的資料夾」或「現在讀不到,安裝時會再檢查」;同時最多 4 列在查,忙碌的沙盒不會卡住整張清單(但同時很忙的列有 4 個以上時,排在後面的列也要等)。檢查中的列可以
直接選、直接安裝。新增唯讀路由 `GET /a/{slug}/items/{item_id}/skills/install-state`(權限同安裝)。

**確認做完**(`rollout 後`):打開任一 skill 頁 →「安裝到 workspace…」:清單和打開 item 列表差不多快,每一列很快從「檢查中…」
變成各自的狀態;已裝過的 workspace 標「已經裝了」且不能選。

### 2026-10-16 · 727b6ac0 · #963 問外部AI(`ask_ext_ai`),以及小幫手的按鈕和自己查用同一個字 {#pr-963}

**設定** — 必要的:無。選配(`rollout 後`,而且要等下面的打包發布了):`server.ext_ai_enabled: true` 讓聊天裡的 AI
能「問外部AI」(預設關,見 [設定](configuration.md))。為什麼要等:大家的小幫手裡還沒有公司的網站檔時打開它,
每張卡片都只能手動問。

**資料** — 無。小幫手報到多記一個 `ext_ai` 欄位(有預設值,舊資料照讀),工作種類多一種 `ask_ext_ai`。

**k8s · CI 側** — 前後端都改,照常重 build、部署。**只有要用問外部AI 時**,在打開上面的開關**之前**重新打包小幫手:
1. 複製 `ai-workspace-helper/ext_ai_site.template.py` 成 `ext_ai_site.py`、填 `URL`,用
   `python -m ai_workspace_helper try-ext-ai --site ext_ai_site.py "問題"` 在自己電腦上對真的網頁試過——因為那個網頁
   長什麼樣只有公司知道,範本是猜的。
2. `python3 scripts/pack_ai_workspace_helper.py --version <新版> --ext-ai-site ext_ai_site.py`,放進
   `server.ai_workspace_helper_dir`,大家重裝(步驟在 [小幫手](ai-workspace-helper.md) 的「讓 AI 能問公司的網頁 AI」)。

跳過的後果:開關打開了,小幫手在線時卡片說「你的小幫手沒有設定外部AI,請自己去問…」,離線時說「小幫手未連線」——
都只能手動問。

**行為改變,沒有開關**(plan-ext-ai D8,`rollout 後` 生效):「請幫我查」卡片在小幫手連線時,按鈕不再寫「查」/「重查」,
而是和自己查一樣的字——搜尋是「{目的地} search」(有 Google 就是 Google,否則部署設定的第一個目的地;讀不到設定時寫
「搜尋」),開網址是「開啟這個網址」,失敗後是「再 Google search 一次」/「再開一次」;自己查的按鈕多一個 ↗。教過使用者
「按查」的說明要跟著改(`rollout 後`),不改的後果:使用者照說明找「查」找不到。

**確認做完**(`rollout 後`):有小幫手的人開一張要搜尋的卡片,按鈕寫「Google search」;有開問外部AI 時,請 AI 問一個
需要別人意見的問題,卡片標題是「問外部AI」、問題可以改,按下去之後顯示已等幾秒,回答回來存在 `lookups/`,AI 說明
這是外部AI 的說法。

### 2026-10-16 · 0fcbfc8f · #962 容量規劃：用量紀錄，與 superuser 的容量頁 {#pr-962}

**設定** — 新的 `capacity:` 區塊（每個 key 見 [configuration.md §15](configuration.md#15-capacity容量規劃)）。
**預設就開、行為會變**：

- `capacity.record: true`：每個 API 與 worker 行程開始在 **stdout** 寫用量紀錄——每 5 分鐘、每個行程裡每人 × App ×
  工作種類一行 JSON（`event.dataset: workspace.usage`），每個對話回合、每次 job 結束各一行；開著的頁面就算沒動作，
  它的即時連線也每 5 分鐘記一行；blob-gc worker 每輪磁碟對帳（`resources.disk_reconcile_interval_sec`，預設 6 小時）
  每個 item、每個知識庫 collection 各寫一行。`kind: local` 開隔離的 API pod 還會每 60 秒讀自己沙盒的 cgroup、寫
  `sandbox` 行。量的估算方式在 [capacity.md §1](capacity.md)。為什麼：容量頁要算「每人在每個地方用了多少」，
  平台不存，交給你們的 ES。不要它：rollout 前設 `capacity.record: false`（連帶不送 LLM 標籤；sandbox-host 的沙盒
  紀錄要另外設 `SANDBOX_HOST_USAGE_SAMPLE_S=0`）。
- 開著記錄時，每個行程多一條寫出用的 thread（`usage-writer`；worker 再多一條每 5 分鐘寫出的 thread）；每個請求
  多一點計數（`scripts/bench_usage_middleware.py` 量得出你們機器上的數字）；路由自己沒問使用者是誰的 `/api` 請求
  （例如自動 CRUD）在回應之後會多呼叫一次你們的 `get_user_id`（靜態檔、沒有路由接的網址、Kubernetes 探針
  不呼叫——探針記成 `system` 的 `probe:` 列，每個 API pod 每個時段、每條探針路由一列：repo 附的 manifest 探
  `/api/readyz` 和 `/openapi.json` 兩條）；關機時先把
  已記的寫出去（有時間上限）。
- `capacity.llm_tags: true`：平台的每次 LLM 呼叫多帶 `x-litellm-tags`（`ws`、`ws.user:…`、有 App 時 `ws.app:…`、
  `ws.purpose:…`、`ws.call:…`）。**rollout 前**查三件事，任何一件成立就先設 `capacity.llm_tags: false`：
  1. LiteLLM proxy 設了 `general_settings.reject_clientside_metadata_tags: true`——帶標籤的請求一律 400；
  2. LiteLLM 開了 tag routing（`router_settings.enable_tag_filtering`）又沒有 `default` pool——對不到 deployment
     的標籤會被拒；
  3. 模型不是經由 LiteLLM、而是直接呼叫外部供應商——標籤裡的使用者 id 會送到外部。

  為什麼：標籤讓 ④ 知道 GPU 的負載是誰的。漏查的症狀：1、2 是升級後**所有 AI 呼叫失敗**；3 是使用者 id 外流。
  LiteLLM 的每日標籤彙總表會多出「人數 + App 數 + 用途數 + 最多 7 個」標籤（`ws`、`ws.call:` 的四種、
  `ws.user:system`、`ws.user:unknown`；每個標籤 × 日期 × key × 模型……一列；不帶 item）。
- 沒有開關的行為：sweeper 排的 job（叢集重算、磁碟對帳……）記在部署的 `get_user_id` 在請求之外回答的人身上
  （通常是 `server.default_user`），這個人在容量頁算一個人（N 多 1，也算進「至少 10 人」）。只有沒有建立者的
  job 記成 `system`。不用做什麼；看到這個使用者出現在名單上，就是這個原因。
- `capacity.timezone`（**rollout 前**建議設成你們的時區，例如 `Asia/Taipei`）：「一天」從哪裡切。空 = UTC 午夜，
  台灣的一天會被切在早上八點。
- `capacity.step_s`（**rollout 前**，有改它的話）要整除一天：一天要切成整數個時段，「每天的尖峰」和跨日的試算才對得
  齊——不整除的話 API 開機就擋下、起不來。
- 四個資料來源（`capacity.usage_records` / `resource_metrics` / `gpu_metrics` / `llm_requests`）是 opt-in：沒設就是
  沒接上，容量頁說缺什麼。怎麼實作見 [capacity.md §4](capacity.md)。

**資料** — 沒有新的 model、沒有要回填的東西；分析算完只留在記憶體（10 分鐘）。

**k8s · CI 側**

- **收集器**（**rollout 前**）：把 `event.dataset == "workspace.usage"` 的行送到自己的 index（例如
  `workspace-usage-*`），並套 [capacity.md §1](capacity.md) 的 index template。為什麼：容量頁讀的是這個 index；
  沒分出來的話，這些行混在一般 log 裡，① 的查詢找不到——症狀是容量頁每個要 ① 的視圖都寫「已累積 0 天」（只有
  時程那格在開始記錄的頭 30 天本來就是 0，它會另外說明）。
- **sandbox-host 要換新映像**才會量沙盒：它每 `SANDBOX_HOST_USAGE_SAMPLE_S` 秒（預設 60；`0` = 不量）讀每個沙盒的
  cgroup、每 `SANDBOX_HOST_USAGE_WINDOW_S` 秒（預設 300）寫一行 `sandbox`。窗口要整除 3600（不整除的值，包括 `0`，
  起不來），而且要整除 `capacity.step_s` 或是它的整數倍，90 天期間的時段（預設 900 秒）也一樣——預設 `step_s: 300`
  下只有 300 的因數（例如 60、100、150、300）和 900、1800、3600 可以（其他的 `capacity check` 會報錯）。沒換的症狀：容量頁沒有沙盒的 CPU、記憶體兩條線，「變慢的門檻」
  沒有 (d)。app 與 sandbox-host 誰先換都可以：舊的 host 不認得建立時多送的 `labels`，照樣建；
  舊的 app 不送，沙盒照量但記成 `unknown`。
- **blob-gc 與 chat-video worker 的 env**（**接上資料來源前**）：這兩種 worker 開機時也會建構你們的資料來源 class
  （它們組出 API 的整套 model 註冊）。class 建構時要的 env 或憑證，`kubernetes/base/workers.yaml` 的
  `rca-worker-blob-gc` 和 `rca-worker-chat-video` 也要給（和 `rca-app` 一樣加在它們的 `env` / `envFrom`；例如
  `kubectl -n <ns> set env deployment/rca-worker-blob-gc deployment/rca-worker-chat-video --from=secret/<來源的 secret>`）。為什麼：
  沒有它們，建構就失敗。漏了的症狀：這兩種 worker 起不來（CrashLoopBackOff）。
- **API pod 的記憶體上限**（**接上資料來源前**）：superuser 每打開一個期間，API pod 就多佔一份分析——約 4 bytes ×
  時段數（28 天約 8,352）× 每條線花到的人數加總，加上每讀一列約 45–60 bytes，再加每條線每個 App、每種用途 8 bytes ×
  時段數；1,000 人、每人平均在 8 條線約
  270 MB，再加讀到的列（`max_rows` 的 500 萬列約 300 MB）；最多三個期間同時留著；算的時候分析自己的暫存再多約
  一到兩成，來源若把整個查詢結果做成 list 回傳還要加上那一份（細節見 [capacity.md §6](capacity.md)）。repo 附的 `kubernetes/base/deployment.yaml` 給 `rca-app` 的 `resources.limits.memory`
  是 `1Gi`：照你們的人數估一份、留出空間，把它調高（改 manifest，或
  `kubectl -n <ns> set resources deployment/rca-app -c rca-app --limits=memory=<新上限>`），或把 `capacity.max_rows` 調低。為什麼：分析算在 API pod 上，
  同一顆 pod 也在服務所有人。漏了的症狀：打開容量頁（尤其是 90 天）時，那顆 API pod 被 OOMKilled。
- 前端：容量頁的程式和其他頁一樣在主程式裡；ECharts 是只在打開 `/capacity` 才下載的 chunk（壓縮前約 540 KB、
  gzip 約 181 KB），其他頁不會下載它。

**確認做完**（`rollout 後`）：

- 任一 API pod：`kubectl logs <pod> | grep -m3 '"workspace.usage"'`——打開任何頁面後最多 5 分鐘（加 0.1 秒）內出現
  `"kind":"work"` 的行；沒有的話看 `capacity.record`。
- sandbox-host pod 開機 log 有 `→ usage: sample every 60s (0 = off), window 300s`，有沙盒在跑時每 5 分鐘有
  `"kind":"sandbox"` 的行。
- LiteLLM 的 spend log 裡，這個平台的請求 `request_tags` 帶 `ws.user:…`；AI 呼叫沒有因此變成 400。
- superuser：`curl -s -o /dev/null -w '%{http_code}' -b '<cookie>' '<網址>/api/admin/capacity?days=7'` 回 200；一般使用者回 403。
- 接上資料來源後：`uv run python -m workspace_app.capacity check --hours 24` 沒有 error（exit 0）。

### 2026-10-16 · ff67c627 · #967 單一 item 可以調到部署的 `per_app.max`,不再只能比預設小 {#pr-967}

**設定** — 必要的:無。要先看一眼的(`rollout 前`):`resources.per_app.max` 的 `cpu` / `memory`。為什麼:它以前只在開機時
檢查 App 的值有沒有超過;升級後它也是**一個 item 能調到多大**。設得比你願意給單一 item 的還大,使用者就調得到那麼大
(仍受個人額度夾住)。沒設 `max` 的維度行為不變:item 只能調到 App 的值以下。**設了 `max` 的維度,一併設一個具體的 `default`**(不是 `"max"`/`"0"`——那也是「沒人調的 item 不設限」):
沒設的話,沒人調過的 item 跑的是 sandbox 後端自己的預設(http 主機是 `SANDBOX_HOST_CPU_CORES` / `SANDBOX_HOST_MEMORY_MAX`,
本機隔離是 `sandbox.isolation.*`),可能比 `max`
大——面板這時不寫「這個 App 最多 X」(寫了會跟生效值矛盾),而有人把它設成比 `max` 大的值就會被夾到 `max`,比不設還小。

**資料** — 無。item 上存的大小欄位不變。

**k8s · CI 側** — 前後端都改,照常重 build、部署;sandbox-host 不用動。

**行為改變,沒有開關**([plan-item-size-ceiling.md](plan-item-size-ceiling.md) D1–D3):有設 `per_app.max` 的部署,item 的天花板從
「App 的值」(沒在 app.json 宣告時就是 `per_app.default`)變成 `per_app.max`。例:`default` 1 核 / `512M`、`max` 4 核 / `4G`,
以前把 item 調成 2 核 / 2G 實際只拿到 1 核 / 512M,升級後就拿到 2 核 / 2G。**先前已經把 item 調得比 App 的值大的人,下一次開
環境就會真的拿到那個大小**(以前被夾回 App 的值)——個人額度照舊會擋總量。**反方向也有**:設了 `max` 卻沒有 App 的值
(沒設 `per_app.default`、app.json 也沒宣告)的維度,以前 App 這一層完全不夾(只有個人額度),升級後超過 `max` 的會被夾回 `max`——下一次開
環境就變小。滾動更新途中新舊 API pod 並存時,同一個 item 由哪一顆 pod 開的環境就照哪一顆的規則,rollout 完成後一致。
rollout 時**已經在跑**的環境:cgroup 還是開的時候的大小,但它在額度帳上的那一列,下一次被使用或喚醒時就改按新的大小記
(「我的資源」照那一列顯示),直到環境被關掉或回收、重開後兩邊才一致——這段時間調大的會顯示得比實際占用多,被夾回 `max` 的
會顯示得比實際少。環境面板在 CPU、記憶體欄位下多一行
「這個 App 最多 X」。app.json 的 `resources` 從「item 最多吃多少」變成「預設吃多少」(目前內建 App 都沒有宣告)。

**確認做完**(`rollout 後`):在一個有設 `per_app.max` 的 App 的 item 打開「環境」面板,CPU、記憶體欄位下寫著「這個 App 最多
X」(X 是 `max`);把它調到預設與 `max` 之間的值、存檔、開環境,面板的生效值就是調的值,沒有「受這個 App 的上限限制」。

### 2026-10-16 · 5d1e49ea · #955 工具很多的 item：模型拿到工具目錄，完整 schema 用到才送 {#pr-955}

**設定** — 無。沒有新旋鈕,也沒有要改的 key。

**資料** — 不動。

**k8s · CI 側** — 照常重 build、部署。manifest 沒改。

**行為改變,沒有開關**:一輪送給模型的工具清單裡,**套件 command 只佔一行**——名字 +
description 的第一句(上限 100 字元)、**沒有參數 schema**。模型要用哪個就直接呼叫它,
系統回完整描述 + 真的 schema,照著再呼叫一次就執行;模型也可以先 `load_tool` 問用法。
載入只在那一輪有效。內建工具(`exec`、`read_file` 這些)不受影響,照舊帶完整 schema。
同時,system prompt 裡那份「每個工具的名字 + 描述 + 完整 JSON schema」的複本**整段移除**,
換成一段固定長度的說明。

為什麼要動:這兩份清單以前每輪都送,所以工具一多,光工具清單就能把窗口吃掉——有部署量到
**414,115 字元**的 system prompt。超出窗口時,會拒絕的 endpoint 回 400(我們讀出上限、縮
歷史重送),**不會拒絕的 endpoint 直接砍掉請求前段**,而前段正是你的 `system_prompt`:
模型照樣流暢回答,只是沒看到你的指令。量到的差別(5 個套件、14 個 command):19,884 tok → **1,048 tok**(目錄 710 +
`load_tool` 自己 120 + 那段固定說明 218);每個目錄條目約 51 tok。14 個內建工具不受影響、
照舊帶完整 schema,把它們算進去的話整輪工具清單是 33,746 → **5,586 tok**。

**代價**:一輪裡第一次用到某個 command 會多一次 round-trip(載入 → 再呼叫)。這會吃掉
`runner.max_turns`(預設 `10`)的額度:一輪用到 N 個不同的 command,從前要 N+1 步,現在
最多要 2N+1 步,所以「一輪裡最多用幾個不同的套件 command」從 ~9 掉到 ~4;超過的那一輪
會收到「已達步數上限」而不是答案。模型被告知可以用一次 `load_tool` 載好幾個(那樣是
N+2 步),但**如果你們的 item 常常一輪用到四個以上不同的 command,把 `runner.max_turns`
調高**(`docs/configuration.md` §3 的設定表與 §10 的 yaml 都有這個 key)是這條的出口。

**確認做完**(`rollout 後`):在一個工具很多的 item 送一句話,然後看那一輪的 LLM 呼叫記錄——
路徑從 pod 自己的 `config.resolved.yaml` 讀 `observability.llm_log.dir`(開機寫在 config.yaml
旁邊、0600),**不要照 repo 的預設值**,你們的 WORKDIR 不一定一樣:

```
printenv WORKSPACE_APP_CONFIG            # 沒設就是 cwd 的 ./config.yaml
grep -n -A3 "llm_log" <config 所在目錄>/config.resolved.yaml
tail -5 <上面讀到的 dir>/$(date +%F)/index.jsonl   # 每通呼叫一行,有 seq / ts / file
```

**要看那一輪的第一通呼叫**,不是最新的一筆:同一輪在載入之後的每一通都會帶著已載入
command 的完整 schema——那正是這個功能在做的事。從 `index.jsonl` 認出你那一輪的幾行
(看 `ts`),開 `seq` **最小**那一行的 `file`。

⚠️ 不要用檔名猜:`0001-…` 不是「那一輪的第一通」,`seq` 是**每個 process** 從 0 開始的
(pod 重啟後同一天會有兩個 `0001-`,跨午夜的那天可能根本沒有)。也不要用
`ls -t … | head -1`:`index.jsonl` 寫在 record 之後,mtime 可能更新,而它沒有 `request`。

那一筆裡:`request.messages[0].content` 就是 system prompt,字元數會掉**一到兩個數量級**
(本機同一組工具量到的是 83,180 → 874 字元;你們的絕對值取決於自己的工具數與描述長度);
`request.tools` 裡的套件 command 只有名字 + 一行描述 + `[套件名]`、`properties` 是空的。
⚠️ 那些記錄裡 `api_key` 是明文(它設計成可重播),貼出來前先拿掉。

**漏做的症狀** — 沒有「漏做」:這是單向的縮減,不需要運營方動手。但如果某個 item 的流程
原本靠「模型一開始就看得到所有 schema」,它會變成每輪多一次載入;那是預期的代價,不是故障。

### 2026-10-16 · 32d97a22 · #913 Workflow 移出聊天：每個 node 只看它引用的東西，執行在 workspace 的 Workflows 側欄 {#pr-913}

**設定** — 沒有新 key，沒有要做的事。**行為改變，沒有開關**：

- **啟動 workflow 不再接受 `chat_id`**（`POST /a/{slug}/items/{item_id}/run?chat_id=…` 回 **400**，訊息寫明原因，
  而且整個呼叫什麼都不做：不寫上傳的檔案、不啟動 run）。以前帶 `chat_id` 會讓 run 接管那個既有聊天（#343）；
  現在從網頁或 API 啟動的 run 都開一個自己的對話，聊天不會被接管（`docs/plan-workflow-out-of-chat.md` D3）。
  排程照舊：同一個排程的執行共用那個排程的一個對話（一次一個），每則訊息標著是哪個執行的。
  **rollout 前**：如果你們有自己的腳本或外部系統會帶 `chat_id` 呼叫這支，把參數拿掉。為什麼：它現在會被明確拒絕，
  而不是默默忽略。沒做的症狀：那支腳本每次都拿到 400，訊息裡寫著 `chat_id is no longer accepted`。
  不帶 `chat_id` 的呼叫（包含 #197 的外部觸發、上傳輸入檔一起送的那種）完全不受影響。
- **workflow 的 agent node 不再讀它所在對話的歷史**。node 只看得到自己的 prompt 裡明寫的東西（引用的上游 `outputs`、
  檔案、`input.json`）；以前它會讀整串對話，包括被接管前的聊天、前面每個 step 的回覆、同一個排程對話裡之前的 run。
  出貨的 workflow 都已確認不依賴這件事（計畫 P1）。**rollout 前**：檢查**自訂的 workflow**（workspace 的
  `.workflows/*.json`、自己寫的 `run.py`）——若有 node 的 prompt 寫「依照上面的內容」卻沒有指名要讀哪個檔案，
  改成在 prompt 裡指名檔案或引用上游的 `outputs`。為什麼：升版後它看不到前文。沒做的症狀：那個 node 的回答
  像是沒看到前面的步驟（它真的沒看到）。
  一個 agent step 沒過檢查而重試時，重試的 prompt 裡會附上它上一次的回答（最多 4000 字）——以前它是從對話歷史看到的。
- **聊天裡不再有 workflow**：聊天列表只列真正的聊天（為 run 開的對話、排程的對話不再出現，改在 workspace 的
  Workflows 側欄）；聊天標頭的「Workflows」按鈕、列表上方的「在這個聊天裡啟動」、「New…」選單裡的 workflow、
  聊天裡的進度列與確認卡片都移除，「New…」變成一顆「New chat」按鈕。被 #343 接管過、裡面有人說過話的舊聊天照樣列出。
  頁面工作（#942 的「頁面：…」對話）**照舊**：它們不是 workflow 的執行，所以照樣列在聊天列表、跑的時候對話上方有進度和
  停止鍵、在裡面接著問看得到工作的回答；它們不在 Workflows 側欄。
- **chat-only 的 App（`function.workspace: false`）在網頁上不再有任何 workflow 入口**。以前它們能從聊天的
  「New…」選單或標頭的「Workflows」按鈕啟動 workflow；新的入口（Workflows 側欄、執行分頁、等待提示）只在
  workspace 模式。排程照跑，但停在關卡等人決定的執行，在 chat-only App 的網頁上沒有地方決定。
  **rollout 前**：若有 chat-only 的 App 的 profile 帶著 workflow（`app.json` 的 `function.workspace` 為 false、profile 有
  `workflows`），決定它要不要改成 workspace 模式。沒做的症狀：使用者找不到原本聊天裡的 workflow 按鈕。
- **一般聊天不再讀到 run 的內容**：run 寫下的訊息帶有標記，聊天組 context 時排除；以前被 #343 接管過的舊聊天，
  run 那段時間內沒有標記的訊息也一併排除——人自己打的字除外，一律保留。
- **用文字修改執行（steer）時，steer 回的 JSON 不再出現在對話裡**：以前那段 JSON 會被當成 agent 的回覆存進執行的對話、
  也會即時串流出來（解析失敗重試時最多三次），而使用者自己寫的要求反而看不到。現在只顯示確認卡片，卡片上寫著那句要求；
  提不出計畫時，執行分頁寫出原因。按 Stop 會連 steer 的那一輪一起停掉。
- **workflow 改在 workspace 左側的「Workflows」**（活動列上唯一印出名字的圖示）啟動與追蹤：上半列出能啟動的 workflow，
  下半列出這個 item 的執行（新的在上：名稱與開始時間、狀態、「Step N of M」、排程啟動的標「Scheduled」）；
  有執行在等人決定時，圖示上有數字。
- **執行開在編輯區的分頁**：分頁名稱是「workflow 名 · 開始時間」，列出每個階段（預設收合；跑到的、等人決定的、
  失敗的會打開而且收不起來），等人決定的在那一列直接決定；失敗的那一列有「Continue from here」（已經做完的跳過）、
  「Re-run this step」（那一步重做，後面的照輸入有沒有變決定要不要重做）、「Inputs」（打開它讀的 `input.json`）；
  `⋯` 裡的「Change this execution…」是以前的 steer。新路由 `POST /a/{slug}/items/{item_id}/runs/{run_id}/retry`。
  同一個 workflow 的執行共用一份 journal，所以**只有最新的那一次**提供結果檔、transcript、Inputs、Continue、
  Re-run、修改與關卡決定（對較舊的執行呼叫 `…/retry`、`…/steer`、`…/steer/confirm` 的 approve、`…/decisions`
  都回 409）；較舊的執行會寫明「有更新的執行跑過了」，還在等的只能 Stop，它自己的訊息照樣看得到。
  兩個人同時按 Continue 只會跑一次；按 Continue 後立刻按 Stop，它就不會開始。
- 執行的分頁有「Open a chat with these results」（執行結束後）和失敗那一列的「Ask AI why it failed」：開一個**新**聊天，
  把執行的編號、結果檔（或那一步的錯誤與 transcript 路徑）放進輸入框，不會自動送出。聊天裡的 AI 可以用
  `show_file` 叫出某個執行的卡片（路徑就是執行的編號 `workflow-run:<uuid>`），只限這個 item 的執行。
- **排程總表（`/schedules`）的「上次執行」連到那個執行的分頁**（`/a/<slug>/<item>?open=<執行編號>`），
  不再連到排程的對話（`?chat=`）。舊的 `?chat=` 書籤會打開 item，但落在最近的聊天上。
  **workflow 失敗的通知**也改連到那個執行的分頁（以前的 `/a/<slug>/items/<item>` 對不到任何頁面），標題改成
  「A workflow failed at “…”」。
- 有執行在等人決定時，workspace 頂列下方會出現一條提示（哪個執行、等什麼），按 Open 到那個執行的分頁；
  不會自己消失，可以關掉，下一個關卡會再提示；那個執行的分頁在前面時不顯示。已經有更新的執行的舊執行不算在等
  （它只能 Stop），不出現在提示與圖示的數字裡。`GET …/runs` 的每一筆多了 `latest`（是不是那個 workflow 最新的一次），而且**不再回傳頁面工作**（#942 的 page job）：它們不是 workflow 的執行。`/wui` 底下沒有列頁面工作的路由（單一件用 `GET …/wui/jobs/{job_id}` 查）；它們在 item 的聊天列表上（「頁面：…」）。**rollout 前**：如果你們有外部腳本靠這支列出頁面工作，改用 run 的通用列表 `GET /api/workflow-run/data`，篩這個 item 的、`page_job` 不是 null 的那些。沒做的症狀：腳本列不到頁面工作。（[#984](#pr-984) 起這組路由已拿掉，改用 `GET …/wui/jobs`，見該條。）沒有執行在跑時，畫面每 30 秒重新看一次這個 item 的執行
  （有在跑的時候每 2 秒），所以排程或別人啟動的執行也會出現。
- 一個階段的步驟若因為之前的執行已經做過而直接沿用（journal 快取），`WorkflowRun.phases` 裡那個階段的狀態現在是
  `skipped`（畫面上「Already done」），以前停在 `pending`（「Not started」）。
- **`GET …/runs/{run_id}` 和 `…/runs/{run_id}/stream` 會檢查這個 run 屬於網址裡的 item**，不屬於就回 404。
  以前不檢查：對某個 item 有讀取權，就能用它的網址讀到別的 item 的 run 和即時串流。正常的呼叫（用 run 自己的 item）不受影響；
  **rollout 前**：若有外部腳本用錯的 item 網址去讀 run，改成用 run 自己的 item 網址。為什麼：那是一個跨 item
  讀取的漏洞，現在被擋下。沒做的症狀：那支腳本拿到 404 `unknown run`。
  `GET …/runs/{run_id}` 只讀那一個 run（它每秒被輪詢）；執行分頁要的結果檔、是不是最新、`input.json` 在
  新的 `GET …/runs/{run_id}/files`。
- 每個 agent step 會在 journal 裡、產物旁邊多寫一份 `step_<名稱>/<key 或 main>.transcript.md`（prompt、思考、
  tool 呼叫與回覆），供「問 AI 為什麼失敗」讀取。它和產物一樣是「已經發生的事的紀錄」，不受 workspace 容量上限擋
  （和 journal 的紀錄同一條規則，#538）；它和產物一起被 steer 作廢、被 map 清理。

**資料** — 不用 migrate，沒有 `Schema` 升版。`Message` 多了三個有預設值的欄位（`run_id`、`step`、`phase`），
舊資料照樣讀得出來。`WorkflowRun` 沒有新欄位：側欄的「Scheduled」讀 #932 加的 `from_schedule`，所以 #932 之前由排程
啟動的執行不會標——這是預期的，不用補。

**k8s · CI 側** — 沒有新的 manifest、env、probe 或 JobType；照常重 build、照常部署。

**確認做完**（`rollout 後`）：

- `curl -X POST '<api>/a/<slug>/items/<item>/run?chat_id=<這個 item 的一個聊天 id>'` 回 400 且訊息含
  `chat_id is no longer accepted`。沒部署到這一版的症狀：回 202，run 接管了那個聊天（給一個不存在的 id 時，舊版回 404）。
- 用另一個 item 的網址讀某個 run：`curl '<api>/a/<slug>/items/<另一個 item>/runs/<run>'` 回 404。
  沒部署到這一版的症狀：回 200 和那個 run 的內容。
- 打開一個 workspace 模式的 item：左側活動列有印著「Workflows」的圖示，點開列出它的 workflow 與執行。
  沒部署到這一版的症狀：活動列沒有這個圖示，聊天標頭還有「Workflows」按鈕、「New…」選單裡列著 workflow。

### 2026-10-16 · 14da4a43 · #915 錯誤說人話：發生了什麼、怎麼辦、原文收合在技術細節；重試只在單次模型呼叫 {#pr-915}

**設定** — 沒有新 key，沒有要做的事。**行為改變，沒有開關**：

- **重試改在單次模型呼叫裡做，不再整輪重跑**（`docs/plan-friendly-errors.md` D2）。以前失敗會把整輪重跑，為了不重複執行
  已經跑過的工具，只要回答已經有輸出就不重試——回答到一半的 429／逾時／5xx 直接結束這一輪。現在是那一次呼叫自己等待或重送，
  已經跑過的工具不會再跑；講到一半斷掉的那段文字會被收回、換成重送的內容。
  - 429 的等待：**一輪共用一個等待池**，單一端點沿用 120 秒（沒有設定可調）。failover chain 先用自己的
    `rate_limit_budget_s` 等，等不到時外層的呼叫層**還會再等最多 120 秒**（以前只在還沒有輸出時才會疊這一層）。
  - 逾時／連線中斷／5xx／所有模型都忙：同一次呼叫最多重送 `runner.max_retries` 次，**每次呼叫各自計算**
    （以前是整輪共用）。等待池是每次 `run()` 一個：委派出去的子 agent、壓縮摘要各有自己的池。
  - **不再重試的**：401／403、其他認不出來的錯誤、不帶 `invalid_request_error` 字樣的 400，以及憑證解析
    （`ITokenService`）丟出的例外——以前在還沒有輸出時會整輪重跑最多 `max_retries` 次（context 超限與帶
    `invalid_request_error` 的 400 以前就不重試），現在第一次就結束這一輪並說明原因。自訂 `ITokenService` 的部署：每個 key 每輪只解析一次、不重試（子 agent 與壓縮摘要另算），
    見 [configuration 的契約 3](configuration.md)。
    送不出去的請求也算設定錯誤、不重試：`api_base` 少了 `http://`／`https://`，或 API key 帶了換行
    （k8s secret 常見）——技術細節裡是 `UnsupportedProtocol`／`LocalProtocolError`，畫面說明是請求錯誤。
  - 小模型送出非物件、或多個黏在一起的 tool 參數：工具回覆錯誤、模型下一次呼叫自己改正；以前是整輪重跑。
  - **provider client 自己的重試關掉了**：agent 回合的每次模型呼叫都帶 `max_retries=0`、`num_retries=0`。以 OpenAI
    相容端點（`openai/…`）為例，litellm 建 client 時預設 `max_retries=2`，那個 client 會自己照 `Retry-After` 等完再重送——
    短的 429 與 5xx 因此在畫面上只是「等候模型回應」，不顯示等待、不計次數、也不算進等待池。現在由上面那一層接手：
    429 照等待池等，逾時／連線／5xx 重送前退避（0.5 秒起、每次加倍、最多 8 秒，起點與上限和 OpenAI client 相同）。
    **5xx 帶的 `Retry-After` 不再照做**：client 以前會照它等（60 秒內），現在照上面的退避重送；會長時間回 503 的閘道，重送用完就結束這一輪並說明原因。
    設了 failover chain 的部署，chain 自己的快速重試與限流等待（`num_retries`、`rate_limit_budget_s`）照舊在這一層底下。
    **409 不再重試**：OpenAI client 以前會重送 409，現在 409 算請求錯誤，第一次就結束這一輪並說明原因。
  - **回答講到一半斷線，現在會重送**：litellm 預設的 aiohttp 連線方式會把串流途中的斷線當成正常結束，
    使用者拿到一句沒講完的回答、沒有任何提示。agent 回合（唯一的 async litellm 呼叫）改用 httpx 連線方式
    （`litellm.disable_aiohttp_transport = True`，寫死在 runner，不是設定），斷線變成錯誤、照上面的規則重送。
    其他 litellm 呼叫（KB、embedding、wiki、圖片、健康檢查）本來就是同步的 httpx，不受影響；proxy 環境變數、
    CA 憑證（`SSL_CERT_FILE`/`SSL_VERIFY`）、連線與讀取逾時的處理兩種方式相同（`docs/plan-friendly-errors.md` P8）。
    **連線池**：httpx 一個 client 最多同時 100 條連線（aiohttp 每個 host 500 條），其中只保留 20 條閒置連線、
    閒置 5 秒就關（aiohttp 120 秒）。`openai/…` 每個端點一個 client；`ollama_chat/…`（k8s 預設）是**整個 pod
    共用一個**，不分端點。所以一個 pod 同時超過 100 個模型呼叫時，多出來的會排隊——症狀是負載上來時回答的
    p95 延遲變長；**在那之前先加 pod**，litellm 沒有調連線池上限的設定。同時超過 20 個時，多出來的連線用完就關，
    下一個呼叫要重新建立連線（走 TLS 的端點會多一次握手）。
  - 重送時的狀態列說出是哪種錯誤，例如「連不上模型服務。正在重試（第 1 次）…」「模型太久沒有回應。正在重試…」。
- 錯誤一律以「發生了什麼／可以怎麼做／技術細節（預設收合，可複製）」顯示，**所有使用者都看得到技術細節**（D1）。
  技術細節是 provider 的原文，可能包含端點網址或模型名稱。
- 子 agent（`ask_knowledge_base`、`run_agent`、skill hub 審查）被限流或重試時，**父輪**的狀態列會顯示；
  子 agent 失敗時，工具卡旁邊顯示說人話的原因，交給模型的工具結果仍是原文。
- 伺服器重啟、回合被接手太多次而放棄時，訊息改成「這個回覆在伺服器重新啟動時中斷…請再送一次你的訊息」。
- 夜間 goal「今晚無法開始」的註記：認得出種類的原因（限流、模型都忙…）在畫面上改為說人話＋技術細節；
  認不出的（工作區已滿、沙盒額度用完這類本身就是句子的）照舊直接顯示。註記文字本身（匯出、影片看到的）與通知內文照舊是原文。

**資料** — 沒有 `Schema` 升版，**不需要跑 migrate**：

- `Message` 多了 `error_params` 與 `failure`，`KbMessage` 多了 `error_params`，`SourceDoc` 多了 `status_error_kind`，
  都是有預設值的新欄位。
- `SourceDoc.status_error_kind` 加進了索引欄位（文件列表從索引 metadata 讀，#395），但**故意不升版、不回填**：
  舊資料的 data 裡本來就沒有這個值，重抽也抽不出來；也沒有任何查詢以它過濾。舊的失敗文件在列表上照舊顯示原本的說明，
  點進文件會看到「處理失敗」與原本的說明。
- 失敗的 workflow run 的 `result` 多了 `error_kind`（和 `step_failed` 時的 `error_reason`）；`error` 仍是原文，
  但從單一 `Type: message` 變成整條 cause 鏈（以 `\n← ` 串接）——和 Python traceback 顯示的層數相同，
  程式寫了 `raise … from None` 的地方就停（部署自訂的環境來源出錯時，它的訊息因此不會進到 run 紀錄）。
- 已經存下來的錯誤訊息（`error_kind="error"`）會以「發生了預期外的錯誤」顯示，原本的文字移到技術細節裡。

**k8s · CI 側** — 沒有新的 manifest、env、probe 或 JobType；照常重 build、照常部署。API image 和前端一起換才完整
（前端要看得懂新的 `model_retrying`／`output_retracted` 事件、`error_kind` 和 `failure`）。

**確認做完**（`rollout 後`）：

- 讓 agent 回答一段長文時，把模型端點前面的 proxy **程序直接停掉再起來**（連線被關閉，不是封包被丟掉）：
  狀態列出現「連不上模型服務。正在重試…」，講到一半的那段被收回、接著出現完整回答。**沒部署到這一版的症狀**：
  回答停在半句、沒有任何錯誤或提示。只把封包丟掉（連線沒被關）時，要等 `failover.idle_timeout_s` 才會出現
  「模型太久沒有回應。正在重試…」——那條路由逾時保護處理，不受這次連線方式切換影響，不是這一項要驗的。

- 在 app 聊天讓 agent 呼叫一次工具，而端點正在限流（或用一把額度很低的 key）：狀態列出現「請求過於頻繁,N 秒後自動重試…」，
  等完之後回答接著出來。**沒部署到這一版的症狀**：回答到一半出現 `RateLimitError: litellm.RateLimitError: …` 原文，這一輪結束。
- 讓 agent 用 `ask_knowledge_base` 而 KB 端被限流：**父輪**的狀態列出現等待提示。沒部署到的症狀：工具卡停住不動，看起來像當掉。
- 上傳一份 embedding 會失敗的文件：集合頁的失敗清單寫說人話的原因（滑鼠停留看得到原文），點進文件有完整說明。
  沒部署到的症狀：失敗清單直接列出 `RateLimitError: …` 這類原文。

### 2026-10-19 · af427cd2 · #977 大小照人寫的讀：`123GB`、`1.5G` 都認得；個人額度存不進去的會直接說 {#pr-977}

**設定** — 沒有新 key，沒有要做的事。**行為改變，沒有開關**：設定裡所有走 `parse_size` 的大小
（`resources.per_app` / `per_user` 的 `memory`、`disk`，app.json 的 `resources`，網頁上的個人額度，
以及直接打 API 調 item 環境大小的 `PUT …/resources`）現在也接受 `512MB`、`512 mb`、`1.5G`（小數要帶單位，
1024 進位）。以前這些寫法讓開機失敗、讓 API 回 422，或讓那個人的額度讀不出來；升級後照字面讀。
`sandbox.isolation.memory_max` 不在此列，照舊只吃 `512M` 這種寫法。

**資料** — 無。以前從「個人額度」存進去、寫成 `123GB` 這種的值，升級後直接讀得到，不用清；
仍然讀不懂的（例如打錯字），在頁面上對那個人按「清除覆寫」再重設。

**k8s · CI 側** — 照常重 build、部署。

**確認做完**（`rollout 後`）：以 superuser 開「我的資源」，替某人設 `記憶體上限 123GB` → 存得進去、
特例清單顯示 `123G`、那個人的資源頁打得開。在「儲存空間上限」打 `12X` → 欄位下出現紅字、「儲存」按不了。
沒部署到這一版的症狀：存 `123GB` 顯示「已套用」，接著那個人的額度讀取都失敗，
訊息是 `unreadable size '123GB' — want an integer with an optional K/M/G/T suffix`。

### 2026-10-20 · dd917ddf · #968 Deploy 說出誰打得開這個連結 {#pr-968}

**設定** — 無。

**資料** — 無。

**k8s · CI 側** — 前後端都改，照常重 build、部署。`GET /wui` 與 `POST …/wui/deploy` 的回應多兩個欄位
（`item_permission`、`item_created_by`），只加不減：rollout 途中新頁面打到舊 API pod 時，總覽卡片不寫「只有…打得開」，
其他照常；舊頁面打到新 pod 不受影響。

**行為改變，沒有開關**（`rollout 後`生效，`docs/plan-deploy-reach.md`）。要跟著改的只有一件（`rollout 後`）：
內部教材或公告若教使用者按 WUI 頁上的「Refresh」「Rebuild」，改成中文介面的按鈕名（下面第一點）；不改的話照著做的人會找不到那顆按鈕。

- WUI 頁面上方的工具列與 Deploy 結果面板改成跟著介面語言——中文介面是**重新整理／重新建置／自動重新建置／回報問題／
  告訴 AI／Deploy**、「✓ 已 Deploy」、**複製／開啟**。以前不論語言都是英文；教使用者按「Refresh」的舊說明會對不上。
- Deploy 結果面板不再只講規則，改成說**現在誰打得開這個連結**（新 workspace 預設私有，所以通常是「目前只有你打得開
  這個連結。」），沒公開時旁邊有「分享設定…」。Deploy 本身照舊，從不擋。
- 「WUI」總覽的卡片／表格列，連結不是人人打得開時，那一行說明文字最前面多一段「只有你打得開」「只有擁有者打得開」或
  「只有成員打得開」。
- 拿到連結但打不開的人：404 頁改成先講最常見的原因（還沒有權限、請向給連結的人確認），403 頁多一顆「申請存取」
  （只看得到 workspace 存在的人按了會通知擁有者，已經申請過的人看到「已送出申請」；已經能進 workspace 的人
  會被告知直接請擁有者調高角色）。

**確認做完**（`rollout 後`）：

- 在一個新的（私有）workspace 打開 WUI 頁按 Deploy：網址下方是「目前只有你打得開這個連結。」與「分享設定…」。
- 打開「WUI」總覽：那一頁的卡片第二行開頭是「只有你打得開」；公開 workspace 的頁面沒有這段。
- 用一個沒被加進該 workspace 的帳號開那個連結：看到「打不開這個頁面。最常見的原因是你還沒有這個 workspace 的權限…」。

### 2026-10-20 · 5403ccb5 · #982 執行分頁同時只有一步是「執行中」：第二步的對話不再跑到第一步、收得起來 {#pr-982}

**設定** — 無。

**資料** — 不用 migrate，沒有 `Schema` 升版。`WorkflowRun.phases[].status` 多一個值 `stopped`（被 Stop 結束時所在的那一步）。
已經存在的執行不必重寫：`GET …/runs` 與 `GET …/runs/{id}` 讀出時就整理好，所以以前卡住的那筆（失敗或停止後第一步
一直「執行中」）升版後直接顯示正確。資料庫裡那些舊列本身不會被改寫——直接讀 `GET /api/workflow-run/data` 這類通用
列表的腳本，看到的舊列仍是當時存的樣子，新寫入的才是整理過的。

**k8s · CI 側** — 前後端都改，照常重 build、部署。rollout 途中新頁面打到舊 API pod，執行中的那一筆仍會出現舊症狀，
換到新 pod 就好；舊頁面打到新 pod 時，`stopped` 那一步顯示成原字 `stopped`，不影響操作。

**行為改變，沒有開關**（`rollout 後`生效，`docs/plan-one-running-phase.md`）。要跟著改的只有一件（`rollout 後`）：
外部腳本若讀 `phases[].status`，要認得新值 `stopped`；不改的話它會把停止的那一步當成不認得的狀態。

- 一次執行同時最多只有一步是「執行中」，就是它現在所在的那一步；走過的步驟立刻變成「Done」。以前要等到停在
  關卡或整個跑完，前面的步驟才會變綠，所以第二步正在講的話會串流在第一步那一列，而且那一列鎖住收不起來。
- 失敗或被 Stop 之後，前面的步驟是「Done」、可以收合；失敗的那一步照舊是「Failed」並保持打開（Continue／Re-run
  在裡面）；被 Stop 的那一步是新的「**Stopped**」，不鎖住。以前這兩種情況下第一步會永遠停在「執行中」。
- 「Step N of M」把停止的那一步算成已經走到，所以在第二步被停的執行寫「Step 2 of M」（分頁頂端與 Workflows 側欄）。

**確認做完**（`rollout 後`）：

- 啟動一個有兩個以上步驟的 workflow，在第二步跑的時候打開它的分頁：第一步是「Done」、點標題收得起來，正在講的話
  出現在第二步那一列，標題寫「Step 2 of M」。
- 在第二步按 Stop：第二步顯示「Stopped」、可以收合，第一步是「Done」。
- 打開升版前就失敗或停止的那筆執行：第一步不再是「執行中」，收得起來。

### 2026-10-21 · 5e72148b · #983 排程預設用寫它的人的身分；superuser 可以指定別人；總表和 Workflows 面板都寫出用誰的身分 {#pr-983}

**設定** — 沒有新 key。「指定別人」沿用既有的 `server.superusers`：只有列在裡面的人看得到「指定…」、按得動。
沒設 superuser 的部署，這顆按鈕不會出現，其餘照常。

**資料** — 無回填，不用跑 migrate。綁定那張表多兩個欄位（`reason`、`assigned_by`），有預設值，升級前的綁定讀成
「自己選的」。**升級前就存在的排程列不會被算到任何人名下**，照舊只用共用的值（`docs/plan-schedule-run-as.md` G3）；
要它用某人的身分，由那個人按「用我的身分執行」，或由 superuser 指定。

**k8s · CI 側** — 前後端都改，照常重 build、部署。新增 `GET /a/{slug}/items/{id}/schedules/overview`（Workflows 面板改讀它）；
`GET /schedules` 的列多 `runs_as`、`runs_as_reason`、`runs_as_by`、`runs_as_mine`，回應多 `can_assign`、`unindexed`，
只加不減。rollout 途中新前端打到還沒換的 API pod：Workflows 面板讀新路由拿到 404，**排程區塊不顯示**；
總表的「執行身分」欄**每一列都顯示「未指定」**（連之前按過「用我的身分執行」的列也是；寫錯而不會執行的列顯示「—」），
並對你有執行權限的列提供「用我的身分執行」。
這段期間別照這一欄判斷，也別去按；換完就恢復正常。

**行為改變，沒有開關**（`rollout 後`生效）：

- **升級後新增或改過的排程列，到時間會用寫它的人自己的值執行**——他在這個 item 填的值、他的「我的環境變數」、
  部署的 `env_for` 上次給他的值。以前除非有人在 WUI 頁面上按了「用我的身分執行」，否則只拿共用的值加
  `env_without_request` 的答案。「寫它」指這些門：AI 在某人的對話裡用 `save_schedules`、`write_file`、`edit_file`
  寫排程檔（算那個人的；workflow 節點寫的算那個 run 代表的人）、檔案編輯器存檔、WUI 頁面 `writeFile`、
  檔案樹上傳、Workflows 面板「匯入」、排程的「改時間」。用 `exec` 寫、複製、搬移、zip 匯入、尋找取代的列照舊沒人；
  寫之前那份檔解析不了、或寫之後超過列數上限時，這次寫入什麼都不認。
  **為什麼要知道**：設成「只有個人值」的變數，以前排程除非有人按過「用我的身分執行」否則拿不到，升級後拿得到；若部署的 `env_without_request`
  給排程一把 service account，而寫排程的人自己也有同名的值，**他的值會蓋過 service account**（跟 #869 的「替誰跑」同一條規則）。
  不想要的話，那個人按「停止用我的身分」，那一列就回到只用共用的值。
- 寫排程的人若在那個 item 沒有「執行」權限，不會被綁，那一列照舊沒人；「改時間」的說明會照實這樣講。
- 作者被綁的那一列被改掉或刪掉時，綁定悄悄收掉、不通知（他沒按過「用我的身分執行」）；自己改了自己那一列的人也不通知
  （新的那列算他的）。workflow 檔被改而收掉綁定時照舊通知，通知改成講「workflow 被改了」（以前寫成「排程被編輯或刪除」）。
- superuser 可以在總表或面板按「指定…」選一個人（那人必須在該 item 有「執行」權限）；被指定的人收到通知
  「A schedule now runs as you」，隨時可以停止。
- item 的 Workflows 面板改成列出這個 item 登記過的每一份排程（含 WUI 頁面的；item 自己那份就算還沒登記也列，並說明還沒登記），用的欄位和字跟排程總表一樣
  （位置、下一次、上一次、執行身分）。以前面板上的「下次：…」「下一輪掃描（…）」寫法不見了，改成總表的寫法。

**確認做完**（`rollout 後`）：

- 用一般帳號在某 item 的聊天請 AI 建一個排程，打開「排程」總表：那一列的「執行身分」寫「用你的身分執行（排程是你寫的）」。
  **沒部署到這一版的症狀**：總表沒有「執行身分」這一欄。
- 換另一個有「執行」權限的帳號看同一列：寫「用 {第一個人} 的身分執行（排程是他寫的）」，旁邊是「改用我的身分」。
- 以 superuser 開總表，任一列按「指定…」選一個人：那個人的通知裡出現「A schedule now runs as you」。
- 開一個有 WUI 頁面排程的 item 的 Workflows 面板：頁面的排程也列在裡面，「位置」寫「頁面「…」」。

### 2026-10-21 · 5cdd95fa · #985 token 快過期時，平台用部署方的系統登入自己換新的 {#pr-985}

**設定** — 沒有新 key，`server.env_providers` 不用改。**新的可選功能，不做就一切照舊**
（`docs/plan-env-token-refresh.md`、`docs/extending-the-platform.md`「token 快過期時由平台換新的」）：

1. **在系統登入程式（`server.env_providers` 列的 `IEnvProvider` 實作）加 `needs_refresh` 和 `refresh`**
   （`rollout 前` 寫好、隨這版一起部署）。為什麼：平台不知道你們的系統怎麼換 token，
   只負責「什麼時候換、換完存哪」。範例（完整版見 `extending-the-platform.md`）：

   ```python
   def needs_refresh(self, values):                 # 不打網路：讀 JWT 的 exp
       return seconds_left(values.get("ERP_TOKEN", "")) < 300

   async def refresh(self, values):
       r = await erp.refresh(values["ERP_REFRESH_TOKEN"])   # 自己設逾時
       if r.status == 401:                                  # 確定無效：列出所有因此失效的名稱
           raise RefreshRejected({"ERP_TOKEN", "ERP_REFRESH_TOKEN"})
       r.raise_for_status()                                 # 其他錯誤照常丟
       return {"ERP_TOKEN": r.access_token, "ERP_REFRESH_TOKEN": r.refresh_token}
   ```

   要遵守的規定：
   - **`produces` 要包含 refresh token 的變數名**（例如 `ERP_REFRESH_TOKEN`）。不列的症狀：平台不知道那組值歸這個登入方式管，
     refresh token 不會被帶進 `refresh()`、也不會被換新。
   - **`needs_refresh` 不打網路、要快**（例如讀 JWT 的 `exp`）——聊天每則訊息送出時、頁面按鈕的每次工具呼叫、
     workflow 每個節點、goal 每回合、每次重跑都會呼叫一次。打網路的症狀：每則訊息、頁面按鈕的每次工具呼叫都多等一次。
     **餘裕要涵蓋排隊等待加一輪聊天的長度**：訊息被收下時就判斷，排在別的回合後面的訊息要先等，同一輪後面的工具呼叫也不會再問一次。太短的症狀：長的一輪後段，工具拿到剛過期的 token。
   - **refresh token 確定無效時一定要 `raise RefreshRejected(names)`**，其他錯誤照常丟例外。
     不照做的症狀：平台一律當暫時失敗，不清、不提示重新登入，人要等到工具失敗才知道。
     **`names` 要列出所有因此失效的變數**（access token 和 refresh token 都要）。漏列的症狀：留下的名稱照留——
     過期的 access token 留著、refresh token 被清掉時，下次還是「快過期」，`refresh()` 收到的值裡沒有 refresh token。
   - **值不寫進 log 或例外訊息；自己限制等待時間**（平台另有 30 秒上限，超過當暫時失敗）。
     寫進 log 的症狀：token 出現在 pod 的 log 裡，看得到 log 的人都拿得到。沒限時的症狀：每次都等滿 30 秒才照舊跑。
   - **還沒有登入程式的部署**：要先寫一個完整的（`id`、`label`、`produces`、`inputs`、`resolve`）再加這兩個方法。
     症狀：沒有登入程式時，平台沒有可以問的對象，什麼都不會換。
2. **拿掉工具／MCP 裡自己 refresh 的程式**（`rollout 後`，確認平台在換之後）。為什麼：工具拿到的環境變數是唯讀的，
   自己換到的新 token 寫不回去；遇到 refresh token 用一次就作廢的系統，工具和平台都去換會互相把對方的弄失效。
   不做的症狀：偶發的「refresh token 已被使用」錯誤。
3. **不加這兩個方法 = 一切照舊**：沒有任何登入方式寫了 `refresh` 時，平台連 item 都不多讀一次。

**要知道的後果**：
- token 放在某個 item 的 **Shared** 共用值時，平台換到新值會**直接改寫那個 item 的共用值**，不看當下的人有沒有改設定的權限；
  修改紀錄的寫入者是 `system:env-refresh`。只寫換掉的那幾個名稱：換的期間別人改的其他值照留，有人在這期間登出或重新登入就以他們的為準。
- refresh token 被判定無效時：在聊天，對話裡出現「{系統} 登入已過期，請重新登入」和「登入 {系統}」按鈕，按下去是同一個登入頁
  （token 原本在「我的環境變數」就存回那裡；在這個 item 的 Private 或 Shared 就存進這個 item 的 Private——Shared 裡失效的名稱已經清掉）；
  其他（頁面按鈕的工具呼叫、goal、重跑、workflow、綁定的排程）就通知替誰跑的人：token 在「我的環境變數」連到那裡、每人每個登入方式每天一次；
  在 item 裡就連到那個 item、每人每個登入方式每個 item 每天一次。
- **Shared 的 token 失效後，item 的其他成員也沒有這個值了**：平台把失效的名稱從 Shared 清掉，按「登入」的人存進的是自己的 Private，
  其他人下一次執行會看到 #892 的缺環境變數卡片，要自己登入或由有 `write_meta` 的人重新填 Shared。
- 同時有兩個執行（或兩顆 pod）發現快過期時只換一次，另一個最多等 30 秒再用新的；等不到就用原本的值照樣跑。

**資料** — 新增一個協調用的資料表（`RefreshClaim`，鎖；`spec.apply` 之後註冊，沒有 CRUD 路由），每個「層 × 擁有者 × 登入方式」
最多一列，不用回填。對話訊息多兩個選填欄位（`sign_in_provider`、`sign_in_layer`），舊資料照讀，沒有 `Schema` 升版。

**k8s · CI 側** — 沒有新的 manifest、env、probe 或 JobType；照常重 build、照常部署。

**確認做完**（`rollout 後`）：
- 讓某人的 token 快過期（或在測試環境把有效期限調短），在聊天請 AI 跑一個用到它的工具：工具拿到新 token，
  「我的環境變數」（或 token 原本所在的那一層）的值被換新。沒部署到這一版、或登入程式沒加 `refresh` 的症狀：工具拿到過期的值。
- 把那人的 refresh token 改成一個無效值再跑一次：對話裡出現「登入已過期」的訊息和「登入 {系統}」按鈕，按下去登入後
  再問一次，工具拿到新 token；若是頁面按鈕、排程或 goal，替誰跑的人收到通知「Sign in to {系統} again」。

### 2026-10-21 · 96780d21 · #973 Workflow agent 的輸出格式不對時只請它重新輸出,不再整個 step 重跑 {#pr-973}

**設定** — 無。沒有新旋鈕,也沒有要改的 key。

**資料** — 不動。已經做完、記在 journal 裡的 step 照樣跳過(input-hash 用的是作者寫的 prompt,沒變)。

**k8s · CI 側** — 照常重 build、部署。manifest 沒改。

**行為改變,沒有開關**:

- workflow 的 agent step 回覆**本身格式錯**(`outputs` 不是 JSON、缺欄位、型別或 enum 不符;
  `out` 的 json／yaml／csv 解析不出來)時,不再帶原因整個 step 重跑(原本會重查資料、重跑工具)。
  改成多一輪(記在同一次執行裡)、**不給任何工具**,只請它把答案改寫成只有 JSON(或該格式):說它仍然不合格、
  引用錯的那一段、整段失敗的回覆、欄位與範例。`retries`(DSL 預設 2)現在是修補和重跑共用的次數;
  用完仍不合格,step 直接失敗,**不會再退回重跑一次**。
- 其他 check(`requires` 缺段落、`produces` 沒有檔案、作者寫的 `check`)照舊整個重跑。
- 有 `outputs` 的 step,第一次送出的 prompt 最後會**自動加一段格式說明**(只回 JSON、欄位、可選值、
  範例);`out` 是 json／yaml／csv 的加一句「只回該格式本身」。作者自己在 prompt 寫的格式說明照留,
  兩段說的是同一個形狀。
- 執行頁(#913 的 Workflows)把修補顯示成「修正輸出格式（第 n 次）」,做完後那一步留著
  「修正過輸出格式 n 次」;展開那一步,修補那一輪的請求是一條收合的「要求重新輸出格式」,
  它也寫進那一步的 `.transcript.md`(記成「Attempt n (repair)」)。這一條不會送給模型。
- 送給模型的歷史,和對話的 context 用量條,現在只算模型真的讀得到的訊息:@提及、goal 標記、
  上面那條修補請求這類只給人看的列,不再佔歷史的則數與 token 額度,用量條也不再算它們——
  同樣的窗口下,能留下的真實歷史會多一點,用量條的數字會略降(之前是多算)。
- Python `run.py` 裡寫 `tools=[]` 的 agent node(scaffold 的 `minimal`／`review-commit` 範本就是這樣寫)
  **不再拿到 `read_skill`**:空清單就是「一個工具都不給」。要讓它讀 skill,把 `read_skill` 寫進
  `tools`。DSL 的 `tools: []` 本來就等於「沿用 item 的工具」,不受影響。

為什麼要動:格式小錯(多一句前言、少一個欄位)以前要整個 step 再跑最多兩次,工具和 token 全部重花;
答案本身多半已經有了,只差整理。

**成本**:每次跑到有 `outputs` 的 step,prompt 多一段格式說明,長度隨欄位數增加——實測(cl100k)
json／yaml／csv 的 `out` 約 18 token、3 個欄位約 60、5 個帶 enum 的欄位約 150。真的需要修補時,
那一輪不讀任何歷史(#913),輸入就是修補請求:失敗的回覆在裡面被引用一次(最多 16,000 字元,
中文約 16k token),加上格式說明。

**確認做完**(`rollout 後`):跑一個有 `outputs` 的 workflow(或等排程跑),在 workspace 的
Workflows 打開模型答錯格式的那次執行——執行結束後還留著的兩個地方:

- **那一步的列**:標題旁有「修正過輸出格式 n 次」;執行還在跑的時候,那一步的狀態是
  「修正輸出格式（第 n 次）」。`map` 的元素兩行都沒有(元素不是那一列的具名 step),看下一項。
- **展開那一步**:有一條收合的「要求重新輸出格式」,展開是系統的請求;它後面是模型重新輸出的
  答案,中間沒有工具呼叫。

模型第一次就答對的執行兩樣都沒有,和以前一樣。**還是舊版 image 時**(已有 #913、沒有這一條):從不出現「修正過輸出格式」
或「要求重新輸出格式」,答錯的那一步展開後是第二個 Attempt,prompt 開頭是原本整段 prompt。

### 2026-10-21 · 416e85c9 · #969 插話：AI 還在回答時送出的訊息，真的會被讀到 {#pr-969}

**設定** — 無。

**資料** — 無（沒有新欄位、沒有 schema 改版；舊的對話不會被改）。

**k8s · CI 側** — 前後端都改，照常重 build、部署。`rollout 後`請使用者把開著的聊天分頁重新整理：部署前載入的舊頁面，
在別人的回答還在跑時仍會說「你現在送出的訊息會排在後面」（現在是會讓那一輪停下、由你接手），被別人打斷的那一輪
只顯示「已取消。」而不是誰打斷的，插話的泡泡也不會移動、不會顯示狀態。重新整理就好。

**行為改變，沒有開關**（機制見 [plan-interjection.md](plan-interjection.md)）：

- **同一個人插話會被正在跑的那一輪讀進去。** AI 做完目前這一步、下一次呼叫模型之前讀到它，同一輪一起回答，
  不另起一輪。讀到的那一刻，這一輪的步數上限（`runner.max_turns`）從頭算，知識庫 / wiki 搜尋次數也重算滿。
  為什麼：以前插話排在後面，而且上下文在送出當下就定住，那一輪看不到它在等的回答，於是回答上一題——使用者看到
  的是「答非所問」。**成本**：有人插話時，一輪可以超過 `max_turns` 步（每次插話重算一次），LLM 呼叫數跟著多。
  沒人插話、自己空轉的一輪仍然在 `max_turns` 停下。
- **別人插話會停掉正在跑的那一輪，改由他接手。** 停下那一輪做到一半的東西留著，結尾寫「已被 X 的訊息中斷」；
  接手那一輪用插話者的身分跑（不借前一個人的權限與環境變數）。以前是排在後面。被這樣打斷的那一輪不會讓目標（goal）
  自動繼續，和按停止一樣；接手那一輪結束後，目標照常判斷要不要繼續——和「按停止後有人送訊息」相同。目標自動
  推進的那一輪不算有人說話：它照舊排隊，不會停掉任何人。
- **按停止時，正在跑的那一輪已經讀到、還沒回答完的訊息不會丟**：它們回到佇列最前面，由下一輪回答——和以前
  「停止不影響排隊中的訊息」相同。
- **知識庫聊天：送出後還在準備（還沒開始回答）時按停止，那個問題會被取消**，結尾寫「已取消」——和 App 聊天一樣；
  以前 KB 的問題照跑。pod 收攤時還在準備的 KB 送出也會留下「已取消」結尾（KB 本來就沒有別的 pod 補跑；以前是
  沒有任何結尾）。
- **每一輪在開跑時才組上下文**，不含任何還沒被回答的訊息（知識庫聊天沒有 turn claim，只認得同一顆 pod 上的）；同時排隊的幾則由同一輪一起回答。pod 掛掉後由別的 pod
  補跑的那一輪也一樣。成本：每一輪開跑多讀一次對話，App 聊天再多列一次未完成的 turn claim（只有正在進行的輪數那麼多）。
- **對話的存檔順序改成 AI 讀到它的順序**：Q1、A1、Q2、A2（以前是 Q1、Q2、A1、A2）。訊息仍然在送出時就存好（202
  的規則不變），只是回答存檔時把它移到被讀到的位置。舊的對話不會被改。
- 一輪撞到步數上限停下後，下一輪的歷史裡多一句「上一輪在完成前因步數上限停止」，讓「繼續」接得上。
- 多 pod：插話只有落在正在跑那一輪的同一顆 pod 上（sticky routing 照常運作時就是）才會被讀進去或接手；落在別顆
  pod 上的照舊在那顆 pod 排隊——和既有的排隊行為一樣。

**確認做完**（`rollout 後`）：

- 在一個聊天裡問一個要跑好幾步的問題，還在跑時再送一句：那一句底下先顯示「AI 做完目前這一步後會回覆」，接著移到
  AI 讀到它的位置並顯示「AI 已看到，會一併回覆」，最後同一輪回答兩件事。重新整理後順序不變。
- 用另一個帳號在同一個共享 item 的聊天裡、別人的回答還在跑時送一句：輸入框先說「X 正在對話中。你現在送出的訊息會讓
  這一輪停下，改由你的訊息接手」，送出後原本那一輪結尾顯示「已被 X 的訊息中斷」，接著是你的回答。
- 照第一項插話，等那一句顯示「AI 已看到，會一併回覆」後按停止：那一句改成「這一輪結束後會接著回答」，不用再送任何
  訊息，下一輪自動開始並回答它。


### 2026-10-22 · f5aed37f · #994 WUI User：用頁面不必能改 item；環境變數預設改成 private first {#pr-994}

**設定** — 無。沒有新旋鈕,也沒有要改的 key。

**資料** — 不動,也不用回填。item 的權限多一欄 `use_wui`(沒有索引),舊資料讀出來是空的。
`env_policy` 沒有任何舊列被改寫。

**k8s · CI 側** — 照常重 build、部署。manifest 沒改。

**行為改變,沒有開關**:

- **環境變數:沒設政策的名稱改成 private first,舊的 item 也一樣**(`docs/plan-wui-user.md` D5)。
  同一個名稱 item 有共用值、按的人也有自己的值(這個 item 的、或「我的環境變數」)時,**改用他自己的**——
  以前是 item 的贏。以前在 Env 面板選過 Shared 的名稱也一樣,因為那時「Shared」是存成「沒設」的。
  要某個名稱固定用 item 的共用值(例如拿固定的值測試),在 Env 面板的 Shared 分頁把它**重新選成 Shared**;
  從這版起選擇會明確存下來,不受預設影響。
- **排程和其他沒有人按的執行**也照 private first 解析。綁了人的排程(#983:寫排程的人有 `execute` 時預設綁他),
  那個人自己的值(這個 item 的、「我的環境變數」)同名時**贏過** item 的共用值;沒有時,部署的服務帳號
  (`env_without_request`)的值也贏過共用值(D11)。**升級前就在的排程沒有綁人**(#983 G3),所以它們是
  服務帳號優先、再來共用值。只有兩邊都沒有這個名稱時,才用共用值。
- **token 自動換新寫回的地方跟著改**:換新寫回的是「工具實際拿到的那一層」(`layer_of`)。沒設政策的名稱,
  共用值和這個人自己的值**兩邊都有**時,以前寫回 item 的共用值,現在寫回這個人自己的值;他沒有自己的值時,
  照舊寫回共用值。排程用的是服務帳號時,不會換新共用值。
- **新權限「使用 WUI」(`use_wui`)與角色 WUI User(= Reader + 使用 WUI)**:頁面上的按鈕(跑 workflow、
  叫 agent／工具、背景工作、存檔／刪檔)改看這個權限;**重建仍要能跑程式**(`execute`)。**能聊天(Participant)和能跑程式
  (Collaborator)的人自動也有**——所以**現有的 Participant 從這版起可以按頁面的按鈕了**,以前要
  Collaborator 才行(D9)。不想讓某人用頁面,把他降成 Reader。自訂權限只勾了「跑程式」、沒勾「改檔」
  的人,以前頁面幫他存檔會失敗,現在可以存在頁面自己的資料夾裡(D10)。
- **滾動更新期間**:舊版的 pod 不認得 `use_wui`,它若寫到某個 item(或舊版頁面的權限對話框按儲存),
  那個 item 的 WUI User 授權會掉。升完再把 WUI User 設回去即可;建議等全部 pod 換新再開始設 WUI User。
- **頁面存檔只限頁面自己的資料夾,由伺服器檢查**:沒有改檔權限的人透過頁面存檔時,請求帶 `X-Wui-Page`
  (頁面 `.ai.yaml` 的路徑,percent-encode 過),伺服器確認那是頁面、路徑在它的資料夾裡、不是設定檔本身才放行。
  有改檔權限的人不受這些限制。
- 頁面因為缺「使用 WUI」被拒時,403 的 `detail` 是 `{"error": "needs_use_wui", ...}`(原本是一句文字),
  頁面上方會出現「這個頁面需要 WUI User 權限才能操作。請 {擁有者} 把你加為 WUI User。」

**確認做完**(`rollout 後`):

1. 在一個 item 的分享設定裡,角色下拉選單有 **WUI User**;把一個測試帳號設成 WUI User。
2. 用那個帳號打開 item 的頁面:按鈕按得動(跑 workflow、存檔都成功);在檔案樹改檔或刪檔**會被拒**(403);
   Env 面板打得開,能填自己的值。
3. 用一個只有 Reader 的帳號按同一個按鈕:頁面上方出現「這個頁面需要 WUI User 權限才能操作。」和「申請存取」;
   按下去會說他已經在 workspace 裡、請擁有者把他加為 WUI User(這種申請不通知任何人,沿用 #968)。
4. 環境變數:一個沒設政策、item 有共用值的名稱,用一個自己也填了值的人去跑工具——拿到的是**他自己的**;
   在 Shared 分頁把它選成 Shared 後,拿到的是 item 的共用值。

**還是舊版 image 時**:角色清單沒有 WUI User;第 4 步不管怎樣都拿到 item 的共用值。

### 2026-11-04 · 6a3f330d · #998 瀏覽器帶來的 token 也會自動換新;workflow 改過,排程改用改它的人執行 {#pr-998}

**設定** — config 沒有新 key。要讓瀏覽器帶來的 token(`IRequestEnv` 的值)也自動換新,部署方在自己的
登入方式(`IEnvProvider`)上寫 `refreshes_seam = True`(預設 `False`)。
- **何時**:`rollout 前`,隨部署方自己的 provider 程式一起 build。
- **為什麼**:瀏覽器帶來的 token 存在平台給沒人在場的執行(排程、goal、重跑)用,以前快過期時平台不換,過期後那些執行就一直用過期的。
- **不做的症狀**:和以前一樣——那些執行的工具拿到過期 token、呼叫失敗,直到那個人再開一次網頁。
寫法與 rotation 的注意事項見 [擴充平台](extending-the-platform.md)「token 快過期時由平台換新的」一節。

**資料** — 不動,也不用回填。自動帶入值那一列(`PrivateSeam`)多一欄 `seen`(沒有索引),舊列讀出來是空的,
當作「列上的值就是請求上次說的值」。沒有 `Schema` 升版。

**k8s · CI 側** — 照常重 build、部署。manifest 沒改。

**行為改變,沒有開關**:

- **workflow 被改過,排程改用改它的人執行**(`docs/plan-seam-token-refresh.md` W1)。條件:改的人在 item 有 `execute`,
  而且是從認得出是誰的地方改——他剛在聊天裡送出的訊息請 AI 改(`save_workflow`／`write_file`／`edit_file`)、
  檔案編輯器存檔、檔案樹上傳、Workflows 面板的匯入、WUI 頁面的 `writeFile`(後四者都是檔案 PUT)、從範本複製。排程那一列的原因顯示「它跑的 workflow 是他改的」;**原本綁定的人和接手的人都收到通知**;
  同一個人改自己的 workflow 不通知;這樣轉交的列之後被改或刪,和「排程是他寫的」一樣悄悄收掉、不通知。以前這種情況綁定會在下一次觸發時被收掉,排程變成「沒有人」(只拿共用值和服務帳號)。
  沒有 `execute` 的人改,或從認不出是誰的地方改(goal 的自動回合、workflow 節點或排程自己的執行、exec、zip 匯入、
  檔案樹的複製／搬移、尋找取代、Run 附帶的上傳、刪除、超過 1 MiB 的 PUT),照舊在下一次觸發時收掉綁定並通知 workflow 被改了。
- **「先寫排程、後寫 workflow」的排程不再掉成沒有人**:寫 workflow 的那一刻,排程跟著寫的人走(同一個人就維持)。
  這是 AI 建排程最常見的順序,以前第一次觸發就把綁定收掉。
- **寫排程時 workflow 還解析不了,照樣認作者**(W4)。修好前不觸發;之後由上面那些地方修好,就用修的人;從其他地方修好
  就收掉綁定並通知。**升級前就因為這樣沒綁人的排程不會補綁**——要它用某人的身分,那個人在排程上按「用我的身分執行」
  (`rollout 後`;不按的症狀:照舊只拿共用值和服務帳號,`private_only` 的變數拿不到)。
- **瀏覽器帶來的值不再倒退**(S4):只有登入方式寫了 `refreshes_seam` 才會出現「平台換過」,沒寫的部署行為和以前一樣。
  寫了的話:瀏覽器下一次還帶同一個舊值時,工具拿到平台換好的;帶來和上一次不同的值(重新登入過)就用瀏覽器的;
  瀏覽器不再帶某個名稱,那個名稱照舊消失。
- **滾動更新期間**:
  - 舊版 pod 收到的請求會把自動帶入值整列覆寫回瀏覽器的值。refresh token 不 rotation 的系統,下次快過期時新版 pod
    會再換一次;**會 rotation 的系統這一次會被拒**,那個人會在聊天裡看到「登入 X」、或收到重新登入的通知,登入一次即可。
  - 舊版 pod 收到的 workflow 存檔不會轉交排程,之後的觸發(不論新舊 pod)照舊收掉綁定並通知;舊版 pod 收到的排程寫入,
    workflow 解析不了時照舊不認作者。等全部 pod 換新後再請大家改 workflow。

**確認做完**(`rollout 後`):

1. 帳號 A(有 `execute`)在某個 item 的排程上按「用我的身分執行」;換帳號 B(也有 `execute`)在檔案樹改那個排程跑的
   workflow 並存檔。用 A 看,排程那一列顯示「用 B 的身分執行（它跑的 workflow 是他改的）」;A 的通知裡有一則內文是
   「B changed the workflow “…”, so its schedule in … now runs with their values instead of yours.」,B 有一則
   「A schedule now runs as you」。
2. 在聊天裡請 AI「建一個每天早上跑的 workflow 並排程」,排程那一列顯示「用你的身分執行（排程是你寫的）」,不是「未指定」;
   隔天的執行沒有產生「workflow 被改了」的通知。
3. (有寫 `refreshes_seam` 的部署)等瀏覽器帶來的 token 快過期,跑一個用到它的工具:工具成功;再送一則訊息,
   工具仍成功,部署方的 refresh 端點只被叫一次。

**還是舊版 image 時**:第 1 步存檔後排程仍顯示 A,**下一次觸發後**變成「未指定」,A 收到的是 workflow 被改了的通知;
第 3 步部署方的 refresh 端點一次都沒被叫到,工具拿到的是瀏覽器帶來、沒換過的那顆(過期後就失敗)。

---

### 2026-11-04 · bd5f895f · #984 workflow 的執行只認自己 item 的網址；執行紀錄不再有自己的 CRUD 路由 {#pr-984}

**設定** — 無。

**資料** — 無。執行紀錄（`WorkflowRun`）的資料形狀沒變、沒有升版，不用跑 migrate。

**k8s · CI 側** — 只改後端，照常重 build、部署。

**行為改變，沒有開關**：

- **`/api/workflow-run/…` 整組路由拿掉了**，全部回 404：列表（`/data`）、單筆讀取、修改、刪除、revision 等等。
  它們是 specstar 替執行紀錄自動產生的，沒有任何權限檢查，任何人都能讀、改、刪任何 item 的執行。前端從沒用過。
  如果有外部腳本照 [#913](#pr-913) 的說明用 `GET /api/workflow-run/data` 列頁面工作，要改用
  `GET /api/a/<slug>/items/<item>/wui/jobs`。它只回這個 item 的頁面工作，每一筆是 `job_id`、`kind`、`name`、
  `state`、`output`、`error`；呼叫的人要有那個 item 的執行權限（跟查單一件 `…/wui/jobs/<job_id>` 一樣）。
  新路由要新 pod 上線後才有、舊路由在新 pod 上就沒了，所以分兩步：**rollout 前**讓腳本先打新路由、拿到 404 就退回舊的
  `/data`；**rollout 後**拿掉退回舊路由那段。只在 rollout 前直接換成新路由的話，rollout 途中打到舊 pod 會 404；
  rollout 後才換的話，打到新 pod 會 404。沒做的症狀：腳本拿到 404，列不到頁面工作。
- **帶執行編號的路由只認網址上那個 item 自己的執行**。用別的 item 的網址帶進來，取消回 204 但不會停掉那個執行（以前會停掉），其他都回 404，跟不存在的執行一樣。
  `…/runs/<id>/stream` 對不存在的執行也回 404 了（以前會退回訂閱 item 自己的串流）；前端不用這條，不受影響。

**確認做完**（`rollout 後`）：

- `curl -s -o /dev/null -w '%{http_code}\n' https://<host>/api/workflow-run/data`（帶任一個登入身分）印 `404`。
- 用有某個 item 執行權限的帳號打 `GET /api/a/<slug>/items/<item>/wui/jobs`：回 200，內容是 JSON 陣列；
  那個 item 沒有頁面工作時是 `[]`。

---

### 2026-11-05 · b1ec69f3 · #1004 skill hub 的更新說明與 item 裡的更新提醒 {#pr-1004}

**設定** — 不動。沒有新 key,也沒有開關。

**資料** — 不動,也不用回填。說明存在每一版的 git commit message,沒有新欄位、沒有 `Schema` 升版。
升級前發布的版本沒有說明,提醒裡寫「這一版沒有說明。」,旁邊是比較差異的連結。

**k8s · CI 側** — 照常重 build、部署。manifest 沒改。

**行為改變,沒有開關**:

- **發布 skill 的新版本要附更新說明**。`publish_skill` 從第二版起 `release_note` 是 `null` 或空白就不發布,
  而是把和目前版本的差異回給 AI,讓 AI 起草說明、問作者確認後再發布。第一版不用。
  呼叫 `publish_skill` 的自訂 skill 或 workflow 如果只傳 `name`,發布新版本時會停在「not published yet」。
  - **何時**:`rollout 後`,有這種呼叫的話改成兩步(先拿差異、再帶 `release_note` 呼叫)。
  - **為什麼**:裝了這個 skill 的人要靠說明判斷要不要更新。
  - **不做的症狀**:新版本一直沒發上去,AI 一直回「not published yet」。
- **item 裡會提醒 skill 有新版本**。打開 item 時標題列正下方出現一條提示列(「看更新說明」／「稍後提醒」;多個 skill 時合成一句,
  展開後每個一列,有「全部更新」,按下前先確認);
  Skills 面板那一列寫「有新版本 vN」,可以看每一版的說明;workspace 的 Skills 按鈕有數字徽章。「更新」只給有 `edit_content` 的人,「稍後提醒」固定 7 天,「略過這個版本」從第二次提醒起才有。
  稍後／略過存在使用者的瀏覽器,換瀏覽器或清掉網站資料就會再提醒一次。
- **版本紀錄依寫入時間排序**。以前依 backend 列出 revision 的順序編號,disk backend 上會整個反過來
  (最新的一版叫 v1、標成目前版本的是最舊的那版)。升級後重新編號,不用做任何事;
  Postgres 上原本的順序是否正確沒有驗證過,若曾經正確則看不出差別。
- **workspace 標題列收成「⋯」時,記號顯示在「⋯」上**(Skills 的更新記號、缺環境變數的記號都是)。
- **打開 item 就會讀一次 skill 清單**(以前只有打開 Skills 面板才讀;同一個 item 30 秒內不重讀),
  為了 Skills 按鈕上的數字。每個落後的 skill hub 副本多讀一次它的版本紀錄(每個 specstar revision + 幾次 git 呼叫)。
  沒有開關;落後的副本越多、版本越多越貴。
- **滾動更新期間**:舊版 pod 回的 skill 清單沒有 `updates`,那一列照舊只寫「skill 已變更」;舊版 pod 收到的
  `publish_skill` 不要求說明,照舊直接發布(那一版就沒有說明)。

**確認做完**(`rollout 後`):

1. 用帳號 A 在某個 item 發布一個 skill,在另一個 item(B)從 skill hub 裝它。
2. 回到 A 的 item 改那個 skill,請 AI 「發布新版本」:AI 先秀出草擬的說明、問要不要照這樣發布;確認後才發布。
   skill hub 那個 skill 的「版本紀錄」v2 底下有那段說明。
3. 打開 B(不用點任何東西):標題列正下方有一條「log-digest 有新版本 v2」,「看更新說明」展開後是第 2 步的說明;
   Skills 按鈕有數字 1;按「更新」後數字消失,提示列改成「已更新：log-digest」,按「關閉」收起。

**還是舊版 image 時**:第 2 步 AI 直接發布、不問說明;第 3 步沒有提示列、按鈕沒有數字,Skills 面板那一列只寫「skill 已變更」。

---

### 2026-11-05 · 18bb00dd · #1005 WUI 頁面用量：部署的頁面被多少人打開、被用來做了多少事 {#pr-1005}

**設定** — 無,config 沒有新 key。寫回間隔照工具統計,每 5 分鐘一次、關機時一次。

**資料** — 新增三個 model,不用回填:`WuiUsageDay`(每頁每天一列,各 pod 寫回時合併進同一列;索引 `item_id`、`day`)、
`WuiUsageTotal`(每頁一列,總覽卡片的「總共」讀它;索引 `item_id`)、`WuiRunUse`(頁面起的 run 跑完前的暫存列,跑完就刪;
跑到一半 pod 死掉、沒被結掉的 run 會留下它的那一列)。
三者都在 `spec.apply` 之後註冊,沒有 auto-CRUD 路由。**所有天數都保留,不會自動刪**——day 列的列數隨「部署過的頁面數 × 天數」
長,不隨流量、pod 數或重啟次數長。沒有 `Schema` 升版。

**k8s · CI 側** — 照常重 build、部署,**API 與所有 worker 一起換**。manifest 沒改。

- `blob-gc` worker 以 API 的組合建起(`__main__.build_app`),兩邊都註冊這三個新 model。滾動更新途中,新的 API 問到舊的
  `blob-gc` worker 時,worker 會拒絕那一輪(`blob-gc` job FAILED,log 列出這三個 model 名稱)——這是 `_check_registry`
  該做的事,worker 換完就好;舊的 worker 不會刪任何東西。
- `rollout 前`:部署頁的請求多帶一個 header `X-Wui-Deployed`。前面的代理(nginx ingress、公司的 proxy)如果只放行列出來的
  header,要把它加進去。**為什麼**:後端靠這個 header 知道一次使用來自哪個部署頁。**沒做的症狀**:卡片上「AI 代勞」一直是
  0 次,「訪客」照常增加(打開走 body,不靠 header)。

**行為改變,沒有開關**:

- `/wui` 總覽上,能改這個 item 的人(有 `edit_content`)會在每張卡片(和表格的那一列)看到兩行用量:「訪客」(同一人一天
  只算一次)、「AI 代勞」的次數與時間,全部和近 7 天各一組。其他人看不到這兩行。
- 「診斷 → 使用統計」頁多一個第三區「WUI 頁面」(superuser),跟頁面的時間範圍與 App 篩選。
- **只算部署連結(`/w/…`)**:在 item 裡打開頁面、按頁面上的按鈕都不算;頁面沒有 Deploy 也不算。
- **「總共」從這個版本上線那天起算**,以前的用量沒有紀錄,無法回補。
- 滾動更新期間,舊版 pod 收到的打開與使用不會被記;舊版的部署頁(瀏覽器還開著舊的前端)也不帶 header。全部換新、
  使用者重新整理後才完整。

**確認做完**(`rollout 後`):

1. 用一個 Deploy 過的頁面,從 `/wui` 卡片點開(新分頁的 `/w/…` 網址),按一個會跑工具的按鈕。
2. 等 5 分鐘(寫回間隔)後,用能改那個 item 的帳號重新整理 `/wui`:卡片上「訪客」至少 1,「AI 代勞」至少 1 次。
3. 用 superuser 打開「診斷 → 使用統計」:第三區「WUI 頁面」列著那一頁;點頁面名稱,側邊面板列出剛才那個帳號。
4. 從 item 的檔案樹打開同一頁再按一次:等下一次寫回後,數字沒有增加。

**還是舊版 image 時**:卡片上沒有用量那兩行,使用統計頁沒有第三區。

---

### 2026-11-05 · 1d2e37d2 · #1007 發布 WUI 會先問別人怎麼用；agent 能發布到新的 Agent Hub {#pr-1007}

**設定** — config 沒有新 key，也沒有改名或拿掉的 key。

**資料** — 不用跑 migrate，也不用回填。
- 新的一張表 `Published`（每個發布的 WUI 或 agent 一列）。以前 Deploy 的頁面那一列（`DeployedWui`）留著，
  讀出來當作「直接用我的 workspace」，在總覽照舊列出；那一頁再發布一次，舊列就換成新的。
- 每個 App 的 item 多四欄（`published_from` 有索引，`published_kind`／`published_path`／`published_title`），
  對話（`Conversation`）多一欄 `agent_path`（沒有索引）。舊列讀出來是空的，意思就是「不是副本」「不是測試對話」——
  查副本只看 `published_from` 等於某個發布的列，舊列本來就不該被找到，所以不用回填。沒有 `Schema` 升版。
- **空間**：用會複製的方式發布時，發布那一刻存一份 workspace 快照，算在**發布者**的磁碟用量；每一份副本是打開的人
  自己的 item，算在**他自己**的用量。`filestore.workspace_quota` 照樣管每一份。

**k8s · CI 側** — 照常重 build、部署。manifest、worker、probe 都沒改。**有 view plugin 在 `kinds` 裡宣告 `agent`
的部署**：`agent` 現在是平台自己的 view 種類（跟 `wui` 一樣），**新版拒絕開機**，錯誤訊息點名那個 plugin 的
`kinds`。`rollout 前`把那個 kind 改名（連同用它的 view 檔的 `view:`）；不改的症狀：新 pod 起不來、一直 crashloop。

**行為改變，沒有開關**：

- **Deploy 改名「發布 WUI」，按下去先問別人怎麼用這一頁**（每次一份／每人一份／大家一份／直接用我的 workspace），
  沒有預設。以前 Deploy 那一下的行為就是「直接用我的 workspace」。會複製的三種，網址是 `/open/…`，打開的人拿到自己的副本。
  發布要有那個 workspace 的 `change_permission`（以前 Deploy 是 `edit_content`）——只能改內容的協作者現在按下去會被拒；
  舊的 `POST`／`DELETE …/wui/deploy` 路由也改成要 `change_permission`，總覽上舊列的「下架」也是（有腳本直接打它的，
  換一個有這個權限的帳號；只能改內容的協作者看不到舊列的下架按鈕了）。
- **副本和快照算進個人磁碟額度，放不下就拒絕（507）**：打開時副本放不下打開的人的額度、發布時快照放不下發布者的額度，
  都在寫任何檔案之前拒絕。`per_user_resources.disk` 沒設的部署不受影響。
- **導覽列多一個入口「Agent Hub」**（`/agents`），在 WUI 旁邊。`agent.ai.yaml` 打開是 agent 面板，可以測試對話、發布。
- **WUI skill 只講頁面**；新增 `agent` skill（跟 `wui` 一樣，有註冊但沒有任何 App 宣告，App 要用就在 `agent.skills` 加一行）。
- **Shared 環境變數會跟著進每一份副本**（複製當下的值）。放在某個 workspace Shared 裡的個人 token，那個 workspace
  一旦用會複製的方式發布，就等於發給每一個打開的人——請大家把個人 token 放在「我的環境」。

**確認做完**（`rollout 後`）：

1. 帳號 A 在某個 item 寫一個 `page.ai.yaml`（`view: wui`），按「發布 WUI」：對話框四個選項都沒選、「發布」按不下去；
   選「每個人一份」＋「所有登入的人」發布，面板出現 `/open/…` 開頭的網址。
2. 帳號 B 打開 `/wui`：看得到那一頁，點下去先是「正在準備你的副本…」，接著是副本裡的頁面；B 的 App 首頁多一個 item。
   B 再點一次回到同一份（App 首頁沒有再多一個）；`/wui` 那一列顯示「2 次打開 · 1 人」。
3. A 在同一個 item 寫一個 `agent.ai.yaml`（`view: agent`、`title`、`instructions`），打開看到 agent 面板，按「測試對話」，
   旁邊開一個新對話、回答照 `instructions`；按「發布 agent」→「所有登入的人」→ 發布。
4. B 打開 `/agents`：看得到那個 agent；進去按「開始新對話」，落在一個上面寫「← 回到 Agent Hub」的對話，沒有「新對話」按鈕；
   回到那個 agent 的頁面，「我和它的對話」列著這一個和它的大小。

**還是舊版 image 時**：工具列的按鈕還叫「Deploy」，按下去直接出網址、不問；打開 `/agents` 會跳回首頁；`agent.ai.yaml` 打開是「Unsupported view kind: agent」。

### 2026-11-10 · 663f7bfd · #1013 請幫我查：搜尋目標由使用者選、AI 只建議；每個目標說明自己搜什麼 {#pr-1013}

**設定** — 沒有拿掉或改名的 key；`server.lookup_targets` 每一筆多兩個**選填**欄位，舊設定照樣開機、行為不變：
- `description`：這個目標搜什麼、關鍵字怎麼下。AI 用它挑目標，使用者在卡片上看到同一段——要寫成人看得懂的句子。
- `preview: false`：卡片不畫它的「在新分頁自己開」按鈕；交給小幫手時照樣可以選它。
- `url` 的檢查放寬：是一個網址（`scheme:` 開頭）且含 `{q}` 就好，不再限 `http(s)`；但 `javascript:`、`data:`、
  `vbscript:`、`file:` 一律拒絕開機。現有設定都是 http(s)，不受影響。

**資料** — 不用跑 migrate，也不用回填。小幫手的工作（`OutsideJob`）多兩欄 `target`、`target_url`，沒有 `Schema`
升版；舊列讀出來是空的。

**k8s · CI 側** — 照常重 build、部署。**要重新打包小幫手**：後端和小幫手的協定從 1 升到 2（工作改成帶「使用者選的
目標、已代入關鍵字的網址」）。
- `rollout 後`立刻用 `scripts/pack_ai_workspace_helper.py` 打包新版，放進 `server.ai_workspace_helper_dir`，請使用者
  重新安裝。為什麼在 rollout 後：新版小幫手接到舊後端的工作沒有網址可開，每次搜尋都會失敗。
- 不做的症狀：舊版小幫手每個請求都被拒（426），視窗說要更新、卡片看成小幫手沒連線，只能自己查。
- 部署前已交給小幫手、還沒查完的搜尋，新版小幫手接到會失敗，卡片說「這個搜尋是更新前送出的,請在卡片上再按一次」。

**行為改變，沒有開關**：
- **交給小幫手查時，卡片多一組「搜尋目標」可選**，預設選清單**第一個**，按鈕寫的是選中的那個（「{name} search」）。
  以前小幫手固定用 Google，清單沒有 Google 才用第一個——**有列 Google 但不是第一個的部署**，小幫手預設的目標會變；
  要維持就把 Google 移到第一個。
- AI 會建議一個目標，卡片在那個選項旁標「AI 建議」，但不會替使用者選。
- `lookups/` 存檔的檔頭記下用的是哪個目標（「- 用:…」），交給小幫手的也一樣。

**確認做完**（`rollout 後`，小幫手換成新版之後）：

1. 設兩個目標，第二個有 `description`、`preview: false`。在聊天裡請 AI 查一個只有第二個目標查得到的東西：卡片的
   「搜尋目標」列出兩個、各自下方是說明，第一個是選中的，AI 建議的那個旁邊有「AI 建議」。
2. 選第二個、打關鍵字、按「{第二個} search」：小幫手視窗顯示「正在搜尋（{第二個}）」，查回來的檔案檔頭有「- 用:{第二個}」。
3. 把小幫手關掉、重新整理：自己查的按鈕只有第一個（在新分頁開），第二個（`preview: false`）沒有按鈕。

**還是舊版 image 時**：卡片沒有「搜尋目標」，小幫手固定用 Google；新版小幫手接到工作會失敗（沒有網址可開）。

### 2026-11-10 · 05db03f7 · #1018 使用者在「沙盒」面板自己調一個 item 的硬碟大小 {#pr-1018}

**設定** — 沒有新 key。**行為跟著既有的 `resources.per_app.max.disk` 走**：有設它的部署，使用者可以把單一 item
的硬碟調大到它為止；沒設的部署，天花板就是 App 的值，只能維持原樣（跟 CPU／記憶體同一條規則，#967）。
- `rollout 前`（只在你想讓使用者把 item 調大時）：在 `config.yaml` 設 `resources.per_app.max.disk`（例如 `20G`）。
  **為什麼**：它就是一個 item 能調到的最大值。**沒做的症狀**：面板上「這個 App 最多 X」的 X 是 App 的預設大小，
  使用者調大也不生效。

**資料** — 每個 App 的 item 多一個選填欄位 `sandbox_disk_bytes`（`null` = 沒人設定，用 App 的大小），既有資料
直接讀成 `null`，沒有 `Schema` 升版，不用跑 migrate。

**k8s · CI 側** — 照常重 build、部署。manifest 沒改。

**行為改變，沒有開關**：
- item 的「沙盒」面板多一個「硬碟」欄位，有 `change_permission` 的人可以改。必須大於目前已用量（等於也不行；清除回到 App 的大小不檢查）；存下立刻生效
  （下一次寫入就用新上限），沙盒執行中也能改——不像 CPU／記憶體要先關閉沙盒。
- 是**上限不是預留**：各 item 的設定加起來可以超過個人額度（`per_user.disk`），每次寫入照樣檢查個人額度。
- 面板對 item 的 owner 顯示「你的個人額度還剩 X」；其他人看不到（那是 owner 所有 item 的加總）。
- 新路由 `PUT /a/<slug>/items/<item>/disk`（body `{"disk": "5G"}`，`null` = 回到 App 的大小）。
- 發布出去的副本沿用來源 item 的硬碟設定（副本的檔案就是來源的檔案）。

**確認做完**（`rollout 後`）：
1. 用 item 的 owner 打開一個 item 的「沙盒」：硬碟欄位寫「已用 X · 這個 App 最多 Y」，Y 等於
   `per_app.max.disk`（沒設時等於 App 的大小）。
2. 輸入比已用量小的值：欄位下出現紅字「要大於已用的 …」，「儲存」是灰的。
3. 輸入比預設大、比 Y 小的值並儲存：對話框下方的「已使用 … / …」立刻變成新的上限。

**還是舊版 image 時**：面板沒有硬碟欄位，也沒有 `PUT …/disk` 這條路由。

### 2026-11-12 · 1f0056c8 · #1021 拿掉「問外部AI」(`ask_ext_ai`);搜尋目標各自的長度上限 {#pr-1021}

**設定** — 拿掉 `server.ext_ai_enabled`。
- `rollout 前`:設定檔裡有 `ext_ai_enabled` 這一行的,不管寫 `true` 還是 `false`,都要刪掉。為什麼:loader 拒絕
  不認得的 key。不刪的症狀:新版開不了機,錯誤訊息是 `unknown key 'server.ext_ai_enabled'`,pod 一直 crashloop。
- 沒寫過這一行的部署(它預設關著)什麼都不用做。
- 新的選填欄位 `server.lookup_targets[].max_words` / `max_cjk`(AI 建議的搜尋最多幾個詞/幾個中日韓字,`0` = 不限)。
  沒寫就是原本的 10 / 40,所以不設什麼都不變;要讓某個目標收整句問題(例如公司的網頁 AI),在那一筆寫 `0`。
  寫成負數、小數、`true` 或字串,開機失敗:`server.lookup_targets[N].max_words must be a whole number, 0 or more`。
- 要設的話,`rollout 後`才加。為什麼:舊版 loader 不認得這兩個 key。不照做的症狀:還在跑舊版 image 的 pod(rollout
  途中,或回滾後)開不了機,錯誤訊息是 `server.lookup_targets[0] has unknown key 'max_words'`。要回滾,先把它們從設定拿掉。

**資料** — 不用跑 migrate,也不用回填。已存的 `ask_ext_ai` 小幫手工作照樣讀得出來,只是不會再有新的;聊天紀錄裡舊的
「問外部AI」卡片顯示成一般的工具紀錄(「使用工具」),不再是卡片。

**k8s · CI 側** — 照常重 build、部署。manifest、worker、probe 都沒改。
- 小幫手:`rollout 後`照常重新打包、請大家重裝(新版沒有這個功能)。打包指令拿掉了 `--ext-ai-site`,還帶著它會被
  拒絕(`unrecognized arguments`)。後端和小幫手的協定號沒變,舊版小幫手照常能用,它多回報的 `ext_ai` 欄位會被忽略。

**行為改變,沒有開關**:聊天裡的 AI 不再有 `ask_ext_ai` 這個工具,卡片上也不會再出現「問外部AI」。要問公司的網頁 AI,
把它設成「請幫我查」的一個搜尋目標(`max_words: 0`、`max_cjk: 0`);那個網址交給小幫手後怎麼問,是小幫手裡的事。
AI 工具說明裡每個目標後面多了它的長度上限(沒設的寫 10 個詞、40 個中日韓字,和以前的規則一樣)。

**確認做完**(`rollout 後`):

1. 新 pod 都起得來、ready;log 裡沒有 `unknown key`。
2. 在聊天裡請 AI「去問外部 AI」:AI 只會出「請幫我查」的卡片,沒有「問外部AI」卡片。
3. 打開一個以前用過「問外部AI」的對話:那一筆顯示成一般的工具紀錄,頁面不會壞。

**還是舊版 image 時**:設定裡已經刪掉 `ext_ai_enabled` 也沒關係(舊版預設就是關的);但設定裡**不能有** `max_words` / `max_cjk`(見上)。

---

### 2026-11-12 · 00eb2640 · #1022 WUI 舊副本會說「有新版」，使用者可以自己換新版 {#pr-1022}

**設定** — 沒有新 key。

**資料** — 每個 App 的 item 多一個選填欄位 `published_version`（副本做出來時那次發布的時間，`0` = 沒記），既有資料
直接讀成 `0`，**這樣的副本改用它的建立時間來比**。沒有 `Schema` 升版，不用跑 migrate。

**k8s · CI 側** — 照常重 build、部署。manifest 沒改。

**行為改變，沒有開關**：
- **上線當下就會出現提示**：在某個 WUI 最後一次重新發布**之前**做出來的副本（每人一份／每次一份／大家共用一份），打開時
  頁面和 workspace 頂端會顯示「這個頁面有新版（M/D 發布）」。**為什麼**：之前這些人永遠停在舊版、也沒有人告訴他們。
  使用者可能會來問這是什麼——答案是 `docs/wui.md` 的「舊副本會說有新版」。
- 重新發布時，對話框的「這次改了什麼」會預先填好 view 檔 `publish:` 裡的 `note:`（skill 擬的）；同一句發布過就不再填。
- 按〔換新版〕會**多做一份副本**，算在使用者自己的硬碟額度；舊的留著改名「（舊版）」。空間不夠時可以選〔刪掉這份並換新版〕，
  那是**永久刪除**（跟刪 item 同一個流程），確認框會講清楚。
- WUI 重新發布（會複製的三種）的對話框多一欄「這次改了什麼（選填）」。
- 新路由 `GET`／`POST /a/<slug>/items/<item>/published-update`。
- 刪 item 的整套清除流程抽成一個共用函式（換新版的「刪掉這份」用它）；刪 item 本身的行為不變。

**確認做完**（`rollout 後`）：
1. 用帳號 A 發布一頁 WUI，選「每個人一份」；帳號 B 打開連結，拿到自己的副本。
2. A 改那一頁、重新發布，在「這次改了什麼」寫一句話。
3. B 再打開連結：頁面頂端出現「這個頁面有新版（M/D 發布）：〈那句話〉」；按〔換新版〕會進到新的一頁；B 的 App 首頁裡
   原本那份改名「…（舊版）」，另外多一份新的。
4. 再開一次連結：直接進新的那份，不再有提示。

**還是舊版 image 時**：舊副本沒有任何提示；WUI 重新發布的對話框沒有「這次改了什麼」。

---

### 2026-11-17 · 4b7459dc · #1024 第三方工具用自己的身分執行；工具自己的帳密不再寫在程式裡 {#pr-1024}

⚠️ **要先在 staging 驗過**（清單在最後）：這次改的是 sandbox-host 怎麼執行第三方工具，單元測試證明不了核心真的這樣做。

**設定** — app 的 `config.yaml` 沒有新 key。sandbox-host：
- `SANDBOX_HOST_TOOL_SECRET_KEY_FILE`（選填，`rollout 前`，**只在**有工具用 `"secret": true` 時才需要）：指向掛進 pod 的
  私鑰檔。**為什麼**：工具自己的帳密是用這把鑰匙的公鑰加密的。**沒做的症狀**：那些工具每次呼叫都 exit 3，訊息寫
  「this deployment has no key」。設了卻讀不到，host 開不了機（log 有 `tool secret key`）。做法見 `deployment.md` §15.10。
- **沒有新的 uid 範圍設定**：工具身分從既有的 `SANDBOX_HOST_UID_MIN..MAX` 借，`SANDBOX_HOST_UID_MIN` 那個號碼當工具群組。
  範圍**少於三個號碼**時 host 開不了機（訊息指名 `SANDBOX_HOST_UID_MIN`）；以前兩個號碼可以跑兩個沙盒，現在一個都不行。

**資料** — 不用 migrate。host 上已經解開的第三方 bundle，新版 host **啟動時自動**改成只有工具群組讀得到。

**k8s · CI 側**
- ⚠️ **順序：先升 app（所有 pod ready），再升 sandbox-host。回滾反過來：先 host、再 app。**
  **為什麼**：新 host 把第三方 bundle 關成只有工具群組讀得到，而只有新 app 會說「這是工具，用工具身分跑」。
  **沒照做的症狀**：新 host 配舊 app（滾動的空檔、或只回滾 app）時，**每一支第三方工具都 Permission denied**。
  新 app 配舊 host 沒事：舊 host 忽略那個欄位，照舊用沙盒身分跑。
- **回滾 host 時**，如果 `SANDBOX_HOST_TOOLS_DIR` 在持久化 volume 上（預設不是），舊 host 會沿用已改權限的 bundle →
  Permission denied；回滾後清掉 `<tools dir>/ext/`。
- **builder 映像要重 build、發新 tag，請工具作者改用新 tag**（`rollout 後`）。**為什麼**：只有新 builder 認得
  `env.json` 的 `"secret": true`。**沒做的症狀**：用舊 builder 的作者寫了 `secret`，build 照樣綠燈，但值沒被封進去，
  名字還會以一般變數出現在使用者的環境變數面板上。
- **混用版本時**（只影響用了 `"secret"` 的工具）：舊 host 回給 app 的資料不帶 `secret` 標記，app 會把那個名字當一般變數
  放進面板。用 `secret` 的工具要等 app 和 host 都升完。
- 要讓作者用 `"secret": true`：產生金鑰對、私鑰掛進 sandbox-host、公鑰設成 GitLab **group** 的 CI/CD 變數
  `TOOL_SECRET_RECIPIENTS`（`deployment.md` §15.10）。沒有作者要用時可以晚點做。
- **容量**：每個沙盒佔池子兩個 uid。預設池約十萬，不用動。

**行為改變，沒有開關**（只影響第三方工具與 `{artifact: …}` 的 view plugin；內建工具、`python`、`{bundle: …}` 的 view plugin 不變）：
- 第三方工具用每個沙盒另一個 uid 執行；AI 讀不到它的檔案，也看不到它執行中的環境變數。
- host 只接受「工具自己的 launcher + 指令名 + 參數」形式的工具執行請求，其他（包括 AI 自己打 host API）一律 exit 126。
- AI 在 shell 直接讀或跑 `/.tools/<第三方工具>/…` 會 Permission denied，結果開頭說明「only through its tool call」。
- 第三方工具只用自己打包的套件，`PATH` 是系統的；使用者設的變數裡會改變載入、流量或信任的（`PYTHON*`、`LD_*`、
  `HOME`、`PATH`、`TMPDIR`、`OPENSSL_*`、`SSL_*`、`*_PROXY`、`GIT_*`、`PIP_*`、`UV_*`、`NODE_*` 等）不再傳給它。
- 第三方工具出錯時，traceback／exception group／SyntaxError／warning 裡引用的原始碼行會拿掉（stderr 補一行說明）；
  workspace 環境變數設 `TOOL_DEBUG=<工具名>` 就不拿。聊天的「設定變數」卡片不會向使用者要 `TOOL_DEBUG`。
- 工具印出自己的帳密一律換成 `***`（多行的值逐行遮）。標成 `secret` 的變數不在環境變數面板，卡片也不會要它。
- 第三方工具的暫存檔（`TMPDIR`）在它自己的私有目錄，AI 讀不到；工具**留在工作區**的檔案是它的輸出，AI 讀得到。
- **每次第三方工具呼叫前後各掃一次工作區**（不用 root：呼叫前以沙盒身分放寬它的資料夾與群組可讀的檔案，
  呼叫後以工具身分放寬工具自己的檔案）。工作區檔案多時會慢一點。AI 設成 `600` 的檔案工具讀不到；AI 可以讀、改、
  刪工具寫的檔案，但不能 `chmod` 它們。
- **使用者設的 proxy／CA 變數不再交給第三方工具**。需要的部署請設在 sandbox-host pod 的環境變數（`rollout 前`）。
  **沒做的症狀**：原本靠使用者設 `HTTPS_PROXY` 才連得出去的工具會連線失敗。作者在 `env.json` 宣告這類名字，
  build 會失敗並指名。

**確認做完**（`rollout 後`，在 staging）：
1. `curl <host>/healthz` 的 `capabilities` 有 `tool-identity`。
2. 開一個有第三方工具的 item，讓 AI 呼叫那支工具：照常有結果。
3. 請 AI 執行 `id -u`，再呼叫一支會印出 `id -u` 的第三方工具（或請作者暫時加一個）：兩個數字不同。
4. 請 AI 執行 `cat ../.tools/<第三方工具>/launch`：Permission denied，結果開頭有「only through its tool call」那句。
5. 請 AI 執行 `cat ../.tools/sci-plot/launch`（任一支內建工具）：讀得到——內建工具沒變。
6. 讓工具在 workspace 寫一個檔，再請 AI 讀、修改、刪除它：都成功（`chmod` 會失敗——AI 不是擁有者，預期如此）。
7. 請 AI 解壓一個 zip（或 `mkdir d && chmod 755 d`），再讓工具寫檔進那個資料夾：成功。
8. 讓 item 閒置到沙盒被回收、再打開（從備份還原），重複第 6、7 步：都成功。
9. （有設金鑰時）用一支 `"secret": true` 的工具：它拿得到值；輸出裡值是 `***`；環境變數面板沒有那個名字。

**還是舊版 image 時**：host 舊、app 新——第三方工具照舊用沙盒身分執行（`tool` 被忽略），AI 仍讀得到工具檔案；
`"secret"` 的值 host 不會解開。app 舊、host 新——第三方工具 Permission denied（見上面的順序）。

### 2026-11-18 · d3836d25 · #1026 第三方工具有自己的標題與描述 {#pr-1026}

**設定** — 沒有。

**資料** — 不用跑 migrate。已發布的工具沒有標題，照舊顯示 id 轉出來的字（`rca-tools` →「Rca Tools」），等作者發新版。

**k8s · CI 側** — app 和 sandbox-host 照常重 build、部署；manifest、worker、probe 都沒改。
- **builder 映像要重 build、發新 tag，請工具作者改用新 tag**（`rollout 後`）。**為什麼**：只有新 builder 會讀
  `[tool.ai-workspace].title`，並把標題、描述寫進 bundle 給 MCP 用。**沒做的症狀**：作者寫了標題，build 照樣綠燈，
  但 CI log 那一行沒印出標題，工具面板上還是 id。
- **混用版本時**：舊 host 不把標題轉給 app，面板顯示 id，等 host 升完就好；舊 app 收到 host 多給的標題會略過。
  新 builder 做的 manifest 多一個選填 `title`，舊 app／舊 host 讀它只是略過（`format_version` 沒升）。
- **告訴工具作者**加標題（`rollout 後`、換好 builder tag 之後）：pyproject 加 `[tool.ai-workspace] title = "…"`、
  `[project] description` 也請填（`docs/tool-authoring.md` §1）。**為什麼**：標題只有作者寫得出來，平台不會替他們補。
  **沒做的症狀**：工具面板照舊用 id 轉出來的字（「Rca Tools」）當名字，描述那一行空著。

**行為改變，沒有開關**：
- 工具面板裡，工具的名字改寫作者的標題（沒有就照舊用 id 轉出來的字），**下面多一行作者的 `description`**
  （最多兩行，滑鼠停上去看完整的）：一個工具在面板上有兩個以上指令、收成一組時畫在組的標題列下面；只有一個指令時
  畫在那一列的名稱下面。已經寫了 `description` 的工具，app 一升級就會出現這一行。環境變數面板的區塊標題也改用作者的標題。
- AI 讀到的工具說明從 ``From the `rca-tools` tool bundle`` 變成 ``From the 「標題」 tool bundle (`rca-tools`)``（有標題時）。
- 工程師用 bundle 裡的 `mcp` 接自己的 Claude Code 時：`serverInfo` 從固定的 `tool-bundle` / `1` 變成工具的名稱與版本；
  有描述就帶 `instructions`；有標題、且協商成 `2025-06-18` 時帶 `title`（`2024-11-05` 沒有這個欄位）。協定版本照 MCP 的
  規則協商：支援 `2025-06-18` 與 `2024-11-05`，客戶端要別的版本就回不比它新的裡面最新的那一個（要 `2025-03-26` 的拿到
  `2024-11-05`，和以前一樣）。只對用新 builder 做出來的 bundle 生效。

**確認做完**（`rollout 後`）：
1. 打開一個有第三方工具的 item 的工具面板：已寫 `description` 的工具，名字下面有那一行描述（多個指令的在組的標題列下面，
   一個指令的在那一列下面）。
2. 請一位作者用新 builder tag、加上 `title` 發一版：CI log 那一行印出標題；app 的工具面板（等 host 解析到新版後）
   那一列寫的是標題，不是 id。
3. （選做）用那一版 bundle 的 `mcp` 接 Claude Code：`/mcp` 看得到工具的名稱與標題。

**還是舊版 image 時**：工具面板沒有描述那一行，標題列是 id。

### 2026-11-18 · #1027 工作流程步驟可以寫 item 選單打得開的工具 {#pr-1027}

**設定** — 沒有新 key，沒有改預設值。

**資料** — 不用 migrate。

**k8s · CI 側** — 沒有要做的事。

**行為改變，沒有開關**
- **存工作流程**（AI 的 `save_workflow`）：步驟的 `tools:` 改成對照 App 的工具清單（`app.json` 的 `agent.tools`）。
  以前對照的是 profile 的**預設**清單，所以在 item 工具選單手動打開、聊天用得到的工具，寫進工作流程反而被擋
  （`outside the profile's allowed tools`）。現在擋的只有 App 根本沒有的工具，訊息改成「not one of this App's tools」。
- **複製工作流程範本**：除了上面那條，還看這個 item 的工具選單現在開著哪些。App 有但這裡沒開的，範本清單會標不相容，
  原因寫「switched off in this item — switch it on in the item's tool picker first」；在選單打開後就能複製。
- **執行時沒變**：步驟寫了 item 選單沒開的工具，照舊在那一步拿不到、只在 log 留
  `workflow node: tools not held by this item, dropped`。

**確認做完**（rollout 後）— 開一個 playground 的 intake item（它預設沒開 `exec`，也沒開 `save_workflow`），先在工具選單打開
`save_workflow`，再請 AI 存一個步驟用到 `exec` 的工作流程：存得進去，不再出現 `outside the profile's allowed tools`。

### 2026-11-18 · #1032 開機不再等第三方工具預熱 {#pr-1032}

**設定** — 沒有。

**資料** — 不用 migrate。

**k8s · CI 側** — 沒有要做的事。readinessProbe 不用改：pod 會比以前早 ready。

**行為改變，沒有開關**
- 開機的「tools: warm third-party bundles」不再擋開機，改在背景跑。**為什麼**：它向 sandbox host 發的請求沒有讀取期限，
  曾有一次打到處理中途死掉的 host，開機乾等 404 秒（其餘步驟 0.2 秒）。
- 開機 log 改成 `→ tools: warming third-party bundles in the background`；`lifespan: third-party tools warmed, N unavailable`
  會在 pod ready **之後**才出現。整個預熱失敗時改記 `lifespan: warming third-party tools failed`（附 traceback），不再讓開機失敗。
- **副作用**：剛開機時，第一個用到 host 從沒抓過的新版 bundle 的 turn 要自己等下載（以前開機時就先下載好）。
- 每個 turn 開頭問 host 要工具的那個請求**沒有改**，仍然沒有讀取期限。

**確認做完**（rollout 後）— 看新 pod 的開機 log：`warming third-party bundles in the background` 之後的步驟緊接著跑完、
pod 很快 ready；稍後出現 `third-party tools warmed, N unavailable`。

### 2026-11-19 · 12dbcb53 · #1034 這一輪要回答的訊息也帶上發話人的名字 {#pr-1034}

**設定** — 沒有。

**資料** — 不用 migrate。存下來的訊息沒變，前綴只加在送給 AI 的那份。

**k8s · CI 側** — 沒有要做的事。

**行為改變，沒有開關**
- 人說的話送給 AI 時，**這一輪要回答的那一則**也加 `[姓名 (handle)]: `（App 聊天、知識庫聊天都是）。以前只有歷史訊息和插話有，
  這一則沒有，AI 看到的訊息有些有名字、有些沒有。**為什麼**：讓 AI 讀得出每一則話是誰說的，不必靠系統提示那一句猜最後一則是誰。
- 前綴貼在使用者自己的話上，排在平台接在前面的區塊（context 檔案、技能索引、套用的技能、標記、知識庫卡片、知識圖譜）**之後**。
  插話和排隊訊息以前把前綴加在整段（含這些區塊）最前面，現在也一樣改成貼在使用者的話上。
- 系統提示的那一句從 "each earlier user message is prefixed …" 改成 "each message a person wrote is prefixed …"。
- 目標自動推進那一輪（`[goal] …`）和 workflow 步驟的指令不加前綴：不是人說的話。以前它們在**自己那一輪**沒有前綴，
  到了之後的歷史裡卻被冠上設定者的名字；現在歷史裡也不加（看存下來訊息的 `driven_by`）。
- **副作用**：每一輪送給模型的文字多幾個 token（一個名字加 handle）。

**確認做完**（rollout 後）— 送給模型的原文在聊天畫面和 Agent log 上看不到（那裡顯示的是存下來的訊息，本來就沒有前綴），
要看 app 自己的 LLM 呼叫紀錄（`observability.llm_log`，預設開，`logs/llm/<日期>/`，每筆的 `request` 就是送出的內容）：
1. 兩個人在同一個 item 各問一題。第二個問題那筆紀錄的最後一則 user 訊息裡，他問的那句話前面是 `[他的姓名 (handle)]: `
   （訊息開頭可能先是 context 檔案或技能索引的區塊，名字在這些區塊之後）。
2. 設一個會自動推進的目標，讓它推進兩輪：兩輪的紀錄裡 `[goal] …` 前面都沒有人名，第二輪歷史裡的第一輪也沒有。

部署關掉了 LLM 呼叫紀錄（`WORKSPACE_LLM_LOG=0`）時，這個改動只由測試證明，不必另外確認。

### 2026-11-20 · bdc2d10a · #1037 遙測事件只留 14 天 {#pr-1037}

**設定** — 新 key `observability.telemetry.keep_days`，**預設 14**（`docs/configuration.md` §12）。
- **預設會開始刪資料**：`telemetry-event`（遙測面板與 `/monitor` 讀的表）裡超過 14 天的列會被永久刪除，
  包括 `/monitor/summary` 用的 `mirror` / `restore` / `ws_census` 統計。
- 想維持舊行為（全留）就設 `0`（`rollout 前`）。**為什麼**：這張表每次 LLM 呼叫都存一份送進模型的完整對話，
  從來沒有清，曾長到約 200 GB。**沒設的症狀**：rollout 後幾分鐘內就開始刪 14 天前的資料。

**資料** — 不用跑 migrate。下面的 SQL 只適用 **Postgres 後端**（設了 `filestore.pg_dsn`、沒設 `filestore.disk_root`）；
disk 後端沒有這些表，刪掉的列就是刪掉檔案，空間直接回來。
- **先建索引**（`rollout 前`，Postgres 才需要）：
  ```sql
  CREATE INDEX CONCURRENTLY IF NOT EXISTS idx_telemetry_event_meta_created_time
    ON telemetry_event_meta (created_time);
  ```
  **為什麼**：清除每一批都用 `created_time` 找最舊的列。specstar 0.13.0a2（目前鎖的版本）自己建的 `idx_created_time`
  用固定名稱，而 Postgres 的索引名稱整個 schema 共用，所以只有第一張建立的 meta 表真的有，`telemetry_event_meta` 沒有。
  名稱刻意用 specstar 0.13.0a5 起的命名（`idx_<表名>_<欄位>`）：之後升到那一版，開機補索引時認得它、不會再建一份重複的。
  **沒建的症狀**：清除照樣正確，但每一批（10 分鐘裡每二三十秒一批）都整張掃過 `telemetry_event_meta`，
  把共用 Postgres 的快取洗掉。`CONCURRENTLY` 不鎖表，服務運作中可以跑；不能放在交易裡。
  表裡已經積了很多的話，**先**跑下面的 `TRUNCATE`，索引就幾乎不用時間建。
- 清除是 `blob-gc` 佇列上的 job（`telemetry-purge`）：API 開機後馬上提出一次、之後每 10 分鐘一次（多個 pod 同一個 10 分鐘只提一次），
  由消費 `blob-gc` 的那個 process 執行（`rca-worker-blob-gc`，或 `server.run_consumers` 開著的 API）。上一次還在跑時的要求會併掉，
  所以有積壓時大約每 20 分鐘跑一次。
- 每批 500 列、從最舊的刪起，跑滿 10 分鐘就停（跑完手上那一批才看時間，所以會稍微超過）。這段期間 blob GC 的 reconcile 排在它後面，
  最多等一次清除的時間。
- **很慢，積壓請不要靠它清**：在本機 Postgres 實測每列約 45 ms（每做一件事都重新連線，刪除時還會讀出每個版本的內容），
  一次 10 分鐘約 1.3 萬列，換算每小時約 4 萬列；線上通常更慢。上線時表裡已經積了很多（例如上百 GB），
  請用下面的 `TRUNCATE` 一次清掉，清除 job 只負責之後每天超過 14 天的那一份。
- **Postgres 不會自己把空間還給系統**：刪掉的列空間會被之後的寫入重複使用，但表檔大小不會縮。
  要立刻縮小（選做，`rollout 前或後` 都可以），二擇一：
  - **全部清掉**（最快、立刻還空間，不必 `VACUUM`；這張表全部紀錄都會不見）：
    ```sql
    SET lock_timeout = '5s';
    TRUNCATE telemetry_event_resource_index, telemetry_event_resource_data, telemetry_event_meta;
    ```
    然後重啟會寫遙測的三個 deployment（`kubectl rollout restart deployment/rca-app deployment/rca-worker-blob-gc
    deployment/rca-worker-chat-video`）。**為什麼**：沒重啟的 process 會從原本很大的事件序號往上加；之後才重啟的，
    是從當時表裡最大的序號接下去，如果那時表裡還沒有那些 process 寫的新列，就幾乎從 0 起算。
    遙測面板的「最近事件」照序號取最大的，後者的事件就一直排在後面、看不到。
  - **讓清除 job 刪完之後**再 `VACUUM FULL telemetry_event_resource_data;`（會鎖表、需要和剩下資料一樣大的額外空間，挑沒人用的時候）。
- 表名是 specstar 依 model 名稱產生的（`telemetry-event` → `telemetry_event_…`）。

**k8s · CI 側** — 沒有新 worker 或 probe：跑在既有的 `rca-worker-blob-gc` 上（`workers.yaml` 只改了一行註解）。
rollout 時正在跑的清除會在 `terminationGracePeriodSeconds`（120 秒）後被中斷：已刪的就是刪了，沒刪到的下一次接著清。
**沒有 `blob-gc` worker、API 也不消費 `blob-gc` 的部署**：清除 job 會一直停在 pending，資料照樣長（blob GC 本身也一樣不會跑）。

**行為改變，沒有開關**
- 事件的排序序號（`seq`）開機時改從表裡**最大的序號**往下接，不再用列數。**為什麼**：刪掉舊列後列數會比最大序號小，
  用列數接續會發出和保留下來的列重複的序號，遙測面板的「最近事件」就會顯示舊事件而不是新的。

**確認做完**（`rollout 後`）
1. `rca-worker-blob-gc` 的 log 出現 `blob-gc: telemetry purge removed N rows older than …`（all-in-one 部署則在 API 的 log）。
   後面帶著 `(time budget spent, more may remain: the next ask continues)` 表示這次可能沒清完；穩定之後這段應該不再出現。一直出現就是寫入比清除快（清除每小時約 4 萬列）：調小 `keep_days` 沒有用（穩定時每天跨過期限的量就是每天寫入的量），請改成定期用上面的 `TRUNCATE` 清。這個模組現在自己掛 stdout handler，所以 INFO 印得出來，同一個 worker 的 `blob-gc: reconcile complete …` 也會一起出現。
2. （Postgres）索引在而且有效：`SELECT indisvalid FROM pg_index WHERE indexrelid = 'idx_telemetry_event_meta_created_time'::regclass;`
   回 `t`。回 `f` 表示建到一半被中斷（`IF NOT EXISTS` 重跑會直接跳過它），先
   `DROP INDEX CONCURRENTLY idx_telemetry_event_meta_created_time;` 再重跑建索引那句。
3. 一兩天後在 Postgres 看這張表沒有再長：
   ```sql
   SELECT relname, pg_size_pretty(pg_total_relation_size(oid)) FROM pg_class
   WHERE relkind = 'r' AND relname LIKE '%telemetry_event%';
   ```

### 2026-11-20 · 33ddf0a5 · #1039 很長的對話只畫頭尾，中間收起 {#pr-1039}

**設定** — 沒有新 key，也沒有可關掉的開關。

**資料** — 不用跑 migrate；資料和 API 都沒變，只改了前端畫哪些列。

**k8s · CI 側** — 無。

**確認做完**（`rollout 後`）：
- **行為改變、沒有開關**：一個對話超過 1100 列時（問話、回答、工具卡、通知、錯誤、workflow 步驟等，畫面上的每一列都算），
  App 聊天、知識庫聊天和底部面板的 Agent log 分頁，都只畫最上面 100 列和最新 1000 列，中間收在「中間還有 N 則未顯示」後面。
  底部面板的 output / run history 分頁一樣，但算的是工具呼叫（output 只算有輸出的），超過 1100 個才收。
  收起的超過 1000 則時，兩頭各一個按鈕、一次再顯示 1000 則；不超過 1000 則時只有一個「顯示其餘 N 則」。
  **為什麼**：整串都畫時，很長的對話打不開（本機 20000 則要 12.7 秒、40 萬個 DOM 節點）。
  **會被誤會成的症狀**：使用者用瀏覽器 Ctrl+F 找不到很舊的訊息，或以為中間的訊息不見了。
  資料都還在，按收起條上的按鈕就會畫出來。
- 打開一個超過 2100 列的對話，看到收起條，按「↑ 再顯示更早的 1000 則」後剛才看的那則留在原位，就是新版（1101 到 2100 列的對話只會看到一個「顯示其餘 N 則」）。

### 2026-12-07 · 78f3fa53 · #1043 備份看得見；`node_modules`／`.venv` 不再備份、改成重建 {#pr-1043}

大部分只影響 `sandbox.kind: http` + host 管的 NFS 存檔（`SANDBOX_HOST_NFS_ROOT`）：時間戳記、
WARNING、檢查腳本、環境不進存檔。pnpm store 和快取交接則是每個 `kind: http` 的 host 都有，
有沒有設 NFS 存檔都一樣。`kind: local` 只受三項影響：`uv sync` 的重試、
`exec` 工具說明多一段，以及開了 isolation 時 uv 快取的整棵交接（只在 `uid_base`／`uid_range`
改過、同一個 item 算出別的 uid 時才會發生）；它的 app 端 mirror 原本就不存 `node_modules`／`.venv`，
HOME 也本來就依 item 固定，所以不改 pnpm 的 store。

**設定** — 沒有新 key，沒有開關。
- `rollout 前`：看 host 有沒有設 `SANDBOX_HOST_UV_CACHE_MAX_BYTES`，以及 host pod 的磁碟餘量。
  ```bash
  kubectl exec -n <ns> <host-pod> -- sh -c \
    'printenv SANDBOX_HOST_UV_CACHE_MAX_BYTES; df -h "${SANDBOX_HOST_ROOT:-/tmp/sandbox-host}"'
  ```
  （沒設 `SANDBOX_HOST_ROOT` 時，host 用的是 `<tempdir>/sandbox-host`，通常就是 `/tmp/sandbox-host`。）
  **為什麼**：pnpm 的 store 以前在每個 sandbox 自己的 HOME 裡、跟著 sandbox 回收；現在是依 item 保留
  的 `<root>/.pnpm-store/<item>`，跟 uv 快取一樣跨 sandbox 留著，清理也跟 uv 快取同一套規則。
  - **有設上限**：上限現在也套用在 pnpm store 上，兩個根目錄**各自**計算，兩種快取加起來的上界是原本的兩倍。
  - **沒設上限**：跟 uv 快取一樣不清，每個用過 pnpm 的 item 會在 host 磁碟上留一份 store，只增不減。
    建議設一個上限（同一個值會同時套用在 uv 快取和 pnpm store 上）。
  **漏做的症狀**：host pod 的磁碟被快取慢慢吃滿；沒有宣告大小的 ephemeral disk 滿了時，kubelet 會驅逐 pod。

**資料** — 不用跑 migrate，也不用手動清。
- **`node_modules`、`.venv` 不再進 NFS 存檔，也不會從存檔或回收時的打包檔還原**（任何深度、
  名稱比對，檔案或目錄都算；一個剛好**叫做**這兩個名字的檔案也一樣）。既有存檔裡的那份，會在各
  item 下一次對帳（turn 結束、回收）時自動清掉；部署前打好的打包檔，解開時也照樣排除。
  NFS 用量會隨之下降。

**k8s · CI 側**（`rollout 順序`）：
- **先滾 app、等它換完，把每個 sandbox 寫回一次，再滾 sandbox-host。**
  ```bash
  kubectl rollout restart deploy/<app> -n <ns> && kubectl rollout status deploy/<app> -n <ns>
  PODS=$(kubectl get pods -n <ns> -l app=sandbox-host -o name)
  for p in $PODS; do
    kubectl exec -i -n <ns> $p -- env HOST_TOKEN=<token> python - < backup_all.py || FAILED=1
  done
  [ -n "$PODS" ] && [ -z "$FAILED" ] && kubectl rollout restart deploy/<sandbox-host> -n <ns>
  ```
  中間那一段（`backup_all.py`）是這次新增、之後每次 rollout host 都該跑的步驟：host 關機時不
  寫回，沒有 API pod 握著的 sandbox 只有這一步會寫到。它失敗時不重啟 host，怎麼處理見
  deployment.md 同一段。**漏做的症狀**：host 重啟後，這些 sandbox 最後一次寫回之後的改動不見。
  **為什麼**：host 關機時不寫回，要讓舊 API pod 的 `close_all` 先寫進還活著的 host（見
  [deployment.md §11](deployment.md)「rollout 會不會掉 sandbox 的檔案」，那裡也有重啟 host 前的
  檢查腳本）；而且新 host 會寫 `<item>.persisted`，舊 app 刪除 item 時不認得它。
  **漏做的症狀**：同時重啟時，host 先走的 sandbox 最後幾秒的改動沒寫回；新 host＋舊 app 並存時
  刪掉的 item 會留下一個幾百 byte 的 `<item>.persisted` 孤兒檔（無害，可手動刪）。

**確認做完**（`rollout 後`）：
- **行為改變、沒有開關**：host 每次寫回成功，NFS 根目錄上那個 item 旁邊會有 `<item>.persisted`
  （JSON：時間、寫入的 rid、host pod、是否對齊）。打開任一個 item、等一個 turn 結束：
  `kubectl exec -n <ns> <host-pod> -- sh -c 'ls -l "$SANDBOX_HOST_NFS_ROOT"/*.persisted | head'`
  **為什麼**：寫回成功本來不留任何紀錄，這個檔是判斷「存檔最後一次成功是何時、誰寫的」的唯一依據，
  `check_live.py` 也讀它。**沒出現的症狀**：表示這台 host 還是舊版、或寫回一直沒成功——
  先看 host log 有沒有下一條的 WARNING。
- **行為改變、沒有開關**：host 回 204、卻沒有照要求寫回的三種情況，現在各記一行 WARNING：
  `skipped: sandbox not ready`、`skipped: no item for this sandbox`、`reconcile of item … refused`。
  查法：`kubectl logs -n <ns> -l app=sandbox-host --since=1h | grep -E 'skipped: |reconcile of item'`
  **會被誤會成的症狀**：升級後 host log 突然多了這幾行。它們以前就在發生，只是沒出聲；
  持續出現的那個 sandbox 就是寫回一直沒成功的那個。
- **行為改變、沒有開關**：每個 item 部署後**第一次**開啟時，`node_modules` 不會回來，`pnpm install`
  （含 WUI 的重新建置）要完整安裝一次；`.venv` 照舊由 `uv sync` 重建。之後同一個 item 的 pnpm 套件
  從 `<root>/.pnpm-store/<item>` 重建，不必重新下載（`<root>` 是 `SANDBOX_HOST_ROOT`，沒設時是
  `<tempdir>/sandbox-host`）。在 sandbox 裡確認：`printenv npm_config_store_dir` 是
  `<root>/.pnpm-store/<item>`。
  **為什麼**：還原回來的 pnpm `node_modules` 記著上一個 sandbox 的 store 絕對路徑，pnpm 會中止
  （`ERR_PNPM_ABORTED_REMOVE_MODULES_DIR_NO_TTY`）。**會被誤會成的症狀**：第一次開啟某個 WUI 的
  item 時建置比平常久。
- **行為改變、沒有開關**：`npm_config_store_dir` 由平台設定，優先於專案 `.npmrc` 的 `store-dir`。
  專案裡 AI 寫的 `store-dir=/tmp/…` 從此不生效，不必逐一修改。`rollout 後`（可選）清掉留下的舊 store：
  `kubectl exec -n <ns> <host-pod> -- sh -c 'du -sh /tmp/.pnpm-store /tmp/*/.pnpm-store 2>/dev/null'` 看大小，
  確認後 `rm -rf` 那幾個路徑。**為什麼**：它們不再被任何 sandbox 用到，也不在任何快取上限的計算裡。
  **不做的症狀**：host pod 的 `/tmp` 一直佔著那些空間，直到 pod 重建。
- **行為改變、沒有開關**：快取（uv、pnpm）第一層的內容屬於別的 uid 時，exec 前整棵轉給目前的 uid。
  以前只改最上層，換了 uid 後 `uv sync` 會 `Permission denied`、擋住該 item 所有 exec，要手動刪快取；
  上線後下一次 exec 會自己修好。整棵轉一次的時間和快取大小成正比（實測 37 萬個項目約 1.5 秒），
  只在 uid 真的換了的那次發生。
- **行為改變、沒有開關**：`uv sync` 失敗時不讀快取重試一次（逾時、找不到 uv 時不重試）。成功的話記一行
  WARNING `the sync failed and succeeded without the cache`——出現這行代表那個 item 的 uv 快取壞了；
  兩次都失敗時，錯誤訊息會同時列出兩次的原因。**會被誤會成的症狀**：環境準備失敗時，工具卡上
  uv 的輸出出現兩遍、失敗也比以前慢（多跑了一次不讀快取的 sync）——那是重試，不是重複執行。
- 腳本在 `sandbox-host/scripts/`（`backup_all.py`、`check_live.py`、`check_packs.py`、`summarize.py`），
  用法見 deployment.md 同一段。

### 2026-12-29 · #1045 API 少算、少問：內建工具說明算一次、同時的探活只問一次（都預設關）＋每分鐘一行 `perf-summary` {#pr-1045}

**設定** — 沒有新的 config key。新增三個環境變數（`docs/configuration.md` §13）：
- `WORKSPACE_PERF_TOOLS_CACHE`、`WORKSPACE_PERF_PROBE_COALESCE`：**預設關**。不設，新版的行為和舊版一模一樣；設成 `1` 才生效。
  前者讓內建工具的說明只算一次（結果相同）；後者讓同一個 item 同一瞬間的「沙盒還在嗎」共用一次詢問——不記住答案，
  沙盒不見時照樣重建，host 忙（`SandboxBusy`）時每個操作照舊自己再問。
- `WORKSPACE_PERF_SUMMARY_S`：每個 process 每幾秒印一行 `perf-summary`，預設 `60`；`0` = 不裝。

**資料** — 不用 migrate。

**k8s · CI 側**：
1. **全部 pod 換成新版 image，三個環境變數都不加**（就是這次的 rollout，照平常做）。
   **為什麼**：開關預設關，這一步行為不變，只是每個 pod 開始印 `perf-summary`，先拿到基準。
   **沒做的症狀**：直接開金絲雀的話，其他 pod 還是舊版、沒有 `perf-summary`，兩組沒有同一把尺。
2. **開金絲雀**（`rollout 後`，基準至少涵蓋一個尖峰時段）：讓少數 pod 帶兩個開關，其他不變，總 pod 數不變。
   **為什麼**：同一段時間、同一批使用者下比較，數字才可信；出問題也只影響少數 pod。
   **沒做的症狀**（直接全部打開）：看不出有沒有變好（每天的量不一樣），出問題時是全部 pod 一起。
   - 先看兩個 selector（只印 label）：
     ```sh
     kubectl get deploy <api> -o jsonpath='{.spec.selector.matchLabels}{"\n"}'
     kubectl get svc    <api> -o jsonpath='{.spec.selector}{"\n"}'
     ```
   - **service 的 label 比 deployment 少**（例如 deployment 多一個 `track: stable`）：
     ```sh
     kubectl get deploy <api> -o yaml > canary.yaml
     # 編輯 canary.yaml：metadata.name 加 -canary；spec.replicas 設少量（例如 5）；
     # spec.selector.matchLabels 與 spec.template.metadata.labels 把 service 沒有的那個 label 換成 track: canary；
     # 刪掉 metadata.uid / resourceVersion / creationTimestamp 與整段 status
     kubectl apply -f canary.yaml
     kubectl set env deploy/<api>-canary WORKSPACE_PERF_TOOLS_CACHE=1 WORKSPACE_PERF_PROBE_COALESCE=1
     kubectl scale deploy/<api> --replicas=<原數量 - 5>
     ```
   - **兩邊 label 完全一樣**（repo 裡的 `kubernetes/base` 就是 `app: rca-app` 兩邊相同）：不要另開 Deployment——
     兩個 Deployment 會認領彼此的 pod（k8s 官方文件不建議 selector 重疊）。改用前後比較，整個 deployment 一起開：
     ```sh
     kubectl set env deploy/<api> WORKSPACE_PERF_TOOLS_CACHE=1 WORKSPACE_PERF_PROBE_COALESCE=1   # 會滾動重啟
     ```
     拿開之前同一時段（例如前一週的同一天）的 `perf-summary` 比。可信度比金絲雀差，因為每天的量不一樣。

**確認做完**：
- `rollout 後`：Kibana 搜 `message : "perf-summary"`，每個 pod 每分鐘一行，形如
  `2026-12-29 15:37:32,546 perf-summary: flags=tools_cache:off,probe_coalesce:off pid=… window_s=60 cpu_s=… req=… 5xx=… | GET /api/a/{slug}/items/{item_id}/tree n=… p50=… p95=… | GET …/tools … | …`。
  **為什麼**：這行是比較的依據，也證明 pod 跑的是新版。**沒出現的症狀**：那個 pod 還是舊版，或 `WORKSPACE_PERF_SUMMARY_S` 被設成 `0`。
- 開關打開之後：依 `flags=` 分兩組，比較 `cpu_s ÷ req`（每個請求的 CPU）、`5xx`、以及每一行都會列出的
  `…/tree`、`…/tools` 的 `p95`（kubelet 的探針不計入）。本機量到的參考（一個 process、40 人同時用、關／開交錯各兩輪、
  不含每輪第一個時間窗）：每個請求的 CPU 10.2 / 9.0 ms → 3.6 / 3.5 ms，檔案樹 p50 3781 / 3398 ms → 893 / 1011 ms，5xx 都是 0。
- **收回**（`rollout 後`，任何時候發現開了之後 `5xx` 變多或 p95 變差）：
  `kubectl set env deploy/<api>-canary WORKSPACE_PERF_TOOLS_CACHE- WORKSPACE_PERF_PROBE_COALESCE-`（會滾動重啟），
  或直接 `kubectl delete -f canary.yaml` 再把原 deployment 的 replica 加回去；兩邊 label 相同、整個 deployment 一起開的話是
  `kubectl set env deploy/<api> WORKSPACE_PERF_TOOLS_CACHE- WORKSPACE_PERF_PROBE_COALESCE-`。不用重新發佈。
  **為什麼**：開關只在設了環境變數的 pod 上有作用，拿掉就回到和舊版相同的行為。**沒做的症狀**：那些 pod 繼續帶著出問題的開關。
- **全部打開**（`rollout 後`，金絲雀至少跑過一個尖峰、數字確定變好）：
  `kubectl set env deploy/<api> WORKSPACE_PERF_TOOLS_CACHE=1 WORKSPACE_PERF_PROBE_COALESCE=1`，
  然後 `kubectl delete -f canary.yaml`、把原 deployment 的 replica 加回去。
  **為什麼**：好處要全部 pod 都開才拿得到。**沒做的症狀**：只有金絲雀那幾個 pod 變快。

**行為改變，沒有另外的開關**：每個 process 每分鐘多一行 log（`perf-summary`），只在那一分鐘有請求時才印。
它走自己的 stdout handler，所以是純文字行、會夾在 ECS JSON 之間（和 `WORKSPACE_PERF_TRACE` 的行一樣）。
不要這行就設 `WORKSPACE_PERF_SUMMARY_S=0`。

---

## 附錄 A：資料回填的機制（specstar 為什麼不會自己補）

有些升版會改變「資料在資料庫裡的儲存形狀」，但 **specstar 只在寫入當下**把一列的 `indexed_data`
算好，之後**不會自動回填**。既有的資料列會停在舊形狀，直到每一列被**重新寫過一次**。

> 一句話：**升版只讓「未來的寫入」變乾淨；既有的列要靠 migrate 重寫才會跟上。**

### 什麼時候需要跑

當一次部署做了下面任一件事，既有列就會落後：

- **新增了一個索引**到既有 model（例如替某欄位加上 `IndexableField`）。舊列在索引加入前就寫好了，
  不會出現在新索引裡：聚合時少算、以那個欄位過濾時**少列**。
- **改變了 `indexed_data` 的算法**（例如 specstar 0.12.1 不再把 `Vector` 複製進去，[#524](#pr-524)）。
- **改變了「衍生欄位」的算法**（例如 graph 的 `norm_*` 比對鍵，[#689](#pr-689)）。這一種跑的不是 no-op 重抽，
  而是一個**真的會改資料**的 step。

沒動索引、沒動 `indexed_data` 算法、沒動衍生欄位規則的部署，**不需要**跑 migrate。

### 為什麼「光升版」不夠——兩層機制

migrate 是「把一列重跑一次目前的寫入路徑」，重跑時 `indexed_data` 會被**重新萃取**成最新形狀。它有一個保護：

> **migrate 會跳過任何「已經在最新 schema 版本」的列。**（specstar 在 route 層與 `ResourceManager.migrate`
> 各有一道 gate。）

所以要讓 migrate 真的動手，程式碼那邊必須先給那個 model 的 `Schema` **升一版**、加一個 step——
這是**開發者的事，已經隨版本發出**；運營方要做的只有把 model 名字丟給腳本。step 有兩種形狀：

| 形狀 | step 函式 | 資料 | 例子 |
| --- | --- | --- | --- |
| **重抽索引** | `_reindex_only`（identity） | 不變 | 大多數條目——純粹逼出「重新萃取 + 寫回」這個副作用 |
| **重算衍生欄位** | 真的回傳一個改過的 record | **會變** | [#293](#pr-293) 的 `token_count`、graph 的 `_renormalize_*` |

兩種都必須是純函式（只讀該列自己的欄位），所以**可重複執行**：已在最新版的列回 `skipped`；「重算衍生欄位」
型每次都從該列的原始欄位重算，重跑也安全。

> ⚠️ 開發者盤點「還有誰需要 migrate」時要對整個 `src/` grep `Schema(`——`workspace-file` 的在
> `filestore/specstar_impl.py`，各個 job model 的在自己的 coordinator 裡，不是只有 `resources/__init__.py`。

### 怎麼跑——`scripts/run_migrate.py`

腳本對每個 model 打它的 migrate route、串流進度、依狀態統計（`skipped` / `success` / `failed`），
最後印出回收空間要下的 SQL。

```bash
# 先 dry-run（走 migrate/test，串流一模一樣的進度但不寫回）
uv run python scripts/run_migrate.py --dry-run doc-chunk cluster-member

# 確認沒有 failed 之後正式跑（會重寫每一列的 meta，挑低流量時段）
uv run python scripts/run_migrate.py doc-chunk cluster-member

# 非預設主機、或有掛 root_path
uv run python scripts/run_migrate.py --base-url https://kb.example.com doc-chunk
```

route 掛在 `/api` 底下（`POST /api/{model}/migrate/execute`），身分沿用部署設定的 `server.default_user`，
不需要另外帶 token。任何一個 model 出現 `failed` 或連線失敗，腳本以 **exit code 1** 結束並列出是哪些列。
route 本身是 specstar 的 `MigrateRouteTemplate`，在 `make_spec` 全域註冊，每個 model 都有。

### 回填要打哪一顆 pod

migrate 只會把每一列帶到「**接到請求的那顆 pod** 認得的最新版」。滾動更新途中 Service 後面同時有新舊 pod，
打 Service 有機會落在舊 pod、回報成功卻沒有把新索引抽出來。一般 model 等 rollout 完再跑就沒這個問題；
唯一會**擋住 rollout** 的是 `workspace-file`（新 pod 在回填完成前不 ready，而 Service 只導給 ready 的 pod），
所以它必須 port-forward 直接打新 pod——步驟在 [#668](#pr-668)。

### 收尾：`REINDEX` 回收空間

migrate 把每一列重寫之後，**查詢速度會立刻恢復**，但**索引檔本身的體積**要等 `REINDEX` 才會縮回來——
舊的索引項會留成 dead entry。腳本會在成功後印出要下的指令：

```sql
REINDEX TABLE CONCURRENTLY doc_chunk_meta;
REINDEX TABLE CONCURRENTLY cluster_member_meta;
```

- 用 `REINDEX TABLE`（不指名索引）：按 table 名運作、對 specstar 的索引命名細節免疫，一次把該 meta table
  的所有索引重建乾淨。
- meta table 的名字是 `<table_prefix><model 的 snake 形>_meta`。預設沒有前綴，所以 `doc-chunk` →
  `doc_chunk_meta`；有設 `table_prefix` 的部署用 `--table-prefix` 讓腳本把它印進去。
- `CONCURRENTLY` 不鎖表，可以在服務運作中一個一個跑。

### 注意事項

- **挑低流量時段**：migrate 會重寫每一列的 meta。
- **順序**：先 dry-run，再正式跑，最後 `REINDEX`。
- **可重複執行**，重跑無害（上面說過）。
- **新增一次回填是開發者的責任**：幫該 model 的 `Schema` 加 step 升版，然後**在這份手冊加一條**。
  舊版文件的案例總表曾經停在 2026-07-20、之後兩批升版沒人補，而更早的八次 source-doc 升版根本沒上帳——現在規則寫在 CLAUDE.md：動到 `Schema` 版本、
  設定預設值、JobType、k8s manifests 的 PR，同一個 PR 就要帶條目。

## 附錄 B：不是資料遷移，但升版後容易被誤會成故障的事

**自動壓縮只有在解得出端點的 context 窗口時才會執行。** 解不出來時它完全不動，而畫面上和「壓縮壞了」
長得一樣。怎麼分辨、什麼時候才需要自己設 `history.context_limit`，寫在
[部署說明 §11——上下文窗口與自動壓縮](deployment.md#上下文窗口與自動壓縮誰決定怎麼確認什麼時候才需要你出手)
（規則只寫在那一邊，兩份會漂）。相關條目：[#632](#pr-632)、[#767](#pr-767)。

**legacy 切段器的中文修正（#806 P1）不需要重讀。** production 走 LlamaIndex 管線
（`kb_pipeline=get_doc_pipeline(...)`），中文本來就切得正常（實測 12,358 字 → 80 塊）；受影響的只有沒接
`kb_pipeline` 的 `create_app` 呼叫（測試、離線模式）。
