#!/usr/bin/env bash
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON_BIN="${PYTHON_BIN:-"$ROOT_DIR/venv/bin/python"}"
APP_NAME="${APP_NAME:-ObjCObfuscator}"
APP_VERSION="${APP_VERSION:-1.0.0}"
LIBCLANG="${LIBCLANG:-/Applications/Xcode.app/Contents/Developer/Toolchains/XcodeDefault.xctoolchain/usr/lib/libclang.dylib}"

if [[ -d /opt/homebrew/opt/expat/lib ]]; then
  export DYLD_LIBRARY_PATH="/opt/homebrew/opt/expat/lib${DYLD_LIBRARY_PATH:+:$DYLD_LIBRARY_PATH}"
fi
export XDG_CACHE_HOME="${XDG_CACHE_HOME:-"$ROOT_DIR/.cache"}"
export NUITKA_CACHE_DIR="${NUITKA_CACHE_DIR:-"$ROOT_DIR/.cache/Nuitka"}"

if [[ ! -x "$PYTHON_BIN" ]]; then
  echo "Python not found: $PYTHON_BIN" >&2
  echo "Set PYTHON_BIN=/path/to/python or create the project venv first." >&2
  exit 1
fi

if "$PYTHON_BIN" - <<'PY' | grep -q '^Apple Python$'; then
import sys
base_prefix = sys.base_prefix
is_apple = (
    "/System/Library/Frameworks/Python.framework" in base_prefix
    or "/Applications/Xcode.app/" in base_prefix
)
print("Apple Python" if is_apple else "CPython")
PY
  echo "Nuitka cannot build a distributable macOS app with Apple system Python." >&2
  echo "Install python.org/Homebrew Python, install requirements there, then run:" >&2
  echo "  PYTHON_BIN=/path/to/python scripts/build_macos_app.sh" >&2
  exit 1
fi

if [[ ! -f "$LIBCLANG" ]]; then
  echo "libclang not found: $LIBCLANG" >&2
  echo "Install Xcode/Command Line Tools or set LIBCLANG=/path/to/libclang.dylib." >&2
  exit 1
fi

cd "$ROOT_DIR"

"$PYTHON_BIN" -m nuitka \
  --mode=app-dist \
  --macos-app-name="$APP_NAME" \
  --macos-app-version="$APP_VERSION" \
  --macos-app-console-mode=force \
  --macos-app-mode=ui-element \
  --macos-sign-identity=ad-hoc \
  --product-name="$APP_NAME" \
  --product-version="$APP_VERSION" \
  --include-package=rich._unicode_data \
  --include-data-files="$LIBCLANG=libclang.dylib" \
  --output-dir=dist \
  --output-folder-name="$APP_NAME.app" \
  --disable-cache=ccache \
  --assume-yes-for-downloads \
  --remove-output \
  start.py

perl -0pi -e 's/^\n//' "$ROOT_DIR/dist/$APP_NAME.app/Contents/MacOS/$APP_NAME.app.sh"
clang "$ROOT_DIR/scripts/macos_terminal_launcher.c" \
  -o "$ROOT_DIR/dist/$APP_NAME.app/Contents/MacOS/$APP_NAME.launcher"
chmod +x \
  "$ROOT_DIR/dist/$APP_NAME.app/Contents/MacOS/$APP_NAME.launcher" \
  "$ROOT_DIR/dist/$APP_NAME.app/Contents/MacOS/$APP_NAME.app" \
  "$ROOT_DIR/dist/$APP_NAME.app/Contents/MacOS/$APP_NAME.app.sh"

/usr/libexec/PlistBuddy \
  -c "Set :CFBundleExecutable $APP_NAME.launcher" \
  "$ROOT_DIR/dist/$APP_NAME.app/Contents/Info.plist"

xattr -cr "$ROOT_DIR/dist/$APP_NAME.app" || true
codesign --force --deep --sign - "$ROOT_DIR/dist/$APP_NAME.app" >/dev/null

ditto -c -k --keepParent "$ROOT_DIR/dist/$APP_NAME.app" "$ROOT_DIR/dist/$APP_NAME.zip"

echo
file "$ROOT_DIR/dist/$APP_NAME.app/Contents/MacOS/$APP_NAME.app"
otool -l "$ROOT_DIR/dist/$APP_NAME.app/Contents/MacOS/$APP_NAME.app" | grep -A3 LC_BUILD_VERSION || true
echo
echo "Built: $ROOT_DIR/dist/$APP_NAME.app"
echo "Zip:   $ROOT_DIR/dist/$APP_NAME.zip"
