#!/usr/bin/env bash
kitty --class askai --title askai \
    --listen-on unix:/tmp/askai-kitty \
    -o allow_remote_control=socket-only -o scrollback_lines=5000 \
    tail -n 9999999 -f "${HOME}/.cache/askai/answer.txt"
