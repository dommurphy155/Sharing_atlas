#!/usr/bin/env python3
"""Pre-commit / pre-push scanner for leaked secrets and local paths."""

import fnmatch
import math
import os
import re
import subprocess
import sys
from typing import List, Tuple

_SLASH = chr(47)
_BACKSLASH = chr(92)
_DOT = chr(46)

# Build path patterns from fragments so the scanner does not match its own
# pattern definitions when scanning changed files.
_HOME_PATH = _SLASH + "home" + _SLASH + r"[^/]+" + _SLASH
_ROOT_PATH = _SLASH + "root" + _SLASH
_MACOS_HOME_PATH = _SLASH + "Users" + _SLASH + r"[^/]+" + _SLASH
_WINDOWS_HOME_PATH = re.escape("C:" + _BACKSLASH + "Users" + _BACKSLASH) + r"[^\\]+" + re.escape(_BACKSLASH)
_DOT_CONFIG_PATH = re.escape(_DOT) + "config" + re.escape(_SLASH)
_DOT_CACHE_PATH = re.escape(_DOT) + "cache" + re.escape(_SLASH)
_DOT_LOCAL_PATH = re.escape(_DOT) + "local" + re.escape(_SLASH)
_DOT_SSH_PATH = re.escape(_DOT) + "ssh" + re.escape(_SLASH)
_DOT_AWS_PATH = re.escape(_DOT) + "aws" + re.escape(_SLASH)
_ENV_LOCAL_PATH = re.escape(_DOT) + "env" + re.escape(_DOT) + "local"
_ENV_PRODUCTION_PATH = re.escape(_DOT) + "env" + re.escape(_DOT) + "production"
_ID_RSA_PATH = "id" + "_" + "rsa"

SECRET_PATTERNS = [
    # --- Strong patterns: a match IS a credential. -------------------------
    # These carry a fixed, unambiguous prefix, so they are never softened by
    # the documentation allowlist below. That allowlist exists so prose and
    # examples can *describe* a key; it must never let a real one through.
    (r'sk-or-v1-[a-zA-Z0-9]{32,}', 'OpenRouter API key'),
    (r'sk-ant-[a-zA-Z0-9_\-]{20,}', 'Anthropic API key'),
    (r'sk-[a-zA-Z0-9]{48,}', 'OpenAI API key'),
    # OpenAI issue three prefixed shapes that all carry a hyphen and are
    # therefore invisible to the class-only pattern above: sk-proj- (project
    # key), sk-openai- and sk-svcacct- (service account). Each has its own
    # unambiguous prefix, so there is no false-positive cost to naming them.
    (r'sk-(?:proj|openai|svcacct)-[a-zA-Z0-9_\-]{16,}', 'OpenAI API key'),
    # NVIDIA and HuggingFace keys have their own prefix and no sk- prefix, so
    # nothing above would ever match them: Atlas loads exactly these two
    # (proxy/keypool.py::_KEY_PREFIXES includes NV_KEY_PREFIX and HF_KEY_PREFIX).
    # Without these lines a committed nvapi-/hf_ key relied entirely on the
    # high-entropy heuristic, which needs 16 distinct characters — a plausible
    # blocky or hand-crafted key slips straight past it.
    (r'nvapi-[a-zA-Z0-9_\-]{20,}', 'NVIDIA API key'),
    (r'hf_[a-zA-Z0-9]{20,}', 'HuggingFace API key'),
    # Remaining LLM providers an Atlas-style install plausibly talks to. Each
    # prefix is fixed and unambiguous, so a match is a key, not a coincidence.
    (r'AIza[0-9A-Za-z_\-]{35}', 'Google/Gemini API key'),
    (r'gsk_[a-zA-Z0-9]{20,}', 'Groq API key'),
    (r'xai-[a-zA-Z0-9_\-]{20,}', 'xAI API key'),
    (r'pplx-[a-zA-Z0-9_\-]{20,}', 'Perplexity API key'),
    (r'ya29\.[0-9A-Za-z_\-]{20,}', 'Google OAuth access token'),
    # Dev-tool credentials. This is a git repo with a shell CLI, so a leaked
    # GitHub token or a Slack bot token is the other realistic accident — and
    # neither has a generic "api_key="-style name that the first pattern would
    # catch.
    (r'gh[pousr]_[A-Za-z0-9]{20,}', 'GitHub token'),
    (r'github_pat_[A-Za-z0-9_]{22,}', 'GitHub fine-grained token'),
    (r'glpat-[A-Za-z0-9_\-]{20,}', 'GitLab token'),
    (r'xox[baprs]-[A-Za-z0-9\-]{10,}', 'Slack token'),
    # PyPI/npm publishing, and AWS.
    (r'AKIA[0-9A-Z]{16}', 'AWS Access Key ID'),
    (r'eyJ[a-zA-Z0-9_\-]{20,}\.[a-zA-Z0-9_\-]{10,}', 'JWT'),
    (r'-----BEGIN [A-Z ]*PRIVATE KEY-----', 'Private key'),
]

# Patterns that are ambiguous: they also fire on prose, examples, and a
# documented placeholder. These are the ones the doc/example allowlist applies
# to, and the only ones the entropy filter gates.
GENERIC_PATTERNS = [
    (r'(?i)(api[_-]?key|apikey|secret[_-]?key|access[_-]?token|auth[_-]?token)\s*[:=]\s*["\']?[a-zA-Z0-9_\-]{20,}', 'API key/token'),
    (r'(?i)(bearer|token)\s+[a-zA-Z0-9_\-]{20,}', 'Bearer token'),
    (r'(?i)(password|passwd|pwd)\s*[:=]\s*["\']?(?!\(|current\b|new\b|example\b|placeholder\b|changeme\b)[^\s"\']{8,}', 'Password'),
    (r'(?i)(postgres|mysql|mongodb|redis|amqp)://[^\s"\']+', 'Database/queue URL'),
    (r'(?i)xox[baprs]-[A-Za-z0-9\-]{10,}', 'Slack token (generic)'),
    (r'[a-zA-Z0-9_\-]{40,}', 'High-entropy string (possible secret)'),
]

# Per-line opt-out, honoured before any pattern runs. An operator who has
# genuinely reviewed a line can say so on that line; without this the only
# way out was to delete the finding or widen the allowlist, and both make the
# next real secret easier to miss.
ALLOW_COMMENT = re.compile(
    r'(?i)#\s*(?:gitleaks:allow|secrets:ignore|atlas-scan:ignore)\b'
)

# Files whose CONTENT is path-pattern definitions or fixtures, so a path
# pattern firing there is matched text rather than a leaked location. Listed by
# name, with a reason, because each one is a decision an operator may want to
# revisit: adding a file here stops path checks inside it entirely.
PATH_EXEMPT = {
    '.github/scripts/scan_secrets.py': 'defines the path patterns themselves',
    '.gitleaks.toml': 'defines gitleaks regexes for those same paths',
    'tests/test_windows_shim.py': 'exercises Windows path handling; the paths '
                                  'are fixtures by design',
    'tests/test_secret_scanner.py': 'holds the key-shaped samples the '
                                    'coverage tests feed the scanner',
}


def is_path_exempt(filepath: str) -> bool:
    """True when path checks should be skipped for this file.

    Matches on the path SUFFIX, not on equality. ``git ls-files`` hands back
    relative paths, so an equality check works there — but a caller passing an
    absolute path (``scan_file('/repo/.github/scripts/scan_secrets.py')``)
    silently bypasses the exemption, and the scanner then fails its own file.
    That is how this helper came to exist: the first version compared for
    equality and was mistaken for correct because the one caller it was
    written for happened to be relative.
    """
    norm = filepath.replace(os.sep, '/')
    for exempt in PATH_EXEMPT:
        if norm.endswith('/' + exempt) or norm == exempt:
            return True
    return False

PATH_PATTERNS = [
    (_HOME_PATH, 'Home directory path'),
    (_ROOT_PATH, 'Root home directory'),
    (_MACOS_HOME_PATH, 'macOS home directory'),
    (_WINDOWS_HOME_PATH, 'Windows home directory'),
    (_ENV_LOCAL_PATH, 'Local env file'),
    (_ENV_PRODUCTION_PATH, 'Production env file'),
    (_ID_RSA_PATH, 'SSH private key'),
    (_DOT_SSH_PATH, 'SSH directory'),
    (_DOT_AWS_PATH, 'AWS config directory'),
]

ALLOWLIST = [
    '.gitignore', '.gitattributes', 'README.md', 'docs/', '*.md', '*.txt',
    '*.example', '*.sample', '*.template', '*.dist',
    '.gitleaks.toml', 'test_secret_scanner.py',
]


def should_scan(filepath: str) -> bool:
    """Check if file is not in the documentation/example allowlist."""
    name = os.path.basename(filepath)
    for pattern in ALLOWLIST:
        if pattern.endswith('/'):
            if filepath.startswith(pattern):
                return False
        elif '*' in pattern:
            if fnmatch.fnmatch(name, pattern):
                return False
        elif name == pattern:
            return False
    return True


MAX_BYTES = 1_000_000          # skip generated bundles and vendor blobs
ENTROPY_NAME = 'High-entropy string (possible secret)'

# Files that exist to record third-party integrity hashes and lock data. Their
# base64 blobs trip the entropy heuristic hundreds of times, which is pure
# noise — but a NAMED pattern firing inside them is still a real finding.
NOISE_PATHS = (
    'package-lock.json', 'yarn.lock', 'pnpm-lock.yaml', 'poetry.lock',
    'Cargo.lock', 'composer.lock', 'Gemfile.lock', '*.min.js', '*.map',
)
# Key-bearing files, by name. These get scanned with EVERY pattern regardless
# of the allowlist, because the extension allowlist is exactly how a key file
# would otherwise sail through: *.txt is allowlisted for docs, and
# data/<provider>_data/*.txt is called exactly that.
KEY_FILE_NAMES = (
    '*keys*.txt', '*key*.txt', '*.pem', '*.key', '*.p12', '*.pfx',
    'id_rsa', 'id_dsa', 'id_ecdsa', 'id_ed25519', '*.keystore',
)


def _looks_high_entropy(value: str) -> bool:
    """Reject separators and identifiers while retaining likely token blobs."""
    if len(value) < 40 or len(set(value)) < 16 or not any(c.isdigit() for c in value):
        return False
    counts = {char: value.count(char) for char in set(value)}
    entropy = -sum((count / len(value)) * math.log2(count / len(value)) for count in counts.values())
    return entropy >= 3.5


def is_key_file(filepath: str) -> bool:
    """True when the file NAME says it holds credentials."""
    name = os.path.basename(filepath)
    return any(fnmatch.fnmatch(name, pat) for pat in KEY_FILE_NAMES)


def _looks_binary(path: str) -> bool:
    """Never line-scan a binary: it produces garbage findings and burns time."""
    try:
        with open(path, 'rb') as fh:
            chunk = fh.read(1024)
    except OSError:
        return True
    if b'\x00' in chunk:
        return True
    # High proportion of non-text bytes in the first block.
    text_chars = bytes(range(32, 127)) + b'\n\r\t\f\b'
    if not chunk:
        return False
    non_text = sum(1 for b in chunk if b not in text_chars)
    return (non_text / len(chunk)) > 0.30


def scan_file(filepath: str) -> List[Tuple[str, str, int]]:
    """Return (finding name, matched text, line number) triples for a file.

    Two-tier matching, which is the whole point:

      * SECRET_PATTERNS (strong) always run, in every file, including the
        documented/example extensions. A fixed-prefix match in prose is the
        author describing a key, and that is still worth seeing — the cost of
        one extra review is nothing next to a leak that the allowlist hid.
      * GENERIC_PATTERNS (ambiguous) are skipped for allowlisted docs.

    A per-line ``# gitleaks:allow`` (or ``# secrets:ignore`` /
    ``# atlas-scan:ignore``) suppresses that line only — reviewed, not ignored
    wholesale, so the next real secret is still caught.
    """
    try:
        if os.path.getsize(filepath) > MAX_BYTES:
            return []
        if _looks_binary(filepath):
            return _scan_binary(filepath)
    except OSError:
        return []

    key_file = is_key_file(filepath)
    doc_file = should_scan(filepath) is False and not key_file
    noise_file = os.path.basename(filepath) in NOISE_PATHS
    check_paths = not is_path_exempt(filepath)

    try:
        with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
            lines = f.read().split('\n')
    except Exception:
        return []

    findings: List[Tuple[str, str, int]] = []
    for line_num, line in enumerate(lines, 1):
        if ALLOW_COMMENT.search(line):
            continue
        for pattern, name in SECRET_PATTERNS:
            for match in re.finditer(pattern, line):
                findings.append((name, match.group()[:100], line_num))
        if not doc_file:
            for pattern, name in GENERIC_PATTERNS:
                for match in re.finditer(pattern, line):
                    value = match.group()
                    if name == ENTROPY_NAME:
                        if noise_file or not _looks_high_entropy(value):
                            continue
                    findings.append((name, value[:100], line_num))
        if check_paths:
            for pattern, name in PATH_PATTERNS:
                if re.search(pattern, line):
                    findings.append((name, line.strip()[:100], line_num))
    return findings


def _scan_binary(filepath: str) -> List[Tuple[str, str, int]]:
    """A binary gets one check only: the private-key header, read as bytes.

    Everything else would be noise, and a key pasted into a .png is a real
    accident worth reporting.
    """
    try:
        with open(filepath, 'rb') as fh:
            blob = fh.read(MAX_BYTES)
    except OSError:
        return []
    out: List[Tuple[str, str, int]] = []
    offset = 0
    for raw_line in blob.split(b'\n'):
        try:
            text = raw_line.decode('utf-8', 'ignore')
        except Exception:
            text = ''
        if re.search(r'-----BEGIN [A-Z ]*PRIVATE KEY-----', text):
            out.append(('Private key', text.strip()[:100], offset + 1))
        offset += 1
    return out


def _diff_paths(revision: str) -> List[str]:
    try:
        result = subprocess.run(
            ['git', 'diff', '--name-only', revision],
            capture_output=True, text=True, check=True,
        )
        return [path for path in result.stdout.splitlines() if path]
    except subprocess.CalledProcessError:
        return []


def get_staged_files() -> List[str]:
    """Get list of staged files."""
    try:
        result = subprocess.run(
            ['git', 'diff', '--cached', '--name-only'],
            capture_output=True, text=True, check=True,
        )
        return [path for path in result.stdout.splitlines() if path]
    except subprocess.CalledProcessError:
        return []


def get_pushed_files() -> List[str]:
    """Get changed files for the refs supplied by Git's pre-push hook.

    GitHub Actions invokes this script without hook input, so that mode falls
    back to the event's before/after SHAs and then to origin/main.
    """
    revisions = []
    stdin = sys.stdin
    if not stdin.isatty():
        for line in stdin.read().splitlines():
            fields = line.split()
            if len(fields) != 4:
                continue
            _local_ref, local_sha, _remote_ref, remote_sha = fields
            if set(local_sha) == {'0'}:
                continue  # local ref deletion
            if set(remote_sha) == {'0'}:
                remote_sha = os.environ.get('GITHUB_EVENT_BEFORE', '')
                if not remote_sha or set(remote_sha) == {'0'}:
                    remote_sha = 'origin/main'
            revisions.append(f'{remote_sha}...{local_sha}')

    if not revisions:
        before = os.environ.get('GITHUB_EVENT_BEFORE', '')
        after = os.environ.get('GITHUB_SHA', 'HEAD')
        if before and set(before) != {'0'}:
            revisions.append(f'{before}...{after}')
        else:
            base_ref = os.environ.get('GITHUB_BASE_REF')
            base = f'origin/{base_ref}' if base_ref else 'origin/main'
            revisions.append(f'{base}...HEAD')

    files = []
    seen = set()
    for revision in revisions:
        for path in _diff_paths(revision):
            if path not in seen:
                seen.add(path)
                files.append(path)
    return files


def get_tracked_files() -> List[str]:
    """Every tracked file, for --full.

    pre-commit and pre-push both scan the DIFF. That is the right default for
    speed, but it means a key already sitting in a tracked file never fails
    anything: the day it was added is long gone and the diff is empty since.
    --full closes that hole and is what CI should run.
    """
    try:
        result = subprocess.run(
            ['git', 'ls-files', '--cached', '--others', '--exclude-standard'],
            capture_output=True, text=True, check=True,
        )
        return [p for p in result.stdout.splitlines() if p]
    except subprocess.CalledProcessError:
        return []


MODES = {
    'pre-commit': get_staged_files,
    '--commit': get_staged_files,
    'pre-push': get_pushed_files,
    '--push': get_pushed_files,
    '--full': get_tracked_files,
}


def main() -> int:
    argv = sys.argv[1:]
    mode = next((m for m in MODES if m in argv), 'pre-commit')
    files = MODES[mode]()
    label = ('tracked files' if mode == '--full'
             else 'files in push' if mode in ('pre-push', '--push')
             else 'staged files')
    print(f"Scanning {len(files)} {label}...")

    all_findings = []
    for filepath in files:
        if os.path.isfile(filepath):
            findings = scan_file(filepath)
            if findings:
                all_findings.append((filepath, findings))

    if all_findings:
        n_files = len(all_findings)
        n_findings = sum(len(f) for _, f in all_findings)
        print(f"\n❌ SCAN FAILED: {n_findings} finding(s) in {n_files} file(s)\n")

        # Group by kind first: an operator needs to know WHICH secret it is
        # before caring about the line, and a wall of lines hides the shape.
        by_kind = {}
        for filepath, findings in all_findings:
            for name, _match, _line in findings:
                by_kind.setdefault(name, []).append(filepath)
        print("  by type:")
        for name in sorted(by_kind):
            files = by_kind[name]
            shown = ", ".join(sorted(set(files))[:4])
            more = f" (+{len(set(files)) - 4} more)" if len(set(files)) > 4 else ""
            print(f"    {name}: {len(files)}  → {shown}{more}")

        print("\n  detail:")
        for filepath, findings in all_findings:
            print(f"  {filepath}:")
            for name, match, line_num in findings:
                print(f"    Line {line_num}: [{name}] {match}")
        print("\nTo fix: remove the secret, or mark a reviewed line with "
              "# gitleaks:allow on that line.")
        return 1

    print(f"✅ No secrets or private paths detected in {len(files)} {label}.")
    return 0


if __name__ == '__main__':
    sys.exit(main())
