#!/usr/bin/env bash
# Manual build for Dragon Learning (no Gradle — the daemon can't run in this sandbox;
# CI builds the same sources with Gradle, see build.gradle).
# Pipeline: aapt2 link -> kotlinc -> D8 -> zipalign -> apksigner.
# Manual build targets the installed android-34 platform: min-sdk 26, target 34.
# (The Gradle project targets SDK 36 for Kris's Android 17 phone.)
set -euo pipefail
PROJ="$(cd "$(dirname "$0")" && pwd)"
BUILD="$PROJ/build"
SDK=~/Android/Sdk
BT=$SDK/build-tools/34.0.0
AAPT2=$BT/aapt2
ZIPALIGN=$BT/zipalign
ANDROID_JAR=$SDK/platforms/android-34/android.jar
D8_JAR=$BT/lib/d8.jar
APKSIGNER_JAR=$BT/lib/apksigner.jar
STDLIB=~/kotlinc/lib/kotlin-stdlib.jar
KOTLIN_COMPILER=~/kotlinc/lib/kotlin-compiler.jar
KEYSTORE="$PROJ/learningapp.keystore"   # PERSISTENT — never delete/regenerate, or updates stop installing. Never in git (.gitignore).
OUT="$PROJ/DragonLearning-v0.4.13.apk"

# Fonts are stored in the repo as base64 (fonts-src/*.ttf.b64 — the push
# channel is text-only). Decode any missing .ttf before packaging; a
# present .ttf (the normal local case) is left untouched.
for w in Regular SemiBold Bold; do
  if [ ! -f "$PROJ/src/main/assets/fonts/Inter-$w.ttf" ] && [ -f "$PROJ/fonts-src/Inter-$w.ttf.b64" ]; then
    mkdir -p "$PROJ/src/main/assets/fonts"
    base64 -d "$PROJ/fonts-src/Inter-$w.ttf.b64" > "$PROJ/src/main/assets/fonts/Inter-$w.ttf"
    echo "decoded Inter-$w.ttf from fonts-src"
  fi
done

rm -rf "$BUILD"
mkdir -p "$BUILD/classes" "$BUILD/dex"

echo "=== 1. aapt2 link (UI is built in code; res/ = launcher icon + Lucide drawables; assets/ = Inter fonts) ==="
"$AAPT2" compile --dir "$PROJ/src/main/res" -o "$BUILD/res.zip"
# The committed manifest carries no package attribute (Gradle namespace provides it);
# inject it here for the manual aapt2 link.
sed 's|<manifest |<manifest package="com.animaldetector.learning" |' \
  "$PROJ/src/main/AndroidManifest.xml" > "$BUILD/AndroidManifest.xml"
"$AAPT2" link -o "$BUILD/base.apk" \
  -I "$ANDROID_JAR" \
  -A "$PROJ/src/main/assets" \
  -R "$BUILD/res.zip" --auto-add-overlay \
  --manifest "$BUILD/AndroidManifest.xml" \
  --min-sdk-version 26 --target-sdk-version 34 \
  --version-code 29 --version-name "0.4.13"

echo "=== 2. kotlinc ==="
SOURCES=$(find "$PROJ/src/main/java" -name "*.kt" | tr '\n' ' ')
java -Xmx1024m -cp "$KOTLIN_COMPILER" org.jetbrains.kotlin.cli.jvm.K2JVMCompiler \
  -cp "$ANDROID_JAR:$STDLIB" \
  -jvm-target 17 \
  -d "$BUILD/classes" \
  $SOURCES

echo "=== 3. D8 ==="
jar cf "$BUILD/app-classes.jar" -C "$BUILD/classes" .
java -Xmx1024m -cp "$D8_JAR" com.android.tools.r8.D8 \
  --lib "$ANDROID_JAR" \
  --min-api 26 \
  --output "$BUILD/dex" \
  "$BUILD/app-classes.jar" "$STDLIB"

echo "=== 4. Package dex into APK ==="
python3 - "$BUILD/base.apk" "$BUILD/dex" <<'EOF'
import sys, os, zipfile
apk, dexdir = sys.argv[1], sys.argv[2]
with zipfile.ZipFile(apk, 'a', zipfile.ZIP_STORED) as z:
    existing = set(z.namelist())
    for f in sorted(os.listdir(dexdir)):
        if f.startswith("classes") and f.endswith(".dex") and f not in existing:
            z.write(os.path.join(dexdir, f), f)
            print("added", f)
EOF

echo "=== 5. zipalign + sign ==="
if [ ! -f "$KEYSTORE" ]; then
  keytool -genkeypair -keystore "$KEYSTORE" -storepass learningapp -keypass learningapp \
    -alias learningapp -keyalg RSA -keysize 2048 -validity 10000 \
    -dname "CN=Dragon Learning, O=Local, C=CA"
  echo "created persistent keystore: $KEYSTORE"
fi
"$ZIPALIGN" -p -f 4 "$BUILD/base.apk" "$BUILD/aligned.apk"
java -cp "$APKSIGNER_JAR" com.android.apksigner.ApkSignerTool sign \
  --ks "$KEYSTORE" --ks-pass pass:learningapp --key-pass pass:learningapp \
  --out "$OUT" "$BUILD/aligned.apk"

echo "=== 6. Verify ==="
java -cp "$APKSIGNER_JAR" com.android.apksigner.ApkSignerTool verify --print-certs "$OUT" | head -3
"$BT/aapt" dump badging "$OUT" | head -4
echo "BUILT: $OUT ($(du -h "$OUT" | cut -f1), $(stat -c%s "$OUT") bytes)"
