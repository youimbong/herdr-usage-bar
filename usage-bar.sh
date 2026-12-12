#!/bin/sh
file="$HOME/.config/herdr/usage-bar.txt"
if ! test -s "$file"; then
    echo 'UsageBar --'
    exit 0
fi
IFS= read -r line < "$file" || exit 1
updated=$(stat -c %Y "$file") || exit 1
if [ "$(( $(date +%s) - updated ))" -ge 660 ]; then
    line="$line *"
fi
printf '%s\n' "$line"
