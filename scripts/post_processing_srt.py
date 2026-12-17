import re
import os
import sys
import json
import requests

# ──────────────────────────────────────────────
#  Glossary Loader
# ──────────────────────────────────────────────

def load_glossary(json_path: str) -> tuple[dict, list]:
    """
    讀取 JSON 格式的術語表，回傳 (glossary_dict, flat_term_list)。
    JSON 結構範例：
    {
      "persons":  ["Ken Liu", ...],
      "projects": ["The Open Anonymity Project", ...],
      "concepts": ["unlinkable inference", ...],
      "orgs":     ["Stanford University", ...]
    }
    """
    with open(json_path, 'r', encoding='utf-8') as f:
        glossary = json.load(f)
    flat = [term for terms in glossary.values() for term in terms]
    return glossary, flat


def clean_input_path(raw: str) -> str:
    """清理拖曳至 PowerShell / 終端機時自動帶入的 `& ` 與前後引號。"""
    path = raw.strip()
    if path.startswith("& "):
        path = path[2:].strip()
    return path.strip('"').strip("'")


def prompt_glossary_file() -> str:
    """提示使用者輸入 Glossary JSON 路徑，並驗證格式。"""
    while True:
        path = clean_input_path(input("  Glossary JSON 路徑："))
        if not path:
            print("  ⚠  路徑不可為空，請重新輸入。")
            continue
        if not os.path.isfile(path):
            print(f"  ⚠  找不到檔案：{path}")
            continue
        if not path.lower().endswith('.json'):
            print("  ⚠  請選擇 .json 格式的術語表檔案。")
            continue
        try:
            with open(path, 'r', encoding='utf-8') as f:
                data = json.load(f)
            if not isinstance(data, dict):
                print("  ⚠  JSON 格式錯誤：根層必須是物件 {}。")
                continue
            term_count = sum(len(v) for v in data.values() if isinstance(v, list))
            print(f"  ✔  已載入術語表，共 {term_count} 個術語。")
            return path
        except json.JSONDecodeError as e:
            print(f"  ⚠  JSON 解析失敗：{e}")
            continue

# LLM 設定
OPENROUTER_MODEL = "google/gemini-3.8-flash"
FUZZY_LOW  = 70   # 低於此不標記
FUZZY_HIGH = 97   # 高於此視為正確，不需 LLM


# ──────────────────────────────────────────────
#  Helpers
# ──────────────────────────────────────────────

def load_env(env_path: str) -> dict:
    """讀取 .env 檔案，回傳 key-value dict。"""
    env = {}
    if not os.path.isfile(env_path):
        return env
    with open(env_path, 'r', encoding='utf-8') as f:
        for line in f:
            line = line.strip()
            if line and not line.startswith('#') and '=' in line:
                k, v = line.split('=', 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    return env


def print_banner():
    print("=" * 60)
    print("  SRT 字幕後製處理工具  (SRT Post-Processing Tool)")
    print("=" * 60)
    print()
    print("【標準處理流程 (Tier 01 ~ Tier 03 科學比例三分法規章 (40/60/80))】")
    print("  1. 從 GoodTape / Whisper 導出 Tier 01~03 字幕檔（由短至長）：")
    print("     - Tier 01 (最大 40字) : 毫秒時間戳基準  (例如 EP06_tier01.srt)")
    print("     - Tier 02 (最大 60字) : 單行子句錨點    (例如 EP06_tier02.srt)")
    print("     - Tier 03 (最大 80字) : 完整主字幕總塔  (例如 EP06_tier03.srt)")
    print("  2. 選擇「模式 1 (Smart Merge)」極速 O(N) 對齊融合。")
    print("  3. 選擇「模式 3 (術語驗證)」配合 Glossary JSON 進行 LLM 校正。")
    print()
    print("  處理完成後，檔案將自動另存為去除 Tier 標籤的 '_processed.srt'。")
    print("=" * 60)
    print()


def parse_srt(filepath):
    """讀取並解析 SRT 檔案，回傳字幕區塊 list。"""
    try:
        with open(filepath, 'r', encoding='utf-8-sig') as f:
            content = f.read()
    except UnicodeDecodeError:
        try:
            with open(filepath, 'r', encoding='utf-16') as f:
                content = f.read()
        except UnicodeDecodeError:
            with open(filepath, 'r', encoding='latin-1') as f:
                content = f.read()

    blocks = re.split(r'\n\s*\n', content.strip())
    parsed = []
    for block in blocks:
        lines = block.strip().splitlines()
        if len(lines) >= 3:
            time_match = re.match(
                r'(\d{2}:\d{2}:\d{2},\d{3})\s*-->\s*(\d{2}:\d{2}:\d{2},\d{3})',
                lines[1]
            )
            if time_match:
                start_str = time_match.group(1)
                end_str   = time_match.group(2)
                text      = '\n'.join(lines[2:])
                start_ms  = time_to_ms(start_str)
                end_ms    = time_to_ms(end_str)
                parsed.append({
                    'start_ms':  start_ms,
                    'end_ms':    end_ms,
                    'start_str': start_str,
                    'end_str':   end_str,
                    'text':      text,
                })
    return parsed


def time_to_ms(t_str):
    h, m, s, ms = map(int, re.split(r'[:,]', t_str))
    return (h * 3600 + m * 60 + s) * 1000 + ms


def format_ms(ms: int) -> str:
    """將毫秒轉回 SRT 時間格式 HH:MM:SS,mmm。"""
    ms = max(0, int(ms))
    s, ms_rem = divmod(ms, 1000)
    m, s_rem = divmod(s, 60)
    h, m_rem = divmod(m, 60)
    return f"{h:02d}:{m_rem:02d}:{s_rem:02d},{ms_rem:03d}"


# ──────────────────────────────────────────────
#  Readability Timing Config
# ──────────────────────────────────────────────
# 這組參數針對英文 Podcast / YouTube / 教學影片。
# 若觀眾多為非英語母語者，可把 MAX_CPS 調低到 17.0 或 18.0。
READABILITY_CONFIG = {
    # Podcast / 教學影片建議用比平台硬規範更保守的設定。
    # 這版改為「強修復」：不只延長尾端，也會把 CPS 過高的短切塊合併，並重構相鄰邊界。
    "min_duration_ms": 1800,       # 單一字幕最短停留時間：1.8 秒
    "max_duration_ms": 7000,       # 避免字幕掛太久
    "max_cps": 17.0,               # 非母語 / 教學內容建議 16~18 CPS；原本 18 對快講 podcast 仍偏緊
    "end_padding_ms": 500,         # 講者停頓時，字幕尾端多留 0.5 秒
    "min_gap_ms": 80,              # 與下一字幕至少保留 80ms，避免播放器疊字
    "fill_gap_threshold_ms": 900,  # 小於 900ms 的短空隙盡量吃掉，減少字幕閃爍
    "merge_min_duration_ms": 1800, # 低於 1.8 秒者嘗試合併
    "merge_max_chars": 80,         # 配合 tier03 80 字元上限，將合併門檻下修至 84
    "merge_max_gap_ms": 600,       # 快速口語常有 0~600ms gap，合併可降低閃爍
    "merge_max_cps": 17.0,         # 即使 duration 不短，只要 CPS 過高也嘗試合併
}


def visible_char_count(text: str) -> int:
    """
    粗略計算字幕可見字元數。
    英文 CPS 通常包含空格與標點，因此這裡保留空格與標點，只排除簡單 HTML tag。
    """
    text = text.replace("\n", " ")
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return len(text)


def refresh_time_strings(subs: list) -> list:
    """依據 start_ms / end_ms 重新生成 start_str / end_str。"""
    for sub in subs:
        sub['start_str'] = format_ms(sub['start_ms'])
        sub['end_str'] = format_ms(sub['end_ms'])
    return subs


def report_readability_stats(subs: list, label: str = "字幕可讀性報告", max_cps: float = 18.0, min_duration_ms: int = 1600) -> dict:
    """列印 CPS / duration 摘要，協助比較修復前後差異。"""
    if not subs:
        print(f"  ⚠  {label}：沒有字幕可分析。")
        return {"count": 0, "avg_cps": 0, "max_cps": 0, "too_fast": 0, "too_short": 0}

    cps_values = []
    too_fast = 0
    too_short = 0
    shortest_ms = None

    for sub in subs:
        dur_ms = max(1, sub['end_ms'] - sub['start_ms'])
        chars = visible_char_count(sub.get('text', ''))
        cps = chars / (dur_ms / 1000)
        cps_values.append(cps)
        if cps > max_cps:
            too_fast += 1
        if dur_ms < min_duration_ms:
            too_short += 1
        shortest_ms = dur_ms if shortest_ms is None else min(shortest_ms, dur_ms)

    avg_cps = sum(cps_values) / len(cps_values) if cps_values else 0
    peak_cps = max(cps_values) if cps_values else 0

    print("=" * 60)
    print(f"  {label}")
    print(f"  字幕區塊數：{len(subs)}")
    print(f"  平均 CPS：{avg_cps:.1f}")
    print(f"  最高 CPS：{peak_cps:.1f}")
    print(f"  最短停留：{shortest_ms}ms")
    print(f"  超過 {max_cps:.1f} CPS：{too_fast} 個")
    print(f"  低於 {min_duration_ms}ms：{too_short} 個")
    print("=" * 60)

    return {
        "count": len(subs),
        "avg_cps": avg_cps,
        "max_cps": peak_cps,
        "too_fast": too_fast,
        "too_short": too_short,
    }


def rebalance_boundaries(subs: list, max_cps: float = 17.0, min_gap_ms: int = 80) -> list:
    """
    對相鄰且連續（間隔 < 800ms）的字幕區塊進行時間邊界微調 (Boundary Rebalancing)：
    若前一區塊或後一區塊 CPS > max_cps，
    則依據兩區塊字數比例 C1:C2 重分區間總長 [start_1, end_2]，
    使兩區塊 CPS 均勻化，消除人工 / Whisper 切分造成的超高 CPS 閃爍。
    """
    if not subs or len(subs) < 2:
        return subs

    import copy
    items = sorted(copy.deepcopy(subs), key=lambda x: x['start_ms'])
    rebalanced_count = 0

    for i in range(len(items) - 1):
        cur = items[i]
        nxt = items[i + 1]

        cur_dur = max(1, cur['end_ms'] - cur['start_ms'])
        cur_chars = visible_char_count(cur.get('text', ''))
        cur_cps = cur_chars / (cur_dur / 1000)

        nxt_dur = max(1, nxt['end_ms'] - nxt['start_ms'])
        nxt_chars = visible_char_count(nxt.get('text', ''))
        nxt_cps = nxt_chars / (nxt_dur / 1000)

        gap = nxt['start_ms'] - cur['end_ms']

        # 當有一方 CPS > max_cps，且相鄰空隙 < 800ms，進行邊界微調
        if (cur_cps > max_cps or nxt_cps > max_cps) and gap < 800 and (cur_chars + nxt_chars > 0):
            total_start = cur['start_ms']
            total_end = nxt['end_ms']
            available_dur = total_end - total_start - min_gap_ms

            if available_dur > 1200:
                ratio = cur_chars / (cur_chars + nxt_chars)
                new_cur_dur = int(available_dur * ratio)

                # 確保任一區塊不會低於 600ms
                new_cur_dur = max(600, min(new_cur_dur, available_dur - 600))

                new_cur_end = total_start + new_cur_dur
                new_nxt_start = new_cur_end + min_gap_ms

                if abs(new_cur_end - cur['end_ms']) > 50:
                    cur['end_ms'] = new_cur_end
                    nxt['start_ms'] = new_nxt_start
                    rebalanced_count += 1

    refresh_time_strings(items)
    if rebalanced_count:
        print(f"  ✔  已對 {rebalanced_count} 對相鄰字幕微調邊界 (Boundary Rebalancing)，平均化 CPS 閱讀速度。")
    return items


def merge_too_short_blocks(
    subs: list,
    min_duration_ms: int = 1800,
    max_merged_chars: int = 130,
    max_gap_ms: int = 600,
    max_cps: float = 17.0,
    max_duration_ms: int = 7000,
) -> list:
    """
    強化版短字幕合併：
    - 原版只看「duration 是否 < 1.2 秒」，所以 1.4 秒 / 40 字元這種高 CPS 區塊不會被救。
    - 新版同時看 duration 與 CPS，只要太短或太快，就嘗試吃進下一塊。
    - 適合 podcast / 訪談 / 教學影片，優先避免字幕快速閃爍。
    """
    if not subs:
        return []

    import copy
    items = sorted(copy.deepcopy(subs), key=lambda x: x['start_ms'])
    merged = []
    i = 0
    merge_count = 0

    while i < len(items):
        cur = items[i]

        while i + 1 < len(items):
            nxt = items[i + 1]
            cur_dur = max(1, cur['end_ms'] - cur['start_ms'])
            cur_chars = visible_char_count(cur.get('text', ''))
            cur_cps = cur_chars / (cur_dur / 1000)
            gap = nxt['start_ms'] - cur['end_ms']

            cur_text = cur.get('text', '').replace('\n', ' ').strip()
            nxt_text = nxt.get('text', '').replace('\n', ' ').strip()
            combined_text = f"{cur_text} {nxt_text}".strip()
            combined_chars = visible_char_count(combined_text)
            combined_dur = max(1, max(cur['end_ms'], nxt['end_ms']) - cur['start_ms'])
            combined_cps = combined_chars / (combined_dur / 1000)

            cur_is_bad = (cur_dur < min_duration_ms) or (cur_cps > max_cps)
            next_is_close = gap <= max_gap_ms
            combined_is_reasonable = (
                combined_chars <= max_merged_chars
                and combined_dur <= max_duration_ms
                # 若合併後仍略高於 max_cps，但比原來好很多，也允許合併。
                and (combined_cps <= max_cps * 1.25 or combined_cps < cur_cps)
            )

            if not (cur_is_bad and next_is_close and combined_is_reasonable):
                break

            cur['end_ms'] = max(cur['end_ms'], nxt['end_ms'])
            cur['text'] = combined_text
            merge_count += 1
            i += 1

        merged.append(cur)
        i += 1

    refresh_time_strings(merged)
    if merge_count:
        print(f"  ✔  已合併 {merge_count} 個過短或 CPS 過高的字幕區塊，降低快速閃爍。")
    return merged

def improve_readability_timing(
    subs: list,
    min_duration_ms: int = 1600,
    max_duration_ms: int = 7000,
    max_cps: float = 18.0,
    end_padding_ms: int = 400,
    min_gap_ms: int = 80,
    fill_gap_threshold_ms: int = 700,
) -> list:
    """
    修復字幕閱讀速度：
    1. 每個字幕至少停留 min_duration_ms。
    2. 若 CPS 過高，嘗試延長到 chars / max_cps 所需時間。
    3. 若與下一句之間有空隙，自動做 300~500ms end-padding。
    4. 小 gap 盡量填滿，降低字幕閃爍感。
    5. 不讓字幕與下一句重疊。
    """
    if not subs:
        return []

    import copy
    fixed = sorted(copy.deepcopy(subs), key=lambda x: x['start_ms'])
    extended_count = 0
    still_too_fast = 0
    still_too_short = 0

    for i, sub in enumerate(fixed):
        start = sub['start_ms']
        original_end = sub['end_ms']
        chars = visible_char_count(sub.get('text', ''))

        cps_required_ms = int((chars / max_cps) * 1000) if chars > 0 and max_cps > 0 else min_duration_ms
        target_dur = max(min_duration_ms, cps_required_ms)
        target_dur = min(target_dur, max_duration_ms)

        desired_end = max(original_end + end_padding_ms, start + target_dur)

        if i < len(fixed) - 1:
            next_start = fixed[i + 1]['start_ms']
            latest_end = next_start - min_gap_ms
            original_gap = next_start - original_end

            if original_gap > 0 and original_gap <= fill_gap_threshold_ms:
                desired_end = max(desired_end, latest_end)

            desired_end = min(desired_end, latest_end)

        if desired_end > original_end:
            extended_count += 1

        # 若下一句太近導致完全沒有延展空間，至少避免負長度或 0 長度。
        if desired_end <= start:
            desired_end = max(original_end, start + 500)

        sub['end_ms'] = int(desired_end)

        final_dur = max(1, sub['end_ms'] - sub['start_ms'])
        final_cps = chars / (final_dur / 1000) if chars else 0
        if final_dur < min_duration_ms:
            still_too_short += 1
        if final_cps > max_cps:
            still_too_fast += 1

    refresh_time_strings(fixed)
    print(f"  ✔  已延展 {extended_count} 個字幕區塊的尾端時間。")
    if still_too_short or still_too_fast:
        print(f"  ⚠  仍有 {still_too_short} 個字幕低於最短停留、{still_too_fast} 個字幕超過 CPS 上限；通常是因為下一句太近，無法再延長。")
    return fixed


def apply_readability_pass(subs: list, config=None) -> list:
    """統一套用字幕可讀性後處理：報告 → 邊界微調 → 短字幕合併 → 時間延展 → 報告。"""
    cfg = dict(READABILITY_CONFIG)
    if config:
        cfg.update(config)

    if not subs:
        return []

    report_readability_stats(
        subs,
        label="修復前字幕可讀性報告",
        max_cps=cfg['max_cps'],
        min_duration_ms=cfg['min_duration_ms'],
    )

    # 第一輪：對連續語流進行邊界微調 (Boundary Rebalancing)
    result = rebalance_boundaries(subs, max_cps=cfg['max_cps'], min_gap_ms=cfg['min_gap_ms'])

    # 第二輪：合併過短或過快區塊
    result = merge_too_short_blocks(
        result,
        min_duration_ms=cfg['merge_min_duration_ms'],
        max_merged_chars=cfg['merge_max_chars'],
        max_gap_ms=cfg['merge_max_gap_ms'],
        max_cps=cfg['merge_max_cps'],
        max_duration_ms=cfg['max_duration_ms'],
    )

    # 第三輪：時間延展
    result = improve_readability_timing(
        result,
        min_duration_ms=cfg['min_duration_ms'],
        max_duration_ms=cfg['max_duration_ms'],
        max_cps=cfg['max_cps'],
        end_padding_ms=cfg['end_padding_ms'],
        min_gap_ms=cfg['min_gap_ms'],
        fill_gap_threshold_ms=cfg['fill_gap_threshold_ms'],
    )

    # 第四輪：延展後再次微調與合併
    result = rebalance_boundaries(result, max_cps=cfg['max_cps'], min_gap_ms=cfg['min_gap_ms'])

    result = merge_too_short_blocks(
        result,
        min_duration_ms=cfg['merge_min_duration_ms'],
        max_merged_chars=cfg['merge_max_chars'],
        max_gap_ms=cfg['merge_max_gap_ms'],
        max_cps=cfg['merge_max_cps'],
        max_duration_ms=cfg['max_duration_ms'],
    )

    result = improve_readability_timing(
        result,
        min_duration_ms=cfg['min_duration_ms'],
        max_duration_ms=cfg['max_duration_ms'],
        max_cps=cfg['max_cps'],
        end_padding_ms=cfg['end_padding_ms'],
        min_gap_ms=cfg['min_gap_ms'],
        fill_gap_threshold_ms=cfg['fill_gap_threshold_ms'],
    )

    result = sorted(result, key=lambda x: x['start_ms'])
    refresh_time_strings(result)

    report_readability_stats(
        result,
        label="修復後字幕可讀性報告",
        max_cps=cfg['max_cps'],
        min_duration_ms=cfg['min_duration_ms'],
    )

    return result


def write_srt(subs, output_path):
    """將字幕 list 寫成 SRT 格式。"""
    with open(output_path, 'w', encoding='utf-8') as f:
        for idx, sub in enumerate(subs, start=1):
            f.write(f"{idx}\n")
            f.write(f"{sub['start_str']} --> {sub['end_str']}\n")
            f.write(f"{sub['text']}\n\n")


def make_output_path(input_path):
    """將原始路徑轉換為輸出檔名，自動去除 _tier01 ~ _tier04 等標籤，統一輸出為 'EPxx_processed.srt'。"""
    dirname, filename = os.path.split(input_path)
    base, ext = os.path.splitext(filename)
    # 清理 tier01~tier04、tier1~tier4 及舊標籤
    base_clean = re.sub(r'_(?:tier0*\d+|long|short|medium|medium1|medium2|raw|yt|youtube)$', '', base, flags=re.IGNORECASE)
    base_clean = re.sub(r'_processed$', '', base_clean, flags=re.IGNORECASE)
    return os.path.join(dirname, base_clean + "_processed" + ext)


# ──────────────────────────────────────────────
#  Processing Functions  (模式 1–4)
# ──────────────────────────────────────────────

def renumber(subs):
    """重新編號（序號從 1 開始），回傳新 list（不改變時間順序）。"""
    return sorted(subs, key=lambda x: x['start_ms'])


def remove_duplicates(subs):
    """移除時間戳相同或文字相同且時間相近的重複字幕。"""
    seen_times = set()
    seen_texts = {}
    result = []
    for sub in subs:
        key_time = (sub['start_str'], sub['end_str'])
        key_text = sub['text'].strip()

        if key_time in seen_times:
            continue

        # 文字相同且起始時間差距 < 2 秒視為重複
        if key_text in seen_texts:
            prev_ms = seen_texts[key_text]
            if abs(sub['start_ms'] - prev_ms) < 2000:
                continue

        seen_times.add(key_time)
        seen_texts[key_text] = sub['start_ms']
        result.append(sub)
    return result


def merge_srts(main_subs, whisper_subs):
    """
    偵測主字幕的時間空缺，將 Whisper 字幕中落在空缺內「且不與任何主字幕重疊」的區塊補入。
    """
    if not main_subs:
        return whisper_subs

    sorted_main = sorted(main_subs, key=lambda x: x['start_ms'])
    gaps = []
    for i in range(len(sorted_main) - 1):
        gap_start = sorted_main[i]['end_ms']
        gap_end   = sorted_main[i + 1]['start_ms']
        if gap_end - gap_start > 500:
            gaps.append((gap_start, gap_end))

    if not gaps:
        print("  ⚠  偵測不到時間空缺，主字幕可能已完整。")
        return main_subs

    print(f"  ✔  偵測到 {len(gaps)} 個時間空缺。")

    main_intervals = [(m['start_ms'], m['end_ms']) for m in sorted_main]

    def overlaps_with_main(w_start, w_end):
        for m_start, m_end in main_intervals:
            if w_start < m_end and m_start < w_end:
                return True
        return False

    new_subs = []
    added_starts = set()
    for gap_start, gap_end in gaps:
        for w in whisper_subs:
            if gap_start <= w['start_ms'] <= gap_end:
                if w['start_ms'] not in added_starts:
                    if not overlaps_with_main(w['start_ms'], w['end_ms']):
                        new_subs.append(w)
                        added_starts.add(w['start_ms'])

    print(f"  ✔  從第二個 SRT 中補入 {len(new_subs)} 個字幕區塊。")
    combined = main_subs + new_subs
    return renumber(combined)

def clean_overlapping_blocks(subs):
    """
    清除與修復時間重疊的區塊 (Overlap Cleaning)：
    1. 若兩個區塊起始時間極為接近 (<500ms)，保留涵蓋時間較長的方塊（拋棄短的幽靈方塊）。
    2. 若發生部分重疊，強行將前一個方塊的結束時間切齊到後一個方塊的起始時間，確保時間軸完全平坦不堆疊。
    """
    if not subs:
        return []
        
    def format_ms(ms):
        s, ms_rem = divmod(ms, 1000)
        m, s_rem = divmod(s, 60)
        h, m_rem = divmod(m, 60)
        return f"{h:02d}:{m_rem:02d}:{s_rem:02d},{ms_rem:03d}"

    import copy
    sorted_subs = sorted(copy.deepcopy(subs), key=lambda x: x['start_ms'])
    cleaned = []
    
    current = sorted_subs[0]
    for nxt in sorted_subs[1:]:
        if abs(nxt['start_ms'] - current['start_ms']) < 500:
            if nxt['end_ms'] > current['end_ms']:
                # 合併文字，避免短方塊裡面的字被吃掉
                c_text = current['text'].strip()
                n_text = nxt['text'].strip()
                if c_text and c_text not in n_text:
                    nxt['text'] = c_text + " " + n_text
                current = nxt
            else:
                # current 比較長，保留 current，但把 nxt 的字吃進來
                c_text = current['text'].strip()
                n_text = nxt['text'].strip()
                if n_text and n_text not in c_text:
                    current['text'] = c_text + " " + n_text
        else:
            if current['end_ms'] > nxt['start_ms']:
                current['end_ms'] = nxt['start_ms']
                current['end_str'] = format_ms(current['end_ms'])
                
            cleaned.append(current)
            current = nxt
            
    cleaned.append(current)
    return cleaned


def calibrate_with_youtube_autogen(main_subs: list, yt_subs: list) -> list:
    """
    使用 YouTube 自動生成字幕 (YouTube Auto-Gen SRT) 對主字幕進行毫秒級單字時間戳微調校正。
    YouTube 的 ASR 時間軸由 Google 伺服器與音訊強行對齊，首尾單字時間戳非常精準。
    """
    if not main_subs or not yt_subs:
        return main_subs

    import copy, re
    subs = copy.deepcopy(main_subs)

    def clean_words(t):
        t = re.sub(r'\[.*?\]', '', t)  # 移除 [music] 等標籤
        t = re.sub(r'[^\w\s]', '', t)
        return t.lower().split()

    yt_words = []
    for s in yt_subs:
        words = clean_words(s.get('text', ''))
        if not words:
            continue
        dur = max(1, s['end_ms'] - s['start_ms'])
        w_dur = dur / len(words)
        for idx, w in enumerate(words):
            w_start = s['start_ms'] + int(idx * w_dur)
            w_end = s['start_ms'] + int((idx + 1) * w_dur)
            yt_words.append({'word': w, 'start_ms': w_start, 'end_ms': w_end})

    if not yt_words:
        return main_subs

    yt_idx = 0
    calibrated_count = 0
    prev_start_ms = -1

    for sub in subs:
        p_words = clean_words(sub.get('text', ''))
        if not p_words:
            continue
        first_w = p_words[0]
        second_w = p_words[1] if len(p_words) > 1 else None
        last_w = p_words[-1]
        second_last_w = p_words[-2] if len(p_words) > 1 else None

        best_start = None
        best_end = None

        search_start = max(0, yt_idx - 30)
        search_end = min(len(yt_words), yt_idx + 80)
        for i in range(search_start, search_end):
            if yt_words[i]['word'] == first_w and abs(yt_words[i]['start_ms'] - sub['start_ms']) < 1500:
                if second_w and i + 1 < len(yt_words) and yt_words[i+1]['word'] != second_w:
                    continue
                if yt_words[i]['start_ms'] <= prev_start_ms:
                    continue
                best_start = yt_words[i]['start_ms']
                yt_idx = i
                break

        for j in range(yt_idx, min(len(yt_words), yt_idx + len(p_words) + 40)):
            if yt_words[j]['word'] == last_w and abs(yt_words[j]['end_ms'] - sub['end_ms']) < 1500:
                if second_last_w and j - 1 >= 0 and yt_words[j-1]['word'] != second_last_w:
                    continue
                best_end = yt_words[j]['end_ms']
                break

        if best_start is not None and best_end is not None and best_end > best_start:
            if abs(sub['start_ms'] - best_start) > 80 or abs(sub['end_ms'] - best_end) > 80:
                sub['start_ms'] = best_start
                sub['end_ms'] = best_end
                calibrated_count += 1
                
        prev_start_ms = sub['start_ms']

    refresh_time_strings(subs)
    if calibrated_count:
        print(f"  ✔  已利用 YouTube 自動字幕精細對齊 {calibrated_count} 個區塊的單字時間戳！")

    return subs


def mode7_replace_text(main_subs, yt_subs):
    """
    Mode 7: 深度交叉比對 (Strategy A)
    保留 main_subs 的時間區塊，但抓取落在該區間的 yt_subs 文字進行覆蓋升級。
    """
    print("  正在執行 Mode 7：深度交叉比對 (保留主時間軸，以第二字幕完整句子覆蓋)...")
    
    original_len = len(main_subs)
    main_subs = clean_overlapping_blocks(main_subs)
    if len(main_subs) < original_len:
        print(f"  ✔  已自動清理了 {original_len - len(main_subs)} 個時間軸重疊的幽靈區塊。")
    
    assigned_shorts = {i: [] for i in range(len(main_subs))}
    assigned_shorts[-1] = []

    for s in yt_subs:
        s_mid = (s['start_ms'] + s['end_ms']) / 2
        assigned = False
        
        # 1. 優先使用 midpoint 對齊
        for i, m in enumerate(main_subs):
            if m['start_ms'] <= s_mid <= m['end_ms']:
                assigned_shorts[i].append(s)
                assigned = True
                break
        
        # 2. 如果沒落入任何區塊，用最大重疊面積
        if not assigned:
            best_i = -1
            best_overlap = 0
            for i, m in enumerate(main_subs):
                overlap_start = max(s['start_ms'], m['start_ms'])
                overlap_end = min(s['end_ms'], m['end_ms'])
                overlap = overlap_end - overlap_start
                if overlap > best_overlap:
                    best_overlap = overlap
                    best_i = i
            
            if best_overlap > 0:
                assigned_shorts[best_i].append(s)
            else:
                assigned_shorts[-1].append(s)
                
    new_subs = []
    replaced_count = 0
    
    import copy
    main_subs_copy = copy.deepcopy(main_subs)
    
    for i, m_sub in enumerate(main_subs_copy):
        shorts = assigned_shorts.get(i, [])
        if shorts:
            yt_text = ' '.join(x['text'].replace('\n', ' ').strip() for x in shorts)
            
            # 清理連續空白
            yt_text = ' '.join(yt_text.split())
            m_text = ' '.join(m_sub['text'].replace('\n', ' ').split())
            
            # 若 YT 的字數足夠多（>= 主字幕的 60%），就視為有效覆蓋
            # 這樣可以避免因為微小時間偏差只抓到半句 YT 而把正確長句洗掉
            if len(yt_text) > len(m_text) * 0.6:
                if m_text != yt_text:
                    m_sub['text'] = yt_text
                    replaced_count += 1
                    
        new_subs.append(m_sub)
        
    orphans = assigned_shorts.get(-1, [])
    new_subs.extend(orphans)
    
    print(f"  ✔  成功使用第二字幕的文字覆蓋/升級了 {replaced_count} 個主字幕區塊。")
    if orphans:
        print(f"  ✔  成功將 {len(orphans)} 個落在空隙中的第二字幕區塊補入。")
    
    # 進行後處理以確保排版優美
    new_subs.sort(key=lambda x: x['start_ms'])
    new_subs = semantic_stitch(new_subs)
    new_subs = split_multi_sentence_blocks(new_subs)
    new_subs = split_long_blocks(new_subs)
    
    return new_subs


def split_multi_sentence_blocks(subs):
    """
    確保「一個 section 一個句子」。
    如果一個字幕區塊內包含多個完整句子（以 . ! ? 加上大寫字母開頭為界），
    將其拆分為多個區塊，並根據字元長度比例分配時間。
    """
    import re
    new_subs = []
    # 匹配句號、驚嘆號、問號，後面跟著空白，且下一字元是大寫字母或數字
    pattern = re.compile(r'([.!?])\s+(?=[A-Z0-9])')
    
    for sub in subs:
        text = sub['text'].replace('\n', ' ')
        
        parts = []
        last_idx = 0
        for m in pattern.finditer(text):
            split_point = m.end(1) # 包含標點符號
            parts.append(text[last_idx:split_point].strip())
            last_idx = m.end() # 跳過空白
            
        if last_idx < len(text):
            parts.append(text[last_idx:].strip())
            
        parts = [p for p in parts if p]
        
        if len(parts) <= 1:
            new_subs.append(sub)
        else:
            # 按字元比例分配時間。
            # 重要：若切完後每段平均不到 1.4 秒，寧可先不切，交給後面的可讀性 pass 處理。
            start_ms = sub['start_ms']
            end_ms = sub['end_ms']
            total_dur = end_ms - start_ms
            if total_dur / len(parts) < 1400:
                new_subs.append(sub)
                continue
            total_chars = sum(len(p) for p in parts)
            
            curr_start = start_ms
            for p in parts:
                if total_chars == 0:
                    dur = 0
                else:
                    dur = int(total_dur * (len(p) / total_chars))
                curr_end = curr_start + dur
                
                # 重新格式化時間
                def format_ms(ms):
                    s, ms_rem = divmod(ms, 1000)
                    m, s_rem = divmod(s, 60)
                    h, m_rem = divmod(m, 60)
                    return f"{h:02d}:{m_rem:02d}:{s_rem:02d},{ms_rem:03d}"
                
                # 若大於 42 字元，重新折行
                chunk_str = p
                if len(chunk_str) > 40:
                    mid = len(chunk_str) // 2
                    space_idx = chunk_str.find(' ', mid)
                    if space_idx == -1:
                        space_idx = chunk_str.rfind(' ', 0, mid)
                    if space_idx != -1:
                        chunk_str = chunk_str[:space_idx] + '\n' + chunk_str[space_idx+1:]
                
                new_subs.append({
                    'start_ms': curr_start,
                    'end_ms': curr_end,
                    'start_str': format_ms(curr_start),
                    'end_str': format_ms(curr_end),
                    'text': chunk_str
                })
                curr_start = curr_end
                
    return new_subs


def split_long_blocks(subs, max_chars=80, max_dur=7000):
    """
    如果一個區塊超過最大字元限制（例如 80 字元）或時間過長，
    嘗試從逗號、分號、冒號等標點符號進行切分，以避免單一區塊過長。
    """
    import re
    new_subs = []
    
    for sub in subs:
        text = sub['text'].replace('\n', ' ').strip()
        dur = sub['end_ms'] - sub['start_ms']
        
        # 判斷是否過長
        if len(text) <= max_chars and dur <= max_dur:
            new_subs.append(sub)
            continue
            
        # 找出所有合適的斷點（逗號、分號、冒號等，後面跟著空白）
        split_candidates = [m.end(1) for m in re.finditer(r'([,;:])\s+', text)]
        
        # 過濾掉太極端的斷點（例如前 15 個字元或後 15 個字元內的逗號，避免切出 "Like," 這種碎片）
        min_chunk = 15
        split_candidates = [c for c in split_candidates if c >= min_chunk and (len(text) - c) >= min_chunk]
        
        if not split_candidates:
            # 如果沒有合適的標點符號，但文字還是太長，我們強制找最中間的「空白」切斷
            if len(text) > max_chars:
                mid = len(text) // 2
                space_idx = text.find(' ', mid)
                if space_idx == -1:
                    space_idx = text.rfind(' ', 0, int(mid))
                # 確保空白切點也不會切出太短的碎片
                if space_idx != -1 and space_idx >= min_chunk and (len(text) - space_idx) >= min_chunk:
                    best_split = space_idx
                else:
                    new_subs.append(sub)
                    continue
            else:
                new_subs.append(sub)
                continue
        else:
            # 為了切得最平均，我們選擇最接近中間的標點符號
            mid = len(text) / 2
            best_split = min(split_candidates, key=lambda x: abs(x - mid))
        
        part1 = text[:best_split].strip()
        part2 = text[best_split:].strip()
        
        total_chars = len(part1) + len(part2)
        if total_chars == 0:
            new_subs.append(sub)
            continue
            
        dur1 = int(dur * (len(part1) / total_chars))
        dur2 = dur - dur1

        # 若切開會製造 1.4 秒以下的短閃字幕，寧可保留原段，後面再由折行與可讀性 pass 處理。
        if dur1 < 1400 or dur2 < 1400:
            new_subs.append(sub)
            continue
        
        def format_ms(ms):
            s, ms_rem = divmod(ms, 1000)
            m, s_rem = divmod(s, 60)
            h, m_rem = divmod(m, 60)
            return f"{h:02d}:{m_rem:02d}:{s_rem:02d},{ms_rem:03d}"
            
        sub1 = {
            'start_ms': sub['start_ms'],
            'end_ms': sub['start_ms'] + dur1,
            'start_str': format_ms(sub['start_ms']),
            'end_str': format_ms(sub['start_ms'] + dur1),
            'text': part1
        }
        sub2 = {
            'start_ms': sub['start_ms'] + dur1,
            'end_ms': sub['end_ms'],
            'start_str': format_ms(sub['start_ms'] + dur1),
            'end_str': format_ms(sub['end_ms']),
            'text': part2
        }
        
        # 遞迴檢查切分後是否還太長
        new_subs.extend(split_long_blocks([sub1, sub2], max_chars, max_dur))
        
    # 最後對所有 new_subs 進行折行處理 (每行最多 40 字元)
    for s in new_subs:
        chunk_str = s['text'].replace('\n', ' ').strip()
        if len(chunk_str) > 40:
            mid = len(chunk_str) // 2
            space_idx = chunk_str.find(' ', mid)
            if space_idx == -1:
                space_idx = chunk_str.rfind(' ', 0, mid)
            if space_idx != -1:
                chunk_str = chunk_str[:space_idx] + '\n' + chunk_str[space_idx+1:]
        s['text'] = chunk_str
                
    return new_subs


# 語義縫合後處理（Semantic Stitch）
def semantic_stitch(subs, gap_threshold_ms=500, max_chars=80):
    if not subs:
        return subs
    stitched = [dict(subs[0])]
    for cur in subs[1:]:
        prev = stitched[-1]
        prev_text = prev['text'].replace('\n', ' ').strip()
        cur_text = cur['text'].replace('\n', ' ').strip()
        gap = cur['start_ms'] - prev['end_ms']
        # 縫合條件：前一句尾不是句末、後一句首是小寫、間隔短
        ends_incomplete = not re.search(r'[.!?]$', prev_text)
        starts_lowercase = cur_text and cur_text[0].islower()
        close_gap = gap < gap_threshold_ms
        if (ends_incomplete or starts_lowercase) and close_gap:
            merged_text = prev_text + ' ' + cur_text
            if len(merged_text) <= max_chars:
                stitched[-1]['end_ms'] = cur['end_ms']
                stitched[-1]['end_str'] = cur['end_str']
                stitched[-1]['text'] = merged_text
                continue
        stitched.append(dict(cur))
    return stitched


def smart_merge(target_subs, tier1_subs, tier2_subs=None, tier3_subs=None):
    """
    Mode 1: Smart Alignment Merge (基於 Tier 01~03 (40/60/80) 的 O(N) 極速對齊)
    tier1_subs: Tier 01 (最大 40 字元, 毫秒時間戳基準)
    tier2_subs: Tier 02 (最大 60 字元, 單行子句錨點)
    target_subs: Tier 03 (最大 80 字元, 完整主字幕總塔) 或 Tier 04
    """
    if not target_subs: return tier1_subs or tier2_subs or tier3_subs
    if not tier1_subs: return target_subs

    # 1. 極速雙指標 O(N) 校正：以 Tier 01 (30字) 校正 Tier 02 (60字)
    ref_subs = tier1_subs
    
    if tier2_subs:
        print("  ✔  [Tier 02 最大 60字] 執行 O(N) 極速時間戳校正...")
        calibrated_t2 = []
        t1_idx = 0
        n_t1 = len(tier1_subs)
        for m in tier2_subs:
            m_start, m_end = m['start_ms'], m['end_ms']
            while t1_idx < n_t1 and tier1_subs[t1_idx]['end_ms'] <= m_start:
                t1_idx += 1
            
            matching = []
            curr = t1_idx
            while curr < n_t1 and tier1_subs[curr]['start_ms'] < m_end:
                if tier1_subs[curr]['end_ms'] > m_start:
                    matching.append(tier1_subs[curr])
                curr += 1
                
            m_copy = dict(m)
            if matching:
                m_copy['start_ms'] = matching[0]['start_ms']
                m_copy['end_ms'] = matching[-1]['end_ms']
                m_copy['start_str'] = matching[0]['start_str']
                m_copy['end_str'] = matching[-1]['end_str']
            calibrated_t2.append(m_copy)
        ref_subs = calibrated_t2

    if tier3_subs:
        print("  ✔  [Tier 03 最大 80字] 執行 O(N) 極速時間戳校正...")
        calibrated_t3 = []
        ref_idx = 0
        n_ref = len(ref_subs)
        for m in tier3_subs:
            m_start, m_end = m['start_ms'], m['end_ms']
            while ref_idx < n_ref and ref_subs[ref_idx]['end_ms'] <= m_start:
                ref_idx += 1
            
            matching = []
            curr = ref_idx
            while curr < n_ref and ref_subs[curr]['start_ms'] < m_end:
                if ref_subs[curr]['end_ms'] > m_start:
                    matching.append(ref_subs[curr])
                curr += 1
                
            m_copy = dict(m)
            if matching:
                m_copy['start_ms'] = matching[0]['start_ms']
                m_copy['end_ms'] = matching[-1]['end_ms']
                m_copy['start_str'] = matching[0]['start_str']
                m_copy['end_str'] = matching[-1]['end_str']
            calibrated_t3.append(m_copy)
        ref_subs = calibrated_t3

    # 2. 進行分段與對齊
    # 配合 40/60/80 科學比例法則，將此處的群組合併上限壓低至 72
    MAX_CHARS = 72
    MAX_GROUP_DUR = 6500
    MIN_WORDS = 4
    grouped_refs = []
    current_group = []
    current_len = 0

    for s in ref_subs:
        s_len = len(s['text'].strip())
        if current_group:
            dur = s['end_ms'] - current_group[0]['start_ms']
            current_words = sum(len(x['text'].split()) for x in current_group)
            current_text = ' '.join(x['text'].strip() for x in current_group)
            ends_with_boundary = bool(re.search(r'[.!?](?:\s+)?$', current_text))
            
            if current_words < MIN_WORDS and (current_len + s_len <= 100):
                pass
            elif current_len + s_len > MAX_CHARS or dur > MAX_GROUP_DUR or (ends_with_boundary and dur >= 1800):
                text = ' '.join(x['text'].strip() for x in current_group)
                grouped_refs.append({
                    'start_ms': current_group[0]['start_ms'],
                    'end_ms': current_group[-1]['end_ms'],
                    'start_str': current_group[0]['start_str'],
                    'end_str': current_group[-1]['end_str'],
                    'text': text
                })
                current_group = [s]
                current_len = s_len
                continue
                
        current_group.append(s)
        current_len += s_len

    if current_group:
        text = ' '.join(x['text'].strip() for x in current_group)
        grouped_refs.append({
            'start_ms': current_group[0]['start_ms'],
            'end_ms': current_group[-1]['end_ms'],
            'start_str': current_group[0]['start_str'],
            'end_str': current_group[-1]['end_str'],
            'text': text
        })
        
    ref_subs = grouped_refs

    # 3. 根據時間重疊度，將 ref 區塊對齊至 target_subs (主字幕) 區塊
    assigned_refs = {}
    target_idx = 0
    for s in ref_subs:
        max_overlap = 0
        best_l_idx = -1
        
        while target_idx < len(target_subs) and target_subs[target_idx]['end_ms'] < s['start_ms']:
            target_idx += 1
            
        i = target_idx
        while i < len(target_subs) and target_subs[i]['start_ms'] < s['end_ms']:
            l = target_subs[i]
            overlap = min(s['end_ms'], l['end_ms']) - max(s['start_ms'], l['start_ms'])
            if overlap > max_overlap:
                max_overlap = overlap
                best_l_idx = i
            i += 1
            
        if best_l_idx != -1:
            assigned_refs.setdefault(best_l_idx, []).append(s)
        else:
            assigned_refs.setdefault(-id(s), []).append(s)

    new_subs = []
    
    for i, l in enumerate(target_subs):
        refs = assigned_refs.get(i, [])
        if not refs:
            new_subs.append(l)
            continue
            
        long_text = l['text'].replace('\n', ' ').strip()
        
        prefix = ""
        match = re.match(r'^([A-Z][a-zA-Z0-9\s]+:)\s*', long_text)
        if match:
            prefix = match.group(1) + " "
            long_text = long_text[match.end():]
            
        PROTECTED_PHRASES = [
            "blog post", "open source", "supply chain", "machine learning",
            "deep learning", "federated learning", "privacy policy",
            "api key", "threat model", "blind signature", "zero knowledge",
            "intelligence neutrality", "carnegie mellon", "microsoft research"
        ]
        
        words = long_text.split()
        total_ref_duration = sum(max(1, st['end_ms'] - st['start_ms']) for st in refs)
        if total_ref_duration == 0:
            total_ref_duration = 1
            
        word_idx = 0
        for r_idx, st in enumerate(refs):
            if r_idx == len(refs) - 1:
                chunk_words = words[word_idx:]
            else:
                st_dur = max(1, st['end_ms'] - st['start_ms'])
                ratio = st_dur / total_ref_duration
                count = int(round(ratio * len(words)))
                if count == 0 and word_idx < len(words):
                    count = 1
                    
                while True:
                    if word_idx + count >= len(words):
                        break
                    broken = False
                    for phrase in PROTECTED_PHRASES:
                        phrase_words = phrase.split()
                        phrase_len = len(phrase_words)
                        for k in range(1, phrase_len):
                            start = word_idx + count - k
                            end = start + phrase_len
                            if start >= 0 and end <= len(words):
                                test_phrase = " ".join(words[start:end]).lower()
                                test_phrase_clean = re.sub(r'[^\w\s]', '', test_phrase)
                                phrase_clean = re.sub(r'[^\w\s]', '', phrase.lower())
                                if test_phrase_clean == phrase_clean:
                                    broken = True
                                    break
                        if broken: break
                    
                    if broken:
                        count += 1
                    else:
                        break
                        
                chunk_words = words[word_idx:word_idx+count]
                word_idx += count
                
            chunk_str = " ".join(chunk_words).strip()
            if r_idx == 0 and prefix:
                chunk_str = prefix + chunk_str
                
            if len(chunk_str) > 40:
                mid = len(chunk_str) // 2
                space_idx = chunk_str.find(" ", mid)
                if space_idx == -1:
                    space_idx = chunk_str.rfind(" ", 0, mid)
                if space_idx != -1:
                    chunk_str = chunk_str[:space_idx] + "\n" + chunk_str[space_idx+1:]
                    
            new_sub = {
                'start_ms': st['start_ms'],
                'end_ms': st['end_ms'],
                'start_str': st['start_str'],
                'end_str': st['end_str'],
                'text': chunk_str.strip() or st['text'].strip()
            }
            new_subs.append(new_sub)

    for k, refs_list in assigned_refs.items():
        if k < 0:
            new_subs.extend(refs_list)

    new_subs.sort(key=lambda x: x['start_ms'])
    new_subs = clean_overlapping_blocks(new_subs)
    new_subs = semantic_stitch(new_subs)
    new_subs = split_multi_sentence_blocks(new_subs)
    new_subs = split_long_blocks(new_subs)
    return new_subs


# ──────────────────────────────────────────────

#  Mode 5 — Terminology Check
# ──────────────────────────────────────────────

def _check_rapidfuzz_available():
    """檢查 rapidfuzz 是否已安裝。"""
    try:
        import rapidfuzz  # noqa: F401
        return True
    except ImportError:
        return False


def check_api_connection(api_key: str) -> bool:
    """
    向 OpenRouter 發送一個極小的測試請求，確認 API Key 有效且網路連通。
    成功回傳 True，失敗印出錯誤訊息並回傳 False。
    """
    print("  正在測試 OpenRouter API 連線...")
    try:
        resp = requests.post(
            url="https://openrouter.ai/api/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": OPENROUTER_MODEL,
                "messages": [{"role": "user", "content": "ping"}],
                "max_tokens": 1,
            },
            timeout=15,
        )
        if resp.status_code == 200:
            print("  ✔  API 連線正常。")
            return True
        else:
            print(f"  ✖  API 回應異常 (HTTP {resp.status_code})：{resp.text[:200]}")
            return False
    except requests.exceptions.ConnectionError:
        print("  ✖  無法連線至 OpenRouter，請確認網路連線。")
        return False
    except requests.exceptions.Timeout:
        print("  ✖  API 連線逾時（15 秒），請稍後再試。")
        return False
    except Exception as e:
        print(f"  ✖  API 測試失敗：{e}")
        return False


def _fuzzy_scan(subs, all_terms: list):
    """
    用 rapidfuzz 掃描每個字幕，找出相似度落在危險區間的可疑術語。
    回傳 list of (sub_index, sub, matched_term, score)
    """
    from rapidfuzz import process, fuzz

    suspects = []
    for idx, sub in enumerate(subs):
        text = sub['text']
        result = process.extractOne(
            text,
            all_terms,
            scorer=fuzz.partial_ratio,
        )
        if result:
            matched_term, score, _ = result
            if FUZZY_LOW <= score < FUZZY_HIGH:
                suspects.append((idx, sub, matched_term, score))
    return suspects


def _llm_verify(api_key: str, sub: dict, matched_term: str, glossary: dict) -> str | None:
    """
    將可疑字幕送給 LLM，用嚴格規則判斷是否為 ASR 辨識錯誤並修正。
    回傳修正後的字幕文字，或 None（術語正確/不確定 → 不修改）。
    """
    glossary_json = json.dumps(glossary, ensure_ascii=False, indent=2)
    prompt = (
        "你是一個字幕 ASR（語音辨識）錯誤修正工具。\n"
        "你的唯一任務：判斷字幕中是否有技術術語被 ASR 聽錯/拼錯，並做最小幅度修正。\n\n"
        "【嚴格禁止事項】—— 違反任一條，必須回傳 CORRECT：\n"
        "  1. 禁止新增任何原文中沒有的單字（包括姓氏、形容詞、名詞）。\n"
        "  2. 禁止刪除任何原文中已有的單字。\n"
        "  3. 禁止替換整句或整段；只能改動被 ASR 誤聽的那個詞本身。\n"
        "  4. 若原文中只用了人名的名（first name），不可補上姓（last name）。\n"
        "  5. 若術語在此對話情境中是正確的（即使術語表有相近詞），回傳 CORRECT。\n"
        "  6. 若不確定是否為錯誤，回傳 CORRECT。\n\n"
        f"[標準術語表]\n{glossary_json}\n\n"
        f"[待判斷字幕]\n"
        f"時間：{sub['start_str']} --> {sub['end_str']}\n"
        f"原文：{sub['text']}\n\n"
        f"[RapidFuzz 提示] 此字幕與術語「{matched_term}」相似，"
        f"懷疑 ASR 可能把它聽錯了。請僅在確定有 ASR 錯誤時才修正。\n\n"
        "回傳格式（二選一，不加任何說明或引號）：\n"
        "  - 修正後的完整字幕文字（字數必須與原文相同或極接近）\n"
        "  - 英文單字 CORRECT"
    )

    try:
        resp = requests.post(
            url="https://openrouter.ai/api/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {api_key}",
                "Content-Type": "application/json",
            },
            json={
                "model": OPENROUTER_MODEL,
                "messages": [{"role": "user", "content": prompt}],
            },
            timeout=30,
        )
        resp.raise_for_status()
        reply = resp.json()["choices"][0]["message"]["content"].strip()
        if reply.upper() == "CORRECT":
            return None
        # 安全護欄：若 LLM 回傳的字數比原文少超過 30%，視為異常（整段被替換），捨棄
        original_words = len(sub['text'].split())
        reply_words    = len(reply.split())
        if original_words > 5 and reply_words < original_words * 0.7:
            print(f"    ⚠  LLM 回傳內容異常（字數差異過大），已捨棄修正。")
            return None
        return reply
    except Exception as e:
        print(f"    ⚠  API 呼叫失敗：{e}")
        return None


def _save_review_files(review_items: list, source_srt_path: str | None) -> tuple[str, str]:
    """將 LLM 檢查建議存成 JSON（供另一位 AI 二次審核與回寫）與 Markdown（供人類快速檢視）。"""
    if source_srt_path:
        base_dir = os.path.dirname(os.path.abspath(source_srt_path))
        base_name = os.path.splitext(os.path.basename(source_srt_path))[0]
    else:
        base_dir = os.path.dirname(os.path.abspath(__file__))
        base_name = "subtitle"

    json_path = os.path.join(base_dir, f"{base_name}_term_review.json")
    md_path = os.path.join(base_dir, f"{base_name}_term_review.md")

    payload = {
        "_instructions": (
            "請依據 context_prev / original / context_next 與 Glossary 審核每一筆建議："
            "若確認需要修改，保留 apply=true 並可在 final_text 微調最終字幕文字；"
            "若不需修改（原字幕正確或屬於過度修改），將 apply 改為 false；"
            "可在 note 欄位簡述判斷理由。審核完成後存檔，執行 post_processing_srt.py 選模式 [4] 即可套用。"
        ),
        "source_srt": os.path.basename(source_srt_path) if source_srt_path else "",
        "model": OPENROUTER_MODEL,
        "total_suggestions": len(review_items),
        "items": review_items,
    }

    with open(json_path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)

    md_lines = [
        f"# 術語校驗審核清單 ({base_name})",
        "",
        f"- 來源字幕：`{payload['source_srt'] or '(pipeline)'}`",
        f"- 初審模型：`{OPENROUTER_MODEL}`",
        f"- 建議修改筆數：**{len(review_items)}**",
        f"- 對應可回寫檔案：`{os.path.basename(json_path)}`",
        "",
        "---",
        "",
    ]
    for idx, item in enumerate(review_items, 1):
        md_lines.extend([
            f"## {idx}. Block #{item['block']} (`{item['time']}`)",
            f"- 疑似術語：`{item['matched_term']}`（相似度 {item['similarity']}%）",
            f"- 上文：{item['context_prev'] or '(無)'}",
            f"- **原文**：{item['original']}",
            f"- **建議**：{item['suggested']}",
            f"- 下文：{item['context_next'] or '(無)'}",
            "",
        ])

    with open(md_path, "w", encoding="utf-8") as f:
        f.write("\n".join(md_lines))

    return json_path, md_path


def apply_terminology_review(subs: list, review_json_path: str) -> tuple[list, int]:
    """讀取經審核後的 *_term_review.json，將 apply=true 的項目套用到字幕。"""
    with open(review_json_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    items = data.get("items", []) if isinstance(data, dict) else data
    result = [dict(sub) for sub in subs]
    pending = []
    skipped_mismatch = 0

    for item in items:
        if not item.get("apply", False):
            continue
        block_num = int(item.get("block", 0))
        sub_idx = block_num - 1
        if sub_idx < 0 or sub_idx >= len(result):
            print(f"  ⚠  Block #{block_num} 超出字幕範圍，已略過。")
            skipped_mismatch += 1
            continue

        new_text = (item.get("final_text") or item.get("suggested") or "").strip()
        orig_text = result[sub_idx]["text"]
        if not new_text or new_text == orig_text:
            continue

        expected_orig = item.get("original")
        if expected_orig is not None and orig_text.strip() != expected_orig.strip():
            print(f"  ⚠  Block #{block_num} 原文與審核清單不符，為避免誤改已略過。")
            skipped_mismatch += 1
            continue

        pending.append((sub_idx, block_num, orig_text, new_text, item.get("note", "")))

    if not pending:
        print("  ✔  審核清單中沒有需要套用的修改項目。")
        return result, 0

    print(f"  即將套用 {len(pending)} 筆修改（另略過 {skipped_mismatch} 筆不符項）：")
    print("-" * 60)
    for _, block_num, orig_text, new_text, note in pending:
        print(f"  Block #{block_num}:")
        print(f"    原文：{orig_text}")
        print(f"    修改：{new_text}")
        if note:
            print(f"    備註：{note}")
    print("-" * 60)

    ans = input(f"  確認套用以上 {len(pending)} 筆修改並另存新檔？ [Y(是) / n(取消)]：").strip()
    if ans and ans.lower() != 'y':
        print("  ✖  已取消套用。")
        return result, 0

    for sub_idx, _, _, new_text, _ in pending:
        result[sub_idx]["text"] = new_text

    return result, len(pending)


def check_terminology(
    subs: list,
    api_key: str,
    glossary: dict,
    all_terms: list,
    source_srt_path: str | None = None,
    export_only: bool | None = None
) -> list:
    """
    模式 3 術語校驗：
      - 匯出審核清單模式 (export_only=True)：全自動逐條以 LLM 檢查，不直接改字幕，
        輸出 *_term_review.json 與 *_term_review.md 供另一位 AI 二次審核後再以模式 4 套用。
      - 互動模式 (export_only=False)：逐條詢問使用者 [Y/n/自訂] 直接套用。
    """
    print("  正在執行 RapidFuzz 模糊比對掃描...")
    suspects = _fuzzy_scan(subs, all_terms)

    if not suspects:
        print("  ✔  未發現可疑術語（相似度 ≥ 70%），字幕術語正確！")
        return subs

    if not check_api_connection(api_key):
        print("  ⚠  OpenRouter LLM 連線測試失敗，已略過術語校驗並保留原字幕。")
        return subs

    if export_only is None:
        print()
        print("  請選擇術語校驗執行方式：")
        print("    [1] 匯出審核清單（不直接改字幕，存成 JSON + Markdown 供另一位 AI 二次審核）★ 推薦")
        print("    [2] 逐條互動確認並直接修改字幕")
        mode_ans = input("  請選擇 [1/2] (直接按 Enter 預設選 [1])：").strip()
        export_only = (mode_ans != '2')

    print(f"  ✔  掃描完成，發現 {len(suspects)} 個可疑區塊，逐一送 LLM ({OPENROUTER_MODEL}) 驗證...")
    print()

    result = [dict(sub) for sub in subs]
    change_log = []
    review_items = []

    for i, (sub_idx, sub, matched_term, score) in enumerate(suspects, 1):
        print(f"  [{i}/{len(suspects)}] Block #{sub_idx + 1}  "
              f"({sub['start_str']} --> {sub['end_str']})  "
              f"相似度 {score:.0f}%  疑似：「{matched_term}」")

        corrected = _llm_verify(api_key, sub, matched_term, glossary)

        if corrected is None:
            print("    ✔  LLM：術語正確，無需修改。")
        elif export_only:
            print(f"    ⚠  LLM 建議修改（已加入審核清單）：")
            print(f"      原文：{sub['text']}")
            print(f"      建議：{corrected}")
            prev_text = subs[sub_idx - 1]['text'].replace('\n', ' ') if sub_idx > 0 else ""
            next_text = subs[sub_idx + 1]['text'].replace('\n', ' ') if sub_idx + 1 < len(subs) else ""
            review_items.append({
                "block": sub_idx + 1,
                "time": f"{sub['start_str']} --> {sub['end_str']}",
                "matched_term": matched_term,
                "similarity": round(score, 1),
                "context_prev": prev_text,
                "original": sub["text"],
                "context_next": next_text,
                "suggested": corrected,
                "apply": True,
                "final_text": corrected,
                "note": "",
            })
        else:
            print(f"    ⚠  LLM 建議修改：")
            print(f"      原文：{sub['text']}")
            print(f"      建議：{corrected}")

            while True:
                ans = input("    是否接受修改？ [Y(接受) / n(拒絕) / 自訂(直接輸入替換文字)]：").strip()
                if not ans or ans.lower() == 'y':
                    result[sub_idx]['text'] = corrected
                    change_log.append({
                        'block':     sub_idx + 1,
                        'time':      f"{sub['start_str']} --> {sub['end_str']}",
                        'original':  sub['text'],
                        'corrected': corrected,
                    })
                    print("    ✔  已接受 LLM 的修改。")
                    break
                elif ans.lower() == 'n':
                    print("    ✖  已拒絕修改，保留原文。")
                    break
                else:
                    result[sub_idx]['text'] = ans
                    change_log.append({
                        'block':     sub_idx + 1,
                        'time':      f"{sub['start_str']} --> {sub['end_str']}",
                        'original':  sub['text'],
                        'corrected': ans + " (User Custom)",
                    })
                    print("    ✔  已套用您的自訂修改。")
                    break

        print()

    # ── 摘要報告 ──
    print("=" * 60)
    if export_only:
        json_path, md_path = _save_review_files(review_items, source_srt_path)
        print(f"  術語初審完成！共整理出 {len(review_items)} 筆建議修改（尚未修改原字幕）：")
        print(f"  - 審核清單 JSON（交給另一位 AI 審核並回傳）：{json_path}")
        print(f"  - 審核清單 MD  （方便人工快速閱讀）      ：{md_path}")
        print("  👉 審核完成後，執行 post_processing_srt.py 選模式 [4] 即可一次套用！")
    elif change_log:
        print(f"  術語驗證完成，共修正 {len(change_log)} 個區塊：")
        print()
        for entry in change_log:
            print(f"  Block #{entry['block']}  {entry['time']}")
            print(f"    原文 ：{entry['original']}")
            print(f"    修正 ：{entry['corrected']}")
            print()
    else:
        print("  術語驗證完成，LLM 確認所有術語均正確，無需修改。")
    print("=" * 60)

    return result


# ──────────────────────────────────────────────
#  User Interaction
# ──────────────────────────────────────────────

def prompt_file(prompt_text, must_exist=True):
    """提示使用者輸入檔案路徑，並驗證是否存在。"""
    while True:
        path = clean_input_path(input(prompt_text))
        if not path:
            print("  ⚠  路徑不可為空，請重新輸入。")
            continue
        if must_exist and not os.path.isfile(path):
            print(f"  ⚠  找不到檔案：{path}")
            print("     請確認路徑正確後重新輸入。")
            continue
        if must_exist and not path.lower().endswith('.srt'):
            print("  ⚠  請選擇 .srt 格式的字幕檔。")
            continue
        return path


def prompt_review_json_file(main_srt_path: str) -> str:
    """自動偵測或提示使用者輸入審核清單 *_term_review.json 路徑。"""
    main_dir = os.path.dirname(os.path.abspath(main_srt_path))
    base_name = os.path.splitext(os.path.basename(main_srt_path))[0]
    default_json = os.path.join(main_dir, f"{base_name}_term_review.json")
    if os.path.isfile(default_json):
        print(f"  ✔  自動偵測到審核清單：{os.path.basename(default_json)}")
        ans = input("  是否直接使用此審核清單？ [Y(是) / n(手動指定)]：").strip()
        if not ans or ans.lower() == 'y':
            return default_json

    while True:
        path = clean_input_path(input("  審核清單 JSON 路徑 (*_term_review.json)："))
        if not path or not os.path.isfile(path) or not path.lower().endswith('.json'):
            print("  ⚠  找不到有效的 .json 審核清單，請重新輸入。")
            continue
        return path


def prompt_mode():
    """讓使用者以數字鍵選擇處理模式。"""
    print("請選擇處理模式：")
    print("  [1]  智能對齊合併 (Smart Merge: 支援 Tier 1 ~ Tier 3/4 多維高精度對齊)")
    print("  [2]  深度交叉比對 (Cross-Reference Merge - YouTube)")
    print("  [3]  術語驗證 (Terminology Check)  [支援匯出審核清單 JSON/MD 或互動修改]")
    print("  [4]  套用術語審核清單 (Apply Review JSON to SRT)  [將審核後的 JSON 寫入字幕]")
    print("  [0]  離開程式")
    print()
    while True:
        choice = input("請輸入數字 (0-4)：").strip()
        if choice in ('0', '1', '2', '3', '4'):
            return choice
        print("  ⚠  請輸入 0 到 4 之間的數字。")


# ──────────────────────────────────────────────
#  Main
# ──────────────────────────────────────────────

def main():
    # 載入 .env（與此腳本同目錄）
    script_dir = os.path.dirname(os.path.abspath(__file__))
    env = load_env(os.path.join(script_dir, ".env"))
    api_key = env.get("OPENROUTER_API_KEY", "")

    print_banner()

    # Step 1：選擇主字幕檔
    print("【步驟 1】選擇主字幕總塔 (Tier 03 長句, 最大 80字元)")
    print("  （可直接將檔案拖曳至此視窗，再按 Enter）")
    main_path = prompt_file("  Tier 03 (或 Tier 04) 主字幕檔路徑：")
    print()

    # Step 2：選擇模式
    print("【步驟 2】選擇處理模式")
    mode = prompt_mode()
    print()

    if mode == '0':
        print("已離開程式。")
        sys.exit(0)

    # ── 前置驗證（選完模式後立刻做，有問題提早報錯）──
    glossary, all_terms = {}, []
    tier1_path = ""
    tier2_path = None
    tier3_path = None
    yt_autogen_path = None

    if mode in ('1', '2'):
        if mode == '1':
            print("【步驟 3】選擇 Tier 01 短句字幕 (Tier 01, 最大 40字元) 作為時間戳基準")
            tier1_path = prompt_file("  Tier 01 字幕檔路徑：")
            print()
            print("【步驟 3.1】(選填) 選擇 Tier 02 中句字幕 (Tier 02, 最大 60字元) 作為單行子句錨點")
            print("  （若無請直接按 Enter 跳過，將執行 2 檔對齊）")
            t2_input = input("  Tier 02 字幕檔路徑 (可空白跳過)：").strip().strip('"').strip("'")
            if t2_input and os.path.isfile(t2_input) and t2_input.lower().endswith('.srt'):
                tier2_path = t2_input
                print(f"  ✔  Tier 02 字幕檔已設定：{os.path.basename(tier2_path)}")
                
                print("【步驟 3.2】(選填) 選擇 Tier 03 長句字幕 (Tier 03, 最大 80字元) 作為雙行句群錨點")
                print("  （若無請直接按 Enter 跳過）")
                t3_input = input("  Tier 03 字幕檔路徑 (可空白跳過)：").strip().strip('"').strip("'")
                if t3_input and os.path.isfile(t3_input) and t3_input.lower().endswith('.srt'):
                    tier3_path = t3_input
                    print(f"  ✔  Tier 03 字幕檔已設定：{os.path.basename(tier3_path)}")
            print()

            print("【步驟 3.3】(選填) 選擇 YouTube 自動生成字幕 (e.g. EP06_youtube_autogen.srt) 進行超高精度單字對齊")
            print("  （若無請直接按 Enter 跳過；若同目錄有 *_youtube_autogen.srt 將自動偵測）")
            yt_input = input("  YouTube AutoGen 字幕檔路徑 (可空白跳過)：").strip().strip('\"').strip("'")
            if yt_input and os.path.isfile(yt_input) and yt_input.lower().endswith('.srt'):
                yt_autogen_path = yt_input
                print(f"  ✔  YouTube AutoGen 字幕檔已設定：{os.path.basename(yt_autogen_path)}")
            else:
                main_dir = os.path.dirname(main_path) or "."
                try:
                    auto_yt = [
                        os.path.join(main_dir, f)
                        for f in os.listdir(main_dir)
                        if f.lower().endswith('_youtube_autogen.srt')
                    ]
                except OSError:
                    auto_yt = []
                if auto_yt:
                    yt_autogen_path = sorted(auto_yt)[0]
                    print(f"  ✔  自動偵測到 YouTube AutoGen 字幕檔：{os.path.basename(yt_autogen_path)}")
            print()
        else:
            print("【步驟 3】選擇 YouTube 補充字幕（YouTube SRT）")
            tier1_path = prompt_file("  第二字幕檔路徑：")
            print()

        for label, path in [("Tier 3/4 主字幕", main_path), ("Tier 1 字幕", tier1_path)]:
            if not os.path.isfile(path):
                print(f"  ✖  {label}檔案不存在：{path}")
                sys.exit(1)
        print(f"  ✔  檔案確認：主字幕 OK，基準字幕 OK。")
        print()

    review_json_path = None
    if mode == '4':
        print("【步驟 3（套用審核清單）】選擇審核後的 JSON 檔")
        review_json_path = prompt_review_json_file(main_path)
        print()

    if mode == '3':
        if not _check_rapidfuzz_available():
            print("  ✖  未安裝 rapidfuzz，請先執行：pip install rapidfuzz")
            sys.exit(1)
        if not api_key:
            print("  ✖  找不到 OPENROUTER_API_KEY，請確認 code/.env 設定正確。")
            sys.exit(1)
        if not check_api_connection(api_key):
            sys.exit(1)
        print("【步驟 3（術語驗證）】選擇術語表 JSON 檔")
        print("  （格式範例：EP06/EP06_GLOSSARY.json）")
        glossary_path = prompt_glossary_file()
        glossary, all_terms = load_glossary(glossary_path)
        print()

    # ── 讀取字幕 ──
    tier1_subs = []
    tier2_subs = []
    tier3_subs = []
    yt_autogen_subs = []
    if mode in ('1', '2'):
        print(f"  正在讀取 Tier 1 字幕：{os.path.basename(tier1_path)} ...")
        tier1_subs = parse_srt(tier1_path)
        print(f"  ✔  讀取完成，共 {len(tier1_subs)} 個區塊。")
        if mode == '1' and tier2_path:
            print(f"  正在讀取 Tier 2 字幕：{os.path.basename(tier2_path)} ...")
            tier2_subs = parse_srt(tier2_path)
            print(f"  ✔  讀取完成，共 {len(tier2_subs)} 個區塊。")
        if mode == '1' and tier3_path:
            print(f"  正在讀取 Tier 3 字幕：{os.path.basename(tier3_path)} ...")
            tier3_subs = parse_srt(tier3_path)
            print(f"  ✔  讀取完成，共 {len(tier3_subs)} 個區塊。")
        if mode == '1' and yt_autogen_path:
            print(f"  正在讀取 YouTube AutoGen 字幕：{os.path.basename(yt_autogen_path)} ...")
            yt_autogen_subs = parse_srt(yt_autogen_path)
            print(f"  ✔  讀取完成，共 {len(yt_autogen_subs)} 個區塊。")
        print()

    print(f"  正在讀取 Tier 4 主字幕：{os.path.basename(main_path)} ...")
    main_subs = parse_srt(main_path)
    print(f"  ✔  讀取完成，共 {len(main_subs)} 個區塊。")
    print()

    # ── 執行處理 ──
    print("【處理中】")
    result = main_subs

    if mode == '1':
        print("  正在執行智能對齊合併 (Smart Merge)...")
        result = smart_merge(result, tier1_subs, tier2_subs=tier2_subs, tier3_subs=tier3_subs)

        if yt_autogen_subs:
            print("  正在結合 YouTube 自動字幕執行超高精度單字對齊 (YouTube Word-Level Calibration)...")
            result = calibrate_with_youtube_autogen(result, yt_autogen_subs)

        before = len(result)
        result = remove_duplicates(result)
        print(f"  ✔  移除重複：{before} → {len(result)} 個字幕。")
        result = renumber(result)
        print(f"  ✔  重新編號完成，共 {len(result)} 個字幕。")

        print("  正在套用字幕可讀性時間軸修復 (CPS / 最短停留 / 尾端延展)...")
        result = apply_readability_pass(result)
        result = renumber(result)
        print(f"  ✔  可讀性修復完成，共 {len(result)} 個字幕。")

    elif mode == '2':
        print()
        result = mode7_replace_text(result, tier1_subs)
        before = len(result)
        result = remove_duplicates(result)
        print(f"  ✔  移除重複：{before} → {len(result)} 個字幕。")
        result = renumber(result)
        print(f"  ✔  重新編號完成，共 {len(result)} 個字幕。")

        print("  正在套用字幕可讀性時間軸修復 (CPS / 最短停留 / 尾端延展)...")
        result = apply_readability_pass(result)
        result = renumber(result)
        print(f"  ✔  可讀性修復完成，共 {len(result)} 個字幕。")

    elif mode == '3':
        print()
        result = check_terminology(result, api_key, glossary, all_terms, source_srt_path=main_path)

    elif mode == '4':
        print()
        result, applied_count = apply_terminology_review(result, review_json_path)
        if applied_count == 0:
            print()
            input("按 Enter 鍵結束程式...")
            return

    # Step 6：另存新檔
    if mode == '3' and result == main_subs:
        print()
        print("  （原字幕內容未變更，未覆蓋原 SRT 檔。）")
    else:
        if mode == '4':
            base_dir = os.path.dirname(os.path.abspath(main_path))
            base_name = os.path.splitext(os.path.basename(main_path))[0]
            output_path = os.path.join(base_dir, f"{base_name}_reviewed.srt")
        else:
            output_path = make_output_path(main_path)
        write_srt(result, output_path)
        print()
        print("=" * 60)
        print("  Processing complete!")
        print(f"  Output: {output_path}")
        print(f"  Total subtitle blocks: {len(result)}")
        print("=" * 60)
    print()
    input("按 Enter 鍵結束程式...")


if __name__ == "__main__":
    main()
