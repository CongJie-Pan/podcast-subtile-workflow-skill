#!/usr/bin/env python3
# -*- coding: utf-8 -*-
# /// script
# requires-python = ">=3.10"
# dependencies = [
#   "requests>=2.31.0",
#   "rapidfuzz>=3.0.0",
# ]
# ///
"""
Audio Transcribe & Subtitle Pipeline
- Transcribes audio via Deepgram Official API (Nova-3) or OpenRouter fallback.
- Formats subtitles to 40/60/80 rules, speaker-pure blocks, phrase protection,
  and readability timing (CPS <= 17.0, min 1.8s, 500ms end padding).
- Optionally runs Mode 3 terminology review via post_processing_srt.py.
"""

import os
import sys
import re
import json
import base64
import time
import requests

# Ensure UTF-8 output on Windows terminals
if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
if hasattr(sys.stderr, 'reconfigure'):
    sys.stderr.reconfigure(encoding='utf-8', errors='replace')

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
if SCRIPT_DIR not in sys.path:
    sys.path.insert(0, SCRIPT_DIR)

try:
    import post_processing_srt as pps
except ImportError as e:
    print(f"[x] Failed to import post_processing_srt.py: {e}")
    sys.exit(1)


OPENROUTER_STT_ENDPOINT = "https://openrouter.ai/api/v1/audio/transcriptions"
OPENROUTER_AUTH_ENDPOINT = "https://openrouter.ai/api/v1/auth/key"
DEEPGRAM_STT_ENDPOINT = "https://api.deepgram.com/v1/listen"
DEEPGRAM_AUTH_ENDPOINT = "https://api.deepgram.com/v1/projects"

AVAILABLE_MODELS = [
    {
        "id": "nova-3",
        "provider": "deepgram",
        "name": "Deepgram Nova-3 (Official API) [Recommended]",
        "desc": "Up to 2GB single upload, diarize + keyterms (~$0.26/hr)",
        "supports_diarize": True,
        "supports_prompt": True,
    },
    {
        "id": "deepgram/nova-3",
        "provider": "openrouter",
        "name": "Deepgram Nova-3 (OpenRouter)",
        "desc": "Auto-chunked, diarize (~$0.26/hr)",
        "supports_diarize": True,
        "supports_prompt": True,
    },
    {
        "id": "openai/whisper-large-v3",
        "provider": "openrouter",
        "name": "OpenAI Whisper Large V3 (OpenRouter)",
        "desc": "Word timestamps, no diarization (~$0.03/hr)",
        "supports_diarize": False,
        "supports_prompt": True,
    },
    {
        "id": "google/gemini-3.5-transcribe",
        "provider": "openrouter",
        "name": "Google Gemini 3.5 Transcribe (OpenRouter)",
        "desc": "Segment timestamps, no diarization (~$0.03/hr)",
        "supports_diarize": False,
        "supports_prompt": False,
    }
]

# Default compound phrases protected from line/block breaks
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
    print("=" * 60)
    print("  Audio Transcribe & Subtitle Pipeline")
    print("  40/60/80 layout | Speaker diarization | CPS <= 17.0")
    print("=" * 60)
    print()


def verify_deepgram_connection(api_key: str) -> bool:
    """Verify Deepgram API key."""
    print("[1/5] Checking Deepgram API...")
    if not api_key:
        print("  [x] Missing DEEPGRAM_API_KEY. Set it in ~/.podcast-subtitle/.env, ./.env, or shell env.")
        return False

    try:
        resp = requests.get(
            DEEPGRAM_AUTH_ENDPOINT,
            headers={"Authorization": f"Token {api_key}"},
            timeout=15,
        )
        if resp.status_code == 200:
            projects = resp.json().get("projects", [])
            proj_name = projects[0].get("name", "Default") if projects else "OK"
            print(f"  [+] Deepgram connected ({proj_name})\n")
            return True
        elif resp.status_code == 403:
            print("  [+] Deepgram key verified (scoped listen key)\n")
            return True
        elif resp.status_code == 401:
            print("  [x] Invalid DEEPGRAM_API_KEY (HTTP 401)")
            return False
        else:
            print(f"  [x] Deepgram error (HTTP {resp.status_code}): {resp.text[:200]}")
            return False
    except requests.exceptions.ConnectionError:
        print("  [x] Cannot reach api.deepgram.com. Check your network.")
        return False
    except requests.exceptions.Timeout:
        print("  [x] Deepgram connection timed out (15s).")
        return False
    except Exception as ex:
        print(f"  [x] Deepgram auth error: {ex}")
        return False


def verify_api_connection(api_key: str) -> bool:
    """Verify OpenRouter API key."""
    print("[1/5] Checking OpenRouter API...")
    if not api_key:
        print("  [x] Missing OPENROUTER_API_KEY. Set it in ~/.podcast-subtitle/.env, ./.env, or shell env.")
        return False

    try:
        resp = requests.get(
            OPENROUTER_AUTH_ENDPOINT,
            headers={"Authorization": f"Bearer {api_key}"},
            timeout=15,
        )
        if resp.status_code == 200:
            data = resp.json().get("data", {})
            label = data.get("label", "Key")
            usage = data.get("usage", 0.0)
            limit = data.get("limit")
            limit_str = f"${limit:.2f}" if limit is not None else "unlimited"
            print(f"  [+] OpenRouter connected ({label} | used ${usage:.4f} / {limit_str})\n")
            return True
        elif resp.status_code == 401:
            print("  [x] Invalid OPENROUTER_API_KEY (HTTP 401)")
            return False
        elif resp.status_code == 402:
            print("  [x] Insufficient OpenRouter credits (HTTP 402)")
            return False
        else:
            print(f"  [x] OpenRouter error (HTTP {resp.status_code}): {resp.text[:200]}")
            return False
    except requests.exceptions.ConnectionError:
        print("  [x] Cannot reach openrouter.ai. Check your network.")
        return False
    except requests.exceptions.Timeout:
        print("  [x] OpenRouter connection timed out (15s).")
        return False
    except Exception as ex:
        print(f"  [x] OpenRouter auth error: {ex}")
        return False


def clean_input_path(raw: str) -> str:
    """Strip PowerShell drag-and-drop '& ' prefix and surrounding quotes."""
    path = raw.strip()
    if path.startswith("& "):
        path = path[2:].strip()
    return path.strip('"').strip("'")


def prompt_audio_file() -> str:
    """Prompt for an audio file path."""
    SUPPORTED_EXTS = ('.mp3', '.wav', '.m4a', '.flac', '.ogg', '.aac', '.webm', '.mp4')
    while True:
        path = clean_input_path(input("Audio file path (drag & drop supported): "))
        if not path:
            print("  [!] Path cannot be empty.")
            continue
        if not os.path.isfile(path):
            print(f"  [!] File not found: {path}")
            continue
        ext = os.path.splitext(path)[1].lower()
        if ext not in SUPPORTED_EXTS:
            print(f"  [!] Unsupported format: {ext} (supported: {', '.join(SUPPORTED_EXTS)})")
            continue
        return os.path.abspath(path)


def prompt_model_selection() -> dict:
    """Prompt for STT model selection."""
    print("Select transcription model:")
    for idx, m in enumerate(AVAILABLE_MODELS, start=1):
        print(f"  [{idx}] {m['name']} — {m['desc']}")
    while True:
        choice = input(f"Choice [1-{len(AVAILABLE_MODELS)}] (default 1): ").strip()
        if not choice:
            selected = AVAILABLE_MODELS[0]
            print(f"  [+] Model: {selected['name']}\n")
            return selected
        if choice.isdigit() and 1 <= int(choice) <= len(AVAILABLE_MODELS):
            selected = AVAILABLE_MODELS[int(choice) - 1]
            print(f"  [+] Model: {selected['name']}\n")
            return selected
        print("  [!] Invalid choice.")


def prompt_glossary_setup(audio_path: str) -> tuple[dict, list, str]:
    """Auto-detect or prompt for a Glossary JSON file."""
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
        print(f"  [+] Detected glossary: {os.path.basename(auto_glossary)}")
        ans = input("  Load glossary? [Y/n]: ").strip()
        if not ans or ans.lower() == 'y':
            glossary_path = auto_glossary
    else:
        ans = clean_input_path(input("  Glossary JSON path (optional, Enter to skip): "))
        if ans and os.path.isfile(ans):
            glossary_path = ans

    if glossary_path:
        try:
            glossary, flat_terms = pps.load_glossary(glossary_path)
            prompt_terms = flat_terms[:60]
            whisper_prompt = ", ".join(prompt_terms)
            print(f"  [+] Loaded {len(flat_terms)} glossary terms.")
            return glossary, flat_terms, whisper_prompt
        except Exception as e:
            print(f"  [!] Failed to load glossary: {e}")

    return {}, [], ""


def run_request_with_progress(post_func, label: str = "Transcribing"):
    """Run an HTTP request in a background thread with a terminal progress indicator."""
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

        sys.stdout.write(f"\r  [*] {label} [{bar_str}] {time_str} {spin} ")
        sys.stdout.flush()
        time.sleep(0.12)

    sys.stdout.write("\r" + " " * 85 + "\r")
    sys.stdout.flush()

    if 'error' in err_container:
        raise err_container['error']

    return res_container.get('resp'), time.time() - start_time


def find_ffmpeg_executable() -> str | None:
    """Locate an available ffmpeg executable."""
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
    """Return audio duration in seconds using ffmpeg."""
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
    """Compress and split long audio into 16kHz mono MP3 chunks for OpenRouter."""
    file_size_bytes = os.path.getsize(file_path)
    file_size_mb = file_size_bytes / (1024 * 1024)
    ffmpeg_exe = find_ffmpeg_executable()
    total_sec = get_audio_duration(ffmpeg_exe, file_path) if ffmpeg_exe else 0.0

    needs_split = total_sec > max_chunk_sec
    needs_compress = file_size_mb > max_chunk_mb

    if not needs_split and not needs_compress:
        return [(file_path, 0.0)], None

    if not ffmpeg_exe:
        print("  [x] ffmpeg not found; cannot compress/split audio automatically.")
        return [(file_path, 0.0)], None

    import subprocess
    import tempfile

    temp_dir = tempfile.mkdtemp(prefix="audio_stt_")
    mins_str = f"{total_sec / 60:.1f} min" if total_sec > 0 else "long audio"

    if needs_split:
        est_chunks = max(1, int((total_sec + max_chunk_sec - 1) // max_chunk_sec))
        print(f"  [*] Splitting audio ({file_size_mb:.1f} MB / {mins_str}) into ~{est_chunks} chunks ({max_chunk_sec // 60}m each)...")
        target_bitrate = "24k"
        output_pattern = os.path.join(temp_dir, "chunk_%03d.mp3")
        cmd = [
            ffmpeg_exe, "-y", "-i", file_path,
            "-ac", "1", "-ar", "16000", "-b:a", target_bitrate,
            "-f", "segment", "-segment_time", str(max_chunk_sec),
            "-reset_timestamps", "1", "-progress", "pipe:1",
            output_pattern
        ]
    else:
        print(f"  [*] Compressing audio ({file_size_mb:.1f} MB) to 16kHz mono MP3...")
        target_bitrate = "24k" if total_sec > 1200 else "32k"
        single_output = os.path.join(temp_dir, "chunk_000.mp3")
        cmd = [
            ffmpeg_exe, "-y", "-i", file_path,
            "-ac", "1", "-ar", "16000", "-b:a", target_bitrate,
            "-progress", "pipe:1", single_output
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
        bar_len = 20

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
                                f"\r  [*] Encoding [{bar}] {pct:5.1f}% ({c_m:02d}:{c_s:02d}/{t_m:02d}:{t_s:02d}) {curr_speed} "
                            )
                        else:
                            c_m, c_s = divmod(int(curr_sec), 60)
                            sys.stdout.write(f"\r  [*] Encoding {c_m:02d}:{c_s:02d} ({curr_speed}) ")
                        sys.stdout.flush()
                    except ValueError:
                        pass

        p.wait()
        sys.stdout.write("\r" + " " * 90 + "\r")
        sys.stdout.flush()

        if p.returncode != 0:
            raise RuntimeError(f"FFmpeg exited with code {p.returncode}")

        chunk_files = sorted(
            os.path.join(temp_dir, f)
            for f in os.listdir(temp_dir)
            if f.startswith("chunk_") and f.endswith(".mp3")
        )
        if not chunk_files:
            raise RuntimeError("FFmpeg produced no output files")

        chunks_with_offsets = []
        offset_sec = 0.0
        total_out_mb = 0.0
        for cf in chunk_files:
            c_mb = os.path.getsize(cf) / (1024 * 1024)
            total_out_mb += c_mb
            chunks_with_offsets.append((cf, offset_sec))
            c_dur = get_audio_duration(ffmpeg_exe, cf)
            offset_sec += c_dur if c_dur > 0 else float(max_chunk_sec)

        print(f"  [+] Prepared {len(chunks_with_offsets)} chunk(s) in {time.time() - start_t:.1f}s ({file_size_mb:.1f} MB -> {total_out_mb:.1f} MB)")
        return chunks_with_offsets, temp_dir
    except Exception as e:
        import shutil
        sys.stdout.write("\r" + " " * 90 + "\r")
        sys.stdout.flush()
        shutil.rmtree(temp_dir, ignore_errors=True)
        print(f"  [!] Compression failed ({e}); uploading original audio.")
        return [(file_path, 0.0)], None


class _LargeAudioError(Exception):
    """Raised on OpenRouter HTTP 400 large-audio rejection to trigger auto-split retry."""
    pass


def _split_chunk_in_half(ffmpeg_exe: str, chunk_path: str, temp_dir: str, split_tag: str) -> list[tuple[str, float]]:
    """Fast lossless MP3 split into two halves via ffmpeg -c copy."""
    import subprocess
    dur = get_audio_duration(ffmpeg_exe, chunk_path)
    if dur < 120:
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
    """Send a single audio file/chunk to OpenRouter STT API."""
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
            label=label or f"Transcribing ({model_info['id']} / multipart)"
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
            label=label or f"Transcribing ({model_info['id']})"
        )

    if resp.status_code == 400 and "large audio" in resp.text.lower():
        raise _LargeAudioError(resp.text)

    if resp.status_code != 200:
        print(f"  [x] Transcription failed (HTTP {resp.status_code}): {resp.text}")
        sys.exit(1)

    return resp.json(), elapsed


def transcribe_audio_deepgram(
    file_path: str,
    deepgram_api_key: str,
    model_info: dict,
    glossary_terms: list = None
) -> dict:
    """Transcribe a full audio file in one request via Deepgram Official Pre-recorded API."""
    import shutil
    import subprocess
    import tempfile

    upload_path = file_path
    temp_dir = None
    file_size_mb = os.path.getsize(file_path) / (1024 * 1024)
    ffmpeg_exe = find_ffmpeg_executable()

    if file_size_mb > 30.0 and ffmpeg_exe:
        total_sec = get_audio_duration(ffmpeg_exe, file_path)
        temp_dir = tempfile.mkdtemp(prefix="dg_opt_")
        opt_path = os.path.join(temp_dir, "audio_deepgram_opt.mp3")
        mins_str = f"{total_sec / 60:.1f} min" if total_sec > 0 else "long audio"
        print(f"  [*] Compressing ({file_size_mb:.1f} MB / {mins_str}) to 32k 16kHz MP3 (single file)...")
        cmd = [
            ffmpeg_exe, "-y", "-i", file_path,
            "-ac", "1", "-ar", "16000", "-b:a", "32k",
            opt_path
        ]
        start_t = time.time()
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode == 0 and os.path.isfile(opt_path):
            opt_mb = os.path.getsize(opt_path) / (1024 * 1024)
            print(f"  [+] Compressed in {time.time() - start_t:.1f}s ({file_size_mb:.1f} MB -> {opt_mb:.1f} MB)")
            upload_path = opt_path
        else:
            print("  [!] Compression failed; uploading original file.")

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

        params = [
            ("model", model_info["id"]),
            ("smart_format", "true"),
            ("punctuate", "true"),
        ]
        if model_info.get("supports_diarize", True):
            params.append(("diarize", "true"))

        # Nova-3 keyterm prompting (stay safely under 500-token limit)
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

        print(f"[3/5] Transcribing via Deepgram ({model_info['id']}, {upload_mb:.1f} MB, {len(used_keyterms)} keyterms)...")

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
            label=f"Deepgram ({model_info['id']})"
        )
    finally:
        if temp_dir and os.path.isdir(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)

    if resp.status_code != 200:
        print(f"  [x] Deepgram failed (HTTP {resp.status_code}): {resp.text}")
        sys.exit(1)

    dg_data = resp.json()
    duration = float(dg_data.get("metadata", {}).get("duration", 0.0))
    est_cost = duration * 0.0000716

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

    dur_info = f" | {duration / 60:.1f} min | est. ${est_cost:.4f}" if duration > 0 else ""
    print(f"  [+] Done in {elapsed:.1f}s ({len(unified_words)} words{dur_info})\n")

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
    """Transcribe audio via OpenRouter STT API with auto-chunking and auto-split retry."""
    import shutil
    import tempfile
    chunks, temp_dir = prepare_audio_chunks(file_path, max_chunk_mb=3.5, max_chunk_sec=600)
    ffmpeg_exe = find_ffmpeg_executable()

    try:
        print(f"[3/5] Transcribing via OpenRouter ({model_info['id']}, {len(chunks)} chunk(s))...")

        merged_words = []
        merged_segments = []
        merged_texts = []
        total_cost = 0.0
        total_seconds = 0.0
        total_elapsed = 0.0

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
            print(f"  - {chunk_tag}{os.path.basename(chunk_path)} ({c_size_mb:.2f} MB)")

            try:
                res, elapsed = _send_single_transcription(
                    chunk_path,
                    api_key,
                    model_info,
                    initial_prompt=initial_prompt,
                    label=f"OpenRouter ({model_info['id']}) {chunk_tag}".strip(),
                    use_multipart=use_multipart
                )
            except _LargeAudioError as err:
                if ffmpeg_exe:
                    if not temp_dir:
                        temp_dir = tempfile.mkdtemp(prefix="audio_stt_")
                    split_seq += 1
                    halves = _split_chunk_in_half(ffmpeg_exe, chunk_path, temp_dir, f"sub_{split_seq}")
                    if halves:
                        print("  [!] Chunk too large; splitting in half and retrying...")
                        done_count -= 1
                        queue = [(p, offset_sec + rel) for p, rel in halves] + queue
                        continue
                if not use_multipart:
                    print("  [!] Switching to multipart/form-data upload...")
                    use_multipart = True
                    done_count -= 1
                    queue.insert(0, (chunk_path, offset_sec))
                    continue
                print(f"  [x] Transcription failed (HTTP 400): {err}")
                sys.exit(1)

            total_elapsed += elapsed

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
                print(f"    [+] {chunk_tag}done ({elapsed:.1f}s)")

        cost_info = f" | {total_seconds:.1f}s | ${total_cost:.4f}" if (total_seconds > 0 or total_cost > 0) else ""
        print(f"  [+] Done in {total_elapsed:.1f}s{cost_info}\n")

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
    """Convert STT API JSON result into subtitle blocks."""
    words = transcribe_data.get("words", [])
    if words:
        has_speaker = any("speaker" in w for w in words)
        mode_str = "speaker-aware" if (has_speaker and speaker_aware) else "word-level"
        print(f"  [+] Building subtitles from {len(words)} words ({mode_str})...")
        return parse_words_to_subtitles(words, phrases=phrases, speaker_aware=speaker_aware)

    segments = transcribe_data.get("segments", [])
    if segments:
        print(f"  [+] Building subtitles from {len(segments)} segments...")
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
        print("  [!] No timestamps returned; creating a single block.")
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
    phrases: list = None,
    source_srt_path: str | None = None
) -> list:
    """Run the 6-step subtitle formatting & readability pipeline, plus optional Mode 3 review."""
    print("[4/5] Formatting subtitles...")
    initial_count = len(subs)

    subs = clean_overlapping_blocks(subs, phrases=phrases)
    subs = split_multi_sentence_blocks(subs, phrases=phrases)
    subs = split_long_blocks(subs, max_chars=80, max_dur=7000, phrases=phrases)
    subs = semantic_stitch(subs, phrases=phrases)
    subs = merge_too_short_blocks(subs, min_duration_ms=1800, max_merged_chars=84, max_cps=17.0, phrases=phrases)
    subs = merge_backward_fragments(subs, max_merged_chars=84, max_duration_ms=7000, phrases=phrases)
    subs = pps.improve_readability_timing(subs)
    subs = pps.renumber(subs)

    print(f"  [+] Formatted: {initial_count} -> {len(subs)} blocks\n")

    if glossary and all_terms:
        if not api_key:
            print("  [!] OPENROUTER_API_KEY not set; skipping optional Mode 3 terminology check.")
        else:
            ans = input("Run Mode 3 terminology check now? [y/N]: ").strip()
            if ans.lower() == 'y':
                try:
                    subs = pps.check_terminology(
                        subs, api_key, glossary, all_terms, source_srt_path=source_srt_path
                    )
                except Exception as e:
                    print(f"  [!] Terminology check error (keeping formatted subtitles): {e}")

    return subs


def build_protected_phrases(glossary_terms: list) -> list:
    """Merge default protected phrases with multi-word glossary terms."""
    phrases = set(DEFAULT_PROTECTED_PHRASES)
    for term in glossary_terms:
        t = term.strip().lower()
        if " " in t:
            phrases.add(t)
    return sorted(list(phrases), key=lambda x: len(x), reverse=True)


def main():
    print_banner()

    env, _ = pps.resolve_env(SCRIPT_DIR)
    openrouter_api_key = env.get("OPENROUTER_API_KEY", "")
    deepgram_api_key = env.get("DEEPGRAM_API_KEY", "")

    model_info = prompt_model_selection()
    provider = model_info.get("provider", "openrouter")

    if provider == "deepgram":
        if not verify_deepgram_connection(deepgram_api_key):
            input("Press Enter to exit...")
            sys.exit(1)
    else:
        if not verify_api_connection(openrouter_api_key):
            input("Press Enter to exit...")
            sys.exit(1)

    print("[2/5] Input files")
    audio_path = prompt_audio_file()
    glossary, all_terms, initial_prompt = prompt_glossary_setup(audio_path)
    protected_phrases = build_protected_phrases(all_terms)
    print(f"  [+] Protected phrases: {len(protected_phrases)}\n")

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

    raw_subs = raw_result_to_subtitles(
        transcribe_data,
        phrases=protected_phrases,
        speaker_aware=model_info.get("supports_diarize", False)
    )
    if not raw_subs:
        print("  [x] Empty transcription result.")
        sys.exit(1)

    audio_dir = os.path.dirname(audio_path)
    base_name = os.path.splitext(os.path.basename(audio_path))[0]
    output_srt_path = os.path.join(audio_dir, f"{base_name}_processed.srt")

    processed_subs = process_subtitles_pipeline(
        raw_subs,
        openrouter_api_key,
        glossary,
        all_terms,
        phrases=protected_phrases,
        source_srt_path=output_srt_path
    )

    pps.write_srt(processed_subs, output_srt_path)

    print("=" * 60)
    print(f"[5/5] Done! Saved {len(processed_subs)} blocks -> {output_srt_path}")
    print("=" * 60)
    input("Press Enter to exit...")


if __name__ == "__main__":
    main()
