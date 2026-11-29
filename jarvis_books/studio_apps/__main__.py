"""python -m jarvis_books.studio_apps <call> ['{"json": "args"}']: the Studio API from a terminal (Agent S, scripts)."""
import json
import sys

from jarvis_books.studio_apps.api import CALLS, StudioApps


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ("-h", "--help"):
        print("usage: python -m jarvis_books.studio_apps <call> ['{json args}']\ncalls: " + ", ".join(CALLS))
        return 0 if argv else 2
    try:
        args = json.loads(argv[1]) if len(argv) > 1 else {}
    except json.JSONDecodeError as exc:
        print(json.dumps({"ok": False, "error": f"the arguments aren't JSON: {exc}"}))
        return 2
    out = StudioApps().call(argv[0], args)
    print(json.dumps(out, indent=1, default=str))
    return 0 if out.get("ok", True) else 1


if __name__ == "__main__":
    sys.exit(main())
