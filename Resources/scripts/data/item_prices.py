#!/usr/bin/env python3
"""Sync PokéAPI item_prices.csv (keyed by version_id) from Bulbapedia."""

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
from typing import Dict, Iterable, List, Optional, Tuple
from urllib.parse import quote

import requests
from bs4 import BeautifulSoup

BULBAPEDIA_BASE = "https://bulbapedia.bulbagarden.net/wiki/"
TM_ID_RE = re.compile(r"^tm(\d+)$", re.IGNORECASE)
PRICE_RE = re.compile(r"(\d[\d,]*)")
PRICE_SORT_INF = 10**12

WIKI_ALIAS_OVERRIDES: Dict[str, str] = {
    "poke-ball": "Poké_Ball_(item)",
    "hp-up": "HP_Up",
    "pp-up": "PP_Up",
    "pp-max": "PP_Max",
    "up-grade": "Upgrade",
    "Rm_1_Key": "Key_to_Room_1",
    "Rm_2_Key": "Key_to_Room_2",
    "Rm_4_Key": "Key_to_Room_4",
    "Rm_6_Key": "Key_to_Room_6"
}

HISUIAN_BALL_FALLBACKS: Dict[str, str] = {
    "poke-ball": "Poké_Ball_(Hisui)",
    "great-ball": "Great_Ball_(Hisui)",
    "ultra-ball": "Ultra_Ball_(Hisui)",
    "heavy-ball": "Heavy_Ball_(Hisui)",
}

HREF_VERSION_RULES: List[Tuple[str, List[int]]] = [
    ("Red_and_Blue", [1, 2]),
    ("Red,_Green,_Blue_and_Yellow", [1, 2, 3, 44, 45, 46]),
    ("Yellow", [3]),
    ("Gold_and_Silver", [4, 5]),
    ("Crystal", [6]),
    ("Ruby_and_Sapphire", [7, 8]),
    ("Emerald", [9]),
    ("FireRed_and_LeafGreen", [10, 11]),
    ("Diamond_and_Pearl", [12, 13]),
    ("Platinum", [14]),
    ("HeartGold_and_SoulSilver", [15, 16]),
    ("Black_and_White_Versions_2", [21, 22]),
    ("Black_and_White", [17, 18]),
    ("Colosseum", [19]),
    ("XD", [20]),
    ("X_and_Y", [23, 24]),
    ("Omega_Ruby_and_Alpha_Sapphire", [25, 26]),
    ("Sun_and_Moon", [27, 28]),
    ("Ultra_Sun_and_Ultra_Moon", [29, 30]),
    ("Let%27s_Go,_Pikachu!_and_Let%27s_Go,_Eevee!", [31, 32]),
    ("Sword_and_Shield", [33, 34]),
    ("Brilliant_Diamond_and_Shining_Pearl", [37, 38]),
    ("Legends:_Arceus", [39]),
    ("Scarlet_and_Violet", [40, 41]),
    ("Legends:_Z-A", [47]),
]

COMPOUND_TOKEN_VERSION_IDS: Dict[str, List[int]] = {
    "RBY": [1, 2, 3],
    "RB": [1, 2],
    "GSC": [4, 5, 6],
    "GS": [4, 5],
    "RSE": [7, 8, 9],
    "RS": [7, 8],
    "FRLG": [10, 11],
    "DPPt": [12, 13, 14],
    "DP": [12, 13],
    "HGSS": [15, 16],
    "BWB2W2": [17, 18, 21, 22],
    "B2W2": [21, 22],
    "BW": [17, 18],
    "XYORAS": [23, 24, 25, 26],
    "XY": [23, 24],
    "ORAS": [25, 26],
    "SMUSUM": [27, 28, 29, 30],
    "SM": [27, 28],
    "USUM": [29, 30],
    "PE": [31, 32],
    "SwSh": [33, 34],
    "BDSP": [37, 38],
    "PLA": [39],
    "LA": [39],
    "SV": [40, 41],
    "ZA": [47],
}

BROWSER_HEADERS = {
    "accept": (
        "text/html,application/xhtml+xml,application/xml;q=0.9,"
        "image/jxl,image/avif,image/webp,image/apng,*/*;q=0.8,"
        "application/signed-exchange;v=b3;q=0.7"
    ),
    "accept-language": "en-US,en;q=0.9,it;q=0.8,ja;q=0.7",
    "cache-control": "no-cache",
    "dnt": "1",
    "pragma": "no-cache",
    "priority": "u=0, i",
    "referer": "https://www.google.com/",
    "sec-ch-ua": '"Google Chrome";v="159", "Not/A)Brand";v="8", "Chromium";v="159"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Linux"',
    "sec-fetch-dest": "document",
    "sec-fetch-mode": "navigate",
    "sec-fetch-site": "cross-site",
    "sec-fetch-user": "?1",
    "upgrade-insecure-requests": "1",
    "user-agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/159.0.0.0 Safari/537.36"
    ),
}


def log(msg: str) -> None:
    print(msg, flush=True)


def load_cf_clearance(cookie_file: Path, cli_value: str) -> Tuple[str, Optional[str]]:
    if cli_value and cli_value.strip():
        token = cli_value.strip()
        if token.lower().startswith("cf_clearance="):
            token = token.split("=", 1)[1].strip()
        return token, "cli/env"

    if cookie_file.exists() and cookie_file.is_file():
        raw = cookie_file.read_text(encoding="utf-8").strip()
        for line in raw.splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.lower().startswith("cf_clearance="):
                return line.split("=", 1)[1].strip(), str(cookie_file)
            return line, str(cookie_file)

    return "", None


def is_cloudflare_challenge(html: Optional[str], status: Optional[int]) -> bool:
    if not html:
        return status in (403, 503)
    lower = html.lower()
    return (
        "<title>just a moment...</title>" in lower
        or "challenges.cloudflare.com" in lower
        or "cf_chl_opt" in lower
    )


def row_sort_key(row: Dict[str, Optional[int]]) -> Tuple[int, int, int, int, int]:
    return (
        int(row["item_id"]),
        int(row["version_id"]),
        int(row["currency_id"]),
        row["purchase_price"] if row["purchase_price"] is not None else PRICE_SORT_INF,
        row["sell_price"] if row["sell_price"] is not None else PRICE_SORT_INF,
    )


def identifier_to_wiki_title(identifier: str) -> str:
    """Format TMs as TM001..TM999; apply overrides; otherwise Title_Case on '-'."""
    cleaned = identifier.strip()
    if cleaned in WIKI_ALIAS_OVERRIDES:
        return WIKI_ALIAS_OVERRIDES[cleaned]
    tm_match = TM_ID_RE.match(cleaned)
    if tm_match:
        return f"TM{int(tm_match.group(1)):03d}"
    return "_".join(part[:1].upper() + part[1:] for part in cleaned.split("-") if part)


def candidate_wiki_titles(identifier: str) -> List[str]:
    primary = identifier_to_wiki_title(identifier)
    candidates = [primary]
    accented = primary.replace("Poke_", "Poké_")
    if accented not in candidates:
        candidates.append(accented)
    return candidates


def parse_poke_dollar_price(cell) -> Optional[int]:
    """Extract integer price only when Poké Dollar ($) is present (or plain N/A)."""
    text = cell.get_text(" ", strip=True)
    upper = text.upper()
    if not upper or "N/A" in upper or "—" in upper or upper == "-":
        return None
    has_pdollar = (
        "$" in text
        or cell.find("a", title=re.compile(r"Pok[eé]mon Dollar", re.I)) is not None
        or cell.find(class_="pdollar") is not None
    )
    if not has_pdollar:
        return None
    match = PRICE_RE.search(text)
    return int(match.group(1).replace(",", "")) if match else None


def extract_version_ids(games_cell) -> List[int]:
    version_ids: List[int] = []

    for a in games_cell.find_all("a", href=True):
        href = a["href"]
        for needle, v_ids in HREF_VERSION_RULES:
            if needle in href:
                for v_id in v_ids:
                    if v_id not in version_ids:
                        version_ids.append(v_id)

    if version_ids:
        return version_ids

    compact = re.sub(r"\s+", "", "".join(games_cell.stripped_strings))
    ordered_tokens = sorted(COMPOUND_TOKEN_VERSION_IDS.keys(), key=len, reverse=True)
    pattern = re.compile("|".join(re.escape(t) for t in ordered_tokens))
    for match in pattern.finditer(compact):
        for v_id in COMPOUND_TOKEN_VERSION_IDS[match.group(0)]:
            if v_id not in version_ids:
                version_ids.append(v_id)

    return version_ids


def is_inside_spinoff_section(tag) -> bool:
    heading = tag.find_previous(re.compile(r"^h[23]$"))
    if not heading:
        return False
    return "spin-off" in heading.get_text(" ", strip=True).lower()


def expand_table_rows(table) -> List[Tuple[List, List]]:
    """Return (td_cells, th_cells) per row with rowspan expanded across subsequent rows."""
    active_spans: List[Optional[Tuple[object, int]]] = []
    expanded: List[Tuple[List, List]] = []

    for tr in table.find_all("tr"):
        ths = tr.find_all("th")
        raw_tds = tr.find_all("td")
        if not raw_tds and not ths:
            continue

        row_tds: List = []
        td_iter = iter(raw_tds)
        col_idx = 0

        while True:
            while col_idx < len(active_spans) and active_spans[col_idx] is not None:
                cell, remaining = active_spans[col_idx]
                row_tds.append(cell)
                if remaining - 1 > 0:
                    active_spans[col_idx] = (cell, remaining - 1)
                else:
                    active_spans[col_idx] = None
                col_idx += 1

            try:
                cell = next(td_iter)
            except StopIteration:
                break

            rowspan = int(cell.get("rowspan", 1) or 1)
            colspan = int(cell.get("colspan", 1) or 1)
            for _ in range(colspan):
                row_tds.append(cell)
                if rowspan > 1:
                    while len(active_spans) <= col_idx:
                        active_spans.append(None)
                    active_spans[col_idx] = (cell, rowspan - 1)
                col_idx += 1

        expanded.append((row_tds, ths))

    return expanded


def parse_bulbapedia_prices(
    html: str,
    item_id: int,
    currency_id: int = 1,
    allowed_version_ids: Optional[set] = None,
) -> List[Dict[str, Optional[int]]]:
    soup = BeautifulSoup(html, "html.parser")
    rows_out: List[Dict[str, Optional[int]]] = []

    for table in soup.find_all("table"):
        if is_inside_spinoff_section(table):
            continue
        headers = [th.get_text(" ", strip=True).lower() for th in table.find_all("th")]
        if not headers:
            continue

        is_item_table = "games" in headers[0] and any("cost" in h for h in headers)
        is_tm_table = any("purchase price" in h for h in headers) and any("sell price" in h for h in headers)
        if not (is_item_table or is_tm_table):
            continue

        buy_idx = next(i for i, h in enumerate(headers) if "cost" in h or "purchase price" in h)
        sell_idx = next((i for i, h in enumerate(headers) if "sell" in h), None)

        for cells, _ in expand_table_rows(table):
            if len(cells) <= buy_idx:
                continue

            games_cell = cells[0] if is_item_table else (cells[buy_idx - 2] if buy_idx >= 2 else None)
            if games_cell is None:
                continue

            v_ids = extract_version_ids(games_cell)
            if not v_ids:
                continue

            buy_price = parse_poke_dollar_price(cells[buy_idx]) if currency_id == 1 else None
            sell_price = (
                parse_poke_dollar_price(cells[sell_idx])
                if (currency_id == 1 and sell_idx is not None and len(cells) > sell_idx)
                else None
            )

            for v_id in v_ids:
                if allowed_version_ids is not None and v_id not in allowed_version_ids:
                    continue
                rows_out.append(
                    {
                        "item_id": item_id,
                        "version_id": v_id,
                        "currency_id": currency_id,
                        "purchase_price": buy_price,
                        "sell_price": sell_price,
                    }
                )

    return rows_out


def fetch_via_curl(url: str, cf_token: str, timeout: float = 20.0) -> Tuple[Optional[str], Optional[int]]:
    marker = "\n__HTTP_STATUS__:"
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

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    except OSError as exc:
        log(f"    [warn] curl failed to start ({exc})")
        return None, None

    if proc.returncode != 0:
        log(f"    [warn] curl exit={proc.returncode} stderr={proc.stderr.strip()}")
        return None, None

    if marker not in proc.stdout:
        return proc.stdout, None

    body, status_str = proc.stdout.rsplit(marker, 1)
    try:
        status = int(status_str.strip())
    except ValueError:
        status = None
    return body, status


def fetch_with_retry(
    session: requests.Session,
    url: str,
    cf_token: str = "",
    transport: str = "curl",
    timeout: float = 20.0,
    max_retries: int = 3,
) -> Tuple[Optional[str], Optional[int], bool]:
    last_status: Optional[int] = None
    last_html: Optional[str] = None
    for attempt in range(max_retries):
        if transport == "curl":
            body, status = fetch_via_curl(url, cf_token=cf_token, timeout=timeout)
            err: Optional[Exception] = None
        else:
            try:
                resp = session.get(url, headers=BROWSER_HEADERS, timeout=timeout)
                body, status, err = resp.text, resp.status_code, None
            except requests.RequestException as exc:
                body, status, err = None, None, exc

        if err is not None:
            wait = 2**attempt
            log(f"    [warn] request error ({err}); retry {attempt + 1}/{max_retries} in {wait}s")
            time.sleep(wait)
            continue

        last_status = status
        last_html = body
        if is_cloudflare_challenge(body, status):
            return None, status, True
        if status == 200:
            return body, status, False
        if status == 404:
            return None, status, False
        if status in (429, 500, 502, 503, 504):
            wait = 2**attempt
            log(f"    [warn] HTTP {status}; retry {attempt + 1}/{max_retries} in {wait}s")
            time.sleep(wait)
            continue
        return None, status, False
    return None, last_status, is_cloudflare_challenge(last_html, last_status)


def load_prices(path: Path) -> Dict[Tuple[int, int, int], Dict[str, Optional[int]]]:
    records: Dict[Tuple[int, int, int], Dict[str, Optional[int]]] = {}
    if not path.exists() or path.stat().st_size == 0:
        return records
    with path.open("r", newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        if not reader.fieldnames:
            return records
        for row in reader:
            if not row.get("item_id"):
                continue
            v_key = "version_id" if "version_id" in row else "version_group_id"
            item_id = int(row["item_id"])
            v_id = int(row[v_key])
            cur_id = int(row["currency_id"])
            buy = int(row["purchase_price"]) if row.get("purchase_price") not in (None, "", "NaN") else None
            sell = int(row["sell_price"]) if row.get("sell_price") not in (None, "", "NaN") else None
            records[(item_id, v_id, cur_id)] = {
                "item_id": item_id,
                "version_id": v_id,
                "currency_id": cur_id,
                "purchase_price": buy,
                "sell_price": sell,
            }
    return records


def write_prices(path: Path, records: Iterable[Dict[str, Optional[int]]], sort_rows: bool) -> None:
    rows = list(records)
    if sort_rows:
        rows.sort(key=row_sort_key)
    fieldnames = ["item_id", "version_id", "currency_id", "purchase_price", "sell_price"]
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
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
    parser = argparse.ArgumentParser(description="Sync item_prices.csv by version_id from Bulbapedia.")
    parser.add_argument("--items-csv", type=Path, default=Path("items.csv"))
    parser.add_argument("--prices-csv", type=Path, default=Path("item_prices.csv"))
    parser.add_argument("--missing-csv", type=Path, default=Path("missing_items.csv"))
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

    if args.prices_csv.exists() and args.prices_csv.stat().st_size > 0 and not args.no_backup:
        backup_path = args.prices_csv.with_suffix(args.prices_csv.suffix + ".bak")
        shutil.copy2(args.prices_csv, backup_path)
        log(f"[backup] Saved {backup_path}")

    price_map = load_prices(args.prices_csv)
    log(f"[init] Loaded {len(price_map)} existing rows from {args.prices_csv}")
    missing_rows: List[Dict[str, str]] = []

    with args.items_csv.open("r", newline="", encoding="utf-8") as f:
        items = [row for row in csv.DictReader(f) if int(row["id"]) >= args.start_id]

    total = len(items)
    log(
        f"[init] Processing {total} items starting at id={args.start_id} "
        f"(transport={args.transport}, delay={args.delay}s, sort={args.sort})"
    )

    session = requests.Session()
    cf_token, cf_source = load_cf_clearance(args.cf_cookie_file, args.cf_clearance)
    if cf_token:
        session.cookies.set("cf_clearance", cf_token, domain="bulbapedia.bulbagarden.net")
        log(f"[init] Attached cf_clearance cookie from {cf_source}")
    else:
        log(f"[init] No cf_clearance cookie found ({args.cf_cookie_file} missing or empty)")

    inserted_total = 0
    updated_total = 0

    for idx, item in enumerate(items, start=1):
        item_id = int(item["id"])
        identifier = item["identifier"].strip()

        html: Optional[str] = None
        status: Optional[int] = None
        cf_blocked = False
        url = ""
        for candidate in candidate_wiki_titles(identifier):
            url = f"{BULBAPEDIA_BASE}{quote(candidate)}"
            log(f"[{idx}/{total}] id={item_id} ({identifier}) -> GET {url}")
            html, status, cf_blocked = fetch_with_retry(
                session, url, cf_token=cf_token, transport=args.transport
            )
            if cf_blocked:
                log(f"    [cf-block] Cloudflare challenge on id={item_id} ({identifier}) status={status} url={url}")
                break
            if html:
                break

        if cf_blocked:
            missing_rows.append(
                {
                    "id": str(item_id),
                    "identifier": identifier,
                    "url": url,
                    "reason": "cloudflare_challenge",
                }
            )
            if idx < total:
                time.sleep(args.delay)
            continue

        parsed = parse_bulbapedia_prices(html, item_id, args.currency_id) if html else []

        has_la = any(r["version_id"] == 39 for r in parsed)
        if not has_la and identifier in HISUIAN_BALL_FALLBACKS:
            hisuian_url = f"{BULBAPEDIA_BASE}{quote(HISUIAN_BALL_FALLBACKS[identifier])}"
            log(f"    [hisuian] checking {hisuian_url} for version_id=39")
            h_html, h_status, h_cf = fetch_with_retry(
                session, hisuian_url, cf_token=cf_token, transport=args.transport
            )
            if h_cf:
                log(f"    [cf-block] Cloudflare challenge on Hisuian fallback status={h_status} url={hisuian_url}")
            elif h_html:
                parsed.extend(parse_bulbapedia_prices(h_html, item_id, args.currency_id, allowed_version_ids={39}))

        if not parsed:
            missing_rows.append(
                {
                    "id": str(item_id),
                    "identifier": identifier,
                    "url": url,
                    "reason": f"no_prices_or_http_{status}",
                }
            )
            log(f"    [miss] status={status} | no price rows parsed (missing={len(missing_rows)})")
        else:
            sorted_parsed = sorted(parsed, key=row_sort_key)
            inserted = 0
            updated = 0
            for row in sorted_parsed:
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
            inserted_total += inserted
            updated_total += updated
            log(
                f"    [ok] status={status} | parsed={len(sorted_parsed)} sorted_insert "
                f"(+{inserted} new, ~{updated} filled, total_rows={len(price_map)})"
            )

        write_prices(args.prices_csv, price_map.values(), sort_rows=args.sort)

        if idx < total:
            time.sleep(args.delay)

    with args.missing_csv.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=["id", "identifier", "url", "reason"])
        writer.writeheader()
        writer.writerows(missing_rows)

    log(
        f"[done] Wrote {len(price_map)} rows to {args.prices_csv} "
        f"(+{inserted_total} inserted, ~{updated_total} filled) | Missing: {len(missing_rows)} -> {args.missing_csv}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())