#!/bin/sh
# Builds gdh_windows_guard.dll, its copy wintab32.dll and gdh_windows_launch.exe from their C sources with MinGW-w64 (Arch: mingw-w64-gcc,
# Debian/Ubuntu: gcc-mingw-w64-x86-64). Both are committed, so gdh needs no compiler; run this after changing a source.
set -eu
cd "$(dirname "$0")"
flags="-O2 -Wall -Wextra -Werror -static-libgcc -s"
x86_64-w64-mingw32-gcc $flags -shared -o gdh_windows_guard.dll gdh_windows_guard.c -luser32 -lgdi32
x86_64-w64-mingw32-gcc $flags -DGDH_WINTAB -shared -o wintab32.dll gdh_windows_guard.c -luser32 -lgdi32
x86_64-w64-mingw32-gcc $flags -o gdh_windows_launch.exe gdh_windows_launch.c
