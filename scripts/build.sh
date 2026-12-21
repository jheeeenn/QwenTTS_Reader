#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
./scripts/setup.sh
APP="$PWD/dist/QwenTTS Reader.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
rm -rf "$APP/Contents/Resources/src"
cp -R src "$APP/Contents/Resources/src"
IFS= read -r PYTHON < .runtime/python-path
INCLUDE="$($PYTHON -c 'import sysconfig; print(sysconfig.get_path("include"))')"
LIBDIR="$($PYTHON -c 'import sysconfig; print(sysconfig.get_config_var("LIBDIR"))')"
/usr/bin/clang -O2 -I"$INCLUDE" scripts/launcher.c -L"$LIBDIR" -lpython3.11 -o "$APP/Contents/MacOS/QwenTTS Reader"
cp scripts/Info.plist "$APP/Contents/Info.plist"
/usr/bin/plutil -lint "$APP/Contents/Info.plist"
/usr/bin/codesign --force --sign - "$APP"
/usr/bin/codesign --verify --strict "$APP"
printf 'Built %s\n' "$APP"
