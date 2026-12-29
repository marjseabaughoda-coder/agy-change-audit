#!/usr/bin/env sh
# Install agy-change-audit as a global Antigravity plugin on macOS / Linux
set -eu

SOURCE_DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
TARGET_DIR="$HOME/.gemini/config/plugins/agy-change-audit"

echo "Installing agy-change-audit to: $TARGET_DIR"

mkdir -p "$TARGET_DIR/assets" "$TARGET_DIR/hooks" "$TARGET_DIR/skills/audit-changes" "$TARGET_DIR/src/ui"

cp "$SOURCE_DIR/plugin.json" "$TARGET_DIR/plugin.json"
cp "$SOURCE_DIR/README.md" "$TARGET_DIR/README.md"
cp "$SOURCE_DIR/assets/logo.svg" "$TARGET_DIR/assets/logo.svg"
cp "$SOURCE_DIR/hooks/run_hook.sh" "$TARGET_DIR/hooks/run_hook.sh"
chmod +x "$TARGET_DIR/hooks/run_hook.sh"
cp "$SOURCE_DIR/skills/audit-changes/SKILL.md" "$TARGET_DIR/skills/audit-changes/SKILL.md"
cp "$SOURCE_DIR"/src/*.py "$TARGET_DIR/src/"
cp "$SOURCE_DIR/src/ui/index.html" "$TARGET_DIR/src/ui/index.html"

# Point hooks.json to the POSIX shell wrapper
sed 's|hooks\\\\run_hook\.cmd|./hooks/run_hook.sh|g' "$SOURCE_DIR/hooks.json" > "$TARGET_DIR/hooks.json"

echo ""
echo "Installed successfully!"
echo "  Plugin path : $TARGET_DIR"
echo "  Import past : python3 \"$TARGET_DIR/src/cli.py\" import"
echo "  Dashboard   : python3 \"$TARGET_DIR/src/cli.py\" web --port 18765 --open"
echo "  Toggle      : Antigravity -> Plugins -> agy-change-audit"
