# 本地 AI 自動化批次執行工具 (Local AI Batch Runner)

這是一個專為本地端大型語言模型（Ollama 與 LM Studio）設計的自動化批次執行工具。透過監控特定資料夾中的 `.json` 任務設定檔，程式能夠自動執行多步驟、多模型輪替、多模態（圖片輸入）、串接前次輸出（Pipeline）、即時串流存檔與快取清理等進階推論任務。

---

## 主要功能

* 雙後端支援：原生支援 Ollama 與 LM Studio（透過 OpenAI 相容介面）。
* 自動化任務佇列：持續掃描 `Datas/RunAI/Auto` 資料夾，依檔名排序依序執行任務；內建檔案寫入防抖（Settle）機制，避免讀取到尚未複製完成的檔案。
* 多步驟工作流 (Pipeline)：單一 JSON 內可設定多個執行步驟，並支援透過 `{[(LastResult)]}` 將上一步驟的輸出結果自動帶入下一步驟的 Prompt 中。
* 多模型輪替與迴圈：單一步驟可指定多個模型並設定執行次數（`Loop`），自動輪流呼叫不同模型進行生成或比較。
* 動態變數與外部檔案替換：支援在 Prompt 中使用 `{[(變數名稱)]}` 替換純文字或讀取外部 `.txt` 檔案內容。
* 多模態視覺支援：支援傳入本地圖片路徑，自動處理 Ollama 路徑格式與 LM Studio 的 Base64 編碼。
* 完整紀錄與思考過程分離：
  * 自動分離推理模型的思考過程（`Think XX.md`）與最終回答（`Final XX.md`），相容原生 `thinking` / `reasoning_content` 欄位與 `<think>...</think>` 標籤。
  * 生成期間定時自動存檔，防止長文本生成中途意外中斷導致資料遺失。
  * 每次執行皆會輸出詳細的執行數據與參數紀錄（`Meta XX.json`）。
* 快取控制：支援在每輪執行前自動卸載模型（釋放 KV Cache）或加入隨機識別碼（Nonce）以繞過 Prefix Cache。

---

## 環境與安裝

### 1. 前置需求

* Python：建議 Python 3.9 或以上版本。
* 本地推論引擎（至少安裝其一）：
  * Ollama（預設服務位址：`http://localhost:11434`）
  * LM Studio（需開啟 Local Server，預設位址：`http://localhost:1234`；若需使用 `ClearCache: "unload"` 功能，需確保 `lms` CLI 已安裝並加入系統環境變數 `PATH` 中）

### 2. 安裝 Python 依賴套件

```bash
pip install ollama openai
```

---

## 目錄結構

首次執行程式時，會自動在當前工作目錄下建立以下資料夾結構：

```text
專案目錄/
├── your_script.py               # 主程式
└── Datas/
    └── RunAI/
        ├── Auto/                # 【輸入】放置待執行的 .json 任務檔與外部參考文字檔
        ├── Finish/              # 【歸檔】已執行完畢（或發生錯誤）的 .json 檔會自動移至此處
        └── Output/              # 【輸出】執行結果依日期分類儲存
            └── YYYY-MM-DD/      # 執行日期資料夾（若同日多次執行會自動加上 _1, _2...）
                └── 任務檔名/
                    ├── Think 01.md   # 第 1 次執行的模型思考過程（若有）
                    ├── Final 01.md   # 第 1 次執行的最終輸出結果
                    ├── Meta 01.json  # 第 1 次執行的參數、耗時與字數統計
                    └── Error.txt     # 若發生嚴重程式錯誤時的錯誤追蹤紀錄
```

---

## 使用方式

1. 啟動本地 AI 服務：確認 Ollama 正在背景運行，或已在 LM Studio 中啟動 Local Server 並載入對應模型。
2. 準備任務設定檔：在 `Datas/RunAI/Auto/` 資料夾中建立 `.json` 檔案（建議使用數字前綴命名以控制執行順序，例如 `01_translate.json`、`02_summarize.json`）。
3. 執行主程式：

```bash
python your_script.py
```

4. 查看結果：
   * 程式會即時在終端機印出思考過程與生成內容。
   * 執行完成後，原始 JSON 檔會被移動至 `Datas/RunAI/Finish/`。
   * 生成的 Markdown 報告與 Meta 資訊可至 `Datas/RunAI/Output/YYYY-MM-DD/` 中查看。
   * 當 `Auto/` 資料夾內所有檔案皆處理完畢後，程式會自動結束。

---

## JSON 任務檔參數詳細說明

每個 `.json` 任務檔的最外層必須包含一個 `Run` 陣列，陣列中的每一個物件代表一個獨立的執行步驟（Step）。

### 頂層結構

* `Run`（陣列，必填）：包含一個或多個任務步驟設定物件的陣列，程式將由上而下依序執行。

### `Run` 陣列內的步驟參數

* `App`（字串，必填）：指定推論後端，僅接受 `"Ollama"` 或 `"LMStudio"`（區分大小寫）。
* `Models`（陣列或字串，必填）：要使用的模型名稱，例如 `["gemma3:27b", "qwen3:32b"]`。若搭配 `Loop` 大於 1，會依序輪替使用陣列中的模型。
* `Host`（字串，選填，預設依 `App` 自動帶入）：API 伺服器位址。
  * `Ollama` 預設：`http://localhost:11434`
  * `LMStudio` 預設：`http://localhost:1234`（程式會自動補齊 `/v1`）
* `Loop`（整數，選填，預設 `1`）：此步驟重複執行的輪數，必須大於或等於 1。若 `Models` 有 2 個模型且 `Loop` 設為 `4`，則每個模型會各執行 2 次。
* `Role`（字串，選填，預設 `"user"`）：發送訊息的角色設定，通常維持預設 `"user"` 即可。
* `SystemPrompt`（字串，選填，預設 `""`）：系統提示詞（System Prompt），用於設定 AI 的角色、語氣或輸出規則。
* `BasePrompt`（字串，選填，預設 `""`）：主要提示詞模板。支援以下佔位符替換（注意括號格式 `{[(...)]}`）：
  * `{[(Key)]}`：替換為 `Values` 或 `ValueFiles` 中對應的內容。
  * `{[(LastResult)]}`：替換為上一個步驟（或上一輪）生成的最終內容（`FinalResult`）。
* `Values`（物件，選填，預設 `{}`）：鍵值對（Key-Value）字典，用於直接替換 `BasePrompt` 中的 `{[(Key)]}` 變數。
* `ValueFiles`（物件，選填，預設 `{}`）：鍵值對字典，Value 為相對於 `Datas/RunAI/Auto/` 的純文字檔路徑（例如 `"article.txt"`）。程式會讀取該檔案內容並替換 `BasePrompt` 中的 `{[(Key)]}`。
* `Images`（陣列或字串，選填，預設 `[]`）：要傳入的圖片路徑列表（支援 `.png`、`.jpg`、`.jpeg`、`.webp`、`.gif`）。可填寫相對路徑或絕對路徑，若找不到檔案會印出警告並自動略過。
* `Options`（物件，選填，預設 `{}`）：傳遞給模型的推論參數（例如 `temperature`、`top_p`、`num_ctx`、`max_tokens`、`seed` 等）。
  * `Ollama`：支援所有 Ollama 官方 `options` 參數。
  * `LMStudio`：支援 `temperature`（預設 `0.85`）、`top_p`（預設 `0.95`）、`max_tokens`、`frequency_penalty`、`presence_penalty`、`seed`、`stop`。
* `Think`（布林值，選填，預設 `true`）：是否啟用模型的思考模式（例如 Qwen3、DeepSeek-R1 等推理模型）。
* `Stream`（布林值，選填，預設 `true`）：是否使用串流模式接收回應。開啟時可在終端機即時看到生成過程並支援定時存檔。
* `SaveInterval`（數字，選填，預設 `30`）：生成過程中，每隔幾秒自動將目前的思考與輸出內容寫入硬碟一次。
* `Timeout`（數字，選填，預設 `600`）：單次網路請求的連線逾時秒數。
* `MaxRetries`（整數，選填，預設 `2`）：請求失敗時的自動重試次數（主要作用於 LM Studio 的 OpenAI Client）。
* `MaxRunTime`（數字，選填，預設 `7200`）：單輪生成的最長執行時間（秒），預設為 2 小時。若超過此時間會強制中斷生成並保留已產生的內容。設為 `0` 或 `null` 表示不限制。
* `ClearCache`（字串，選填，預設 `"none"`）：控制快取清理策略（不分大小寫）：
  * `"none"`：不清除快取。
  * `"unload"`：執行前強制卸載模型以釋放 KV Cache（Ollama 透過 `keep_alive=0`，LM Studio 透過 `lms unload`）。
  * `"nonce"`：在輸入最前方加入隨機 `[run-id: xxxxxxxx]` 標籤，使 Prefix Cache 無法命中。
  * `"both"`：同時執行 `unload` 與 `nonce`。

提示：若需調整檔案掃描頻率，可直接修改程式碼頂部的 `SettleSeconds = 2.0`（檔案最後修改後需等待幾秒才視為複製完成）與 `PollSeconds = 1.0`（等待中檔案的重新掃描間隔）。

---

## JSON 設定檔完整範例

以下範例展示了一個包含兩個步驟的工作流：

1. 步驟一：使用 Ollama 讀取 `Auto/source_article.txt` 的文章並搭配一張圖片進行分析，同時開啟多模型輪替比較。
2. 步驟二：將步驟一生成的結果透過 `{[(LastResult)]}` 交給 LM Studio 進行潤飾與翻譯。

請將此檔案儲存為 `Datas/RunAI/Auto/01_analyze_and_translate.json`：

```json
{
  "Run": [
    {
      "App": "Ollama",
      "Host": "http://localhost:11434",
      "Models": [
        "qwen3:32b",
        "gemma3:27b"
      ],
      "Loop": 2,
      "Role": "user",
      "SystemPrompt": "你是一位專業的資料分析師，請根據提供的文章與圖片進行客觀、條理分明的重點整理。",
      "BasePrompt": "請閱讀以下關於「{[(Topic)]}」的參考資料，並結合附圖分析其核心趨勢：\n\n【參考資料】\n{[(ArticleContent)]}",
      "Values": {
        "Topic": "2026 全球再生能源發展"
      },
      "ValueFiles": {
        "ArticleContent": "source_article.txt"
      },
      "Images": [
        "Datas/RunAI/Auto/chart_2026.png"
      ],
      "Options": {
        "temperature": 0.6,
        "top_p": 0.9,
        "num_ctx": 16384
      },
      "Think": true,
      "Stream": true,
      "SaveInterval": 15,
      "Timeout": 600,
      "MaxRetries": 2,
      "MaxRunTime": 3600,
      "ClearCache": "nonce"
    },
    {
      "App": "LMStudio",
      "Host": "http://localhost:1234",
      "Models": [
        "deepseek-r1-distill-qwen-32b"
      ],
      "Loop": 1,
      "SystemPrompt": "你是一位精通中英雙語的技術編輯，請將輸入的分析報告潤飾為流暢的商業簡報摘要。",
      "BasePrompt": "請將以下分析結果整理成 300 字以內的繁體中文執行摘要，並附上英文版本：\n\n{[(LastResult)]}",
      "Options": {
        "temperature": 0.4,
        "top_p": 0.95,
        "max_tokens": 2048
      },
      "Think": true,
      "Stream": true,
      "SaveInterval": 30,
      "Timeout": 600,
      "MaxRetries": 2,
      "MaxRunTime": 7200,
      "ClearCache": "none"
    }
  ]
}
```