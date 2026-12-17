# Stage 3b: Strict Terminology Review Rules (`*_term_review.json`)

Use these rules whenever auditing a `*_term_review.json` file produced by `post_processing_srt.py` Mode `[3]`.

## Core Principles

1. **Fix Only Clear ASR Errors**
   - Set `"apply": true` **only** when the word/phrase in `original` is semantically broken in context (`context_prev` + `original` + `context_next`) AND phonetically close to a glossary term (proper noun, person, organization, paper, product, or technical concept).

2. **Prevent Over-Correction (False Positives)**
   - If `original` is a normal English word that makes complete sense in context (merely fuzzy-matched by RapidFuzz), you **must** set `"apply": false`.
   - If the speaker only said a first name (e.g., `Chris`, `Jaime`), **never** expand it to a full name (`Chris Manning`, `Jaime Teevan`).
   - **Never** add unrelated words, delete words, polish spoken filler (`like`, `you know`), or rewrite grammar.
   - If uncertain whether an ASR error actually occurred, default to `"apply": false` and explain in `note`.

3. **Preserve Formatting & Integrity**
   - Keep `block` and `original` **100% identical** to the input JSON (the apply script checks `original` verbatim to prevent misaligned edits).
   - In `final_text`, preserve the original `\n` line breaks and punctuation style—change only the misheard term itself.

## Calibration Examples (From Real Production)

| Original | First-Pass Suggestion | Audited `final_text` | Decision & Reason |
| :--- | :--- | :--- | :--- |
| `AI for mass topic` | `AI for math topic` | `AI for math topic` | `apply: true` — Clear phonetic ASR error referring to the "AI for math" episode. |
| `collaborative behaviors\nadd a distribution` | `collaborative behaviors\nout of distribution` | `collaborative behaviors\nare out of distribution` | `apply: true` — `add a distribution` is a slurred ASR error for `are out of distribution`; restore missing verb `are` while keeping `\n`. |
| `about harness and\nthe tool column` | `agent harness and\nthe tool calling` | `of the harness and\nthe tool calling` | `apply: true` (refined) — `tool column` → `tool calling` is correct, but inserting `agent` was over-correction; speaker self-corrected `of the model` → `of the harness`. |
| `Jamie is silly` | `Jaime is silly` | `Jaime is silly` | `apply: true` — Guest's name is spelled `Jaime Teevan`. |
| `an epic journey` | `an Epic journey` | *(unchanged)* | `apply: false` — Common English adjective, not the company/product `Epic`. |

## Required Output Format

Return **two sections**:

### 1. Review Summary Table
A compact Markdown table in Traditional Chinese with columns:
`| Block | 決議 | 修改前 (original) | 修改後 (final_text) | 審核理由 |`
Use `✅ 套用`, `✅ 套用（微調）`, or `❌ 略過`.

### 2. Complete Valid JSON
Output the **entire** JSON object with the exact same top-level structure (`_instructions`, `source_srt`, `model`, `total_suggestions`, `items`), updating only `apply`, `final_text`, and `note` for each item so the user can save it directly over `*_term_review.json` and run Mode `[4]`.
