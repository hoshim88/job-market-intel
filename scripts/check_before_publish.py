"""Look for private data before this repo becomes public.

Checks the current tracked files, every file version in every commit on every branch, and the commit
messages. It only reads: it changes nothing. It never prints the private text it finds, only the file
name, the commit and the type of problem.

Usage: python scripts/check_before_publish.py
Exit code: 0 = clean, 1 = at least one problem, 2 = no problem found, but a check was skipped
"""

import json
import os
import re
import subprocess
import sys
import unicodedata
from pathlib import Path
from urllib.parse import unquote, urlsplit

ROOT = Path(__file__).resolve().parent.parent
ENV_FILE = ROOT / ".env"
CV_FILE = ROOT / "data" / "cv.md"

CV_WORDS = 6    # this many words in a row count as CV text
MIN_VALUE = 8   # shorter .env values would match normal text by accident
CURRENT = "current files"
MESSAGE = "(commit message)"

# The checks, in the order of the table.
KEYS = "Exact values from .env"
KEY_LIKE = "Text that looks like a key"
FORBIDDEN = "Files that must stay private"
CV = "CV text"
EMAILS = "Email addresses in text"
COMMIT_EMAILS = "Author and committer emails"
OUTPUTS = "Notebooks with saved outputs"
MAC_PATH = "Full Mac path"
UNREADABLE = "Files that could not be read"
CHECKS = [KEYS, KEY_LIKE, FORBIDDEN, CV, EMAILS, COMMIT_EMAILS, OUTPUTS, MAC_PATH, UNREADABLE]

KEY_PATTERNS = {
    "OpenAI-style key (sk-)": r"(?<![A-Za-z0-9])sk-[A-Za-z0-9_-]{6,}",
    "Tavily-style key (tvly-)": r"(?<![A-Za-z0-9])tvly-[A-Za-z0-9_-]{6,}",
    "GitHub token": r"(?<![A-Za-z0-9])(?:gh[pousr]_|github_pat_)[A-Za-z0-9_]{16,}",
    "AWS key": r"(?<![A-Za-z0-9])(?:AKIA|ASIA)[A-Z0-9]{16}",
    "Google key": r"(?<![A-Za-z0-9])AIza[A-Za-z0-9_-]{30,}",
    "Slack token": r"(?<![A-Za-z0-9])xox[a-z]-[A-Za-z0-9-]{10,}",
    "private key": r"-----BEGIN [A-Z ]*PRIVATE KEY",
    "URL with a password": r"[A-Za-z][A-Za-z0-9+.]*://[^\s:/@\"'<>]*:[^\s/@\"'<>]+@",
}
# The fake values from .env.example. A match is ignored only if the whole value is equal to one of these.
PLACEHOLDERS = {
    "sk-fake-openai-key",
    "tvly-fake-tavily-key",
    "postgresql://fake_user:fake_password@localhost:5432/fake_database",
}
REST_OF_VALUE = r"[^\s\"'`<>]*"  # everything up to the next space or quote
EMAIL_PATTERN = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}")
MAC_PATH_PATTERN = re.compile(r"/Users/[A-Za-z0-9._-]+")
CV_NAME_PATTERN = re.compile(r"(?:^|[^a-z])(?:cv|resume|lebenslauf)(?:[^a-z]|$)")


def git(*args):
    """Run a git command that only reads, and return its raw output."""
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, check=True).stdout


def is_noreply(email):
    email = email.lower()
    return email.endswith("@users.noreply.github.com") or email == "noreply@github.com"


# ---------- Private files: only kept in memory ----------

def load_env_patterns():
    """Return (search patterns by name, names that could not be searched), or None without .env."""
    if not ENV_FILE.is_file():
        return None
    patterns, not_searched = {}, []
    for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
        # A key that is commented out is still a key, so a leading # is ignored.
        match = re.match(r"[\s#]*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*)$", line)
        if not match:
            continue
        name, value = match.group(1), match.group(2).strip()
        if value[:1] in ("'", '"') and value.find(value[0], 1) > 0:
            value = value[1:value.find(value[0], 1)]
        else:
            value = re.split(r"\s#", value)[0].strip()
        if len(value) < MIN_VALUE:
            not_searched.append(name)
            continue
        patterns[f"value of {name}"] = re.escape(value)

        if "://" in value:
            password = urlsplit(value).password
            if password:
                options = "|".join(re.escape(p) for p in {password, unquote(password)})
                if len(password) >= MIN_VALUE:
                    patterns[f"password from {name}"] = rf"(?<!\w)(?:{options})(?!\w)"
                else:
                    # A short password is only searched inside a URL, so this check is not complete.
                    patterns[f"password from {name}"] = rf":(?:{options})@"
                    not_searched.append(f"password from {name} outside URLs")
    return {name: re.compile(p) for name, p in patterns.items()}, not_searched


def word_groups(text):
    """Return every group of 6 words in a row, without capitals and punctuation."""
    words = re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", text).lower())
    return {tuple(words[i:i + CV_WORDS]) for i in range(len(words) - CV_WORDS + 1)}


def load_cv_groups():
    if not CV_FILE.is_file():
        return None
    return word_groups(CV_FILE.read_text(encoding="utf-8")) or None


# ---------- Checks ----------

def json_strings(value):
    """Yield all text inside a notebook, with \\n and other JSON codes turned into real characters."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, list):
        for item in value:
            yield from json_strings(item)
    elif isinstance(value, dict):
        for key, item in value.items():
            yield key
            yield from json_strings(item)


def is_forbidden(path):
    parts = path.lower().split("/")
    name = parts[-1]
    return (
        name == ".env" or (name.startswith(".env.") and name != ".env.example")
        or "data" in parts[:-1]
        or "logs" in parts[:-1] or name.endswith(".log")
        or "digest" in path.lower()
        or bool(CV_NAME_PATTERN.search(name))
    )


class Checker:
    def __init__(self, env_patterns, cv_groups):
        self.env_patterns = env_patterns or {}
        self.cv_groups = cv_groups or set()
        self.found = {check: [] for check in CHECKS}
        self.ignored = set()  # placeholders, once per file version

    def add(self, check, where, path, kind):
        # A file name could contain an email address, so hide it.
        item = (where, EMAIL_PATTERN.sub("<email>", path), kind)
        if item not in self.found[check]:
            self.found[check].append(item)

    def check_text(self, where, path, text):
        # In code, \n is written as two characters. Make it a space, so words do not stick together.
        plain = re.sub(r"\\[nrt]", " ", text)
        for kind, pattern in self.env_patterns.items():
            if pattern.search(text) or pattern.search(plain):
                self.add(KEYS, where, path, kind)
        for kind, pattern in KEY_PATTERNS.items():
            # Look at every match, so a real key next to a placeholder is still found.
            for match in re.finditer(f"(?:{pattern}){REST_OF_VALUE}", plain):
                if match.group() in PLACEHOLDERS:
                    self.ignored.add((where, path, match.group()))
                else:
                    self.add(KEY_LIKE, where, path, kind)
        if self.cv_groups & word_groups(plain):
            self.add(CV, where, path, f"{CV_WORDS} or more words in a row from the CV")
        if any(not is_noreply(email) for email in EMAIL_PATTERN.findall(plain)):
            self.add(EMAILS, where, path, "email address")
        if MAC_PATH_PATTERN.search(plain):
            self.add(MAC_PATH, where, path, "full Mac path")

    def check_file(self, where, path, data):
        if is_forbidden(path):
            self.add(FORBIDDEN, where, path, "file must not be public")
        try:
            text = data.decode("utf-8")
            if "\0" in text:
                raise ValueError
        except ValueError:
            self.add(UNREADABLE, where, path, "not a text file, look at it yourself")
            text = data.decode("utf-8", errors="replace")

        if path.lower().endswith(".ipynb"):
            try:
                notebook = json.loads(text)
                has_outputs = any(cell.get("outputs") for cell in notebook["cells"])
                text = "\n".join(json_strings(notebook))
                if has_outputs:
                    self.add(OUTPUTS, where, path, "saved outputs")
            except (ValueError, KeyError, TypeError, AttributeError):
                self.add(UNREADABLE, where, path, "not a valid notebook")
        self.check_text(where, path, text)


def check_current_files(checker):
    """Check each tracked file on disk, and the version that is staged for the next commit."""
    paths = set()
    for entry in git("ls-files", "-s", "-z").split(b"\0"):
        if not entry:
            continue
        info, raw_path = entry.split(b"\t", 1)
        mode, blob, _stage = info.decode().split()
        path = os.fsdecode(raw_path)
        paths.add(path)
        if mode == "160000":
            checker.add(UNREADABLE, CURRENT, path, "submodule")
            continue
        checker.check_file(CURRENT, path, git("cat-file", "blob", blob))
        on_disk = ROOT / path
        if on_disk.is_symlink():  # do not follow a link to a file outside the repo
            checker.check_file(CURRENT, path, os.fsencode(os.readlink(on_disk)))
        elif on_disk.is_file():
            checker.check_file(CURRENT, path, on_disk.read_bytes())
    return len(paths)


def check_history(checker):
    """Check every version of every file once. Report the first commit that has it."""
    commits = git("rev-list", "--all", "--reverse", "--topo-order").decode().split()
    seen = set()
    for commit in commits:
        where = f"commit {commit[:7]}"
        for entry in git("ls-tree", "-r", "-z", commit).split(b"\0"):
            if not entry:
                continue
            info, raw_path = entry.split(b"\t", 1)
            _mode, kind, blob = info.decode().split()
            path = os.fsdecode(raw_path)
            if (blob, path) in seen:
                continue
            seen.add((blob, path))
            if kind == "blob":
                checker.check_file(where, path, git("cat-file", "blob", blob))
            else:
                checker.add(UNREADABLE, where, path, "submodule")

        details = git("show", "-s", "--format=%ae%x00%ce%x00%B", commit).decode("utf-8", errors="replace")
        author, committer, message = details.split("\0", 2)
        if not is_noreply(author.strip()):
            checker.add(COMMIT_EMAILS, where, "(author)", "not a GitHub noreply address")
        if not is_noreply(committer.strip()):
            checker.add(COMMIT_EMAILS, where, "(committer)", "not a GitHub noreply address")
        checker.check_text(where, MESSAGE, message)
    return len(commits), len(seen)


# ---------- Report ----------

def main():
    env = load_env_patterns()
    env_patterns, not_searched = env if env else ({}, [])
    cv_groups = load_cv_groups()

    skipped = {}
    if not env_patterns:
        skipped[KEYS] = ".env is missing or has no values"
    elif not_searched:
        skipped[KEYS] = "partly, too short to search: " + ", ".join(not_searched)
    if cv_groups is None:
        skipped[CV] = f"data/cv.md is missing or has fewer than {CV_WORDS} words"

    checker = Checker(env_patterns, cv_groups)
    files = check_current_files(checker)
    commits, versions = check_history(checker)
    print(f"Checked {files} current files, {commits} commits and {versions} file versions.\n")

    for check in CHECKS:
        count = len(checker.found[check])
        status = "PROBLEM" if count else "SKIPPED" if check in skipped else "clean"
        note = f"{count} found" if count else ""
        if check in skipped:
            note = f"{note}; skipped: {skipped[check]}".lstrip("; ")
        print(f"{status:8} {check:32} {note}".rstrip())

    print(f"\nIgnored {len(checker.ignored)} known placeholders.")

    for check in CHECKS:
        if checker.found[check]:
            print(f"\n{check}:")
            for where, path, kind in checker.found[check]:
                print(f"  {where:15} {path}  [{kind}]")

    if any(checker.found.values()):
        print("\nResult: PROBLEMS FOUND. Do not publish yet.")
        return 1
    if skipped:
        print("\nResult: NOT COMPLETE. No problem found, but a check was skipped.")
        return 2
    print("\nResult: clean. These checks found nothing.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        # A full error message could contain private text, so print only its type.
        print(f"ERROR: the check did not finish ({type(error).__name__}). Do not count it as clean.",
              file=sys.stderr)
        sys.exit(3)
