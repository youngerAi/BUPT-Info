from __future__ import annotations

import json
import re
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Set
from urllib.parse import urljoin

import requests
from bs4 import BeautifulSoup

BASE = "https://bbs.byr.cn"


def parse_date(s: str) -> Optional[date]:
    s = (s or "").strip()
    if re.match(r"^\d{4}-\d{2}-\d{2}$", s):
        try:
            return datetime.strptime(s, "%Y-%m-%d").date()
        except ValueError:
            return None
    return None


def new_authorized_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(
        {
            "User-Agent": (
                "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
            ),
            "Accept": "application/json, text/javascript, */*; q=0.01",
            "X-Requested-With": "XMLHttpRequest",
        }
    )
    return s


def session_is_logged_in(sess: requests.Session, expect_user: str) -> bool:
    try:
        r = sess.get(BASE + "/user/ajax_session.json", timeout=25)
        j = r.json()
        if not j.get("is_login"):
            return False
        uid = str(j.get("id") or "").strip()
        return uid == expect_user.strip()
    except (json.JSONDecodeError, requests.RequestException, TypeError):
        return False


def save_session_cookies(sess: requests.Session, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    data = requests.utils.dict_from_cookiejar(sess.cookies)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def load_session_cookies(path: Path) -> requests.Session:
    sess = new_authorized_session()
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, dict):
        sess.cookies = requests.utils.cookiejar_from_dict(raw, cookiejar=sess.cookies)
    sess.get(BASE + "/default", timeout=25)
    return sess


def login_session(user: str, password: str) -> requests.Session:
    s = new_authorized_session()
    s.get(BASE + "/default", timeout=30)
    r = s.post(
        BASE + "/user/ajax_login.json",
        data={"id": user, "passwd": password, "CookieDate": "2"},
        timeout=30,
    )
    try:
        j = r.json()
    except json.JSONDecodeError:
        raise RuntimeError("登录接口返回非 JSON") from None
    if j.get("ajax_st") != 1:
        msg = j.get("ajax_msg") or "登录失败"
        raise RuntimeError(msg)
    return s


def iter_board_names(sess: requests.Session, uid: str) -> Iterator[str]:
    seen: Set[str] = set()

    def walk(root: str) -> Iterator[str]:
        r = sess.get(
            BASE + "/section/ajax_list.json",
            params={"root": root, "uid": uid, "bo": "1"},
            timeout=30,
        )
        r.raise_for_status()
        items = r.json()
        if not isinstance(items, list):
            return
        for it in items:
            if not isinstance(it, dict):
                continue
            name = it.get("name")
            if isinstance(name, int):
                yield from walk(f"sec-{name}")
            elif isinstance(name, str) and name:
                if name not in seen:
                    seen.add(name)
                    yield name

    yield from walk("list-section")


def fetch_board_page(sess: requests.Session, board: str, page: int, count: int) -> str:
    headers = {
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "*/*",
        "Referer": BASE + "/default",
    }
    r = sess.get(
        f"{BASE}/board/{board}",
        params={"page": page, "count": count, "mode": 2},
        headers=headers,
        timeout=45,
    )
    r.raise_for_status()
    r.encoding = r.apparent_encoding or "gbk"
    return r.text or ""


def parse_board_rows(html: str, board_hint: str) -> List[Dict[str, Any]]:
    soup = BeautifulSoup(html, "html.parser")
    table = soup.select_one("table.board-list")
    if not table:
        return []
    rows: List[Dict[str, Any]] = []
    for tr in table.select("tbody tr"):
        link = tr.select_one('td.title_9 a[href^="/article/"]')
        if not link or not link.get("href"):
            continue
        m = re.match(r"^/article/([^/]+)/(\d+)", link["href"])
        if not m:
            continue
        board, tid = m.group(1), m.group(2)
        title = link.get_text(strip=True)
        td10 = tr.select("td.title_10")
        post_raw = td10[0].get_text(strip=True) if len(td10) > 0 else ""
        last_cell = td10[-1] if td10 else None
        last_reply_raw = ""
        if last_cell:
            la = last_cell.find("a")
            last_reply_raw = la.get_text(strip=True) if la else last_cell.get_text(strip=True)
        rc_el = tr.select_one("td.title_11")
        reply_count = (rc_el.get_text(strip=True) if rc_el else "") or "0"
        auth_el = tr.select_one('td.title_12 a[href^="/user/query/"]')
        author = auth_el.get_text(strip=True) if auth_el else ""

        rows.append(
            {
                "board": board or board_hint,
                "article_id": tid,
                "title": title,
                "url": urljoin(BASE, link["href"]),
                "post_date_raw": post_raw,
                "last_reply_raw": last_reply_raw,
                "post_date": post_raw if parse_date(post_raw) else "",
                "last_reply_date": last_reply_raw if parse_date(last_reply_raw) else "",
                "reply_count": reply_count,
                "author": author,
                "is_top": "top" in (tr.get("class") or []),
            }
        )
    return rows


def row_in_window(row: Dict[str, Any], cutoff: date) -> bool:
    pd = parse_date(row.get("post_date") or "")
    lr = parse_date(row.get("last_reply_date") or "")
    return bool((pd and pd >= cutoff) or (lr and lr >= cutoff))

