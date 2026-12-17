# Podcast Subtitle Workflow Skill

An end-to-end **Agent Skill + Python Toolkit** for producing high-quality English, Traditional Chinese (`zh-TW`), and Simplified Chinese (`zh-CN`) subtitles for English tech podcasts (battle-tested on *The Augmented Mind Podcast*).

Designed to follow the open **Agent Skills** (`SKILL.md`) format so teammates using **Claude**, **ChatGPT**, **Codex**, **Gemini**, or **Antigravity** can run the exact same workflow.

---

## 🤖 Using This Skill Across AI Platforms

| Platform | How to Install / Use |
| :--- | :--- |
| **Claude.ai (Skills)** | Zip this repository folder and upload it in **Settings → Capabilities → Skills**. |
| **Claude Code** | Clone or copy into `.claude/skills/podcast-subtitle-workflow/` (project) or `~/.claude/skills/podcast-subtitle-workflow/` (global). |
| **OpenAI Codex / Antigravity** | Clone or copy into `.agents/skills/podcast-subtitle-workflow/` in your workspace (auto-discovered). |
| **ChatGPT (Projects / Custom GPT)** | Paste `SKILL.md` into **Instructions**, and upload `references/term_review_rules.md`, `references/translation_guide.md`, and `examples/glossary_example.json` to **Knowledge**. |
| **Gemini Gems** | Create a Gem, paste `SKILL.md` into instructions, and attach the files in `references/` and `examples/`. |

---

## ✨ Workflow Overview

```mermaid
flowchart TD
    A["Stage 1: Build EPxx_GLOSSARY.json<br/>YouTube auto-transcript + Show notes → Web-verified Glossary"] --> B["Stage 2: scripts/audio_transcribe_pipeline.py<br/>Deepgram Official Nova-3 (2GB single upload, diarize + keyterm)<br/>+ 40/60/80 & CPS <= 17.0 Post-Processing"]
    B --> C["*_processed.srt"]
    C --> D["Stage 3a: scripts/post_processing_srt.py Mode [3]<br/>RapidFuzz + google/gemini-3.8-flash → *_term_review.json"]
    D --> E["Stage 3b: Second AI Strict Audit<br/>Prevent false positives → updated JSON"]
    E --> F["Stage 3c: scripts/post_processing_srt.py Mode [4]<br/>One-click verified apply → *_reviewed.srt"]
    F --> G["Stage 4: AI Localization<br/>EN → zh-TW (Taiwan) → zh-CN (Mainland)"]
    G --> H["Stage 5: Human Final QA Gate<br/>End-to-end review of EN / zh-TW / zh-CN before publish"]
```

---

## 📁 Repository Structure

```text
podcast-subtitle-workflow/
├── SKILL.md                         # Core Agent Skill instructions (YAML frontmatter + 5-stage runbook)
├── README.md                        # Setup & cross-platform usage guide
├── .gitignore                       # Prevents committing .env, .venv, audio, and local working files
├── scripts/
│   ├── audio_transcribe_pipeline.py # Deepgram Official Nova-3 / OpenRouter STT + 40/60/80 formatter
│   ├── post_processing_srt.py       # Terminology review export (Mode 3), JSON apply (Mode 4), legacy merge
│   ├── requirements.txt             # Python dependencies (requests, rapidfuzz)
│   └── .env.example                 # API key template (copy to .env)
├── references/
│   ├── term_review_rules.md         # Strict Stage 3b secondary audit rules & calibration examples
│   └── translation_guide.md         # Stage 4 zh-TW & zh-CN localization standards + vocabulary table
└── examples/
    └── glossary_example.json        # Standard EPxx_GLOSSARY.json schema example
```

---

## 🛠️ Local Python Script Setup (Stage 2 & Stage 3)

### Prerequisites
- **`uv`** (handles Python 3.10+ and dependencies automatically via PEP 723 — **no manual `.venv` needed!**)
- **`ffmpeg`** (recommended: automatically compresses audio > 30 MB into a single 32k 16kHz mono MP3 for fast upload without splitting)

### 1. Configure API Keys Once (No Repo Clone Required)
Create **`~/.podcast-subtitle/.env`** on your computer (`C:\Users\<YourUsername>\.podcast-subtitle\.env` on Windows, works from any folder), or put `.env` in your episode folder **and run the script from that folder**:
```env
DEEPGRAM_API_KEY=your_deepgram_api_key_here
OPENROUTER_API_KEY=sk-or-v1-your_openrouter_api_key_here
```
*(Search order: shell env vars → `ENV_FILE` → `./.env` → `~/.podcast-subtitle/.env` → `scripts/.env`.)*

### 2. Run Directly via `uv run` (Zero `.venv` Setup)
Both scripts include PEP 723 inline metadata (`requests`, `rapidfuzz`), so `uv run` automatically creates and caches an isolated environment on the fly:
```powershell
uv run scripts/audio_transcribe_pipeline.py
uv run scripts/post_processing_srt.py
```
> Prefer a traditional `.venv`? You can still run `cd scripts && uv venv .venv && uv pip install -r requirements.txt`.

### 3. Run the Pipeline
1. **Stage 1 (AI)**：Provide YouTube auto-generated transcript + episode description/links to your AI with this Skill → save `EPxx_GLOSSARY.json`.
2. **Stage 2 (Local)**：
   ```powershell
   uv run scripts/audio_transcribe_pipeline.py
   ```
   Choose **`[1] Deepgram Nova-3 (Official API)`** → drag & drop audio and `EPxx_GLOSSARY.json` → outputs `*_processed.srt`.
3. **Stage 3a (Local)**：
   ```powershell
   uv run scripts/post_processing_srt.py
   ```
   Load `*_processed.srt` → Mode **`[3] Terminology Check`** → **`[1] Export review list`** → outputs `*_term_review.json` & `*_term_review.md`.
4. **Stage 3b (AI)**：Give `*_term_review.json` + `EPxx_GLOSSARY.json` (+ optional `*_processed.srt`) to your AI with this Skill → save the audited JSON back to `*_term_review.json`.
5. **Stage 3c (Local)**：Run `uv run scripts/post_processing_srt.py` → Mode **`[4] Apply Terminology Review JSON`** → outputs final English `*_reviewed.srt`.
6. **Stage 4 (AI — Gemini Recommended)**：Give `*_reviewed.srt` to Gemini (using the prompts in `references/translation_guide.md`) to produce `*_zh-TW.srt` and `*_zh-CN.srt`.
7. **Stage 5 (Human QA)**：Review English, `zh-TW`, and `zh-CN` subtitles end-to-end before publishing.
