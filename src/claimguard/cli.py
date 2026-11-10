"""`claimguard refs <file>`: exit 0 when every reference is OK, 1 otherwise, 2 on usage errors."""

import argparse
import json
import os
import sys
from pathlib import Path

from pybtex.exceptions import PybtexError

from . import refs


def main(argv=None) -> int:
    default_cache = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "claimguard"
    parser = argparse.ArgumentParser(prog="claimguard")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("refs", help="resolve every reference via Crossref, then OpenAlex")
    p.add_argument("file", type=Path, help=".bib, .tex or .md")
    p.add_argument("--offline", action="store_true", help="use the cache only, no network")
    p.add_argument("--cache-dir", type=Path, default=default_cache, help=f"default: {default_cache}")
    p.add_argument("--json", type=Path, default=Path("claimguard-refs.json"), metavar="PATH",
                   help="where to write the JSON report (default: ./claimguard-refs.json; '-' for stdout)")
    p.add_argument("--bib", type=Path, action="append", default=[],
                   help="extra .bib for cite keys in .tex/.md (repeatable)")
    args = parser.parse_args(argv)

    try:
        report = refs.run(args.file, args.cache_dir, args.offline, args.bib)
        text = json.dumps(report, indent=2, ensure_ascii=False)
        if str(args.json) != "-":
            args.json.write_text(text + "\n", encoding="utf-8")
    except (OSError, ValueError, PybtexError) as e:
        print(f"claimguard: error: {e}", file=sys.stderr)
        return 2
    if str(args.json) == "-":
        print(text)
    else:
        print(refs.table(report))
        print(f"report: {args.json}")
    return 1 if report["summary"]["MISMATCH"] or report["summary"]["NOT FOUND"] else 0


if __name__ == "__main__":
    sys.exit(main())
