#!/bin/bash
# Runs some UI tests and exports their screenshots: Tools/uitest.sh <name> <test>...
cd "$(dirname "$0")/.." || exit 1
name=$1; shift
only=(); for t in "$@"; do only+=("-only-testing:$t"); done
rm -rf "build/$name.xcresult" "build/shots/$name"; mkdir -p "build/shots/$name"
xcodebuild -project SDR.xcodeproj -scheme SDR -destination "id=${UDID:-$(cat build/udid)}" -derivedDataPath build/dd \
  COMPILER_INDEX_STORE_ENABLE=NO -resultBundlePath "build/$name.xcresult" "${only[@]}" -collect-test-diagnostics never test-without-building > "build/$name.log" 2>&1
grep -E "error:|Test Case.*(passed|failed)|FAILED|SUCCEEDED" "build/$name.log" | cut -c1-300
xcrun xcresulttool export attachments --path "build/$name.xcresult" --output-path "build/shots/$name" >/dev/null 2>&1
python3 - "build/shots/$name" <<'P'
import json, os, sys
d = sys.argv[1]
for t in json.load(open(f"{d}/manifest.json")):
    for a in t["attachments"]:
        n = a["suggestedHumanReadableName"].split("_0_")[0].replace(" ", "-").replace("/", "-")
        os.rename(f"{d}/{a['exportedFileName']}", f"{d}/{n}.png"); print(f"{d}/{n}.png")
P
