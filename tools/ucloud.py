from __future__ import annotations

import argparse
import getpass
import html as html_module
import json
import os
import re
import sys
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlparse

import requests

DATA_DIR = Path(__file__).resolve().parents[1] / "data"
_TOOLS_DIR = Path(__file__).resolve().parent

_extract_article_payload_fn: Optional[Any] = None


def _get_extract_article_payload():
    """确保与 ucloud 同目录的 mybupt 可被导入（Notebook 下 `from tools import ucloud` 时顶层 mybupt 不在 sys.path）。"""
    global _extract_article_payload_fn
    if _extract_article_payload_fn is not None:
        return _extract_article_payload_fn
    td = str(_TOOLS_DIR)
    if td not in sys.path:
        sys.path.insert(0, td)
    try:
        from mybupt import _extract_article_payload
    except ModuleNotFoundError:
        from bs4 import BeautifulSoup

        def _extract_article_payload(html: str, page_url: str = "") -> Dict[str, Any]:
            soup = BeautifulSoup(html or "", "html.parser")
            title = ""
            if soup.title:
                title = soup.title.get_text(" ", strip=True)
            text = soup.get_text("\n", strip=True)[:100_000]
            image_urls: List[str] = []
            all_links: List[str] = []
            download_links: List[str] = []
            seen_images: set[str] = set()
            seen_links: set[str] = set()
            download_suffixes = (
                ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
                ".zip", ".rar", ".7z",
            )
            for img in soup.select("img"):
                src = (img.get("src") or img.get("data-src") or "").strip()
                if not src:
                    continue
                full = urljoin(page_url, src)
                if full not in seen_images:
                    seen_images.add(full)
                    image_urls.append(full)
            for a in soup.select("a[href]"):
                href = (a.get("href") or "").strip()
                if not href:
                    continue
                full = urljoin(page_url, href)
                if full not in seen_links:
                    seen_links.add(full)
                    all_links.append(full)
                if full.lower().split("?", 1)[0].endswith(download_suffixes):
                    download_links.append(full)
            return {
                "title": title,
                "text": text,
                "image_urls": image_urls,
                "download_links": download_links,
                "all_links": all_links,
            }

    _extract_article_payload_fn = _extract_article_payload
    return _extract_article_payload

# CAS service must match what apiucloud accepts for grant_type=third (see frontend).
DEFAULT_SERVICE = "https://ucloud.bupt.edu.cn"

UCLOUD_API_ORIGIN = "https://apiucloud.bupt.edu.cn"
OAUTH_BASIC_HEADER = "Basic cG9ydGFsOnBvcnRhbF9zZWNyZXQ="
DEFAULT_TENANT_ID = "000000"


def cas_login_url(service: str) -> str:
    return "https://auth.bupt.edu.cn/authserver/login?service=" + quote(service, safe="")


def _parse_login_form(html: str) -> Tuple[str, str]:
    m_ex = re.search(r'name="execution"\s+value="([^"]+)"', html)
    m_ty = re.search(r'name="type"\s+value="([^"]+)"', html)
    if not m_ex:
        raise RuntimeError("未找到 execution 字段，页面可能不是 CAS 登录页或已改版。")
    execution = m_ex.group(1)
    typ = m_ty.group(1) if m_ty else "username_password"
    return execution, typ


def _looks_need_captcha(html: str) -> bool:
    lowered = html.lower()
    if "captcha" in lowered and ("验证码" in html or "validation code" in lowered):
        return True
    return False


def _looks_logged_in(resp: requests.Response) -> bool:
    if "ticket=" in resp.url or "ticket%3d" in resp.url.lower():
        return True
    host = urlparse(resp.url).netloc.lower()
    if host.endswith("ucloud.bupt.edu.cn"):
        return True
    return False


def cas_service_ticket(
    username: str,
    password: str,
    service: str = DEFAULT_SERVICE,
    timeout: float = 30.0,
    verify: bool = True,
) -> str:
    """POST CAS，从首跳 Location 取 ST（勿先访问 ucloud 消费 ticket）。"""
    service = service.strip()
    login_url = cas_login_url(service)
    s = requests.Session()
    s.verify = verify
    s.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
    )
    r = s.get(login_url, allow_redirects=True, timeout=timeout)
    r.raise_for_status()
    execution, typ = _parse_login_form(r.text)
    s.headers["Referer"] = r.url
    data = {
        "username": username,
        "password": password,
        "type": typ,
        "execution": execution,
        "_eventId": "submit",
        "submit": "LOGIN",
    }
    r2 = s.post(r.url, data=data, allow_redirects=False, timeout=timeout)
    if r2.status_code not in (200, 302, 303, 307, 301):
        r2.raise_for_status()
    if r2.status_code == 200 and "name=\"execution\"" in r2.text:
        msg = None
        m = re.search(r'id="msg"\s*>\s*([^<]{1,200})', r2.text)
        if m:
            msg = m.group(1).strip()
        need = _looks_need_captcha(r2.text)
        raise RuntimeError("CAS 未通过。" + (f" {msg}" if msg else "") + (" 可能需要验证码。" if need else ""))
    loc = r2.headers.get("Location", "")
    if not loc:
        raise RuntimeError("CAS 未返回重定向，无 ticket。")
    if not loc.startswith("http"):
        loc = urljoin(r2.url, loc)
    q = parse_qs(urlparse(loc).query)
    tickets = q.get("ticket", [])
    if not tickets or not tickets[0]:
        raise RuntimeError("重定向 URL 中无 ticket 参数。")
    return tickets[0]


def oauth_token_from_ticket(
    ticket: str, timeout: float = 30.0, verify: bool = True
) -> Dict[str, Any]:
    url = f"{UCLOUD_API_ORIGIN}/ykt-basics/oauth/token"
    headers = {
        "Authorization": OAUTH_BASIC_HEADER,
        "Tenant-Id": DEFAULT_TENANT_ID,
        "Content-Type": "application/x-www-form-urlencoded",
        "Accept": "application/json",
    }
    r = requests.post(
        url,
        data=f"grant_type=third&ticket={ticket}",
        headers=headers,
        timeout=timeout,
        verify=verify,
    )
    if r.status_code >= 400:
        r.raise_for_status()
    return r.json()


def news_newest(
    access_token: str,
    news_type: int = 1,
    size: Optional[int] = None,
    timeout: float = 30.0,
    verify: bool = True,
) -> Dict[str, Any]:
    """
    资讯/新闻列表。首页逻辑：type=1 为服务通知，type=2 为教务（与前端 getHomeNewest 一致）。
    """
    url = f"{UCLOUD_API_ORIGIN}/blade-portal/news/newest"
    params: Dict[str, Any] = {"type": news_type}
    if size is not None:
        params["size"] = size
    headers = {
        "Blade-Auth": access_token,
        "Tenant-Id": DEFAULT_TENANT_ID,
        "Accept": "application/json",
    }
    r = requests.get(url, headers=headers, params=params, timeout=timeout, verify=verify)
    r.raise_for_status()
    return r.json()


def login(
    username: str,
    password: str,
    service: str = DEFAULT_SERVICE,
    timeout: float = 30.0,
    verify: bool = True,
) -> requests.Session:
    login_url = cas_login_url(service)
    s = requests.Session()
    s.verify = verify
    s.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/123.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
    )

    r = s.get(login_url, allow_redirects=True, timeout=timeout)
    r.raise_for_status()
    execution, typ = _parse_login_form(r.text)

    s.headers["Referer"] = r.url
    data = {
        "username": username,
        "password": password,
        "type": typ,
        "execution": execution,
        "_eventId": "submit",
        "submit": "LOGIN",
    }

    r2 = s.post(r.url, data=data, allow_redirects=True, timeout=timeout)
    if r2.status_code >= 400 and r2.status_code != 401:
        r2.raise_for_status()

    if _looks_logged_in(r2):
        return s

    msg = None
    for pat in [
        r'id="msg"\s*>\s*([^<]{1,200})\s*<',
        r"<p[^>]*>([^<]{1,200})</p>",
        r'class="errors"[^>]*>\s*([^<]{1,200})\s*<',
    ]:
        m = re.search(pat, r2.text)
        if m:
            msg = m.group(1).strip()
            if msg:
                break

    need_captcha = _looks_need_captcha(r2.text)
    hint = f" 提示：{msg}" if msg else ""
    if need_captcha:
        raise RuntimeError("登录未成功，可能需要验证码/二次验证。" + hint)
    raise RuntimeError("登录失败，仍停留在 CAS 登录页。" + hint)


def _load_config(path: str) -> Tuple[str, str, str]:
    import configparser

    cp = configparser.ConfigParser()
    cp.read(path, encoding="utf-8")
    sec = cp["ucloud"]
    return (
        sec["username"].strip(),
        sec["password"],
        sec.get("service", DEFAULT_SERVICE).strip(),
    )


def _safe_slug(text: str) -> str:
    text = text.strip().lower()
    text = re.sub(r"[^a-z0-9]+", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    return text or "result"


def _parse_item_date(value: str) -> Optional[date]:
    if not value:
        return None
    s = value.strip()
    for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y.%m.%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _save_result_json(
    data: dict[str, Any], filename_prefix: str, output_path: Optional[str]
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


def consulting_href(rec_id: int, treeid: int, news_type: int) -> str:
    q = {"id": rec_id, "treeid": treeid, "type": news_type}
    return f"https://ucloud.bupt.edu.cn/#/consulting?{urlencode(q)}"


MODULE_LABEL = {
    "service_notice": "服务通知",
    "jw_news": "教务新闻",
}

MODULE_ALIASES = {
    "服务通知": "service_notice",
    "service_notice": "service_notice",
    "service": "service_notice",
    "教务新闻": "jw_news",
    "教务": "jw_news",
    "jw_news": "jw_news",
    "jw": "jw_news",
}

NEWS_TYPE_BY_KEY = {
    "service_notice": 1,
    "jw_news": 2,
}


@dataclass
class UcloudNewsSection:
    label: str
    news_type: int
    api_list: str


def _normalize_ucloud_module(module: str) -> Tuple[str, UcloudNewsSection]:
    key = MODULE_ALIASES.get(module.strip(), MODULE_ALIASES.get(module.strip().lower(), ""))
    if not key:
        opts = ", ".join(MODULE_LABEL.values())
        raise ValueError(f"Unsupported module: {module}. Use: {opts}")
    nt = NEWS_TYPE_BY_KEY[key]
    sec = UcloudNewsSection(
        label=MODULE_LABEL[key],
        news_type=nt,
        api_list=f"{UCLOUD_API_ORIGIN}/blade-portal/news/list",
    )
    return key, sec


def news_list_page(
    access_token: str,
    news_type: int,
    current: int,
    size: int,
    *,
    timeout: float = 30.0,
    verify: bool = True,
) -> Dict[str, Any]:
    url = f"{UCLOUD_API_ORIGIN}/blade-portal/news/list"
    headers = {
        "Blade-Auth": access_token,
        "Tenant-Id": DEFAULT_TENANT_ID,
        "Accept": "application/json",
    }
    r = requests.get(
        url,
        headers=headers,
        params={"current": current, "size": size, "type": news_type},
        timeout=timeout,
        verify=verify,
    )
    r.raise_for_status()
    return r.json()


def parse_consulting_url(url: str) -> Tuple[int, int, int]:
    """
    从教学云平台资讯详情入口解析 id / treeid / type。
    支持：https://ucloud.bupt.edu.cn/#/consulting?id=..&treeid=..&type=..
    """
    u = url.strip()
    query_string = ""
    if "#" in u:
        fragment = u.split("#", 1)[1]
        if "?" in fragment:
            query_string = fragment.split("?", 1)[1]
    if not query_string:
        query_string = urlparse(u).query
    if not query_string:
        raise ValueError(
            "无法解析链接：需要包含 id、treeid、type（#/consulting?... 或普通 query）。"
        )
    q = parse_qs(query_string)
    lower_map = {k.lower(): v for k, v in q.items()}

    def _first(keys: Tuple[str, ...]) -> Optional[str]:
        for k in keys:
            if k in lower_map and lower_map[k]:
                return lower_map[k][0]
        return None

    sid = _first(("id",))
    stree = _first(("treeid", "tree_id"))
    styp = _first(("type",))
    if not sid or not stree or not styp:
        raise ValueError("链接中缺少 id、treeid 或 type 参数。")
    return int(sid), int(stree), int(styp)


def news_detail(
    access_token: str,
    news_id: int,
    treeid: int,
    news_type: int,
    *,
    timeout: float = 30.0,
    verify: bool = True,
) -> Dict[str, Any]:
    url = f"{UCLOUD_API_ORIGIN}/blade-portal/news/detail"
    headers = {
        "Blade-Auth": access_token,
        "Tenant-Id": DEFAULT_TENANT_ID,
        "Accept": "application/json",
    }
    r = requests.get(
        url,
        headers=headers,
        params={"id": news_id, "treeid": treeid, "type": news_type},
        timeout=timeout,
        verify=verify,
    )
    r.raise_for_status()
    return r.json()


def _normalize_ucloud_links(links: Union[str, List[str]]) -> List[str]:
    if isinstance(links, str):
        raw = [x.strip() for x in re.split(r"[,\n]", links) if x.strip()]
    else:
        raw = [x.strip() for x in links if x and x.strip()]
    deduped: List[str] = []
    seen: set[str] = set()
    for u in raw:
        if u in seen:
            continue
        seen.add(u)
        deduped.append(u)
    return deduped


def _wbcontent_to_article_payload(
    wbcontent: str, page_url: str, title_fallback: str
) -> Dict[str, Any]:
    """将详情 HTML 转为与 mybupt._extract_article_payload 一致的字段。"""
    _extract_article_payload = _get_extract_article_payload()

    safe_title = html_module.escape(title_fallback or "")
    html_doc = (
        "<!DOCTYPE html><html><head><meta charset=\"utf-8\">"
        f"<title>{safe_title}</title></head><body>"
        f"{wbcontent or ''}</body></html>"
    )
    out = _extract_article_payload(html_doc, page_url=page_url)
    if title_fallback.strip():
        out["title"] = title_fallback.strip()
    return out


def _append_file_list_urls(file_list: Any, download_links: List[str]) -> None:
    if not isinstance(file_list, list):
        return
    seen = set(download_links)
    for item in file_list:
        if not isinstance(item, dict):
            continue
        for key in ("url", "link", "fileUrl", "attachUrl", "path"):
            val = item.get(key)
            if isinstance(val, str) and val.strip() and val not in seen:
                seen.add(val)
                download_links.append(val.strip())


def skill_ucloud_fetch_contents(
    links: Union[str, List[str]],
    output_path: Optional[str] = None,
    timeout: float = 30.0,
    username: Optional[str] = None,
    password: Optional[str] = None,
    service: Optional[str] = None,
    verify: Optional[bool] = None,
    config_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    根据资讯中心详情链接抓取正文（与 mybupt.skill_fetch_contents 输出形状一致：items[].url/title/text/image_urls/download_links/all_links）。
    链接须为 #/consulting?id=&treeid=&type= 形式（可从 skill_ucloud_recent_titles 得到）。
    """
    url_list = _normalize_ucloud_links(links)
    if not url_list:
        raise ValueError("links is empty.")

    if verify is None:
        verify = os.environ.get("UCLOUD_SSL_VERIFY", "1") != "0"

    cfg_path = config_path or str(Path(__file__).with_name("api.config"))
    if username is None or password is None or service is None:
        import configparser

        cp = configparser.ConfigParser()
        cp.read(cfg_path, encoding="utf-8")
        if "ucloud" not in cp:
            raise RuntimeError(f"Missing [ucloud] in {cfg_path}")
        username = username or cp["ucloud"]["username"].strip()
        password = password or cp["ucloud"]["password"]
        service = service or cp["ucloud"].get("service", DEFAULT_SERVICE).strip()

    ticket = cas_service_ticket(
        username, password, service=service, timeout=timeout, verify=verify
    )
    tok = oauth_token_from_ticket(ticket, timeout=timeout, verify=verify)
    if "access_token" not in tok:
        raise RuntimeError(f"OAuth failed: {tok}")
    access_token = tok["access_token"]

    base_page = "https://ucloud.bupt.edu.cn/"
    rows: List[Dict[str, Any]] = []
    for url in url_list:
        row: Dict[str, Any] = {"url": url}
        try:
            nid, tid, ntyp = parse_consulting_url(url)
            raw = news_detail(
                access_token,
                nid,
                tid,
                ntyp,
                timeout=timeout,
                verify=verify,
            )
            if raw.get("code") != 200 or not raw.get("success"):
                raise RuntimeError(raw.get("msg") or str(raw))
            data = raw.get("data") or {}
            title = (data.get("wbtitle") or "").strip()
            wbdate = (data.get("wbdate") or "").strip()
            wbcontent = data.get("wbcontent") or ""
            parsed = _wbcontent_to_article_payload(wbcontent, base_page, title)
            downloads = list(parsed.get("download_links") or [])
            _append_file_list_urls(data.get("fileList"), downloads)
            parsed["download_links"] = downloads
            row["title"] = parsed.get("title") or title
            row["time"] = wbdate
            row["text"] = parsed.get("text", "")
            row["image_urls"] = parsed.get("image_urls", [])
            row["all_links"] = parsed.get("all_links", [])
            row["download_links"] = downloads
            row["wbnewsid"] = data.get("wbnewsid")
            row["wbshowtimes"] = data.get("wbshowtimes")
        except Exception as e:
            row["error"] = str(e)
        rows.append(row)

    payload = {
        "skill": "ucloud_fetch_contents",
        "input": {"links": url_list},
        "count": len(rows),
        "items": rows,
    }
    out_file = _save_result_json(
        payload,
        filename_prefix=f"content_full_ucloud_{datetime.now().strftime('%Y%m%d')}",
        output_path=output_path,
    )
    payload["output_file"] = out_file
    return payload


def skill_ucloud_recent_titles(
    ddl: str,
    module: str,
    output_path: Optional[str] = None,
    max_pages: int = 80,
    page_size: int = 30,
    timeout: float = 30.0,
    username: Optional[str] = None,
    password: Optional[str] = None,
    service: Optional[str] = None,
    verify: Optional[bool] = None,
    config_path: Optional[str] = None,
) -> Dict[str, Any]:
    """
    爬取 ddl（含）之后的服务通知或教务新闻：标题 + 资讯中心链接。
    按 /blade-portal/news/list 翻页，直到整页无新于 ddl 的已解析日期、或达到 api_pages、或 max_pages 上限。
    条数上界约为 min(api_total 内满足 ddl 的条数, max_pages * page_size)。
    输出结构与 mybupt.skill_recent_titles 对齐；另含 paging（api_total / api_pages / pages_fetched）。
    """
    ddl_date = _parse_item_date(ddl)
    if ddl_date is None:
        raise ValueError("ddl format is invalid. Expected like 2026-04-20.")

    if verify is None:
        verify = os.environ.get("UCLOUD_SSL_VERIFY", "1") != "0"

    cfg_path = config_path or str(Path(__file__).with_name("api.config"))
    if username is None or password is None or service is None:
        import configparser

        cp = configparser.ConfigParser()
        cp.read(cfg_path, encoding="utf-8")
        if "ucloud" not in cp:
            raise RuntimeError(f"Missing [ucloud] in {cfg_path}")
        username = username or cp["ucloud"]["username"].strip()
        password = password or cp["ucloud"]["password"]
        service = service or cp["ucloud"].get("service", DEFAULT_SERVICE).strip()

    module_key, section = _normalize_ucloud_module(module)

    ticket = cas_service_ticket(
        username, password, service=service, timeout=timeout, verify=verify
    )
    tok = oauth_token_from_ticket(ticket, timeout=timeout, verify=verify)
    if "access_token" not in tok:
        raise RuntimeError(f"OAuth failed: {tok}")
    access_token = tok["access_token"]

    rows: list[dict[str, str]] = []
    seen_ids: set[int] = set()
    stop_by_old_page = False
    pages_fetched = 0
    api_total: Optional[int] = None
    api_pages: Optional[int] = None

    for page_num in range(1, max(1, max_pages) + 1):
        raw = news_list_page(
            access_token,
            section.news_type,
            current=page_num,
            size=page_size,
            timeout=timeout,
            verify=verify,
        )
        if raw.get("code") != 200 or not raw.get("success"):
            raise RuntimeError(raw.get("msg") or str(raw))

        data = raw.get("data") or {}
        if "total" in data:
            api_total = int(data["total"] or 0)
        if "pages" in data:
            api_pages = int(data["pages"] or 0)
        pages_fetched = page_num
        records = data.get("records") or []
        if not records:
            break

        parsed_any = False
        newer_or_equal_in_page = 0

        for rec in records:
            rid = int(rec.get("id", 0))
            if rid in seen_ids:
                continue
            seen_ids.add(rid)

            title = (rec.get("title") or "").strip()
            date_s = (rec.get("date") or "").strip()
            author = (rec.get("author") or "").strip()
            treeid = int(rec.get("treeid") or 0)

            item_date = _parse_item_date(date_s)
            link = consulting_href(rid, treeid, section.news_type)

            row = {
                "title": title,
                "time": date_s,
                "link": link,
                "author": author,
            }

            if item_date is None:
                rows.append(row)
                continue

            parsed_any = True
            if item_date >= ddl_date:
                newer_or_equal_in_page += 1
                rows.append(row)

        if parsed_any and newer_or_equal_in_page == 0:
            stop_by_old_page = True
            break

        total_pages = int(data.get("pages") or 0)
        if total_pages and page_num >= total_pages:
            break

    payload = {
        "skill": "ucloud_recent_titles",
        "input": {"ddl": ddl, "module": MODULE_LABEL[module_key]},
        "module_key": module_key,
        "section": asdict(section),
        "count": len(rows),
        "stopped_by_old_page": stop_by_old_page,
        "paging": {
            "pages_fetched": pages_fetched,
            "api_total": api_total,
            "api_pages": api_pages,
            "page_size": page_size,
            "max_pages_cap": max_pages,
        },
        "items": rows,
    }
    out_file = _save_result_json(
        payload,
        filename_prefix=f"recent_titles_ucloud_{_safe_slug(module_key)}_{ddl_date.isoformat()}",
        output_path=output_path,
    )
    payload["output_file"] = out_file
    return payload


def ykt_inform_news_list(
    username: Optional[str] = None,
    password: Optional[str] = None,
    service: Optional[str] = None,
    verify: Optional[bool] = None,
    config_path: Optional[str] = None,
    current: int = 1,
    size: int = 10,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    """
    云邮「消息通知」：POST /ykt-basics/api/inform/news/list
    与网页端 `getNewsList` 一致，query 含 newsCopyPersonId（即 ykt-basics/info 的 id）、current、size。
    """
    if verify is None:
        verify = os.environ.get("UCLOUD_SSL_VERIFY", "1") != "0"
    cfg_path = config_path or str(Path(__file__).with_name("api.config"))
    if username is None or password is None or service is None:
        import configparser

        cp = configparser.ConfigParser()
        cp.read(cfg_path, encoding="utf-8")
        if "ucloud" not in cp:
            raise RuntimeError(f"Missing [ucloud] in {cfg_path}")
        username = username or cp["ucloud"]["username"].strip()
        password = password or cp["ucloud"]["password"]
        service = service or cp["ucloud"].get("service", DEFAULT_SERVICE).strip()

    ticket = cas_service_ticket(username, password, service=service, timeout=timeout, verify=verify)
    tok = oauth_token_from_ticket(ticket, timeout=timeout, verify=verify)
    if "access_token" not in tok:
        raise RuntimeError(f"OAuth failed: {tok}")
    h = {
        "Blade-Auth": tok["access_token"],
        "Tenant-Id": DEFAULT_TENANT_ID,
        "Accept": "application/json",
    }
    r0 = requests.get(f"{UCLOUD_API_ORIGIN}/ykt-basics/info", headers=h, timeout=timeout, verify=verify)
    r0.raise_for_status()
    j0 = r0.json()
    if j0.get("code") != 200 or not j0.get("data"):
        raise RuntimeError(f"ykt-basics/info: {j0}")
    uid = j0["data"]["id"]
    q = urlencode(
        {
            "newsCopyPersonId": uid,
            "current": max(1, int(current)),
            "size": max(1, int(size)),
        }
    )
    url = f"{UCLOUD_API_ORIGIN}/ykt-basics/api/inform/news/list?{q}"
    r = requests.post(
        url,
        headers={**h, "Content-Type": "application/x-www-form-urlencoded"},
        data="",
        timeout=timeout,
        verify=verify,
    )
    r.raise_for_status()
    j = r.json()
    if j.get("code") != 200:
        raise RuntimeError(f"inform/news/list: {j}")
    data = j.get("data") or {}
    records = data.get("records")
    records = records if isinstance(records, list) else []
    return {
        "ok": True,
        "total": data.get("total"),
        "current": data.get("current"),
        "size": data.get("size"),
        "pages": data.get("pages"),
        "records": records,
    }


def ykt_student_undone_fetch(
    username: Optional[str] = None,
    password: Optional[str] = None,
    service: Optional[str] = None,
    verify: Optional[bool] = None,
    config_path: Optional[str] = None,
    site_role_code: int = 3,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    """
    云邮学生待办：GET /ykt-site/site/student/undone
    一次返回当前汇总（siteNum、undoneNum）与完整 undoneList（与网页「待办」同源）。
    """
    if verify is None:
        verify = os.environ.get("UCLOUD_SSL_VERIFY", "1") != "0"
    cfg_path = config_path or str(Path(__file__).with_name("api.config"))
    if username is None or password is None or service is None:
        import configparser

        cp = configparser.ConfigParser()
        cp.read(cfg_path, encoding="utf-8")
        if "ucloud" not in cp:
            raise RuntimeError(f"Missing [ucloud] in {cfg_path}")
        username = username or cp["ucloud"]["username"].strip()
        password = password or cp["ucloud"]["password"]
        service = service or cp["ucloud"].get("service", DEFAULT_SERVICE).strip()

    ticket = cas_service_ticket(username, password, service=service, timeout=timeout, verify=verify)
    tok = oauth_token_from_ticket(ticket, timeout=timeout, verify=verify)
    if "access_token" not in tok:
        raise RuntimeError(f"OAuth failed: {tok}")
    h = {
        "Blade-Auth": tok["access_token"],
        "Tenant-Id": DEFAULT_TENANT_ID,
        "Accept": "application/json",
    }
    r0 = requests.get(f"{UCLOUD_API_ORIGIN}/ykt-basics/info", headers=h, timeout=timeout, verify=verify)
    r0.raise_for_status()
    j0 = r0.json()
    if j0.get("code") != 200 or not j0.get("data"):
        raise RuntimeError(f"ykt-basics/info: {j0}")
    d0 = j0["data"]
    uid = d0["id"]
    role_id = d0.get("roleId") or ""
    qu = urlencode(
        {
            "userId": uid,
            "roleId": role_id,
            "siteRoleCode": site_role_code,
        }
    )
    r = requests.get(
        f"{UCLOUD_API_ORIGIN}/ykt-site/site/student/undone?{qu}",
        headers=h,
        timeout=timeout,
        verify=verify,
    )
    r.raise_for_status()
    j = r.json()
    if j.get("code") != 200:
        raise RuntimeError(f"student/undone: {j}")
    du = j.get("data") or {}
    ulist = du.get("undoneList")
    ulist = ulist if isinstance(ulist, list) else []
    return {
        "ok": True,
        "userId": uid,
        "siteNum": du.get("siteNum"),
        "undoneNum": du.get("undoneNum"),
        "undoneList": ulist,
    }


def skill_ucloud_undone_all(
    output_path: Optional[str] = None,
    timeout: float = 30.0,
    username: Optional[str] = None,
    password: Optional[str] = None,
    service: Optional[str] = None,
    verify: Optional[bool] = None,
    config_path: Optional[str] = None,
) -> Dict[str, Any]:
    """爬取云邮当前全部学生待办（undoneList），写入 data/ JSON。"""
    raw = ykt_student_undone_fetch(
        username=username,
        password=password,
        service=service,
        verify=verify,
        config_path=config_path,
        timeout=timeout,
    )
    items = raw.get("undoneList") or []
    payload = {
        "skill": "ucloud_undone_all",
        "input": {},
        "userId": raw.get("userId"),
        "siteNum": raw.get("siteNum"),
        "undoneNum": raw.get("undoneNum"),
        "count": len(items),
        "items": items,
    }
    out_file = _save_result_json(
        payload,
        filename_prefix="ucloud_undone_all",
        output_path=output_path,
    )
    payload["output_file"] = out_file
    return payload


def skill_ucloud_inform_news_recent(
    limit: int = 10,
    output_path: Optional[str] = None,
    timeout: float = 30.0,
    username: Optional[str] = None,
    password: Optional[str] = None,
    service: Optional[str] = None,
    verify: Optional[bool] = None,
    config_path: Optional[str] = None,
) -> Dict[str, Any]:
    """爬取云邮「消息通知」最近 n 条（inform/news 第一页），写入 data/ JSON。"""
    lim = max(1, int(limit))
    raw = ykt_inform_news_list(
        username=username,
        password=password,
        service=service,
        verify=verify,
        config_path=config_path,
        current=1,
        size=lim,
        timeout=timeout,
    )
    records = raw.get("records") or []
    payload = {
        "skill": "ucloud_inform_news",
        "input": {"limit": lim},
        "paging": {
            "api_total": raw.get("total"),
            "current": raw.get("current"),
            "size": raw.get("size"),
            "api_pages": raw.get("pages"),
        },
        "count": len(records),
        "items": records,
    }
    out_file = _save_result_json(
        payload,
        filename_prefix=f"ucloud_inform_news_{lim}",
        output_path=output_path,
    )
    payload["output_file"] = out_file
    return payload


def ykt_uclass_smoke_test(
    username: Optional[str] = None,
    password: Optional[str] = None,
    service: Optional[str] = None,
    verify: Optional[bool] = None,
    config_path: Optional[str] = None,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    """
    云邮 = 教学空间 SPA：`https://ucloud.bupt.edu.cn/uclass`（与门户同一套 OAuth，Blade-Auth）。
    探测：当前学期课程、待办/未完成任务、站内公告等接口是否可拉取（用于后续封装 skill）。
    """
    if verify is None:
        verify = os.environ.get("UCLOUD_SSL_VERIFY", "1") != "0"
    cfg_path = config_path or str(Path(__file__).with_name("api.config"))
    if username is None or password is None or service is None:
        import configparser

        cp = configparser.ConfigParser()
        cp.read(cfg_path, encoding="utf-8")
        if "ucloud" not in cp:
            raise RuntimeError(f"Missing [ucloud] in {cfg_path}")
        username = username or cp["ucloud"]["username"].strip()
        password = password or cp["ucloud"]["password"]
        service = service or cp["ucloud"].get("service", DEFAULT_SERVICE).strip()

    ticket = cas_service_ticket(username, password, service=service, timeout=timeout, verify=verify)
    tok = oauth_token_from_ticket(ticket, timeout=timeout, verify=verify)
    if "access_token" not in tok:
        raise RuntimeError(f"OAuth failed: {tok}")
    at = tok["access_token"]
    h = {
        "Blade-Auth": at,
        "Tenant-Id": DEFAULT_TENANT_ID,
        "Accept": "application/json",
    }

    out: Dict[str, Any] = {
        "uclass_spa": "https://ucloud.bupt.edu.cn/uclass",
        "api": UCLOUD_API_ORIGIN,
        "ykt_basics_info": None,
        "student_sites": None,
        "student_undone": None,
        "announcements_student": None,
        "assignment_student_list": None,
        "notes": [],
    }

    r0 = requests.get(
        f"{UCLOUD_API_ORIGIN}/ykt-basics/info", headers=h, timeout=timeout, verify=verify
    )
    r0.raise_for_status()
    j0 = r0.json()
    if j0.get("code") == 200 and j0.get("data"):
        d0 = j0["data"]
        out["ykt_basics_info"] = {
            "name": d0.get("name") or d0.get("realName"),
            "userId": d0.get("id"),
            "roleId": d0.get("roleId"),
        }
    uid = (out["ykt_basics_info"] or {}).get("userId")
    role_id = (out["ykt_basics_info"] or {}).get("roleId")
    if not uid:
        out["notes"].append("ykt-basics/info 无 userId，后续请求跳过。")
        return out

    q_sites = urlencode(
        {
            "userId": uid,
            "size": 8,
            "current": 1,
            "siteRoleCode": 3,
        }
    )
    r1 = requests.get(
        f"{UCLOUD_API_ORIGIN}/ykt-site/site/list/student/current?{q_sites}",
        headers=h,
        timeout=timeout,
        verify=verify,
    )
    r1.raise_for_status()
    j1 = r1.json()
    d1 = j1.get("data") or {}
    recs = d1.get("records") or []
    out["student_sites"] = {
        "ok": j1.get("code") == 200,
        "total": d1.get("total"),
        "sample_names": [x.get("siteName") for x in recs[:5]],
    }

    site_id = (recs[0].get("id") if recs else None) or ""
    qu = urlencode(
        {
            "userId": uid,
            "roleId": role_id or "",
            "siteRoleCode": 3,
        }
    )
    r2 = requests.get(
        f"{UCLOUD_API_ORIGIN}/ykt-site/site/student/undone?{qu}",
        headers=h,
        timeout=timeout,
        verify=verify,
    )
    r2.raise_for_status()
    j2 = r2.json()
    du = (j2.get("data") or {}) if j2.get("code") == 200 else {}
    ulist = du.get("undoneList")
    ulist = ulist if isinstance(ulist, list) else []
    out["student_undone"] = {
        "ok": j2.get("code") == 200,
        "siteNum": du.get("siteNum"),
        "undoneNum": du.get("undoneNum"),
        "sample": ulist[:3],
    }

    r3 = requests.get(
        f"{UCLOUD_API_ORIGIN}/ykt-activity/announcement-read/studentPage",
        headers=h,
        params={"current": 1, "size": 10, "userId": uid},
        timeout=timeout,
        verify=verify,
    )
    r3.raise_for_status()
    j3 = r3.json()
    ar = ((j3.get("data") or {}).get("records")) if j3.get("code") == 200 else None
    ar = ar or []
    out["announcements_student"] = {
        "ok": j3.get("code") == 200,
        "count": len(ar),
        "titles": [(x.get("title") or x.get("announcementTitle") or "")[:80] for x in ar[:5]],
    }

    if site_id:
        r3b = requests.get(
            f"{UCLOUD_API_ORIGIN}/ykt-activity/announcement-read/studentPage",
            headers=h,
            params={
                "current": 1,
                "size": 10,
                "siteId": site_id,
                "userId": uid,
            },
            timeout=timeout,
            verify=verify,
        )
        j3b = r3b.json()
        nb = ((j3b.get("data") or {}).get("records")) if j3b.get("code") == 200 else None
        nb = nb or []
        out["announcements_student"]["with_siteId_count"] = len(nb)

    aq = urlencode(
        {
            "siteId": site_id,
            "userId": uid,
            "current": 1,
            "size": 5,
        }
    )
    r4 = requests.post(
        f"{UCLOUD_API_ORIGIN}/ykt-site/assignment/student/list/sort?{aq}",
        headers={**h, "Content-Type": "application/x-www-form-urlencoded"},
        data="",
        timeout=timeout,
        verify=verify,
    )
    try:
        j4 = r4.json()
    except Exception:
        j4 = {"raw": r4.text[:300]}
    out["assignment_student_list"] = {
        "http_status": r4.status_code,
        "response": j4,
    }
    if r4.status_code != 200 or (
        isinstance(j4, dict) and j4.get("code") not in (200, None)
    ):
        out["notes"].append(
            "作业列表接口 POST /ykt-site/assignment/student/list/sort 当前网关返回非预期；"
            "待办 homework 类条目可从 site/student/undone 的 undoneList 获取。"
        )

    return out


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="ucloud CAS / 资讯接口")
    parser.add_argument("--username", default=os.environ.get("BUPT_USERNAME"))
    parser.add_argument("--password", default=os.environ.get("BUPT_PASSWORD"))
    parser.add_argument(
        "--service",
        default=os.environ.get("BUPT_UCLOUD_SERVICE", DEFAULT_SERVICE),
        help="CAS service，默认 https://ucloud.bupt.edu.cn",
    )
    parser.add_argument(
        "--config",
        default="",
        help="读取 [ucloud] 用户名密码 service（如 tools/api.config）",
    )
    parser.add_argument(
        "--insecure",
        action="store_true",
        help="跳过 TLS 校验（本机证书链异常时使用）",
    )
    parser.add_argument(
        "--news",
        action="store_true",
        help="拉取资讯列表 JSON（需 OAuth 换票）",
    )
    parser.add_argument(
        "--type",
        type=int,
        default=2,
        help="news/newest 的 type（首页：1 服务通知，2 教务）",
    )
    parser.add_argument(
        "--size",
        type=int,
        default=15,
        help="条数",
    )
    parser.add_argument(
        "--recent-titles",
        action="store_true",
        help="按 ddl+模块拉取服务通知/教务新闻标题与链接（写 JSON 到 data/）",
    )
    parser.add_argument(
        "--ddl",
        default=None,
        help="日期下界（含），如 2026-04-20",
    )
    parser.add_argument(
        "--module",
        dest="ucloud_module",
        default=None,
        help="服务通知 或 教务新闻",
    )
    parser.add_argument(
        "--output-path",
        default=None,
        help="输出 json 文件路径或目录",
    )
    parser.add_argument(
        "--max-pages",
        type=int,
        default=80,
        help="list 接口最多翻页数",
    )
    parser.add_argument(
        "--page-size",
        type=int,
        default=30,
        help="每页条数",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=30.0,
        help="请求超时（秒）",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="在 recent-titles / fetch-content 模式下同时打印完整 JSON",
    )
    parser.add_argument(
        "--fetch-content",
        action="store_true",
        help="按资讯中心详情链接抓取正文（需 OAuth，见 --link）",
    )
    parser.add_argument(
        "--link",
        action="append",
        dest="content_links",
        default=None,
        help="可重复传入；一条内可用逗号分隔多个链接",
    )
    parser.add_argument(
        "--ykt-probe",
        action="store_true",
        help="探测云邮教学空间（课程列表、待办、公告等 API，打印 JSON）",
    )
    parser.add_argument(
        "--inform-news",
        action="store_true",
        help="拉取云邮「消息通知」列表（inform/news，默认最新 3 条）",
    )
    parser.add_argument(
        "--inform-limit",
        type=int,
        default=3,
        help="与 --inform-news / --skill-inform 联用：条数（默认 3）",
    )
    parser.add_argument(
        "--skill-undone",
        action="store_true",
        help="Skill：拉取全部云邮待办（undoneList），写入 data/ JSON",
    )
    parser.add_argument(
        "--skill-inform",
        action="store_true",
        help="Skill：拉取最近 n 条消息通知（见 --inform-limit），写入 data/ JSON",
    )
    args = parser.parse_args(argv)

    verify = not args.insecure and os.environ.get("UCLOUD_SSL_VERIFY", "1") != "0"

    mode_count = sum(
        bool(x)
        for x in (
            args.recent_titles,
            getattr(args, "fetch_content", False),
            args.news,
            getattr(args, "ykt_probe", False),
            getattr(args, "inform_news", False),
            getattr(args, "skill_undone", False),
            getattr(args, "skill_inform", False),
        )
    )
    if mode_count > 1:
        print(
            "只能同时使用一种模式："
            "--recent-titles / --fetch-content / --news / --ykt-probe / --inform-news / "
            "--skill-undone / --skill-inform。",
            file=sys.stderr,
        )
        return 2

    if args.recent_titles:
        if not args.ddl or not args.ucloud_module:
            print("使用 --recent-titles 时必须同时提供 --ddl 与 --module。", file=sys.stderr)
            return 2

    username = (args.username or "").strip()
    password = args.password
    service = args.service.strip()

    if args.config:
        cu, cpw, csvc = _load_config(args.config)
        username = username or cu
        password = password or cpw
        if not args.service or args.service == DEFAULT_SERVICE:
            service = csvc

    username = username or input("学号: ").strip()
    if not username:
        print("缺少用户名。", file=sys.stderr)
        return 2

    if not password:
        password = getpass.getpass("密码: ")

    try:
        if getattr(args, "ykt_probe", False):
            result = ykt_uclass_smoke_test(
                username=username,
                password=password,
                service=service,
                verify=verify,
                config_path=args.config or None,
                timeout=max(5.0, float(args.timeout)),
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if getattr(args, "inform_news", False):
            result = ykt_inform_news_list(
                username=username,
                password=password,
                service=service,
                verify=verify,
                config_path=args.config or None,
                current=1,
                size=max(1, int(args.inform_limit)),
                timeout=max(5.0, float(args.timeout)),
            )
            print(json.dumps(result, ensure_ascii=False, indent=2))
            return 0

        if getattr(args, "skill_undone", False):
            result = skill_ucloud_undone_all(
                output_path=args.output_path,
                timeout=max(5.0, float(args.timeout)),
                username=username,
                password=password,
                service=service,
                verify=verify,
                config_path=args.config or None,
            )
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            print(
                f"Saved: {result['output_file']} (undone count={result['count']})"
            )
            return 0

        if getattr(args, "skill_inform", False):
            result = skill_ucloud_inform_news_recent(
                limit=max(1, int(args.inform_limit)),
                output_path=args.output_path,
                timeout=max(5.0, float(args.timeout)),
                username=username,
                password=password,
                service=service,
                verify=verify,
                config_path=args.config or None,
            )
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            print(
                f"Saved: {result['output_file']} (inform count={result['count']})"
            )
            return 0

        if getattr(args, "fetch_content", False):
            flat_links: list[str] = []
            for token in args.content_links or []:
                flat_links.extend([x.strip() for x in token.split(",") if x.strip()])
            if not flat_links:
                print("使用 --fetch-content 时必须提供至少一条 --link。", file=sys.stderr)
                return 2
            result = skill_ucloud_fetch_contents(
                links=flat_links,
                output_path=args.output_path,
                timeout=max(5.0, float(args.timeout)),
                username=username,
                password=password,
                service=service,
                verify=verify,
                config_path=args.config or None,
            )
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            print(f"Saved: {result['output_file']} (count={result['count']})")
            return 0

        if getattr(args, "recent_titles", False):
            result = skill_ucloud_recent_titles(
                ddl=args.ddl,
                module=args.ucloud_module,
                output_path=args.output_path,
                max_pages=max(1, args.max_pages),
                page_size=max(1, args.page_size),
                timeout=max(5.0, float(args.timeout)),
                username=username,
                password=password,
                service=service,
                verify=verify,
                config_path=args.config or None,
            )
            if args.json:
                print(json.dumps(result, ensure_ascii=False, indent=2))
            print(
                f"Saved: {result['output_file']} (count={result['count']})"
            )
            return 0

        if args.news:
            ticket = cas_service_ticket(username, password, service=service, verify=verify)
            tok = oauth_token_from_ticket(ticket, verify=verify)
            if "access_token" not in tok:
                print(json.dumps(tok, ensure_ascii=False, indent=2))
                return 1
            data = news_newest(
                tok["access_token"],
                news_type=args.type,
                size=args.size,
                verify=verify,
            )
            print(json.dumps(data, ensure_ascii=False, indent=2))
            return 0

        s = login(username, password, service=service, verify=verify)
        base = service.rstrip("/") + "/"
        r = s.get(base, allow_redirects=True, timeout=30)
        print("CAS 登录尝试完成。")
        print("service:", service)
        print("最终 URL:", r.url)
        print("Cookie 名称:", ", ".join(s.cookies.keys()))
        print("HTTP 状态:", r.status_code)
        return 0
    except Exception as e:
        print(f"错误: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
