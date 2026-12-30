#!/usr/bin/env python3
"""Sync PokéAPI item_prices.csv (keyed by version_id) from Bulbapedia raw wikitext."""

from __future__ import annotations

import argparse
import csv
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple
from urllib.parse import quote

import requests

DEFAULT_CSV_DIR = Path("/pokeapi/data/v2/csv")
BULBAPEDIA_BASE = "https://bulbapedia.bulbagarden.net/wiki/"
TM_RE = re.compile(r"^tm[-_]?(\d+)(?:[-_].*)?$", re.IGNORECASE)
GAME_ABBREV_RE = re.compile(r"\{\{\s*gameabbrev[^|}]*\|([^}]+)\}\}", re.IGNORECASE)
PDOLLAR_RE = re.compile(
    r"(?:\{\{\s*(?:PDollar|Pok[eé]dollar)\s*\}\}|\$)\s*([0-9,]+)",
    re.IGNORECASE,
)
PRICE_SORT_INF = 10**12

WIKI_ALIASES: Dict[str, str] = {
    "poke-ball": "Poké_Ball_(item)",
    "hp-up": "HP_Up",
    "pp-up": "PP_Up",
    "pp-max": "PP_Max",
    "up-grade": "Upgrade",
    "Rm_1_Key": "Key_to_Room_1",
    "Rm_2_Key": "Key_to_Room_2",
    "Rm_4_Key": "Key_to_Room_4",
    "Rm_6_Key": "Key_to_Room_6",
}

HISUIAN_BALL_FALLBACKS: Dict[str, str] = {
    "poke-ball": "Poké_Ball_(Hisui)",
    "great-ball": "Great_Ball_(Hisui)",
    "ultra-ball": "Ultra_Ball_(Hisui)",
    "heavy-ball": "Heavy_Ball_(Hisui)",
}

TOKEN_TO_VERSIONS: Dict[str, List[int]] = {
    "RGBY": [1, 2, 3],
    "RBY": [1, 2, 3],
    "RB": [1, 2],
    "Y": [3],
    "GSC": [4, 5, 6],
    "GS": [4, 5],
    "C": [6],
    "RSEFRLG": [7, 8, 9, 10, 11],
    "RSE": [7, 8, 9],
    "RS": [7, 8],
    "E": [9],
    "FRLG": [10, 11],
    "DPPtHGSS": [12, 13, 14, 15, 16],
    "DPPt": [12, 13, 14],
    "DP": [12, 13],
    "HGSS": [15, 16],
    "BWB2W2": [17, 18, 21, 22],
    "BW": [17, 18],
    "B2W2": [21, 22],
    "XYORAS": [23, 24, 25, 26],
    "XY": [23, 24],
    "ORAS": [25, 26],
    "SMUSUMPE": [27, 28, 29, 30, 31, 32],
    "SMUSUM": [27, 28, 29, 30],
    "SM": [27, 28],
    "USUM": [29, 30],
    "PE": [31, 32],
    "SwSh": [33, 34],
    "BDSP": [37, 38],
    "LA": [39],
    "PLA": [39],
    "SV": [40, 41],
    "ZA": [47],
}

BROWSER_HEADERS = {
    "accept": "text/plain,text/html,*/*;q=0.8",
    "accept-language": "en-US,en;q=0.9",
    "user-agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"
    ),
}


def log(msg: str) -> None:
    print(msg, flush=True)


def iter_templates(wikitext: str, name_prefixes: Tuple[str, ...]) -> Iterable[str]:
    """Yield inner bodies of {{Name|...}} templates using brace-depth balancing."""
    prefixes = tuple(p.lower() for p in name_prefixes)
    i = 0
    n = len(wikitext)
    while i < n - 1:
        if wikitext[i : i + 2] != "{{":
            i += 1
            continue
        start = i + 2
        pipe_or_end = start
        while pipe_or_end < n and wikitext[pipe_or_end] not in "|}\n":
            pipe_or_end += 1
        tpl_name = wikitext[start:pipe_or_end].strip().lower().replace("_", " ")
        if not any(tpl_name.startswith(p) for p in prefixes):
            i = start
            continue
        if pipe_or_end >= n or wikitext[pipe_or_end] != "|":
            i = start
            continue

        body_start = pipe_or_end + 1
        depth = 1
        j = body_start
        while j < n - 1 and depth > 0:
            pair = wikitext[j : j + 2]
            if pair == "{{":
                depth += 1
                j += 2
            elif pair == "}}":
                depth -= 1
                if depth == 0:
                    yield wikitext[body_start:j]
                    i = j + 2
                    break
                j += 2
            else:
                j += 1
        else:
            i = body_start


def split_wikitext_args(body: str) -> List[str]:
    """Split template arguments on '|' while respecting nested {{...}} and [[...]]."""
    parts: List[str] = []
    buf: List[str] = []
    brace_depth = 0
    link_depth = 0
    i = 0
    n = len(body)
    while i < n:
        pair = body[i : i + 2]
        if pair == "{{":
            brace_depth += 1
            buf.append(pair)
            i += 2
            continue
        if pair == "}}":
            brace_depth = max(0, brace_depth - 1)
            buf.append(pair)
            i += 2
            continue
        if pair == "[[":
            link_depth += 1
            buf.append(pair)
            i += 2
            continue
        if pair == "]]":
            link_depth = max(0, link_depth - 1)
            buf.append(pair)
            i += 2
            continue
        if body[i] == "|" and brace_depth == 0 and link_depth == 0:
            parts.append("".join(buf).strip())
            buf = []
            i += 1
            continue
        buf.append(body[i])
        i += 1
    parts.append("".join(buf).strip())
    return parts


def parse_pdollar(raw: str) -> Optional[int]:
    m = PDOLLAR_RE.search(raw)
    return int(m.group(1).replace(",", "")) if m else None


def core_section_only(wikitext: str) -> str:
    lower = wikitext.lower()
    start = lower.find("==in the core series games==")
    if start == -1:
        start = lower.find("==in the games==")
    if start != -1:
        wikitext = wikitext[start:]
        lower = wikitext.lower()
    end = lower.find("==in the spin-off games==")
    if end != -1:
        wikitext = wikitext[:end]
    return wikitext


def games_to_version_ids(raw_games: str) -> List[int]:
    tokens = [m.group(1).strip() for m in GAME_ABBREV_RE.finditer(raw_games)]
    if not tokens:
        tokens = [t.strip() for t in re.split(r"[/,\s]+", raw_games) if t.strip()]

    out: List[int] = []
    for tok in tokens:
        for part in tok.split("/"):
            part = part.strip()
            ids = TOKEN_TO_VERSIONS.get(part)
            if not ids:
                continue
            for v_id in ids:
                if v_id not in out:
                    out.append(v_id)
    return out


def parse_wikitext_prices(
    wikitext: str,
    item_id: int,
    currency_id: int = 1,
    is_tm: bool = False,
    allowed_versions: Optional[Set[int]] = None,
) -> List[Dict[str, Optional[int]]]:
    section = core_section_only(wikitext)
    rows: List[Dict[str, Optional[int]]] = []

    if is_tm:
        bodies = list(iter_templates(section, ("tmtable/row",))) or list(
            iter_templates(wikitext, ("tmtable/row",))
        )
        for raw in bodies:
            parts = split_wikitext_args(raw)
            if len(parts) < 4:
                continue
            v_ids = games_to_version_ids(parts[0])
            buy = parse_pdollar(parts[2]) if currency_id == 1 else None
            sell = parse_pdollar(parts[3]) if currency_id == 1 else None
            for v_id in v_ids:
                if allowed_versions and v_id not in allowed_versions:
                    continue
                rows.append(
                    {
                        "item_id": item_id,
                        "version_id": v_id,
                        "currency_id": currency_id,
                        "purchase_price": buy,
                        "sell_price": sell,
                    }
                )
    else:
        bodies = list(iter_templates(section, ("itemprice", "bag/price"))) or list(
            iter_templates(wikitext, ("itemprice", "bag/price"))
        )
        for raw in bodies:
            parts = split_wikitext_args(raw)
            if len(parts) < 3:
                continue
            v_ids = games_to_version_ids(parts[0])
            buy = parse_pdollar(parts[1]) if currency_id == 1 else None
            sell = parse_pdollar(parts[2]) if currency_id == 1 else None
            for v_id in v_ids:
                if allowed_versions and v_id not in allowed_versions:
                    continue
                rows.append(
                    {
                        "item_id": item_id,
                        "version_id": v_id,
                        "currency_id": currency_id,
                        "purchase_price": buy,
                        "sell_price": sell,
                    }
                )

    return rows


def load_csv_context(csv_dir: Path) -> Tuple[Set[int], Dict[int, int]]:
    valid_versions: Set[int] = set()
    versions_path = csv_dir / "versions.csv"
    if versions_path.exists():
        with versions_path.open("r", newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r.get("id", "").isdigit():
                    valid_versions.add(int(r["id"]))

    tm_numbers: Dict[int, int] = {}
    machines_path = csv_dir / "machines.csv"
    if machines_path.exists():
        with machines_path.open("r", newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                if r.get("item_id", "").isdigit() and r.get("machine_number", "").isdigit():
                    item_id = int(r["item_id"])
                    num = int(r["machine_number"])
                    if item_id not in tm_numbers or num < tm_numbers[item_id]:
                        tm_numbers[item_id] = num

    return valid_versions, tm_numbers


def load_cf_clearance(cookie_file: Path, cli_value: str) -> str:
    val = (cli_value or "").strip()
    if val:
        return val.split("=", 1)[1].strip() if val.lower().startswith("cf_clearance=") else val
    if cookie_file.is_file():
        for line in cookie_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                return line.split("=", 1)[1].strip() if line.lower().startswith("cf_clearance=") else line
    return ""


def is_cf_challenge(text: Optional[str], status: Optional[int]) -> bool:
    if not text:
        return status in (403, 503)
    low = text.lower()
    return "<title>just a moment...</title>" in low or "cf_chl_opt" in low


def fetch_raw(
    session: requests.Session,
    url: str,
    cf_token: str,
    transport: str,
    timeout: float = 20.0,
) -> Tuple[Optional[str], Optional[int], bool]:
    marker = "\n__STATUS__:"
    for attempt in range(3):
        if transport == "curl":
            cmd = [
                "curl",
                "-sS",
                "-L",
                "--max-time",
                str(int(timeout)),
                "--url",
                url,
                "-w",
                f"{marker}%{{http_code}}",
            ]
            for k, v in BROWSER_HEADERS.items():
                cmd.extend(["-H", f"{k}: {v}"])
            if cf_token:
                cmd.extend(["-b", f"cf_clearance={cf_token}"])
            proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
            if proc.returncode != 0:
                time.sleep(2**attempt)
                continue
            body, status_s = proc.stdout.rsplit(marker, 1) if marker in proc.stdout else (proc.stdout, "")
            status = int(status_s.strip()) if status_s.strip().isdigit() else None
        else:
            try:
                resp = session.get(url, headers=BROWSER_HEADERS, timeout=timeout)
                body, status = resp.text, resp.status_code
            except requests.RequestException:
                time.sleep(2**attempt)
                continue

        if is_cf_challenge(body, status):
            return None, status, True
        if status == 200:
            return body, status, False
        if status == 404:
            return None, status, False
        if status in (429, 500, 502, 503, 504):
            time.sleep(2**attempt)
            continue
        return None, status, False
    return None, None, False


def candidate_titles(identifier: str, tm_num: Optional[int]) -> List[str]:
    cleaned = identifier.strip()
    if cleaned in WIKI_ALIASES:
        return [WIKI_ALIASES[cleaned]]
    m = TM_RE.match(cleaned)
    if m:
        num = tm_num if tm_num is not None else int(m.group(1))
        return list(dict.fromkeys([f"TM{num:03d}", f"TM{num:02d}"]))
    title = "_".join(p[:1].upper() + p[1:] for p in cleaned.split("-") if p)
    accented = title.replace("Poke_", "Poké_")
    return list(dict.fromkeys([title, accented]))


def row_sort_key(r: Dict[str, Optional[int]]) -> Tuple[int, int, int, int, int]:
    return (
        int(r["item_id"]),
        int(r["version_id"]),
        int(r["currency_id"]),
        r["purchase_price"] if r["purchase_price"] is not None else PRICE_SORT_INF,
        r["sell_price"] if r["sell_price"] is not None else PRICE_SORT_INF,
    )


def load_prices(path: Path) -> Dict[Tuple[int, int, int], Dict[str, Optional[int]]]:
    records: Dict[Tuple[int, int, int], Dict[str, Optional[int]]] = {}
    if not path.exists() or path.stat().st_size == 0:
        return records
    with path.open("r", newline="", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            if not row.get("item_id"):
                continue
            key = (int(row["item_id"]), int(row["version_id"]), int(row["currency_id"]))
            records[key] = {
                "item_id": key[0],
                "version_id": key[1],
                "currency_id": key[2],
                "purchase_price": int(row["purchase_price"]) if row.get("purchase_price", "").isdigit() else None,
                "sell_price": int(row["sell_price"]) if row.get("sell_price", "").isdigit() else None,
            }
    return records


def write_prices(path: Path, records: Iterable[Dict[str, Optional[int]]], sort_rows: bool) -> None:
    rows = list(records)
    if sort_rows:
        rows.sort(key=row_sort_key)
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(
            f,
            fieldnames=["item_id", "version_id", "currency_id", "purchase_price", "sell_price"],
        )
        writer.writeheader()
        for r in rows:
            writer.writerow(
                {
                    "item_id": r["item_id"],
                    "version_id": r["version_id"],
                    "currency_id": r["currency_id"],
                    "purchase_price": "" if r["purchase_price"] is None else r["purchase_price"],
                    "sell_price": "" if r["sell_price"] is None else r["sell_price"],
                }
            )


def main() -> int:
    parser = argparse.ArgumentParser(description="Sync item_prices.csv from Bulbapedia raw wikitext.")
    parser.add_argument("--csv-dir", type=Path, default=None)
    parser.add_argument("--items-csv", type=Path, default=None)
    parser.add_argument("--prices-csv", type=Path, default=None)
    parser.add_argument("--missing-csv", type=Path, default=None)
    parser.add_argument("--start-id", type=int, default=1)
    parser.add_argument("--delay", type=float, default=1.0)
    parser.add_argument("--currency-id", type=int, default=1)
    parser.add_argument("--cf-cookie-file", type=Path, default=Path("cf_cookie.txt"))
    parser.add_argument("--cf-clearance", type=str, default=os.environ.get("CF_CLEARANCE", ""))
    parser.add_argument("--transport", choices=["curl", "requests"], default="curl")
    parser.add_argument("--sort", dest="sort", action="store_true", default=True)
    parser.add_argument("--no-sort", dest="sort", action="store_false")
    parser.add_argument("--no-backup", action="store_true")
    args = parser.parse_args()

    csv_dir = args.csv_dir or (DEFAULT_CSV_DIR if DEFAULT_CSV_DIR.exists() else Path("."))
    items_csv = args.items_csv or (csv_dir / "items.csv")
    prices_csv = args.prices_csv or (csv_dir / "item_prices.csv")
    missing_csv = args.missing_csv or (csv_dir / "missing_items.csv")

    valid_versions, tm_numbers = load_csv_context(csv_dir)
    allowed_versions = valid_versions or None

    if prices_csv.exists() and prices_csv.stat().st_size > 0 and not args.no_backup:
        shutil.copy2(prices_csv, prices_csv.with_suffix(prices_csv.suffix + ".bak"))

    price_map = load_prices(prices_csv)
    missing_rows: List[Dict[str, str]] = []

    with items_csv.open("r", newline="", encoding="utf-8") as f:
        items = [r for r in csv.DictReader(f) if int(r["id"]) >= args.start_id]

    session = requests.Session()
    cf_token = load_cf_clearance(args.cf_cookie_file, args.cf_clearance)
    if cf_token:
        session.cookies.set("cf_clearance", cf_token, domain="bulbapedia.bulbagarden.net")

    total = len(items)
    for idx, item in enumerate(items, start=1):
        item_id = int(item["id"])
        identifier = item["identifier"].strip()
        is_tm = TM_RE.match(identifier) is not None

        raw_text: Optional[str] = None
        status: Optional[int] = None
        cf_blocked = False
        url = ""
        for title in candidate_titles(identifier, tm_numbers.get(item_id)):
            url = f"{BULBAPEDIA_BASE}{quote(title)}?action=raw"
            log(f"[{idx}/{total}] id={item_id} ({identifier}) -> GET {url}")
            raw_text, status, cf_blocked = fetch_raw(session, url, cf_token, args.transport)
            if cf_blocked or raw_text:
                break

        if cf_blocked:
            missing_rows.append(
                {"id": str(item_id), "identifier": identifier, "url": url, "reason": "cloudflare_challenge"}
            )
            time.sleep(args.delay)
            continue

        parsed = (
            parse_wikitext_prices(
                raw_text,
                item_id,
                args.currency_id,
                is_tm=is_tm,
                allowed_versions=allowed_versions,
            )
            if raw_text
            else []
        )

        if not any(r["version_id"] == 39 for r in parsed) and identifier in HISUIAN_BALL_FALLBACKS:
            h_url = f"{BULBAPEDIA_BASE}{quote(HISUIAN_BALL_FALLBACKS[identifier])}?action=raw"
            h_text, _, _ = fetch_raw(session, h_url, cf_token, args.transport)
            if h_text:
                parsed.extend(
                    parse_wikitext_prices(
                        h_text,
                        item_id,
                        args.currency_id,
                        is_tm=False,
                        allowed_versions={39},
                    )
                )

        if not parsed:
            missing_rows.append(
                {
                    "id": str(item_id),
                    "identifier": identifier,
                    "url": url,
                    "reason": f"no_prices_or_http_{status}",
                }
            )
            sample = ""
            if raw_text:
                sample = next(
                    (
                        ln.strip()
                        for ln in raw_text.splitlines()
                        if "price" in ln.lower() or "pdollar" in ln.lower() or "itemprice" in ln.lower()
                    ),
                    "",
                )
            log(f"    [miss] status={status} len={len(raw_text) if raw_text else 0} sample={sample[:120]!r}")
        else:
            inserted = updated = 0
            for row in sorted(parsed, key=row_sort_key):
                key = (row["item_id"], row["version_id"], row["currency_id"])
                existing = price_map.get(key)
                if existing is None:
                    price_map[key] = row
                    inserted += 1
                else:
                    changed = False
                    if existing["purchase_price"] is None and row["purchase_price"] is not None:
                        existing["purchase_price"] = row["purchase_price"]
                        changed = True
                    if existing["sell_price"] is None and row["sell_price"] is not None:
                        existing["sell_price"] = row["sell_price"]
                        changed = True
                    if changed:
                        updated += 1
            log(f"    [ok] parsed={len(parsed)} (+{inserted} new, ~{updated} filled)")

        write_prices(prices_csv, price_map.values(), sort_rows=args.sort)
        if idx < total:
            time.sleep(args.delay)

    with missing_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["id", "identifier", "url", "reason"])
        writer.writeheader()
        writer.writerows(missing_rows)

    log(f"[done] rows={len(price_map)} missing={len(missing_rows)}")
    return 0


if __name__ == "__main__":
    sys.exit(main())