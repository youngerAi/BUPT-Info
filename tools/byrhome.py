"""
北邮人论坛 https://bbs.byr.cn 抓取入口。

复用仓库 `Linux/byr_scrape_recent.py` 中的登录与版面解析逻辑；
账号密码读 `tools/api.config` 的 `[byr]`（也可用环境变量 BYR_USERNAME / BYR_PASSWORD 覆盖）。

示例：

  python -m tools.byrhome --snapshot --out data/byr_snapshot.json
  python -m tools.byrhome --days 7 --max-pages 8 --boards Focus,JobInfo,Talking
  python -m tools.byrhome --days 3 --with-body --boards Focus --max-pages 2
"""

from __future__ import annotations

import argparse
import configparser
import json
import os
import re
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple
from urllib.parse import urljoin

# 兼容两种来源：
# 1) 历史结构：Linux/byr_scrape_recent.py
# 2) tools-only 结构：tools/byr_scrape_recent.py
_LINUX_DIR = Path(__file__).resolve().parent.parent / "Linux"
if _LINUX_DIR.is_dir() and str(_LINUX_DIR) not in sys.path:
    sys.path.insert(0, str(_LINUX_DIR))

try:
    import byr_scrape_recent as _bsr  # type: ignore[import-not-found]
except ModuleNotFoundError:
    from . import byr_scrape_recent as _bsr

TOOLS_DIR = Path(__file__).resolve().parent
DATA_DIR = Path(__file__).resolve().parents[1] / "data"
DEFAULT_CONFIG = TOOLS_DIR / "api.config"
SESSION_FILE = DATA_DIR / "byr_session.json"
LOGIN_STATE_FILE = DATA_DIR / "byr_login_state.json"
LOGIN_COOLDOWN_SECONDS = 15 * 60


def _save_result_json(data: Dict[str, Any], filename_prefix: str, output_path: Optional[str]) -> str:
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


def _safe_slug(text: str) -> str:
    slug = re.sub(r"[^0-9A-Za-z._-]+", "_", (text or "").strip())
    return slug.strip("._-") or "result"


def _normalize_boards_arg(boards: Optional[List[str] | str]) -> Optional[List[str]]:
    if boards is None:
        return None
    if isinstance(boards, str):
        return [x.strip() for x in boards.split(",") if x.strip()]
    return [x.strip() for x in boards if x and x.strip()]


def parse_article_url(url: str) -> Tuple[str, str]:
    m = re.search(r"/article/([^/]+)/(\d+)", (url or "").strip())
    if not m:
        raise ValueError(f"Unsupported BYR article url: {url}")
    return m.group(1), m.group(2)


def load_byr_credentials(config_path: Optional[Path] = None) -> Tuple[str, str]:
    """优先环境变量，其次 api.config 的 [byr]。"""
    u = (os.environ.get("BYR_USERNAME") or "").strip()
    p = (os.environ.get("BYR_PASSWORD") or "").strip()
    if u and p:
        return u, p
    path = Path(config_path or DEFAULT_CONFIG)
    if not path.is_file():
        raise RuntimeError(f"缺少凭证：请设置 BYR_USERNAME/BYR_PASSWORD 或提供 {path} 中 [byr]。")
    cp = configparser.ConfigParser()
    cp.read(path, encoding="utf-8")
    if "byr" not in cp:
        raise RuntimeError(f"{path} 中缺少 [byr] 段（username / password）。")
    u = cp["byr"].get("username", "").strip()
    p = cp["byr"].get("password", "").strip()
    if not u or not p:
        raise RuntimeError(f"{path} [byr] 下请填写 username 与 password。")
    return u, p


def _read_login_state() -> Dict[str, Any]:
    try:
        data = json.loads(LOGIN_STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_login_state(**updates: Any) -> None:
    state = _read_login_state()
    state.update(updates)
    state["updated_at"] = datetime.now().isoformat(timespec="seconds")
    try:
        LOGIN_STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
        LOGIN_STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass


def _cooldown_reason(now: Optional[float] = None) -> str:
    current = time.time() if now is None else now
    state = _read_login_state()
    for key, label in (
        ("last_login_failure_ts", "上次登录失败"),
        ("last_login_success_ts", "上次登录"),
    ):
        raw = state.get(key)
        try:
            ts = float(raw)
        except (TypeError, ValueError):
            continue
        remain = LOGIN_COOLDOWN_SECONDS - (current - ts)
        if remain > 0:
            return f"{label}后仍在冷却期，剩余约 {int(remain)} 秒"
    return ""


def ensure_session(
    user: str,
    password: str,
    session_file: Optional[Path] = None,
    fresh_login: bool = False,
) -> Any:
    """登录或复用 Cookie 文件（降低「请勿频繁登录」风险）。"""
    sf = Path(session_file or SESSION_FILE)
    sess = None
    if not fresh_login and sf.is_file():
        try:
            restored = _bsr.load_session_cookies(sf)
            if _bsr.session_is_logged_in(restored, user):
                try:
                    _bsr.save_session_cookies(restored, sf)
                except OSError:
                    pass
                sess = restored
        except (json.JSONDecodeError, OSError, Exception):
            pass
    if sess is None:
        cooldown = _cooldown_reason()
        if cooldown:
            raise RuntimeError(
                "北邮人论坛本地会话已失效，且为避免频繁登录暂不重新登录："
                f"{cooldown}。请稍后重试，或手动更新 data/byr_session.json。"
            )
        if not password:
            raise RuntimeError("需要密码以登录（或提供有效 session 文件）。")
        try:
            sess = _bsr.login_session(user, password)
            _write_login_state(last_login_success_ts=time.time(), last_login_failure_ts=None)
        except Exception as exc:
            _write_login_state(last_login_failure_ts=time.time(), last_login_error=str(exc))
            raise
        try:
            sf.parent.mkdir(parents=True, exist_ok=True)
            _bsr.save_session_cookies(sess, sf)
        except OSError:
            pass
    return sess


def ajax_session_info(sess: Any) -> Dict[str, Any]:
    r = sess.get(_bsr.BASE + "/user/ajax_session.json", timeout=25)
    try:
        return r.json()
    except Exception:
        return {"error": r.text[:200], "status_code": r.status_code}


def list_board_names(sess: Any, uid: str) -> List[str]:
    return sorted(_bsr.iter_board_names(sess, uid))


def fetch_article_detail(sess: Any, board: str, article_id: str) -> Dict[str, Any]:
    """抓首帖正文、图片链接和正文里的普通链接。"""
    headers = {
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "*/*",
        "Referer": _bsr.BASE + "/default",
    }
    url = f"{_bsr.BASE}/article/{board}/{article_id}"
    r = sess.get(url, headers=headers, timeout=45)
    r.raise_for_status()
    r.encoding = r.apparent_encoding or "gbk"
    soup = _bsr.BeautifulSoup(r.text or "", "html.parser")
    page_title = ""
    head_title = soup.select_one(".b-head .n-left")
    if head_title:
        page_title = head_title.get_text(" ", strip=True).replace("文章主题:", "", 1).strip()
    if not page_title and soup.title:
        page_title = soup.title.get_text(" ", strip=True).strip()
    wrap = soup.select_one(".a-content-wrap") or soup.select_one(".a-content")
    scope = wrap or soup
    text = scope.get_text("\n", strip=True)[:8000]

    image_urls: List[str] = []
    all_links: List[str] = []
    seen_images: Set[str] = set()
    seen_links: Set[str] = set()

    for img in scope.select("img"):
        src = (img.get("src") or img.get("data-src") or "").strip()
        if not src:
            continue
        full = urljoin(_bsr.BASE, src)
        if full not in seen_images:
            seen_images.add(full)
            image_urls.append(full)

    image_suffixes = (".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp")
    for a in scope.select("a[href]"):
        href = (a.get("href") or "").strip()
        if not href:
            continue
        full = urljoin(_bsr.BASE, href)
        if full not in seen_links:
            seen_links.add(full)
            all_links.append(full)
        if full.lower().split("?", 1)[0].endswith(image_suffixes) and full not in seen_images:
            seen_images.add(full)
            image_urls.append(full)

    return {
        "title": page_title,
        "body_preview": text,
        "image_urls": image_urls,
        "attachment_image_urls": [u for u in image_urls if "/att/" in u],
        "all_links": all_links,
        "article_url": url,
    }


def scrape_recent_threads(
    days: int = 7,
    boards: Optional[List[str]] = None,
    max_pages: int = 15,
    per_page: int = 50,
    sleep_s: float = 0.12,
    with_body: bool = False,
    session_file: Optional[Path] = None,
    fresh_login: bool = False,
    config_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    按发帖/最新回复日期落在最近 ``days`` 天内的主题列表（与 Linux 脚本一致）。
    ``boards`` 为英文版名列表；``None`` 表示遍历论坛全部版面（耗时较长）。
    """
    user, pwd = load_byr_credentials(config_path)
    sess = ensure_session(user, pwd, session_file=session_file, fresh_login=fresh_login)
    cutoff = date.today() - timedelta(days=max(0, days))

    board_filter: Optional[Set[str]] = None
    if boards:
        board_filter = {b.strip() for b in boards if b.strip()}

    if board_filter:
        board_list = sorted(board_filter)
    else:
        board_list = list_board_names(sess, user)

    items: List[Dict[str, Any]] = []
    errors: List[str] = []
    per_page = max(1, min(50, per_page))

    for bi, board in enumerate(board_list):
        try:
            for page in range(1, max_pages + 1):
                time.sleep(sleep_s)
                html = _bsr.fetch_board_page(sess, board, page, per_page)
                rows = _bsr.parse_board_rows(html, board)
                if not rows:
                    break
                oldest_normal_last: Optional[date] = None
                for row in rows:
                    if _bsr.row_in_window(row, cutoff):
                        items.append(dict(row))
                    if not row.get("is_top"):
                        lr = _bsr.parse_date(row.get("last_reply_date") or "")
                        if lr and (
                            oldest_normal_last is None or lr < oldest_normal_last
                        ):
                            oldest_normal_last = lr
                if oldest_normal_last is not None and oldest_normal_last < cutoff:
                    break
                if len(rows) < per_page:
                    break
        except Exception as e:
            errors.append(f"{board}: {e}")

    dedup: Dict[Tuple[str, str], Dict[str, Any]] = {}
    for it in items:
        dedup[(it["board"], it["article_id"])] = it
    merged = list(dedup.values())

    if with_body:
        for i, it in enumerate(merged):
            time.sleep(sleep_s)
            try:
                it.update(fetch_article_detail(sess, it["board"], it["article_id"]))
            except Exception as e:
                it["body_preview_error"] = str(e)

    def sort_key(x: Dict[str, Any]) -> Tuple[date, date]:
        lr = _bsr.parse_date(x.get("last_reply_date") or "") or date.min
        pd = _bsr.parse_date(x.get("post_date") or "") or date.min
        return (lr, pd)

    merged.sort(key=sort_key, reverse=True)

    return {
        "meta": {
            "source": _bsr.BASE,
            "cutoff_date": cutoff.isoformat(),
            "days_window": days,
            "scraped_at": datetime.now().isoformat(timespec="seconds"),
            "board_count": len(board_list),
            "item_count": len(merged),
            "with_body": with_body,
            "errors": errors,
        },
        "items": merged,
    }


def skill_byr_recent_titles(
    days: int,
    boards: Optional[List[str] | str] = None,
    output_path: Optional[str] = None,
    max_pages: int = 20,
    per_page: int = 50,
    sleep_s: float = 0.08,
    session_file: Optional[Path] = None,
    fresh_login: bool = False,
    config_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    抓取北邮人论坛近 n 天帖子标题与链接。
    `boards=None` 时遍历全部版面；也可传英文版名列表或逗号分隔字符串。
    """
    day_count = max(0, int(days))
    board_list = _normalize_boards_arg(boards)
    raw = scrape_recent_threads(
        days=day_count,
        boards=board_list,
        max_pages=max(1, int(max_pages)),
        per_page=max(1, min(50, int(per_page))),
        sleep_s=max(0.0, float(sleep_s)),
        with_body=False,
        session_file=session_file,
        fresh_login=fresh_login,
        config_path=config_path,
    )
    rows = []
    for it in raw.get("items") or []:
        rows.append(
            {
                "title": it.get("title") or "",
                "time": it.get("last_reply_date") or it.get("post_date") or "",
                "link": it.get("url") or "",
                "board": it.get("board") or "",
                "author": it.get("author") or "",
                "reply_count": it.get("reply_count") or "",
                "post_date": it.get("post_date") or "",
                "last_reply_date": it.get("last_reply_date") or "",
            }
        )

    payload = {
        "skill": "byr_recent_titles",
        "input": {
            "days": day_count,
            "boards": board_list,
        },
        "count": len(rows),
        "meta": raw.get("meta") or {},
        "items": rows,
    }
    board_slug = "all_boards" if not board_list else "_".join(_safe_slug(x) for x in board_list[:6])
    out_file = _save_result_json(
        payload,
        filename_prefix=f"byr_recent_titles_{board_slug}_{day_count}d",
        output_path=output_path,
    )
    payload["output_file"] = out_file
    return payload


def skill_byr_fetch_contents(
    links: List[str] | str,
    output_path: Optional[str] = None,
    sleep_s: float = 0.08,
    session_file: Optional[Path] = None,
    fresh_login: bool = False,
    config_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    按 BYR 帖子链接抓取正文、图片链接、附件图片与普通链接。
    `links` 可为字符串或字符串列表。
    """
    if isinstance(links, str):
        url_list = [x.strip() for x in links.split(",") if x.strip()]
    else:
        url_list = [x.strip() for x in links if x and x.strip()]
    if not url_list:
        raise ValueError("links is empty")

    user, pwd = load_byr_credentials(config_path)
    sess = ensure_session(user, pwd, session_file=session_file, fresh_login=fresh_login)

    rows = []
    for url in url_list:
        row: Dict[str, Any] = {"url": url}
        try:
            board, article_id = parse_article_url(url)
            row["board"] = board
            row["article_id"] = article_id
            row.update(fetch_article_detail(sess, board, article_id))
            row["text"] = row.pop("body_preview", "")
        except Exception as e:
            row["error"] = str(e)
        rows.append(row)
        time.sleep(max(0.0, float(sleep_s)))

    payload = {
        "skill": "byr_fetch_contents",
        "input": {"links": url_list},
        "count": len(rows),
        "items": rows,
    }
    out_file = _save_result_json(
        payload,
        filename_prefix=f"byr_content_{datetime.now().strftime('%Y%m%d')}",
        output_path=output_path,
    )
    payload["output_file"] = out_file
    return payload


def snapshot(
    recent_days: int = 7,
    recent_max_pages: int = 10,
    sample_boards: Optional[List[str]] = None,
    list_boards_cap: int = 500,
    session_file: Optional[Path] = None,
    config_path: Optional[Path] = None,
) -> Dict[str, Any]:
    """
    尽可能多、但可控的一次采样：
    - 当前登录用户信息（ajax_session）
    - 版面英文名校验列表（截断前 ``list_boards_cap`` 条，并给出总数需遍历全表）
    - 热门/指定版面的最近主题（``sample_boards`` 默认一批常见版）
    - 若未指定 sample_boards，则还会扫一遍全部版面但仅用较小窗口（见 scrape_recent_threads）
    """
    user, pwd = load_byr_credentials(config_path)
    sess = ensure_session(user, pwd, session_file=session_file)

    info = ajax_session_info(sess)
    all_boards = list_board_names(sess, user)
    boards_truncated = all_boards[:list_boards_cap]

    default_samples = [
        "Focus",
        "JobInfo",
        "Talking",
        "Secondhand",
        "ParttimeJob",
        "GoAbroad",
        "Paper",
        "AIS",
        "BYRDM",
    ]
    boards_arg = sample_boards if sample_boards else default_samples
    # 只抓存在的版名
    board_set = set(all_boards)
    to_scrape = [b for b in boards_arg if b in board_set]

    recent_sample = scrape_recent_threads(
        days=recent_days,
        boards=to_scrape,
        max_pages=recent_max_pages,
        per_page=50,
        sleep_s=0.12,
        with_body=False,
        session_file=session_file,
        config_path=config_path,
    )

    # 每版首页再抓几条「当前列表」（不筛日期），便于你看到最新帖子标题
    first_page_snippets: Dict[str, List[Dict[str, Any]]] = {}
    for b in to_scrape[:12]:
        try:
            time.sleep(0.1)
            html = _bsr.fetch_board_page(sess, b, 1, 30)
            rows = _bsr.parse_board_rows(html, b)
            first_page_snippets[b] = rows[:15]
        except Exception as e:
            first_page_snippets[b] = [{"error": str(e)}]

    return {
        "meta": {
            "source": _bsr.BASE,
            "scraped_at": datetime.now().isoformat(timespec="seconds"),
            "session_user": user,
            "board_total": len(all_boards),
            "boards_list_truncated": boards_truncated,
            "boards_list_note": f"仅列出前 {len(boards_truncated)} 个版名；全站共 {len(all_boards)} 个版。",
            "sample_boards_used": to_scrape,
        },
        "ajax_session": info,
        "recent_threads_sample": recent_sample,
        "first_page_by_board": first_page_snippets,
    }


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="北邮人论坛抓取（tools/byrhome.py）")
    p.add_argument("--config", type=Path, default=None, help="api.config 路径")
    p.add_argument("--session-file", type=Path, default=SESSION_FILE)
    p.add_argument("--fresh-login", action="store_true")
    p.add_argument("--out", type=Path, default=None, help="写入 JSON；默认仅打印摘要")
    p.add_argument("--snapshot", action="store_true", help="用户信息+版列表+多版近期帖+首页快照")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--max-pages", type=int, default=12)
    p.add_argument("--boards", default="", help="逗号分隔英文版名；默认 snapshot 用内置热门版")
    p.add_argument("--all-boards", action="store_true", help="与 --snapshot 互斥：recent 遍历全站版面（很慢）")
    p.add_argument("--with-body", action="store_true", help="为主题拉正文预览（慢）")
    p.add_argument("--sleep", type=float, default=0.12)
    args = p.parse_args(argv)

    cfg = args.config or DEFAULT_CONFIG

    try:
        if args.snapshot:
            boards_arg = None
            if args.boards.strip():
                boards_arg = [x.strip() for x in args.boards.split(",") if x.strip()]
            data = snapshot(
                recent_days=args.days,
                recent_max_pages=args.max_pages,
                sample_boards=boards_arg,
                session_file=args.session_file,
                config_path=cfg,
            )
        else:
            user, _ = load_byr_credentials(cfg)
            board_list = None
            if args.boards.strip():
                board_list = [x.strip() for x in args.boards.split(",") if x.strip()]
            elif not args.all_boards:
                print(
                    "请指定：--snapshot，或提供 --boards A,B,C，或加 --all-boards 扫描全部版面。",
                    file=sys.stderr,
                )
                return 2
            data = scrape_recent_threads(
                days=args.days,
                boards=board_list,
                max_pages=args.max_pages,
                per_page=50,
                sleep_s=args.sleep,
                with_body=args.with_body,
                session_file=args.session_file,
                fresh_login=args.fresh_login,
                config_path=cfg,
            )
    except Exception as e:
        print(f"错误: {e}", file=sys.stderr)
        return 1

    text = json.dumps(data, ensure_ascii=False, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8")
        print(f"已写入 {args.out}", file=sys.stderr)
    else:
        # 控制台只打摘要，避免刷屏
        meta = data.get("meta") or {}
        if args.snapshot:
            print(
                json.dumps(
                    {
                        "session_user": meta.get("session_user"),
                        "board_total": meta.get("board_total"),
                        "ajax_login": (data.get("ajax_session") or {}).get("is_login"),
                        "recent_item_count": (data.get("recent_threads_sample") or {})
                        .get("meta", {})
                        .get("item_count"),
                        "first_page_boards": list(
                            (data.get("first_page_by_board") or {}).keys()
                        ),
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                file=sys.stderr,
            )
            print(text[:12000])
            if len(text) > 12000:
                print("\n... [truncated, use --out FILE for full JSON] ...\n", file=sys.stderr)
        else:
            print(
                f"items: {meta.get('item_count')} boards_scanned: {meta.get('board_count')}",
                file=sys.stderr,
            )
            print(text[:8000])
            if len(text) > 8000:
                print("\n... [truncated, use --out FILE] ...\n", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
