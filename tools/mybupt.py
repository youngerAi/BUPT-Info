from __future__ import annotations

import argparse
import json
import re
from datetime import date, datetime
from configparser import ConfigParser
from dataclasses import asdict, dataclass
from html import unescape
from pathlib import Path
from typing import Any, Optional, Tuple
from urllib.parse import parse_qs, urljoin, urlparse

import requests

DEFAULT_INDEX_URL = (
    "http://my.bupt.edu.cn/xs_index.jsp?urltype=tree.TreeTempUrl&wbtreeid=1541"
)
PORTAL_BASE = "http://my.bupt.edu.cn/"
DATA_DIR = Path(__file__).resolve().parents[1] / "data"

try:
    from bs4 import BeautifulSoup
except ImportError:
    BeautifulSoup = None


@dataclass
class SectionRef:
    label: str
    wbtreeid: int
    href: str
    bucket: str
    matched_expectation: bool


@dataclass
class ListItem:
    title: str
    href: str
    date: str = ""
    author: str = ""


@dataclass
class SearchForm:
    action_url: str
    fields: dict[str, str]


EXPECTATION_KEYS = {
    "campus_news": "校内新闻",
    "campus_notice": "校内通知",
    "campus_file": "校内文件",
    "public_notice": "公示公告",
    "lecture": "学术讲座",
}

PUBLIC_NOTICE_SUBCATS = ("组织", "人事", "科研", "国际", "港澳台", "其他")

MODULE_KEY_TO_LABEL = {
    "campus_news": "校内新闻",
    "campus_notice": "校内通知",
    "campus_file": "校内文件",
    "public_notice": "公示公告",
    "lecture": "学术讲座",
    "rules": "规章制度",
    "guide": "办事指南",
}

MODULE_DEFAULT_WBTREEID = {
    "campus_news": 1221,
    "campus_notice": 1154,
    "campus_file": 2001,
    "public_notice": 1305,
    "lecture": 1300,
    "rules": 1536,
    "guide": 1524,
}

MODULE_ALIASES = {
    "校内新闻": "campus_news",
    "news": "campus_news",
    "campus_news": "campus_news",
    "校内通知": "campus_notice",
    "notices": "campus_notice",
    "notice": "campus_notice",
    "campus_notice": "campus_notice",
    "校内文件": "campus_file",
    "files": "campus_file",
    "file": "campus_file",
    "campus_file": "campus_file",
    "公示公告": "public_notice",
    "公告": "public_notice",
    "public_notice": "public_notice",
    "学术讲座": "lecture",
    "讲座": "lecture",
    "lecture": "lecture",
    "规章制度": "rules",
    "rules": "rules",
    "办事指南": "guide",
    "guide": "guide",
}

ANCHOR_RE = re.compile(
    r'<a\b[^>]*href=["\']([^"\']+)["\'][^>]*>(.*?)</a>', re.IGNORECASE | re.DOTALL
)
FORM_RE = re.compile(r"<form\b[^>]*>.*?</form>", re.IGNORECASE | re.DOTALL)
LI_RE = re.compile(r"<li\b[^>]*>(.*?)</li>", re.IGNORECASE | re.DOTALL)
TAG_RE = re.compile(r"<[^>]+>")
WBTREEID_RE = re.compile(r"(?:\?|&)wbtreeid=(\d+)", re.IGNORECASE)
WBNEWSID_RE = re.compile(r"(?:\?|&)wbnewsid=(\d+)", re.IGNORECASE)
DATE_LABEL_RE = re.compile(r"^\d{1,2}月\s*\d{1,2}$|^\d{4}-\d{1,2}-\d{1,2}$")
TIME_TEXT_RE = re.compile(
    r"(\d{4}[-/.年]\d{1,2}[-/.月]\d{1,2}日?|\d{1,2}月\d{1,2}日?)", re.IGNORECASE
)
CONTENT_LINK_RE = re.compile(r"(?:_content\.jsp|wbnewsid=\d+)", re.IGNORECASE)
DOWNLOAD_EXTENSIONS = (
    ".pdf",
    ".doc",
    ".docx",
    ".xls",
    ".xlsx",
    ".ppt",
    ".pptx",
    ".zip",
    ".rar",
    ".7z",
    ".txt",
)


def _load_mybup_config() -> tuple[str, str, str]:
    config_path = Path(__file__).with_name("api.config")
    parser = ConfigParser()
    parser.read(config_path, encoding="utf-8")

    if "mybupt" not in parser:
        raise RuntimeError(f"Missing [mybupt] section in {config_path}")

    username = parser.get("mybupt", "username", fallback="").strip()
    password = parser.get("mybupt", "password", fallback="").strip()
    index_url = parser.get("mybupt", "index_url", fallback=DEFAULT_INDEX_URL).strip()

    if not username or not password:
        raise RuntimeError(f"username/password is missing in {config_path}")

    return username, password, index_url


def _strip_html(text: str) -> str:
    no_tags = TAG_RE.sub("", text)
    return unescape(re.sub(r"\s+", " ", no_tags)).strip()


def _collapse_newlines(text: str) -> str:
    text = re.sub(r"\r\n?", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _normalize_module_key(module: str) -> str:
    key = MODULE_ALIASES.get(module.strip(), MODULE_ALIASES.get(module.strip().lower(), ""))
    if not key:
        opts = ", ".join(MODULE_KEY_TO_LABEL.values())
        raise ValueError(f"Unsupported module: {module}. Available: {opts}")
    return key


def _safe_slug(text: str) -> str:
    text = text.strip().lower()
    text = re.sub(r"[^a-z0-9]+", "_", text)
    text = re.sub(r"_+", "_", text).strip("_")
    return text or "result"


def _parse_date(value: str) -> Optional[date]:
    if not value:
        return None
    s = value.strip()
    try:
        return datetime.strptime(s, "%Y-%m-%d").date()
    except ValueError:
        pass
    try:
        return datetime.strptime(s, "%Y/%m/%d").date()
    except ValueError:
        pass
    try:
        return datetime.strptime(s, "%Y.%m.%d").date()
    except ValueError:
        pass
    m = re.match(r"^\s*(\d{4})年(\d{1,2})月(\d{1,2})日?\s*$", s)
    if m:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    m = re.match(r"^\s*(\d{1,2})月(\d{1,2})日?\s*$", s)
    if m:
        today = date.today()
        return date(today.year, int(m.group(1)), int(m.group(2)))
    return None


def _extract_first_time_text(text: str) -> str:
    m = TIME_TEXT_RE.search(text)
    return m.group(1) if m else ""


def _save_json(data: dict[str, Any], filename_prefix: str, output_path: Optional[str]) -> str:
    target_dir = DATA_DIR
    target_dir.mkdir(parents=True, exist_ok=True)
    if output_path:
        path = Path(output_path)
        if path.is_dir() or str(output_path).endswith("/"):
            target_dir = path
            target_dir.mkdir(parents=True, exist_ok=True)
            file_path = target_dir / f"{filename_prefix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            file_path = path
    else:
        file_path = target_dir / f"{filename_prefix}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    file_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return str(file_path)


def _parse_login_form(html: str) -> Tuple[str, str]:
    m_ex = re.search(r'name="execution"\s+value="([^"]+)"', html)
    m_ty = re.search(r'name="type"\s+value="([^"]+)"', html)
    if not m_ex:
        raise RuntimeError("Cannot find CAS execution field (page may have changed).")
    execution = m_ex.group(1)
    typ = m_ty.group(1) if m_ty else "username_password"
    return execution, typ


def _looks_logged_in(response: requests.Response) -> bool:
    url = response.url
    if "auth.bupt.edu.cn/authserver/login" in url:
        return False
    if "ticket=" in url or "ticket%3D" in url.lower():
        return True
    if "my.bupt.edu.cn" in url and "clogin" not in url.lower():
        return True
    if "my.bupt.edu.cn" in url:
        return "CAS Login" not in response.text[:3000]
    return False


def _extract_wbtreeid(href: str) -> Optional[int]:
    m = WBTREEID_RE.search(href)
    if m:
        return int(m.group(1))
    parsed = urlparse(href)
    q = parse_qs(parsed.query)
    if "wbtreeid" in q and q["wbtreeid"]:
        try:
            return int(q["wbtreeid"][0])
        except ValueError:
            return None
    return None


def _extract_input_fields(form_html: str) -> dict[str, str]:
    fields: dict[str, str] = {}
    for m in re.finditer(r"<input\b[^>]*>", form_html, re.IGNORECASE):
        tag = m.group(0)
        m_name = re.search(r'name=["\']([^"\']+)["\']', tag, re.IGNORECASE)
        if not m_name:
            continue
        name = m_name.group(1).strip()
        m_value = re.search(r'value=["\']([^"\']*)["\']', tag, re.IGNORECASE)
        if m_value:
            fields[name] = unescape(m_value.group(1))
            continue
        m_value2 = re.search(r"value=([^\s>]+)", tag, re.IGNORECASE)
        fields[name] = unescape(m_value2.group(1).strip('"').strip("'")) if m_value2 else ""
    return fields


def _looks_like_section_href(href: str) -> bool:
    lower = href.lower()
    if "urltype=tree.treetempurl" in lower:
        return True
    if "/list.jsp" in lower or lower.endswith("_list.jsp"):
        return True
    if "_list.jsp?" in lower:
        return True
    return False


def _looks_like_download_link(url: str, anchor_text: str) -> bool:
    lower = url.lower()
    if any(lower.endswith(ext) for ext in DOWNLOAD_EXTENSIONS):
        return True
    if any(x in lower for x in ("/download", "download.jsp", "fileid=", "attid=")):
        return True
    txt = anchor_text.strip()
    if any(k in txt for k in ("附件", "下载", "文件")):
        return True
    return False


def _bucket_from_label(label: str) -> str:
    label = re.sub(r"\s+", "", label)
    if "校内新闻" in label:
        return "campus_news"
    if "校内通知" in label:
        return "campus_notice"
    if "校内文件" in label:
        return "campus_file"
    if "讲座" in label:
        return "lecture"
    if "公示" in label or "公告" in label:
        return "public_notice"
    return "other"


def _is_generic_label(label: str) -> bool:
    clean = re.sub(r"\s+", "", label)
    if not clean:
        return True
    if clean in {"更多", "查看", "详情", "点击"}:
        return True
    if DATE_LABEL_RE.match(clean):
        return True
    return False


def _label_score(label: str) -> int:
    clean = re.sub(r"\s+", "", label)
    score = 0
    if re.search(r"[\u4e00-\u9fff]", clean):
        score += 2
    if _is_generic_label(clean):
        score -= 4
    if len(clean) <= 1:
        score -= 2
    if any(k in clean for k in ("校内通知", "校内新闻", "校内文件", "公示公告", "学术讲座")):
        score += 6
    if any(k in clean for k in PUBLIC_NOTICE_SUBCATS):
        score += 2
    return score


def _infer_label_from_context(index_html: str, anchor_start: int) -> Optional[str]:
    left = max(0, anchor_start - 280)
    right = min(len(index_html), anchor_start + 120)
    win = index_html[left:right]
    plain = _strip_html(win)
    for keyword in (
        "校内新闻",
        "校内通知",
        "校内文件",
        "公示公告",
        "学术讲座",
        "组织",
        "人事",
        "科研",
        "国际（港澳台）",
        "其他",
    ):
        if keyword in plain:
            return keyword
    return None


def _matches_expectation(bucket: str) -> bool:
    return bucket in EXPECTATION_KEYS


def _extract_next_page_url(html: str, current_url: str) -> Optional[str]:
    for m in ANCHOR_RE.finditer(html):
        href, inner = m.groups()
        text = _strip_html(inner)
        if text in {"下页", "下一页", "Next"}:
            return urljoin(current_url, href.strip())
    return None


def discover_sections(index_html: str, base_url: str = PORTAL_BASE) -> list[SectionRef]:
    by_wbtreeid: dict[int, SectionRef] = {}
    for m in ANCHOR_RE.finditer(index_html):
        href_raw, inner_html = m.groups()
        label = _strip_html(inner_html)
        if not label:
            continue
        if _is_generic_label(label):
            inferred = _infer_label_from_context(index_html, m.start())
            if inferred:
                label = inferred

        href = urljoin(base_url, href_raw.strip())
        wbtreeid = _extract_wbtreeid(href)
        if wbtreeid is None:
            continue
        if not _looks_like_section_href(href):
            continue

        bucket = _bucket_from_label(label)
        # 相同 wbtreeid 多次出现时，优先保留更“像栏目名”的标签（长度较短）
        old = by_wbtreeid.get(wbtreeid)
        new_ref = SectionRef(
            label=label,
            wbtreeid=wbtreeid,
            href=href,
            bucket=bucket,
            matched_expectation=_matches_expectation(bucket),
        )
        if old is None:
            by_wbtreeid[wbtreeid] = new_ref
            continue
        new_score = _label_score(new_ref.label)
        old_score = _label_score(old.label)
        if (new_score > old_score) or (new_score == old_score and len(new_ref.label) < len(old.label)):
            by_wbtreeid[wbtreeid] = new_ref
    return sorted(by_wbtreeid.values(), key=lambda x: x.wbtreeid)


def _parse_newslist_items(html: str, base_url: str = PORTAL_BASE) -> list[ListItem]:
    items: list[ListItem] = []
    seen_urls: set[str] = set()

    for li_html in LI_RE.findall(html):
        m_a = ANCHOR_RE.search(li_html)
        if not m_a:
            continue
        href_raw, inner_html = m_a.groups()
        href = urljoin(base_url, href_raw.strip())
        href_low = href.lower()
        if not WBNEWSID_RE.search(href) and "_content.jsp" not in href_low:
            continue
        if href in seen_urls:
            continue

        title = _strip_html(inner_html)
        m_title = re.search(r'title=["\']([^"\']+)["\']', li_html, re.IGNORECASE)
        if m_title and m_title.group(1).strip():
            title = unescape(m_title.group(1).strip())

        m_author = re.search(
            r'<span\b[^>]*class=["\'][^"\']*author[^"\']*["\'][^>]*>(.*?)</span>',
            li_html,
            re.IGNORECASE | re.DOTALL,
        )
        m_time = re.search(
            r'<span\b[^>]*class=["\'][^"\']*time[^"\']*["\'][^>]*>(.*?)</span>',
            li_html,
            re.IGNORECASE | re.DOTALL,
        )
        author = _strip_html(m_author.group(1)) if m_author else ""
        date = _strip_html(m_time.group(1)) if m_time else ""
        if not date:
            date = _extract_first_time_text(_strip_html(li_html))

        if not title:
            continue
        seen_urls.add(href)
        items.append(ListItem(title=title, href=href, date=date, author=author))

    if items:
        return items

    # Fallback: 兼容结构变化，抓带 wbnewsid 的详情链接
    for href_raw, inner_html in ANCHOR_RE.findall(html):
        href = urljoin(base_url, href_raw.strip())
        if not WBNEWSID_RE.search(href) or href in seen_urls:
            continue
        title = _strip_html(inner_html)
        if not title:
            continue
        seen_urls.add(href)
        items.append(ListItem(title=title, href=href))
    return items


def fetch_list_items(
    session: requests.Session,
    section: SectionRef,
    timeout: float = 30.0,
) -> list[ListItem]:
    if "list.jsp" in section.href and "wbtreeid=" in section.href:
        url = section.href
    else:
        url = f"{PORTAL_BASE}list.jsp?urltype=tree.TreeTempUrl&wbtreeid={section.wbtreeid}"
    r = session.get(url, timeout=timeout)
    r.raise_for_status()
    return _parse_newslist_items(r.text)


def resolve_module_section(
    session: requests.Session,
    module: str,
    index_url: str,
    timeout: float = 30.0,
) -> SectionRef:
    module_key = _normalize_module_key(module)
    target_label = MODULE_KEY_TO_LABEL[module_key]

    idx = session.get(index_url, timeout=timeout)
    idx.raise_for_status()
    sections = discover_sections(idx.text, base_url=PORTAL_BASE)

    def _match(sec: SectionRef) -> bool:
        label = re.sub(r"\s+", "", sec.label)
        if target_label in label:
            return True
        if module_key == "lecture" and "讲座" in label:
            return True
        if module_key == "public_notice" and ("公告" in label or "公示" in label):
            return True
        return False

    for sec in sections:
        if _match(sec):
            return sec

    wid = MODULE_DEFAULT_WBTREEID[module_key]
    return SectionRef(
        label=target_label,
        wbtreeid=wid,
        href=f"{PORTAL_BASE}list.jsp?urltype=tree.TreeTempUrl&wbtreeid={wid}",
        bucket=_bucket_from_label(target_label),
        matched_expectation=module_key in EXPECTATION_KEYS,
    )


def _extract_search_form(list_html: str, base_url: str, module_wbtreeid: int) -> Optional[SearchForm]:
    forms = FORM_RE.findall(list_html)
    if not forms:
        return None

    picked: Optional[str] = None
    target_marker = f"fz_ssjg.jsp?wbtreeid={module_wbtreeid}"

    for form in forms:
        m_action = re.search(r'action=["\']([^"\']+)["\']', form, re.IGNORECASE)
        if not m_action:
            continue
        action = m_action.group(1).strip()
        if target_marker in action:
            picked = form
            break

    if picked is None:
        for form in forms:
            m_action = re.search(r'action=["\']([^"\']+)["\']', form, re.IGNORECASE)
            if not m_action:
                continue
            action = m_action.group(1).strip().lower()
            if "fz_ssjg.jsp" in action:
                picked = form
                break
    if picked is None:
        return None

    action = re.search(r'action=["\']([^"\']+)["\']', picked, re.IGNORECASE).group(1).strip()
    return SearchForm(action_url=urljoin(base_url, action), fields=_extract_input_fields(picked))


def _extract_article_payload(html: str, page_url: str) -> dict[str, Any]:
    if BeautifulSoup is not None:
        soup = BeautifulSoup(html, "html.parser")
        title_node = soup.select_one("h1") or soup.select_one("h2") or soup.select_one("title")
        title = title_node.get_text(" ", strip=True) if title_node else ""

        container = (
            soup.select_one("div.v_news_content")
            or soup.select_one("#vsb_content")
            or soup.select_one("#zoom")
            or soup.select_one(".news_content")
            or soup.select_one(".article")
            or soup.body
            or soup
        )
        for tag in container.select("script,style,noscript"):
            tag.decompose()

        text = _collapse_newlines(container.get_text("\n", strip=True))
        image_urls: list[str] = []
        all_links: list[str] = []
        download_links: list[str] = []

        seen_img: set[str] = set()
        for img in container.select("img[src]"):
            src = urljoin(page_url, img.get("src", "").strip())
            if not src or src in seen_img:
                continue
            seen_img.add(src)
            image_urls.append(src)

        seen_link: set[str] = set()
        for a in container.select("a[href]"):
            href = urljoin(page_url, a.get("href", "").strip())
            if not href or href in seen_link:
                continue
            seen_link.add(href)
            all_links.append(href)
            if _looks_like_download_link(href, a.get_text(" ", strip=True)):
                download_links.append(href)

        return {
            "title": title,
            "text": text,
            "image_urls": image_urls,
            "download_links": download_links,
            "all_links": all_links,
        }

    text = _collapse_newlines(_strip_html(html))
    image_urls = [urljoin(page_url, x.strip()) for x in re.findall(r'<img[^>]*src=["\']([^"\']+)["\']', html, re.IGNORECASE)]
    all_links = [urljoin(page_url, x.strip()) for x in re.findall(r'<a[^>]*href=["\']([^"\']+)["\']', html, re.IGNORECASE)]
    download_links = [x for x in all_links if _looks_like_download_link(x, "")]
    title = ""
    m_title = re.search(r"<title>(.*?)</title>", html, re.IGNORECASE | re.DOTALL)
    if m_title:
        title = _strip_html(m_title.group(1))
    return {
        "title": title,
        "text": text,
        "image_urls": image_urls,
        "download_links": download_links,
        "all_links": all_links,
    }


def _normalize_links_input(links: str | list[str]) -> list[str]:
    if isinstance(links, str):
        raw = [x.strip() for x in re.split(r"[,\n]", links) if x.strip()]
    else:
        raw = [x.strip() for x in links if x and x.strip()]
    deduped: list[str] = []
    seen: set[str] = set()
    for u in raw:
        if u in seen:
            continue
        seen.add(u)
        deduped.append(u)
    return deduped


def _keyword_match(text: str, keyword: str) -> bool:
    text = (text or "").strip()
    keyword = (keyword or "").strip()
    if not text or not keyword:
        return False
    if re.search(r"[A-Za-z]", keyword):
        return keyword.lower() in text.lower()
    return keyword in text


def login(
    username: Optional[str] = None,
    password: Optional[str] = None,
    index_url: Optional[str] = None,
    timeout: float = 30.0,
) -> requests.Session:
    """登录北邮信息门户（CAS），返回包含门户 Cookie 的 Session。"""
    cfg_user, cfg_pass, cfg_index = _load_mybup_config()
    username = (username or cfg_user).strip()
    password = (password or cfg_pass).strip()
    index_url = (index_url or cfg_index).strip()

    session = requests.Session()
    session.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
            "Accept": "text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        }
    )

    r = session.get(index_url, allow_redirects=True, timeout=timeout)
    r.raise_for_status()

    login_url = r.url
    execution, typ = _parse_login_form(r.text)
    session.headers["Referer"] = login_url

    data = {
        "username": username,
        "password": password,
        "type": typ,
        "execution": execution,
        "_eventId": "submit",
        "submit": "LOGIN",
    }
    r2 = session.post(login_url, data=data, allow_redirects=True, timeout=timeout)
    if r2.status_code >= 400 and r2.status_code != 401:
        r2.raise_for_status()

    if not _looks_logged_in(r2):
        msg = None
        m = re.search(r"<p[^>]*>([^<]{1,200})</p>", r2.text)
        if m:
            msg = m.group(1).strip()
        hint = f" CAS says: {msg}" if msg else ""
        raise RuntimeError(f"Login failed (still on CAS).{hint}")

    return session


def skill_recent_titles(
    ddl: str,
    module: str,
    output_path: Optional[str] = None,
    max_pages: int = 120,
    timeout: float = 30.0,
    username: Optional[str] = None,
    password: Optional[str] = None,
    index_url: Optional[str] = None,
) -> dict[str, Any]:
    """
    Skill 1: 爬取某模块在 ddl（含）之后的所有标题。

    Args:
        ddl: 日期字符串（例如 2026-04-20）
        module: 模块名（校内新闻/校内通知/校内文件/公示公告/学术讲座）
    """
    ddl_date = _parse_date(ddl)
    if ddl_date is None:
        raise ValueError("ddl format is invalid. Expected like 2026-04-20.")

    cfg_user, cfg_pass, cfg_index = _load_mybup_config()
    session = login(
        username=username or cfg_user,
        password=password or cfg_pass,
        index_url=index_url or cfg_index,
        timeout=timeout,
    )
    index_url = index_url or cfg_index
    section = resolve_module_section(session, module=module, index_url=index_url, timeout=timeout)

    rows: list[dict[str, str]] = []
    seen_links: set[str] = set()
    stop_by_old_page = False
    prev_first_link = ""

    for page_num in range(1, max(1, max_pages) + 1):
        page_url = (
            f"{PORTAL_BASE}list.jsp?urltype=tree.TreeTempUrl"
            f"&wbtreeid={section.wbtreeid}&PAGENUM={page_num}"
        )
        r = session.get(page_url, timeout=timeout)
        r.raise_for_status()
        items = _parse_newslist_items(r.text)
        if not items:
            break

        first_link = items[0].href if items else ""
        if first_link and first_link == prev_first_link:
            break
        prev_first_link = first_link

        parsed_count = 0
        newer_or_equal_count = 0
        for it in items:
            if it.href in seen_links:
                continue
            seen_links.add(it.href)
            item_date = _parse_date(it.date)
            if item_date is None:
                rows.append({"title": it.title, "time": it.date, "link": it.href})
                continue
            parsed_count += 1
            if item_date >= ddl_date:
                newer_or_equal_count += 1
                rows.append({"title": it.title, "time": it.date, "link": it.href})

        if parsed_count > 0 and newer_or_equal_count == 0:
            stop_by_old_page = True
            break

    module_key = _normalize_module_key(module)
    payload = {
        "skill": "recent_titles",
        "input": {"ddl": ddl, "module": MODULE_KEY_TO_LABEL[module_key]},
        "module_key": module_key,
        "section": asdict(section),
        "count": len(rows),
        "stopped_by_old_page": stop_by_old_page,
        "items": rows,
    }
    out_file = _save_json(
        payload,
        filename_prefix=f"recent_titles_{_safe_slug(module_key)}_{ddl_date.isoformat()}",
        output_path=output_path,
    )
    payload["output_file"] = out_file
    return payload


def skill_fetch_contents(
    links: str | list[str],
    output_path: Optional[str] = None,
    timeout: float = 30.0,
    username: Optional[str] = None,
    password: Optional[str] = None,
    index_url: Optional[str] = None,
) -> dict[str, Any]:
    """
    Skill 2: 输入 1 条或多条链接，返回每条内容的全文+图片+下载链接。
    """
    url_list = _normalize_links_input(links)
    if not url_list:
        raise ValueError("links is empty.")

    cfg_user, cfg_pass, cfg_index = _load_mybup_config()
    session = login(
        username=username or cfg_user,
        password=password or cfg_pass,
        index_url=index_url or cfg_index,
        timeout=timeout,
    )

    rows: list[dict[str, Any]] = []
    for url in url_list:
        row: dict[str, Any] = {"url": url}
        try:
            r = session.get(url, timeout=timeout)
            r.raise_for_status()
            parsed = _extract_article_payload(r.text, page_url=url)
            row.update(parsed)
        except Exception as e:
            row["error"] = str(e)
        rows.append(row)

    payload = {
        "skill": "fetch_contents",
        "input": {"links": url_list},
        "count": len(rows),
        "items": rows,
    }
    out_file = _save_json(
        payload,
        filename_prefix=f"content_full_{datetime.now().strftime('%Y%m%d')}",
        output_path=output_path,
    )
    payload["output_file"] = out_file
    return payload


def skill_search_titles(
    keyword: str,
    module: str,
    output_path: Optional[str] = None,
    max_pages: int = 30,
    enough_count: Optional[int] = 3,
    timeout: float = 30.0,
    username: Optional[str] = None,
    password: Optional[str] = None,
    index_url: Optional[str] = None,
) -> dict[str, Any]:
    """
    Skill 3: 在指定模块执行站内搜索，输出搜索结果标题列表。
    """
    keyword = keyword.strip()
    if not keyword:
        raise ValueError("keyword is empty.")

    cfg_user, cfg_pass, cfg_index = _load_mybup_config()
    session = login(
        username=username or cfg_user,
        password=password or cfg_pass,
        index_url=index_url or cfg_index,
        timeout=timeout,
    )
    index_url = index_url or cfg_index
    section = resolve_module_section(session, module=module, index_url=index_url, timeout=timeout)

    list_url = f"{PORTAL_BASE}list.jsp?urltype=tree.TreeTempUrl&wbtreeid={section.wbtreeid}"
    list_resp = session.get(list_url, timeout=timeout)
    list_resp.raise_for_status()
    form = _extract_search_form(list_resp.text, base_url=PORTAL_BASE, module_wbtreeid=section.wbtreeid)
    if form is None:
        raise RuntimeError(f"Search form not found for module {section.label} (wbtreeid={section.wbtreeid}).")

    data = dict(form.fields)
    data["INTEXT"] = keyword
    first_page = session.post(form.action_url, data=data, timeout=timeout)
    first_page.raise_for_status()

    raw_results: list[dict[str, str]] = []
    results: list[dict[str, str]] = []
    seen: set[str] = set()
    enough = enough_count if enough_count and enough_count > 0 else None
    reached_enough = False

    current_html = first_page.text
    current_url = first_page.url
    for _ in range(max(1, max_pages)):
        for item in _parse_newslist_items(current_html):
            if item.href in seen:
                continue
            seen.add(item.href)
            row = {"title": item.title, "time": item.date, "link": item.href}
            raw_results.append(row)
            if _keyword_match(item.title, keyword):
                results.append(row)
                if enough is not None and len(results) >= enough:
                    reached_enough = True
                    break
        if reached_enough:
            break
        nxt = _extract_next_page_url(current_html, current_url)
        if not nxt:
            break
        page_resp = session.get(nxt, timeout=timeout)
        page_resp.raise_for_status()
        current_html = page_resp.text
        current_url = page_resp.url

    module_key = _normalize_module_key(module)
    payload = {
        "skill": "search_titles",
        "input": {"keyword": keyword, "module": MODULE_KEY_TO_LABEL[module_key]},
        "module_key": module_key,
        "section": asdict(section),
        "search_entry": form.action_url,
        "enough_count": enough_count,
        "early_stopped": reached_enough,
        "raw_count": len(raw_results),
        "count": len(results),
        "items": results,
    }
    out_file = _save_json(
        payload,
        filename_prefix=f"search_{_safe_slug(module_key)}_{_safe_slug(keyword)}",
        output_path=output_path,
    )
    payload["output_file"] = out_file
    return payload


def crawl_portal_overview(
    username: Optional[str] = None,
    password: Optional[str] = None,
    index_url: Optional[str] = None,
    sample_limit: int = 5,
    timeout: float = 30.0,
) -> dict[str, Any]:
    cfg_user, cfg_pass, cfg_index = _load_mybup_config()
    username = username or cfg_user
    password = password or cfg_pass
    index_url = index_url or cfg_index

    session = login(username=username, password=password, index_url=index_url, timeout=timeout)
    idx = session.get(index_url, timeout=timeout)
    idx.raise_for_status()
    sections = discover_sections(idx.text, base_url=PORTAL_BASE)

    framework: dict[str, dict[str, Any]] = {
        key: {
            "label": zh_label,
            "covered": False,
            "matched_sections": [],
            "sample_items": [],
        }
        for key, zh_label in EXPECTATION_KEYS.items()
    }
    public_notice_subcat_hit = {k: False for k in PUBLIC_NOTICE_SUBCATS}
    m_tabs = re.search(r'<ul[^>]*TabTitle1[^>]*>(.*?)</ul>', idx.text, re.IGNORECASE | re.DOTALL)
    if m_tabs:
        tab_plain = _strip_html(m_tabs.group(1))
        for subcat in PUBLIC_NOTICE_SUBCATS:
            if subcat in tab_plain:
                public_notice_subcat_hit[subcat] = True

    for sec in sections:
        if sec.bucket not in framework:
            continue
        framework[sec.bucket]["covered"] = True
        framework[sec.bucket]["matched_sections"].append(asdict(sec))

        if len(framework[sec.bucket]["sample_items"]) >= sample_limit:
            continue
        try:
            items = fetch_list_items(session, sec, timeout=timeout)
        except Exception as e:
            framework[sec.bucket]["sample_items"].append(
                {"_error": f"fetch_failed: {e}", "section": sec.label}
            )
            continue

        remain = sample_limit - len(framework[sec.bucket]["sample_items"])
        framework[sec.bucket]["sample_items"].extend(asdict(x) for x in items[:remain])

        if sec.bucket == "public_notice":
            clean_label = re.sub(r"\s+", "", sec.label)
            if "组织" in clean_label:
                public_notice_subcat_hit["组织"] = True
            if "人事" in clean_label:
                public_notice_subcat_hit["人事"] = True
            if "科研" in clean_label:
                public_notice_subcat_hit["科研"] = True
            if "国际" in clean_label or "港澳台" in clean_label:
                public_notice_subcat_hit["国际"] = True
                public_notice_subcat_hit["港澳台"] = True
            if "其他" in clean_label:
                public_notice_subcat_hit["其他"] = True

    return {
        "index_url": index_url,
        "discovered_section_count": len(sections),
        "discovered_sections": [asdict(s) for s in sections],
        "framework": framework,
        "public_notice_subcategory_hit": public_notice_subcat_hit,
    }


def build_comparison_text(overview: dict[str, Any]) -> str:
    framework = overview["framework"]
    lines: list[str] = []
    lines.append("=== 你描述的 5 类 vs 当前页面可见框架 ===")

    for key in ("campus_news", "campus_notice", "campus_file", "public_notice", "lecture"):
        block = framework[key]
        mark = "OK" if block["covered"] else "MISSING"
        lines.append(f"- {block['label']}: {mark}")
        for sec in block["matched_sections"][:5]:
            lines.append(f"    * 栏目: {sec['label']} (wbtreeid={sec['wbtreeid']})")
        for item in block["sample_items"][:3]:
            if "_error" in item:
                lines.append(f"    * 抓取异常: {item['_error']}")
            else:
                lines.append(f"    * 样例: {item['title']}")

    sub = overview.get("public_notice_subcategory_hit", {})
    if sub:
        pretty = ", ".join(f"{k}:{'OK' if v else 'NA'}" for k, v in sub.items())
        lines.append(f"- 公示公告子类覆盖: {pretty}")

    lines.append(f"- 首页共发现栏目: {overview['discovered_section_count']}")
    return "\n".join(lines)


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="北邮信息门户工具：概览/近期标题/内容抓取/搜索"
    )
    sub = parser.add_subparsers(dest="cmd")

    p_overview = sub.add_parser("overview", help="输出门户全貌与5类对照")
    p_overview.add_argument("--sample-limit", type=int, default=5)
    p_overview.add_argument("--json", action="store_true")

    p_recent = sub.add_parser("recent-titles", help="Skill1：按 ddl+模块抓近期标题")
    p_recent.add_argument("--ddl", required=True, help="例如 2026-04-20")
    p_recent.add_argument("--module", required=True, help="校内新闻/校内通知/校内文件/公示公告/学术讲座")
    p_recent.add_argument("--max-pages", type=int, default=120)
    p_recent.add_argument("--output-path", default=None, help="输出 json 文件路径或目录")
    p_recent.add_argument("--json", action="store_true", help="同时打印 JSON")

    p_content = sub.add_parser("fetch-content", help="Skill2：抓 1 条或多条链接全文")
    p_content.add_argument(
        "--link",
        action="append",
        required=True,
        help="可多次传入；也支持逗号拼接多个链接",
    )
    p_content.add_argument("--output-path", default=None, help="输出 json 文件路径或目录")
    p_content.add_argument("--json", action="store_true", help="同时打印 JSON")

    p_search = sub.add_parser("search", help="Skill3：模块内搜索并输出标题")
    p_search.add_argument("--keyword", required=True, help="搜索关键词")
    p_search.add_argument("--module", required=True, help="规章制度/办事指南/校内通知/校内新闻 等")
    p_search.add_argument("--max-pages", type=int, default=30)
    p_search.add_argument(
        "--enough-count",
        type=int,
        default=3,
        help="命中达到该数量即提前停止翻页；<=0 表示不提前停止",
    )
    p_search.add_argument("--output-path", default=None, help="输出 json 文件路径或目录")
    p_search.add_argument("--json", action="store_true", help="同时打印 JSON")

    parser.add_argument("--username", default=None, help="可选，默认读取 tools/api.config")
    parser.add_argument("--password", default=None, help="可选，默认读取 tools/api.config")
    parser.add_argument("--index-url", default=None, help="可选，默认读取 tools/api.config")
    parser.add_argument("--timeout", type=float, default=30.0, help="请求超时秒数")
    args = parser.parse_args(argv)

    timeout = max(5.0, args.timeout)

    if args.cmd in (None, "overview"):
        sample_limit = getattr(args, "sample_limit", 5)
        overview = crawl_portal_overview(
            username=args.username,
            password=args.password,
            index_url=args.index_url,
            sample_limit=max(1, sample_limit),
            timeout=timeout,
        )
        if getattr(args, "json", False):
            print(json.dumps(overview, ensure_ascii=False, indent=2))
        else:
            print(build_comparison_text(overview))
        return 0

    if args.cmd == "recent-titles":
        result = skill_recent_titles(
            ddl=args.ddl,
            module=args.module,
            output_path=args.output_path,
            max_pages=max(1, args.max_pages),
            timeout=timeout,
            username=args.username,
            password=args.password,
            index_url=args.index_url,
        )
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        print(f"Saved: {result['output_file']} (count={result['count']})")
        return 0

    if args.cmd == "fetch-content":
        links = []
        for token in args.link:
            links.extend([x.strip() for x in token.split(",") if x.strip()])
        result = skill_fetch_contents(
            links=links,
            output_path=args.output_path,
            timeout=timeout,
            username=args.username,
            password=args.password,
            index_url=args.index_url,
        )
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        print(f"Saved: {result['output_file']} (count={result['count']})")
        return 0

    if args.cmd == "search":
        result = skill_search_titles(
            keyword=args.keyword,
            module=args.module,
            output_path=args.output_path,
            max_pages=max(1, args.max_pages),
            enough_count=args.enough_count,
            timeout=timeout,
            username=args.username,
            password=args.password,
            index_url=args.index_url,
        )
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        print(f"Saved: {result['output_file']} (count={result['count']})")
        return 0

    raise RuntimeError(f"Unknown command: {args.cmd}")
    return 0


__all__ = [
    "SectionRef",
    "ListItem",
    "SearchForm",
    "login",
    "discover_sections",
    "fetch_list_items",
    "resolve_module_section",
    "skill_recent_titles",
    "skill_fetch_contents",
    "skill_search_titles",
    "crawl_portal_overview",
    "build_comparison_text",
]


if __name__ == "__main__":
    raise SystemExit(main())
