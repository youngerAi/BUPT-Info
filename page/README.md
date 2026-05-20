# Chat UI Demo

这是一个原创实现的 Chat 风格单页前端，不包含也不复用 chatgpt.com 的专有源码。

## 运行方式

需要调用真实 BUPT_Agent 时，请启动后端服务：

```bash
cd /root/BUPT_Agent
BUPT_AGENT_PROFILE=flash_no_think python3 page/server.py --host 0.0.0.0 --port 8000
```

然后访问：

```text
http://服务器IP:8000
```

服务会同时托管本目录静态页面，并提供接口：

```text
POST /api/chat
Content-Type: application/json

{"message":"最近北邮有啥新闻吗？","max_steps":6}
```

页面实际使用流式接口：

```text
POST /api/chat/stream
Content-Type: application/json
Accept: text/event-stream
```

流式接口会依次返回 `started`、`choose_started`、`decision`、`skill_started`、`skill_result`、`analysis`、`final` 等事件。页面会把这些真实事件展示在“正在思考”卡片里；最终 `final` 事件包含 `steps`、`trace` 和 `answer`。这里展示的是工具选择与执行过程，不展示模型隐藏推理链。

## 主要可调参数

在 `styles.css` 顶部可以直接修改：

- `--base-font-size`：全局基础字体大小
- `--content-width`：聊天内容最大宽度
- `--composer-width`：底部输入框最大宽度
- `--composer-min-height`：输入框最小高度
- `--textarea-max-height`：输入内容增长的最大高度
- `--composer-radius`：输入框圆角

本版已去掉加号、进阶选项和语音按钮，并修复首次打开输入框异常变大的问题。

## 本次新增

发送消息后会先出现一个“正在思考”的演示状态卡片，依次展示：

- 正在思考你的问题
- 正在搜索可用信息
- 正在调用演示模块
- 发现可回复的关键点

这些文字使用了流动渐变、呼吸圆点和逐条出现的动画，随后自动切换为模拟回复。
