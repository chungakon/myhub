#!/usr/bin/env python3
"""
cli.py — video2text 命令行入口

用法:
    python3 cli.py video.mp4
    python3 cli.py ./videos/                 # 批量：目录下所有视频
    python3 cli.py video.mp4 --timestamps    # 输出 SRT
    python3 cli.py video.mp4 --clean         # AI 整理文案
    python3 cli.py video.mp4 --lang auto     # 自动检测语言
    python3 cli.py video.mp4 --lang en       # 指定语言
    python3 cli.py video.mp4 --keep-audio    # 保留抽出的 mp3
"""
import argparse
import sys
from pathlib import Path
from typing import List

# 允许 python3 cli.py 跑 (不依赖包)
sys.path.insert(0, str(Path(__file__).parent))
from core import process_video  # noqa: E402

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".flv", ".webm", ".m4v", ".wmv", ".mp3", ".wav", ".m4a"}


def collect_inputs(path: str) -> List[str]:
    """接受单文件 / 目录 / glob"""
    p = Path(path)
    if p.is_file():
        return [str(p.resolve())]
    if p.is_dir():
        files = []
        for ext in VIDEO_EXTS:
            files.extend(sorted(p.glob(f"*{ext}")))
            files.extend(sorted(p.glob(f"*{ext.upper()}")))
        # 去重
        seen = set()
        out = []
        for f in files:
            r = str(f.resolve())
            if r not in seen:
                seen.add(r)
                out.append(r)
        return out
    # 当 glob 处理
    return [str(x.resolve()) for x in sorted(Path(".").glob(path))]


def print_help_extra() -> None:
    print("""
video2text — 把视频/音频里的语音转成文字

功能:
  - 自动检测语言 (--lang auto)
  - 分段时间戳 + SRT 字幕 (--timestamps)
  - AI 整理文案 (--clean) — 去口水话、分段、加摘要
  - 批量处理 (传目录即可)

例子:
  python3 cli.py lecture.mp4
  python3 cli.py lecture.mp4 --timestamps --clean
  python3 cli.py ./videos/ --lang auto --clean
""")


def main() -> int:
    ap = argparse.ArgumentParser(
        description="视频/音频 → 文案（支持批量 / 时间戳 / AI 整理）",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    ap.add_argument("input", help="视频/音频文件 或 目录")
    ap.add_argument("--out", default=None, help="输出目录 (默认: 与输入同目录)")
    ap.add_argument("--lang", default="auto",
                    help="语言: auto(默认,自动检测) / zh / en / ja / ...")
    ap.add_argument("--timestamps", action="store_true", help="切段转写,输出 SRT 字幕")
    ap.add_argument("--clean", action="store_true", help="AI 整理: 去口水话+分段+摘要")
    ap.add_argument("--keep-audio", action="store_true", help="保留抽出来的 mp3")
    ap.add_argument("--segment-seconds", type=int, default=60,
                    help="时间戳分段的秒数 (默认 60)")
    ap.add_argument("--quiet", action="store_true", help="安静模式,只输出最终路径")
    args = ap.parse_args()

    inputs = collect_inputs(args.input)
    if not inputs:
        print(f"[err] 没找到可处理的文件: {args.input}", file=sys.stderr)
        return 1

    if not args.quiet:
        print(f"[plan] 将处理 {len(inputs)} 个文件")
        for p in inputs:
            print(f"  - {p}")

    failures = 0
    for i, video in enumerate(inputs, 1):
        if not args.quiet:
            print(f"\n========== [{i}/{len(inputs)}] {Path(video).name} ==========")
        try:
            result = process_video(
                video,
                out_dir=args.out,
                language=args.lang,
                with_timestamps=args.timestamps,
                with_clean=args.clean,
                keep_audio=args.keep_audio,
                progress_cb=None if args.quiet else lambda m: print(f"  {m}"),
            )
            if not args.quiet:
                print(f"  [done] 文本 → {result.get('text_path')}")
                if result.get("srt_path"):
                    print(f"  [done] 字幕 → {result['srt_path']}")
                if result.get("cleaned_path"):
                    print(f"  [done] 整理 → {result['cleaned_path']}")
                if result.get("language"):
                    print(f"  [info] 语言 = {result['language']}")
            else:
                print(result.get("text_path", ""))
        except Exception as e:
            failures += 1
            print(f"  [fail] {video}: {e}", file=sys.stderr)

    if failures:
        print(f"\n[summary] 失败 {failures}/{len(inputs)}", file=sys.stderr)
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
