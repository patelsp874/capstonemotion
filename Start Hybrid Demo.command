#!/bin/sh
cd "$(dirname "$0")" || exit 1
PATH="$PATH:/opt/homebrew/bin:/usr/local/bin:/Library/Frameworks/Python.framework/Versions/Current/bin"
for candidate in python3.14 python3.13 python3.12 python3; do
  if command -v "$candidate" >/dev/null 2>&1; then
    "$candidate" app/launch.py "$@"
    status=$?
    if [ "$status" -ne 0 ]; then
      printf '\nPress Enter to close.'
      read -r _
    fi
    exit "$status"
  fi
done
echo 'Python was not found. Install it from https://www.python.org/downloads/ and start again.'
printf 'Press Enter to close.'
read -r _
exit 1
