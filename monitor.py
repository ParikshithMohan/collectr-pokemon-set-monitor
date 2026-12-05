"""Monitor Collectr English and Japanese Pokemon sets and push updates via ntfy."""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

URLS = {
    "english": "https://app.getcollectr.com/sets/category/3?language=english",
    "japanese": "https://app.getcollectr.com/sets/category/3?language=japanese",
}

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
}

BASELINE_PATH = Path(__file__).with_name("baseline.json")
CHANGES_LOG_PATH = Path(__file__).with_name("changes_log.json")


def set_collectr_url(language: str, group_id: str, web_slug: str) -> str:
    """Return the direct Collectr URL for a set when slug is present."""
    if web_slug:
        slug_q = urllib.parse.quote(web_slug, safe="")
        return f"https://app.getcollectr.com/sets/category/3/{slug_q}?groupId={group_id}&cardType=cards"
    return URLS[language]


def card_collectr_url(product_id: str) -> str:
    """Return the direct Collectr URL for an individual card."""
    return f"https://app.getcollectr.com/explore/product/{product_id}"


def search_urls(name: str) -> dict[str, str]:
    """Provider search URLs, so a set or card can be found there in one click."""
    term = urllib.parse.quote((name or "").strip())
    return {
        "scrydex_search_url": f"https://scrydex.com/search?q={term}",
        "rarecandy_search_url": f"https://rarecandy.com/search?q={term}",
    }


def infer_set_code(card_number: str) -> str:
    """Extract embedded promo/set suffix from card numbers like '024/BW-P' when present."""
    num = (card_number or "").strip()
    if "/" not in num:
        return ""
    suffix = num.split("/", 1)[1].strip()
    if suffix and not suffix.isdigit() and any(ch.isalpha() for ch in suffix):
        return suffix
    return ""


def extract_cards_from_set_ssr(
    web_slug: str,
    group_id: str,
    language: str,
    limit: int = 30,
) -> list[dict]:
    """Fetch up to 30 newest cards from a Collectr set page SSR payload."""
    base_url = set_collectr_url(language, group_id, web_slug)
    sep = "&" if "?" in base_url else "?"
    html = fetch_html(f"{base_url}{sep}sortType=dateAdded&sortOrder=desc")
    pushes = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', html, re.S)
    decoder = json.JSONDecoder()
    for chunk in pushes:
        if '"product_id"' not in chunk and '\\"product_id\\"' not in chunk:
            continue
        decoded = json.loads('"' + chunk + '"')
        marker = '"pages":[{"data":['
        idx = decoded.find(marker)
        if idx == -1:
            continue
        arr_start = decoded.find("[", idx + len('"pages":[{"data":'))
        raw_cards, _ = decoder.raw_decode(decoded, arr_start)
        if isinstance(raw_cards, list):
            return raw_cards[:limit]
    return []


def normalize_card(item: dict, language: str, set_info: dict, change_type: str) -> dict:
    """Normalize a Collectr catalog card object into a granular record."""
    product_id = str(item.get("product_id", "")).strip()
    raw_num = str(item.get("card_number") or "").strip()
    card_number = "" if raw_num.lower() == "none" else raw_num
    primary_variant = str(item.get("product_sub_type") or "").strip()
    variants: list[str] = []
    if primary_variant:
        variants.append(primary_variant)
    for grp in item.get("unique_sub_type_groups") or []:
        vt = str((grp or {}).get("product_sub_type") or "").strip()
        if vt and vt not in variants:
            variants.append(vt)

    group_id = str(item.get("catalog_group_id") or set_info.get("id") or "").strip()
    web_slug = str(item.get("web_slug_group") or set_info.get("web_slug") or "").strip()
    set_name = str(item.get("catalog_group") or set_info.get("name") or "").strip()
    product_name = str(item.get("product_name") or "").strip()
    return {
        "product_id": product_id,
        "product_name": product_name,
        "card_number": card_number,
        "set_code": infer_set_code(card_number),
        "set_name": set_name,
        "catalog_group_id": group_id,
        "web_slug": web_slug,
        "language": language,
        "change_type": change_type,
        "rarity": str(item.get("rarity") or "").strip(),
        "primary_variant": primary_variant,
        "variants": variants,
        "latest_price": str(item.get("latest_price") or "").strip(),
        "image_url": str(item.get("image_url") or "").strip(),
        "card_url": card_collectr_url(product_id),
        "set_url": set_collectr_url(language, group_id, web_slug),
        **search_urls(product_name),
        "raw": item,
    }


def fetch_html(url: str, timeout: int = 25, retries: int = 3) -> str:
    """Fetch a Collectr category page with simple exponential backoff."""
    last_err: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers=HEADERS)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except Exception as exc:
            last_err = exc
            if attempt + 1 < retries:
                time.sleep(2 ** attempt)
    raise RuntimeError(f"Failed to fetch {url}: {last_err}") from last_err


def extract_sets_from_html(html: str, language: str) -> dict[str, dict]:
    """Extract {catalog_group_id: set_info} from Collectr's Next.js RSC payload."""
    pushes = re.findall(r'self\.__next_f\.push\(\[1,"(.*?)"\]\)', html, re.S)
    decoder = json.JSONDecoder()
    for chunk in pushes:
        if "catalog_group_id" not in chunk or '\\"sets\\":[' not in chunk:
            continue
        decoded = json.loads('"' + chunk + '"')
        idx = decoded.find('"sets":[')
        if idx == -1:
            continue
        arr_start = decoded.find("[", idx)
        raw_sets, _ = decoder.raw_decode(decoded, arr_start)
        sets_by_id: dict[str, dict] = {}
        for item in raw_sets:
            group_id = str(item.get("catalog_group_id", "")).strip()
            name = str(item.get("catalog_group_name", "")).strip()
            count_raw = item.get("number_of_cards_in_group")
            try:
                card_count = int(count_raw) if count_raw is not None else 0
            except (TypeError, ValueError):
                card_count = 0
            if not group_id or not name:
                continue
            sets_by_id[group_id] = {
                "name": name,
                "card_count": card_count,
                "release_date": str(item.get("release_date") or "").strip(),
                "web_slug": str(item.get("web_slug_group") or "").strip(),
                "collectr_url": set_collectr_url(
                    language, group_id, str(item.get("web_slug_group") or "").strip()
                ),
            }
        if sets_by_id:
            return sets_by_id
    raise RuntimeError(f"Embedded sets payload not found for language={language}")


def fetch_all_sets() -> dict[str, dict[str, dict]]:
    """Fetch live English and Japanese set maps from Collectr."""
    return {
        lang: extract_sets_from_html(fetch_html(url), lang)
        for lang, url in URLS.items()
    }


def load_baseline(path: Path) -> dict[str, dict[str, dict]]:
    """Load saved baseline JSON, or return empty structure if missing."""
    if not path.exists():
        return {"english": {}, "japanese": {}}
    return json.loads(path.read_text(encoding="utf-8-sig"))


def save_baseline(path: Path, data: dict[str, dict[str, dict]]) -> None:
    """Write normalized baseline JSON deterministically."""
    path.write_text(
        json.dumps(data, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def load_changes_log(path: Path) -> list[dict]:
    """Load saved additions log JSON, or return empty list if missing."""
    if not path.exists():
        return []
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    return data if isinstance(data, list) else []


def append_changes_log(
    path: Path,
    diff: dict,
    detected_at: str,
    fetch_cards: bool = True,
) -> int:
    """Append newly added sets and card-count additions (with card details) to changes_log.json."""
    entries = load_changes_log(path)
    seen_keys = {e.get("event_key") for e in entries if e.get("event_key")}
    added = 0

    for s in diff["new_sets"]:
        event_key = f"{s['language']}:{s['id']}:new_set:{s['card_count']}"
        if event_key in seen_keys:
            continue
        needed = int(s["card_count"])
        raw_cards = []
        if fetch_cards and s.get("web_slug") and needed > 0:
            try:
                raw_cards = extract_cards_from_set_ssr(
                    s["web_slug"], s["id"], s["language"], limit=min(needed, 30)
                )
            except Exception:
                raw_cards = []
        entries.append(
            {
                "event_key": event_key,
                "detected_at": detected_at,
                "source": "github_actions",
                "language": s["language"],
                "change_type": "new_set",
                "catalog_group_id": s["id"],
                "set_name": s["name"],
                "old_count": None,
                "new_count": needed,
                "delta": needed,
                "release_date": s.get("release_date", ""),
                "web_slug": s.get("web_slug", ""),
                "collectr_url": set_collectr_url(s["language"], s["id"], s.get("web_slug", "")),
                "set_url": set_collectr_url(s["language"], s["id"], s.get("web_slug", "")),
                **search_urls(s["name"]),
                "cards_captured": len(raw_cards),
                "needs_full_pagination": needed > 30 or (needed > 0 and len(raw_cards) < min(needed, 30)),
                "cards": [normalize_card(card, s["language"], s, "new_set") for card in raw_cards],
            }
        )
        seen_keys.add(event_key)
        added += 1

    for c in diff["count_changes"]:
        delta = int(c["delta"])
        if delta <= 0:
            continue
        event_key = f"{c['language']}:{c['id']}:count:{c['old_count']}->{c['new_count']}"
        if event_key in seen_keys:
            continue
        raw_cards = []
        if fetch_cards and c.get("web_slug"):
            try:
                raw_cards = extract_cards_from_set_ssr(
                    c["web_slug"], c["id"], c["language"], limit=min(delta, 30)
                )
            except Exception:
                raw_cards = []
        entries.append(
            {
                "event_key": event_key,
                "detected_at": detected_at,
                "source": "github_actions",
                "language": c["language"],
                "change_type": "cards_added",
                "catalog_group_id": c["id"],
                "set_name": c["name"],
                "old_count": int(c["old_count"]),
                "new_count": int(c["new_count"]),
                "delta": delta,
                "release_date": c.get("release_date", ""),
                "web_slug": c.get("web_slug", ""),
                "collectr_url": set_collectr_url(c["language"], c["id"], c.get("web_slug", "")),
                "set_url": set_collectr_url(c["language"], c["id"], c.get("web_slug", "")),
                **search_urls(c["name"]),
                "cards_captured": len(raw_cards),
                "needs_full_pagination": delta > 30 or len(raw_cards) < min(delta, 30),
                "cards": [normalize_card(card, c["language"], c, "cards_added") for card in raw_cards],
            }
        )
        seen_keys.add(event_key)
        added += 1

    if added > 0 or not path.exists():
        path.write_text(
            json.dumps(entries, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    return added


def compute_diff(
    baseline: dict[str, dict[str, dict]],
    live: dict[str, dict[str, dict]],
) -> dict:
    """Compute new sets, card-count changes, and removed sets per language."""
    new_sets = []
    count_changes = []
    removed_sets = []

    for lang in ("english", "japanese"):
        base_map = baseline.get(lang, {})
        live_map = live.get(lang, {})

        for gid, item in live_map.items():
            if gid not in base_map:
                new_sets.append({"language": lang, "id": gid, **item})
            else:
                old_count = int(base_map[gid].get("card_count", 0))
                new_count = int(item["card_count"])
                if old_count != new_count:
                    count_changes.append(
                        {
                            "language": lang,
                            "id": gid,
                            "name": item["name"],
                            "old_count": old_count,
                            "new_count": new_count,
                            "delta": new_count - old_count,
                            "release_date": item.get("release_date", ""),
                            "web_slug": item.get("web_slug", ""),
                        }
                    )

        for gid, item in base_map.items():
            if gid not in live_map:
                removed_sets.append(
                    {
                        "language": lang,
                        "id": gid,
                        "name": item.get("name", gid),
                        "old_count": int(item.get("card_count", 0)),
                    }
                )

    return {
        "changed": bool(new_sets or count_changes or removed_sets),
        "new_sets": new_sets,
        "count_changes": count_changes,
        "removed_sets": removed_sets,
    }


def format_notification(diff: dict) -> tuple[str, str]:
    """Build ASCII title and concise UTF-8 body for ntfy."""
    lines: list[str] = []

    for lang in ("english", "japanese"):
        label = lang.capitalize()
        lang_new = [s for s in diff["new_sets"] if s["language"] == lang]
        lang_chg = [s for s in diff["count_changes"] if s["language"] == lang]
        lang_rem = [s for s in diff["removed_sets"] if s["language"] == lang]
        if not (lang_new or lang_chg or lang_rem):
            continue

        lines.append(f"[{label}]")
        for s in lang_new:
            rel = s["release_date"][:10] if s["release_date"] else "TBD"
            lines.append(f"+ NEW: {s['name']} ({s['card_count']} cards, {rel})")
        for s in lang_chg:
            sign = "+" if s["delta"] > 0 else ""
            lines.append(
                f"~ CARDS: {s['name']}: {s['old_count']} -> {s['new_count']} ({sign}{s['delta']})"
            )
        for s in lang_rem:
            lines.append(f"- REMOVED: {s['name']} (was {s['old_count']} cards)")

    title = "Collectr Pokemon Set Update"
    body = "\n".join(lines)
    if len(body.encode("utf-8")) > 3800:
        body = body[:3700] + "\n... (more changes on Collectr)"
    return title, body


def send_ntfy(topic: str, title: str, body: str, click_url: str, server: str = "https://ntfy.sh") -> None:
    """Publish a push notification to an ntfy topic."""
    url = f"{server.rstrip('/')}/{topic.strip()}"
    req = urllib.request.Request(
        url,
        data=body.encode("utf-8"),
        method="POST",
        headers={
            "Title": title,
            "Priority": "high",
            "Tags": "sparkles,joker",
            "Click": click_url,
            "Content-Type": "text/plain; charset=utf-8",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            if resp.status >= 300:
                raise RuntimeError(f"ntfy returned HTTP {resp.status}")
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"ntfy HTTP {exc.code}: {detail}") from exc


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", action="store_true", help="Write baseline.json without notifying.")
    parser.add_argument("--test-notify", action="store_true", help="Send a test ntfy notification.")
    parser.add_argument("--alert", default="", help="Send one ntfy alert with this text and exit; used when a run fails.")
    parser.add_argument("--dry-run", action="store_true", help="Check diff without writing or notifying.")
    args = parser.parse_args()

    topic = os.environ.get("NTFY_TOPIC", "").strip()
    server = os.environ.get("NTFY_SERVER", "https://ntfy.sh").strip() or "https://ntfy.sh"

    if args.alert:
        if not topic:
            print("NTFY_TOPIC is required for --alert", file=sys.stderr)
            return 1
        send_ntfy(topic, "Collectr Monitor FAILED", args.alert, URLS["english"], server=server)
        print("Failure alert sent.")
        return 0

    if args.test_notify:
        if not topic:
            print("NTFY_TOPIC is required for --test-notify", file=sys.stderr)
            return 1
        now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        send_ntfy(
            topic,
            "Collectr Monitor Connected",
            f"Test alert from GitHub Actions ({now}). Phone push notifications are active.",
            URLS["english"],
            server=server,
        )
        print("Test notification sent.")
        return 0

    live = fetch_all_sets()
    print(
        f"Fetched live sets: english={len(live['english'])}, japanese={len(live['japanese'])}"
    )

    if args.seed:
        save_baseline(BASELINE_PATH, live)
        print(f"Seeded {BASELINE_PATH}")
        return 0

    baseline = load_baseline(BASELINE_PATH)
    if not baseline.get("english") and not baseline.get("japanese"):
        save_baseline(BASELINE_PATH, live)
        print("Initialized empty baseline without notifying.")
        return 0

    diff = compute_diff(baseline, live)
    if not diff["changed"]:
        print("No new sets or card-count changes.")
        return 0

    title, body = format_notification(diff)
    print(body)

    if args.dry_run:
        return 0

    # Log and baseline first: a notification failure must never lose a detection.
    detected_at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    logged = append_changes_log(CHANGES_LOG_PATH, diff, detected_at)
    save_baseline(BASELINE_PATH, live)

    click_url = (
        URLS["japanese"]
        if all(
            s["language"] == "japanese"
            for s in (diff["new_sets"] + diff["count_changes"] + diff["removed_sets"])
        )
        else URLS["english"]
    )
    notify_error = ""
    if not topic:
        notify_error = "NTFY_TOPIC is missing"
    else:
        try:
            send_ntfy(topic, title, body, click_url, server=server)
        except Exception as exc:  # noqa: BLE001
            notify_error = str(exc)

    print(f"Logged {logged} addition(s) and updated baseline.")
    if notify_error:
        # The detection is safe on disk, but an alert that never left is a
        # broken pipeline: fail the run so the workflow's failure step reports it.
        print(f"WARNING: notification not sent: {notify_error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
