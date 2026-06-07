#!/usr/bin/env python3
"""
gui.py — video2text 拖拽式 GUI

启动: python3 gui.py

特性:
  - 把视频/音频文件拖进窗口就开干
  - 后台线程跑 ASR，UI 不卡
  - 选项面板: 自动语言 / 时间戳 / AI 整理
  - 实时日志 + 结果预览
"""
import os
import queue
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

# 拖拽支持
HAS_DND = False
DND_FILES = None
TkinterDnD = None
try:
    from tkinterdnd2 import DND_FILES as _DND_FILES, TkinterDnD as _TkinterDnD
    # 实际 probe 一次, 排除 Python 3.9 + macOS 上 tkdnd 版本不兼容的情况
    try:
        _probe = _TkinterDnD.Tk()
        _probe.tk.call("package", "require", "tkdnd")
        _probe.destroy()
        DND_FILES, TkinterDnD = _DND_FILES, _TkinterDnD
        HAS_DND = True
    except Exception:
        HAS_DND = False
except ImportError:
    HAS_DND = False

sys.path.insert(0, str(Path(__file__).parent))
from core import process_video  # noqa: E402

VIDEO_EXTS = {".mp4", ".mov", ".mkv", ".avi", ".flv", ".webm", ".m4v", ".wmv", ".mp3", ".wav", ".m4a"}


# ---------------------------------------------------------------------------
# 工具: 文件路径解析 (拖拽拿到的可能是 {path1} {path2} 这种花括号格式)
# ---------------------------------------------------------------------------
def parse_dropped_files(data: str) -> list:
    out = []
    buf = ""
    depth = 0
    for ch in data:
        if ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0 and buf:
                out.append(buf)
                buf = ""
        elif ch.isspace() and depth == 0:
            if buf:
                out.append(buf)
                buf = ""
        else:
            buf += ch
    if buf:
        out.append(buf)
    return [p for p in out if Path(p).suffix.lower() in VIDEO_EXTS or Path(p).is_file()]


# ---------------------------------------------------------------------------
# 主应用
# ---------------------------------------------------------------------------
class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("video2text — 视频转文案")
        self.root.geometry("780x620")
        self.root.minsize(600, 480)

        self.queue: queue.Queue = queue.Queue()
        self.worker: threading.Thread | None = None
        self.files: list[str] = []

        self._build_ui()
        self._poll_queue()

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        style = ttk.Style()
        try:
            style.theme_use("aqua")  # macOS 原生
        except tk.TclError:
            pass

        # 顶部拖拽区
        drop_frame = tk.Frame(self.root, bg="#2b6cb0", height=110)
        drop_frame.pack(fill="x", padx=10, pady=(10, 6))
        drop_frame.pack_propagate(False)
        self.drop_label = tk.Label(
            drop_frame,
            text=("📂  拖视频/音频到这里\n" if HAS_DND else "点击下方「选择文件」\n")
                 + ("(支持 mp4 / mov / mkv / mp3 / wav ...)" if HAS_DND else "请先安装 tkinterdnd2 以启用拖拽"),
            bg="#2b6cb0", fg="white",
            font=("Helvetica", 14, "bold"),
        )
        self.drop_label.pack(expand=True, fill="both")

        if HAS_DND:
            drop_frame.drop_target_register(DND_FILES)
            drop_frame.dnd_bind("<<Drop>>", self._on_drop)
            self.drop_label.drop_target_register(DND_FILES)
            self.drop_label.dnd_bind("<<Drop>>", self._on_drop)

        # 文件列表 + 按钮
        list_frame = tk.Frame(self.root)
        list_frame.pack(fill="x", padx=10, pady=4)
        ttk.Button(list_frame, text="选择文件", command=self._on_choose).pack(side="left")
        ttk.Button(list_frame, text="清空", command=self._clear_files).pack(side="left", padx=4)
        self.count_label = ttk.Label(list_frame, text="0 个文件")
        self.count_label.pack(side="right")

        # 选项面板
        opts = tk.LabelFrame(self.root, text="选项")
        opts.pack(fill="x", padx=10, pady=4)

        ttk.Label(opts, text="语言:").grid(row=0, column=0, padx=6, pady=4, sticky="w")
        self.lang_var = tk.StringVar(value="auto")
        lang_combo = ttk.Combobox(
            opts, textvariable=self.lang_var, width=10, state="readonly",
            values=["auto", "zh", "en", "ja", "ko", "fr", "es", "de", "ru"],
        )
        lang_combo.grid(row=0, column=1, padx=4, pady=4, sticky="w")

        self.ts_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(opts, text="输出 SRT 字幕 (带时间戳)", variable=self.ts_var).grid(
            row=0, column=2, padx=10, pady=4, sticky="w")
        self.clean_var = tk.BooleanVar(value=True)
        ttk.Checkbutton(opts, text="AI 整理 (去口水话+摘要)", variable=self.clean_var).grid(
            row=0, column=3, padx=10, pady=4, sticky="w")
        self.keep_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(opts, text="保留音频", variable=self.keep_var).grid(
            row=1, column=2, padx=10, pady=4, sticky="w")
        ttk.Label(opts, text="(时间戳分段秒数)").grid(row=1, column=0, padx=6, pady=4, sticky="w")
        self.seg_var = tk.StringVar(value="60")
        ttk.Entry(opts, textvariable=self.seg_var, width=6).grid(row=1, column=1, padx=4, pady=4, sticky="w")

        # 输出区
        out_frame = tk.LabelFrame(self.root, text="日志 / 结果")
        out_frame.pack(fill="both", expand=True, padx=10, pady=6)
        self.output = tk.Text(out_frame, wrap="word", height=14, font=("Menlo", 11))
        scroll = ttk.Scrollbar(out_frame, command=self.output.yview)
        self.output.configure(yscrollcommand=scroll.set)
        self.output.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.output.configure(state="disabled")

        # 底部: 进度 + 开始按钮
        bottom = tk.Frame(self.root)
        bottom.pack(fill="x", padx=10, pady=(0, 10))
        self.progress = ttk.Progressbar(bottom, mode="indeterminate", length=300)
        self.progress.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.run_btn = ttk.Button(bottom, text="开始处理", command=self._on_run)
        self.run_btn.pack(side="right")

    # --------------------------------------------------------------- 事件
    def _on_drop(self, event):
        files = parse_dropped_files(event.data)
        if not files:
            return
        self._add_files(files)

    def _on_choose(self):
        files = filedialog.askopenfilenames(
            title="选择视频/音频",
            filetypes=[("媒体文件", "*.mp4 *.mov *.mkv *.avi *.webm *.mp3 *.wav *.m4a"),
                       ("所有文件", "*.*")],
        )
        if files:
            self._add_files(list(files))

    def _add_files(self, files: list):
        # 展开目录
        expanded = []
        for f in files:
            p = Path(f)
            if p.is_dir():
                for ext in VIDEO_EXTS:
                    expanded.extend(str(x) for x in p.glob(f"*{ext}"))
            else:
                expanded.append(str(p))
        for f in expanded:
            if f not in self.files:
                self.files.append(f)
        self._refresh_count()
        self._log(f"已添加 {len(expanded)} 个文件 (共 {len(self.files)} 个)")

    def _clear_files(self):
        self.files = []
        self._refresh_count()
        self._log("已清空文件列表")

    def _refresh_count(self):
        self.count_label.config(text=f"{len(self.files)} 个文件")
        if self.files:
            self.drop_label.config(
                text=f"已就绪: {len(self.files)} 个文件\n点击「开始处理」或继续拖入更多")
        else:
            self.drop_label.config(
                text=("📂  拖视频/音频到这里\n" if HAS_DND else "点击「选择文件」开始\n")
                     + ("(支持 mp4 / mov / mkv / mp3 / wav ...)" if HAS_DND else "")
            )

    def _on_run(self):
        if self.worker and self.worker.is_alive():
            messagebox.showinfo("提示", "已有任务在跑,请稍候")
            return
        if not self.files:
            messagebox.showwarning("提示", "请先添加视频文件")
            return
        try:
            seg = max(10, int(self.seg_var.get()))
        except ValueError:
            seg = 60

        files = list(self.files)
        self.run_btn.config(state="disabled", text="处理中...")
        self.progress.start(10)

        def work():
            failures = 0
            for i, video in enumerate(files, 1):
                self.queue.put(("log", f"\n========== [{i}/{len(files)}] {Path(video).name} =========="))
                try:
                    result = process_video(
                        video, language=self.lang_var.get(),
                        with_timestamps=self.ts_var.get(),
                        with_clean=self.clean_var.get(),
                        keep_audio=self.keep_var.get(),
                        progress_cb=lambda m, i=i, v=video: self.queue.put(("log", f"  {m}")),
                    )
                    self.queue.put(("log", f"  ✓ 文本 → {result.get('text_path')}"))
                    if result.get("srt_path"):
                        self.queue.put(("log", f"  ✓ 字幕 → {result['srt_path']}"))
                    if result.get("cleaned_path"):
                        self.queue.put(("log", f"  ✓ 整理 → {result['cleaned_path']}"))
                    if result.get("language"):
                        self.queue.put(("log", f"  · 语言 = {result['language']}"))
                except Exception as e:
                    failures += 1
                    self.queue.put(("log", f"  ✗ 失败: {e}"))
            self.queue.put(("done", failures))

        self.worker = threading.Thread(target=work, daemon=True)
        self.worker.start()

    # --------------------------------------------------------------- 通信
    def _poll_queue(self):
        try:
            while True:
                kind, payload = self.queue.get_nowait()
                if kind == "log":
                    self._log(payload)
                elif kind == "done":
                    self.progress.stop()
                    self.run_btn.config(state="normal", text="开始处理")
                    failures = payload
                    if failures:
                        messagebox.showwarning("完成", f"处理完成, 失败 {failures} 个")
                    else:
                        messagebox.showinfo("完成", "全部处理完成 🎉")
        except queue.Empty:
            pass
        self.root.after(100, self._poll_queue)

    def _log(self, msg: str):
        self.output.configure(state="normal")
        self.output.insert("end", msg + "\n")
        self.output.see("end")
        self.output.configure(state="disabled")


def main() -> int:
    root = TkinterDnD.Tk() if HAS_DND else tk.Tk()
    App(root)
    if not HAS_DND:
        print("[warn] tkinterdnd2 没装,拖拽不可用,先 `pip3 install tkinterdnd2`", file=sys.stderr)
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
