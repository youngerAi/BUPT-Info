from __future__ import annotations

import configparser
import json
import os
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote

import requests

BYRDOCS_BASE = "https://byrdocs.org"
DATA_DIR = Path(__file__).resolve().parents[1] / "data"
DEFAULT_CONFIG = Path(__file__).resolve().parent / "api.config"


def _safe_slug(text: str) -> str:
    out = "".join(ch if ch.isalnum() else "_" for ch in (text or "").strip().lower())
    out = "_".join(x for x in out.split("_") if x)
    return out or "result"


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


def load_byrdocs_credentials(config_path: Optional[str] = None) -> Tuple[str, str]:
    user = (os.environ.get("BYRDOCS_USERNAME") or "").strip()
    pwd = (os.environ.get("BYRDOCS_PASSWORD") or "").strip()
    if user and pwd:
        return user, pwd
    p = Path(config_path or DEFAULT_CONFIG)
    if not p.is_file():
        raise RuntimeError(f"Missing config file: {p}")
    cp = configparser.ConfigParser()
    cp.read(p, encoding="utf-8")
    if "byrdocs" not in cp:
        raise RuntimeError(f"Missing [byrdocs] in {p}")
    user = cp["byrdocs"].get("username", "").strip()
    pwd = cp["byrdocs"].get("password", "").strip()
    if not user or not pwd:
        raise RuntimeError(f"Empty username/password in [byrdocs] of {p}")
    return user, pwd


def _metadata_index(timeout: float = 30.0) -> List[Dict[str, Any]]:
    r = requests.get(f"{BYRDOCS_BASE}/data/metadata.json", timeout=timeout)
    r.raise_for_status()
    obj = r.json()
    if not isinstance(obj, list):
        raise RuntimeError("Invalid metadata.json format")
    return obj


def _entry_title(entry: Dict[str, Any]) -> str:
    data = entry.get("data") or {}
    if isinstance(data, dict):
        title = data.get("title")
        if isinstance(title, str) and title.strip():
            return title.strip()
        course = (data.get("course") or {}).get("name")
        if isinstance(course, str) and course.strip():
            time_obj = data.get("time") or {}
            start = str(time_obj.get("start") or "").strip()
            end = str(time_obj.get("end") or "").strip()
            stage = str(time_obj.get("stage") or "").strip()
            suffix = " ".join(x for x in [f"{start}-{end}" if start and end else "", stage] if x)
            return f"{course} {suffix}".strip()
    return str(entry.get("id") or "")


def search_materials(
    keyword: str,
    limit: int = 30,
    *,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    kw = (keyword or "").strip()
    if not kw:
        raise ValueError("keyword is empty")
    all_items = _metadata_index(timeout=timeout)
    matched: List[Dict[str, Any]] = []
    needle = kw.lower()
    for it in all_items:
        s = json.dumps(it, ensure_ascii=False).lower()
        if needle not in s:
            continue
        data = it.get("data") or {}
        matched.append(
            {
                "id": it.get("id"),
                "title": _entry_title(it),
                "type": it.get("type"),
                "course": ((data.get("course") or {}).get("name") if isinstance(data, dict) else None),
                "time": data.get("time") if isinstance(data, dict) else None,
                "content": data.get("content") if isinstance(data, dict) else None,
                "filetype": data.get("filetype") if isinstance(data, dict) else None,
                "filesize": data.get("filesize") if isinstance(data, dict) else None,
                "url": it.get("url"),
                "metadata_url": (
                    f"https://github.com/byrdocs/byrdocs-archive/blob/master/metadata/{it.get('id')}.yml"
                    if it.get("id")
                    else ""
                ),
            }
        )
        if len(matched) >= max(1, int(limit)):
            break
    return {
        "keyword": kw,
        "count": len(matched),
        "total_index_size": len(all_items),
        "items": matched,
    }


def _login_session(
    username: str,
    password: str,
    *,
    timeout: float = 30.0,
) -> requests.Session:
    s = requests.Session()
    r = s.post(
        f"{BYRDOCS_BASE}/api/login",
        json={"studentId": username, "password": password},
        timeout=timeout,
    )
    r.raise_for_status()
    j = r.json()
    if not j.get("success"):
        raise RuntimeError(j.get("error") or j.get("message") or "ByrDocs login failed")
    return s


def download_material(
    material_url: str,
    *,
    username: Optional[str] = None,
    password: Optional[str] = None,
    config_path: Optional[str] = None,
    download_dir: Optional[str] = None,
    filename: Optional[str] = None,
    timeout: float = 60.0,
) -> Dict[str, Any]:
    url = (material_url or "").strip()
    if not url:
        raise ValueError("material_url is empty")
    if not url.startswith("http"):
        url = f"{BYRDOCS_BASE.rstrip('/')}/{url.lstrip('/')}"
    user = username
    pwd = password
    if not user or not pwd:
        user, pwd = load_byrdocs_credentials(config_path=config_path)

    sess = _login_session(user, pwd, timeout=timeout)
    out_dir = Path(download_dir) if download_dir else (DATA_DIR / "byrdocs")
    out_dir.mkdir(parents=True, exist_ok=True)
    name = (filename or "").strip()
    if not name:
        name = url.rstrip("/").split("/")[-1] or "byrdocs_file.bin"
    out_path = out_dir / name

    with sess.get(url, stream=True, timeout=timeout, allow_redirects=True) as r:
        r.raise_for_status()
        with out_path.open("wb") as f:
            for chunk in r.iter_content(chunk_size=8192):
                if chunk:
                    f.write(chunk)
        final_url = r.url
        content_type = r.headers.get("Content-Type", "")
        content_length = r.headers.get("Content-Length")

    return {
        "ok": True,
        "url": url,
        "final_url": final_url,
        "content_type": content_type,
        "content_length": int(content_length) if str(content_length or "").isdigit() else None,
        "saved_file": str(out_path),
    }


def skill_byrdocs_search(
    keyword: str,
    limit: int = 30,
    output_path: Optional[str] = None,
    timeout: float = 30.0,
) -> Dict[str, Any]:
    out = search_materials(keyword=keyword, limit=limit, timeout=timeout)
    payload = {
        "skill": "byrdocs_search",
        "input": {"keyword": keyword, "limit": max(1, int(limit))},
        "count": out["count"],
        "total_index_size": out["total_index_size"],
        "items": out["items"],
    }
    file_path = _save_result_json(
        payload,
        filename_prefix=f"byrdocs_search_{_safe_slug(keyword)}",
        output_path=output_path,
    )
    payload["output_file"] = file_path
    payload["web_search_url"] = f"{BYRDOCS_BASE}/?q={quote(keyword)}"
    return payload


def skill_byrdocs_download(
    material_url: str,
    output_path: Optional[str] = None,
    *,
    username: Optional[str] = None,
    password: Optional[str] = None,
    config_path: Optional[str] = None,
    timeout: float = 60.0,
) -> Dict[str, Any]:
    target_name = Path(material_url.rstrip("/").split("/")[-1] or "byrdocs_file.bin").name
    out_dir = str(Path(output_path)) if output_path else str(DATA_DIR / "byrdocs")
    result = download_material(
        material_url=material_url,
        username=username,
        password=password,
        config_path=config_path,
        download_dir=out_dir,
        filename=target_name,
        timeout=timeout,
    )
    payload = {
        "skill": "byrdocs_download",
        "input": {"material_url": material_url},
        **result,
    }
    return payload
