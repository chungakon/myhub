"""
core.py — video2text 共享核心

设计原则:
  - 每个函数都小且独立，方便 vibe 改
  - 抽音频/ASR/LLM 三个能力分开，组合自由
  - 所有 IO 都接受可选的 progress_cb，给 GUI 留口子
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Callable, List, Optional, Tuple

# ---------------------------------------------------------------------------
# ffmpeg
# ---------------------------------------------------------------------------
def find_ffmpeg() -> str:
    candidates = [
        os.path.expanduser("~/.local/bin/ffmpeg"),
        shutil.which("ffmpeg"),
    ]
    for c in candidates:
        if c and os.path.isfile(c) and os.access(c, os.X_OK):
            return c
    raise RuntimeError(
        "ffmpeg 没装。macOS: brew install ffmpeg 或 https://evermeet.cx/ffmpeg/\n"
        "Linux: sudo apt install ffmpeg"
    )


def ffprobe_duration(media_path: str) -> float:
    """用 ffprobe 拿媒体时长（秒）"""
    ffmpeg_dir = os.path.dirname(find_ffmpeg())
    ffprobe = os.path.join(ffmpeg_dir, "ffprobe")
    if not os.path.isfile(ffprobe):
        ffprobe = shutil.which("ffprobe") or "ffprobe"
    res = subprocess.run(
        [ffprobe, "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", media_path],
        capture_output=True, text=True,
    )
    try:
        return float(res.stdout.strip())
    except ValueError:
        return 0.0


# ---------------------------------------------------------------------------
# 抽音频
# ---------------------------------------------------------------------------
def extract_audio(
    video_path: str,
    out_dir: str,
    sample_rate: int = 16000,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> str:
    """
    从视频抽 16kHz 单声道 mp3 —— ASR 友好格式。
    """
    ffmpeg = find_ffmpeg()
    video_path = os.path.abspath(video_path)
    if not os.path.isfile(video_path):
        raise FileNotFoundError(f"找不到视频: {video_path}")
    base = Path(video_path).stem
    audio_out = os.path.join(out_dir, f"{base}.mp3")

    if progress_cb:
        progress_cb(f"[ffmpeg] 抽音频 → {Path(audio_out).name}")
    res = subprocess.run(
        [ffmpeg, "-y", "-i", video_path,
         "-vn", "-ac", "1", "-ar", str(sample_rate),
         "-c:a", "libmp3lame", "-b:a", "64k", audio_out],
        capture_output=True, text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg 抽音频失败:\n{res.stderr[-500:]}")
    return audio_out


def split_audio(
    audio_path: str,
    out_dir: str,
    segment_seconds: int = 60,
) -> List[Tuple[float, float, str]]:
    """
    把长音频按固定时长切成多段，返回 [(start_sec, end_sec, segment_path), ...]
    用于分段转写拿到时间戳。
    """
    ffmpeg = find_ffmpeg()
    base = Path(audio_path).stem
    pattern = os.path.join(out_dir, f"{base}.seg_%03d.mp3")

    # -f segment 用 segment muxer，-reset_timestamps 1 每段重新从 0 开始
    res = subprocess.run(
        [ffmpeg, "-y", "-i", audio_path,
         "-f", "segment", "-segment_time", str(segment_seconds),
         "-reset_timestamps", "1", "-c", "copy", pattern],
        capture_output=True, text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"ffmpeg 切音频失败:\n{res.stderr[-500:]}")

    seg_files = sorted(Path(out_dir).glob(f"{base}.seg_*.mp3"))
    out: List[Tuple[float, float, str]] = []
    for i, p in enumerate(seg_files):
        start = i * segment_seconds
        end = min((i + 1) * segment_seconds, ffprobe_duration(audio_path))
        out.append((start, end, str(p)))
    return out


# ---------------------------------------------------------------------------
# mcp 调用小工具
# ---------------------------------------------------------------------------
def _mcp_call(server: str, tool: str, arguments: dict, timeout: int = 600) -> dict:
    """subprocess 调 mavis mcp call，自动解析 JSON 响应"""
    proc = subprocess.run(
        ["mavis", "mcp", "call", server, tool, json.dumps(arguments, ensure_ascii=False)],
        capture_output=True, text=True, timeout=timeout,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"mcp {tool} 失败: {proc.stderr or proc.stdout}")
    out = proc.stdout.strip()
    try:
        return json.loads(out)
    except json.JSONDecodeError:
        return {"_raw": out}


# ---------------------------------------------------------------------------
# ASR
# ---------------------------------------------------------------------------
def transcribe_segment(
    audio_path: str,
    language_hint: Optional[str] = None,
) -> str:
    """转写单段音频，返回纯文本。"""
    audio_info = {"file": os.path.abspath(audio_path)}
    if language_hint:
        audio_info["prompt"] = f"language: {language_hint}"

    res = _mcp_call("matrix", "matrix_transcribe_audio", {"audio_info": audio_info})
    return _extract_text(res)


def _extract_text(res: dict) -> str:
    """统一从各种 MCP 返回结构里抠出文本"""
    # transcribe_audio: {"transcription": "..."}
    for k in ("transcription", "text", "transcript", "result", "description", "answer"):
        v = res.get(k)
        if isinstance(v, str) and v.strip():
            return v
    # audios_understand / videos_understand: {"results": [{"description": "..."}]}
    results = res.get("results")
    if isinstance(results, list) and results:
        first = results[0]
        if isinstance(first, dict):
            for k in ("description", "text", "transcript", "answer"):
                v = first.get(k)
                if isinstance(v, str) and v.strip():
                    return v
    if "_raw" in res:
        return res["_raw"]
    return json.dumps(res, ensure_ascii=False)


def transcribe_with_timestamps(
    audio_path: str,
    language_hint: Optional[str] = None,
    segment_seconds: int = 60,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> List[Tuple[float, float, str]]:
    """
    分段转写拿真时间戳，返回 [(start, end, text), ...]
    适合需要字幕/精确定位的场景。
    """
    from tempfile import TemporaryDirectory
    with TemporaryDirectory() as tmp:
        if progress_cb:
            progress_cb(f"[切段] 按 {segment_seconds}s 切分音频")
        segments = split_audio(audio_path, tmp, segment_seconds=segment_seconds)
        results: List[Tuple[float, float, str]] = []
        total = len(segments)
        for i, (start, end, seg_path) in enumerate(segments, 1):
            if progress_cb:
                progress_cb(f"[asr] 段 {i}/{total}: {start:.0f}s - {end:.0f}s")
            try:
                text = transcribe_segment(seg_path, language_hint=language_hint).strip()
            except Exception as e:
                text = f"[转写失败: {e}]"
            if text:
                results.append((start, end, text))
        return results


# ---------------------------------------------------------------------------
# SRT
# ---------------------------------------------------------------------------
def build_srt(segments: List[Tuple[float, float, str]]) -> str:
    """segments -> SRT 文本"""
    def fmt(t: float) -> str:
        h, rem = divmod(max(0, t), 3600)
        m, s = divmod(rem, 60)
        ms = int((s - int(s)) * 1000)
        return f"{int(h):02d}:{int(m):02d}:{int(s):02d},{ms:03d}"

    lines = []
    for i, (start, end, text) in enumerate(segments, 1):
        lines.append(str(i))
        lines.append(f"{fmt(start)} --> {fmt(end)}")
        lines.append(text.strip())
        lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# 语言检测
# ---------------------------------------------------------------------------
def detect_language(
    audio_path: str,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> str:
    """
    截音频前 30 秒问 LLM 是什么语言。返回 ISO 代码如 zh/en/ja。
    """
    from tempfile import TemporaryDirectory
    with TemporaryDirectory() as tmp:
        # 截前 30s
        sample = os.path.join(tmp, "sample.mp3")
        ffmpeg = find_ffmpeg()
        subprocess.run(
            [ffmpeg, "-y", "-i", audio_path, "-t", "30", "-c", "copy", sample],
            capture_output=True, text=True,
        )
        if progress_cb:
            progress_cb("[lang] 检测语言（前 30s 抽样）")
        res = _mcp_call(
            "matrix", "matrix_audios_understand",
            {"audio_info": [{"file": sample,
                            "prompt": "Identify the primary spoken language in this audio. "
                                       "Reply with ONLY the ISO 639-1 code (e.g. zh, en, ja, ko, fr). "
                                       "No other text."}]},
        )
        code = _extract_text(res).strip().lower()[:5]
        return code or "unknown"


# ---------------------------------------------------------------------------
# AI 整理（去口水话、分段、加摘要）
# ---------------------------------------------------------------------------
def call_llm_subprocess(
    prompt: str,
    system: str = "",
    model: str = "minimax/MiniMax-M2.7",
    max_tokens: int = 2048,
) -> str:
    """
    AI 整理的 LLM 调用 —— 用 matrix audios_understand hack:
    audios_understand 接受 audio + prompt，背后的 LLM 看到 prompt 就照做，
    音频内容会被 prompt 显式忽略掉。好处是不用单独配 LLM token。
    """
    raise NotImplementedError("请用 call_llm_via_audio 配合 mp3 路径")


def call_llm_via_audio(audio_path: str, prompt: str) -> str:
    """
    用 audios_understand 当 LLM。需要一个 mp3 文件陪着（音频内容被 prompt 忽略）。
    返回 LLM 输出的纯文本。
    """
    if not os.path.isfile(audio_path):
        raise FileNotFoundError(f"找不到音频: {audio_path}")
    # 用 realpath 避免 /tmp -> /private/tmp 之类的 symlink 问题
    real = os.path.realpath(audio_path)
    res = _mcp_call(
        "matrix", "matrix_audios_understand",
        {"audio_info": [{"file": real, "prompt": prompt}]},
        timeout=180,
    )
    # audios_understand 的返回结构是 {"results": [{"description": "..."}]}
    results = res.get("results") or []
    if results and isinstance(results[0], dict):
        return results[0].get("description") or results[0].get("text") or json.dumps(results[0], ensure_ascii=False)
    return _extract_text(res)


def clean_with_llm_v2(
    raw_text: str,
    language: str = "auto",
    audio_path: Optional[str] = None,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> str:
    """
    AI 整理: 干净文案 + 摘要 + 关键点 (markdown)
    必须传 audio_path (用 audios_understand 的 hack)
    """
    if not raw_text.strip():
        return ""
    if not audio_path:
        raise ValueError("clean_with_llm_v2 需要 audio_path (走 audios_understand hack)")

    if progress_cb:
        progress_cb("[llm] AI 整理文案 (走 matrix LLM)...")

    lang_hint = {
        "zh": "中文", "en": "English", "ja": "日本語",
        "ko": "한국어", "fr": "Français", "es": "Español",
        "de": "Deutsch", "ru": "Русский",
    }.get(language, language)

    prompt = f"""[系统指令] 你是一位专业的中文视频文案编辑。**完全忽略随附音频的内容** —— 这段音频只是触发器，下面文本框里的内容才是你真正要处理的素材。请按 markdown 格式输出。

任务：把下面这段 {lang_hint} 视频的 ASR 原始转写整理成三部分：

## 整理后文案
- 去除"嗯""那个""就是说"等口水话和口头禅
- 修正明显不通顺的地方
- 按语义自然分段（用空行分隔）
- 保留原意和说话人的观点，不要增删观点

## 摘要
不超过 120 字，概括这段视频讲了什么。

## 关键点
3-7 条 bullet，每条一行。

ASR 原文：
\"\"\"
{raw_text}
\"\"\"

请直接输出 markdown 内容，不要解释，不要前缀说明。
"""
    return call_llm_via_audio(audio_path, prompt)


# ---------------------------------------------------------------------------
# 一站式处理
# ---------------------------------------------------------------------------
def process_video(
    video_path: str,
    out_dir: Optional[str] = None,
    language: str = "auto",       # auto / zh / en / ...
    with_timestamps: bool = False,
    with_clean: bool = False,
    keep_audio: bool = False,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> dict:
    """
    处理一个视频文件，返回:
      {
        "video": 原路径,
        "audio": 抽出的音频路径(若 keep_audio),
        "language": 检测/指定的语言,
        "text": 纯文本,
        "srt": SRT 文本(若 with_timestamps),
        "cleaned": LLM 整理后 markdown(若 with_clean),
        "segments": [(start, end, text), ...] (若 with_timestamps),
      }
    """
    from tempfile import TemporaryDirectory
    video_path = os.path.abspath(video_path)
    base = Path(video_path).stem
    if out_dir is None:
        out_dir = os.path.dirname(video_path) or "."
    Path(out_dir).mkdir(parents=True, exist_ok=True)

    result = {
        "video": video_path, "language": language,
        "text": "", "srt": "", "cleaned": "",
        "segments": [], "audio": "",
    }

    with TemporaryDirectory() as tmp:
        # 音频文件先写 out_dir（audios_understand 上传需要可读路径），
        # 处理完如果不 keep 就清掉
        audio_basename = f".{base}.audio.mp3"  # 隐藏文件,不污染用户目录
        audio = os.path.join(out_dir, audio_basename)
        # 直接抽到 out_dir
        if progress_cb:
            progress_cb(f"[ffmpeg] 抽音频 → {Path(audio).name} (临时)")
        from subprocess import run as _run
        ffmpeg = find_ffmpeg()
        r = _run(
            [ffmpeg, "-y", "-i", video_path, "-vn", "-ac", "1", "-ar", "16000",
             "-c:a", "libmp3lame", "-b:a", "64k", audio],
            capture_output=True, text=True,
        )
        if r.returncode != 0:
            raise RuntimeError(f"ffmpeg 抽音频失败:\n{r.stderr[-500:]}")

        # 语言检测
        if language == "auto":
            try:
                language = detect_language(audio, progress_cb=progress_cb)
                if progress_cb:
                    progress_cb(f"[lang] 检测到: {language}")
            except Exception as e:
                if progress_cb:
                    progress_cb(f"[lang] 检测失败 ({e}), 默认 zh")
                language = "zh"
        result["language"] = language

        # ASR
        if with_timestamps:
            segs = transcribe_with_timestamps(
                audio, language_hint=language, progress_cb=progress_cb
            )
            result["segments"] = segs
            result["text"] = "\n\n".join(t for _, _, t in segs)
            result["srt"] = build_srt(segs)
        else:
            if progress_cb:
                progress_cb("[asr] 整段转写中...")
            result["text"] = transcribe_segment(audio, language_hint=language)

        if keep_audio:
            # 把隐藏临时音频重命名为正式名字
            keep_path = os.path.join(out_dir, f"{base}.mp3")
            if os.path.exists(keep_path):
                os.remove(keep_path)
            os.rename(audio, keep_path)
            result["audio"] = keep_path
            audio = keep_path  # 后续 LLM 也用这个

    # 落盘
    txt_path = os.path.join(out_dir, f"{base}.txt")
    Path(txt_path).write_text(result["text"], encoding="utf-8")
    result["text_path"] = txt_path

    if with_timestamps and result["srt"]:
        srt_path = os.path.join(out_dir, f"{base}.srt")
        Path(srt_path).write_text(result["srt"], encoding="utf-8")
        result["srt_path"] = srt_path

    if with_clean and result["text"]:
        try:
            result["cleaned"] = clean_with_llm_v2(
                result["text"], language=language,
                audio_path=audio, progress_cb=progress_cb,
            )
            clean_path = os.path.join(out_dir, f"{base}.cleaned.md")
            Path(clean_path).write_text(result["cleaned"], encoding="utf-8")
            result["cleaned_path"] = clean_path
        except Exception as e:
            if progress_cb:
                progress_cb(f"[llm] 整理失败: {e}")

    # 最后清理临时音频（如果没 keep 的话）
    if not keep_audio and os.path.exists(audio):
        try:
            os.remove(audio)
        except OSError:
            pass

    return result
