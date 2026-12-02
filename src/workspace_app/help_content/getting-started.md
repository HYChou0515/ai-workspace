# 開始使用 / Getting started

歡迎使用這個工作平台。這裡把你的多個 App 與共享的知識庫(Knowledge Base）放在一起。

Welcome. This platform brings your apps and a shared Knowledge Base together in
one place.

## 平台是什麼 / What this platform is

- **App(應用）**:每個 App 是一個聚焦的工作區。從首頁的卡片點進去就能開始。
  Each app is a focused workspace — open one from a card on the home screen.
- **知識庫 / Knowledge Base**:共享的文件、wiki 與聊天都在這裡。文件上傳後會被索引,
  之後可以用 AI 帶引用地問答。
  Shared documents, wikis, and chat live in the Knowledge Base. Uploaded
  documents are indexed so the AI can answer questions about them with citations.

## 怎麼開始 / How to start

1. 從首頁(Launcher）挑一個 App,或進入知識庫。
   Pick an app from the launcher, or open the Knowledge Base.
2. 在知識庫建立一個 collection、上傳文件,文件就緒後即可被搜尋。
   Create a collection in the Knowledge Base and upload documents; once they are
   ready they become searchable.
3. 在任何聊天視窗用自然語言提問。回答會附上 `[n]` 引用,點擊可跳到來源。
   Ask questions in natural language in any chat. Answers cite their sources as
   `[n]`, which you can click to open.

## 工作區的檔案與執行環境 / Your workspace's files and environment

- **檔案會保留**:工作區裡的檔案會一直跟著它,環境重新啟動也還在。
  Your workspace's files stay with it, across restarts of its environment.
- **裝上去的東西會重新建立**:環境啟動時,Python 套件(`.venv`)會依專案的 lock 檔重新安裝;
  `node_modules` 則是在執行 `pnpm install` 時才會裝回來(WUI 的重新建置會自動執行);
  `~` 底下的東西從空的開始。所以要留下來的套件,請用 `uv add` 或 `pnpm add` 加進專案;
  要留下來的設定,請寫在專案自己的檔案裡(`package.json` 旁的 `.npmrc`、`pyproject.toml`、
  不加 `--global` 的 `git config`)。用 `uv pip install` 裝的、或直接改 `node_modules`
  的內容,換一次環境就不見了。
  What is installed is rebuilt: when the environment starts, Python packages
  (`.venv`) are reinstalled from the project's lock; `node_modules` comes back
  when `pnpm install` runs (a WUI rebuild runs it for you); and `~` starts
  empty. Add packages you want to keep with `uv add` or `pnpm add`, and put
  settings in the project's own files (`.npmrc` beside `package.json`,
  `pyproject.toml`, `git config` without `--global`). Anything installed with
  `uv pip install`, or changed by hand inside `node_modules`, is gone after a
  restart.
- **重新啟動後第一次可能比較慢**:重新安裝會用快取,但伺服器重新部署過後快取可能是空的,
  那一次就得重新下載。
  The first start after a restart may be slower: reinstalling uses a cache, but
  after the servers are redeployed that cache may be empty, and then everything
  is downloaded again.

## 需要協助時 / When you need help

- 點頂部導覽列的 **Help** 隨時回到這個說明頁。
  Click **Help** in the top navigation bar to return to this page anytime.
- 在這個說明頁直接問 AI「怎麼……」,它會依使用說明與更新紀錄回答。
  Ask the AI here "how do I…" and it will answer from this guide and the
  release notes.
