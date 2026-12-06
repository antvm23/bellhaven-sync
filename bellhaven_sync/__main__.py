"""CLI:  python -m bellhaven_sync run     (daily job: scrape + match + queue)
       python -m bellhaven_sync serve   (review app on http://localhost:5050)
       python -m bellhaven_sync reset [--dry-run]   (restore sandbox to baseline)
"""
from __future__ import annotations

import json
import sys


def main() -> None:
    cmd = sys.argv[1] if len(sys.argv) > 1 else "run"
    if cmd == "run":
        from .crm import CRM
        from .pipeline import run
        from .store import Store
        out = run(Store(), CRM())
        print(json.dumps({k: v for k, v in out["stats"].items() if k != "classification"}, indent=2))
        for w in out["warnings"]:
            print("WARNING:", w)
    elif cmd == "reset":
        from .crm import CRM
        from .reset import reset
        from .store import Store
        out = reset(Store(), CRM(), dry_run="--dry-run" in sys.argv)
        print(json.dumps(out, indent=2))
    elif cmd == "serve":
        from .app import create_app
        port = int(sys.argv[2]) if len(sys.argv) > 2 else 5050
        create_app().run(host="127.0.0.1", port=port, debug=False)
    else:
        print(__doc__)
        sys.exit(1)


if __name__ == "__main__":
    main()
