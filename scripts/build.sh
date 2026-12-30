#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
./scripts/setup.sh
APP="$PWD/dist/QwenTTS Reader.app"
mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources" "$APP/Contents/Frameworks"
rm -rf "$APP/Contents/Resources/src"
cp -R src "$APP/Contents/Resources/src"
IFS= read -r PYTHON < .runtime/python-path
INCLUDE="$($PYTHON -c 'import sysconfig; print(sysconfig.get_path("include"))')"
LIBDIR="$($PYTHON -c 'import sysconfig; print(sysconfig.get_config_var("LIBDIR"))')"
/usr/bin/clang -O2 -I"$INCLUDE" scripts/launcher.c -L"$LIBDIR" -lpython3.11 -o "$APP/Contents/MacOS/QwenTTS Reader"
/usr/bin/clang -O2 -fobjc-arc -Wno-deprecated-declarations -dynamiclib -framework AVFoundation -framework Foundation \
  -install_name @rpath/libQwenPlayback.dylib native/playback.m -o .runtime/libQwenPlayback.dylib
cp .runtime/libQwenPlayback.dylib "$APP/Contents/Frameworks/libQwenPlayback.dylib"
/usr/bin/codesign --force --sign - "$APP/Contents/Frameworks/libQwenPlayback.dylib"
cp scripts/Info.plist "$APP/Contents/Info.plist"
if [[ -f "$APP/Contents/Resources/Reader.icns" ]]; then
  /usr/bin/plutil -replace CFBundleIconFile -string Reader.icns "$APP/Contents/Info.plist"
fi
/usr/bin/plutil -lint "$APP/Contents/Info.plist"
/usr/bin/codesign --force --sign - "$APP"
/usr/bin/codesign --verify --strict "$APP"
printf 'Built %s\n' "$APP"
