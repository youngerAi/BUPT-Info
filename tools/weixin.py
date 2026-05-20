"""
微信公众号后台（mp.weixin.qq.com）接口封装。

依赖：已在浏览器登录公众号后台，从 URL 取 ``token``，并复制整段 ``Cookie``。
配置：`tools/api.config` 中 `[wechat_mp]` 的 ``token``、``cookie``。
也可用环境变量 ``WECHAT_MP_TOKEN``、``WECHAT_MP_COOKIE`` 覆盖。

接口说明（与 `Linux/WeChatCrawler-master/WeChatUrlCrawler.py` 一致）：
- ``GET /cgi-bin/searchbiz``：按关键字搜索公众号，得到 ``fakeid``、``nickname``、``alias``
- ``GET /cgi-bin/appmsgpublish``：按 ``fakeid`` 拉已群发/发布的文章列表（标题、链接等）
"""

from __future__ import annotations

import argparse
import configparser
import json
import os
import random
import re
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urljoin

import requests

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None  # type: ignore[misc, assignment]

TOOLS_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(__file__).resolve().parents[1] / "data"
DEFAULT_CONFIG = TOOLS_DIR / "api.config"

# ---------------------------------------------------------------------------
# 本项目重点关注的一批校内公众号（后台 searchbiz 用名称关键字检索）
# ---------------------------------------------------------------------------
BUPT_PROJECT_WECHAT_ACCOUNTS: Tuple[str, ...] = (
    "北京邮电大学",
    "北京邮电大学体育部",
    "北京邮电大学学生处",
    "北邮研究生招生",
    "北邮信息与通信工程学院",
    "北邮研究生院",
    "北邮电子工程学院",
    "北邮后勤部",
    "北京邮电大学经济管理学院",
    "北京邮电大学学生会",
    "北京邮电大学资助中心",
    "北京邮电大学人文学院",
    "北邮集成电路学院",
    "北京邮电大学未来学院",
    "北邮微教务",
    "北邮青年",
    "志愿北邮",
    "北邮表白墙",
    "邮AI",
    "北京邮电大学国际学院",
    "北邮网络空间安全学院",
    "北京邮电大学研究生会",
    "北京邮电大学医院",
    "北邮校友总会",
    "北邮数媒",
    "北京邮电大学工会",
    "北邮计语",
    "北邮计算机元星火志协",
    "北邮数学科学学院",
    "北京邮电大学卓越工程师学院",
    "北邮马院",
    "北邮智能工程与自动化学院",
    "北邮学生社团",
    "北邮阳光邮子",
    "北邮美育",
    "北邮蓝图",
    "北邮物理科学与技术学院",
    "BUPT IS YOUTH",
    "RCS of BUPT",
    "北邮阳光志愿者协会",
    "北邮研工",
    "北邮微生活",
    "北邮日晞志愿者",
    "北邮鸿雁青年志协",
    "北邮电子志协",
    "北邮源AI志协",
    "仝老师",
)

BASE = "https://mp.weixin.qq.com"
SEARCH_BIZ = BASE + "/cgi-bin/searchbiz"
APPMSG_PUBLISH = BASE + "/cgi-bin/appmsgpublish"

USER_AGENT_LIST = [
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/18.5 Safari/605.1.15",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36",
]


def _safe_slug(text: str) -> str:
    s = re.sub(r"[^0-9A-Za-z._-]+", "_", (text or "").strip())
    return s.strip("._-") or "wechat"


def _save_result_json(
    data: Dict[str, Any], filename_prefix: str, output_path: Optional[str]
) -> str:
    target_dir = DATA_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    if output_path:
        path = Path(output_path)
        if path.is_dir() or str(output_path).endswith("/"):
            target_dir = path
            target_dir.mkdir(parents=True, exist_ok=True)
            file_path = (
                target_dir
                / f"{filename_prefix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
            )
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            file_path = path
    else:
        file_path = (
            target_dir
            / f"{filename_prefix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        )
    file_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(file_path)


def load_wechat_mp_credentials(config_path: Optional[Path] = None) -> Tuple[str, str]:
    token = (os.environ.get("WECHAT_MP_TOKEN") or "").strip()
    cookie = (os.environ.get("WECHAT_MP_COOKIE") or "").strip()
    if token and cookie:
        return token, cookie
    path = Path(config_path or DEFAULT_CONFIG)
    if not path.is_file():
        raise RuntimeError(f"缺少配置：{path} 或环境变量 WECHAT_MP_TOKEN / WECHAT_MP_COOKIE")
    cp = configparser.ConfigParser(interpolation=None)
    cp.read(path, encoding="utf-8")
    if "wechat_mp" not in cp:
        raise RuntimeError(f"{path} 中缺少 [wechat_mp]（token / cookie）")
    token = cp["wechat_mp"].get("token", "").strip()
    cookie = cp["wechat_mp"].get("cookie", "").strip()
    if not token or not cookie:
        raise RuntimeError(f"{path} [wechat_mp] 请填写 token 与 cookie")
    return token, cookie


def _headers(cookie: str, referer: str) -> Dict[str, str]:
    return {
        "Accept": "*/*",
        "Cookie": cookie,
        "Referer": referer,
        "User-Agent": random.choice(USER_AGENT_LIST),
        "X-Requested-With": "XMLHttpRequest",
    }


def search_biz(
    query: str,
    *,
    token: Optional[str] = None,
    cookie: Optional[str] = None,
    begin: int = 0,
    count: int = 10,
    config_path: Optional[Path] = None,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    """调用 ``searchbiz``，返回接口 JSON。"""
    if token is None or cookie is None:
        t, c = load_wechat_mp_credentials(config_path)
        token = token or t
        cookie = cookie or c
    referer = f"{BASE}/cgi-bin/home?t=home/index&lang=zh_CN&token={token}"
    params = {
        "action": "search_biz",
        "begin": str(begin),
        "count": str(count),
        "query": query.strip(),
        "token": token,
        "lang": "zh_CN",
        "f": "json",
        "ajax": "1",
    }
    r = requests.get(
        SEARCH_BIZ,
        headers=_headers(cookie, referer),
        params=params,
        timeout=timeout,
    )
    r.raise_for_status()
    return r.json()


def pick_account_from_search(query: str, search_json: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """从 searchbiz 返回的 list 中选最贴近查询名称的一条。"""
    base_resp = search_json.get("base_resp") or {}
    if base_resp.get("ret") not in (0, "0", None):
        return None
    items = search_json.get("list") or []
    if not items:
        return None
    q = query.strip()
    for it in items:
        nick = (it.get("nickname") or "").strip()
        if nick == q:
            return it
    for it in items:
        nick = (it.get("nickname") or "").strip()
        if q in nick or nick in q:
            return it
    return items[0]


def _extract_links_from_publish_page(obj: Dict[str, Any]) -> List[Dict[str, Any]]:
    publish_page_raw = obj.get("publish_page")
    if not publish_page_raw:
        return []
    publish_page = (
        json.loads(publish_page_raw)
        if isinstance(publish_page_raw, str)
        else publish_page_raw
    )
    rows: List[Dict[str, Any]] = []
    for item in publish_page.get("publish_list", []) or []:
        publish_info_raw = item.get("publish_info")
        if not publish_info_raw:
            continue
        publish_info = (
            json.loads(publish_info_raw)
            if isinstance(publish_info_raw, str)
            else publish_info_raw
        )
        for art in publish_info.get("appmsgex", []) or []:
            rows.append(
                {
                    "title": art.get("title", ""),
                    "link": art.get("link", ""),
                    "create_time": art.get("create_time", ""),
                    "update_time": art.get("update_time", ""),
                    "cover": art.get("cover", ""),
                }
            )
    return rows


def fetch_appmsgpublish_page(
    fakeid: str,
    *,
    token: Optional[str] = None,
    cookie: Optional[str] = None,
    begin: int = 0,
    count: int = 5,
    search_query: str = "",
    config_path: Optional[Path] = None,
    timeout: float = 30.0,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """拉取一页群发文章列表。"""
    if token is None or cookie is None:
        t, c = load_wechat_mp_credentials(config_path)
        token = token or t
        cookie = cookie or c
    referer = (
        f"{BASE}/cgi-bin/appmsg?t=media/appmsg_edit_v2&action=edit&isNew=1&type=77"
        f"&createType=0&token={token}&lang=zh_CN"
    )
    params = {
        "sub": "list",
        "search_field": "null",
        "begin": str(begin),
        "count": str(count),
        "query": search_query,
        "fakeid": fakeid,
        "type": "101_1",
        "free_publish_type": "1",
        "sub_action": "list_ex",
        "token": token,
        "lang": "zh_CN",
        "f": "json",
        "ajax": "1",
    }
    r = requests.get(
        APPMSG_PUBLISH,
        headers=_headers(cookie, referer),
        params=params,
        timeout=timeout,
    )
    r.raise_for_status()
    obj = r.json()
    rows = _extract_links_from_publish_page(obj)
    return obj, rows


def list_recent_article_rows(
    nickname_query: str,
    limit: int,
    *,
    per_page: int = 8,
    sleep_s: float = 0.2,
    max_pages: int = 80,
    config_path: Optional[Path] = None,
    timeout: float = 30.0,
) -> Tuple[Dict[str, Any], List[Dict[str, Any]]]:
    """
    搜索公众号后分页拉取群发列表，直到凑够 ``limit`` 条或没有更多。
    """
    lim = max(1, int(limit))
    pp = max(1, min(10, int(per_page)))
    token, cookie = load_wechat_mp_credentials(config_path)
    sj = search_biz(
        nickname_query,
        token=token,
        cookie=cookie,
        count=10,
        config_path=config_path,
        timeout=timeout,
    )
    picked = pick_account_from_search(nickname_query, sj)
    if not picked or not picked.get("fakeid"):
        meta = {
            "query": nickname_query.strip(),
            "matched_nickname": None,
            "matched_fakeid": None,
            "matched_alias": None,
            "error": "searchbiz 未找到公众号或未返回 fakeid",
            "search_base_resp": (sj.get("base_resp") or {}),
        }
        return meta, []
    fakeid = picked["fakeid"]
    meta: Dict[str, Any] = {
        "query": nickname_query.strip(),
        "matched_nickname": picked.get("nickname"),
        "matched_fakeid": fakeid,
        "matched_alias": picked.get("alias"),
        "search_base_resp": (sj.get("base_resp") or {}),
    }
    collected: List[Dict[str, Any]] = []
    begin = 0
    pages = 0
    while len(collected) < lim and pages < max_pages:
        _, rows = fetch_appmsgpublish_page(
            fakeid,
            token=token,
            cookie=cookie,
            begin=begin,
            count=pp,
            search_query="",
            config_path=config_path,
            timeout=timeout,
        )
        if not rows:
            break
        for row in rows:
            if len(collected) >= lim:
                break
            collected.append(
                {
                    "title": row.get("title") or "",
                    "link": row.get("link") or "",
                    "create_time": row.get("create_time", ""),
                    "update_time": row.get("update_time", ""),
                    "cover": row.get("cover", ""),
                }
            )
        if len(rows) < pp:
            break
        begin += pp
        pages += 1
        time.sleep(max(0.0, float(sleep_s)))
    meta["pages_fetched"] = pages
    meta["fetched_count"] = len(collected)
    return meta, collected


def fetch_mp_article_public(url: str, timeout: float = 30.0) -> Dict[str, Any]:
    """
    抓取已群发文章的公开页（``mp.weixin.qq.com/s/...``）正文与图片链接。
    不经过后台 cookie；部分文章可能需微信内打开，会体现在 error 或内容缺失中。
    """
    if BeautifulSoup is None:
        raise RuntimeError("需要 beautifulsoup4：pip install beautifulsoup4")
    u = (url or "").strip()
    if "mp.weixin.qq.com" not in u:
        raise ValueError("仅支持 mp.weixin.qq.com 下的文章链接")
    headers = {
        "User-Agent": random.choice(USER_AGENT_LIST),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh-Hans;q=0.9",
    }
    r = requests.get(u, headers=headers, timeout=timeout, allow_redirects=True)
    r.raise_for_status()
    # WeChat article pages are UTF-8; apparent_encoding can mis-detect and
    # produce mojibake for Chinese titles/text.
    r.encoding = "utf-8"
    soup = BeautifulSoup(r.text or "", "html.parser")
    title = ""
    t1 = soup.select_one("#activity-name")
    if t1:
        title = t1.get_text(strip=True)
    if not title:
        og = soup.select_one('meta[property="og:title"]')
        if og and og.get("content"):
            title = (og.get("content") or "").strip()
    account = ""
    n1 = soup.select_one("#js_name")
    if n1:
        account = n1.get_text(strip=True)
    wrap = soup.select_one("#js_content") or soup.select_one("#js_article")
    text = ""
    image_urls: List[str] = []
    if wrap:
        text = wrap.get_text("\n", strip=True)[:100_000]
        for img in wrap.select("img"):
            src = (img.get("data-src") or img.get("src") or "").strip()
            if not src:
                continue
            full = urljoin(BASE, src) if src.startswith("/") else src
            if full not in image_urls:
                image_urls.append(full)
    return {
        "url": u,
        "final_url": r.url,
        "title": title,
        "account_name": account,
        "text": text,
        "image_urls": image_urls,
    }


def skill_wechat_mp_recent_titles(
    nickname_query: str,
    limit: int = 10,
    output_path: Optional[str] = None,
    per_page: int = 8,
    sleep_s: float = 0.2,
    config_path: Optional[Path] = None,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    """爬取某公众号最近 n 条群发文标题与链接（需后台 token/cookie）。"""
    lim = max(1, int(limit))
    meta, items = list_recent_article_rows(
        nickname_query,
        lim,
        per_page=per_page,
        sleep_s=sleep_s,
        config_path=config_path,
        timeout=timeout,
    )
    payload = {
        "skill": "wechat_mp_recent_titles",
        "input": {"nickname_query": nickname_query.strip(), "limit": lim},
        "count": len(items),
        "meta": meta,
        "items": items,
    }
    out = _save_result_json(
        payload,
        filename_prefix=f"wechat_mp_titles_{_safe_slug(nickname_query)}_{lim}",
        output_path=output_path,
    )
    payload["output_file"] = out
    return payload


def skill_wechat_mp_fetch_article(
    links: str | List[str],
    output_path: Optional[str] = None,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    """按公开链接抓取单篇或多篇正文与图片（不需要后台 cookie）。"""
    if isinstance(links, str):
        url_list = [x.strip() for x in links.split(",") if x.strip()]
    else:
        url_list = [x.strip() for x in links if x and str(x).strip()]
    if not url_list:
        raise ValueError("links 为空")
    rows: List[Dict[str, Any]] = []
    for u in url_list:
        try:
            rows.append(fetch_mp_article_public(u, timeout=timeout))
        except Exception as e:
            rows.append({"url": u, "error": str(e)})
    payload = {
        "skill": "wechat_mp_fetch_article",
        "input": {"links": url_list},
        "count": len(rows),
        "items": rows,
    }
    out = _save_result_json(
        payload,
        filename_prefix="wechat_mp_article",
        output_path=output_path,
    )
    payload["output_file"] = out
    return payload


def probe_public_account(
    nickname_query: str,
    *,
    config_path: Optional[Path] = None,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    """搜索公众号并尝试拉一页文章，用于连通性检测。"""
    token, cookie = load_wechat_mp_credentials(config_path)
    sj = search_biz(
        nickname_query,
        token=token,
        cookie=cookie,
        count=10,
        config_path=config_path,
        timeout=timeout,
    )
    br = sj.get("base_resp") or {}
    picked = pick_account_from_search(nickname_query, sj)
    out: Dict[str, Any] = {
        "query": nickname_query,
        "search_ret": br.get("ret"),
        "search_err_msg": br.get("err_msg"),
        "matched_nickname": None,
        "matched_fakeid": None,
        "matched_alias": None,
        "articles_on_first_page": 0,
        "sample_titles": [],
        "ok": False,
        "error": None,
    }
    if not picked:
        out["error"] = "searchbiz 无结果或与 ret 异常"
        return out
    out["matched_nickname"] = picked.get("nickname")
    out["matched_fakeid"] = picked.get("fakeid")
    out["matched_alias"] = picked.get("alias")
    fakeid = picked.get("fakeid")
    if not fakeid:
        out["error"] = "未返回 fakeid"
        return out
    try:
        _, rows = fetch_appmsgpublish_page(
            fakeid,
            token=token,
            cookie=cookie,
            begin=0,
            count=5,
            config_path=config_path,
            timeout=timeout,
        )
        out["articles_on_first_page"] = len(rows)
        out["sample_titles"] = [x.get("title") or "" for x in rows[:3]]
        out["ok"] = len(rows) > 0
        if not out["ok"]:
            out["error"] = "appmsgpublish 首屏无文章（可能无群发或权限/参数限制）"
    except Exception as e:
        out["error"] = str(e)
    return out


def skill_wechat_mp_probe_accounts(
    names: List[str],
    output_path: Optional[str] = None,
    config_path: Optional[Path] = None,
    sleep_s: float = 0.35,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    """批量探测公众号是否可搜索并可拉文章列表。"""
    rows = []
    for name in names:
        name = name.strip()
        if not name:
            continue
        rows.append(probe_public_account(name, config_path=config_path, timeout=timeout))
        time.sleep(max(0.0, sleep_s))
    ok_count = sum(1 for x in rows if x.get("ok"))
    payload = {
        "skill": "wechat_mp_probe_accounts",
        "input": {"count": len(names)},
        "summary": {"total": len(rows), "ok": ok_count, "fail": len(rows) - ok_count},
        "items": rows,
    }
    if output_path:
        p = Path(output_path)
        if p.is_dir() or str(output_path).endswith("/"):
            p.mkdir(parents=True, exist_ok=True)
            out_file = (
                p
                / f"wechat_mp_probe_{time.strftime('%Y%m%d_%H%M%S')}.json"
            )
        else:
            p.parent.mkdir(parents=True, exist_ok=True)
            out_file = p
        out_file.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        payload["output_file"] = str(out_file)
    return payload


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="微信公众号后台 searchbiz / appmsgpublish 探测")
    p.add_argument("--config", type=Path, default=None)
    p.add_argument("--probe-one", default="", help="只探测一个公众号名称")
    p.add_argument("--out", default="", help="JSON 输出路径")
    args = p.parse_args(argv)

    names_default = list(BUPT_PROJECT_WECHAT_ACCOUNTS)

    cfg = args.config or DEFAULT_CONFIG
    try:
        if args.probe_one.strip():
            r = probe_public_account(args.probe_one.strip(), config_path=cfg)
            print(json.dumps(r, ensure_ascii=False, indent=2))
            return 0 if r.get("ok") else 1
        out = skill_wechat_mp_probe_accounts(
            names_default,
            output_path=args.out or str(DATA_DIR / "wechat_mp_probe_latest.json"),
            config_path=cfg,
        )
        print(json.dumps(out["summary"], ensure_ascii=False, indent=2))
        if out.get("output_file"):
            print("saved:", out["output_file"], file=sys.stderr)
        fails = [x for x in out["items"] if not x.get("ok")]
        if fails:
            print("\n失败条目:", file=sys.stderr)
            for x in fails:
                print(
                    f"  - {x.get('query')}: {x.get('error') or 'ok=false'}",
                    file=sys.stderr,
                )
        return 0 if out["summary"]["fail"] == 0 else 2
    except Exception as e:
        print(f"错误: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
