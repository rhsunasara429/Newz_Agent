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


def contains_kw(text_l: str, kw: str) -> bool:
    """Single-word keywords need word boundaries, else "llm" matches
    "Skillmatics", "gemini" matches "Geminid" (meteor shower!), and
    "upi" matches "occupies". Multi-word phrases stay substring
    matches so plurals like "ai models" still hit "ai model"."""
    if " " not in kw:
        trailing = "" if kw.endswith(".") else r"\b"
        return re.search(r"\b" + re.escape(kw) + trailing, text_l) is not None
    return kw in text_l


def score_item(title: str, summary: str, config: dict):
    title_l, summary_l = title.lower(), summary.lower()
    total, best_cat, best_cat_score = 0, "General", -1
    matched = set()
    for cat, block in config["categories"].items():
        cat_score = 0
        for kw in block["keywords"]:
            if contains_kw(title_l, kw):
                cat_score += block["weight"] * 3
                matched.add(kw)
            if contains_kw(summary_l, kw):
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
        if contains_kw(title_l, kw):
            total -= 8
    return total, best_cat


def is_indian_signal(title: str, summary: str, source_name: str,
                     source_href: str, config: dict) -> bool:
    """True if the story looks Indian: India-related term (incl.
    city names / crore / lakh), a known Indian publisher, or a .in domain."""
    text = f"{title} {summary}".lower()
    if any(contains_kw(text, term) for term in config.get("india_terms", [])):
        return True
    src = (source_name or "").lower()
    if any(pub in src for pub in config.get("indian_publishers", [])):
        return True
    for value in (source_name, source_href):
        candidate = value or ""
        host = urlparse(candidate).netloc.lower() if "://" in candidate else candidate.lower()
        if host.endswith(".in"):
            return True
    return False


def fetch_candidates(config: dict):
    settings = config["settings"]
    max_age = timedelta(hours=settings["max_age_hours"])
    now_utc = datetime.now(timezone.utc)
    candidates = []
    dropped_non_india = 0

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
            source_href = ""
            if is_google:
                src = entry.get("source")
                src_title = ""
                if isinstance(src, dict):
                    src_title = clean_text(str(src.get("title", "")))
                    source_href = str(src.get("href", "") or "")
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
            # India-only for news, EXCEPT self-development: Indian
            # publishers rarely run such stories, so those reserved
            # slots (age-gated below) may be global evergreen articles.
            if settings.get("require_india") and category != "Self Development":
                effective_source = source_name if is_google else (
                    urlparse(link).netloc.replace("www.", "") or feed["name"]
                )
                if not is_indian_signal(title, summary, effective_source,
                                        source_href, config):
                    dropped_non_india += 1
                    continue
            if not summary:
                # Google News rows have no excerpt; prefer sources
                # that give us a real 1-line summary when scores tie.
                score -= 2
            if when:
                # Self-development is evergreen advice, and Indian
                # publishers rarely publish it as daily news, so those
                # picks may be up to 30 days old. Everything else must
                # be within max_age_hours.
                limit = max_age
                if category == "Self Development":
                    limit = timedelta(
                        days=settings.get("self_dev_max_age_days", 30))
                if now_utc - when > limit:
                    continue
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
    if dropped_non_india:
        log.info("Dropped %d non-Indian candidates", dropped_non_india)
    return candidates


def rank_top10(candidates, settings):
    ranked = sorted(candidates, key=lambda c: c["score"], reverse=True)
    chosen, chosen_ids, per_source = [], set(), {}

    def try_add(item):
        if id(item) in chosen_ids:
            return False
        if per_source.get(item["source"], 0) >= settings["max_per_source"]:
            return False
        if any(similar(item["_tokens"], c["_tokens"]) for c in chosen):
            return False
        chosen.append(item)
        chosen_ids.add(id(item))
        per_source[item["source"]] = per_source.get(item["source"], 0) + 1
        return True

    def quota_pass(min_score):
        # Guarantee representation for priority categories (e.g. at
        # least 4 AI-tools releases and 2 self-development items)
        # when such stories exist above the score threshold.
        for cat, quota in settings.get("category_quotas", {}).items():
            have = sum(1 for c in chosen if c["category"] == cat)
            for item in ranked:
                if have >= quota or len(chosen) >= settings["top_n"]:
                    break
                if item["category"] != cat or item["score"] < min_score:
                    continue
                if try_add(item):
                    have += 1

    def fill_pass(min_score):
        for item in ranked:
            if len(chosen) >= settings["top_n"]:
                break
            if item["score"] < min_score:
                continue
            try_add(item)

    quota_pass(settings["min_score"])
    fill_pass(settings["min_score"])
    quota_pass(0)   # relax threshold to always fill the Top 10
    fill_pass(0)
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
        f"<i>B.Tech CSE (AI/ML) · Indian AI tools &amp; releases, self development, startups</i>",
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
    parser.add_argument("--force", action="store_true",
                        help="Send even if today's Top 10 was already sent")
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

    # Already-sent-today guard: the external 8:00 AM pinger and the
    # GitHub cron fallback can both fire on the same day. Whoever
    # sends first records today's stories in sent_history.json;
    # later runs that day exit cleanly instead of sending a second
    # (different) Top 10. --dry-run previews and --force always bypass.
    force = args.force or os.environ.get(
        "NEWS_FORCE_SEND", "").strip().lower() in ("true", "1", "yes")
    if not args.dry_run and not force:
        sent_today = 0
        for entry in load_sent_history():
            try:
                sent_at = datetime.fromisoformat(entry.get("sent_at", ""))
            except ValueError:
                continue
            if sent_at.tzinfo is not None:
                sent_at = sent_at.astimezone(ist)
            if sent_at.date() == now_ist.date():
                sent_today += 1
        if sent_today >= config["settings"]["top_n"]:
            log.info("Already sent today's Top %d (%d stories on %s); "
                     "skipping. Use --force to resend.",
                     config["settings"]["top_n"], sent_today,
                     now_ist.date())
            print("Already sent today's news — skipping. "
                  "Use --force to resend.")
            return 0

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
