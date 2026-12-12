"""Read Slack conversations with a user token supplied through the environment."""

import argparse
import json
import os
import sys

import httpx

_API_BASE = "https://slack.com/api"


def read_page(
    client: httpx.Client, method: str, params: dict[str, str | int]
) -> dict:
    response = client.get(f"{_API_BASE}/{method}", params=params)
    if response.status_code == 429:
        retry_after = response.headers.get("retry-after", "later")
        raise RuntimeError(f"Slack rate limit reached; retry after {retry_after} seconds")
    if response.status_code != 200:
        raise RuntimeError(f"Slack HTTP error: {response.status_code}")
    data = response.json()
    if not data.get("ok"):
        raise RuntimeError(f"Slack API error: {data.get('error', 'unknown_error')}")
    return data


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    channels = commands.add_parser("channels", help="List accessible public and private channels")
    channels.add_argument("--limit", type=int, default=100)
    history = commands.add_parser("history", help="Read one page of channel messages")
    history.add_argument("--channel", required=True, help="Channel ID, e.g. C0123456789")
    history.add_argument("--oldest", help="Optional Slack timestamp lower bound")
    history.add_argument("--latest", help="Optional Slack timestamp upper bound")
    history.add_argument("--limit", type=int, default=15)
    replies = commands.add_parser("replies", help="Read one page of thread replies")
    replies.add_argument("--channel", required=True, help="Channel ID")
    replies.add_argument("--ts", required=True, help="Parent message timestamp")
    replies.add_argument("--limit", type=int, default=15)
    for command in (channels, history, replies):
        command.add_argument("--cursor", help="next_cursor from the previous response")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    token = os.environ.get("TARS_SLACK_USER_TOKEN", "").strip()
    if not token:
        parser.error("TARS_SLACK_USER_TOKEN must be set in the TARS process environment")
    if token.startswith("xoxc-"):
        parser.error("browser session tokens (xoxc-) are not supported; use a Slack app OAuth user token (xoxp-)")
    if not 1 <= args.limit <= 200:
        parser.error("--limit must be between 1 and 200")

    params: dict[str, str | int] = {"limit": args.limit}
    if args.cursor:
        params["cursor"] = args.cursor
    if args.command == "channels":
        method = "conversations.list"
        params["types"] = "public_channel,private_channel"
    else:
        method = "conversations.history" if args.command == "history" else "conversations.replies"
        params["channel"] = args.channel
        if args.command == "history":
            for bound in ("oldest", "latest"):
                if getattr(args, bound):
                    params[bound] = getattr(args, bound)
        else:
            params["ts"] = args.ts

    try:
        with httpx.Client(headers={"Authorization": f"Bearer {token}"}, timeout=15) as client:
            data = read_page(client, method, params)
    except (httpx.HTTPError, ValueError, RuntimeError) as exc:
        print(f"Slack read failed: {exc}", file=sys.stderr)
        return 1

    field = "channels" if args.command == "channels" else "messages"
    next_cursor = data.get("response_metadata", {}).get("next_cursor", "")
    print(json.dumps({
        field: data.get(field, []),
        "next_cursor": next_cursor,
        "has_more": bool(next_cursor or data.get("has_more", False)),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
