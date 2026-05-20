#!/usr/bin/env python3
from __future__ import annotations

import json
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT_DIR = Path(__file__).resolve().parents[1]
DATA_DIR = ROOT_DIR / "data"
DIALOG_FILE = DATA_DIR / "reminder_dialog_state.json"
SUBS_FILE = DATA_DIR / "reminder_subscriptions.json"

if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from LLM.deepseek_agent_workflow import analysis_model, deepseek_chat, extract_json  # noqa: E402
from mail.reminder_mailer import get_mail_config, send_mail  # noqa: E402


EMAIL_RE = re.compile(r"([A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,})")


def _read_json(path: Path, default: Any) -> Any:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if not path.exists():
        path.write_text(json.dumps(default, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        return default
    return data


def _write_json(path: Path, data: Any) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def _read_dialog() -> Dict[str, Any]:
    data = _read_json(DIALOG_FILE, {})
    return data if isinstance(data, dict) else {}


def _read_subs() -> List[Dict[str, Any]]:
    data = _read_json(SUBS_FILE, [])
    return data if isinstance(data, list) else []


def _extract_email(text: str) -> str:
    m = EMAIL_RE.search(str(text or ""))
    return m.group(1) if m else ""


def _valid_email(value: str) -> bool:
    return bool(EMAIL_RE.fullmatch(str(value or "").strip()))


def _extract_interval(text: str) -> Optional[int]:
    msg = str(text or "")
    m = re.search(r"每隔\s*(\d{1,3})\s*分钟", msg)
    if m:
        return int(m.group(1))
    m = re.search(r"(\d{1,3})\s*分钟", msg)
    if m and "每" in msg:
        return int(m.group(1))
    if "半小时" in msg:
        return 30
    if "一小时" in msg or "1小时" in msg:
        return 60
    return None


def _llm_decide(message: str, pending: Dict[str, Any], subs: List[Dict[str, Any]]) -> Dict[str, Any]:
    prompt = (
        "你是提醒服务编排器，请根据用户消息判断是否需要开通/删除提醒服务，或继续追问。\n"
        "只有当用户明确表达定时、以后、自动、订阅、提醒、删除服务，或正在回答 pending 配置问题时，才处理提醒服务。\n"
        "普通信息查询必须返回 action=none，即使 pending 里有未完成配置，也不能强行把新问题当成配置回答。\n"
        "只输出紧凑 JSON 对象，字段：\n"
        "- action: 必须严格取 one of [none, ask_info, open_service, ask_delete_confirm, delete_service, cancel]\n"
        "- tasks: array，每个元素是一个提醒任务对象\n"
        "  - kind: 必须严格取 weather 或 agent_query\n"
        "  - label: 中文任务名，例如 天气提醒、竞赛信息、实习信息\n"
        "  - query: kind=agent_query 时必须填写，写成可直接交给 BUPT_Agent 执行的自然语言查询\n"
        "  - trigger: weather 可用 rain/changed；agent_query 默认 changed\n"
        "  - weather_when: weather 可用 now/after_a_hour/tomorrow\n"
        "- email: string\n"
        "- interval_minutes: integer (1-240) or null\n"
        "- campus: Haidian or Shahe (default Haidian)\n"
        "- missing_fields: array from [email, interval_minutes, tasks]\n"
        "- question: 需要追问时给出一句中文问题\n"
        "- reason: 简短说明\n\n"
        "规则：\n"
        "1) 用户表达“以后提醒我”“天气提醒”“下雨提醒”“有新信息提醒”“每隔一段时间提醒”通常是 open_service 或 ask_info；\n"
        "2) 不要把可查询的信息类型限制死。竞赛、实习、讲座、通知等都可以生成 agent_query 任务，交给 BUPT_Agent 的技能系统定时查询；\n"
        "3) 只有天气/下雨这种适合天气 API 的需求才生成 weather 任务；其他信息巡检都生成 agent_query；\n"
        "4) 若缺邮箱、提醒频率或任务配置，action 应为 ask_info 并给出自然追问；\n"
        "5) 用户说“删除某个邮箱相关服务”，先 ask_delete_confirm，确认后 delete_service；\n"
        "6) pending.type=delete_confirm 时，若用户确认删除应返回 delete_service；若取消应返回 cancel；\n"
        "7) 用户修正信息时，应合并 pending 中已有信息，不要重新丢失已确认的任务或频率；\n"
        "8) 若用户说“竞赛信息”，应生成 agent_query 任务，不要回答不支持；\n"
        "9) 邮箱必须是完整邮箱地址，例如 xxx@bupt.edu.cn；不完整就追问完整邮箱。\n"
        "10) 不要使用已有订阅里的邮箱来补全新的开通请求，除非用户明确表示沿用。\n"
        "11) 示例：用户问“北邮最近有什么志愿活动吗？”是普通查询，action=none；用户问“以后有志愿活动每10分钟提醒我”才是提醒配置。\n"
        "12) 优先保守：不确定当前消息是否在配置提醒时，返回 none 让普通智能体回答。\n\n"
        f"当前 pending: {json.dumps(pending, ensure_ascii=False)}\n"
        f"当前已有订阅(摘要): {json.dumps([{ 'email': x.get('email'), 'tasks': x.get('tasks'), 'enabled': x.get('enabled') } for x in subs], ensure_ascii=False)}\n"
        f"用户消息: {message}"
    )
    raw = deepseek_chat(
        analysis_model(),
        [
            {"role": "system", "content": "只输出 JSON 对象，不要输出其他文本。"},
            {"role": "user", "content": prompt},
        ],
        max_tokens=1200,
    )
    try:
        data = extract_json(raw)
    except Exception:
        data = _repair_decision_schema(raw, message, pending)
    if not isinstance(data, dict):
        return {}
    if not _decision_schema_ok(data):
        data = _repair_decision_schema(json.dumps(data, ensure_ascii=False), message, pending)
    return data


def _decision_schema_ok(data: Dict[str, Any]) -> bool:
    actions = {"none", "ask_info", "open_service", "ask_delete_confirm", "delete_service", "cancel"}
    if str(data.get("action") or "") not in actions:
        return False
    tasks = data.get("tasks")
    if tasks is None:
        return True
    if not isinstance(tasks, list):
        return False
    for task in tasks:
        if not isinstance(task, dict):
            return False
        if str(task.get("kind") or "") not in {"weather", "agent_query"}:
            return False
        if not str(task.get("label") or task.get("query") or "").strip():
            return False
    return True


def _repair_decision_schema(raw: str, message: str, pending: Dict[str, Any]) -> Dict[str, Any]:
    prompt = (
        "把下面的提醒服务决策修复为严格 JSON 对象，不要改变语义，不要输出解释。\n"
        "目标 schema：\n"
        "{\n"
        '  "action": "none|ask_info|open_service|ask_delete_confirm|delete_service|cancel",\n'
        '  "tasks": [{"kind":"weather|agent_query","label":"中文名","query":"agent_query需要","trigger":"changed|rain","weather_when":"now|after_a_hour|tomorrow"}],\n'
        '  "email": "邮箱或空字符串",\n'
        '  "interval_minutes": 1到240的整数或null,\n'
        '  "campus": "Haidian或Shahe",\n'
        '  "missing_fields": ["email","interval_minutes","tasks"] 中的若干项,\n'
        '  "question": "需要追问时的一句话",\n'
        '  "reason": "简短原因"\n'
        "}\n"
        "语义约束：竞赛/实习/通知/讲座等信息巡检用 agent_query；天气/下雨用 weather。\n\n"
        f"用户消息：{message}\n"
        f"pending：{json.dumps(pending, ensure_ascii=False)}\n"
        f"待修复内容：{raw}"
    )
    fixed = deepseek_chat(
        analysis_model(),
        [
            {"role": "system", "content": "只输出一个合法 JSON 对象。"},
            {"role": "user", "content": prompt},
        ],
        max_tokens=1000,
    )
    try:
        data = extract_json(fixed)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def _llm_followup_question(message: str, pending: Dict[str, Any], missing_fields: List[str], invalid_email: str) -> str:
    prompt = (
        "请根据提醒服务配置上下文，生成一句自然、简洁的中文追问。不要解释后台逻辑。\n"
        "要求：\n"
        "1) 如果邮箱不完整，要明确请用户提供完整邮箱，例如 xxx@bupt.edu.cn；\n"
        "2) 如果缺提醒频率，要请用户说明频率；\n"
        "3) 如果缺提醒任务，要请用户说明提醒内容；\n"
        "4) 不要说某类信息不支持，信息类提醒可以由智能体定时查询。\n\n"
        f"用户消息：{message}\n"
        f"pending：{json.dumps(pending, ensure_ascii=False)}\n"
        f"missing_fields：{json.dumps(missing_fields, ensure_ascii=False)}\n"
        f"invalid_email：{invalid_email}"
    )
    try:
        text = deepseek_chat(
            analysis_model(),
            [
                {"role": "system", "content": "只输出一句追问。"},
                {"role": "user", "content": prompt},
            ],
            max_tokens=300,
        )
        return text.strip()
    except Exception:
        return ""


def _normalize_tasks(raw: Any) -> List[Dict[str, Any]]:
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("kind") or "agent_query").strip()
        if kind not in {"weather", "agent_query"}:
            kind = "agent_query"
        label = str(item.get("label") or item.get("query") or "提醒任务").strip()
        task: Dict[str, Any] = {
            "kind": kind,
            "label": label,
        }
        if kind == "weather":
            trigger = str(item.get("trigger") or "changed").strip()
            task["trigger"] = trigger if trigger in {"rain", "changed"} else "changed"
            when = str(item.get("weather_when") or "now").strip()
            task["weather_when"] = when if when in {"now", "after_a_hour", "tomorrow", "tommorrow"} else "now"
        else:
            query = str(item.get("query") or label).strip()
            task["query"] = query
            task["trigger"] = str(item.get("trigger") or "changed").strip()
        out.append(task)
    return out


def _ensure_watch_cron() -> None:
    cmd = [sys.executable, str(ROOT_DIR / "mail" / "subscription_watch.py"), "install-cron", "--python", sys.executable]
    subprocess.run(cmd, check=True, capture_output=True, text=True)


def _upsert_subscription(email: str, tasks: List[Dict[str, Any]], interval_minutes: int, campus: str) -> Dict[str, Any]:
    cmd = [
        sys.executable,
        str(ROOT_DIR / "mail" / "subscription_watch.py"),
        "upsert",
        "--email",
        email,
        "--tasks-json",
        json.dumps(tasks, ensure_ascii=False),
        "--interval-minutes",
        str(interval_minutes),
        "--campus",
        campus,
    ]
    proc = subprocess.run(cmd, check=True, capture_output=True, text=True)
    return json.loads(proc.stdout)


def _remove_subscription(email: str) -> int:
    cmd = [sys.executable, str(ROOT_DIR / "mail" / "subscription_watch.py"), "remove", "--email", email]
    proc = subprocess.run(cmd, check=True, capture_output=True, text=True)
    m = re.search(r"removed=(\d+)", proc.stdout)
    return int(m.group(1)) if m else 0


def _send_confirmation_mail(email: str, body: str, subject: str) -> None:
    cfg = get_mail_config()
    send_mail(email, subject, body, cfg)


def handle_message(session_id: str, message: str) -> Optional[Dict[str, Any]]:
    msg = str(message or "").strip()
    if not msg:
        return None
    dialog = _read_dialog()
    pending = dialog.get(session_id) or {}
    subs = _read_subs()

    # deterministic parsing only for exact values; intent stays LLM-driven.
    guessed_email = _extract_email(msg)
    guessed_interval = _extract_interval(msg)

    try:
        decision = _llm_decide(msg, pending, subs)
    except Exception:
        decision = {"action": "none"}

    action = str(decision.get("action") or "none")
    tasks = _normalize_tasks(decision.get("tasks"))
    missing_fields = decision.get("missing_fields") if isinstance(decision.get("missing_fields"), list) else []
    missing_fields = [x for x in missing_fields if x in {"email", "interval_minutes", "tasks"}]
    pending_email = str(pending.get("email") or "").strip()
    decision_email = str(decision.get("email") or "").strip()
    if decision_email and decision_email not in msg and decision_email != pending_email:
        decision_email = ""
    email = str(decision_email or guessed_email or pending_email or "").strip()
    invalid_email = ""
    if email and not _valid_email(email):
        invalid_email = email
        email = ""
    interval = decision.get("interval_minutes")
    if interval is None:
        interval = guessed_interval if guessed_interval is not None else pending.get("interval_minutes")
    if interval is None and "interval_minutes" in missing_fields:
        interval = None
    try:
        interval = max(1, min(240, int(interval))) if interval is not None else None
    except Exception:
        interval = None
    campus = str(decision.get("campus") or pending.get("campus") or "Haidian")
    if campus not in {"Haidian", "Shahe"}:
        campus = "Haidian"
    question = str(decision.get("question") or "").strip()

    if not tasks and pending.get("tasks"):
        tasks = _normalize_tasks(pending.get("tasks"))

    if action == "cancel":
        dialog.pop(session_id, None)
        _write_json(DIALOG_FILE, dialog)
        return {"handled": True, "answer": "好的，已取消本次服务操作。", "meta": {"type": "cancelled"}}

    if action in {"ask_info", "open_service"}:
        missing_email = (not email) or ("email" in missing_fields)
        missing_interval = (interval is None) or ("interval_minutes" in missing_fields)
        missing_tasks = (not tasks) or ("tasks" in missing_fields)
        if action == "ask_info" or missing_email or missing_interval or missing_tasks:
            effective_missing = list(dict.fromkeys(missing_fields + (["email"] if missing_email else []) + (["interval_minutes"] if missing_interval else []) + (["tasks"] if missing_tasks else [])))
            dialog[session_id] = {
                "type": "open",
                "tasks": tasks,
                "email": email,
                "interval_minutes": interval,
                "campus": campus,
                "updated_at": datetime.now().isoformat(timespec="seconds"),
            }
            _write_json(DIALOG_FILE, dialog)
            ask = _llm_followup_question(msg, dialog[session_id], effective_missing, invalid_email) or question
            if not ask:
                ask = "可以补充提醒服务需要的信息吗？"
            return {
                "handled": True,
                "answer": ask,
                "meta": {"type": "followup_open"},
            }
        _ensure_watch_cron()
        _upsert_subscription(email, tasks, interval, campus)
        task_labels = [str(x.get("label") or x.get("query") or "提醒任务") for x in tasks]
        confirm_body = (
            "BUPT Info 发来的服务配置确认\n\n"
            f"邮箱：{email}\n"
            f"提醒任务：{', '.join(task_labels)}\n"
            f"提醒频率：每隔 {interval} 分钟检查一次\n"
            f"校区天气：{campus}\n\n"
            "配置已生效，系统会按时巡检并提醒。"
        )
        mail_error = ""
        try:
            _send_confirmation_mail(email, confirm_body, "[BUPT Info] 自动提醒服务已配置")
        except Exception as exc:
            mail_error = str(exc)
        dialog.pop(session_id, None)
        _write_json(DIALOG_FILE, dialog)
        tail = "我已经发送了一封配置成功邮件，后续会按时查询并提醒。"
        if mail_error:
            tail = f"配置已生效，但确认邮件发送失败：{mail_error}"
        return {
            "handled": True,
            "answer": (
                f"已为 `{email}` 开通自动提醒服务（{', '.join(task_labels)}，每隔 {interval} 分钟）。"
                f"{tail}"
            ),
            "meta": {"type": "service_opened", "email": email},
        }

    if action in {"ask_delete_confirm", "delete_service"} or pending.get("type") == "delete_confirm":
        delete_email = email or _extract_email(msg)
        if pending.get("type") == "delete_confirm" and not delete_email:
            delete_email = str(pending.get("email") or "")
        if action == "delete_service" and pending.get("type") == "delete_confirm":
            removed = _remove_subscription(str(pending.get("email") or ""))
            dialog.pop(session_id, None)
            _write_json(DIALOG_FILE, dialog)
            if removed > 0:
                return {
                    "handled": True,
                    "answer": f"已删除 `{pending.get('email')}` 的相关提醒服务。",
                    "meta": {"type": "service_deleted"},
                }
            return {"handled": True, "answer": "没有找到对应服务，可能已经删除。", "meta": {"type": "not_found"}}

        if not delete_email:
            return {
                "handled": True,
                "answer": "可以告诉我你要删除的邮箱吗？例如：xxx@bupt.edu.cn",
                "meta": {"type": "followup_delete_email"},
            }
        dialog[session_id] = {
            "type": "delete_confirm",
            "email": delete_email,
            "updated_at": datetime.now().isoformat(timespec="seconds"),
        }
        _write_json(DIALOG_FILE, dialog)
        return {
            "handled": True,
            "answer": f"请确认：要删除 `{delete_email}` 的自动提醒服务吗？回复“确认删除”我就执行。",
            "meta": {"type": "delete_confirm"},
        }

    return None
