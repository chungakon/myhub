# video2text

> 把本地视频/音频转成文字文案 —— CLI / GUI / Web 三种界面任选

![License](https://img.shields.io/badge/license-MIT-blue)
![Python](https://img.shields.io/badge/python-3.9%2B-blue)
![Status](https://img.shields.io/badge/status-vibecoding-orange)

一行命令 / 拖一个文件 / 打开一个网页，3 秒开跑。

## 特性

- 🎙 **ASR 转写** — 走 MCP 云端服务
- ⏱ **时间戳 + SRT** — 分段转写拿真时间戳，输出 SRT 字幕
- 🤖 **AI 整理** — LLM 去口水话、自动分段、加摘要、关键点
- 🌍 **多语言** — 自动检测 zh / en / ja / ko / fr / ...
- 📦 **批量** — 传一个目录就处理所有视频
- 🖥 **三种界面** — CLI / 拖拽 GUI / Web (Flask)

## 截图

<!-- TODO: 加截图 -->
<!-- ![web](docs/web.png) -->

## 快速开始

### 安装

```bash
# 1. 装 ffmpeg (macOS)
mkdir -p ~/.local/bin && cd ~/.local/bin
curl -sL -o ffmpeg.zip "https://evermeet.cx/ffmpeg/getrelease/zip" && unzip -o ffmpeg.zip && rm ffmpeg.zip
curl -sL -o ffprobe.zip "https://evermeet.cx/ffmpeg/getrelease/ffprobe/zip" && unzip -o ffprobe.zip && rm ffprobe.zip
chmod +x ffmpeg ffprobe
export PATH="$HOME/.local/bin:$PATH"

# 2. 装 Python 依赖
git clone <this-repo>
cd video2text
pip install -r requirements.txt
```

> Linux 用 `apt install ffmpeg`，Windows 从 [gyan.dev](https://www.gyan.dev/ffmpeg/builds/) 下。

### 用法

**CLI:**
```bash
python3 cli.py lecture.mp4
python3 cli.py lecture.mp4 --timestamps --clean --lang auto
python3 cli.py ./videos/ --clean       # 批量
```

**GUI:**
```bash
pip install tkinterdnd2
python3 gui.py
```

**Web:**
```bash
python3 web_app.py
# → http://localhost:5321
```

## 输出文件

| 后缀 | 内容 |
| --- | --- |
| `.txt` | 纯文本 ASR 结果 |
| `.srt` | 带时间戳的字幕（开了 `--timestamps`） |
| `.cleaned.md` | AI 整理后的 markdown（开了 `--clean`） |

## 架构

```
video2text/
├── core.py      # 共享核心 (ffmpeg/ASR/LLM/SRT/语言检测)
├── cli.py       # 命令行入口
├── gui.py       # 拖拽 GUI
├── web_app.py   # Flask 网页
└── README.md
```

设计原则：**每个函数独立、好改、好 vibe**。
想换风格？改 `core.py` 里的 `clean_with_llm_v2` 那个 prompt 就行。

## 路线图

- [ ] 说话人分离 (diarization)
- [ ] 章节自动切分
- [ ] 翻译成另一种语言
- [ ] Tauri 桌面版（更轻量）

## 致谢

- ffmpeg — 音视频处理的基础设施
- matrix MCP — ASR 和 LLM 能力

## License

MIT
