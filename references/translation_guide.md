# Stage 4: Subtitle Translation & Localization Guide

> **Recommended Tool: Google Gemini**
> For full-length podcast `.srt` files (1,000+ subtitle blocks), **Google Gemini** is recommended for both `zh-TW` translation and `zh-CN` localization—it preserves SRT numbering/timestamps reliably and produces natural, idiomatic Taiwanese and Mainland phrasing.

## Ready-to-Use Prompts (for Gemini)

### Prompt 4a: English SRT → Traditional Chinese (`zh-TW`)
Attach the final English `.srt` file (e.g., `*_reviewed.srt` / `*_english.srt`) and send:

```text
請你幫我將此翻譯為繁體中文，符合台灣觀眾的用語習慣，並且字句間需要連貫，不要因為字幕將意思拆散，做到信、達、雅。
有些地方可以適度保留或加入一點幽默感與輕鬆有趣感，不要那麼嚴肅，但仍要保持字幕表達的信達雅與科技專業度。
請完整保留原始字幕編號與時間軸，並輸出完整的 .srt 檔案。
```

### Prompt 4b: Traditional Chinese (`zh-TW`) → Simplified Chinese (`zh-CN`)
Attach the completed `*_zh-TW.srt` file and send:

```text
請幫我將此轉為簡體中文，並符合中國大陸觀眾的科技與日常用語習慣（不只是字體轉換，也要做好在地化詞彙調整）。
專有名詞（人名、機構、工具）維持英文原文，引號統一改為「“”」，請完整保留原始編號與時間軸並輸出完整的 .srt 檔案。
```

---

## Stage 4a: English → Traditional Chinese (Taiwan, `*_zh-TW.srt`)

### Style & Quality Principles
- **Taiwanese Mandarin (台灣用語)**：使用台灣觀眾熟悉的科技與日常表達，避免生硬直譯或翻譯腔。
- **跨行語意連貫**：一句話跨越多個字幕區塊時，須順著整體語意銜接翻譯，不要因斷行而切碎意思。
- **信、達、雅兼顧語氣**：維持科技訪談的專業準確度，同時保留講者對談中的輕鬆感、吐槽與幽默語氣，不必過於嚴肅死板。
- **專有名詞處理**：
  - 人名、公司、機構、產品與模型名（如 `Jaime Teevan`、`Anthropic`、`Stanford HAI`、`HiringCafe`）保留英文原文。
  - 關鍵技術術語（如 `post-training`、`workslop`、`tool calling`）首次出現時可採「中文譯名（English）」或依台灣科技圈慣例保留英文。
- **標點規範**：字幕句尾省略多餘的句號與逗號（保留問號 `？`、驚嘆號 `！` 與必要分隔）。
- **殘留 ASR 微錯處理**：若英文原文偶有極明顯的同音誤聽（例如上下文顯然講 `1800s style` 卻寫成 `1,800 style`），翻譯時依正確語意翻出，並在交付摘要中主動告知使用者。

### Structural Integrity Checklist
- Block count matches source English SRT 100%.
- Every block index (`1..N`) and timestamp (`HH:MM:SS,mmm --> HH:MM:SS,mmm`) is **byte-for-byte identical** to the source.
- For long episodes (> 400 blocks), translate in chunks (e.g., 300 blocks/chunk), merge sequentially, and verify no blocks were skipped or shifted.

---

## Stage 4b: Traditional Chinese (`*_zh-TW.srt`) → Simplified Chinese (Mainland China, `*_zh-CN.srt`)

### Localization Principles
- **真實在地化，非單純繁轉簡**：須將台灣用語完整轉換為中國大陸科技與日常慣用語。
- **英文專有名詞**：人名、機構、工具、模型名一律維持英文原文不動。
- **標點與引號**：引號統一改為中文彎引號 `“”`（取代 `「」`），其餘字幕句尾慣例維持一致。
- **結構與編碼檢查**：
  - 檢查無任何殘留繁體字。
  - 確認區塊總數、編號與時間軸與 `*_zh-TW.srt` 100% 一致。

### Common Terminology Mapping Reference (`zh-TW` → `zh-CN`)

| 台灣用語 (`zh-TW`) | 大陸用語 (`zh-CN`) |
| :--- | :--- |
| 程式碼 / 寫程式 | 代码 / 写代码 |
| 軟體 / 硬體 | 软件 / 硬件 |
| 資料 / 資料庫 | 数据 / 数据库 |
| 網路 / 線上 | 网络 / 线上 |
| 智慧體 / 代理 (AI Agent) | 智能体 |
| 提示詞 / 指令 | 提示词 |
| 創投 / 風投 | 风投 |
| 來賓 | 嘉宾 |
| 影片 / 音訊 | 视频 / 音频 |
| 品質 | 质量 |
| 資訊 | 信息 |
| 伺服器 | 服务器 |
| 專案 | 项目 |
| 演算法 | 算法 |
| 數位 | 数字 |
| 預設 | 默认 |
| 使用者 | 用户 |
| 互動 | 交互 / 互动 |
