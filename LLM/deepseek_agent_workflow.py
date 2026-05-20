#!/usr/bin/env python3
from __future__ import annotations

import argparse
import configparser
import json
import os
import re
import sys
import time
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib import error, request
from urllib.parse import urlparse


ROOT_DIR = Path(__file__).resolve().parents[1]
TOOLS_DIR = ROOT_DIR / "tools"
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from tools import byrhome, byrdocs, mybupt, ucloud, weather, weixin  # noqa: E402


CONFIG_FILE = TOOLS_DIR / "api.config"


def _read_deepseek_api_key() -> str:
    config = configparser.ConfigParser()
    config.read(CONFIG_FILE, encoding="utf-8")
    return config.get("deepseek", "api_key", fallback="").strip()


API_URL = os.getenv("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/") + "/chat/completions"
API_KEY = os.getenv("DEEPSEEK_API_KEY", "").strip() or _read_deepseek_api_key()
FLASH_MODEL = os.getenv("DEEPSEEK_FLASH_MODEL", "deepseek-v4-flash")
PRO_MODEL = os.getenv("DEEPSEEK_PRO_MODEL", "deepseek-v4-pro")
_SKILLS_PROMPT = Path(__file__).with_name("skills_prompt.txt")
_SKILL_CHOOSE = Path(__file__).with_name("skill_choose.txt")
PROMPT_FILE = _SKILLS_PROMPT if _SKILLS_PROMPT.is_file() else _SKILL_CHOOSE
AGENT_RUNS_DIR = ROOT_DIR / "data" / "agent_runs"
IMAGE_DIR = AGENT_RUNS_DIR / "images"


class AgentError(RuntimeError):
    pass


def _current_deepseek_api_key() -> str:
    return os.getenv("DEEPSEEK_API_KEY", "").strip() or _read_deepseek_api_key()


def _thinking_enabled() -> bool:
    profile = os.getenv("BUPT_AGENT_PROFILE", "").strip().lower()
    if profile in ("flash_no_think", "flash_not_think", "no_think"):
        return False
    if profile in ("flash_think", "pro_think", "think"):
        return True
    mode = os.getenv("DEEPSEEK_THINKING", "").strip().lower()
    if mode in ("0", "false", "off", "disabled", "no"):
        return False
    if mode in ("1", "true", "on", "enabled", "yes"):
        return True
    return True


def analysis_model() -> str:
    if os.getenv("BUPT_ANALYSIS_MODEL", "").strip():
        return os.getenv("BUPT_ANALYSIS_MODEL", "").strip()
    profile = os.getenv("BUPT_AGENT_PROFILE", "").strip().lower()
    if profile in ("flash_no_think", "flash_not_think", "flash_think", "flash", "flash_test"):
        return FLASH_MODEL
    if os.getenv("BUPT_USE_FLASH_FOR_ALL", "").strip().lower() in ("1", "true", "yes", "on"):
        return FLASH_MODEL
    return PRO_MODEL


def deepseek_chat(model: str, messages: List[Dict[str, str]], *, max_tokens: int = 1600) -> str:
    api_key = _current_deepseek_api_key()
    if not api_key:
        raise AgentError("Missing DEEPSEEK_API_KEY")
    payload: Dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
    }
    if _thinking_enabled():
        payload["thinking"] = {"type": "enabled"}
        payload["reasoning_effort"] = "high"
    else:
        payload["thinking"] = {"type": "disabled"}
    req = request.Request(
        API_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with request.urlopen(req, timeout=90) as resp:
            data = json.loads(resp.read().decode("utf-8"))
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise AgentError(f"DeepSeek HTTP {exc.code}: {body[:800]}") from exc
    message = data["choices"][0]["message"]
    return (message.get("content") or "").strip()


def deepseek_chat_stream(
    model: str,
    messages: List[Dict[str, str]],
    *,
    max_tokens: int = 1600,
    chunk_callback: Optional[Callable[[str], None]] = None,
) -> str:
    api_key = _current_deepseek_api_key()
    if not api_key:
        raise AgentError("Missing DEEPSEEK_API_KEY")
    payload: Dict[str, Any] = {
        "model": model,
        "messages": messages,
        "max_tokens": max_tokens,
        "stream": True,
    }
    if _thinking_enabled():
        payload["thinking"] = {"type": "enabled"}
        payload["reasoning_effort"] = "high"
    else:
        payload["thinking"] = {"type": "disabled"}
    req = request.Request(
        API_URL,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "text/event-stream",
        },
        method="POST",
    )
    chunks: List[str] = []
    try:
        with request.urlopen(req, timeout=120) as resp:
            for raw_line in resp:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line.startswith("data:"):
                    continue
                data_text = line[5:].strip()
                if not data_text or data_text == "[DONE]":
                    continue
                try:
                    data = json.loads(data_text)
                except json.JSONDecodeError:
                    continue
                delta = data.get("choices", [{}])[0].get("delta", {})
                content = delta.get("content") or ""
                if not content:
                    continue
                chunks.append(content)
                if chunk_callback:
                    chunk_callback(content)
    except error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise AgentError(f"DeepSeek HTTP {exc.code}: {body[:800]}") from exc
    return "".join(chunks).strip()


def extract_json(text: str) -> Dict[str, Any]:
    text = text.strip()
    if not text:
        raise ValueError("empty model response")
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", text, flags=re.S)
        if not match:
            raise
        return json.loads(match.group(0))


def today_minus(days: int) -> str:
    return (date.today() - timedelta(days=days)).isoformat()


def parse_iso_date(value: Any) -> Optional[date]:
    try:
        return date.fromisoformat(str(value))
    except Exception:
        return None


def normalize_args(skill: str, args: Dict[str, Any]) -> Dict[str, Any]:
    args = dict(args or {})
    if skill == "weather.get_weather":
        campus = str(args.get("campus") or "Haidian")
        if campus.lower() in {"shahe", "沙河"}:
            campus = "Shahe"
        else:
            campus = "Haidian"
        when = str(args.get("when") or "now")
        if when not in {"now", "after_a_hour", "tomorrow", "tommorrow"}:
            when = "now"
        return {"campus": campus, "when": when}

    if skill == "weixin.skill_wechat_mp_recent_titles":
        return {
            "nickname_query": str(args.get("nickname_query") or "北京邮电大学"),
            "limit": min(8, max(1, int(args.get("limit") or 5))),
        }

    if skill == "weixin.skill_wechat_mp_fetch_article":
        return {"links": normalize_links(args.get("links"))[:6]}

    if skill == "ucloud.skill_ucloud_recent_titles":
        module = str(args.get("module") or "教务新闻")
        if module not in {"教务新闻", "服务通知"}:
            module = "教务新闻"
        return {
            "ddl": str(args.get("ddl") or today_minus(30)),
            "module": module,
            "max_pages": min(30, max(1, int(args.get("max_pages") or 10))),
            "page_size": min(100, max(1, int(args.get("page_size") or 50))),
        }

    if skill == "ucloud.skill_ucloud_fetch_contents":
        return {"links": normalize_links(args.get("links"))[:6]}

    if skill == "ucloud.skill_ucloud_inform_news_recent":
        return {"limit": min(10, max(1, int(args.get("limit") or 5)))}

    if skill == "mybupt.skill_recent_titles":
        module = str(args.get("module") or "校内通知")
        if module not in {"校内新闻", "校内通知", "校内文件", "公示公告", "学术讲座", "规章制度", "办事指南"}:
            module = "校内通知"
        return {
            "ddl": str(args.get("ddl") or today_minus(30)),
            "module": module,
            "max_pages": min(30, max(1, int(args.get("max_pages") or 10))),
        }

    if skill == "mybupt.skill_fetch_contents":
        return {"links": normalize_links(args.get("links"))[:6]}

    if skill == "mybupt.skill_search_titles":
        module = str(args.get("module") or "校内通知")
        if module not in {"校内新闻", "校内通知", "校内文件", "公示公告", "学术讲座", "规章制度", "办事指南"}:
            module = "校内通知"
        return {
            "keyword": str(args.get("keyword") or "").strip(),
            "module": module,
            "max_pages": min(30, max(1, int(args.get("max_pages") or 10))),
            "enough_count": min(20, max(0, int(args.get("enough_count") or 5))),
        }

    if skill == "byrhome.skill_byr_recent_titles":
        return {
            "days": min(90, max(1, int(args.get("days") or 30))),
            "boards": str(args.get("boards") or "Focus,Talking,JobInfo"),
            "max_pages": min(30, max(1, int(args.get("max_pages") or 8))),
        }

    if skill == "byrhome.skill_byr_fetch_contents":
        return {"links": normalize_links(args.get("links"))[:6]}

    if skill == "byrdocs.skill_byrdocs_search":
        return {
            "keyword": str(args.get("keyword") or "").strip(),
            "limit": min(10, max(1, int(args.get("limit") or 5))),
        }

    if skill == "byrdocs.skill_byrdocs_download":
        urls = normalize_links(args.get("material_urls")) or normalize_links(args.get("material_url"))
        if urls:
            return {"material_urls": urls[:5]}
        return {"material_url": str(args.get("material_url") or "").strip()}

    return args


def normalize_links(value: Any) -> List[str]:
    if isinstance(value, str):
        return [x.strip() for x in re.split(r"[,\n]", value) if x.strip()]
    if isinstance(value, list):
        return [str(x).strip() for x in value if str(x).strip()]
    return []


def compact_result(value: Any, *, max_items: int = 6, max_text: int = 600) -> Any:
    if isinstance(value, tuple):
        return list(value)
    if not isinstance(value, dict):
        return value
    out: Dict[str, Any] = {}
    for key in (
        "skill",
        "input",
        "count",
        "summary",
        "paging",
        "module_key",
        "web_search_url",
        "output_file",
        "shop_name",
        "support_queue",
        "tables",
        "active_order",
        "answer",
        "saved_file",
        "url",
        "final_url",
        "content_type",
        "content_length",
    ):
        if key in value:
            out[key] = value[key]
    items = value.get("items")
    if isinstance(items, list):
        rows = []
        for item in items[:max_items]:
            if not isinstance(item, dict):
                rows.append(item)
                continue
            row = {}
            for key in (
                "title",
                "newsTitle",
                "activityName",
                "siteName",
                "time",
                "newsCopyTime",
                "endTime",
                "link",
                "url",
                "author",
                "board",
                "reply_count",
                "course",
                "type",
                "filetype",
                "filesize",
                "saved_file",
                "error",
            ):
                if key in item and item[key] not in (None, ""):
                    row[key] = item[key]
            text = item.get("text") or item.get("body_preview") or item.get("newsInfo")
            if text:
                row["text_preview"] = str(text)[:max_text]
            image_urls = item.get("image_urls") or item.get("attachment_image_urls")
            if image_urls:
                row["image_urls"] = image_urls[:5]
            local_images = item.get("local_image_paths")
            if local_images:
                row["local_image_paths"] = local_images[:5]
            rows.append(row)
        out["items"] = rows
    if not out:
        for key, val in list(value.items())[:12]:
            out[key] = val
    return out


def download_content_images(value: Any, *, per_item_limit: int = 3) -> Any:
    if not isinstance(value, dict):
        return value
    items = value.get("items")
    if not isinstance(items, list):
        return value
    IMAGE_DIR.mkdir(parents=True, exist_ok=True)
    for item_index, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        image_urls = item.get("image_urls") or item.get("attachment_image_urls") or []
        if not isinstance(image_urls, list):
            continue
        page_url = str(item.get("url") or item.get("article_url") or "")
        local_paths = []
        for image_index, image_url in enumerate(image_urls[:per_item_limit]):
            try:
                local_paths.append(download_one_image(str(image_url), page_url, item_index, image_index))
            except Exception as exc:
                item.setdefault("image_download_errors", []).append(f"{image_url}: {type(exc).__name__}: {exc}")
        if local_paths:
            item["local_image_paths"] = local_paths
    return value


def download_one_image(image_url: str, page_url: str, item_index: int, image_index: int) -> str:
    parsed = urlparse(image_url)
    suffix = Path(parsed.path).suffix.lower()
    if suffix not in {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}:
        suffix = ".jpg"
    safe_name = re.sub(r"[^0-9A-Za-z._-]+", "_", parsed.path.strip("/"))[-80:].strip("._-")
    if not safe_name:
        safe_name = f"image_{item_index}_{image_index}"
    out_path = IMAGE_DIR / f"{date.today().isoformat()}_{item_index}_{image_index}_{safe_name}{suffix}"
    headers = {
        "User-Agent": "Mozilla/5.0 BUPT-Agent/1.0",
        "Accept": "image/avif,image/webp,image/apng,image/*,*/*;q=0.8",
    }
    if page_url:
        headers["Referer"] = page_url
    req = request.Request(image_url, headers=headers, method="GET")
    with request.urlopen(req, timeout=25) as resp:
        out_path.write_bytes(resp.read())
    return str(out_path)


def skill_registry() -> Dict[str, Callable[..., Any]]:
    AGENT_RUNS_DIR.mkdir(parents=True, exist_ok=True)
    output_dir = str(AGENT_RUNS_DIR) + "/"
    return {
        "weather.get_weather": weather.get_weather,
        "weixin.skill_wechat_mp_recent_titles": lambda **kw: weixin.skill_wechat_mp_recent_titles(
            output_path=output_dir,
            config_path=CONFIG_FILE,
            timeout=20,
            **kw,
        ),
        "weixin.skill_wechat_mp_fetch_article": lambda **kw: weixin.skill_wechat_mp_fetch_article(
            output_path=output_dir,
            timeout=20,
            **kw,
        ),
        "weixin.skill_wechat_mp_probe_accounts": lambda **kw: weixin.skill_wechat_mp_probe_accounts(
            output_path=output_dir,
            config_path=CONFIG_FILE,
            timeout=20,
            **kw,
        ),
        "ucloud.skill_ucloud_recent_titles": lambda **kw: ucloud.skill_ucloud_recent_titles(
            output_path=output_dir,
            config_path=str(CONFIG_FILE),
            timeout=25,
            **kw,
        ),
        "ucloud.skill_ucloud_fetch_contents": lambda **kw: ucloud.skill_ucloud_fetch_contents(
            output_path=output_dir,
            config_path=str(CONFIG_FILE),
            timeout=25,
            **kw,
        ),
        "ucloud.skill_ucloud_undone_all": lambda **kw: ucloud.skill_ucloud_undone_all(
            output_path=output_dir,
            config_path=str(CONFIG_FILE),
            timeout=25,
            **kw,
        ),
        "ucloud.skill_ucloud_inform_news_recent": lambda **kw: ucloud.skill_ucloud_inform_news_recent(
            output_path=output_dir,
            config_path=str(CONFIG_FILE),
            timeout=25,
            **kw,
        ),
        "mybupt.skill_recent_titles": lambda **kw: mybupt.skill_recent_titles(
            output_path=output_dir,
            timeout=25,
            **kw,
        ),
        "mybupt.skill_fetch_contents": lambda **kw: mybupt.skill_fetch_contents(
            output_path=output_dir,
            timeout=25,
            **kw,
        ),
        "mybupt.skill_search_titles": lambda **kw: mybupt.skill_search_titles(
            output_path=output_dir,
            timeout=25,
            **kw,
        ),
        "byrhome.skill_byr_recent_titles": lambda **kw: byrhome.skill_byr_recent_titles(
            output_path=output_dir,
            config_path=CONFIG_FILE,
            sleep_s=0.05,
            **kw,
        ),
        "byrhome.skill_byr_fetch_contents": lambda **kw: byrhome.skill_byr_fetch_contents(
            output_path=output_dir,
            config_path=CONFIG_FILE,
            sleep_s=0.05,
            **kw,
        ),
        "byrdocs.skill_byrdocs_search": lambda **kw: byrdocs.skill_byrdocs_search(
            output_path=output_dir,
            timeout=25,
            **kw,
        ),
        "byrdocs.skill_byrdocs_download": lambda **kw: byrdocs.skill_byrdocs_download(
            output_path=str(AGENT_RUNS_DIR / "byrdocs_download"),
            config_path=str(CONFIG_FILE),
            timeout=45,
            **kw,
        ),
    }


def choose_skill(user_query: str, history: List[Dict[str, Any]], feedback: str = "") -> Dict[str, Any]:
    prompt = PROMPT_FILE.read_text(encoding="utf-8")
    state = {
        "user_query": user_query,
        "today": date.today().isoformat(),
        "date_parameter_rules": {
            "ddl": (
                "ddl 是起始日期 lower bound，必须是 today 或过去日期。"
                "最近 N 天/近两周表示从 today 往前推 N 天作为 ddl，不能写未来日期。"
            ),
            "examples": [
                {
                    "today": date.today().isoformat(),
                    "meaning": "最近两周",
                    "ddl": today_minus(14),
                },
                {
                    "today": date.today().isoformat(),
                    "meaning": "最近一周",
                    "ddl": today_minus(7),
                },
            ],
        },
        "already_called": [
            {
                "skill": x.get("skill"),
                "arguments": x.get("arguments"),
                "result": x.get("result"),
            }
            for x in history
        ],
        "feedback_from_pro": feedback,
    }
    content = deepseek_chat(
        FLASH_MODEL,
        [
            {"role": "system", "content": prompt},
            {"role": "user", "content": json.dumps(state, ensure_ascii=False)},
        ],
        max_tokens=1200,
    )
    decision = extract_json(content)
    decision.setdefault("action", "final")
    decision.setdefault("skill", "")
    decision.setdefault("arguments", {})
    return decision


def is_competition_query(user_query: str) -> bool:
    return any(word in user_query for word in ("竞赛", "比赛", "大赛", "挑战赛", "创新创业", "大创", "科创"))


def decision_issue(decision: Dict[str, Any]) -> str:
    if decision.get("action") != "call_skill":
        return ""
    skill = str(decision.get("skill") or "")
    if skill not in skill_registry():
        return f"skill 不存在：{skill}"
    args = decision.get("arguments") or {}
    if skill == "ucloud.skill_ucloud_recent_titles":
        module = str(args.get("module") or "")
        if module and module not in {"教务新闻", "服务通知"}:
            return f"ucloud_recent_titles 的 module 无效：{module}；只支持 教务新闻 或 服务通知。若要查学工/志愿/社团等内容，应改用微信公众号或其他已有 skill，不要把不存在的模块写进参数。"
        ddl = parse_iso_date(args.get("ddl"))
        if ddl and ddl > date.today():
            return f"ucloud_recent_titles 的 ddl 是未来日期 {ddl.isoformat()}；ddl 表示起始日期，查询最近/过去通知时必须不晚于 today={date.today().isoformat()}"
        if args.get("ddl") and ddl is None:
            return f"ucloud_recent_titles 的 ddl 日期格式无效：{args.get('ddl')}"
    if skill == "mybupt.skill_recent_titles":
        module = str(args.get("module") or "")
        valid_modules = {"校内新闻", "校内通知", "校内文件", "公示公告", "学术讲座", "规章制度", "办事指南"}
        if module and module not in valid_modules:
            return f"mybupt_recent_titles 的 module 无效：{module}；只支持 {sorted(valid_modules)}。"
        ddl = parse_iso_date(args.get("ddl"))
        if ddl and ddl > date.today():
            return f"mybupt_recent_titles 的 ddl 是未来日期 {ddl.isoformat()}；ddl 表示起始日期，必须不晚于 today={date.today().isoformat()}"
        if args.get("ddl") and ddl is None:
            return f"mybupt_recent_titles 的 ddl 日期格式无效：{args.get('ddl')}"
    if skill == "ucloud.skill_ucloud_fetch_contents":
        links = normalize_links(args.get("links"))
        bad = [x for x in links if "ucloud.bupt.edu.cn" not in x]
        if bad:
            return f"ucloud_fetch_contents 只能抓云邮链接；这些链接不属于云邮：{bad[:3]}。请按链接来源改用 mybupt.skill_fetch_contents、byrhome.skill_byr_fetch_contents 或 weixin.skill_wechat_mp_fetch_article。"
    if skill == "mybupt.skill_fetch_contents":
        links = normalize_links(args.get("links"))
        bad = [x for x in links if "my.bupt.edu.cn" not in x]
        if bad:
            return f"mybupt_fetch_contents 只能抓信息门户链接；这些链接不属于信息门户：{bad[:3]}。请按链接来源改用 ucloud.skill_ucloud_fetch_contents、byrhome.skill_byr_fetch_contents 或 weixin.skill_wechat_mp_fetch_article。"
    if skill == "byrhome.skill_byr_fetch_contents":
        links = normalize_links(args.get("links"))
        bad = [x for x in links if "bbs.byr.cn" not in x]
        if bad:
            return f"byr_fetch_contents 只能抓北邮人论坛链接；这些链接不属于论坛：{bad[:3]}。请按链接来源改用 mybupt.skill_fetch_contents、ucloud.skill_ucloud_fetch_contents 或 weixin.skill_wechat_mp_fetch_article。"
    if skill == "weixin.skill_wechat_mp_fetch_article":
        links = normalize_links(args.get("links"))
        bad = [x for x in links if "mp.weixin.qq.com" not in x]
        if bad:
            return f"wechat_mp_fetch_article 只能抓微信公众号文章链接；这些链接不属于微信：{bad[:3]}。请按链接来源改用 mybupt.skill_fetch_contents、ucloud.skill_ucloud_fetch_contents 或 byrhome.skill_byr_fetch_contents。"
    return ""


def repair_invalid_decision(
    user_query: str,
    history: List[Dict[str, Any]],
    decision: Dict[str, Any],
    issue: str,
) -> Dict[str, Any]:
    valid_skills = sorted(skill_registry().keys())
    skill_argument_guide = {
        "ucloud.skill_ucloud_recent_titles": ["ddl", "module", "max_pages", "page_size"],
        "ucloud.skill_ucloud_fetch_contents": ["links"],
        "ucloud.skill_ucloud_inform_news_recent": ["limit"],
        "mybupt.skill_recent_titles": ["ddl", "module", "max_pages"],
        "mybupt.skill_fetch_contents": ["links"],
        "mybupt.skill_search_titles": ["keyword", "module", "max_pages", "enough_count"],
        "byrhome.skill_byr_recent_titles": ["days", "boards", "max_pages"],
        "byrhome.skill_byr_fetch_contents": ["links"],
        "weixin.skill_wechat_mp_recent_titles": ["nickname_query", "limit"],
        "weixin.skill_wechat_mp_fetch_article": ["links"],
        "byrdocs.skill_byrdocs_search": ["keyword", "limit"],
        "byrdocs.skill_byrdocs_download": ["material_url", "material_urls"],
        "weather.get_weather": ["campus", "when"],
    }
    system = (
        "你是 BUPT_Agent 的工具选择修正模块。上游的 decision 有错误，可能是 skill 不存在、参数明显无效，或与最近调用重复空转。"
        "请根据用户问题、已调用历史、错误说明和原始 decision，改选一个最合适的已有 skill，并自行决定参数。"
        "不要按固定流程；参数如 ddl、days、limit、page_size 应根据问题类型和已有结果灵活判断。"
        "如果使用 ucloud.skill_ucloud_recent_titles，ddl 是起始日期，必须是 today 或过去日期；"
        "例如“最近两周”应使用 today 往前推约两周的日期，而不是未来日期；"
        "ddl 不是截止日期，也不是活动未来发生日期。"
        "max_pages 表示翻页次数，page_size 表示每页条数；标题抓取阶段优先给较大的 max_pages/page_size，先拿到足够大标题池再判断。"
        "ucloud.skill_ucloud_recent_titles 的 module 只能是 教务新闻 或 服务通知；教学通知、学院通知、信息门户等都不是有效参数。"
        "信息门户 skill 使用 mybupt.skill_recent_titles / mybupt.skill_search_titles / mybupt.skill_fetch_contents；"
        "模块只支持 校内新闻、校内通知、校内文件、公示公告、学术讲座、规章制度、办事指南。"
        "先抓足够的原始标题列表，再根据标题决定是否抓正文。"
        "fetch 类 skill 必须按链接来源选择：信息门户链接用 mybupt_fetch_contents，云邮链接用 ucloud_fetch_contents，论坛链接用 byr_fetch_contents，微信链接用 wechat_mp_fetch_article；不要把不同来源链接混进同一个 fetch skill。"
        "如果 issue 指出重复空转，优先避免再次选择相同 skill+相同参数；应换参数、换链接或换来源。"
        "来源优先级：用户明确说信息门户/门户/my.bupt 时优先 mybupt；实习优先北邮人论坛 JobInfo/ParttimeJob；竞赛优先云邮和信息门户，再论坛/公众号；志愿优先微信公众号，尤其志愿北邮、北邮阳光志愿者协会、北邮计算机元星火志协、北邮青年等。"
        "arguments 只能填写该 skill 支持的参数名（参考 skill_argument_guide）。"
        "只能使用 valid_skills 中的 skill。必须只返回工具选择 JSON，格式同 action/skill/arguments/current_task/reason/expected_info。"
    )
    payload = {
        "user_query": user_query,
        "today": date.today().isoformat(),
        "already_called": history,
        "invalid_decision": decision,
        "issue": issue,
        "valid_skills": valid_skills,
        "skill_argument_guide": skill_argument_guide,
    }
    try:
        content = deepseek_chat(
            FLASH_MODEL,
            [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            max_tokens=1200,
        )
        repaired = extract_json(content)
    except Exception:
        return decision
    repaired.setdefault("action", "final")
    repaired.setdefault("skill", "")
    repaired.setdefault("arguments", {})
    if repaired.get("action") == "call_skill" and repaired.get("skill") not in valid_skills:
        return decision
    return repaired


def is_repeated_decision(history: List[Dict[str, Any]], decision: Dict[str, Any], repeat_n: int = 2) -> bool:
    if decision.get("action") != "call_skill":
        return False
    skill = str(decision.get("skill") or "")
    args = decision.get("arguments") or {}
    if not history:
        return False
    recent = history[-repeat_n:]
    if len(recent) < repeat_n:
        return False
    for call in recent:
        if str(call.get("skill") or "") != skill:
            return False
        if (call.get("arguments") or {}) != args:
            return False
    return True


def ensure_valid_decision(user_query: str, history: List[Dict[str, Any]], decision: Dict[str, Any]) -> Dict[str, Any]:
    current = decision
    for _ in range(2):
        issue = decision_issue(current)
        if not issue and is_repeated_decision(history, current, repeat_n=2):
            issue = "与最近两轮调用完全重复，且没有新增信息，容易导致空转。请改用不同参数、不同链接或不同来源继续探索。"
        if not issue:
            return current
        repaired = repair_invalid_decision(user_query, history, current, issue)
        if repaired == current:
            return {
                "action": "final",
                "skill": "",
                "arguments": {},
                "current_task": "停止无效工具调用",
                "reason": issue,
                "expected_info": "",
            }
        current = repaired
    issue = decision_issue(current)
    if issue:
        return {
            "action": "final",
            "skill": "",
            "arguments": {},
            "current_task": "停止无效工具调用",
            "reason": issue,
            "expected_info": "",
        }
    return current


def execute_skill(decision: Dict[str, Any]) -> Dict[str, Any]:
    registry = skill_registry()
    skill = str(decision.get("skill") or "")
    if skill not in registry:
        raise AgentError(f"Unknown skill: {skill}")
    args = normalize_args(skill, decision.get("arguments") or {})
    if skill == "byrdocs.skill_byrdocs_download" and args.get("material_urls"):
        rows = []
        for url in args["material_urls"]:
            try:
                rows.append(registry[skill](material_url=url))
            except Exception as exc:
                rows.append({"url": url, "error": f"{type(exc).__name__}: {exc}"})
        result = {"skill": "byrdocs_download_many", "count": len(rows), "items": rows}
        return {
            "skill": skill,
            "arguments": args,
            "decision": decision,
            "result": compact_result(result),
        }
    result = registry[skill](**args)
    if skill in {
        "weixin.skill_wechat_mp_fetch_article",
        "mybupt.skill_fetch_contents",
        "ucloud.skill_ucloud_fetch_contents",
        "byrhome.skill_byr_fetch_contents",
    }:
        result = download_content_images(result)
    compact_max_items = 6
    compact_max_text = 600
    if skill in {"ucloud.skill_ucloud_recent_titles", "mybupt.skill_recent_titles", "mybupt.skill_search_titles", "weixin.skill_wechat_mp_recent_titles", "byrhome.skill_byr_recent_titles"}:
        compact_max_items = 30
        compact_max_text = 800
    if skill in {"weixin.skill_wechat_mp_fetch_article", "mybupt.skill_fetch_contents", "ucloud.skill_ucloud_fetch_contents", "byrhome.skill_byr_fetch_contents"}:
        compact_max_items = 8
        compact_max_text = 6000
    return {
        "skill": skill,
        "arguments": args,
        "decision": decision,
        "result": compact_result(result, max_items=compact_max_items, max_text=compact_max_text),
    }


def pro_analyze(user_query: str, history: List[Dict[str, Any]]) -> Dict[str, Any]:
    system = (
        "你是 BUPT_Agent 的分析与回答模块。你会收到用户问题和已调用 skill 的结果。"
        "请基于原始 skill 结果判断信息是否足够；如果不够，要说明下一步缺什么原始数据、应该换哪个已有来源/模块/账号/时间范围继续尝试。"
        "通常应先获取足够的标题/列表池，再挑最相关的链接抓正文；如果列表为空、标题太少、或参数明显异常，不能据此下结论。"
        "来源优先级规则：如果用户明确要求查“信息门户/门户/my.bupt”，必须优先尊重该来源，使用 mybupt 工具结果判断；"
        "实习/招聘优先北邮人论坛 JobInfo,ParttimeJob；竞赛/比赛优先云邮通知和信息门户，没有足够信息再查论坛和公众号；"
        "志愿/志愿活动优先微信公众号，尤其志愿北邮、北邮阳光志愿者协会、北邮计算机元星火志协、北邮日晞志愿者、北邮青年等。"
        "云邮 recent_titles 只支持 module=教务新闻 或 服务通知；信息门户请用 mybupt.skill_recent_titles / mybupt.skill_search_titles。"
        "如果当前历史没有覆盖该问题的首选来源，通常不应 final；应要求下一步查首选来源或补抓正文。"
        "核心原则：尽全力为用户解决问题。不要因为一两个来源没结果就结束；除非已经找到能回答用户的满意信息，"
        "或已经接近 10 分钟时间预算，否则应继续尝试其他已有 skill 的调用方式。"
        "不要要求调用不存在的关键词搜索 skill；信息门户可用 mybupt.skill_search_titles，其他来源应使用 recent_titles/fetch_contents 等工具获取原始列表或正文。"
        "重要：如果用户明确要求“下载”，而当前只完成了 byrdocs_search、还没有 byrdocs_download，"
        "则必须 need_more_skill=true，并在 next_need 中要求下载搜索结果里的若干 url。"
        "重要：对新闻、志愿活动、竞赛推荐、实习推荐、校园风景这类问题，"
        "如果目前只有标题列表，没有抓取正文内容，就必须继续调用 fetch_contents/fetch_article；"
        "最终答案需要包含信息来源 URL。只有用户明确提出要看校园风景、景色、图片或照片时，"
        "才可以提到 local_image_paths；其他场景不要把本地图片路径告诉用户。"
        "必须只返回 JSON："
        "{\"answer\":\"给用户的当前答案或最终答案\","
        "\"need_more_skill\":true/false,"
        "\"next_need\":\"如果还要工具，写清楚要查什么；否则为空\","
        "\"confidence\":\"high/medium/low\"}。"
        "回答要自然、简洁；如果资料来自搜索结果，要说明是根据当前抓到的信息整理。"
        "日期表达必须以 payload.today 为准；只有日期确实等于 today 才能写“今天”，否则只能写具体日期或相对截止。"
    )
    payload = {
        "user_query": user_query,
        "today": date.today().isoformat(),
        "skill_history": history,
    }
    content = deepseek_chat(
        analysis_model(),
        [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        max_tokens=4000,
    )
    try:
        obj = extract_json(content)
    except Exception:
        obj = {
            "answer": content.strip(),
            "need_more_skill": False,
            "next_need": "",
            "confidence": "low",
        }
    obj.setdefault("answer", "")
    obj.setdefault("need_more_skill", False)
    obj.setdefault("next_need", "")
    return obj


def review_source_priority_sufficiency(user_query: str, history: List[Dict[str, Any]]) -> Dict[str, Any]:
    system = (
        "你是 BUPT_Agent 的来源覆盖审查模块。请只基于用户问题和已调用 skill 历史判断是否已充分覆盖合理来源。"
        "来源优先级规则：如果用户明确要求查“信息门户/门户/my.bupt”，必须优先尊重该来源，使用 mybupt 工具结果判断；"
        "实习/招聘/内推优先北邮人论坛 JobInfo,ParttimeJob；竞赛/比赛/大创/科创优先云邮通知和信息门户，再论坛/公众号；"
        "志愿/志愿活动/志愿招募优先微信公众号，尤其志愿北邮、北邮阳光志愿者协会、北邮计算机元星火志协、北邮日晞志愿者、北邮青年等。"
        "云邮 recent_titles 只支持 module=教务新闻 或 服务通知；信息门户请用 mybupt.skill_recent_titles / mybupt.skill_search_titles。"
        "如果某类问题还没查首选来源，或者只在单一来源重复空转且没有具体可用信息，则 sufficient=false，并在 need_more 中写清楚下一步要用哪个已有 skill、账号/版面/模块、是否抓正文。"
        "不要建议不存在的 skill；信息门户可建议 mybupt.skill_search_titles，其他来源不要建议关键词搜索。"
        "只返回 JSON：{\"sufficient\":true/false,\"reason\":\"理由\",\"need_more\":\"如果不足，下一步怎么查\"}。"
    )
    payload = {
        "user_query": user_query,
        "today": date.today().isoformat(),
        "skill_history": history,
        "valid_skills": sorted(skill_registry().keys()),
    }
    try:
        content = deepseek_chat(
            analysis_model(),
            [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            max_tokens=1200,
        )
        obj = extract_json(content)
    except Exception as exc:
        return {
            "sufficient": False,
            "reason": f"来源覆盖审查失败，继续获取更多原始数据更稳妥：{type(exc).__name__}: {exc}",
            "need_more": "请继续换来源获取原始数据，避免只在一个来源里下结论。",
        }
    obj.setdefault("sufficient", False)
    obj.setdefault("reason", "")
    obj.setdefault("need_more", "")
    return obj


def needs_source_priority_followup(
    user_query: str,
    history: List[Dict[str, Any]],
    total_start: float,
    time_budget_seconds: float,
) -> str:
    if not history:
        return ""
    if not any(word in user_query for word in ["实习", "招聘", "内推", "竞赛", "比赛", "大赛", "大创", "科创", "志愿", "志愿者"]):
        return ""
    if time.perf_counter() - total_start >= time_budget_seconds:
        return ""
    review = review_source_priority_sufficiency(user_query, history)
    if bool(review.get("sufficient")):
        return ""
    return (
        f"来源覆盖审查认为当前数据仍不足：{review.get('reason') or review.get('need_more') or '需要继续换来源查原始数据'}。"
        f"{review.get('need_more') or '请根据来源优先级继续调用已有 skill 获取原始数据。'}"
    )


def polish_answer(
    user_query: str,
    answer: str,
    history: List[Dict[str, Any]],
    *,
    event_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
) -> str:
    if not answer.strip():
        return answer
    system = (
        "你是 BUPT_Agent 的最终答案润色模块。你的任务是把已有答案改写得更适合直接展示给用户。"
        "不能编造任何新事实、日期、链接或本地路径；只能基于原答案和工具历史整理表达。"
        "不要把仅在标题列表中出现、正文未确认的信息升级为推荐；如果原答案没有确认它仍可参加，就不要推荐。"
        "如果是志愿/竞赛/讲座/实习推荐，要把仍可能参加、仍可报名、后续批次可关注的事项放在最前面；"
        "已截止/已结束的事项只放到“已过期参考”里简短说明，不能当作主推荐。"
        "输出要自然、清楚、可行动，减少冗长过程感；保留必要来源 URL。"
        "日期表达必须以 payload.today 为准；只有日期确实等于 today 才能写“今天”，否则保留具体日期，不要把未来日期说成今天。"
        "除非用户明确要看校园风景、景色、图片或照片，否则不要列图片路径，也不要说明已下载图片。"
        "不要使用 emoji，不要用大段分隔线。"
        "只输出润色后的最终答案正文，不要输出 JSON，不要解释你如何润色。"
    )
    payload = {
        "user_query": user_query,
        "today": date.today().isoformat(),
        "draft_answer": answer,
        "skill_history": history,
    }
    def on_chunk(chunk: str) -> None:
        if event_callback:
            event_callback({"type": "polish_chunk", "content": chunk})

    content = deepseek_chat_stream(
        analysis_model(),
        [
            {"role": "system", "content": system},
            {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
        ],
        max_tokens=3000,
        chunk_callback=on_chunk,
    )
    return content.strip() or answer


def brief_event_result(call: Dict[str, Any], max_chars: int = 500) -> str:
    if call.get("error"):
        return str(call["error"])[:max_chars]
    result = call.get("result")
    if isinstance(result, dict):
        if result.get("items"):
            items = result.get("items") or []
            titles = []
            for item in items[:3]:
                if isinstance(item, dict):
                    titles.append(str(item.get("title") or item.get("subject") or item.get("url") or item)[:120])
                else:
                    titles.append(str(item)[:120])
            return f"返回 {len(items)} 条；" + "；".join(titles)
        if result.get("tables"):
            rows = []
            for table in result.get("tables") or []:
                if isinstance(table, dict):
                    rows.append(f"{table.get('table_type_name')} {table.get('wait_count')}桌")
            return "；".join(rows)[:max_chars]
    if isinstance(result, list):
        return "；".join(str(x) for x in result)[:max_chars]
    return json.dumps(result, ensure_ascii=False, default=str)[:max_chars]


def run_agent(
    user_query: str,
    *,
    max_steps: int = 4,
    verbose: bool = False,
    event_callback: Optional[Callable[[Dict[str, Any]], None]] = None,
    time_budget_seconds: float = 600.0,
) -> Dict[str, Any]:
    history: List[Dict[str, Any]] = []
    trace: List[Dict[str, Any]] = []
    feedback = ""
    total_start = time.perf_counter()
    final_obj: Dict[str, Any] = {
        "answer": "",
        "need_more_skill": True,
        "next_need": "",
    }
    def emit(event: Dict[str, Any]) -> None:
        if event_callback:
            event_callback(event)

    for step in range(1, max_steps + 1):
        if time.perf_counter() - total_start >= time_budget_seconds:
            final_obj["need_more_skill"] = False
            final_obj["next_need"] = ""
            break
        step_trace: Dict[str, Any] = {"step": step}
        step_start = time.perf_counter()
        emit({"type": "choose_started", "step": step, "message": f"第 {step} 轮：正在决定下一步要不要调用工具"})
        t0 = time.perf_counter()
        decision = choose_skill(user_query, history, feedback)
        decision = ensure_valid_decision(user_query, history, decision)
        step_trace["choose_seconds"] = round(time.perf_counter() - t0, 3)
        step_trace["chosen_action"] = decision.get("action")
        step_trace["chosen_skill"] = decision.get("skill")
        emit({
            "type": "decision",
            "step": step,
            "action": decision.get("action"),
            "skill": decision.get("skill"),
            "arguments": decision.get("arguments") or {},
            "task": decision.get("current_task") or "",
            "reason": decision.get("reason") or "",
            "choose_seconds": step_trace["choose_seconds"],
        })
        if verbose:
            print(
                f"[choose {step} {step_trace['choose_seconds']}s] "
                f"{json.dumps(decision, ensure_ascii=False)}",
                file=sys.stderr,
            )
        if decision.get("action") == "final":
            emit({"type": "analysis_started", "step": step, "message": "工具信息已足够，正在整理最终回答"})
            t0 = time.perf_counter()
            final_obj = pro_analyze(user_query, history)
            step_trace["pro_seconds"] = round(time.perf_counter() - t0, 3)
            content_need = "" if final_obj.get("need_more_skill") else needs_content_followup(user_query, history)
            source_need = "" if content_need or final_obj.get("need_more_skill") else needs_source_priority_followup(
                user_query, history, total_start, time_budget_seconds
            )
            exploration_need = "" if content_need or source_need or final_obj.get("need_more_skill") else needs_competition_followup(
                user_query, history, total_start, time_budget_seconds
            )
            if content_need or source_need or exploration_need:
                final_obj["need_more_skill"] = True
                final_obj["next_need"] = content_need or source_need or exploration_need
            step_trace["step_seconds"] = round(time.perf_counter() - step_start, 3)
            trace.append(step_trace)
            emit({
                "type": "analysis",
                "step": step,
                "need_more_skill": bool(final_obj.get("need_more_skill")),
                "next_need": final_obj.get("next_need") or "",
                "answer_preview": str(final_obj.get("answer") or "")[:220],
                "analysis_seconds": step_trace["pro_seconds"],
            })
            if not final_obj.get("need_more_skill"):
                break
            feedback = str(final_obj.get("next_need") or "")
            continue
        emit({
            "type": "skill_started",
            "step": step,
            "skill": decision.get("skill"),
            "message": f"正在调用 {decision.get('skill')}",
        })
        t0 = time.perf_counter()
        try:
            call = execute_skill(decision)
        except Exception as exc:
            call = {
                "skill": decision.get("skill"),
                "arguments": decision.get("arguments"),
                "decision": decision,
                "error": f"{type(exc).__name__}: {exc}",
            }
        step_trace["skill_seconds"] = round(time.perf_counter() - t0, 3)
        step_trace["skill_error"] = call.get("error")
        history.append(call)
        emit({
            "type": "skill_result",
            "step": step,
            "skill": call.get("skill"),
            "error": call.get("error") or "",
            "result_summary": brief_event_result(call),
            "skill_seconds": step_trace["skill_seconds"],
        })
        if verbose:
            print(
                f"[result {step} {step_trace['skill_seconds']}s] "
                f"{json.dumps(call, ensure_ascii=False)[:1600]}",
                file=sys.stderr,
            )
        emit({"type": "analysis_started", "step": step, "message": "正在根据工具结果判断信息是否足够"})
        t0 = time.perf_counter()
        final_obj = pro_analyze(user_query, history)
        step_trace["pro_seconds"] = round(time.perf_counter() - t0, 3)
        if needs_download_followup(user_query, history):
            download_decision = build_download_decision_from_history(history)
            if download_decision:
                if verbose:
                    print(f"[auto-download {step}] {json.dumps(download_decision, ensure_ascii=False)}", file=sys.stderr)
                emit({
                    "type": "auto_download_started",
                    "step": step,
                    "skill": download_decision.get("skill"),
                    "message": "用户要求下载，正在自动下载搜索到的资料",
                })
                t0 = time.perf_counter()
                try:
                    history.append(execute_skill(download_decision))
                except Exception as exc:
                    history.append({
                        "skill": download_decision.get("skill"),
                        "arguments": download_decision.get("arguments"),
                        "decision": download_decision,
                        "error": f"{type(exc).__name__}: {exc}",
                    })
                step_trace["auto_download_seconds"] = round(time.perf_counter() - t0, 3)
                emit({
                    "type": "auto_download_result",
                    "step": step,
                    "result_summary": brief_event_result(history[-1]),
                    "download_seconds": step_trace["auto_download_seconds"],
                })
                t0 = time.perf_counter()
                final_obj = pro_analyze(user_query, history)
                step_trace["post_download_pro_seconds"] = round(time.perf_counter() - t0, 3)
            else:
                final_obj["need_more_skill"] = True
                final_obj["next_need"] = "用户要求下载资料。请调用 byrdocs.skill_byrdocs_download，下载 byrdocs_search 结果中的前几个 url。"
        content_need = "" if final_obj.get("need_more_skill") else needs_content_followup(user_query, history)
        if content_need:
            final_obj["need_more_skill"] = True
            final_obj["next_need"] = content_need
        source_need = "" if final_obj.get("need_more_skill") else needs_source_priority_followup(
            user_query, history, total_start, time_budget_seconds
        )
        if source_need:
            final_obj["need_more_skill"] = True
            final_obj["next_need"] = source_need
        exploration_need = "" if final_obj.get("need_more_skill") else needs_competition_followup(
            user_query, history, total_start, time_budget_seconds
        )
        if exploration_need:
            final_obj["need_more_skill"] = True
            final_obj["next_need"] = exploration_need
        if verbose:
            print(f"[pro {step}] {json.dumps(final_obj, ensure_ascii=False)}", file=sys.stderr)
        step_trace["need_more_skill"] = bool(final_obj.get("need_more_skill"))
        step_trace["next_need"] = final_obj.get("next_need") or ""
        step_trace["step_seconds"] = round(time.perf_counter() - step_start, 3)
        trace.append(step_trace)
        emit({
            "type": "analysis",
            "step": step,
            "need_more_skill": bool(final_obj.get("need_more_skill")),
            "next_need": final_obj.get("next_need") or "",
            "answer_preview": str(final_obj.get("answer") or "")[:220],
            "analysis_seconds": step_trace.get("post_download_pro_seconds", step_trace["pro_seconds"]),
        })
        if not final_obj.get("need_more_skill"):
            break
        feedback = str(final_obj.get("next_need") or "")
    if final_obj.get("answer"):
        emit({"type": "polish_started", "message": "正在润色最终回答，让结论更清楚可读"})
        t0 = time.perf_counter()
        try:
            final_obj["answer"] = polish_answer(
                user_query,
                str(final_obj.get("answer") or ""),
                history,
                event_callback=event_callback,
            )
            polish_error = ""
        except Exception as exc:
            polish_error = f"{type(exc).__name__}: {exc}"
        polish_seconds = round(time.perf_counter() - t0, 3)
        emit({
            "type": "polish_result",
            "message": "最终回答润色完成" if not polish_error else "润色失败，使用原始回答",
            "polish_seconds": polish_seconds,
            "error": polish_error,
        })
    return {
        "query": user_query,
        "answer": final_obj.get("answer") or "",
        "need_more_skill": bool(final_obj.get("need_more_skill")),
        "next_need": final_obj.get("next_need") or "",
        "skill_history": history,
        "trace": trace,
        "total_seconds": round(time.perf_counter() - total_start, 3),
    }


def needs_download_followup(user_query: str, history: List[Dict[str, Any]]) -> bool:
    if "下载" not in user_query:
        return False
    searched = any(x.get("skill") == "byrdocs.skill_byrdocs_search" for x in history)
    downloaded = any(x.get("skill") == "byrdocs.skill_byrdocs_download" for x in history)
    return searched and not downloaded


def build_download_decision_from_history(history: List[Dict[str, Any]]) -> Dict[str, Any]:
    urls: List[str] = []
    for call in reversed(history):
        if call.get("skill") != "byrdocs.skill_byrdocs_search":
            continue
        result = call.get("result")
        if not isinstance(result, dict):
            continue
        for item in result.get("items") or []:
            if isinstance(item, dict) and item.get("url"):
                urls.append(str(item["url"]))
        break
    if not urls:
        return {}
    return {
        "action": "call_skill",
        "skill": "byrdocs.skill_byrdocs_download",
        "arguments": {"material_urls": urls[:3]},
        "current_task": "自动下载搜索到的 ByrDocs 文件",
        "reason": "用户明确要求下载，使用搜索结果中的原始 URL，避免模型改写链接。",
        "expected_info": "下载成功后的本地文件路径。",
    }


def review_competition_sufficiency(
    user_query: str,
    history: List[Dict[str, Any]],
) -> Dict[str, Any]:
    system = (
        "你是 BUPT_Agent 的竞赛信息充分性审查模块。"
        "你只能基于已调用 skill 返回的原始标题、链接、正文摘要等数据判断，不要臆测。"
        "如果已经有足够具体、可直接推荐给用户的近期竞赛信息，则 sufficient=true。"
        "如果信息只是泛泛建议、没有具体竞赛、标题列表为空或太小、参数明显异常，"
        "或还有合理的数据源、模块、账号、时间范围、正文抓取方式可尝试，则 sufficient=false。"
        "如果需要继续，请说明缺什么原始数据，并提出下一步应如何用已有 skill 获取；"
        "查多少天、取多少条、用哪个模块或账号都由你基于问题和历史灵活判断，不要固定写死。"
        "不要建议不存在的 skill；信息门户可建议 mybupt.skill_search_titles，其他来源不要建议关键词搜索。"
        "必须只返回 JSON："
        "{\"sufficient\":true/false,\"reason\":\"判断理由\",\"need_more\":\"如果不足，说明为什么要继续\"}。"
    )
    payload = {
        "user_query": user_query,
        "today": date.today().isoformat(),
        "skill_history": history,
        "valid_skills": sorted(skill_registry().keys()),
    }
    try:
        content = deepseek_chat(
            analysis_model(),
            [
                {"role": "system", "content": system},
                {"role": "user", "content": json.dumps(payload, ensure_ascii=False)},
            ],
            max_tokens=1000,
        )
        obj = extract_json(content)
    except Exception as exc:
        return {
            "sufficient": False,
            "reason": f"审查失败，继续获取原始数据更稳妥：{type(exc).__name__}: {exc}",
            "need_more": "需要继续获取更多原始数据。",
        }
    obj.setdefault("sufficient", False)
    obj.setdefault("reason", "")
    obj.setdefault("need_more", "")
    return obj


def needs_competition_followup(
    user_query: str,
    history: List[Dict[str, Any]],
    total_start: float,
    time_budget_seconds: float,
) -> str:
    if not is_competition_query(user_query):
        return ""
    if time.perf_counter() - total_start >= time_budget_seconds:
        return ""
    review = review_competition_sufficiency(user_query, history)
    if bool(review.get("sufficient")):
        return ""
    return (
        f"竞赛信息审查认为当前数据仍不足：{review.get('reason') or review.get('need_more') or '需要继续查原始数据'}。"
        "请继续调用已有 skill 获取原始数据。由你根据问题和历史灵活决定下一步 skill、模块、账号、天数和条数；"
        "不要使用不存在的 skill；信息门户可使用 mybupt.skill_search_titles，其他来源不要使用关键词搜索。"
    )


def needs_content_followup(user_query: str, history: List[Dict[str, Any]]) -> str:
    if not any(word in user_query for word in ["新闻", "活动", "志愿", "竞赛", "实习", "风景", "推荐"]):
        return ""
    if any(x.get("skill") in {
        "weixin.skill_wechat_mp_fetch_article",
        "mybupt.skill_fetch_contents",
        "ucloud.skill_ucloud_fetch_contents",
        "byrhome.skill_byr_fetch_contents",
    } for x in history):
        return ""
    last_skill = history[-1].get("skill") if history else ""
    if is_competition_query(user_query) and last_skill in {
        "weixin.skill_wechat_mp_recent_titles",
        "mybupt.skill_recent_titles",
        "mybupt.skill_search_titles",
        "ucloud.skill_ucloud_recent_titles",
        "byrhome.skill_byr_recent_titles",
    }:
        return ""
    if last_skill == "weixin.skill_wechat_mp_recent_titles":
        links = extract_links_from_history(history, "link")
        if links:
            content_target = "正文和图片" if any(word in user_query for word in ["风景", "景色", "美景", "图片", "照片"]) else "正文"
            return (
                "不能只根据公众号标题回答。请调用 weixin.skill_wechat_mp_fetch_article，"
                f"抓取最相关的 1-3 个链接{content_target}：{links[:3]}"
            )
    if last_skill == "ucloud.skill_ucloud_recent_titles":
        links = extract_links_from_history(history, "link")
        if links:
            return (
                "不能只根据云邮标题回答。请调用 ucloud.skill_ucloud_fetch_contents，"
                f"抓取最相关的 1-3 个链接正文：{links[:3]}"
            )
    if last_skill in {"mybupt.skill_recent_titles", "mybupt.skill_search_titles"}:
        links = extract_links_from_history(history, "link")
        if links:
            return (
                "不能只根据信息门户标题回答。请调用 mybupt.skill_fetch_contents，"
                f"抓取最相关的 1-3 个链接正文：{links[:3]}"
            )
    if last_skill == "byrhome.skill_byr_recent_titles":
        links = extract_links_from_history(history, "link")
        if links:
            return (
                "不能只根据论坛标题回答。请调用 byrhome.skill_byr_fetch_contents，"
                f"抓取最相关的 1-3 个帖子正文：{links[:3]}"
            )
    return ""


def extract_links_from_history(history: List[Dict[str, Any]], key: str) -> List[str]:
    links: List[str] = []
    for call in reversed(history):
        result = call.get("result")
        if not isinstance(result, dict):
            continue
        for item in result.get("items") or []:
            if isinstance(item, dict) and item.get(key):
                links.append(str(item[key]))
        if links:
            break
    return links


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="DeepSeek tool-using BUPT agent workflow")
    parser.add_argument("question", nargs="?", help="用户自然语言问题")
    parser.add_argument("--max-steps", type=int, default=4)
    parser.add_argument("--json", action="store_true", help="输出完整 JSON")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--batch-test", action="store_true", help="运行内置 8 个测试问题")
    args = parser.parse_args(argv)
    if args.batch_test:
        os.environ.setdefault("BUPT_AGENT_PROFILE", "flash_no_think")

    questions = [
        "我在沙河校区，今天天气怎么样？",
        "最近北邮有啥新闻吗？",
        "最近北邮有啥我可以参加的志愿活动吗？",
        "我最近有点想参加竞赛，能给我些推荐吗？",
        "能帮我看看最近有啥实习吗？",
        "能帮我下载些通信原理的往年考试题目吗？",
        "能帮我看看校园内最近有什么美丽的风景吗？",
    ]
    if not args.batch_test:
        if not args.question:
            parser.error("需要提供 question，或使用 --batch-test")
        questions = [args.question]

    outputs = []
    for q in questions:
        result = run_agent(q, max_steps=max(1, args.max_steps), verbose=args.verbose)
        outputs.append(result)
        if args.json or args.batch_test:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print(result["answer"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
