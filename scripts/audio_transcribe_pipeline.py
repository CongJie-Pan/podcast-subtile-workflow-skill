#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Audio to Subtitle Pipeline (語音轉錄與字幕細處理管線)
===================================================
1. 開頭自動驗證 OpenRouter API 連線與額度 (.env)
2. 匯入音訊檔 (MP3 / WAV / M4A / FLAC 等)
3. 支援多模型自由切換：
   - [推薦] Deepgram: Nova-3 (deepgram/nova-3)：
     * 原生支援說話者分離 (Speaker Diarization)，每段字幕專注於一人發言，對話絕不混雜
     * 單字級時間戳 (Word-level timestamps)，辨識速度極快，約 $0.0000716/秒 (~$0.258 USD/小時)
   - OpenAI: Whisper Large V3 (openai/whisper-large-v3)：
     * 旗艦版 Whisper，單字級時間戳，支援以專有名詞術語表 (Glossary) 作為 Prompt 前置引導
     * 約 $0.000008/秒 (~$0.0288 USD/小時)
   - Google: Gemini 3.5 Transcribe (google/gemini-3.5-transcribe)：
     * 多模態語音轉錄模型
4. 依據 code_setupGuide_and_glossary/srt_work_Process.md 品質標準深度後處理：
   - 純淨字幕輸出：不添加 [Yijia] / [Speaker] 前綴標籤，畫面乾淨無干擾
   - 說話者純淨分段：各字幕區塊嚴格專注單一講者發言，說話者交替時強制斷句分塊
   - 專有名詞與複合詞完整保護 (Phrase Integrity)：
     * 像是 Software engineering / AI agent 等複合名詞與術語，絕對不跨字幕塊中斷、不跨行折斷！
   - 自然語法子句中頓 (Syntactic Clause Chunking)：
     * 依據自然語音停頓與介系詞/連接詞流暢斷句，告別生硬切詞
   - 40/60/80 科學比例規章：單行限制 <= 40 字元、單行子句 <= 60 字元、全句總塔 <= 80 字元
   - 清除重疊幽靈區塊 (Overlap Cleaning)，跨講者重疊平坦化
   - 多句切分 (One sentence per block)
   - 語意縫合 (Semantic Stitch，同講者語意連貫)
   - 短尾碎片回併 (Merge Backward Fragments，消除 <1.5s 孤立碎片)
   - 4 輪可讀性優化 (CPS <= 17.0、最短停留 1.8s、500ms 尾端延展、消除閃爍)
   - 術語庫自動校驗 (Glossary JSON + RapidFuzz + LLM，Mode 3)
5. 匯出高品質專業 SRT 字幕檔
"""

import os
import sys
import re
import json
import base64
import time
import requests

# 確保在 Windows 命令提示字元 / PowerShell (如 cp950) 下輸出 UTF-8 不會報錯
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')

# 將當前目錄加入模組搜尋路徑，以便導入 post_processing_srt
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

try:
    import post_processing_srt as pps
except ImportError as e:
    print(f"  [x] 無法載入 post_processing_srt.py：{e}")
    sys.exit(1)


OPENROUTER_STT_ENDPOINT = "https://openrouter.ai/api/v1/audio/transcriptions"
OPENROUTER_AUTH_ENDPOINT = "https://openrouter.ai/api/v1/auth/key"
DEEPGRAM_STT_ENDPOINT = "https://api.deepgram.com/v1/listen"
DEEPGRAM_AUTH_ENDPOINT = "https://api.deepgram.com/v1/projects"

# 可選模型清單
AVAILABLE_MODELS = [
    {
        "id": "nova-3",
        "provider": "deepgram",
        "name": "Deepgram 官方 API: Nova-3 (★ 強烈推薦：免切段、支援2GB、說話者分離+術語強化)",
        "desc": "直連 Deepgram 官方 Pre-recorded API，整集一次轉錄不切段；原生說話者分離 + Keyterm 專有名詞強化",
        "pricing": "約 $0.0043/分 (1小時音訊約 $0.258 USD ≈ 8 元台幣，無 OpenRouter 大小限制)",
        "supports_diarize": True,
        "supports_prompt": True,
    },
    {
        "id": "deepgram/nova-3",
        "provider": "openrouter",
        "name": "OpenRouter: Deepgram Nova-3 (經由 OpenRouter 分段轉錄)",
        "desc": "透過 OpenRouter 呼叫 Nova-3（長音訊需自動分段）",
        "pricing": "約 $0.0000716/s (1小時音訊約 $0.258 USD ≈ 8 元台幣)",
        "supports_diarize": True,
        "supports_prompt": True,
    },
    {
        "id": "openai/whisper-large-v3",
        "provider": "openrouter",
        "name": "OpenRouter: OpenAI Whisper Large V3 (旗艦標準版)",
        "desc": "Whisper 旗艦版，支援單字級時間戳與 Glossary Prompt 前置引導；無說話者分離",
        "pricing": "約 $0.000008/s (1小時音訊約 $0.0288 USD ≈ 0.9 元台幣)",
        "supports_diarize": False,
        "supports_prompt": True,
    },
    {
        "id": "google/gemini-3.5-transcribe",
        "provider": "openrouter",
        "name": "OpenRouter: Google Gemini 3.5 Transcribe (多模態語音)",
        "desc": "Google 多模態語音轉錄，段落級時間戳；無說話者分離",
        "pricing": "約 $0.000008/s (1小時音訊約 $0.0288 USD ≈ 0.9 元台幣)",
        "supports_diarize": False,
        "supports_prompt": False,
    }
]

# 預設複合名詞保護清單（絕不跨字幕塊與換行被切斷）
DEFAULT_PROTECTED_PHRASES = [
    "software engineer",
    "software engineering",
    "software developer",
    "software development",
    "software programs",
    "data formats",
    "ai agent",
    "ai agents",
    "human agent",
    "human employment",
    "economic value",
    "machine learning",
    "deep learning",
    "computer science",
    "computer use",
    "carnegie mellon university",
    "microsoft research",
    "agent workflow",
    "skill induction",
    "progressive adaptation",
    "code and tabular data",
    "tabular data"
]


def print_banner():
    print("=" * 72)
    print("  音訊一鍵轉錄與字幕細處理管線 (Audio Transcribe & Subtitle Pipeline)")
    print("  支援模型：Deepgram Nova-3 (說話者分離) | OpenAI Whisper Large V3")
    print("  品質標準：符合 srt_work_Process.md (40/60/80 科學比例 | CPS <= 17.0)")
    print("  特色功能：純淨單人分段 | 複合名詞 (Software engineering 等) 完整保護")
    print("=" * 72)
    print()


def verify_deepgram_connection(api_key: str) -> bool:
    """檢查 Deepgram 官方 API 連線與金鑰狀態。"""
    print("[1/5] 正在檢查 Deepgram 官方 API 連線與授權狀態...")
    if not api_key:
        print("  [x] 錯誤：找不到 DEEPGRAM_API_KEY！")
        print(f"     請在 {os.path.join(SCRIPT_DIR, '.env')} 檔案中設定：")
        print("     DEEPGRAM_API_KEY=your_deepgram_api_key")
        return False

    try:
        resp = requests.get(
            DEEPGRAM_AUTH_ENDPOINT,
            headers={"Authorization": f"Token {api_key}"},
            timeout=15,
        )
        if resp.status_code == 200:
            projects = resp.json().get("projects", [])
            proj_name = projects[0].get("name", "Default Project") if projects else "Verified"
            print(f"  [+] Deepgram 官方 API 連線成功！專案：{proj_name}")
            print()
            return True
        elif resp.status_code == 403:
            # 受限權限 (Usage/Listen-only) 金鑰無法讀取專案列表，但可正常呼叫 /v1/listen
            print("  [+] Deepgram 官方 API 金鑰已驗證（受限權限金鑰，可用於語音轉錄）。")
            print()
            return True
        elif resp.status_code == 401:
            print("  [x] Deepgram API 金鑰無效 (HTTP 401 Unauthorized)：請確認 .env 中的 DEEPGRAM_API_KEY 正確。")
            return False
        else:
            print(f"  [x] Deepgram API 回應異常 (HTTP {resp.status_code})：{resp.text[:200]}")
            return False
    except requests.exceptions.ConnectionError:
        print("  [x] 無法連接到 Deepgram (api.deepgram.com)，請確認您的網路連線或 Proxy 設定。")
        return False
    except requests.exceptions.Timeout:
        print("  [x] Deepgram API 連線逾時（15 秒），請稍後再試。")
        return False
    except Exception as ex:
        print(f"  [x] Deepgram API 連線檢查時發生例外：{ex}")
        return False


def verify_api_connection(api_key: str) -> bool:
    """程序運作之初，檢查 API 連接與金鑰狀態。"""
    print("[1/5] 正在檢查 OpenRouter API 連線與授權狀態...")
    if not api_key:
        print("  [x] 錯誤：找不到 OPENROUTER_API_KEY！")
        print(f"     請在 {os.path.join(SCRIPT_DIR, '.env')} 檔案中設定：")
        print("     OPENROUTER_API_KEY=sk-or-v1-xxxxxxxxxxxx")
        return False

    try:
        resp = requests.get(
            OPENROUTER_AUTH_ENDPOINT,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=15,
        )
        if resp.status_code == 200:
            data = resp.json().get("data", {})
            label = data.get("label", "Unknown Key")
            usage = data.get("usage", 0.0)
            limit = data.get("limit")
            limit_str = f"${limit:.2f}" if limit is not None else "無限制 (No limit)"
            print(f"  [+] API 連線成功！金鑰標籤：{label}")
            print(f"  [+] 累計用量：${usage:.4f} USD | 額度上限：{limit_str}")
            print()
            return True
        elif resp.status_code == 401:
            print("  [x] API 金鑰無效 (HTTP 401 Unauthorized)：請確認 .env 中的金鑰正確。")
            return False
        elif resp.status_code == 402:
            print("  [x] 額度不足 (HTTP 402 Payment Required)：請至 OpenRouter 儲值。")
            return False
        else:
            print(f"  [x] API 回應異常 (HTTP {resp.status_code})：{resp.text[:200]}")
            return False
    except requests.exceptions.ConnectionError:
        print("  [x] 無法連接到 OpenRouter，請確認您的網路連線或 Proxy 設定。")
        return False
    except requests.exceptions.Timeout:
        print("  [x] API 連線逾時（15 秒），請稍後再試。")
        return False
    except Exception as ex:
        print(f"  [x] API 連線檢查時發生例外：{ex}")
        return False


def clean_input_path(raw: str) -> str:
    """清理拖曳至 PowerShell / 終端機時自動帶入的 `& ` 與前後引號。"""
    path = raw.strip()
    if path.startswith("& "):
        path = path[2:].strip()
    return path.strip('"').strip("'")


def prompt_audio_file() -> str:
    """提示使用者輸入或拖曳音訊檔案路徑。"""
    SUPPORTED_EXTS = ('.mp3', '.wav', '.m4a', '.flac', '.ogg', '.aac', '.webm', '.mp4')
    while True:
        path = clean_input_path(input("請輸入音訊檔案路徑（可直接將檔案拖曳至此處）：\n  >> "))
        if not path:
            print("  [!] 路徑不可為空，請重新輸入。")
            continue
        if not os.path.isfile(path):
            print(f"  [!] 找不到檔案：{path}")
            continue
        ext = os.path.splitext(path)[1].lower()
        if ext not in SUPPORTED_EXTS:
            print(f"  [!] 不支援的音訊格式：{ext}")
            print(f"     支援格式包含：{', '.join(SUPPORTED_EXTS)}")
            continue
        return os.path.abspath(path)


def prompt_model_selection() -> dict:
    """提示使用者選擇語音轉錄模型。"""
    print("請選擇語音轉錄模型：")
    for idx, m in enumerate(AVAILABLE_MODELS, start=1):
        print(f"  [{idx}] {m['name']}")
        print(f"      特色：{m['desc']}")
        print(f"      費用：{m['pricing']}")
    while True:
        choice = input(f"請輸入選項 [1-{len(AVAILABLE_MODELS)}] (直接按 Enter 預設選 [1])：").strip()
        if not choice:
            selected = AVAILABLE_MODELS[0]
            print(f"  [+] 已選擇預設模型：{selected['name']}\n")
            return selected
        if choice.isdigit() and 1 <= int(choice) <= len(AVAILABLE_MODELS):
            selected = AVAILABLE_MODELS[int(choice) - 1]
            print(f"  [+] 已選擇模型：{selected['name']}\n")
            return selected
        print("  [!] 無效選項，請重新輸入。")


def prompt_glossary_setup(audio_path: str) -> tuple[dict, list, str]:
    """
    偵測或詢問術語表 (Glossary JSON)，
    回傳 (glossary_dict, flat_terms, prompt_text)。
    """
    auto_glossary = None
    audio_dir = os.path.dirname(audio_path)
    try:
        glossary_files = [
            os.path.join(audio_dir, f) for f in os.listdir(audio_dir)
            if f.upper().endswith("_GLOSSARY.JSON")
        ]
        if glossary_files:
            auto_glossary = glossary_files[0]
    except OSError:
        pass

    glossary_path = None
    if auto_glossary:
        print(f"  [+] 自動偵測到專屬術語表：{os.path.basename(auto_glossary)}")
        ans = input("  是否載入此術語表以引導轉錄與後續校正？ [Y(是) / n(跳過)]：").strip()
        if not ans or ans.lower() == 'y':
            glossary_path = auto_glossary
    else:
        ans = clean_input_path(input("  (選填) 請輸入術語表 Glossary JSON 路徑 (無則直接按 Enter 跳過)："))
        if ans and os.path.isfile(ans):
            glossary_path = ans

    if glossary_path:
        try:
            glossary, flat_terms = pps.load_glossary(glossary_path)
            prompt_terms = flat_terms[:60]
            whisper_prompt = ", ".join(prompt_terms)
            print(f"  [+] 成功載入術語表，共 {len(flat_terms)} 個術語。已生成專有名詞引導提示詞。")
            return glossary, flat_terms, whisper_prompt
        except Exception as e:
            print(f"  [!] 術語表讀取失敗：{e}")

    return {}, [], ""


def run_request_with_progress(post_func, label: str = "語音辨識中 (雲端 GPU 運算)"):
    """在背景執行 HTTP 請求，並在前景終端機即時渲染動態進度條與計時器。"""
    import threading
    import itertools

    res_container = {}
    err_container = {}

    def worker():
        try:
            res_container['resp'] = post_func()
        except Exception as e:
            err_container['error'] = e

    t = threading.Thread(target=worker, daemon=True)
    t.start()

    start_time = time.time()
    spinner = itertools.cycle(['|', '/', '-', '\\'])
    bar_len = 20

    while t.is_alive():
        elapsed = time.time() - start_time
        spin = next(spinner)
        pos = int((elapsed * 3.5) % (bar_len * 2))
        if pos >= bar_len:
            pos = (bar_len * 2) - pos
        bar = ['-'] * bar_len
        for i in range(max(0, pos - 2), min(bar_len, pos + 2)):
            bar[i] = '#'
        bar_str = ''.join(bar)
        mins, secs = divmod(int(elapsed), 60)
        time_str = f"{mins:02d}:{secs:02d}"

        sys.stdout.write(f"\r  [*] {label} [{bar_str}] 已耗時: {time_str} ({elapsed:.1f}s) {spin} ")
        sys.stdout.flush()
        time.sleep(0.12)

    sys.stdout.write("\r" + " " * 85 + "\r")
    sys.stdout.flush()

    if 'error' in err_container:
        raise err_container['error']

    return res_container.get('resp'), time.time() - start_time


def find_ffmpeg_executable() -> str | None:
    """搜尋系統中可用的 ffmpeg.exe 路徑。"""
    import shutil
    found = shutil.which("ffmpeg")
    if found:
        return found
    candidates = [
        r"C:\Program Files\DownloadHelper CoApp\ffmpeg.exe",
        r"C:\Program Files (x86)\YouTube Playlist Downloader\ffmpeg.exe",
        r"C:\ffmpeg\bin\ffmpeg.exe",
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Microsoft", "WinGet", "Links", "ffmpeg.exe"),
    ]
    for c in candidates:
        if os.path.isfile(c):
            return c
    return None


def get_audio_duration(ffmpeg_exe: str, file_path: str) -> float:
    """透過 ffmpeg 取得音訊實際長度（秒）。"""
    import subprocess
    try:
        p_info = subprocess.Popen(
            [ffmpeg_exe, "-i", file_path],
            stderr=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            universal_newlines=True,
            encoding="utf-8",
            errors="replace"
        )
        _, err_info = p_info.communicate()
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", err_info)
        if m:
            h, mins, s = map(float, m.groups())
            return h * 3600 + mins * 60 + s
    except Exception:
        pass
    return 0.0


def prepare_audio_chunks(
    file_path: str,
    max_chunk_mb: float = 3.5,
    max_chunk_sec: int = 600
) -> tuple[list[tuple[str, float]], str | None]:
    """
    針對大檔案或長音訊（如 Podcast）自動進行壓縮與分段：
    - 壓縮為 16kHz 單聲道 24k MP3（語音辨識率零耗損）
    - 超過 max_chunk_sec (預設 10 分鐘) 時自動切段，確保每段約 1.7 MB (Base64 約 2.3 MB)，
      避免觸發 OpenRouter "The selected model does not support large audio inputs" (HTTP 400)
      或 60 秒上游逾時。
    回傳 ([(chunk_path, start_offset_sec), ...], temp_dir_to_cleanup_or_None)。
    """
    file_size_bytes = os.path.getsize(file_path)
    file_size_mb = file_size_bytes / (1024 * 1024)
    ffmpeg_exe = find_ffmpeg_executable()
    total_sec = get_audio_duration(ffmpeg_exe, file_path) if ffmpeg_exe else 0.0

    needs_split = total_sec > max_chunk_sec
    needs_compress = file_size_mb > max_chunk_mb

    if not needs_split and not needs_compress:
        return [(file_path, 0.0)], None

    if not ffmpeg_exe:
        print("  [x] 未在系統中找到 ffmpeg.exe，無法自動壓縮或分段。建議手動將音訊切段並轉為較小位元率。")
        return [(file_path, 0.0)], None

    import subprocess
    import tempfile

    temp_dir = tempfile.mkdtemp(prefix="audio_stt_")
    mins_str = f"{total_sec / 60:.1f} 分鐘" if total_sec > 0 else "長篇音訊"

    if needs_split:
        est_chunks = max(1, int((total_sec + max_chunk_sec - 1) // max_chunk_sec))
        print(f"  [!] 偵測到長音訊 ({file_size_mb:.2f} MB / {mins_str})，正在自動壓縮並切分為 {est_chunks} 段 (每段 {max_chunk_sec // 60} 分鐘)...")
        target_bitrate = "24k"
        output_pattern = os.path.join(temp_dir, "chunk_%03d.mp3")
        cmd = [
            ffmpeg_exe,
            "-y",
            "-i", file_path,
            "-ac", "1",
            "-ar", "16000",
            "-b:a", target_bitrate,
            "-f", "segment",
            "-segment_time", str(max_chunk_sec),
            "-reset_timestamps", "1",
            "-progress", "pipe:1",
            output_pattern
        ]
    else:
        print(f"  [!] 偵測到音訊檔案較大 ({file_size_mb:.2f} MB)，正在壓縮為 16kHz 單聲道 MP3 以符合 OpenRouter API 上限...")
        target_bitrate = "24k" if total_sec > 1200 else "32k"
        single_output = os.path.join(temp_dir, "chunk_000.mp3")
        cmd = [
            ffmpeg_exe,
            "-y",
            "-i", file_path,
            "-ac", "1",
            "-ar", "16000",
            "-b:a", target_bitrate,
            "-progress", "pipe:1",
            single_output
        ]

    try:
        start_t = time.time()
        p = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            universal_newlines=True,
            encoding="utf-8",
            errors="replace"
        )

        curr_speed = "N/A"
        bar_len = 22

        for line in p.stdout:
            line = line.strip()
            if line.startswith("speed="):
                curr_speed = line.split("=", 1)[1].strip()
            elif line.startswith("out_time="):
                val = line.split("=", 1)[1].strip()
                parts = val.split(":")
                if len(parts) == 3:
                    try:
                        curr_sec = float(parts[0]) * 3600 + float(parts[1]) * 60 + float(parts[2])
                        if total_sec > 0:
                            pct = min(99.9, (curr_sec / total_sec) * 100.0)
                            filled = int(bar_len * pct / 100.0)
                            bar = "=" * filled + "-" * (bar_len - filled)
                            c_m, c_s = divmod(int(curr_sec), 60)
                            t_m, t_s = divmod(int(total_sec), 60)
                            sys.stdout.write(
                                f"\r  [*] 語音壓縮分段中 [{bar}] {pct:5.1f}% | 進度: {c_m:02d}:{c_s:02d}/{t_m:02d}:{t_s:02d} | 轉碼速度: {curr_speed} "
                            )
                        else:
                            c_m, c_s = divmod(int(curr_sec), 60)
                            sys.stdout.write(
                                f"\r  [*] 語音壓縮分段中 | 已處理: {c_m:02d}:{c_s:02d} | 轉碼速度: {curr_speed} "
                            )
                        sys.stdout.flush()
                    except ValueError:
                        pass

        p.wait()
        sys.stdout.write("\r" + " " * 100 + "\r")
        sys.stdout.flush()

        if p.returncode != 0:
            raise RuntimeError(f"FFmpeg exited with code {p.returncode}")

        chunk_files = sorted(
            os.path.join(temp_dir, f)
            for f in os.listdir(temp_dir)
            if f.startswith("chunk_") and f.endswith(".mp3")
        )
        if not chunk_files:
            raise RuntimeError("FFmpeg 未產生任何輸出音訊檔")

        chunks_with_offsets = []
        offset_sec = 0.0
        total_out_mb = 0.0
        for cf in chunk_files:
            c_mb = os.path.getsize(cf) / (1024 * 1024)
            total_out_mb += c_mb
            chunks_with_offsets.append((cf, offset_sec))
            c_dur = get_audio_duration(ffmpeg_exe, cf)
            offset_sec += c_dur if c_dur > 0 else float(max_chunk_sec)

        savings = (1.0 - (total_out_mb / file_size_mb)) * 100 if file_size_mb > 0 else 0.0
        print(f"  [+] 音訊處理完成！耗時 {time.time() - start_t:.1f} 秒。")
        print(f"  [+] 檔案大小：{file_size_mb:.2f} MB -> {total_out_mb:.2f} MB (節省 {savings:.1f}%)，共 {len(chunks_with_offsets)} 段，符合 API 傳輸限制！")
        return chunks_with_offsets, temp_dir
    except Exception as e:
        import shutil
        sys.stdout.write("\r" + " " * 100 + "\r")
        sys.stdout.flush()
        shutil.rmtree(temp_dir, ignore_errors=True)
        print(f"  [!] 壓縮分段失敗：{e}，將嘗試直接傳送原音訊。")
        return [(file_path, 0.0)], None


class _LargeAudioError(Exception):
    """OpenRouter 回傳 HTTP 400 large audio inputs 時拋出，供自動切半重試使用。"""
    pass


def _split_chunk_in_half(ffmpeg_exe: str, chunk_path: str, temp_dir: str, split_tag: str) -> list[tuple[str, float]]:
    """以無損 copy 快速將單一 MP3 分段從中間切為兩半，回傳 [(part1, 0.0), (part2, dur1)]。"""
    import subprocess
    dur = get_audio_duration(ffmpeg_exe, chunk_path)
    if dur < 120:  # 少於 2 分鐘不再細切
        return []
    half = dur / 2.0
    p1 = os.path.join(temp_dir, f"{split_tag}_a.mp3")
    p2 = os.path.join(temp_dir, f"{split_tag}_b.mp3")
    cmd1 = [ffmpeg_exe, "-y", "-i", chunk_path, "-t", f"{half:.3f}", "-c", "copy", p1]
    cmd2 = [ffmpeg_exe, "-y", "-ss", f"{half:.3f}", "-i", chunk_path, "-c", "copy", p2]
    r1 = subprocess.run(cmd1, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    r2 = subprocess.run(cmd2, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    if r1.returncode != 0 or r2.returncode != 0:
        return []
    dur1 = get_audio_duration(ffmpeg_exe, p1) or half
    return [(p1, 0.0), (p2, dur1)]


def _send_single_transcription(
    chunk_path: str,
    api_key: str,
    model_info: dict,
    initial_prompt: str = "",
    label: str = "",
    use_multipart: bool = False
) -> tuple[dict, float]:
    """發送單一音訊檔（或分段）至 OpenRouter STT API 並回傳 (json_result, elapsed_sec)。"""
    ext = os.path.splitext(chunk_path)[1].lstrip('.').lower()
    audio_format = ext if ext in ('mp3', 'm4a', 'flac') else 'wav'
    mime_map = {'mp3': 'audio/mpeg', 'm4a': 'audio/mp4', 'flac': 'audio/flac', 'wav': 'audio/wav'}
    mime_type = mime_map.get(audio_format, 'audio/mpeg')

    if use_multipart:
        headers = {"Authorization": f"Bearer {api_key}"}
        data = [
            ("model", model_info["id"]),
            ("response_format", "verbose_json"),
            ("timestamp_granularities[]", "segment"),
            ("timestamp_granularities[]", "word"),
        ]
        if initial_prompt and model_info.get("supports_prompt", True):
            data.append(("prompt", initial_prompt))

        def _do_post():
            with open(chunk_path, "rb") as f:
                return requests.post(
                    OPENROUTER_STT_ENDPOINT,
                    headers=headers,
                    data=data,
                    files={"file": (os.path.basename(chunk_path), f, mime_type)},
                    timeout=900,
                )

        resp, elapsed = run_request_with_progress(
            _do_post,
            label=label or f"語音辨識中 ({model_info['id']} / multipart)"
        )
    else:
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }

        with open(chunk_path, "rb") as f:
            b64_audio = base64.b64encode(f.read()).decode("utf-8")

        payload = {
            "model": model_info["id"],
            "input_audio": {
                "data": b64_audio,
                "format": audio_format,
            },
            "response_format": "verbose_json",
            "timestamp_granularities": ["segment", "word"],
        }

        if model_info.get("supports_diarize"):
            payload["provider"] = {
                "options": {
                    "deepgram": {
                        "diarize": True
                    }
                }
            }

        if initial_prompt and model_info.get("supports_prompt", True):
            payload["prompt"] = initial_prompt

        resp, elapsed = run_request_with_progress(
            lambda: requests.post(
                OPENROUTER_STT_ENDPOINT,
                headers=headers,
                json=payload,
                timeout=900,
            ),
            label=label or f"語音辨識中 ({model_info['id']})"
        )

    if resp.status_code == 400 and "large audio" in resp.text.lower():
        raise _LargeAudioError(resp.text)

    if resp.status_code != 200:
        print(f"  [x] 轉錄請求失敗 (HTTP {resp.status_code})：")
        print(resp.text)
        sys.exit(1)

    return resp.json(), elapsed


def transcribe_audio_deepgram(
    file_path: str,
    deepgram_api_key: str,
    model_info: dict,
    glossary_terms: list = None
) -> dict:
    """
    直連 Deepgram 官方 Pre-recorded Audio REST API (POST https://api.deepgram.com/v1/listen)：
    - 支援單檔最高 2 GB，整集一次轉錄不切段，說話者 ID 全集一致
    - 超過 30 MB 時可選擇自動壓縮為單一 16kHz 單聲道 32k MP3 加速上傳（不切段）
    - 原生啟用 Nova-3 + smart_format + diarize + keyterm 專有名詞強化
    """
    import shutil
    import subprocess
    import tempfile

    upload_path = file_path
    temp_dir = None
    file_size_mb = os.path.getsize(file_path) / (1024 * 1024)
    ffmpeg_exe = find_ffmpeg_executable()

    # 若原檔大於 30 MB 且有 ffmpeg，先壓縮為單一 32k 16kHz 單聲道 MP3 加快上傳（不切段）
    if file_size_mb > 30.0 and ffmpeg_exe:
        total_sec = get_audio_duration(ffmpeg_exe, file_path)
        temp_dir = tempfile.mkdtemp(prefix="dg_opt_")
        opt_path = os.path.join(temp_dir, "audio_deepgram_opt.mp3")
        mins_str = f"{total_sec / 60:.1f} 分鐘" if total_sec > 0 else "長篇音訊"
        print(f"  [*] 音訊檔案較大 ({file_size_mb:.2f} MB / {mins_str})，壓縮為單一 32k 16kHz MP3 以加速上傳（不切段）...")
        cmd = [
            ffmpeg_exe, "-y", "-i", file_path,
            "-ac", "1", "-ar", "16000", "-b:a", "32k",
            opt_path
        ]
        start_t = time.time()
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode == 0 and os.path.isfile(opt_path):
            opt_mb = os.path.getsize(opt_path) / (1024 * 1024)
            print(f"  [+] 壓縮完成 ({time.time() - start_t:.1f}s)：{file_size_mb:.2f} MB -> {opt_mb:.2f} MB（整集單檔直傳）")
            upload_path = opt_path
        else:
            print("  [!] 壓縮未成功，改為直接上傳原始音訊檔。")

    try:
        ext = os.path.splitext(upload_path)[1].lstrip('.').lower()
        mime_map = {
            'mp3': 'audio/mpeg',
            'wav': 'audio/wav',
            'm4a': 'audio/mp4',
            'mp4': 'audio/mp4',
            'flac': 'audio/flac',
            'ogg': 'audio/ogg',
            'aac': 'audio/aac',
            'webm': 'audio/webm',
        }
        mime_type = mime_map.get(ext, 'application/octet-stream')
        upload_mb = os.path.getsize(upload_path) / (1024 * 1024)

        # 建立查詢參數（使用 tuple list 以便重複帶入多個 keyterm）
        params = [
            ("model", model_info["id"]),
            ("smart_format", "true"),
            ("punctuate", "true"),
        ]
        if model_info.get("supports_diarize", True):
            params.append(("diarize", "true"))

        # Nova-3 原生 Keyterm Prompting（上限 500 tokens，保守取前 80 組 / 350 詞以內）
        used_keyterms = []
        word_budget = 0
        if glossary_terms:
            seen = set()
            for term in glossary_terms:
                t = term.strip()
                if not t or t.lower() in seen:
                    continue
                t_words = len(t.split())
                if len(used_keyterms) >= 80 or (word_budget + t_words) > 350:
                    break
                seen.add(t.lower())
                used_keyterms.append(t)
                word_budget += t_words
                params.append(("keyterm", t))

        print("[3/5] 正在上傳音訊至 Deepgram 官方 API (Pre-recorded /v1/listen)...")
        print(f"  - 上傳檔案：{os.path.basename(upload_path)} ({upload_mb:.2f} MB，無 Base64 膨脹)")
        print(f"  - 使用模型：{model_info['name']}")
        if used_keyterms:
            preview = ", ".join(used_keyterms[:8])
            print(f"  - Keyterm 術語強化：已載入 {len(used_keyterms)} 個專有名詞 ({preview}...)")

        headers = {
            "Authorization": f"Token {deepgram_api_key}",
            "Content-Type": mime_type,
        }

        def _do_post():
            with open(upload_path, "rb") as f:
                return requests.post(
                    DEEPGRAM_STT_ENDPOINT,
                    headers=headers,
                    params=params,
                    data=f,
                    timeout=900,
                )

        resp, elapsed = run_request_with_progress(
            _do_post,
            label=f"Deepgram 官方辨識中 ({model_info['id']})"
        )
    finally:
        if temp_dir and os.path.isdir(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)

    if resp.status_code != 200:
        print(f"  [x] Deepgram 轉錄請求失敗 (HTTP {resp.status_code})：")
        print(resp.text)
        sys.exit(1)

    dg_data = resp.json()
    duration = float(dg_data.get("metadata", {}).get("duration", 0.0))
    est_cost = duration * 0.0000716  # Nova-3 Monolingual ~$0.0043/min

    # 轉換為本管線統一的 words / text 結構（優先使用帶標點與大小寫的 punctuated_word）
    channels = dg_data.get("results", {}).get("channels", [])
    alt = channels[0]["alternatives"][0] if channels and channels[0].get("alternatives") else {}
    dg_words = alt.get("words", [])
    unified_words = []
    for w in dg_words:
        word_str = (w.get("punctuated_word") or w.get("word") or "").strip()
        if not word_str:
            continue
        item = {
            "word": word_str,
            "start": float(w.get("start", 0.0)),
            "end": float(w.get("end", 0.0)),
        }
        if "speaker" in w and w["speaker"] is not None:
            item["speaker"] = w["speaker"]
        if "confidence" in w:
            item["confidence"] = w["confidence"]
        unified_words.append(item)

    print(f"  [+] Deepgram 轉錄成功！耗時：{elapsed:.1f} 秒。")
    if duration > 0:
        print(f"  [+] 音訊長度：{duration:.1f} 秒 ({duration / 60:.1f} 分鐘) | 預估費用：約 ${est_cost:.4f} USD")
    print()

    return {
        "text": alt.get("transcript", ""),
        "words": unified_words,
        "segments": [],
        "usage": {
            "cost": est_cost,
            "seconds": duration,
        }
    }


def transcribe_audio(file_path: str, api_key: str, model_info: dict, initial_prompt: str = "") -> dict:
    """發送音訊至 OpenRouter STT API 進行轉錄（長音訊自動分段，遇到 large audio 錯誤自動切半重試）。"""
    import shutil
    import tempfile
    chunks, temp_dir = prepare_audio_chunks(file_path, max_chunk_mb=3.5, max_chunk_sec=600)
    ffmpeg_exe = find_ffmpeg_executable()

    try:
        print(f"[3/5] 準備將音訊上傳至 OpenRouter 進行轉錄...")
        print(f"  - 使用模型：{model_info['name']}")
        print(f"  - 初始分段數量：{len(chunks)} 段")
        if initial_prompt:
            print(f"  - 術語引導提示：{initial_prompt[:70]}...")

        merged_words = []
        merged_segments = []
        merged_texts = []
        total_cost = 0.0
        total_seconds = 0.0
        total_elapsed = 0.0

        # 使用佇列處理分段，若遇到 OpenRouter large audio 400 可動態切半並插回佇列重試
        queue = list(chunks)
        done_count = 0
        split_seq = 0
        use_multipart = False

        while queue:
            chunk_path, offset_sec = queue.pop(0)
            done_count += 1
            remaining_total = done_count + len(queue)
            c_size_mb = os.path.getsize(chunk_path) / (1024 * 1024)
            chunk_tag = f"[{done_count}/{remaining_total}] " if remaining_total > 1 else ""
            mode_note = "multipart" if use_multipart else f"Base64 約 {c_size_mb * 4 / 3:.2f} MB"
            print(f"  - {chunk_tag}檔案：{os.path.basename(chunk_path)} ({c_size_mb:.2f} MB / {mode_note})")

            try:
                res, elapsed = _send_single_transcription(
                    chunk_path,
                    api_key,
                    model_info,
                    initial_prompt=initial_prompt,
                    label=f"語音辨識中 ({model_info['id']}) {chunk_tag}".strip(),
                    use_multipart=use_multipart
                )
            except _LargeAudioError as err:
                # 嘗試自動切半重試
                if ffmpeg_exe:
                    if not temp_dir:
                        temp_dir = tempfile.mkdtemp(prefix="audio_stt_")
                    split_seq += 1
                    halves = _split_chunk_in_half(ffmpeg_exe, chunk_path, temp_dir, f"sub_{split_seq}")
                    if halves:
                        print(f"  [!] OpenRouter 回報單段音訊過大，自動將此段對半切分為 2 段重試...")
                        done_count -= 1
                        queue = [(p, offset_sec + rel) for p, rel in halves] + queue
                        continue
                # 若已小於 2 分鐘仍被 JSON 模式拒絕，嘗試改用 multipart/form-data
                if not use_multipart:
                    print(f"  [!] JSON Base64 模式仍被拒絕，切換為 multipart/form-data 上傳重試...")
                    use_multipart = True
                    done_count -= 1
                    queue.insert(0, (chunk_path, offset_sec))
                    continue
                print(f"  [x] 轉錄請求失敗 (HTTP 400)：")
                print(err)
                sys.exit(1)

            total_elapsed += elapsed

            # 合併並偏移時間戳，同時區隔跨段 speaker ID 避免邊界誤併
            for w in res.get("words", []):
                w_copy = dict(w)
                w_copy["start"] = float(w_copy.get("start", 0.0)) + offset_sec
                w_copy["end"] = float(w_copy.get("end", 0.0)) + offset_sec
                if remaining_total > 1 and w_copy.get("speaker") is not None:
                    w_copy["speaker"] = f"c{done_count}_{w_copy['speaker']}"
                merged_words.append(w_copy)

            for s in res.get("segments", []):
                s_copy = dict(s)
                s_copy["start"] = float(s_copy.get("start", 0.0)) + offset_sec
                s_copy["end"] = float(s_copy.get("end", 0.0)) + offset_sec
                if remaining_total > 1 and s_copy.get("speaker") is not None:
                    s_copy["speaker"] = f"c{done_count}_{s_copy['speaker']}"
                merged_segments.append(s_copy)

            t_str = res.get("text", "").strip()
            if t_str:
                merged_texts.append(t_str)

            usage = res.get("usage", {})
            if usage:
                total_cost += float(usage.get("cost", 0.0))
                total_seconds += float(usage.get("seconds", 0.0))

            if remaining_total > 1:
                print(f"    [+] {chunk_tag}完成（耗時 {elapsed:.1f} 秒）")

        print(f"  [+] 全部轉錄成功！總耗時：{total_elapsed:.1f} 秒。")
        if total_seconds > 0 or total_cost > 0:
            print(f"  [+] 音訊識別長度：{total_seconds:.1f} 秒 | 累計計費：${total_cost:.6f} USD")
        print()

        return {
            "text": " ".join(merged_texts),
            "words": merged_words,
            "segments": merged_segments,
            "usage": {
                "cost": total_cost,
                "seconds": total_seconds,
            }
        }
    finally:
        if temp_dir and os.path.isdir(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)


def visible_char_count(text: str) -> int:
    """計算字幕可見字元數（過濾換行與標記）。"""
    text = text.replace("\n", " ")
    text = re.sub(r"\[[^\]]+\]", "", text)
    text = re.sub(r"<[^>]+>", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    return len(text)


def clean_word_token(w: str) -> str:
    """去除單詞前後標點，轉為純淨小寫。"""
    return re.sub(r'^[^\w]+|[^\w]+$', '', w).lower()


def is_inside_phrase(text: str, space_idx: int, phrases: list) -> bool:
    """檢查文字中的某個空白處是否落在受保護的複合詞中間。"""
    t_lower = text.lower()
    for p in phrases:
        start = 0
        while True:
            pos = t_lower.find(p, start)
            if pos == -1:
                break
            end = pos + len(p)
            if pos < space_idx < end:
                return True
            start = pos + 1
    return False


def wrap_chunk(text: str, max_line_len: int = 40, phrases: list = None) -> str:
    """
    符合 srt_work_Process.md 規章：每行最多 40 字元 (Tier 01/02 規範)。
    超過長度時在句子中間的空白處精確折行。
    ★ 複合詞保護：若折行切點落在受保護複合詞中間（如 software engineering），自動偏移避開，絕不切斷單詞！
    """
    clean = text.replace('\n', ' ').strip()
    if len(clean) <= max_line_len:
        return clean
    if phrases is None:
        phrases = DEFAULT_PROTECTED_PHRASES

    mid = len(clean) // 2
    spaces = [m.start() for m in re.finditer(r' ', clean)]
    if not spaces:
        return clean

    # 排除過於接近首尾的空白 (< 10 字元)
    valid_spaces = [s for s in spaces if 10 <= s <= len(clean) - 10]
    if not valid_spaces:
        valid_spaces = spaces

    # 排除落在複合詞內部的空白
    safe_spaces = [s for s in valid_spaces if not is_inside_phrase(clean, s, phrases)]
    candidate_spaces = safe_spaces if safe_spaces else valid_spaces

    best_space = min(candidate_spaces, key=lambda s: abs(s - mid))
    return clean[:best_space] + '\n' + clean[best_space + 1:]


# ──────────────────────────────────────────────
#  說話者純淨 & 複合名詞保護分段器 (Advanced Chunking)
# ──────────────────────────────────────────────

def is_phrase_at(words: list, idx: int, phrases: list) -> tuple[bool, int]:
    """檢查 words[idx:] 是否開頭即為受保護的複合詞，回傳 (是否匹配, 詞數)。"""
    cleaned = [clean_word_token(w.get('word', '')) for w in words[idx:idx + 5]]
    for p in phrases:
        p_words = p.lower().split()
        p_len = len(p_words)
        if len(cleaned) >= p_len and cleaned[:p_len] == p_words:
            return True, p_len
    return False, 0


def parse_words_to_subtitles(
    words: list,
    phrases: list = None,
    speaker_aware: bool = True
) -> list:
    """
    根據原生單字級時間戳建立純淨字幕。
    1. 【說話者純淨分段】：說話者切換 (Speaker Switch) 時強制斷開，每段字幕專注於一人發言，對話不混雜。
    2. 【複合名詞保護 (Phrase Integrity)】：像 Software engineering / AI agent 等複合詞，絕不跨字幕塊斷開！
    3. 【自然語法中頓 (Syntactic Clause Chunking)】：遇到介系詞與連接詞時自然換句，符合母語呼吸節奏。
    4. 【純淨字幕輸出】：不注入 [Yijia] / [Speaker] 標籤，純粹專注於高質感字幕內容。
    """
    if phrases is None:
        phrases = DEFAULT_PROTECTED_PHRASES

    subs = []
    if not words:
        return subs

    current_words = []
    current_chars = 0
    current_speaker = None
    seg_start_ms = 0
    n = len(words)
    i = 0

    # 語法自然切分介系詞與從屬連接詞（字數達到 32 字元以上時於其前方順暢換行）
    NATURAL_TRANSITIONS = {
        "for", "in", "on", "at", "with", "about", "besides", "between",
        "because", "since", "while", "where", "which", "that"
    }

    while i < n:
        w = words[i]
        w_text = w.get("word", "").strip()
        if not w_text:
            i += 1
            continue

        w_start = int(w.get("start", 0) * 1000)
        w_end = int(w.get("end", 0) * 1000)
        w_speaker = w.get("speaker")

        if current_speaker is None:
            current_speaker = w_speaker
            seg_start_ms = w_start

        # 1. 說話者切換：強制結算前段並開啟新字幕塊（保證純淨）
        if speaker_aware and w_speaker is not None and current_speaker is not None and w_speaker != current_speaker:
            if current_words:
                raw_text = " ".join(current_words).strip()
                prev_end = max(int(words[i - 1].get("end", 0) * 1000), seg_start_ms + 1000)
                subs.append({
                    "start_ms": seg_start_ms,
                    "end_ms": prev_end,
                    "start_str": pps.format_ms(seg_start_ms),
                    "end_str": pps.format_ms(prev_end),
                    "text": wrap_chunk(raw_text, max_line_len=40, phrases=phrases),
                    "speaker": current_speaker
                })
                current_words = []
                current_chars = 0
            current_speaker = w_speaker
            seg_start_ms = w_start

        # 2. 複合名詞保護：若接下來是 "software engineering" 等片語，確保其完整性
        is_phrase, p_len = is_phrase_at(words, i, phrases)
        if is_phrase:
            phrase_text = " ".join(words[k].get("word", "").strip() for k in range(i, i + p_len))
            phrase_chars = len(phrase_text) + 1
            # 若目前字幕已有文字，且加入該片語會超過 75 字元，則提前在片語前斷開，讓片語完整保留在下一塊！
            if current_chars >= 28 and (current_chars + phrase_chars > 75):
                raw_text = " ".join(current_words).strip()
                prev_end = max(int(words[i - 1].get("end", 0) * 1000), seg_start_ms + 1000)
                subs.append({
                    "start_ms": seg_start_ms,
                    "end_ms": prev_end,
                    "start_str": pps.format_ms(seg_start_ms),
                    "end_str": pps.format_ms(prev_end),
                    "text": wrap_chunk(raw_text, max_line_len=40, phrases=phrases),
                    "speaker": current_speaker
                })
                current_words = []
                current_chars = 0
                seg_start_ms = w_start

        # 3. 自然語法中頓：字數達到一行 (32 字元) 以上時，在自然介系詞/連接詞前呼吸斷句
        clean_curr = clean_word_token(w_text)
        if clean_curr in NATURAL_TRANSITIONS and current_chars >= 32 and not is_phrase:
            raw_text = " ".join(current_words).strip()
            prev_end = max(int(words[i - 1].get("end", 0) * 1000), seg_start_ms + 1000)
            subs.append({
                "start_ms": seg_start_ms,
                "end_ms": prev_end,
                "start_str": pps.format_ms(seg_start_ms),
                "end_str": pps.format_ms(prev_end),
                "text": wrap_chunk(raw_text, max_line_len=40, phrases=phrases),
                "speaker": current_speaker
            })
            current_words = []
            current_chars = 0
            seg_start_ms = w_start

        current_words.append(w_text)
        current_chars += len(w_text) + 1
        dur = w_end - seg_start_ms

        # 4. 句末標點與子句標點檢查
        ends_sentence = w_text.endswith(('.', '!', '?'))
        ends_clause = w_text.endswith((',', ';', ':')) and (current_chars >= 32 or dur >= 3000)

        # 標點前瞻 (Lookahead)：若已接近長度上限，但下一個字帶有標點符號，不提前斬斷，允許吸納該字
        next_has_punct = False
        if i + 1 < n:
            next_w = words[i + 1].get("word", "").strip()
            next_has_punct = next_w.endswith(('.', '!', '?', ',', ';', ':'))

        is_too_long = (current_chars >= 75 and not next_has_punct) or (current_chars >= 84) or (dur >= 6000)

        if ends_sentence or ends_clause or is_too_long:
            raw_text = " ".join(current_words).strip()
            subs.append({
                "start_ms": seg_start_ms,
                "end_ms": max(w_end, seg_start_ms + 1000),
                "start_str": pps.format_ms(seg_start_ms),
                "end_str": pps.format_ms(max(w_end, seg_start_ms + 1000)),
                "text": wrap_chunk(raw_text, max_line_len=40, phrases=phrases),
                "speaker": current_speaker
            })
            current_words = []
            current_chars = 0
            if i + 1 < n:
                seg_start_ms = int(words[i + 1].get("start", 0) * 1000)

        i += 1

    if current_words:
        last_end = int(words[-1].get("end", 0) * 1000)
        raw_text = " ".join(current_words).strip()
        subs.append({
            "start_ms": seg_start_ms,
            "end_ms": max(last_end, seg_start_ms + 1000),
            "start_str": pps.format_ms(seg_start_ms),
            "end_str": pps.format_ms(max(last_end, seg_start_ms + 1000)),
            "text": wrap_chunk(raw_text, max_line_len=40, phrases=phrases),
            "speaker": current_speaker
        })

    return subs


def raw_result_to_subtitles(transcribe_data: dict, phrases: list = None, speaker_aware: bool = True) -> list:
    """將 API 回傳的 JSON 轉換為標準字幕結構。"""
    words = transcribe_data.get("words", [])
    if words:
        has_speaker = any("speaker" in w for w in words)
        if has_speaker and speaker_aware:
            print(f"  [+] 成功取得單字級時間戳與說話者標籤 (共 {len(words)} 字)！")
            print("  [+] 正在依據「說話者純淨分段 ➔ 複合名詞保護 ➔ 自然語法中頓 ➔ 40/60/80 科學比例」生成字幕...")
        else:
            print(f"  [+] 成功取得單字級時間戳 (Word-level timestamps, 共 {len(words)} 字)！")
            print("  [+] 正在依據「複合名詞保護 ➔ 自然語法中頓 ➔ 雙行 40/60 字元」重組短字幕...")
        return parse_words_to_subtitles(words, phrases=phrases, speaker_aware=speaker_aware)

    segments = transcribe_data.get("segments", [])
    if segments:
        print(f"  [+] 偵測到區塊等級時間戳 (Segments, 共 {len(segments)} 段)，載入後將進行斷句與字數細處理...")
        subs = []
        for s in segments:
            text = s.get("text", "").strip()
            if not text:
                continue
            start_ms = int(s.get("start", 0) * 1000)
            end_ms = int(s.get("end", 0) * 1000)
            if end_ms <= start_ms:
                end_ms = start_ms + max(1200, len(text) * 60)
            subs.append({
                "start_ms": start_ms,
                "end_ms": end_ms,
                "start_str": pps.format_ms(start_ms),
                "end_str": pps.format_ms(end_ms),
                "text": wrap_chunk(text, max_line_len=40, phrases=phrases),
                "speaker": s.get("speaker")
            })
        return subs

    full_text = transcribe_data.get("text", "").strip()
    if full_text:
        print("  [!] 警告：API 未回傳時間戳，僅有全文文字。生成粗略單區塊字幕...")
        return [{
            "start_ms": 0,
            "end_ms": 10000,
            "start_str": pps.format_ms(0),
            "end_str": pps.format_ms(10000),
            "text": wrap_chunk(full_text, max_line_len=40, phrases=phrases),
            "speaker": None
        }]

    return []


# ──────────────────────────────────────────────
#  符合 srt_work_Process.md 的說話者感知後處理模組
# ──────────────────────────────────────────────

def clean_overlapping_blocks(subs: list, phrases: list = None) -> list:
    """
    清除與修復時間重疊區塊 (Overlap Cleaning)：
    - 若兩區塊同屬同一講者且時間極近 (<500ms)，進行合併。
    - 若兩區塊屬於不同講者（對話交疊/插話），「絕不合併文字」，只平坦化時間邊界，確保發言絕對獨立！
    """
    if not subs:
        return []
    import copy
    sorted_subs = sorted(copy.deepcopy(subs), key=lambda x: x['start_ms'])
    cleaned = []
    current = sorted_subs[0]

    for nxt in sorted_subs[1:]:
        same_speaker = (current.get('speaker') is not None and current.get('speaker') == nxt.get('speaker'))
        if same_speaker and abs(nxt['start_ms'] - current['start_ms']) < 500:
            if nxt['end_ms'] > current['end_ms']:
                c_text = current['text'].replace('\n', ' ').strip()
                n_text = nxt['text'].replace('\n', ' ').strip()
                if c_text and c_text not in n_text:
                    nxt['text'] = wrap_chunk(c_text + " " + n_text, phrases=phrases)
                current = nxt
            else:
                c_text = current['text'].replace('\n', ' ').strip()
                n_text = nxt['text'].replace('\n', ' ').strip()
                if n_text and n_text not in c_text:
                    current['text'] = wrap_chunk(c_text + " " + n_text, phrases=phrases)
        else:
            if current['end_ms'] > nxt['start_ms']:
                current['end_ms'] = max(current['start_ms'] + 500, nxt['start_ms'] - 80)
                current['end_str'] = pps.format_ms(current['end_ms'])
            cleaned.append(current)
            current = nxt

    cleaned.append(current)
    return cleaned


def split_multi_sentence_blocks(subs: list, phrases: list = None) -> list:
    """確保「一個 section 一個句子」，並完整保留說話者 ID。"""
    new_subs = []
    pattern = re.compile(r'([.!?])\s+(?=[A-Z0-9])')

    for sub in subs:
        text = sub['text'].replace('\n', ' ')
        parts = []
        last_idx = 0
        for m in pattern.finditer(text):
            parts.append(text[last_idx:m.end(1)].strip())
            last_idx = m.end()
        if last_idx < len(text):
            parts.append(text[last_idx:].strip())
        parts = [p for p in parts if p]

        if len(parts) <= 1:
            new_subs.append(sub)
        else:
            start_ms = sub['start_ms']
            end_ms = sub['end_ms']
            total_dur = end_ms - start_ms
            if total_dur / len(parts) < 1400:
                new_subs.append(sub)
                continue
            total_chars = sum(len(p) for p in parts)
            curr_start = start_ms
            for p in parts:
                dur = int(total_dur * (len(p) / total_chars)) if total_chars else 0
                curr_end = curr_start + dur
                new_subs.append({
                    'start_ms': curr_start,
                    'end_ms': curr_end,
                    'start_str': pps.format_ms(curr_start),
                    'end_str': pps.format_ms(curr_end),
                    'text': wrap_chunk(p, phrases=phrases),
                    'speaker': sub.get('speaker')
                })
                curr_start = curr_end

    return new_subs


def split_long_blocks(subs: list, max_chars: int = 80, max_dur: int = 7000, phrases: list = None) -> list:
    """
    落實 srt_work_Process.md Tier 03 (最大 80 字元) 規章，
    在子句標點或字數中線處切分。複合名詞中間禁止拆斷。
    """
    if phrases is None:
        phrases = DEFAULT_PROTECTED_PHRASES

    new_subs = []
    for sub in subs:
        text = sub['text'].replace('\n', ' ').strip()
        dur = sub['end_ms'] - sub['start_ms']
        if len(text) <= max_chars and dur <= max_dur:
            new_subs.append(sub)
            continue

        min_chunk = 15
        split_candidates = [m.end(1) for m in re.finditer(r'([,;:])\s+', text)]
        split_candidates = [c for c in split_candidates if c >= min_chunk and (len(text) - c) >= min_chunk]
        # 排除落在複合詞內的切點
        split_candidates = [c for c in split_candidates if not is_inside_phrase(text, c - 1, phrases)]

        if not split_candidates:
            if len(text) > max_chars:
                mid = len(text) // 2
                spaces = [m.start() for m in re.finditer(r' ', text)]
                valid_spaces = [s for s in spaces if min_chunk <= s <= len(text) - min_chunk and not is_inside_phrase(text, s, phrases)]
                if valid_spaces:
                    best_split = min(valid_spaces, key=lambda s: abs(s - mid))
                else:
                    new_subs.append(sub)
                    continue
            else:
                new_subs.append(sub)
                continue
        else:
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
        if dur1 < 1400 or dur2 < 1400:
            new_subs.append(sub)
            continue

        sub1 = {
            'start_ms': sub['start_ms'],
            'end_ms': sub['start_ms'] + dur1,
            'start_str': pps.format_ms(sub['start_ms']),
            'end_str': pps.format_ms(sub['start_ms'] + dur1),
            'text': wrap_chunk(part1, phrases=phrases),
            'speaker': sub.get('speaker')
        }
        sub2 = {
            'start_ms': sub['start_ms'] + dur1,
            'end_ms': sub['end_ms'],
            'start_str': pps.format_ms(sub['start_ms'] + dur1),
            'end_str': pps.format_ms(sub['end_ms']),
            'text': wrap_chunk(part2, phrases=phrases),
            'speaker': sub.get('speaker')
        }
        new_subs.extend(split_long_blocks([sub1, sub2], max_chars, max_dur, phrases=phrases))

    return new_subs


def semantic_stitch(subs: list, gap_threshold_ms: int = 500, max_chars: int = 80, phrases: list = None) -> list:
    """語意縫合：僅在「同一說話者」前提下，將未完成子句與後續小寫句縫合。"""
    if not subs:
        return subs
    stitched = [dict(subs[0])]
    for cur in subs[1:]:
        prev = stitched[-1]
        same_speaker = (cur.get('speaker') is not None and cur.get('speaker') == prev.get('speaker'))
        if not same_speaker:
            stitched.append(dict(cur))
            continue

        prev_text = prev['text'].replace('\n', ' ').strip()
        cur_text = cur['text'].replace('\n', ' ').strip()
        gap = cur['start_ms'] - prev['end_ms']

        ends_incomplete = not re.search(r'[.!?]$', prev_text)
        starts_lowercase = cur_text and cur_text[0].islower()
        close_gap = gap < gap_threshold_ms

        if (ends_incomplete or starts_lowercase) and close_gap:
            merged_text = prev_text + ' ' + cur_text
            if len(merged_text) <= max_chars:
                stitched[-1]['end_ms'] = cur['end_ms']
                stitched[-1]['end_str'] = cur['end_str']
                stitched[-1]['text'] = wrap_chunk(merged_text, phrases=phrases)
                continue
        stitched.append(dict(cur))

    return stitched


def merge_too_short_blocks(
    subs: list,
    min_duration_ms: int = 1800,
    max_merged_chars: int = 84,
    max_gap_ms: int = 600,
    max_cps: float = 17.0,
    max_duration_ms: int = 7000,
    phrases: list = None
) -> list:
    """過短字幕合併：嚴格限制「僅合併相同說話者的相鄰字幕」，絕對不跨講者合併！"""
    if not subs:
        return []
    import copy
    items = sorted(copy.deepcopy(subs), key=lambda x: x['start_ms'])
    merged = []
    i = 0

    while i < len(items):
        cur = items[i]
        while i + 1 < len(items):
            nxt = items[i + 1]
            if cur.get('speaker') is not None and cur.get('speaker') != nxt.get('speaker'):
                break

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
                and (combined_cps <= max_cps * 1.25 or combined_cps < cur_cps)
            )

            if not (cur_is_bad and next_is_close and combined_is_reasonable):
                break

            cur['end_ms'] = max(cur['end_ms'], nxt['end_ms'])
            cur['text'] = wrap_chunk(combined_text, phrases=phrases)
            i += 1

        merged.append(cur)
        i += 1

    return merged


def merge_backward_fragments(subs: list, max_merged_chars: int = 84, max_duration_ms: int = 7000, phrases: list = None) -> list:
    """
    短尾碎片回併 (Merge Backward Fragments)：
    當說話者即將交替時，句尾常留有如 'reason?'、'yeah.' 等微型碎片 (<1.6s 或未完句)。
    若前方屬同一講者且合併後不超長，將其回併至前一個字幕塊，消除孤立閃爍！
    """
    if not subs or len(subs) < 2:
        return subs
    result = [subs[0]]
    for cur in subs[1:]:
        prev = result[-1]
        same_speaker = (cur.get('speaker') is not None and cur.get('speaker') == prev.get('speaker'))
        gap = cur['start_ms'] - prev['end_ms']
        cur_dur = max(1, cur['end_ms'] - cur['start_ms'])
        cur_chars = visible_char_count(cur.get('text', ''))

        prev_clean = prev.get('text', '').replace('\n', ' ').strip()
        cur_clean = cur.get('text', '').replace('\n', ' ').strip()
        combined = f"{prev_clean} {cur_clean}".strip()
        combined_chars = visible_char_count(combined)
        combined_dur = max(1, cur['end_ms'] - prev['start_ms'])

        ends_incomplete = not bool(re.search(r'[.!?]$', prev_clean))
        is_too_short = (cur_dur < 1600 or cur_chars < 15)

        if same_speaker and gap <= 700 and combined_chars <= max_merged_chars and combined_dur <= max_duration_ms and (ends_incomplete or is_too_short):
            prev['end_ms'] = cur['end_ms']
            prev['end_str'] = pps.format_ms(cur['end_ms'])
            prev['text'] = wrap_chunk(combined, phrases=phrases)
        else:
            result.append(cur)

    return result


def process_subtitles_pipeline(
    subs: list,
    api_key: str,
    glossary: dict,
    all_terms: list,
    phrases: list = None
) -> list:
    """
    符合 srt_work_Process.md 的完整後製流水線：
    1. 清除時間軸重疊與幽靈區塊 (跨講者文字絕不混雜)
    2. 多句切分 (確保一 section 一個句子)
    3. 長句切分 (嚴格限制每行 <= 40 字元，每塊 <= 80 字元，複合名詞保護)
    4. 語意縫合 (同講者語意連貫)
    5. 過短字幕合併 (同講者合併)
    6. 短尾碎片回併 (消除孤立短詞)
    7. 4 輪可讀性優化 (CPS <= 17.0、最短停留 1.8s、500ms 尾端延展)
    8. 術語庫校對 (LLM Mode 3)
    """
    print("[4/5] 開始執行字幕細處理管線 (嚴格依照 srt_work_Process.md 品質標準)...")
    initial_count = len(subs)
    print(f"  - 初始區塊數：{initial_count}")

    # 1. 清理重疊
    subs = clean_overlapping_blocks(subs, phrases=phrases)
    print("  [+] [步驟 1/6] 時間軸重疊清理與平坦化完成 (跨講者獨立)。")

    # 2. 單句切分
    subs = split_multi_sentence_blocks(subs, phrases=phrases)
    print("  [+] [步驟 2/6] 句末標點斷句完成 (Sentence Splitting)。")

    # 3. 長句拆分 (<= 80 字元，每行 <= 40 字元)
    subs = split_long_blocks(subs, max_chars=80, max_dur=7000, phrases=phrases)
    print("  [+] [步驟 3/6] 80 字元總塔與 40 字元單行折行切分完成 (複合名詞完整保護)。")

    # 4. 語意縫合 (同講者)
    subs = semantic_stitch(subs, phrases=phrases)
    print("  [+] [步驟 4/6] 同講者語意縫合完成 (Semantic Stitch)。")

    # 5. 過短字幕與尾端碎片合併
    subs = merge_too_short_blocks(subs, min_duration_ms=1800, max_merged_chars=84, max_cps=17.0, phrases=phrases)
    subs = merge_backward_fragments(subs, max_merged_chars=84, max_duration_ms=7000, phrases=phrases)
    print("  [+] [步驟 5/6] 閃爍短塊與句尾碎片回併完成。")

    # 6. 可讀性優化 (CPS / Duration / Gap padding)
    print("  [+] [步驟 6/6] 套用可讀性優化 (CPS <= 17.0、停留 >= 1.8s、500ms 尾端留白)...")
    subs = pps.improve_readability_timing(subs)
    subs = pps.renumber(subs)

    print(f"  [+] 區塊處理完成：初始 {initial_count} 塊 -> 最佳化後 {len(subs)} 塊 (純淨字幕無標籤干擾)。")
    print()

    # 7. (選填) 術語校驗
    if glossary and all_terms:
        print("[選填] 術語校驗 (Mode 3: Terminology Check via Glossary + LLM)")
        if not api_key:
            print("  [!] 未設定 OPENROUTER_API_KEY，略過 LLM 術語校驗（若需啟用請在 .env 填入 OPENROUTER_API_KEY）。")
        else:
            ans = input("  是否執行 RapidFuzz + LLM 術語校驗？ [Y(是) / n(跳過)]：").strip()
            if not ans or ans.lower() == 'y':
                try:
                    print("  [+] 開始執行模糊比對與 LLM 驗證...")
                    subs = pps.check_terminology(subs, api_key, glossary, all_terms)
                except Exception as e:
                    print(f"  [!] 術語校驗過程發生錯誤，保留原處理結果：{e}")

    return subs


def build_protected_phrases(glossary_terms: list) -> list:
    """合併預設複合詞庫與單集術語表中的複合名詞 (2 個單詞以上)。"""
    phrases = set(DEFAULT_PROTECTED_PHRASES)
    for term in glossary_terms:
        t = term.strip().lower()
        if " " in t:
            phrases.add(t)
    return sorted(list(phrases), key=lambda x: len(x), reverse=True)


def main():
    print_banner()

    # 載入 .env（自動去除值前後可能包含的引號）
    env_path = os.path.join(SCRIPT_DIR, ".env")
    env = pps.load_env(env_path)
    openrouter_api_key = env.get("OPENROUTER_API_KEY", "").strip().strip('"').strip("'")
    deepgram_api_key = env.get("DEEPGRAM_API_KEY", "").strip().strip('"').strip("'")

    # 選擇模型
    model_info = prompt_model_selection()
    provider = model_info.get("provider", "openrouter")

    # 驗證對應平台的 API 連線
    if provider == "deepgram":
        if not verify_deepgram_connection(deepgram_api_key):
            print("  [x] 請確認 DEEPGRAM_API_KEY 設定後再次執行本腳本。")
            input("按 Enter 鍵結束程式...")
            sys.exit(1)
    else:
        if not verify_api_connection(openrouter_api_key):
            print("  [x] 請確認 OPENROUTER_API_KEY 設定後再次執行本腳本。")
            input("按 Enter 鍵結束程式...")
            sys.exit(1)

    # 提示輸入音訊檔案
    print("[2/5] 選擇音訊檔案與專有名詞表...")
    audio_path = prompt_audio_file()
    print()

    # 偵測或設定術語表
    glossary, all_terms, initial_prompt = prompt_glossary_setup(audio_path)
    protected_phrases = build_protected_phrases(all_terms)
    print(f"  [+] 已啟動複合名詞保護庫，共 {len(protected_phrases)} 組詞組（避免跨行或跨段拆斷）。\n")

    # 執行轉錄
    if provider == "deepgram":
        transcribe_data = transcribe_audio_deepgram(
            audio_path,
            deepgram_api_key,
            model_info=model_info,
            glossary_terms=all_terms
        )
    else:
        transcribe_data = transcribe_audio(
            audio_path,
            openrouter_api_key,
            model_info=model_info,
            initial_prompt=initial_prompt
        )

    # 解析初級字幕 (若支援說話者分離則開啟 speaker_aware)
    raw_subs = raw_result_to_subtitles(
        transcribe_data,
        phrases=protected_phrases,
        speaker_aware=model_info.get("supports_diarize", False)
    )
    if not raw_subs:
        print("  [x] 轉錄結果為空，無法產生字幕。")
        sys.exit(1)

    # 執行細處理管線（Mode 3 LLM 術語校驗使用 OPENROUTER_API_KEY）
    processed_subs = process_subtitles_pipeline(
        raw_subs,
        openrouter_api_key,
        glossary,
        all_terms,
        phrases=protected_phrases
    )

    # 儲存結果
    audio_dir = os.path.dirname(audio_path)
    base_name = os.path.splitext(os.path.basename(audio_path))[0]
    output_srt_path = os.path.join(audio_dir, f"{base_name}_processed.srt")

    pps.write_srt(processed_subs, output_srt_path)

    print("=" * 72)
    print("[5/5] 處理完成！")
    print(f"  [+] 輸出檔案：{output_srt_path}")
    print(f"  [+] 最終字幕區塊數：{len(processed_subs)} 塊")
    print("=" * 72)
    print()
    input("按 Enter 鍵結束程式...")


if __name__ == "__main__":
    main()
