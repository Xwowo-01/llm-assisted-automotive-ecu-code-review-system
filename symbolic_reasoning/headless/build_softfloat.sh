#!/usr/bin/env bash
# Rebuild the integer-only LLVM 13 module from the author's unmodified Release 3e ZIP.
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
archive="$here/../../tools/downloads/SoftFloat-3e.zip"
echo "21130ce885d35c1fe73fc1e1bf2244178167e05c6747cad5f450cc991714c746  $archive" | sha256sum -c -
work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
python3 -m zipfile -e "$archive" "$work"
cd "$work/SoftFloat-3e/build/Linux-x86_64-GCC"
make -s -j4 'COMPILE_C=clang-13 -emit-llvm -c -DSOFTFLOAT_FAST_INT64 $(SOFTFLOAT_OPTS) $(C_INCLUDES) -O2 -o $@' 'MAKELIB=llvm-ar-13 crs $@'
llvm-link-13 ./*.o -o "$here/softfloat-3e-llvm13.bitcode"
cp "$work/SoftFloat-3e/COPYING.txt" "$here/SoftFloat-LICENSE.txt"

