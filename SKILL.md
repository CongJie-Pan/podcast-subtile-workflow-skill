---
name: podcast-subtitle-workflow
description: >-
  End-to-end English tech podcast subtitle production workflow: generate
  web-verified episode glossaries (EPxx_GLOSSARY.json), transcribe and format
  SRT subtitles via Deepgram Nova-3 (40/60/80 rules, speaker diarization,
  CPS at most 17.0), perform strict two-stage AI terminology review on
  *_term_review.json, and localize final subtitles into Taiwan Traditional
  Chinese (zh-TW) and Mainland Simplified Chinese (zh-CN). Use when the user
  asks to build a podcast glossary, transcribe/post-process podcast audio,
  audit a *_term_review.json file, or translate/localize podcast SRT files.
---

# Podcast Subtitle Production Workflow

A standardized 5-stage workflow for producing high-quality English, Traditional Chinese (`zh-TW`), and Simplified Chinese (`zh-CN`) subtitles for English tech podcasts (e.g., *The Augmented Mind Podcast*).

## Quick Stage Routing

Identify which stage the user is requesting and jump directly to it:

| User Input / Goal | Jump To |
| :--- | :--- |
| YouTube auto-generated transcript + episode description/links → build glossary | [Stage 1: Build Episode Glossary](#stage-1-build-episode-glossary) |
| Audio file (MP3/WAV/M4A) → generate formatted English SRT | [Stage 2: Transcribe & Post-Process](#stage-2-transcribe--post-process) |
| `*_term_review.json` + `GLOSSARY.json` (+ optional `*_processed.srt`) → audit edits | [Stage 3: Two-Stage Terminology Review](#stage-3-two-stage-terminology-review) |
| Final English `*.srt` → Taiwan Traditional Chinese `*_zh-TW.srt` | [Stage 4a: Translate to Traditional Chinese (zh-TW)](#stage-4a-translate-to-traditional-chinese-zh-tw) |
| `*_zh-TW.srt` → Mainland Simplified Chinese `*_zh-CN.srt` | [Stage 4b: Localize to Simplified Chinese (zh-CN)](#stage-4b-localize-to-simplified-chinese-zh-cn) |

---

## Stage 1: Build Episode Glossary

**Goal:** Produce `EPxx_GLOSSARY.json` before transcription so Deepgram `keyterm` prompting and downstream terminology checks have ground-truth spelling.

1. Read the user's episode metadata (title, description, outline, guest bios, reference URLs) and the YouTube auto-generated transcript.
2. Search/verify official spellings of all hosts, guests, organizations, papers, tools, and domain concepts (pay special attention to ASR mishearings in the auto-generated transcript).
3. Output a valid JSON file matching [examples/glossary_example.json](./examples/glossary_example.json) with four top-level keys: `persons`, `projects`, `concepts`, `orgs`.
4. Briefly list the key ASR mishearings you identified and verified (e.g., `"work slot"` → `"workslop"`, `"AI for mass"` → `"AI for math"`).

---

## Stage 2: Transcribe & Post-Process

**Goal:** Convert podcast audio into a clean, speaker-pure, readable English SRT (`*_processed.srt`).

### Agent Execution Guidance (Important)
- **If you have local shell access (Claude Code, Codex, Antigravity, etc.):**
  The scripts are **already installed** in `./scripts/` next to this `SKILL.md`. **Do NOT tell the user to `git clone` the repo again.** Run them directly from this skill's `scripts/` folder using `uv run <skill_dir>/scripts/audio_transcribe_pipeline.py`.
- **If you are in a web-only chat (Claude.ai web, ChatGPT web, Gemini web):**
  You cannot access the user's local audio file or call Deepgram directly. Guide the user to run Stage 2/3a/3c locally on their computer (cloning the repo once if they don't have the scripts yet), while you handle Stage 1 (Glossary), Stage 3b (Review Audit), and Stage 4 (Translation) right in chat.

### Zero-Venv Setup & API Keys (User-Friendly)
1. **API Keys (`.env` file):**
   Do **not** just tell non-technical users `~/.podcast-subtitle/.env` without explaining the real path. Offer the simplest option first:
   - **Option A (Simplest):** Put a `.env` file directly in the same folder as your podcast audio files (or run the script from that folder).
   - **Option B (Global, set once):** Create `.env` at:
     - **Windows:** `C:\Users\<YourUsername>\.podcast-subtitle\.env`
     - **macOS / Linux:** `/Users/<YourUsername>/.podcast-subtitle/.env`
   - Contents of `.env`:
     ```env
     DEEPGRAM_API_KEY=your_deepgram_api_key_here
     OPENROUTER_API_KEY=sk-or-v1-your_openrouter_api_key_here
     ```
   - *(Scripts check in order: shell env vars → `ENV_FILE` → `./.env` → `~/.podcast-subtitle/.env` → `scripts/.env`.)*
2. **Run directly with `uv run` (auto-managed environment via PEP 723):**
   Both scripts embed PEP 723 inline dependencies (`requests`, `rapidfuzz`, Python >= 3.10), so `uv run` automatically provisions and caches an isolated environment—no `uv venv` or `pip install` needed:
   ```powershell
   uv run <skill_dir>/scripts/audio_transcribe_pipeline.py
   ```
   *(If `uv` or `ffmpeg` is missing: Windows `winget install astral-sh.uv Gyan.FFmpeg`, macOS `brew install uv ffmpeg`.)*
3. Choose `[1] Deepgram Nova-3 (Official API)` (pre-recorded `/v1/listen`, up to 2 GB single-file upload without chunking, `diarize=true`, `smart_format=true`, `punctuate=true`, and automatic `keyterm` boosting from `EPxx_GLOSSARY.json`).
   - Files > 30 MB are automatically compressed via `ffmpeg` to a single 32k / 16kHz mono MP3 for faster upload.
4. The pipeline automatically enforces the **40/60/80 & Readability Spec**:
   - No `[Speaker]` prefix tags; force block split on speaker switch.
   - Compound phrases/proper nouns never split across lines or blocks.
   - Max 40 chars/line, max 80 chars/block, CPS ≤ 17.0, min duration 1.8s, 500ms end padding.
5. Output: `*_processed.srt`.

---

## Stage 3: Two-Stage Terminology Review

**Goal:** Catch genuine ASR proper-noun errors without introducing false-positive edits.

### 3a. Export Review List (Local Script)
1. Run `uv run ./scripts/post_processing_srt.py` (or `python ./scripts/post_processing_srt.py`) on `*_processed.srt`.
2. Select Mode `[3] Terminology Check` → load `EPxx_GLOSSARY.json` → choose `[1] Export review list`.
3. RapidFuzz (70%–97% similarity) + OpenRouter (`google/gemini-3.8-flash`) generates:
   - `*_term_review.json` (includes `context_prev`, `original`, `context_next`, `suggested`, `apply`, `final_text`, `note`)
   - `*_term_review.md` (human-readable preview)
   - Original SRT is untouched.

### 3b. Strict Secondary AI Audit
When given `*_term_review.json` and `EPxx_GLOSSARY.json` (plus optional full `*_processed.srt`), **read [references/term_review_rules.md](./references/term_review_rules.md)** and follow every rule strictly:
- Set `"apply": true` **only** for unambiguous ASR mishearings/misspellings.
- Reject false positives (`"apply": false`), never expand first names into full names, never rewrite grammar or add/delete unrelated words.
- Preserve original `\n` line breaks and punctuation in `final_text`.
- Never alter `block` or `original`.
- Return both:
  1. A concise review summary table (Traditional Chinese reasons).
  2. The complete, valid JSON ready to overwrite `*_term_review.json`.

### 3c. Apply Approved Edits (Local Script)
1. Save the audited JSON over `*_term_review.json`.
2. Run `uv run ./scripts/post_processing_srt.py` on the same `*_processed.srt` → select Mode `[4] Apply Terminology Review JSON`.
3. Verify the preview and confirm `Y` to write `*_reviewed.srt` (final English subtitle, e.g., `*_english.srt`).

---

## Stage 4: Multilingual Localization

> **Recommended Tool:** **Google Gemini** is recommended for Stage 4 subtitle translation & localization (handles 1,200+ block `.srt` files cleanly with strong `zh-TW` / `zh-CN` naturalness and strict timestamp preservation).

**Read [references/translation_guide.md](./references/translation_guide.md)** for the full style rules, vocabulary mapping, and ready-to-use Gemini prompts.

### Stage 4a: Translate to Traditional Chinese (`zh-TW`)
- Input: Final English SRT (`*_reviewed.srt` / `*_english.srt`).
- Output: `*_zh-TW.srt` (Taiwanese Mandarin).
- For long episodes (> 400 blocks), split into sequential chunks (e.g., ~300 blocks per chunk) so every block is translated without truncation, then merge and verify block count & timestamps.
- Requirements: natural Taiwanese phrasing, cross-line semantic continuity (never break meaning across subtitle cuts), faithful yet engaging/witty conversational tone without losing technical accuracy, proper nouns/names kept in English, and 100% preserved block indices and timestamps.

### Stage 4b: Localize to Simplified Chinese (`zh-CN`)
- Input: `*_zh-TW.srt`.
- Output: `*_zh-CN.srt` (Mainland China Mandarin).
- Perform true localization—not just character conversion—adapting tech and everyday terms to Mainland conventions (see vocabulary table in [references/translation_guide.md](./references/translation_guide.md)), converting quotation marks to `“”`, keeping English proper nouns unchanged, and verifying zero leftover Traditional characters and 100% identical timestamps.

---

## Stage 5: Final Human QA Gate

Remind the user before publishing:
- Spot-checking or teammate review helps catch obvious issues quickly, **but for strict release quality, English, `zh-TW`, and `zh-CN` subtitles should all be reviewed end-to-end by a human** to confirm terminology, tone, line breaks, and audio sync before final publication.
