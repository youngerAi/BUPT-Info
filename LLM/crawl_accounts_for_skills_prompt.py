#!/usr/bin/env python3
"""Batch-fetch recent WeChat MP titles + BYR sample for building skills_prompt.txt."""
from __future__ import annotations

import json
import re
import sys
import time
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tools import byrhome, weixin  # noqa: E402

SKILLS_TXT = Path(__file__).with_name("skills.txt")
CONFIG = ROOT / "tools" / "api.config"
OUT_DIR = ROOT / "data" / "prompt_crawl"
WECHAT_JSON = OUT_DIR / "wechat_accounts_latest10.json"
BYR_JSON = OUT_DIR / "byr_boards_sample14d.json"


def parse_wechat_accounts() -> List[str]:
    text = SKILLS_TXT.read_text(encoding="utf-8")
    m = re.search(r"BUPT_PROJECT_WECHAT_ACCOUNTS:\s*Tuple\[str,\s*\.\.\.\]\s*=\s*\(", text)
    if not m:
        raise RuntimeError("Cannot find BUPT_PROJECT_WECHAT_ACCOUNTS block in skills.txt")
    start = m.end()
    end = text.find(")", start)
    block = text[start:end]
    names = re.findall(r'"([^"]+)"', block)
    return [n for n in names if n.strip()]


def main() -> int:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    accounts = parse_wechat_accounts()
    rows: List[Dict[str, Any]] = []
    for i, name in enumerate(accounts, 1):
        print(f"[{i}/{len(accounts)}] {name}", flush=True)
        row: Dict[str, Any] = {"nickname_query": name, "ok": False}
        try:
            payload = weixin.skill_wechat_mp_recent_titles(
                name,
                limit=10,
                per_page=8,
                sleep_s=0.05,
                config_path=CONFIG,
                timeout=25,
                output_path=str(OUT_DIR / "wechat_raw") + "/",
            )
            row["ok"] = True
            row["count"] = payload.get("count", 0)
            row["meta"] = payload.get("meta") or {}
            items = payload.get("items") or []
            row["titles"] = [x.get("title") or "" for x in items[:10]]
            row["links"] = [x.get("link") or "" for x in items[:10]]
        except Exception as exc:
            row["error"] = f"{type(exc).__name__}: {exc}"
        rows.append(row)
        time.sleep(0.22)
    WECHAT_JSON.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Wrote", WECHAT_JSON)

    # BYR: one pass multi-board sample
    boards = "Focus,JobInfo,ParttimeJob,Talking,Secondhand,AIS,GoAbroad,Paper"
    try:
        byr_payload = byrhome.skill_byr_recent_titles(
            days=14,
            boards=boards,
            max_pages=1,
            per_page=20,
            sleep_s=0.06,
            config_path=CONFIG,
            output_path=str(OUT_DIR / "byr_raw") + "/",
        )
        BYR_JSON.write_text(json.dumps(byr_payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print("Wrote", BYR_JSON)
    except Exception as exc:
        BYR_JSON.write_text(
            json.dumps({"error": f"{type(exc).__name__}: {exc}"}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        print("BYR failed:", exc, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
