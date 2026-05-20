#!/usr/bin/env python3
from __future__ import annotations

import argparse
import configparser
import json
import mimetypes
import os
import sys
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List
from urllib.parse import unquote, urlparse


ROOT_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parents[1]))
PAGE_DIR = Path(__file__).resolve().parent
if getattr(sys, "frozen", False):
    PAGE_DIR = ROOT_DIR / "page"
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from LLM.deepseek_agent_workflow import run_agent  # noqa: E402

try:
    from LLM.reminder_dialog_agent import handle_message as handle_reminder_message  # noqa: E402
except ModuleNotFoundError:
    def handle_reminder_message(session_id: str, message: str) -> None:
        return None


IMAGE_DIR = ROOT_DIR / "data" / "agent_runs" / "images"
CONFIG_FILE = ROOT_DIR / "tools" / "api.config"


def should_show_images(user_text: str) -> bool:
    text = str(user_text or "").strip().lower()
    if not text:
        return False
    if any(word in text for word in ("不要图片", "不用图片", "别展示图片", "不展示图片", "不要展示图片", "不用展示图片")):
        return False
    scenery_words = ("风景", "景色", "美景", "校园照", "校园图片")
    visual_words = ("看图", "看图片", "展示图片", "发图片", "照片", "photo", "image")
    return any(word in text for word in scenery_words + visual_words)


def collect_images(agent_result: Dict[str, Any], limit: int = 12) -> List[Dict[str, str]]:
    images: List[Dict[str, str]] = []
    for call in agent_result.get("skill_history") or []:
        result = call.get("result")
        if not isinstance(result, dict):
            continue
        for item in result.get("items") or []:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "相关图片")
            for local_path in item.get("local_image_paths") or []:
                path = Path(str(local_path))
                try:
                    resolved = path.resolve()
                except Exception:
                    continue
                if not str(resolved).startswith(str(IMAGE_DIR.resolve())) or not resolved.is_file():
                    continue
                images.append(
                    {
                        "title": title,
                        "url": f"/agent-images/{resolved.name}",
                        "path": str(resolved),
                    }
                )
                if len(images) >= limit:
                    return images
    return images


def summarize_result(result: Any, max_chars: int = 700) -> str:
    if isinstance(result, dict):
        if result.get("items"):
            items = result.get("items") or []
            lines = [f"返回 {len(items)} 条结果"]
            for item in items[:3]:
                if not isinstance(item, dict):
                    lines.append(str(item))
                    continue
                title = item.get("title") or item.get("subject") or item.get("name") or item.get("url") or "结果"
                link = item.get("link") or item.get("url") or item.get("saved_file") or ""
                lines.append(f"- {title}{' | ' + link if link else ''}")
            return "\n".join(lines)[:max_chars]
        if result.get("tables"):
            rows = []
            for table in result.get("tables") or []:
                if isinstance(table, dict):
                    rows.append(f"{table.get('table_type_name')}({table.get('capacity')}): {table.get('wait_count')}桌")
            return "；".join(rows)[:max_chars]
    if isinstance(result, list):
        return "；".join(str(x) for x in result)[:max_chars]
    text = json.dumps(result, ensure_ascii=False, default=str)
    return text[:max_chars]


def build_public_steps(agent_result: Dict[str, Any]) -> List[Dict[str, Any]]:
    history = agent_result.get("skill_history") or []
    trace = agent_result.get("trace") or []
    steps: List[Dict[str, Any]] = []
    for index, call in enumerate(history):
        decision = call.get("decision") or {}
        trace_item = trace[index] if index < len(trace) else {}
        steps.append(
            {
                "step": index + 1,
                "action": "call_skill",
                "skill": call.get("skill") or decision.get("skill") or "",
                "arguments": call.get("arguments") or decision.get("arguments") or {},
                "task": decision.get("current_task") or "",
                "reason": decision.get("reason") or "",
                "expected_info": decision.get("expected_info") or "",
                "result_summary": summarize_result(call.get("result") if "result" in call else call.get("error")),
                "error": call.get("error") or "",
                "timing": {
                    "choose_seconds": trace_item.get("choose_seconds"),
                    "skill_seconds": trace_item.get("skill_seconds"),
                    "analysis_seconds": trace_item.get("pro_seconds"),
                    "step_seconds": trace_item.get("step_seconds"),
                },
            }
        )
    return steps


class BUPTInfoHandler(BaseHTTPRequestHandler):
    server_version = "BUPTInfoHTTP/1.0"

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/health":
            self.send_json({"ok": True})
            return
        if parsed.path == "/api/config":
            self.handle_config_get()
            return
        if parsed.path.startswith("/agent-images/"):
            self.serve_agent_image(parsed.path)
            return
        self.serve_static(parsed.path)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path == "/api/config":
            self.handle_config_save()
            return
        if parsed.path == "/api/chat/stream":
            self.handle_chat_stream()
            return
        if parsed.path != "/api/chat":
            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
            return
        try:
            payload = self.read_json_body()
            message = str(payload.get("message") or "").strip()
            session_id = str(payload.get("session_id") or "default")
            max_steps = int(payload.get("max_steps") or 6)
            if not message:
                self.send_json({"error": "message 不能为空"}, status=HTTPStatus.BAD_REQUEST)
                return
            reminder_reply = handle_reminder_message(session_id, message)
            if reminder_reply and reminder_reply.get("handled"):
                self.send_json(
                    {
                        "query": message,
                        "answer": reminder_reply.get("answer") or "",
                        "need_more_skill": False,
                        "next_need": "",
                        "steps": [],
                        "show_images": False,
                        "images": [],
                        "trace": [],
                        "total_seconds": 0,
                    }
                )
                return
            max_steps = min(max(max_steps, 1), 20)
            os.environ.setdefault("BUPT_AGENT_PROFILE", "flash_no_think")
            agent_result = run_agent(message, max_steps=max_steps, verbose=False)
            show_images = should_show_images(message)
            self.send_json(
                {
                    "query": agent_result.get("query"),
                    "answer": agent_result.get("answer"),
                    "need_more_skill": agent_result.get("need_more_skill"),
                    "next_need": agent_result.get("next_need"),
                    "steps": build_public_steps(agent_result),
                    "show_images": show_images,
                    "images": collect_images(agent_result) if show_images else [],
                    "trace": agent_result.get("trace") or [],
                    "total_seconds": agent_result.get("total_seconds"),
                }
            )
        except Exception as exc:
            self.send_json(
                {"error": f"{type(exc).__name__}: {exc}"},
                status=HTTPStatus.INTERNAL_SERVER_ERROR,
            )

    def handle_chat_stream(self) -> None:
        try:
            payload = self.read_json_body()
            message = str(payload.get("message") or "").strip()
            session_id = str(payload.get("session_id") or "default")
            max_steps = int(payload.get("max_steps") or 6)
            if not message:
                self.send_json({"error": "message 不能为空"}, status=HTTPStatus.BAD_REQUEST)
                return
            max_steps = min(max(max_steps, 1), 20)
            os.environ.setdefault("BUPT_AGENT_PROFILE", "flash_no_think")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "text/event-stream; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Connection", "close")
            self.end_headers()

            def emit(event: Dict[str, Any]) -> None:
                data = json.dumps(event, ensure_ascii=False, default=str)
                self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
                self.wfile.flush()

            emit({"type": "started", "message": "收到问题，开始运行 BUPT_Agent"})
            reminder_reply = handle_reminder_message(session_id, message)
            if reminder_reply and reminder_reply.get("handled"):
                emit(
                    {
                        "type": "final",
                        "payload": {
                            "query": message,
                            "answer": reminder_reply.get("answer") or "",
                            "need_more_skill": False,
                            "next_need": "",
                            "steps": [],
                            "show_images": False,
                            "images": [],
                            "trace": [],
                            "total_seconds": 0,
                        },
                    }
                )
                self.close_connection = True
                return
            agent_result = run_agent(message, max_steps=max_steps, verbose=False, event_callback=emit)
            show_images = should_show_images(message)
            emit(
                {
                    "type": "final",
                    "payload": {
                        "query": agent_result.get("query"),
                        "answer": agent_result.get("answer"),
                        "need_more_skill": agent_result.get("need_more_skill"),
                        "next_need": agent_result.get("next_need"),
                        "steps": build_public_steps(agent_result),
                        "show_images": show_images,
                        "images": collect_images(agent_result) if show_images else [],
                        "trace": agent_result.get("trace") or [],
                        "total_seconds": agent_result.get("total_seconds"),
                    },
                }
            )
            self.close_connection = True
        except Exception as exc:
            data = json.dumps({"type": "error", "error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False)
            try:
                self.wfile.write(f"data: {data}\n\n".encode("utf-8"))
                self.wfile.flush()
            except Exception:
                pass
            self.close_connection = True

    def handle_config_get(self) -> None:
        try:
            if not CONFIG_FILE.is_file():
                self.send_json(
                    {"error": f"配置文件不存在：{CONFIG_FILE}"},
                    status=HTTPStatus.NOT_FOUND,
                )
                return
            self.send_json({"path": str(CONFIG_FILE), "content": CONFIG_FILE.read_text(encoding="utf-8")})
        except Exception as exc:
            self.send_json(
                {"error": f"{type(exc).__name__}: {exc}"},
                status=HTTPStatus.INTERNAL_SERVER_ERROR,
            )

    def handle_config_save(self) -> None:
        try:
            payload = self.read_json_body()
            content = payload.get("content")
            if not isinstance(content, str):
                self.send_json({"error": "content 必须是字符串"}, status=HTTPStatus.BAD_REQUEST)
                return

            parser = configparser.ConfigParser(interpolation=None)
            try:
                parser.read_string(content)
            except configparser.Error as exc:
                self.send_json({"error": f"INI 格式错误：{exc}"}, status=HTTPStatus.BAD_REQUEST)
                return

            required_sections = {"deepseek"}
            missing = sorted(section for section in required_sections if section not in parser)
            if missing:
                self.send_json(
                    {"error": f"缺少必要配置段：{', '.join(missing)}"},
                    status=HTTPStatus.BAD_REQUEST,
                )
                return

            CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
            tmp = CONFIG_FILE.with_suffix(".tmp")
            tmp.write_text(content.rstrip() + "\n", encoding="utf-8")
            tmp.replace(CONFIG_FILE)
            self.send_json({"ok": True, "path": str(CONFIG_FILE)})
        except Exception as exc:
            self.send_json(
                {"error": f"{type(exc).__name__}: {exc}"},
                status=HTTPStatus.INTERNAL_SERVER_ERROR,
            )

    def read_json_body(self) -> Dict[str, Any]:
        content_length = int(self.headers.get("Content-Length") or "0")
        raw = self.rfile.read(content_length)
        if not raw:
            return {}
        return json.loads(raw.decode("utf-8"))

    def serve_static(self, path: str) -> None:
        relative = "index.html" if path in ("", "/") else unquote(path).lstrip("/")
        file_path = (PAGE_DIR / relative).resolve()
        if not str(file_path).startswith(str(PAGE_DIR.resolve())) or not file_path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
            return
        content_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
        data = file_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def serve_agent_image(self, path: str) -> None:
        filename = Path(unquote(path).lstrip("/")).name
        file_path = (IMAGE_DIR / filename).resolve()
        if not str(file_path).startswith(str(IMAGE_DIR.resolve())) or not file_path.is_file():
            self.send_error(HTTPStatus.NOT_FOUND, "Not Found")
            return
        content_type = mimetypes.guess_type(file_path.name)[0] or "image/jpeg"
        data = file_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "public, max-age=3600")
        self.end_headers()
        self.wfile.write(data)

    def send_json(self, payload: Dict[str, Any], status: HTTPStatus = HTTPStatus.OK) -> None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, format: str, *args: Any) -> None:
        print(f"{self.address_string()} - {format % args}", file=sys.stderr)


def main() -> int:
    parser = argparse.ArgumentParser(description="Serve BUPT Info chat page and API")
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    server = ThreadingHTTPServer((args.host, args.port), BUPTInfoHandler)
    print(f"Serving BUPT Info on http://{args.host}:{args.port}", flush=True)
    server.serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
