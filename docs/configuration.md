# 設定指南（Configuration Guide）

> 這頁教你**怎麼調 `config.yaml`**：三種覆蓋機制、最小起步、「我想做 X 要改哪個 key」速查、
> 三條部署階梯，以及 **sandbox** 與**環境變數**兩個最容易踩雷的區塊。
>
> 分工：本頁講「**跑起來後用 YAML 調哪顆旋鈕**」；[部署指南](deployment.md) 講「**用程式/factory
> 換掉整塊實作**」（寫你自己的 Sandbox / FileStore / Runner）；[`configs/config.example.yaml`](https://github.com/HYChou0515/ai-workspace/blob/master/configs/config.example.yaml)
> 是**逐行權威參照**（每個 key 的完整註解都在那）。本頁不重抄註解，只給心智模型 + 導覽 + 情境對照。

---

## 1. 三種設定機制與載入順序

設定用**分層合併（layered merge）**：內建預設 → 你的 `config.yaml` 只寫 delta，其餘留在預設。

覆蓋手段，依偏好順序：

1. **改 `config.yaml`**：只寫你要改的那幾行，別的不用抄。
2. **`${ENV_VAR}` / `$ENV_VAR`**：字串值裡插環境變數，載入時代入。**密鑰一律用這個**（api_key、DSN…）。
   未設的變數 = 開機**大聲 raise**，不會靜默變空字串。
3. **`WORKSPACE_APP_CONFIG=/path/to/your.yaml`**：改讀哪個檔。

**config 檔的解析順序**（`python -m workspace_app`）：

```
--config / -c 旗標  >  $WORKSPACE_APP_CONFIG  >  ./config.yaml  >  內建預設（無檔也能跑）
```

**第四層：superuser 的「模型設定」頁**（`plan-model-settings.md`）。頁面上套用的改動存在資料庫，
**蓋在上面三層之上**，只限模型相關的值：`llm`、`agents` 底下全部（preset、`kb_chat` 等用途清單、
`subagent_models`）、各角色的模型（`kb.retrieval_llm`、`kb.vlm_llm`、`kb.vlm_format_llm`、`kb.deck_vlm`、
`kb.card_drafter`、`kb.quality_judge`、`kb.wiki.llm`、`health.judge_llm`、`goal.checker`），外加每個 App 的
`app.json` 與 profile。三件事要知道：

- **頁面改過的值，`config.yaml` 再改不會生效**——頁面贏。要讓 `config.yaml` 回來，到頁面上「重設」那個值、儲存草稿，再套用。
  「改了沒生效」先看頁面有沒有改過它。
- 頁面的文字**照字面使用**，不展開 `${ENV_VAR}`（config 部分寫了會被拒絕；App 文字裡的 `${` 就是字）：秘密請用頁面的「API 金鑰」分頁。
- 套用後一秒內所有行程（API、每個 worker）就改用新值，不用重啟。只在開機時讀的值（其他 key、角色的開／關、
  `infer_modules` 的跑法旋鈕、App 的 `resources`）頁面不收，照舊改 `config.yaml` 並重啟。

> 範例檔放在 `configs/`，所以正式跑通常是 `uv run python -m workspace_app -c configs/config.yaml`
> （或設 `WORKSPACE_APP_CONFIG=configs/config.yaml`）。**注意預設只看 `./config.yaml`（當前目錄）**，
> 不是 `configs/config.yaml`——「改了沒生效」十之八九是讀到別的檔（開機 log 會印出實際讀的路徑）。

### 開機的嚴格驗證（typo / 錯接的防線）

開機會 fail-loud，別怕它凶——這些訊息幫你在部署當下就抓到錯：

- 未知 YAML key → raise（打錯字防線）
- preset 參照壞掉（`workspace_chat` / `kb_chat` / `infer_modules` / `kb.retrieval_llm` / `kb.wiki.llm`）→ raise
- `prompt_file` 指向不存在的檔 → raise
- 未設的 `${ENV_VAR}` → raise
- `agents.kb_chat` 解析後 `allowed_tools` 不含 `kb_search` → raise（KB 聊天接到 RCA preset 卻沒補工具的經典雷）
- `kb.retrieval_llm` 少了 `preset` → raise（要關就寫 `null`，別留半套）

### 工具很多的 item：模型拿到的是目錄，不是每個工具的完整 schema

**沒有旋鈕,行為是這樣**:一輪送給模型的工具清單裡,套件 command 只佔一行——名字 +
description 的第一句(上限 100 字元)、**沒有參數 schema**。模型要用哪個,直接呼叫它就會
拿到完整描述 + 真的 schema,然後照著再呼叫一次就執行;也可以先 `load_tool` 問用法。
載入只在**那一輪**有效,下一輪回到目錄。

為什麼:每個 command 的完整 schema 以前會在每一輪送兩次(API 的 `tools` 一份、system
prompt 再渲染一份),所以工具一多,光工具清單就能把整個窗口吃掉——有部署量到 414,115
字元的 system prompt。超出窗口之後,會拒絕的 endpoint 回 400(我們讀出上限、縮歷史重送),
**不會拒絕的 endpoint 直接砍掉請求前段**,而前段正是你寫的 `system_prompt`:模型照樣
流暢回答,只是沒看到你的指令。

量到的差別(本機 5 個套件、14 個 command,同一組真 bundle):完整 schema 在 wire 上
8,413 tok + prompt 那份複本 11,471 tok = **19,884 tok** → 目錄 710 tok + `load_tool`
自己 120 tok + prompt 那段固定的 218 tok = **1,048 tok**。每個目錄條目約 **51 tok**。
把 14 個內建工具(不受影響,照舊完整 schema)也算進去,整輪的工具清單是 33,746 →
**5,586 tok**。

代價:一輪裡**第一次**用到某個 command 會多一次 round-trip(載入 → 再呼叫)。內建工具
(`exec`、`read_file` 這些)不受影響,永遠帶完整 schema。

### 開機還會吐兩份觀測資料（永遠開，無旋鈕）

- **resolved-config dump**：把「合併後的完整設定」印出來（標註每個值的來源、密鑰遮罩），
  同時寫一份真值到 `config.yaml` 旁的 `config.resolved.yaml`（`chmod 0600`）。跟 example 對 diff
  就知道哪些吃了預設。
- **LLM 呼叫記錄**：每次對外 litellm 呼叫留一筆可重播的完整記錄（見 [§12 觀測](#12-觀測observability)）。

---

## 2. 最小起步（預設就能跑）

**完全不寫 `config.yaml` 也能起**——內建預設就是一套可跑組合：local sandbox、in-memory filestore、
Qwen3（透過 Ollama）、3 個 RCA picker、KB 聊天已接好 `kb_search`。

```bash
uv sync --all-extras
cd web && pnpm install && pnpm run build && cd ..
uv run python -m workspace_app            # API + SPA 一起跑在 127.0.0.1:8000
```

要 KB 檢索/嵌入真的動起來，需要本機有 Ollama（`bge-m3` 嵌入 + `qwen3` 生成）。要換模型或上正式環境，
才需要 `config.yaml`——往下看。

---

## 3. 情境速查表（我想做 X → 改哪個 key）

複雜的來源是「旋鈕多」，但**大部分部署只會動下面這幾格**。左欄是目標，右欄是要碰的 key（區塊詳解見後面）。

| 我想… | 改哪裡 |
|---|---|
| **全部換成 OpenAI / Claude** | `agents.presets.*.model` 改模型字串 + `agents.presets.*.llm.api_key: ${OPENAI_API_KEY}`（範例 2） |
| **只加一個調過 prompt 的模型到 picker** | 新增一個 `agents.presets.<name>` + 加進 `agents.workspace_chat[]`（範例 1） |
| **KB 聊天換模型** | 加 `agents.kb_chat[]` 條目；接非 `kb-default` 的 preset **必須**補 `allowed_tools: [kb_search, kb_grep, read_page, read_lines]`（範例 3/4；kb prompt 會描述這四個工具，少列的就是「說了卻不能用」） |
| **選了 VLM 當主 agent，要牠自己直接看圖** | `agents.presets.<name>.vision: true`（[§7](#vlm-主-agent-直接讀圖vision)） |
| **檔案要持久化（重啟不掉）** | `filestore.kind: specstar` + `filestore.pg_dsn: ${SPECSTAR_PG_DSN}` + `disk_root` |
| **上多 pod（k8s）** | `sandbox.kind: http` + `sandbox.http.base_url` ＋ 共享 filestore ＋ 共享 MQ backend（見 [§5 階梯 C](#c-多-podk8s)） |
| **把 job runner 拆出 API** | `server.run_consumers: false`，另跑 worker pod（[§8 訊息佇列](#8-訊息佇列message-queue)） |
| **單機全包，但某幾種 job 不要在這個進程跑**（例如 `chat-video` 要 Chromium + ffmpeg） | `server.run_consumers: [index, wiki, card-gen, kb-import, blob-gc]`——列出要消費的 JobType，沒列的留在 queue（見 [§8](#8-訊息佇列message-queue)） |
| **設管理員（能讀所有 collection）** | `server.superusers: ["alice@example.com"]` |
| **讓外部系統的網頁把工作交棒進來** | `server.cors_allowed_origins: ["https://legacy-rca.corp"]`；沒設的話瀏覽器會在請求送出前就擋掉（串接方式見[從外部系統交棒進來](external-handoff.md)） |
| **讓使用者用帳號密碼換出工具要的變數** | `server.env_providers: ["你的套件.YourLogin"]`——一份 `IEnvProvider` 清單(可以有好幾個:SAP 登入、AD 登入、API key 交換)。工具只宣告變數**名字**,平台用名字比對決定給哪顆登入鈕,所以第三方工具作者無從決定你的 UI 向使用者要哪組憑證。沒設 = 沒有登入鈕,變數仍可手填。見[擴充平台](extending-the-platform.md)與[部署指南](deployment.md) §15.2 |
| **「請幫我查」卡片上有哪些搜尋目標** | `server.lookup_targets`(預設只有 Google:`[{name: Google, url: "https://www.google.com/search?q={q}"}]`)。AI 需要外部資料時(不分是否斷網)會出卡片;每一筆是一個搜尋目標,`{q}` 換成使用者在搜尋框裡打或貼上的關鍵字。**用哪一個由使用者在卡片上選**(預設選清單第一個),AI 只會建議。交給小幫手時,後端把選的那一筆 `url` 代入關鍵字後整段交給小幫手;自己查時按那一筆的按鈕在新分頁開。選填:`description`——這個目標搜什麼、關鍵字怎麼下,**AI 和使用者看的是同一段**,所以要寫成人看得懂的句子;`preview: false`——卡片不畫它的「在新分頁自己開」按鈕(交給小幫手時照樣可以選它);`max_words` / `max_cjk`——AI 建議的搜尋最多幾個詞(空白分開)/幾個中日韓字,兩個都要符合,沒寫就是 10 / 40,`0` 是那一把尺不限(例如問公司網頁 AI 的目標設 `0`,AI 就能整句問);AI 的搜尋照**它建議的那個目標**檢查,沒建議就照清單第一個,工具說明會寫出每個目標的上限;使用者在卡片上改的不受限。**有設就整份取代預設**——還要 Google 就自己列進去。每筆都要 `name` + `url`、`url` 是一個網址(`scheme:` 開頭,不限 http,但不能是 `javascript:`/`data:`/`vbscript:`/`file:`)且含 `{q}`、名字不重複(前後空白不算),也不能是空清單,否則啟動失敗(錯在某一筆時說出是第幾筆)。名稱前後的空白會自動去掉,不算設錯。見 [plan-outside-lookup](plan-outside-lookup.md)、[plan-lookup-target-choice](plan-lookup-target-choice.md) |
| **讓使用者下載小幫手** | `server.ai_workspace_helper_dir`(預設空 = 不發布)。一個掛進 pod 的資料夾,放 `scripts/pack_ai_workspace_helper.py` 產出的兩個檔:`ai-workspace-helper.json` 與它寫的那個 zip。每個請求都重讀,換版**不用重新部署**——換掉這兩個檔就好;要強迫所有人升級就調高 json 裡的 `min_version`。只會提供 json 指名、而且是單純檔名的那一個 zip。沒設時「小幫手」頁寫「還沒有發布」,「請幫我查」卡片照舊讓使用者自己查。見[小幫手](ai-workspace-helper.md) |
| **讓工具以「按下送出的那個人」的身分打外部系統** | `server.request_env: "你的套件.YourRequestEnv"`——自己寫一個 `IRequestEnv`,從該次請求的 cookie/header 組出環境變數給那一輪的工具(值不落地、只活一輪;item 自己設的環境變數會蓋過同名的)。見[擴充平台](extending-the-platform.md) |
| **讓頁面自己排的工作真的會跑** | `server.trigger_check_interval_sec`（掃描間隔秒數，**預設 `0` = 完全不掃**）。這一顆同時管工程師寫的 `triggers.json` 和頁面寫的 `schedules.json`——**沒開的話兩者都不會動，而且不會有錯誤訊息**。這個數字就是「最晚會遲到多久」；60 是合理起點。多 pod 時它也是**掃描的 window**：每個 window 只有一顆 pod 真的去讀 `triggers.json` / `schedules.json`（同一份 window ledger 上多一列 `__scan__:*` 的 claim），其餘 pod 那一 tick 什麼都不做；贏家半路死掉只損失那個 window，下個 window 重新選——所以「最晚遲到一個 interval」的承諾不變（#804） |
| **不讓某一步永遠轉下去** | `server.workflow_step_timeout_sec`（預設 `600` = 10 分鐘）。工作流裡**單一 agent 步驟**的上限,超過就中止那一步,而且**錯誤訊息會寫出這個數字**——「永遠轉」是唯一連使用者都描述不出來的壞法(畫面沒有錯,只是還沒好),含糊的「太久」讓人以為是隨機,寫出數字才知道那是可以改的設定。設 `0` = 沒有上限（這也是這顆選項出現前每個部署的實際行為:機制早就在,但沒有人把值傳進去）|
| **頁面同時能跑幾件工作、每件最多多久** | `server.wui_page_job_limit`（預設 `4`）與 `server.wui_page_job_timeout_sec`（預設 `3600` = 一小時）。頁面用 `startTool` / `startAgent` 起的工作（以及 `callAgent` 等答案的那一分鐘）**每個 item 同時最多幾件**——超過的那一件直接被拒、錯誤訊息寫出這個數字，不排隊（一個寫壞成迴圈的頁面不會在沒人看的時候堆出一長串工作）。第二顆是**每件工作的總時間**:工具工作的命令拿它當期限（不受 `callTool` 的一分鐘限制）,超過就停並標成失敗(沙盒的**閒置**上限 `sandbox.log_timeout` 照舊:一個那麼久不印任何輸出的命令仍會被停);它也是判斷「跑這件工作的 pod 已經不在了」的依據——過了期限再加 60 秒還顯示進行中的紀錄會被當成中斷(下一次有人讀它、或這個 item 再開工作時標成失敗)。上限是每顆 API pod 開工作前**查一次再寫**的,不是跨 pod 的鎖:兩顆 pod 在同一瞬間各收到一次點擊,可能短暫多出一件（#945,[`plan-wui-call-agent.md`](plan-wui-call-agent.md)）|
| **一個頁面最多能排幾件事** | `server.max_page_schedules`（預設 `1000`）。這是**失控護欄不是政策限制**:正常的頁面碰不到，碰到代表那個頁面有 bug。它擋的是耐久狀態——每個排程觸發過就在視窗帳本留一列。整個檔案超過就整份不跑，並在 log 寫出兩個數字 |
| **把通知送出站（email / IM）** | `server.notification_channel: "你的套件.YourChannel"`——一份 `INotificationChannel`。平台**永遠**先寫站內信那一列，有指名通道才再交給它;**送信失敗不算排程失敗**（否則一次兩小時的郵件故障會變成全公司排程集體自我關閉）。平台不出貨實作:relay、寄件網域、合規都是你們的。沒設 = 行為跟今天完全一樣。見[擴充平台](extending-the-platform.md) |
| **在聊天輸入框上方顯示「AI 剩 $11／共 $20」** | `server.llm_budget: "你的套件.YourBudget"`——自己寫一個 `ILlmBudget`,`budget_for(request, *, user_id)` 回傳 `BudgetStatus`(剩餘、總額、幣別、一句訊息、一個連結、輕重 `info`/`warn`/`critical`,都可以不給;回 `None` 就不顯示)。平台不記花費、不設上限,**只顯示、不擋送出**,也不告訴 AI;每個 API pod 對同一個人 30 秒最多問一次,3 秒沒回或丟例外就寫「預算暫時查不到」。沒設 = 不顯示。見[擴充平台](extending-the-platform.md)、[計劃](plan-llm-budget.md) |
| **反向代理掛在子路徑下** | `server.root_path`（例如 `/workspace`）——FastAPI 的 `root_path`，只影響**產生出來的 URL**(OpenAPI / docs)。**SPA 自己的 base path 不在這裡**,它是 build 期的 `VITE_BASE_PATH`;只設這一顆會得到一個資源全 404 的前端,而且沒有東西會提示你去找另一顆 |
| **調 SSE 的重連緩衝與取消輪詢** | `server.turn_replay_buffer_events`（重連時最多補送幾個事件）/ `server.turn_cancel_poll_seconds`（跨 pod 取消的輪詢間隔）。兩顆都有堪用的預設，只有在觀察到「重連掉事件」或「按停止太慢」時才需要動 |
| **pod 收 SIGTERM 時給在跑的 turn 多久收尾** | `server.shutdown_budget_sec`（預設 `20`；也是 uvicorn 等連線的 `timeout_graceful_shutdown`，整數秒）。rollout / HPA 縮容時 pod 在這個預算內把跑得完的 turn 存檔；app 聊天跑不完的交給別的 pod 重跑（不存 partial），KB 聊天照舊 cancel 存 partial。k8s 的 `terminationGracePeriodSeconds` 要 ≥ 2 × 這個值 + 8 + preStop 5 秒 + 拆除（base 給 90）。見 deployment.md 的 SIGTERM 段 |
| **pod 死掉後多久有人接手它正在回的 app 聊天** | `server.turn_reclaim_interval_sec`（預設 `5`；`0` = 關）。fleet 裡每個視窗一顆 pod 掃孤兒認領：原 pod 放手的立刻接、心跳過期（30 秒）的接下重跑。單 replica 時重啟後的自己也算 peer。KB 聊天沒有認領、不受這顆影響。見 deployment.md 的「pod 死了，正在回的 turn 怎麼辦」 |
| **限制上傳大小 / 每工作區配額** | `filestore.max_file_size` / `filestore.workspace_quota` |
| **依 App 種類給不同的 cpu / 記憶體 / 硬碟** | App 自己宣告 `apps/<slug>/app.json` 的 `resources`；部署端用 `resources.per_app.default` 給預設、`resources.per_app.max` 設天花板（超過**開機失敗**）。見 §6.5 |
| **限制一個人總共能用多少** | `resources.per_user`（`count` / `cpu` / `memory` 為同時活著的 sandbox，`disk` 為名下所有 item 的工作區總和；記在 item 的 `owner` 上）。見 §6.5 |
| **給某個人開特例額度** | superuser 在 `/my-resources` 頁尾的「個人額度」區塊設定（或 `PUT /admin/user-resources/{user_id}`）；逐維度覆寫、不用重啟。見 §6.5 |
| **換嵌入模型** | `kb.embedder.model` + 設 `KB_EMBED_DIM` 或 `KB_EMBED_MODEL`（**改維度＝要重建索引**） |
| **調 KB 檢索深度（recall vs 延遲）** | `kb.retrieval.enhancements`（`expand` / `hyde` / `rerank`） |
| **關掉 KB 的 multi-query/HyDE/rerank** | `kb.retrieval_llm: null` |
| **關掉 wiki 維護 / 圖片 VLM** | `kb.wiki.llm: null` / `kb.vlm_llm: null` |
| **gateway 吃 session cookie / 要對背景工作收更緊配額** | 不是 config——實作 `ITokenService` 接進 `factories.get_runner()`（[§11.5](#115-每個使用者的-llm-憑證與呼叫-lane接自家系統)） |
| **模型會塞車 → 自動切備援** | preset 加 `fallbacks: [...]`；全域門檻在 `failover.*`（[§11](#11-忙碌時的-llm-備援failover)） |
| **長時間 exec 不要被砍** | `sandbox.exec_timeout: 0` + 設 `sandbox.log_timeout`（idle 上限） |
| **關/搬 LLM 呼叫記錄** | 環境變數 `WORKSPACE_LLM_LOG=0` 或 `observability.llm_log.dir` |
| **API 一顆核心滿、頁面慢** | 環境變數 `WORKSPACE_PERF_TOOLS_CACHE=1`、`WORKSPACE_PERF_PROBE_COALESCE=1`，先在少數 pod 開、用 `perf-summary` 比較（[§13](#13-環境變數重點)、[migrations #pr-1045](migrations.md#pr-1045)） |

---

## 4. 檔案長怎樣：區塊地圖

`configs/config.example.yaml` 的區塊（全是註解，取消註解才生效）：

| 區塊 | 是什麼 | 一般會不會動 |
|---|---|---|
| `server` | 監聽位址、`default_user`、`superusers`、`run_consumers`、cancel 輪詢、`cors_allowed_origins`、`request_env`、`llm_budget` | 上線常改 superusers / run_consumers |
| `sandbox` | **agent 執行環境**（見 [§6](#6-sandbox執行環境重點)） | 多 pod 一定改 |
| `tools` | RCA 工具包怎麼佈署（`prebuilt` / `uv-run`） | 開發時改 |
| `filestore` | 檔案儲存（`memory` / `specstar`）＋ 配額 / GC | 上線一定改 |
| `runner` | RCA agent loop 的 `max_retries` / `max_turns` | 少改 |
| `message_queue` | 背景 job 佇列後端（`simple` / `rabbitmq`） | 多 pod / 高吞吐才改 |
| `observability` | LLM 呼叫記錄 | 少改 |
| `failover` | 忙碌時的 LLM 備援全域門檻 | 有多模型才改 |
| `chat_video` | Export ▾ → 影片的伺服端上限（像素、秒數、輸出大小、進度心跳）；worker pod 的 memory limit 是照它們量的；五個值要正整數、`stale_after_seconds` > `heartbeat_seconds`（否則開不了機）。`chromium_path`（預設空）：改用這個 Chromium 錄影而不是 `playwright install` 抓的那顆——斷網 image 用 apt 的 `/usr/bin/chromium`（[deployment.md §11](deployment.md#11-生產環境注意事項)） | 少改（改了要重量 [chat-video.md](chat-video.md#要多少資源量的41-秒的範例1080p)） |
| `view_plugins` | runtime view plugin 的安裝目錄 `dir`（空 ⇒ `$WORKSPACE_VIEW_PLUGINS_DIR` ⇒ `<repo>/.view-plugins`，映像裡是 `/app/.view-plugins`，內含 `csv-table`）。目錄不存在 = 沒有 plugin；有任何一個壞掉就拒絕開機並點名。怎麼寫 plugin 見 [view-kind-authoring.md](view-kind-authoring.md) | 自己掛 plugin 目錄時改（記得把 `csv-table` 一起帶上） |
| `skill_hub` | `git_root`：skill hub 放版本的目錄，每個發布出去的 skill 一個 bare git repo（`<條目 id>.git`，LFS 物件在 repo 裡的 `lfs/objects/`）。要放在**每個 API pod 都掛得到的持久儲存**上，並納入備份；不和 sandbox 的儲存共用。空字串只在 `filestore.kind: memory` 時允許（改用暫存目錄，重啟就沒了）；其他部署留空會**拒絕開機**並點名這個 key。查看大小與整理見 [deployment.md](deployment.md) | 正式部署一定要設 |
| `llm` | preset 沒寫 `llm.*` 時的預設 endpoint ＋ 抑制重複的取樣參數 | 少改 |
| `read_file` / `exec` | sandbox 工具的輸出上限 | 少改 |
| `history` | 跨回合記憶的訊息數 / token 預算 | 換大 context 模型時改 |
| `kb` | **KB 子系統**（見 [§9](#9-kb-子系統)） | 用 KB 就會改 |
| `agents` | **preset 庫 ＋ picker ＋ KB 聊天**（見 [§7](#7-agents心智模型與雷區)） | 幾乎一定改 |
| `health` | sanity matrix 的 AI 評審 | 診斷時才開 |
| `capacity` | **容量規劃**：用量紀錄怎麼寫、LLM 標籤、頁面讀的四個資料來源（見 [§15](#15-capacity容量規劃)） | 接上資料來源時改；LiteLLM 擋 client 標籤的部署一定要關 `llm_tags` |

---

## 5. 三條部署階梯

從最簡單走到多 pod，每階只加必要的旋鈕。

### A. 本機開發（預設）

不用 `config.yaml`。`sandbox.kind: local`（tmpdir）、`filestore.kind: memory`、`message_queue.kind: simple`、
`server.run_consumers: true`（同進程消化所有 job）。

### B. 正式單機（單 pod）

要**持久化**與**管理員**：

```yaml
server:
  superusers: ["alice@example.com"]
filestore:
  kind: specstar
  pg_dsn: ${SPECSTAR_PG_DSN}
  disk_root: /data/specstar          # 檔案 blob 落地處
sandbox:
  kind: local
  root: /data/scratch                # sandbox 工作目錄（可與 disk_root 不同卷）
```

`run_consumers` 留 `true`：API 進程自己消化 index/wiki/card-gen/sanity 佇列（單機不用拆 worker）。

### C. 多 pod（k8s）

多個 app pod 要看到**同一份**檔案與 sandbox。三件事必須共享/協調：

```yaml
sandbox:
  kind: http                          # 正式後端：獨立的 sandbox-host 服務
  http:
    base_url: http://sandbox-host:8000
filestore:
  kind: specstar                      # 共享 Postgres + 共享 disk_root 卷
  pg_dsn: ${SPECSTAR_PG_DSN}
  disk_root: /data/specstar
message_queue:
  kind: simple                        # 騎在共享 specstar 後端上，多 pod 零額外基礎設施
server:
  run_consumers: false                # API 只當 producer；另跑 worker pod 消化 job
```

- **為什麼 `sandbox.kind: http`**：`http` 後端把「哪顆 sandbox 服務同一個 item」的地址存進共享 store
  並用 CAS 收斂，多 pod 才不會各開各的 sandbox 導致「檔案樹一下有一下沒」（#366）。
  ⚠️ 若你堅持用 `kind: local` 上多 pod，`sandbox.root` **必須指到共享 RWX 卷**——local 後端靠
  `{root}/{item_id}/root` 這個固定路徑讓每個 replica 解析到同一份活檔（#345）；指到本機路徑就會資料分裂。
- **worker pod**：`run_consumers: false` 後，各 JobType 各跑一個 worker（各自 k8s HPA 擴縮）：
  ```bash
  python -m workspace_app.worker index      # 也可 wiki / card-gen / kb-import / sanity / eval / graph / blob-gc
  ```
  參考 `kubernetes/base/workers.yaml`。**前提是佇列後端要共享**（`simple` 騎共享 specstar，或 `rabbitmq`）。
- sandbox-host 是**獨立專案/映像**，用 `SANDBOX_HOST_*` 環境變數設定，不吃這份 config——見
  [§13 環境變數](#13-環境變數重點) 與 `deploy/sandbox-host.example.yaml`。

---

## 6. sandbox（執行環境）★重點

agent 要跑 shell 才**延遲**開 sandbox；純檔案操作走 FileStore，不會開。三種 `kind`：

| kind | 用途 |
|---|---|
| `local` | 子進程 + 暫存目錄。**本機/k8s 單卷共享**的預設。 |
| `http` | 把 sandbox 跑在獨立 host pod（`sandbox-host/`）。**正式多 pod 後端。** |
| `mock` | 記憶體用，測試用。 |

> `docker` 已**廢棄**（#252）→ 改用 `http`。

### 常動的旋鈕

```yaml
sandbox:
  kind: local
  root: null            # null = 每個 sandbox 一個 tmpdir。多 pod local：指到共享 RWX 卷（見 §5-C）
  exec_timeout: 60.0    # 單一指令的「總」牆鐘上限；0 = 不限
  log_timeout: 60.0     # 「閒置」上限（#70）：這麼久沒任何 stdout/stderr 就當卡死砍掉；0 = 關
  isolate: null         # null = 自動偵測 userns jail（與下面的 isolation 是兩回事）
```

> **長任務**：把 `exec_timeout: 0`（不限總時間）＋設一個 `log_timeout`（只要還在吐 log 就不砍）。

### `kind: http`（正式後端）

```yaml
sandbox:
  kind: http
  http:
    base_url: http://sandbox-host:8000   # sandbox-host 的 ClusterIP Service
    read_timeout: 0                       # 0 = 不設 HTTP 讀取上限（由 host 端 timeout 收斂）
```

### per-item OS-user + cgroup 隔離（#345，選用，預設關）

當多個 item 目錄並排在同一共享卷上，可把 `LocalProcessSandbox` 換成 `IsolatedProcessSandbox`：每個 item 的
`exec` 用 `setpriv` 降到一個**穩定 uid**（`xxhash(item_id)`，每個 pod 都算出同一個），跑在 per-item cgroup v2 slice 下。

```yaml
sandbox:
  isolation:
    enabled: false      # true ⇒ 每次 exec 降到 per-item uid + cgroup；null = 自動（有 CAP_SETUID + 可寫 cgroup root 才開）
    uid_base: 1000000
    uid_range: 2000000000
    cgroup_root: null   # null = 自動偵測 pod 被委派的 cgroup v2 slice
    memory_max: 512M
    cpu_cores: 1.0
    pids_max: 512
```

- 預設關：多數叢集禁 `CAP_SETUID/SETGID` 與可寫 cgroup tree；[§5-C](#c-多-podk8s) 的共享目錄修法**不需要**它也能解資料遺失。
- 這**不是** `sandbox.isolate` 的 userns jail——是另一套模型（無 namespace）。pod 要帶 `CAP_SETUID/SETGID`
  ＋委派的 cgroup root（見 `kubernetes/base/deployment.yaml`）。
- `uv-run` 工具模式會強制關掉它。

### sandbox-host（獨立服務，不吃這份 config）

`kind: http` 連到的 host 是**自己的專案 `sandbox-host/`**（自己的依賴/映像），用 `SANDBOX_HOST_*`
環境變數設定（見 [§13](#13-環境變數重點)），不是這份 YAML。app 端只要 `sandbox.kind: http` + `http.base_url`。
細節見 `deploy/sandbox-host.example.yaml` 與 `docs/sandbox-host.md`。

---

## 6.5 資源額度（per-App / per-user）★重點

兩個問題,兩套機制:**一個 App 的 item 能吃多少**(App 宣告 × 部署端封頂),以及
**一個人跨所有 App 總共能吃多少**(部署端的 `per_user`,可對個人開特例)。

`disk` 與 `cpu`/`memory` 的性質不同,所以做法也不同:

|  | `disk` | `cpu` / `memory` / `count` |
|---|---|---|
| 性質 | **存量**——持久,sandbox 死了還在 | **流量**——只在 sandbox 活著時存在 |
| 機制 | 寫入時檢查,**只擋成長** | 開新 sandbox 時的**准入控制** |
| 回收 | 刪檔就回來 | sandbox 被回收就**自己**回來(綁探活,不是計數器) |

「只擋成長」是可用性要求不是效能取捨:**縮小、同大小覆寫、刪除永遠放行**,否則一個人一旦
滿了就再也清不回來。

### 三層解析

```yaml
resources:
  per_app:
    default: { cpu: 1.0, memory: 512M, disk: 80M }   # App 沒宣告時吃這個
    max:     { cpu: 4.0, memory: 4G,   disk: 20G }   # App 不得超過(超過=開機失敗);也是單一 item 能調到的上限(硬碟也是)
  per_user:
    count: 3          # 同時活著的 sandbox 個數
    cpu: 6.0          # 那些活著的 sandbox 加總核心
    memory: 8G        # 加總記憶體
    disk: 50G         # 名下**所有 item** 的 workspace 加總
```

大小(`memory` / `disk`)可以寫 `512M`、`512MB`、`512 mb`、`1.5G`:數字加 K/M/G/T(1024 進位,大小寫不拘,
後面可多一個 B);小數要帶單位(`1.5G` = `1536M`)。設定檔裡 `0`、`max` 或留空是無上限。網頁上 item 環境大小與
「個人額度」的欄位讀同一套數字寫法(對照表 `tests/fixtures/size_spellings.json`);「個人額度」另外收 `0` / `max`
當作「這個人無上限」,留空則是沿用站台預設;item 不能設成無上限。

順序是 **app.json 的 `resources` ◇ `per_app.default` ◇ 今天的舊旋鈕**
(`sandbox.isolation.*` / `filestore.workspace_quota`),**逐維度**各自往下掉。
App 那一半怎麼寫見 [新增一個 App](adding-an-app.md#resources這個-app-一個-item-吃多少)。

**整段不寫 = 完全維持今天的行為**:`per_app` 落到舊旋鈕,`per_user` 全零 ⇒ 每個維度都無上限,
等於沒有准入控制。**`0` / 空字串一律是「這個維度不設限」,不是「額度為零」。**

**儲存用量不管有沒有設 `per_user.disk` 都會記、都會在 `/my-resources` 列出**——名下**每一個** item,
不只開過 sandbox 的(`docs/plan-storage-all-items.md`)。sandbox 正開著的 item 用 sandbox 量到的數字;
沒開著的用耐久儲存裡的大小,由背景的對帳補齊與更新:

```yaml
resources:
  disk_reconcile_interval_sec: 21600   # 多久對一次帳(秒);0 = 不對帳
```

對帳是 `blob-gc` worker 上的一種 job(`run_consumers` 全開時就在 API 自己身上跑),API 只負責每個
時窗由一個 pod 發出請求;**開機後第一個 tick 就發**,那一次就是把舊 item 補進帳本。用 `nfs_tree`
耐久儲存的部署,`blob-gc` worker 要掛上 `/mnt/workspaces`(`kubernetes/base/workers.yaml` 裡註解掉的
那組),沒掛的話對帳會**拒絕執行**(job 失敗),而不是把每個 item 記成 0。sandbox 被回收的 item,
數字最多晚一個對帳間隔才更新。

### 使用者自己調單一 item 的環境大小

使用者可以在 item 頁面的「沙盒」面板調**那一個** item 的 CPU、記憶體與硬碟,帳仍然記在 item 的
`owner` 上(硬碟:[plan-item-disk-size.md](plan-item-disk-size.md))。**App 的值是預設大小,`resources.per_app.max` 是天花板**([plan-item-size-ceiling.md](plan-item-size-ceiling.md)):

| 設定 | 對單一 item 的意思 |
|---|---|
| app.json 的 `resources`,沒寫就是 `per_app.default` | 沒人調過時的大小 |
| `per_app.max` | 最多能調到多大。面板在欄位下寫出「這個 App 最多 X」 |
| 沒設 `max` 的維度(`""`/`"0"`/`"max"` 都算沒設) | 天花板就是 App 的值——只能往下調;App 也沒有值時就沒有天花板 |
| 個人額度(`per_user`) | 最後再夾一層,`min(item 的值, 天花板, 個人額度)` |

**硬碟和 CPU／記憶體不同的地方**:它不是 sandbox 的資源,每次寫入都會讀它,所以**存下立刻生效、
沙盒執行中也能改**(其他 API pod 最多晚 5 秒);而且實際生效的值**必須大於目前已用量**——等於也不行(剛好用滿的工作區就是滿的,AI 對話會被拒絕)。要更小,先刪檔案。清除設定(回到 App 的大小)不做這個檢查。發布出去的副本沿用來源的硬碟設定。

例:`per_app.default` 1 核 / `512M`、`per_app.max` 4 核 / `4G` ⇒ 沒人調的 item 是 1 核 / 512M,
可以調到 4 核 / 4G 以內;設 16 核會存下,生效時夾成 4 核,面板寫「受這個 App 的上限限制」。

維運面要知道的:

- **選的是上限,不是預約。** 選了 4 核不會當下扣額度——只有 sandbox 活著才算,跟今天完全
  一樣。額度的帳是從心跳推導的,不是 create+1 / kill−1 的計數器。
- **預設 `min(App 的值, 個人額度)`,而且不落地。** 欄位空 = 沒人指定。調整某人的額度之後,
  他那些沒特別設定的 item 自動跟著變。
- **沒設 `per_user` 的部署看不到那半個面板。** 沒有額度就沒有「花費」這回事,畫 `0 / 0`
  是雜訊。但「環境在跑嗎、關掉它」那半邊**永遠都在**——那是關於機器,不是關於額度。
- **後端套不了 cgroup 時不給桿子**,並顯示「無法確認」。刻意不說「未強制」:`HttpSandbox`
  對「主機連不上」和「真的什麼都不限」回報同一個值,聲稱分得出來就是無中生有。
- **`change_permission` 現在可以從分享對話框授出去**(後端一直支援,UI 以前沒開)。它跟角色
  清單**分開呈現**,因為被授權的人可以再把這個 item 轉授給任何人,而且可以決定花掉 owner
  多少額度。
- **撞到額度的拒絕訊息會列出是哪些 item 佔著、就地可關**——但只對 owner 自己。協作者撞到
  owner 的額度時只會知道原因,不會看到那個人其他 item 的標題。

⚠️ 帳仍然記在 `owner` 欄位上,而它到今天還是任何有寫入權的人一個 PATCH 就能改掉
(issue #687)。整條規則的強度上限在那裡,這是知情的取捨。

### 特規使用者（個人覆寫）

一個數字套用到所有人一定不夠——總會有人要跑大東西。所以讀取是 **個人覆寫 ◇ 全站預設**,
而且**逐維度**:只設 `count` 就只有 count 變,cpu/memory/disk 照吃全站預設。

覆寫在 **`/my-resources` 的「個人額度（管理員）」區塊**設定——只有 superuser 看得到它,一般人連入口都沒有。底下的端點是同一套,要腳本化時直接用:

```bash
GET    /admin/user-resources/{user_id}   # 查某人目前的有效額度
PUT    /admin/user-resources/{user_id}   # 設覆寫,body 只帶要改的維度,例如 {"count": 10}
DELETE /admin/user-resources/{user_id}   # 清掉覆寫,回全站預設
```

- 不是 superuser 會拿到 **404 而不是 403**——「某人有沒有被開特例」本身不該外洩。
- **不用重啟**:下 PUT 的那個 pod 立即生效,其他 replica 最多 **5 秒**(memo TTL,沒有跨 pod
  失效廣播;宣稱「立即」會是這個部署形狀給不出的東西)。
- superuser 名單是 `server.superusers`(§4 的區塊地圖)。

### 撞到上限會發生什麼

**直接拒絕,不會自動幫使用者讓位**(不會 LRU 回收他自己的 sandbox)。三種 507,`detail.error`
不同因為**補救方式不同**:

| `error` | 什麼滿了 | 使用者要做什麼 |
|---|---|---|
| `workspace_quota_exceeded` | **這個 item** 的 disk | 刪這個 item 裡的檔案 |
| `user_quota_exceeded` | 這個人**所有 item** 的 disk 加總 | 要刪的檔案可能在**別的 item** |
| `sandbox_quota_exceeded` | 活著的 sandbox `count`/`cpu`/`memory`(`detail.dimension` 指明哪一個) | 關掉某個沙盒 |

擋在**使用者訊息存進去之前**(`chat_send.send`)、terminal 的 `POST /exec`、以及 workflow 執行;
**item 已經有活著的 sandbox 就直接放行**,那格他早就佔著了。排程觸發的 headless workflow 一樣
會被擋,但會留下可見的失敗紀錄——定時任務靜靜沒跑比擋下來更危險。

被擋的人自己解決的地方是 **`/my-resources`**:列出活著的沙盒(附**關閉**鈕)與各 item 的
儲存用量,兩者都配一條用量對上限的量表。實測一輪:`per_user.count: 1` 時第二個 item 的 exec 回
`507 {"error":"sandbox_quota_exceeded","dimension":"sandboxes","used":2,"limit":1.0}` → 進畫面顯示
`Live sandboxes 1 / 1` → 按 Close → `0 / 1 · No live sandboxes.` → 同一個 exec 回 200。

superuser 在同一頁的最下方多一個**個人額度**區塊,可以直接把某個人調高(見上一節)。

### 兩個要知道的前提

- **`cpu` / `memory` 的執行者是 sandbox 後端。** 正式環境是 `kind: http`,所以**沒有重新部署
  sandbox-host 就完全沒有效果**。`disk` 由本體執行,不受影響。這也是整套裡唯一沒有在真 host
  上驗證過的一段。

  同樣的理由決定了**用量怎麼算**:一個 App 沒宣告 `resources` 時,`SandboxSpec` 帶的是 `null`
  =「後端請用你自己的天花板」,而後端真的會套(`SANDBOX_HOST_CPU_CORES` / `sandbox.isolation.*`)。
  所以計費看的是**後端實際會套的數字**,不是請求裡寫了什麼——照請求算的話,沒宣告的 App 等於
  免費佔一顆核心,`/my-resources` 會在活著的環境旁顯示 CPU 0,per-user 的 cpu/memory 上限也
  永遠加總成 0 而不生效。http 後端向 host 的 `/healthz` 要這個數字(能力名 `resource-defaults`);
  **舊 host 沒有這個欄位就會少算**,而 `/health` 的 sandbox-host 探針會指出映像過舊。完全不設
  cgroup 的後端(mock、純 local process)回報 `null`,就真的不計費——沒有人執行的上限不該收費。
- ⚠️ **債務人是 item 的 `owner`,而那個欄位目前誰都能改**(issue #687 仍 OPEN)。它**不是**
  權限擁有者(權限走 specstar 的 `created_by`),所以把 `owner` 設給別人**不會失去任何控制權**
  ——item 照樣是你的,只有帳單跑到對方頭上。**在 #687 落地前,以上額度全部可被繞過。** 這是
  知情的取捨(額度先做、鎖定後補),不是疏漏。

## 7. `agents`：心智模型與雷區

這是最容易搞混、也最常改的區塊。心智模型：

- **`presets`**：LLM 後端的**庫**。每個 preset 綁一個 `model` + 系統 prompt + LLM endpoint（`base_url`+`api_key`），
  可選 `allowed_tools` / `suggestions` / sandbox image。
- **`workspace_chat[]`**：FE 的 RCA picker。**順序有意義——第一個是預設**，新調查自動掛它。每條參照一個 preset，可就地覆蓋任何欄位。
- **`kb_chat[]`**：KB 聊天面。形狀同 `workspace_chat`，但**解析後 `allowed_tools` 一定要含 `kb_search`**，否則開機 raise。
- **`infer_modules`**：模組推論分類器（#66），第一條帶 per-step 設定（`reasoning_effort` / `parallelism` / `collection`）。
- **`subagent_models`**：`run_agent`（委派 sub-agent）的**模型白名單**——preset 名的清單。設了之後，主 agent 呼叫
  `run_agent` 時可以多帶一個 `model` 參數、從這張清單裡挑一顆給 sub-agent 跑（例如把 grep 型子任務交給便宜的本地模型）；
  不帶＝sub-agent 照舊跟著這個對話的模型。**沒設或空清單＝這個參數整個不存在**，行為與從前完全相同。
  清單裡的名字必須存在於 `presets`，打錯開機就 raise。
  **範圍**：只作用於 `run_agent` 這個工具——聊天 turn 和 workflow 驅動的 turn 都拿得到這個參數（兩種 turn 共用同一條組裝路）。
  **不歸它管的**：workflow 節點**自身**跑哪顆模型（workflow.json 沒有這語法）、`ask_knowledge_base`/`infer_modules`
  （KB sub-agent，模型來自上面各自的 usage 清單第一條）、KB 聊天 picker。

`allowed_tools` 是**三態**：省略（None）= 給預設工具集；`[]` = 明確清空；`[a,b,c]` = 就這些。

### 三大雷區

1. **KB 聊天接非 `kb-default` 的 preset 卻沒補 `kb_search`** → 開機 raise（附修法路徑）。範例 3。
2. **picker 第一條就是預設**：想換預設模型，把它排第一。
3. **preset（哪顆模型）與 template 的 `_config.json`（哪些工具）正交合成**：picker 選 GPT，工具仍來自
   template（`rca-tools` / `ask_knowledge_base` 照給）。想改工具去改 profile，不是改 preset。

### VLM 主 agent 直接讀圖（`vision`）

主 agent 選了視覺模型（VLM）時，預設**牠仍看不到圖**：圖片一律繞去 `kb.vlm_llm` 那顆**獨立 VLM** 轉成文字再回來
（main → VLM → main）。兩次轉手＝慢，圖轉文＝掉資訊。在 preset 上標 `vision: true`，就告訴系統「這顆 model 自己看得到圖」：

```yaml
agents:
  presets:
    qwen-vl:
      model: ollama_chat/qwen3-vl
      vision: true          # ← 這顆 model 原生看得到圖
```

標了之後，兩種圖都直接進主模型的眼睛，**不再經過獨立 VLM、不再轉文字**：

| 圖從哪來 | 行為 |
|---|---|
| 使用者在對話框**夾/貼**的圖 | 送出當下就內嵌進該回合的使用者訊息 → 模型直接看到，**連工具都不用叫** |
| agent 自己在工作區**發現**的圖（`list_files` 找到、或自己產生的） | 牠呼叫 `read_image`，拿回的是**原圖**而非文字描述 |

雷區與邊界：

- **這是宣告式旗標，不自動偵測**：本地 Ollama 的 VLM model id 不在 litellm 的能力資料庫裡，自動偵測會誤判成「不支援」而默默失效——所以要你自己標。
- **預設 `false`＝維持原本行為**：純加法。沒標的 text-only 模型照舊走 `kb.vlm_llm` describer，一行行為都不變。
- **`read_image` 那條需要模型支援 tool calling**：有些 VLM（如 Ollama 上的 `qwen2.5vl`）根本不支援工具，那牠只吃得到「夾圖內嵌」這條路。
- **`kb.vlm_llm` 不能因此關掉**：它仍是 KB 攝取（圖片/PDF 視覺頁）與 text-only 主模型的 describer，兩者用途不同。

> `prompt_file` 三種寫法：`pkg:<dotted.package>/<file.md>`（隨 wheel 打包）、`/絕對路徑.md`、`相對路徑.md`（相對**這個 config 檔**的目錄）。
> 內建 8 個 preset 與完整範例 1–4，見 `config.example.yaml` 第 415 行起。

---

## 8. 訊息佇列（message queue）

兩條背景佇列——wiki 維護（#59）與 KB 索引（#82）——共用一個後端：

```yaml
message_queue:
  kind: simple          # simple | rabbitmq
```

- **`simple`**（預設）：job 就是共享後端上的 specstar resource，每個 pod 消化同一佇列。**多 pod 零額外基礎設施**
  （騎 specstar filestore 本來就需要的共享後端）。
- **`rabbitmq`**：broker 撐更高吞吐。旗鈕（`url` / `queue_prefix` / `max_retries` / `heartbeat_seconds`…）全可選，
  未設就吃 specstar 預設。⚠️ 慢的 index job 若比 `heartbeat_seconds` 久，要**調高**否則被回收。

搭配 `server.run_consumers`——一把鑰匙、三種形狀：
- `true`（預設）= 全包（本機/單 pod），API 進程自己消化每一種 JobType。
- `false` = API 純 producer（仍註冊 + enqueue，只是不消化），另跑 worker pod 各消化一個 JobType（見 [§5-C](#c-多-podk8s)）。
- `[index, card-gen, …]` = **只消費列出的 JobType**，其餘留在 queue 給 worker（或永遠不跑）。單機想要「全部，但 `chat-video` 除外」
  就是這種寫法。名字對 `python -m workspace_app.worker` 那張表驗證（`index` / `wiki` / `card-gen` / `sanity` / `eval` /
  `graph` / `kb-import` / `blob-gc` / `chat-video`）——拼錯**開機就拒絕**並列出合法名。沒列到的那幾種，開機 stdout 上
  `→ start index consumer …` 那幾步之後會有一行 `⚠ consumers: NOT consumed on this process: chat-video, graph, … (their jobs
  stay pending until a worker takes them)`（名字排序），這是 job 一直 `pending` 時唯一會說出原因的地方。列了但這個部署
  沒接線的（例如 `kb.retrieval_llm: null` 的部署沒有 `graph`）另有一行 `⚠ consumers: listed in run_consumers but not wired
  on this deployment: graph (nothing to start)`。就這三種形狀，其餘一律開機拒絕並印出合法寫法：YAML 的 `null`（含
  `run_consumers:` 空值）、`0` / `1`、空字串 `""`、mapping，和環境變數給的任何不是 `true` / `false` / JobType 名的字串
  （`no`、`0`、`,`）。
- 用環境變數給（`run_consumers: ${RUN_CONSUMERS}`）三種都吃：`true` / `false`（不分大小寫）/ `index,card-gen`（逗號分隔）。
  ⚠️ 在這版之前，`${RUN_CONSUMERS}` 給 `"false"` 到手的是**字串** `'false'`——truthy——所以「純 producer」的 API 其實在消費所有 job；
  這版起字串會被正確解析（[migrations.md#pr-840](migrations.md#pr-840)）。

---

## 9. KB 子系統

用到知識庫就會碰。重點分群：

```yaml
kb:
  embedder:
    model: ollama/bge-m3        # 換模型 = 重建索引事件；維度用 KB_EMBED_DIM / KB_EMBED_MODEL 對齊（見 §13）
    fallbacks: []               # 同一模型的副本 endpoint（不同嵌入模型會毀掉向量空間，別亂填）
  chunker: { max_tokens: 256, overlap: 32 }
  retrieval_llm:                # kb_search 的 multi-query / HyDE / rerank 用哪顆 LLM
    preset: kb-retrieval        # 寫 kb.retrieval_llm: null 可整組關掉
  retrieval:
    enhancements:               # recall ↔ 延遲的旋鈕，每個是 {default, max}
      expand: { default: 1, max: 3 }     # 改寫幾種問法；0=關
      hyde:   { default: 0, max: 1 }     # 假設文件探測；0=關
      rerank: { default: true, max: true }
    quality_weight: 0.10        # #105 文件品質先驗強度（很小是刻意的）；0=關
    quality_floor: null         # #105 絕對門檻：分數低於此的文件直接剔除；null=只降權不剔除
    sparse_corpus_cap: null     # 關鍵字（BM25）一次最多撈回幾個 chunk；null=不封頂（見下）
    context_chars: 2000         # 命中前後各至少帶多少字元的前後文（整塊取、可跨檔）；0=關（見下）
    rerank_context_chars: 4000  # rerank 每個候選最多看到多少前後文（以命中為中心）；null=不設上限、0=只看命中
  max_searches_per_turn: 3      # 每則 KB 回覆的 kb_search 次數上限（#195）；null=不限
  max_searches_ceiling: 10      # FE per-message 次數 picker 的上限（#334）
  vlm_llm:   { preset: kb-vlm } # 圖片/PDF 視覺頁；null=圖片上傳存 0 chunk 直到設好再重索引
  wiki:
    llm: { preset: wiki-default }   # wiki 維護/閱讀 agent；null=關掉 wiki 維護
```

- **改嵌入維度 = 重建索引**：`DocChunk` 的向量欄寬在 class 定義時綁死，改了要重跑索引。
- `vlm_format_llm` / `deck_vlm` / `quality_judge` 省略時各自 fallback（`retrieval_llm` / `vlm_llm` / `retrieval_llm`）；
  細節與 off-switch 見 example 第 292 行起。

### `sparse_corpus_cap` —— 關鍵字檢索的封頂

檢索有**兩條各自獨立的路**：語意（向量）與關鍵字（BM25）。這個設定**只管關鍵字那條**。

關鍵字那條會先用 `text` 的三連字索引挑出「字面上像」的 chunk 再排序。問題是這個過濾**只對罕見詞
有效**：查 `quibblezorp` 可能只挑出 1 個，但查 `temperature` 這種常見詞，幾乎整個 collection
都「像」，等於沒縮 —— 而真實問句幾乎一定含常見詞。

`sparse_corpus_cap` 就是那條路的上限：**一次最多只從資料庫撈回這麼多個 chunk**（取最相似的），
不管有多少個命中。

| 設定 | 效果 |
| --- | --- |
| `null`（預設） | 不封頂。常見詞查詢可能把整個 collection 撈回來 |
| `1000` | 保守起步；幾乎不影響結果，但最壞情況大幅收斂 |
| `200` | 更快，但 BM25 看得到的範圍變窄，漏掉的機會上升 |

**為什麼封頂相對安全**：語意那條路**完全不受這個上限影響**，照樣搜遍每一個 chunk。所以某個 chunk
就算掉出關鍵字的前 N 名，語意搜尋仍可能找到它，兩邊結果最後會合併。剩下的風險很窄 —— 只有
「**只能靠字面完全比對才找得到**（例如料號、型號這種語意上沒特徵的字串）」**而且**又剛好掉出前 N 名，
兩個條件同時成立才會漏。

**調整前請先量**：用 #535 的檢索評測跑一次不封頂的 baseline，設了之後再跑一次，比 recall@k / MRR，
確認沒退步再往下調。評測需要真實 collection 與可用的 LLM。

> `quality_weight` / `quality_floor` 在此版之前**設了不會生效**（loader 接受該 key 但建構時被丟掉）。
> 現已修正 —— 若你的 `config.yaml` 早就寫了這兩個值，升級後它們會**開始真的作用**，
> `quality_floor` 尤其會開始剔除低分文件。

### `context_chars` —— 命中處的前後文（plan-rag-context P2）

向量檢索找到的是「**用字跟問題最像**」的那一塊；真正需要的補充（參數表、定義、下一段）往往用字不同，
所以**永遠排不上來**——這是結構性的，不是調參能解的。而模型讀到的那一塊本身通順，它**不知道自己
少了東西**，也就不會主動去查。所以前後文是**無條件補**的，不等模型開口。

每個命中會往**前**至少補 `context_chars` 個字元、往**後**也至少補 `context_chars` 個字元，
以**整塊 chunk** 為單位（不切半句）。這份文件補完了，就接到**文件樹上的下一份／上一份**（同一個
collection 內、樹的順序 = 你在文件樹看到的順序，資料夾在前、檔名自然排序），檔案交界處會標一行路徑（和 `kb_grep`、`read_lines` 用的是同一個座標），
模型看得出跨了檔。補進來的文字是 **rerank 排序和模型閱讀**的對象；引用 `[n]` 仍然指向命中的那一段，
引用卡片的摘錄和文件頁的 highlight 不會變成一大坨。

| 設定 | 效果 |
| --- | --- |
| `2000`（預設） | production 管線下英文約多帶 1.4 塊（一塊 ≈1,452 字元）、中文約 13 塊（一塊 ≈154 字）——預算是字元,兩邊拿到的文字量差不多,這正是用字元當單位的用意 |
| `0` | 關掉：不補前後文、rerank 只看命中（只有一處不同於舊版——同一份內容被多個 collection 持有時，命名以搜尋範圍內的持有者為準，這是 P5 的修正、不受此 knob 影響） |
| `null` / 負數 | **拒絕載入**（開機即報錯、點名這個鍵）——這裡沒有「不設上限」，關掉請用 `0` |
| 更大 | 模型讀到的段落更寬；rerank 那邊由 `rerank_context_chars` 另外封頂（見下），不會跟著等比例長 |

**`rerank_context_chars`**：rerank 是 listwise——約 20 個候選塞進**同一個** prompt。沒有上限時，預設的
`context_chars=2000` 會讓那個 prompt 從英文約 2.9 萬字元長到 11 萬（4×）、中文從 3 千長到 8.4 萬（**27×**）；
rerank 模型的窗口不夠時會**從前面截斷、問題被截掉**、排序變雜訊且不報錯。所以每個候選送給 rerank 的前後文
以命中為中心封頂在 `rerank_context_chars`（預設 4000）：模型仍然是在排「會交付的東西」的核心，但 prompt 大小有界。
確定 rerank 模型有 1M 窗口的部署可以設 `null`；`0` 回到只看命中（此版之前的行為）。

**權限**：前後文會讀到「檢索沒選中」的文件，所以它套用**跟檢索一模一樣**的範圍——集合層／單文件的
權限、`#308` 的個人排除、`#518` 的正向限定（卡片連結、P3 的資料夾）。讀不到的鄰居會被**跳過、
繼續往下找**，不會被讀到、也不會被點名。

**要讓兩份檔案在檢索時互為前後文**：放同一個資料夾、檔名前面加阿拉伯數字編號（`01_…`、`02_…`）。
這是唯一保證的順序手段；中文數字和全形數字不算數字。

**部署**：走訪是列出整個 collection 再從每一列的資料讀 `path` 排序，**不**依賴 `path` 索引，
所以不需要 migrate；只有在一次搜尋真的走到某份文件的邊界時才會列一次，並在該次搜尋內快取。

---

## 10. 其它常用小區塊

```yaml
runner:  { max_retries: 2, max_turns: 10 }                 # RCA agent loop
history: { max_messages: 40, max_context_tokens: 24000 }   # 跨回合記憶（預設吃本地 qwen3 ~32K；換大模型調高）
read_file: { max_lines: 2000, max_chars: 200000 }          # 讀檔工具上限
exec:    { output_max_chars: 30000, tool_output_max_chars: 200000 }
#          ↑ 單一指令輸出上限（比 read_file 小，因會跨回合累積）；同一預算也管
#            列表工具（list_files / list_sources）與寫入被拒時回吐的檔案內容。
#          tool_output_max_chars 是「任何一個工具單次結果」的絕對天花板，對每個
#            工具一律套用（不倚賴各工具自己記得節制）。它是保險絲，所以設在合理
#            單次答案的最寬處（一次完整 read_file）；小 context 模型請調低。
```

### `goal`：目標自動續跑（#613 / #615）

```yaml
goal:
  checker: { preset: "cheap" }   # 判「目標達成了嗎」的便宜模型；null = 整個 goal 功能關閉
  max_rounds: 3                  # 上班時間的自動續跑輪數上限
  offhours:                      # 下班時間的無人看管長跑（#615）
    window: "19:00-08:00"        # 空字串（預設）= 下班長跑整個關閉
    timezone: "Asia/Taipei"      # IANA 時區名稱
    max_rounds: 30               # 一個 goal「跨所有夜晚」的總額度，不是每晚重新給
    yield_after_human_minutes: 30
    max_concurrent: 3
    poll_seconds: 60
```

- `window` 跨午夜是常態，不是邊角；`timezone` 一定要寫 IANA 名稱，**別依賴容器的時鐘**——base image 換了你的下班窗會跟著漂，而且沒人查得到。窗沒設或打錯、時區名稱無效 → 下班長跑**關閉**（不會亂猜一個時段,也不會讓每 60 秒的掃描迴圈爆掉），聊天面板上那個勾選框會直接顯示停用。
- `offhours.max_rounds` 是**累計**的:一個 goal 花掉就沒了,所以跨三個晚上的任務跑得完,又不會變成每晚無限續命。上班的 `max_rounds` 是**另一個**計數器,兩者分開算。
- **四種結局各自有交代**:達成 / 卡住(連續 2 輪沒進展就停下等人,不會把額度燒完)/
  額度用盡 / 窗關了(還沒做完,今晚接著跑)。**過夜跑過的**才會在對話寫一則交班摘要
  (一次便宜模型呼叫)+ 響鈴通知;白天你自己看著跑完的不會通知——為看得到的事情
  響鈴只會訓練你忽略下一則。
- **哪幾天算上班日不在這裡**——那是 `WorkCalendar` 資源(網頁上 `/work-calendar` 編輯),因為國定假日和補班日年年不同,記一筆「下週六要上班」不該是改設定檔加重啟 pod。

---

## 11. 忙碌時的 LLM 備援（failover）

有多顆模型、任一顆會塞車時，給 preset 一條 `fallbacks:`（其它 preset 名，依序），忙了就切下一顆並把忙的那顆
放 cooldown。全域門檻在 `failover.*`，preset 可逐一覆蓋（hosted 模型要放寬 `ttft_timeout_s`）：

```yaml
failover:
  ttft_timeout_s: 8       # streaming：這麼久沒吐第一個 token ⇒ 切
  cooldown_s: 30          # 忙的 (model,endpoint) 被跳過多久
  num_retries: 2          # 切之前同 endpoint 快速重試幾次
  round_backoff_s: [1, 2, 4, 8, 16]  # 整條掃完沒結果就重掃，長度=重掃輪數；[]=只掃一次
  total_deadline_s: 120   # 忙碌/故障掃描的整回合上限；到了就吐可讀的「模型忙，稍後再試」而非卡死
  rate_limit_budget_s: 7200  # 例外：429（rate limit）不切線、在原 endpoint 等它聲明的窗口，
                             # 等待秒數累計不超過這個池（每次 agent run 一池）；超過才停用該線改走備援。
                             # 設 0 = 鏈內不等，429 一律停用該線並切換；但整條鏈都因 429 停用時，
                             # 外層的單次呼叫重試（#915）仍會再等最多 120 秒才放棄。
                             # 只影響 agent 對話鏈；KB 檢索鏈遇 429 本來就直接停用＋切換，設了無效。
```

互動用的 head preset 把重掃壓短（有人在等）；index/batch 的 head 反而要放長。範例見 example 第 235 行。

---

## 11.5 每個使用者的 LLM 憑證與呼叫 lane★接自家系統

對外的 LLM gateway 若**不是**用 bearer token 認證（例如吃 session cookie），或要對「背景工作」收更緊的
rate limit，兩件事靠**同一個縫**：`ITokenService`（`src/workspace_app/tokens/`）。

這個縫只做一件事：**在每次 LLM 呼叫前，替「這個使用者、這條 lane、這個 endpoint」換一組憑證**。
本專案**不做限流**——配額由對面 gateway 執行，我們只負責把憑證與 lane 送到 wire 上。

### 你要實作什麼

一個方法：

```python
from workspace_app.tokens import CallLane, ITokenService, LlmCredential


class OurGatewayCredentials(ITokenService):
    async def get_credential(
        self, user_id: str, current_key: str | None, lane: CallLane
    ) -> LlmCredential:
        session = await our_sso.session_for(user_id)   # 你們的邏輯
        return LlmCredential(
            api_key=current_key,                        # 照舊送 Authorization: Bearer
            headers={
                "Cookie": f"OUR_SESSION={session.token}",   # 名稱你們決定
                "X-Call-Lane": lane,                        # gateway 用它套不同配額
            },
        )
```

- `user_id`：這次呼叫替誰跑。互動 turn 是送訊息的人；背景 turn 是 `acting_user`（見下表）。
- `current_key`：這個 endpoint 原本要用的 key（preset 的 `llm_api_key`，或 runner 的預設）。
  同一個 turn 可能有多個 endpoint（failover 鏈），**每個都會各問你一次**。
- `lane`：`"interactive"`（有人在等）或 `"background"`（系統自己在跑）。
- 回傳的 `headers` **原樣**變成該次請求的 HTTP header——litellm 對 `openai/*`、`ollama_chat/*`、
  `ollama/*` 三條路都照送。**這個縫不決定 header 叫什麼**：cookie 名稱、lane 放哪個 header、值長怎樣，
  全在你們的 impl。

**三條必須遵守的契約**：

1. `api_key=None` 的意思是「不送顯式 key」（例如本機 Ollama 不需要），**不是**「這個 user 沒有 token」。
2. 查不到這個 user 的憑證時，要嘛 fallback 回 `current_key`、要嘛丟例外——**不可以**回一個空憑證，
   那等於把認證整個拔掉送出去。
3. 丟出的例外**不會被吞掉，也不會被重試**：憑證在每一輪開始時解析一次（`_run_once`），落在單次模型呼叫的
   重試層（`agent/call_retry_model.py`）之外，所以例外直接結束這一輪，使用者看到的是說人話的錯誤＋可展開的
   技術細節（[#915](migrations.md#pr-915)）。一個回合只會打你們的系統一次；要不要重試、要不要熔斷，由你們的
   impl 自己決定。

### 怎麼插進來

兩條路，挑一條：

**A. 改 composition root 一行**（`src/workspace_app/factories.py`，`get_runner()` 裡）：

```python
    return LitellmAgentRunner(
        ...
-       token_service=PassthroughTokenService(),
+       token_service=OurGatewayCredentials(),
    )
```

**B. 不動本專案的檔案**，自己組 runner 傳進 `create_app`（`__main__.py` 的做法就是這樣，
它只是把 `get_runner(settings)` 的結果丟進去）：

```python
from workspace_app.api import create_app
from workspace_app.api.litellm_runner import LitellmAgentRunner

app = create_app(..., runner=LitellmAgentRunner(..., token_service=OurGatewayCredentials()))
```

**憑證會過期**（session cookie 幾乎一定會）就包一層 `CachingTokenService`：

```python
from workspace_app.tokens import CachingTokenService

token_service = CachingTokenService(OurGatewayCredentials(), ttl_seconds=300)
```

它是 `{(user_id, lane): (credential, expires_at)}` 的 TTL 快取，**只快取成功**（丟例外不會被記住），
且 **lane 是 key 的一部分**——把互動 turn 剛拿到的憑證餵給背景 job，正是 lane 要防的事。
它**沒有**「401 就作廢重取」的路：TTL 要設得比憑證壽命短。

沒接任何 impl 時的預設 `PassthroughTokenService` 回傳 endpoint 原本的 key、零 header，
所以現有部署的行為**一字不差**。

### lane 是誰決定的

由**建 turn 的地方**決定，預設一律 `background`——漏標只會讓那次比較慢，反過來讓批次吃掉互動配額
才是這功能要防的事：

| 誰 | lane |
| --- | --- |
| 聊天送出（item / chat 兩個路由）、KB chat 送出 | `interactive` |
| goal 自動續跑、workflow node、card generation、wiki 維護 | `background` |
| sub-agent（`ask_knowledge_base`） | 繼承呼叫它的 turn |

⚠️ goal 自動續跑走的是**跟人送訊息同一個** `ChatSendService.send`，方法本身分不出來，所以 lane 由呼叫端傳。
新增一個會驅動 turn 的入口時，若那裡有人在等，記得傳 `lane="interactive"`；不傳就是 background。

### 怎麼確認你接對了

不要只看單元測試——中間任何一層都可能把 header 弄丟，而「cookie 沒送到」在 gateway 端看起來
跟「密碼錯」一模一樣。照 `tests/tokens/test_credential_reaches_the_wire.py` 的手法：
起一個本機 HTTP server 當假 gateway，跑**真的 runner**打過去，直接讀 wire 上的 header。

### 目前不在這條線上的

`kb/llm.py`（multi-query / HyDE / rerank）、`kb/embedder.py`、`kb/vlm/`、health check 的 replay——
它們直接呼叫 `litellm`，且**沒有 user 可解析**，所以維持用設定檔裡的 key。若 gateway 要求所有呼叫
都帶 cookie，這幾條要另外處理（並先決定「這些呼叫算誰的」）。

另外：限流由 gateway 執行 ⇒ **429 會直接回到我方**，而背景那條路目前沒有退避重試
（`failover` 只在設定了多 endpoint 時才會切換）。

⚠️ **憑證會被寫進 LLM log**：`extra_headers` 會進 litellm 的 `optional_params`，而
`observability.llm_log` 的 `request` 區塊為了「可複製重播」刻意存真值（`api_key` 本來就是）。
不想讓 session cookie 落地就把它關掉（`observability.llm_log.enabled: false` 或 `WORKSPACE_LLM_LOG=0`，見 §12）。

---

## 12. 觀測（observability）

```yaml
observability:
  llm_log:
    enabled: true      # 環境變數 WORKSPACE_LLM_LOG=0 可直接關（正式環境 off-switch）
    dir: logs/llm
    keep_days: 0        # 0 = 全留（手動清）
  telemetry:
    keep_days: 14       # 遙測事件（telemetry-event）保留天數；0 = 全留
```

每筆生成呼叫留完整 JSON（`request` 區塊就是 `litellm.completion(**request)` 的 kwargs，可直接複製重播，
或跑落地的 `logs/llm/replay.py <file>`）；嵌入/rerank 只留一行索引。刪一天：`rm -rf logs/llm/<date>`。

`telemetry.keep_days`：遙測面板與 `/monitor` 讀的 `telemetry-event`（agent 每次 LLM 呼叫、每個工具的
trace/span，內容含送進模型的完整對話；以及 #407 的儲存統計）。超過天數的由 `blob-gc` 佇列上的清除 job
永久刪除——API 每 10 分鐘提出一次，由消費 `blob-gc` 的 process 執行（`blob-gc` worker，或 `server.run_consumers` 開著的 API），每次有時間上限，積很多時分幾次清完。
`0` = 全留，資料表只會一直長（見 `docs/plan-telemetry-retention.md`）。

---

## 13. 環境變數★重點

環境變數分**三類**，別搞混：

### A. 框架行為（程式直接讀）

| 變數 | 作用 |
|---|---|
| `WORKSPACE_APP_CONFIG` | 改讀哪個 `config.yaml`（優先於 `./config.yaml`，低於 `--config`） |
| `WORKSPACE_LLM_LOG` | `0` = 關掉 LLM 呼叫記錄（不用改 config 的正式 off-switch） |
| `WORKSPACE_AGENT_STREAM` | `0` = 非串流逃生門（agent 一次抓完整回應，不逐字串流） |
| `WORKSPACE_TOOLS_DIR` | 預建工具包目錄（等同 `tools` 區塊；`prebuilt` 模式的產物路徑） |
| `WORKSPACE_VIEW_PLUGINS_DIR` | runtime view plugin 目錄；`view_plugins.dir` 有填時以設定為準 |
| `WORKSPACE_PERF_TOOLS_CACHE` | `1` = 內建工具的說明只算一次、之後重用（預設關）。結果和關閉時相同，只是不再每開一次頁面就重建每個工具的 schema（[plan-api-cpu](plan-api-cpu.md)） |
| `WORKSPACE_PERF_PROBE_COALESCE` | `1` = 同一個 item 同一瞬間的「沙盒還在嗎」共用一次正在進行的詢問（預設關）。不記住答案，沙盒不見時照樣重建 |
| `WORKSPACE_PERF_SUMMARY_S` | 每個 process 每幾秒印一行 `perf-summary`（開關狀態、CPU 秒數、請求數、5xx、主要路由 p50/p95），預設 `60`；`0` = 不裝。用來比較開關開／關的 pod |
| `KB_EMBED_DIM` | **嵌入維度**（明確指定，優先最高）。設錯會毀掉向量欄 |
| `KB_EMBED_MODEL` | 沒設 `KB_EMBED_DIM` 時，用模型名去內建表推維度（單旋鈕設法） |
| `KB_CODE_EMBED_MODEL` | 同上，code 專用嵌入的維度來源 |

> **嵌入維度解析順序**：`KB_EMBED_DIM` 明確值 > `KB_EMBED_MODEL` 查內建表（bge-m3=1024、
> nomic-embed-text=768、openai text-embedding-3-small=1536…）> 都沒設且模型不認得 → **raise**
> （不靜默給預設，免得毀了 `DocChunk` 向量欄）。空/離線 → bge-m3 的 1024。

### B. `config.yaml` 裡的 `${...}` 密鑰（載入時代入，未設就 raise）

名字**由你在 config 裡自己取**，這些只是 example 用到的慣例名：

| 變數 | 出現在 |
|---|---|
| `SPECSTAR_PG_DSN` | `filestore.pg_dsn`（specstar Postgres DSN） |
| `RABBITMQ_URL` | `message_queue.rabbitmq.url` |
| `LLM_API_KEY` | 頂層 `llm.api_key`（preset 沒寫時的預設 endpoint） |
| `OPENAI_API_KEY` / `ANTHROPIC_API_KEY` | `agents.presets.*.llm.api_key` |
| `KB_EMBED_API_KEY` / `KB_CODE_EMBED_API_KEY` | `kb.embedder.api_key` / `kb.code_embedder.api_key` |
| `GIT_DEFAULT_TOKEN` | `kb.git.default_token`（自架 GitLab 的 PAT） |
| `RUN_CONSUMERS` | `server.run_consumers`（可用 env 控制 producer/consumer 角色） |

### C. sandbox-host 服務（**獨立進程/映像，不吃這份 config**）

只有你用 `sandbox.kind: http` 時、設在 **sandbox-host pod** 上，見 `deploy/sandbox-host.example.yaml`：

`SANDBOX_HOST_BIND`、`SANDBOX_HOST_UID_MIN` / `_UID_MAX`、`SANDBOX_HOST_MEMORY_MAX`、
`SANDBOX_HOST_CPU_CORES`、`SANDBOX_HOST_PIDS_MAX`、`SANDBOX_HOST_CGROUP_ROOT`、`SANDBOX_HOST_ROOT`、
`SANDBOX_HOST_EXEC_TIMEOUT`、`SANDBOX_HOST_LOG_TIMEOUT`、`SANDBOX_HOST_TOOLS_DIR`、`SANDBOX_HOST_IDLE_TTL`、
`SANDBOX_HOST_ARCHIVE_PACK`、`SANDBOX_HOST_PACK_DRAIN_S`、`SANDBOX_HOST_USAGE_SAMPLE_S`、
`SANDBOX_HOST_USAGE_WINDOW_S`（容量規劃的沙盒用量，見 §15）（＋ host 綁定用的 `POD_IP` / `PORT`）。

---

## 14. 常見「改了沒生效 / 開機報錯」對照

| 症狀 | 多半是 |
|---|---|
| 改了設定沒反應 | 讀到別的 config 檔——看開機 log 印的 `config: <path>`，確認不是預設的 `./config.yaml` |
| 開機 `unknown key` | YAML key 打錯字（嚴格驗證） |
| 開機抱怨 `kb_search` | `kb_chat` 接了沒 `kb_search` 的 preset（補 `allowed_tools: [kb_search]`） |
| 開機 `${X}` raise | 密鑰環境變數沒設 |
| 多 pod 檔案樹一下有一下沒 | 用了 `kind: local` 卻沒共享 `sandbox.root`，或該用 `kind: http`（見 §5-C） |
| KB 搜不到東西 / 維度錯 | 換了嵌入模型沒對齊 `KB_EMBED_DIM` 且沒重建索引 |
| 圖片上傳 0 chunk | `kb.vlm_llm` 沒設 / 被設成 `null` |

---

## 15. capacity（容量規劃）

給 superuser 的容量頁（`/capacity`）。平台**不存任何東西**：用量紀錄是 stdout 的 JSON 行，由你們的收集器送進
ES；頁面讀的四個資料來源由你們實作。整套說明（紀錄格式、ES mapping、四個介面與範例、怎麼檢查）在
[容量規劃 capacity.md](capacity.md)。

| key | 預設 | 意思 |
|---|---|---|
| `capacity.record` | `true` | 寫用量紀錄（每個請求、對話回合、job 的次數與時間）。`false` = 這個 app 與 worker 不記、LLM 標籤不送；sandbox-host 是另一個服務，要停它的沙盒紀錄設 `SANDBOX_HOST_USAGE_SAMPLE_S=0` |
| `capacity.sink` | `""` | 自己的 `UsageSink`（dotted path）；空 = stdout 一行一筆 JSON |
| `capacity.window_s` | `300` | 每個行程把用量加總的時段（秒），要整除 3600 |
| `capacity.queue_max` | `10000` | 寫出佇列能排幾筆；滿了就丟、記在 `meta` 紀錄 |
| `capacity.llm_tags` | `true` | LLM 呼叫帶 `x-litellm-tags`（人、App、用途）。要關的情況：LiteLLM proxy 設了 `general_settings.reject_clientside_metadata_tags: true`（帶標籤的請求全被拒）、開了 tag routing 又沒有 `default` pool、或模型直接呼叫外部供應商（標籤裡的使用者 id 會送出去） |
| `capacity.usage_records` | `""` | ① 平台用量紀錄的讀取端（你們的 `UsageRecordSource`） |
| `capacity.resource_metrics` | `""` | ② pod 與機器用量與容量（`ResourceMetricsSource`） |
| `capacity.gpu_metrics` | `""` | ③ GPU 用量（`GpuMetricsSource`） |
| `capacity.llm_requests` | `""` | ④ LiteLLM 請求紀錄（`LlmRequestSource`） |
| `capacity.step_s` | `300` | 分析的時段（秒），要是 `window_s` 的整數倍、而且整除一天；90 天的期間用它的倍數裡最小的、至少 900 又整除一天的那個 |
| `capacity.lag_s` | `600` | 最新的這幾秒不算（等 ES 收進來） |
| `capacity.timezone` | `""` | 「一天」從哪個時區的午夜切（IANA 名稱）；空 = UTC |
| `capacity.max_rows` | `5000000` | 一次分析最多讀幾列；超過就停下並請人改看較短的期間。管的是讀進來的列（每列約 45–60 bytes），不是每人每條線的陣列（見 [capacity.md §6](capacity.md)） |

開機會擋下用不了的值（`window_s` 不整除 3600、`step_s` 不是它的倍數或不整除一天、不存在的時區、
`queue_max` / `max_rows` 不是正數、`lag_s` 是負數），並說是哪個 key。

sandbox-host 那側（環境變數）：`SANDBOX_HOST_USAGE_SAMPLE_S`（預設 `60`，每幾秒讀一次每個沙盒的 cgroup；
**`0` = 不量**）、`SANDBOX_HOST_USAGE_WINDOW_S`（預設 `300`，幾秒寫一筆；要整除 3600——不整除的值，包括 `0`，
起不來——而且要整除 `capacity.step_s` 或是它的整數倍，90 天期間的時段（預設 900 秒）也一樣：預設 `step_s: 300`
下只有 300 的因數（例如 60、100、150、300）和 900、1800、3600 可以；否則分析放不進時段，`capacity check` 會報錯）。

檢查四個來源的實作：`uv run python -m workspace_app.capacity check --hours 24`。

---

## 相關文件

- [`configs/config.example.yaml`](https://github.com/HYChou0515/ai-workspace/blob/master/configs/config.example.yaml) — 逐行權威參照（每個 key 的完整註解）
- [部署指南 deployment.md](deployment.md) — 用程式/factory 換整塊實作、生產環境注意事項
- [開發者導覽 index.md](index.md) — 30 秒心智模型與抽換點
- [系統架構 architecture.md](architecture.md) — 每層職責與為什麼這樣切
- `deploy/sandbox-host.example.yaml` — sandbox-host 服務的 `SANDBOX_HOST_*` 設定
- `kubernetes/base/` — 多 pod 佈署範本（`deployment.yaml` / `workers.yaml` / `pvc.yaml`）
