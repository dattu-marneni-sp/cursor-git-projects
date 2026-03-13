#!/usr/bin/env python3
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Any, Dict, Iterable, List, Optional, Tuple


SLACK_API_BASE = "https://slack.com/api/"


@dataclass(frozen=True)
class SlackConfig:
    token: str
    channel: str
    oldest: float
    include_threads: bool
    limit: int


def _now() -> float:
    return time.time()


def _env_token() -> Optional[str]:
    # Common env var names across teams/tools.
    for key in ("SLACK_BOT_TOKEN", "SLACK_TOKEN", "SLACK_USER_TOKEN"):
        val = os.environ.get(key)
        if val:
            return val.strip()
    return None


def _api_call(token: str, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
    url = SLACK_API_BASE + method
    qs = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    req = urllib.request.Request(url + "?" + qs, method="GET")
    req.add_header("Authorization", f"Bearer {token}")
    req.add_header("Content-Type", "application/x-www-form-urlencoded")

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read()
    except urllib.error.HTTPError as e:
        body = e.read()
        raise RuntimeError(f"Slack API HTTP {e.code}: {body[:500]!r}") from e
    except Exception as e:
        raise RuntimeError(f"Slack API request failed: {type(e).__name__}: {e}") from e

    try:
        data = json.loads(raw.decode("utf-8"))
    except Exception as e:
        raise RuntimeError(f"Failed to decode Slack response: {raw[:500]!r}") from e

    if not data.get("ok", False):
        err = data.get("error", "unknown_error")
        extra = {k: data.get(k) for k in ("needed", "provided", "warning") if k in data}
        raise RuntimeError(f"Slack API error: {err}" + (f" ({extra})" if extra else ""))

    return data


def _paginate_history(cfg: SlackConfig) -> List[Dict[str, Any]]:
    messages: List[Dict[str, Any]] = []
    cursor: Optional[str] = None

    while True:
        data = _api_call(
            cfg.token,
            "conversations.history",
            {
                "channel": cfg.channel,
                "oldest": f"{cfg.oldest:.6f}",
                "limit": cfg.limit,
                "cursor": cursor,
                "inclusive": "true",
            },
        )
        batch = data.get("messages", []) or []
        messages.extend(batch)

        cursor = (data.get("response_metadata") or {}).get("next_cursor") or None
        if not cursor:
            break

    return messages


def _thread_replies(token: str, channel: str, thread_ts: str, limit: int) -> List[Dict[str, Any]]:
    replies: List[Dict[str, Any]] = []
    cursor: Optional[str] = None

    while True:
        data = _api_call(
            token,
            "conversations.replies",
            {"channel": channel, "ts": thread_ts, "limit": limit, "cursor": cursor, "inclusive": "true"},
        )
        batch = data.get("messages", []) or []
        replies.extend(batch)
        cursor = (data.get("response_metadata") or {}).get("next_cursor") or None
        if not cursor:
            break

    # First item is the parent message (same ts/thread_ts); avoid duplication.
    if replies and replies[0].get("ts") == thread_ts:
        replies = replies[1:]
    return replies


def _collect_threads(cfg: SlackConfig, messages: List[Dict[str, Any]]) -> Tuple[List[Dict[str, Any]], int]:
    if not cfg.include_threads:
        return messages, 0

    added = 0
    # Only expand threads that have replies, and where the current message is the thread parent.
    thread_parents = [
        m
        for m in messages
        if m.get("thread_ts")
        and m.get("reply_count")
        and str(m.get("ts")) == str(m.get("thread_ts"))
    ]

    for m in thread_parents:
        thread_ts = str(m["thread_ts"])
        replies = _thread_replies(cfg.token, cfg.channel, thread_ts, cfg.limit)
        if replies:
            messages.extend(replies)
            added += len(replies)

    return messages, added


def _minimal_message(m: Dict[str, Any]) -> Dict[str, Any]:
    # Keep a stable subset to avoid huge payloads, but preserve enough for summarization.
    keys = (
        "type",
        "subtype",
        "ts",
        "thread_ts",
        "reply_count",
        "reply_users_count",
        "user",
        "username",
        "bot_id",
        "text",
        "blocks",
        "attachments",
        "files",
        "reactions",
        "client_msg_id",
        "team",
    )
    out = {k: m.get(k) for k in keys if k in m}
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Dump Slack channel messages from the last N days.")
    ap.add_argument("--channel", required=True, help="Slack channel ID (e.g., C0123ABCDEF).")
    ap.add_argument("--days", type=int, default=7, help="How many days back to fetch.")
    ap.add_argument("--limit", type=int, default=200, help="Slack API page size (max 200).")
    ap.add_argument(
        "--include-threads",
        action="store_true",
        help="Also fetch replies for thread parent messages.",
    )
    ap.add_argument(
        "--out",
        default="slack_dump.json",
        help="Output JSON file path.",
    )
    args = ap.parse_args()

    token = _env_token()
    if not token:
        print(
            "Missing Slack token. Set one of SLACK_BOT_TOKEN, SLACK_TOKEN, or SLACK_USER_TOKEN and rerun.",
            file=sys.stderr,
        )
        return 2

    if args.days <= 0:
        print("--days must be > 0", file=sys.stderr)
        return 2

    limit = max(1, min(200, args.limit))
    oldest = _now() - (args.days * 86400)

    cfg = SlackConfig(
        token=token,
        channel=args.channel,
        oldest=oldest,
        include_threads=bool(args.include_threads),
        limit=limit,
    )

    messages = _paginate_history(cfg)
    messages, replies_added = _collect_threads(cfg, messages)

    # Normalize sort by timestamp for easy reading downstream.
    def _ts(m: Dict[str, Any]) -> float:
        try:
            return float(m.get("ts", 0.0))
        except Exception:
            return 0.0

    messages = sorted(messages, key=_ts)

    payload = {
        "channel": cfg.channel,
        "oldest_unix": cfg.oldest,
        "latest_unix": _now(),
        "include_threads": cfg.include_threads,
        "base_message_count": len(messages) - replies_added,
        "thread_reply_count_added": replies_added,
        "total_message_count": len(messages),
        "messages": [_minimal_message(m) for m in messages],
    }

    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
        f.write("\n")

    print(f"Wrote {payload['total_message_count']} messages to {args.out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

