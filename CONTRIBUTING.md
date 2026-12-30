# 开发说明

## 目录

| 目录 | 内容 |
|---|---|
| `windows/suisheng.py` | 程序入口，界面在主线程 |
| `windows/{look,bar,cards,canvas,pages}.py` | 悬浮条、卡片、画布、设置 |
| `src/skydive_agent/app/` | 引擎、设置、听写、朗读、热键 |
| `src/skydive_agent/agent/pilot.py` | 主循环：看屏幕、问模型、动手、核对 |
| `src/skydive_agent/actions/` | 控件树、文字识别、截屏、键鼠、防抢焦点 |
| `src/skydive_agent/skills/` | 本地捷径和工具 |
| `src/skydive_agent/safety/` | 敏感确认、隐私打码 |
| `src/skydive_agent/llm/` | 各家模型 |
| `windows/launcher/` | `SuiSheng.exe`，用 Go 写 |
| `windows/package.py`、`installer.nsi` | 打包 |

`windows/miniskydive_win.py`、`windows/ui_components.py`、`src/skydive_agent/api/`、`linux/` 是上游 MiniSkydive 的原有程序，
随声不使用，保留下来方便合并上游更新。

## 测试

```bash
pip install -e ".[dev,windows]" pytest-xdist && pip install --no-deps silero-vad
pytest -q -n 4                      # Linux 上前面加 xvfb-run -a
cd windows/launcher && go test ./...
set SUISHENG_REAL=1&& pytest tests/windows   # 只在 Windows 上：真实窗口、输入、控件、文字识别，会占用鼠标键盘
```

## 打包

需要 Python 3.12、uv、Go 和 NSIS，Linux 和 Windows 都可以：

```bash
python windows/package.py           # 正式版，约 7 分钟
python windows/package.py --quick   # 测试用，约 1 分钟，文件大一些
```

更新依赖后重新生成锁定文件：

```bash
uv pip compile pyproject.toml windows/requirements.in --extra windows --python-platform x86_64-pc-windows-msvc \
  --python-version 3.12 --generate-hashes --no-header -o windows/requirements.txt
```

不要提交 API key、`.env.local` 和日志。
