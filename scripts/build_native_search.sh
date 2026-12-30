#!/bin/sh
set -eu
DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"
gcc -O3 -shared -fPIC -o "$DIR/libnative_search.so" "$DIR/native_search.c" -lsqlite3
