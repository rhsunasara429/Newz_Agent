#!/usr/bin/env python3
"""
Newz Agent: fetches news from RSS/Google News, ranks it against your
profile in config.json, picks the Top 10, and sends it to Telegram.

Runs on GitHub Actions at 08:00 IST daily (2:30 UTC) - works even
when your PC is off.

Usage:
  python news_agent.py --dry-run        # preview only, no Telegram send
  python news_agent.py --test-telegram  # send a short test message
  python news_agent.py                  # fetch, rank, send to Telegram
"""

import argparse
import html
import json
import logging
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import feedparser
import requests

BASE_DIR = Path(__file__).resolve().parent
CONFIG_PATH = BASE_DIR / "config.json"
LOG_DIR = BASE_DIR / "logs"
LATEST_PATH = BASE_DIR / "latest_news.md"
HISTORY_PATH = BASE_DIR / "sent_history.json"
USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
)
log = logging.getLogger("news_agent")


def load_dotenv(path: Path) -> None:
    """Minimal .env loader (no extra dependency). Real env vars win."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def clean_text(raw: str) -> str:
    text = re.sub(r"<[^>]+>", " ", raw or "")
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def truncate(text: str, limit: int = 180) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit].rsplit(" ", 1)[0].rstrip(" ,;:")
    return cut + "..." if cut else text[:limit] + "..."


def tokens(text: str) -> set:
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def similar(t_a: set, t_b: set) -> bool:
    """Jaccard similarity - treats same story from 2 sites as duplicate."""
    if not t_a or not t_b:
        return False
    return len(t_a & t_b) / len(t_a | t_b) >= 0.6


def entry_datetime(entry) -> datetime | None:
    parsed = getattr(entry, "published_parsed", None) or getattr(
        entry, "updated_parsed", None
    )
    if not parsed:
        return None
    try:
        return datetime(*parsed[:6], tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def score_item(title: str, summary: str, config: dict):
    title_l, summary_l = title.lower(), summary.lower()
    total, best_cat, best_cat_score = 0, "General", -1
    matched = set()
    for cat, block in config["categories"].items():
        cat_score = 0
        for kw in block["keywords"]:
            if kw in title_l:
                cat_score += block["weight"] * 3
                matched.add(kw)
            if kw in summary_l:
                cat_score += block["weight"]
                matched.add(kw)
        total += cat_score
        if cat_score > best_cat_score:
            best_cat, best_cat_score = cat, cat_score
    # Reward stories hitting several of your topics, not just one
    # keyword phrase (keeps marginal keyword-stuffed posts out).
    if len(matched) >= 2:
        total += min(12, 3 * (len(matched) - 1))
    for kw in config.get("avoid_keywords", []):
        if kw in title_l:
            total -= 8
    return total, best_cat


def fetch_candidates(config: dict):
    settings = config["settings"]
    max_age = timedelta(hours=settings["max_age_hours"])
    now_utc = datetime.now(timezone.utc)
    candidates = []

    for feed in config["feeds"]:
        try:
            parsed = feedparser.parse(
                feed["url"], agent=USER_AGENT,
                referrer="https://news.google.com/",
            )
        except Exception as exc:  # one bad feed must not kill the run
            log.warning("Feed failed (%s): %s", feed["name"], exc)
            continue
        if getattr(parsed, "bozo", False) and not parsed.entries:
            log.warning("Feed empty (%s): %s", feed["name"], feed["url"])
            continue

        kept = 0
        for entry in parsed.entries[:40]:
            title = clean_text(entry.get("title", ""))
            if not title:
                continue
            link = (entry.get("link") or "").strip()
            if not link:
                continue
            # Google News: take the real publisher name (not
            # "news.google.com", which would also break the
            # max-2-per-source rule) and drop the " - Source" suffix.
            is_google = "Google News" in feed["name"]
            source_name = feed["name"]
            if is_google:
                src = entry.get("source")
                src_title = ""
                if isinstance(src, dict):
                    src_title = clean_text(str(src.get("title", "")))
                elif src is not None:
                    src_title = clean_text(str(getattr(src, "title", "") or src))
                if src_title:
                    source_name = src_title
                if " - " in title:
                    suffix = title.rsplit(" - ", 1)[1].strip()
                    if not src_title and suffix:
                        source_name = suffix
                    title = title.rsplit(" - ", 1)[0].strip()

            when = entry_datetime(entry)
            if when and now_utc - when > max_age:
                continue

            summary_raw = clean_text(entry.get("summary", ""))
            if is_google:
                # Google rows repeat the headline (+ source) as the
                # "summary"; strip that so we don't print it twice.
                if summary_raw.lower().startswith(title.lower()):
                    summary_raw = summary_raw[len(title):].strip(" -:·|")
                if source_name and summary_raw.lower().endswith(source_name.lower()):
                    summary_raw = summary_raw[:-len(source_name)].strip(" -:·|")
                if summary_raw.lower() in (title.lower(), source_name.lower()):
                    summary_raw = ""
            summary = truncate(summary_raw, 180)
            score, category = score_item(title, summary, config)
            if not summary:
                # Google News rows have no excerpt; prefer sources
                # that give us a real 1-line summary when scores tie.
                score -= 2
            score += feed.get("bonus", 0)
            if when:
                age_h = (now_utc - when).total_seconds() / 3600
                score += max(0, 3 - age_h / 12)  # small recency bonus

            candidates.append({
                "title": title,
                "link": link,
                "summary": summary or "Tap the headline to read more.",
                "source": source_name if is_google else (
                    urlparse(link).netloc.replace("www.", "") or feed["name"]
                ),
                "category": category,
                "score": round(score, 1),
                "published": when,
                "_tokens": tokens(title),
            })
            kept += 1
        log.info("Feed %-38s kept %d candidates", feed["name"], kept)
    return candidates


def rank_top10(candidates, settings):
    ranked = sorted(candidates, key=lambda c: c["score"], reverse=True)

    def pick(min_score):
        chosen, per_source = [], {}
        for item in ranked:
            if item["score"] < min_score:
                continue
            if per_source.get(item["source"], 0) >= settings["max_per_source"]:
                continue
            if any(similar(item["_tokens"], c["_tokens"]) for c in chosen):
                continue
            chosen.append(item)
            per_source[item["source"]] = per_source.get(item["source"], 0) + 1
            if len(chosen) >= settings["top_n"]:
                break
        return chosen

    chosen = pick(settings["min_score"])
    if len(chosen) < settings["top_n"]:  # relax threshold to always fill 10
        chosen = pick(0)
    return chosen


def load_sent_history():
    if not HISTORY_PATH.exists():
        return []
    try:
        data = json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    return data if isinstance(data, list) else []


def filter_sent(candidates, history):
    """Drop stories already sent in previous days (same link or
    near-identical headline), so daily briefings don't repeat."""
    if not history:
        return candidates
    sent_links = {h.get("link", "") for h in history}
    sent_tokens = [tokens(h.get("title", "")) for h in history if h.get("title")]
    kept = []
    for item in candidates:
        if item["link"] in sent_links:
            continue
        if any(similar(item["_tokens"], st) for st in sent_tokens):
            continue
        kept.append(item)
    return kept


def record_sent(items, now_ist: datetime) -> None:
    history = load_sent_history()
    cutoff = now_ist - timedelta(days=7)
    fresh = []
    for entry in history:
        try:
            if datetime.fromisoformat(entry.get("sent_at", "")) >= cutoff:
                fresh.append(entry)
        except ValueError:
            fresh.append(entry)
    for item in items:
        fresh.append({
            "link": item["link"],
            "title": item["title"],
            "source": item["source"],
            "sent_at": now_ist.isoformat(),
        })
    HISTORY_PATH.write_text(
        json.dumps(fresh, indent=2, ensure_ascii=False), encoding="utf-8")


def format_telegram(items, now_ist: datetime) -> str:
    header_date = now_ist.strftime("%a, %d %b %Y")
    lines = [
        f"📰 <b>Top 10 News for You</b>",
        f"<b>{header_date} · 8:00 AM IST</b>",
        f"<i>B.Tech CSE (AI/ML) · AI tools, startups, business &amp; personal development</i>",
        "",
    ]
    for i, item in enumerate(items, 1):
        lines.append(
            f"<b>{i}. <a href=\"{html.escape(item['link'], quote=True)}\">"
            f"{html.escape(item['title'])}</a></b>"
        )
        lines.append(
            f"<i>[{html.escape(item['category'])}] · "
            f"{html.escape(item['source'])}</i>"
        )
        lines.append(html.escape(item["summary"]))
        lines.append("")
    lines.append("<i>Sent by your Newz Agent</i>")
    return "\n".join(lines)


def format_markdown(items, now_ist: datetime) -> str:
    lines = [f"# Top 10 News - {now_ist:%a, %d %b %Y} 8:00 AM IST", ""]
    for i, item in enumerate(items, 1):
        lines += [
            f"## {i}. [{item['title']}]({item['link']})",
            f"*{item['category']} · {item['source']} (score {item['score']})*",
            "",
            item["summary"],
            "",
        ]
    return "\n".join(lines)


def telegram_send(text: str, token: str, chat_id: str) -> None:
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    # Telegram limit is 4096 chars; chunk on blank lines, never mid-link line.
    chunks, current = [], ""
    for para in text.split("\n\n"):
        block = para + "\n\n"
        if len(current) + len(block) > 4000 and current:
            chunks.append(current)
            current = block
        else:
            current += block
    if current.strip():
        chunks.append(current)

    for chunk in chunks:
        resp = requests.post(url, json={
            "chat_id": chat_id,
            "text": chunk,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }, timeout=30)
        resp.raise_for_status()
        log.info("Telegram message sent (%d chars)", len(chunk))


def main() -> int:
    try:  # Windows consoles default to cp1252 and choke on emoji
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except (AttributeError, ValueError):
        pass
    parser = argparse.ArgumentParser(description="Daily Top 10 News Agent")
    parser.add_argument("--dry-run", action="store_true",
                        help="Preview only - do not send to Telegram")
    parser.add_argument("--test-telegram", action="store_true",
                        help="Send a short test message to Telegram and exit")
    args = parser.parse_args()

    LOG_DIR.mkdir(exist_ok=True)
    root = logging.getLogger()
    if not any(getattr(h, "_news_agent_file", False) for h in root.handlers):
        fh = logging.FileHandler(LOG_DIR / "news_agent.log", encoding="utf-8")
        fh.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
        fh._news_agent_file = True
        root.addHandler(fh)
    load_dotenv(BASE_DIR / ".env")

    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

    if args.test_telegram:
        if not token or not chat_id:
            log.error("TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set")
            return 1
        telegram_send(
            "✅ <b>Newz Agent test</b>\nYour Telegram connection works. "
            "The daily Top 10 will arrive here at 8:00 AM IST.",
            token, chat_id)
        print("Test message sent. Check Telegram.")
        return 0

    config = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    ist = ZoneInfo(config["profile"]["timezone"])
    now_ist = datetime.now(ist)

    candidates = fetch_candidates(config)
    history = load_sent_history()
    candidates = filter_sent(candidates, history)
    log.info("Total candidates after history filter: %d", len(candidates))
    if not candidates:
        log.error("No candidates fetched from any feed")
        return 1

    items = rank_top10(candidates, config["settings"])
    if not items:
        log.error("No items passed ranking")
        return 1

    message = format_telegram(items, now_ist)
    LATEST_PATH.write_text(format_markdown(items, now_ist), encoding="utf-8")

    if args.dry_run:
        # Plain-text preview for the terminal (strip the HTML tags).
        preview = re.sub(r"<[^>]+>", "", message)
        preview = html.unescape(preview)
        print(preview)
        print(f"\n[dry-run] {len(items)} items written to {LATEST_PATH}")
        return 0

    if not token or not chat_id:
        log.error(
            "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set. "
            "For local preview run with --dry-run, or add secrets "
            "(see README.md)."
        )
        print("Missing Telegram secrets. Saved preview to latest_news.md")
        return 1

    telegram_send(message, token, chat_id)
    record_sent(items, now_ist)
    log.info("Sent Top %d to Telegram", len(items))
    print(f"Sent Top {len(items)} to Telegram. Backup: {LATEST_PATH}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
