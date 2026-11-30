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
    (r'(?i)(api[_-]?key|apikey|secret[_-]?key|access[_-]?token|auth[_-]?token)\s*[:=]\s*["\']?[a-zA-Z0-9_\-]{20,}', 'API key/token'),
    (r'(?i)(bearer|token)\s+[a-zA-Z0-9_\-]{20,}', 'Bearer token'),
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
    (r'(?i)(password|passwd|pwd)\s*[:=]\s*["\']?(?!\(|current\b|new\b|example\b|placeholder\b|changeme\b)[^\s"\']{8,}', 'Password'),
    (r'-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----', 'Private key'),
    (r'(?i)(postgres|mysql|mongodb|redis)://[^\s"\']+', 'Database URL'),
    (r'AKIA[0-9A-Z]{16}', 'AWS Access Key ID'),
    (r'[a-zA-Z0-9_\-]{40,}', 'High-entropy string (possible secret)'),
]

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


def _looks_high_entropy(value: str) -> bool:
    """Reject separators and identifiers while retaining likely token blobs."""
    if len(value) < 40 or len(set(value)) < 16 or not any(c.isdigit() for c in value):
        return False
    counts = {char: value.count(char) for char in set(value)}
    entropy = -sum((count / len(value)) * math.log2(count / len(value)) for count in counts.values())
    return entropy >= 3.5


def scan_file(filepath: str) -> List[Tuple[str, str, int]]:
    """Return (finding name, matched text, line number) triples for a file."""
    findings = []
    try:
        with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
            lines = f.read().split('\n')
    except Exception:
        return findings

    for line_num, line in enumerate(lines, 1):
        for pattern, name in SECRET_PATTERNS:
            for match in re.finditer(pattern, line):
                value = match.group()
                if name != 'High-entropy string (possible secret)' or _looks_high_entropy(value):
                    findings.append((name, value[:100], line_num))
        for pattern, name in PATH_PATTERNS:
            if re.search(pattern, line):
                findings.append((name, line.strip()[:100], line_num))
    return findings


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


def main() -> int:
    mode = 'pre-push' if len(sys.argv) > 1 and sys.argv[1] == '--push' else 'pre-commit'
    files = get_pushed_files() if mode == 'pre-push' else get_staged_files()
    print(f"Scanning {len(files)} {('files in push' if mode == 'pre-push' else 'staged files')}...")

    all_findings = []
    for filepath in files:
        if os.path.isfile(filepath) and should_scan(filepath):
            findings = scan_file(filepath)
            if findings:
                all_findings.append((filepath, findings))

    if all_findings:
        print("\n❌ SCAN FAILED: Potential secrets/private paths detected:\n")
        for filepath, findings in all_findings:
            print(f"  {filepath}:")
            for name, match, line_num in findings:
                print(f"    Line {line_num}: [{name}] {match}")
        print("\nTo fix: remove secrets/private paths or replace them with environment-driven configuration.")
        return 1

    print("✅ No secrets or private paths detected.")
    return 0


if __name__ == '__main__':
    sys.exit(main())
