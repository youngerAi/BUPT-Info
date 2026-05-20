# BUPT Info

![BUPT Info](./仓库封面.png)

BUPT Info 是一个面向北京邮电大学校园信息场景的本地智能助手。它把信息门户、云邮、北邮人论坛、微信公众号、ByrDocs、天气等多个信息源封装成可调用工具，再由 LLM 自动选择数据源、抓取内容、整理答案。

项目同时提供一个简洁的单窗口聊天界面，可以在浏览器中运行，也可以打包成 macOS 桌面应用。

## 功能概览

- 校园信息问答：新闻、通知、竞赛、志愿、实习、讲座等。
- 多源检索与抓取：信息门户、云邮、北邮人论坛、微信公众号、ByrDocs。
- 工具调用过程可视化：前端会展示正在选择工具、抓取信息、分析结果等步骤。
- 配置界面：桌面/网页右上角“设置”可以直接编辑 `tools/api.config`。
- macOS 桌面封装：可用 `pywebview + PyInstaller` 打包为 `.app`。

## 项目结构

```text
BUPT Info/
├── LLM/                    # Agent 工作流和提示词
├── tools/                  # 各类信息源抓取工具
├── page/                   # 单页聊天 UI 与本地 HTTP API
├── desktop/                # macOS 桌面启动器与打包说明
├── tools/api.config        # 默认空配置，用户在设置中填写自己的凭据
├── requirements-desktop.txt
└── README.md
```

## 配置说明

公开仓库中的 `tools/api.config` 不包含任何私人凭据。首次使用前，请在应用右上角“设置”中填写自己的配置。

```ini
[qweather]
api_key =
api_host =

[mybupt]
username =
password =
index_url = http://my.bupt.edu.cn/xs_index.jsp?urltype=tree.TreeTempUrl&wbtreeid=1541

[ucloud]
service = https://ucloud.bupt.edu.cn
username =
password =

[byr]
username =
password =

[byrdocs]
username =
password =

[wechat_mp]
token =
cookie =

[deepseek]
api_key =
```

最少需要填写 `[deepseek] api_key` 才能启动 LLM 工作流。不同信息源的账号或 token 只在调用对应工具时需要。

## 本地运行

建议使用虚拟环境：

```bash
python3 -m venv .venv
".venv/bin/python" -m pip install -r requirements-desktop.txt
```

启动网页服务：

```bash
BUPT_AGENT_PROFILE=flash_no_think ".venv/bin/python" page/server.py --host 127.0.0.1 --port 8000
```

然后访问：

```text
http://127.0.0.1:8000
```

## macOS 桌面运行

开发模式直接打开桌面窗口：

```bash
".venv/bin/python" desktop/launcher.py
```

打包为 `.app`：

```bash
".venv/bin/pyinstaller" \
  --windowed \
  --name "BUPT Info" \
  --add-data "page:page" \
  --add-data "LLM:LLM" \
  --add-data "tools:tools" \
  desktop/launcher.py
```

打包结果位于：

```text
dist/BUPT Info.app
```

## 公开发布前检查

发布到 GitHub 前，请确认：

- 不提交私人配置备份。
- 不提交 `.venv/`、`build/`、`dist/`、`data/`。
- `tools/api.config` 中所有敏感字段保持为空。
- 如果曾经打包过，请重新确认 `dist/` 中没有私人 `api.config`。

本仓库已提供 `.gitignore`，默认排除上述运行和构建产物。

## Homebrew 分发计划

后续可以通过 GitHub Release + Homebrew Cask 分发：

```bash
brew tap <owner>/bupt-info
brew install --cask bupt-info
```

建议先发布 GitHub Release 版 `.app.zip`，确认配置和首次启动体验稳定后，再维护 Homebrew Tap。

## 说明

本项目仅作为校园信息聚合和个人学习用途。请遵守各信息源的访问规则，不要高频抓取或传播个人隐私、内部敏感信息。
