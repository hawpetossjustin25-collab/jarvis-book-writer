"""Package one commit of Jarvis (with InsanePrime) as a preview release: the zip of exactly the files tracked at that
commit (git archive, so the same commit always gives the same bytes and nothing untracked, like keys or books, can
get in), SHA256SUMS.txt, update-manifest.json and release notes. Used by .github/workflows/insaneprime-updates.yml.

    python scripts/package_release.py --out staging/release [--repo DIR] [--run-url URL] [--github-env FILE]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from jarvis_books.insaneprime.updates import MANIFEST, PRODUCT, SUMS, SUPPORTED_SCHEMA, TAG_PREFIX  # noqa: E402

RUNTIME = "win-x64"
CHANNEL = "preview"
# Files that must never be published, whatever is tracked: keys, sealed secrets, environment files, databases.
PRIVATE = re.compile(r"(^|/)(\.env(\..*)?|.*\.(key|pem|pfx|p12|db|sqlite3?)|id_(rsa|ed25519)(\.pub)?|"
                     r"credentials?\.json|token\.json|client_secret.*\.json)$", re.I)


class PackageError(RuntimeError):
    pass


def _git(repo: Path, *args: str) -> str:
    out = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if out.returncode != 0:
        raise PackageError(f"git {' '.join(args)} failed: {out.stderr.strip()}")
    return out.stdout.strip()


def app_version(repo: Path, commit: str) -> str:
    text = _git(repo, "show", f"{commit}:pyproject.toml")
    m = re.search(r'^version\s*=\s*"([0-9]+\.[0-9]+\.[0-9]+)"', text, re.M)
    if not m:
        raise PackageError("pyproject.toml has no version = \"X.Y.Z\"")
    return m.group(1)


def package(repo: Path, out: Path, run_url: str = "", built_at: str = "") -> dict:
    repo = Path(repo).resolve()
    commit = _git(repo, "rev-parse", "HEAD")
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise PackageError(f"unexpected commit id {commit!r}")
    short = commit[:12]
    version = f"{app_version(repo, commit)}-preview+{short}"
    tag = TAG_PREFIX + short
    zip_name = f"JarvisBookWriter-{version.replace('+', '-')}-{RUNTIME}.zip"
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    zip_path = out / zip_name
    _git(repo, "archive", "--format=zip", f"--prefix=JarvisBookWriter-{short}/", "-o", str(zip_path), commit)
    with zipfile.ZipFile(zip_path) as z:
        names = z.namelist()
    bad = [n for n in names if PRIVATE.search(n)]  # checked after closing: Windows can't delete an open file
    problem = (f"refusing to publish private-looking files: {', '.join(bad[:10])}" if bad else
               "the package has no jarvis_books/__main__.py, so it wouldn't start"
               if f"JarvisBookWriter-{short}/jarvis_books/__main__.py" not in names else None)
    if problem:
        zip_path.unlink()
        raise PackageError(problem)
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    (out / SUMS).write_text(f"{digest}  {zip_name}\n", encoding="ascii", newline="\n")
    built_at = built_at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    manifest = {"schemaVersion": SUPPORTED_SCHEMA, "product": PRODUCT, "channel": CHANNEL, "version": version,
                "commit": commit, "builtAtUtc": built_at, "runtime": RUNTIME, "package": zip_name,
                "sha256": digest, "releaseTag": tag}
    (out / MANIFEST).write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8", newline="\n")
    notes = (f"Automated preview build of {PRODUCT}.\n\n- Version: {version}\n- Commit: {commit}\n"
             f"- Built at (UTC): {built_at}\n- Platform: Windows x64\n- Channel: {CHANNEL}\n"
             + (f"- Workflow run: {run_url}\n" if run_url else "")
             + f"\nThe package is the source of this commit. It isn't signed. Before installing it, check that its "
               f"SHA-256 matches {SUMS}. Jarvis never installs it by itself.\n")
    (out / "release-notes.md").write_text(notes, encoding="utf-8", newline="\n")
    return {**manifest, "files": [zip_name, SUMS, MANIFEST], "notes": "release-notes.md"}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", required=True)
    ap.add_argument("--repo", default=".")
    ap.add_argument("--run-url", default="")
    ap.add_argument("--built-at", default="")
    ap.add_argument("--github-env", default="", help="append VERSION, TAG, ZIP_NAME, COMMIT_SHA to this file")
    a = ap.parse_args(argv)
    try:
        info = package(Path(a.repo), Path(a.out), a.run_url, a.built_at)
    except PackageError as exc:
        print(f"package_release: {exc}", file=sys.stderr)
        return 1
    if a.github_env:
        with open(a.github_env, "a", encoding="utf-8") as f:
            f.write(f"VERSION={info['version']}\nTAG={info['releaseTag']}\nZIP_NAME={info['package']}\n"
                    f"COMMIT_SHA={info['commit']}\nZIP_SHA256={info['sha256']}\n")
    print(json.dumps(info, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
