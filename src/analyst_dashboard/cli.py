"""Command-line data refresh."""

from contextlib import closing
import argparse
from collections import Counter

from .data import connect, refresh


def main() -> None:
    parser = argparse.ArgumentParser(description="Refresh analyst data for the Nasdaq $2B+ universe")
    parser.add_argument("--limit", type=int, help="Temporarily refresh only the N largest eligible stocks")
    parser.add_argument("--force", action="store_true", help="Bypass cached research and quotes")
    parser.add_argument("--verbose", action="store_true", help="Include individual ticker results")
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be positive")
    with closing(connect()) as connection:
        results = refresh(connection, limit=args.limit, force=args.force)
    for ticker, result in results.items():
        if args.verbose or ticker in ("Nasdaq", "Provider") or "failed" in result:
            print(f"{ticker}: {result}")
    for status, count in Counter(r for t,r in results.items() if t not in ("Nasdaq", "Provider")).items():
        if "failed" not in status:
            print(f"{status}: {count}")
