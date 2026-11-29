#!/usr/bin/env bash
# Install git hooks for secret scanning
# Usage: bash install-hooks.sh

set -euo pipefail

REPO_ROOT="$(git rev-parse --show-toplevel)"
SCANNER="$REPO_ROOT/.github/scripts/scan_secrets.py"

echo "Installing git hooks for secret scanning..."

# Make scanner executable
chmod +x "$SCANNER"

# pre-commit hook
cat > "$REPO_ROOT/.git/hooks/pre-commit" <<'EOF'
#!/usr/bin/env bash
# Pre-commit hook: scan staged files for secrets
exec python "$(git rev-parse --show-toplevel)/.github/scripts/scan_secrets.py"
EOF
chmod +x "$REPO_ROOT/.git/hooks/pre-commit"

# pre-push hook
cat > "$REPO_ROOT/.git/hooks/pre-push" <<'EOF'
#!/usr/bin/env bash
# Pre-push hook: scan all commits being pushed
exec python "$(git rev-parse --show-toplevel)/.github/scripts/scan_secrets.py" --push
EOF
chmod +x "$REPO_ROOT/.git/hooks/pre-push"

echo "✅ Hooks installed:"
echo "  - .git/hooks/pre-commit (scans staged files)"
echo "  - .git/hooks/pre-push (scans pushed commits)"
echo ""
echo "To test: git add . && git commit -m 'test' (should scan staged files)"
echo "To bypass in emergency: git commit --no-verify"