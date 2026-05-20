# BUPT Info macOS App

这个目录用于把现有 `page/` 聊天界面封装成 macOS 桌面窗口。

## 本地运行

```bash
cd "/Users/younger/Desktop/BUPT Info"
".venv/bin/python" -m pip install pywebview
".venv/bin/python" desktop/launcher.py
```

启动后会打开一个原生 macOS 窗口，内部自动运行本地服务并加载 `page/` 的单对话框界面。

## 打包为 `.app`

```bash
cd "/Users/younger/Desktop/BUPT Info"
".venv/bin/python" -m pip install pyinstaller pywebview
".venv/bin/pyinstaller" \
  --windowed \
  --name "BUPT Info" \
  --add-data "page:page" \
  --add-data "LLM:LLM" \
  --add-data "tools:tools" \
  desktop/launcher.py
```

打包结果在 `dist/BUPT Info.app`。

当前版本的设置面板会直接编辑项目内的 `tools/api.config`。如果后续要分发给其他用户，建议把配置迁移到用户目录，例如 `~/Library/Application Support/BUPT Info/api.config`，避免把私人账号和 token 打进安装包。
