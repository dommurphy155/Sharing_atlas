#!/usr/bin/env python3
"""
Pre-commit / pre-push hook to scan for leaked paths, secrets, and private data.
Run manually: python .github/scripts/scan_secrets.py
Or install as hook: ln -sf ../../.github/scripts/scan_secrets.py .git/hooks/pre-commit
"""

import os
import re
import sys
import subprocess
from pathlib import Path
from typing import List, Tuple

# Patterns that indicate private/sensitive data
SECRET_PATTERNS = [
    # API keys and tokens
    (r'(?i)(api[_-]?key|apikey|secret[_-]?key|access[_-]?token|auth[_-]?token)\s*[:=]\s*["\']?[a-zA-Z0-9_\-]{20,}', 'API key/token'),
    (r'(?i)(bearer|token)\s+[a-zA-Z0-9_\-]{20,}', 'Bearer token'),
    # OpenRouter keys
    (r'sk-or-v1-[a-zA-Z0-9]{32,}', 'OpenRouter API key'),
    # Anthropic keys
    (r'sk-ant-[a-zA-Z0-9_\-]{20,}', 'Anthropic API key'),
    # OpenAI keys
    (r'sk-[a-zA-Z0-9]{48,}', 'OpenAI API key'),
    # Generic secrets
    (r'(?i)(password|passwd|pwd)\s*[:=]\s*["\']?[^\s"\']{8,}', 'Password'),
    # Private keys
    (r'-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----', 'Private key'),
    # Database URLs
    (r'(?i)(postgres|mysql|mongodb|redis)://[^\s"\']+', 'Database URL'),
    # AWS
    (r'AKIA[0-9A-Z]{16}', 'AWS Access Key ID'),
    # Generic high-entropy strings (potential secrets)
    (r'[a-zA-Z0-9_\-]{40,}', 'High-entropy string (possible secret)'),
]

# Path patterns that should never be committed
PATH_PATTERNS = [
    (r'/home/x/', 'Home directory path'),
    (r'/home/[^/]+/', 'Generic home directory path'),
    (r'/root/', 'Root home directory'),
    (r'/Users/[^/]+/', 'macOS home directory'),
    (r'C:\\Users\\[^\\]+\\', 'Windows home directory'),
    (r'\.env\.local', 'Local env file'),
    (r'\.env\.production', 'Production env file'),
    (r'id_rsa', 'SSH private key'),
    (r'\.ssh/', 'SSH directory'),
    (r'\.aws/', 'AWS config directory'),
    (r'\.config/', 'Config directory'),
    (r'\.cache/', 'Cache directory'),
    (r'\.local/', 'Local data directory'),
]

# Files that are allowed to have these patterns (whitelist)
ALLOWLIST = [
    '.gitignore',
    '.gitattributes',
    'README.md',
    'docs/',
    '*.md',
    '*.txt',
    '*.example',
    '*.sample',
    '*.template',
    '*.dist',
]

def should_scan(filepath: str) -> bool:
    """Check if file should be scanned (not in allowlist)."""
    name = os.path.basename(filepath)
    for pattern in ALLOWLIST:
        if pattern.endswith('/'):
            if filepath.startswith(pattern):
                return False
        elif '*' in pattern:
            import fnmatch
            if fnmatch.fnmatch(name, pattern):
                return False
        elif name == pattern:
            return False
    return True

def scan_file(filepath: str) -> List[Tuple[str, str, int]]:
    """Scan a single file for secrets and paths. Returns list of (pattern_name, matched_text, line_num)."""
    findings = []
    try:
        with open(filepath, 'r', encoding='utf-8', errors='ignore') as f:
            content = f.read()
    except Exception:
        return findings

    lines = content.split('\n')
    for line_num, line in enumerate(lines, 1):
        # Check secret patterns
        for pattern, name in SECRET_PATTERNS:
            matches = re.finditer(pattern, line)
            for match in matches:
                findings.append((name, match.group()[:100], line_num))
        # Check path patterns
        for pattern, name in PATH_PATTERNS:
            if re.search(pattern, line):
                findings.append((name, line.strip()[:100], line_num))
    return findings

def get_staged_files() -> List[str]:
    """Get list of staged files."""
    try:
        result = subprocess.run(
            ['git', 'diff', '--cached', '--name-only'],
            capture_output=True, text=True, check=True
        )
        return [f for f in result.stdout.strip().split('\n') if f]
    except subprocess.CalledProcessError:
        return []

def get_pushed_files() -> List[str]:
    """Get list of files in the push (commits between origin/main and HEAD)."""
    try:
        result = subprocess.run(
            ['git', 'diff', '--name-only', 'origin/main...HEAD'],
            capture_output=True, text=True, check=True
        )
        return [f for f in result.stdout.strip().split('\n') if f]
    except subprocess.CalledProcessError:
        return []

def main():
    # Determine mode: pre-commit (staged) or pre-push (pushed commits)
    mode = 'pre-commit'
    if len(sys.argv) > 1 and sys.argv[1] == '--push':
        mode = 'pre-push'

    if mode == 'pre-commit':
        files = get_staged_files()
        print(f"Scanning {len(files)} staged files...")
    else:
        files = get_pushed_files()
        print(f"Scanning {len(files)} files in push...")

    all_findings = []
    for filepath in files:
        if not os.path.isfile(filepath):
            continue
        if not should_scan(filepath):
            continue
        findings = scan_file(filepath)
        if findings:
            all_findings.append((filepath, findings))

    if all_findings:
        print("\n❌ SCAN FAILED: Potential secrets/private paths detected:\n")
        for filepath, findings in all_findings:
            print(f"  {filepath}:")
            for name, match, line_num in findings:
                print(f"    Line {line_num}: [{name}] {match}")
        print("\nTo fix:")
        print("  1. Remove secrets from files")
        print("  2. Use environment variables or secret managers")
        print("  3. Add paths to .gitignore if they're local")
        print("  3. If this is a false positive, add file to ALLOWLIST in scan_secrets.py")
        return 1

    print("✅ No secrets or private paths detected.")
    return 0

if __name__ == '__main__':
    sys.exit(main())