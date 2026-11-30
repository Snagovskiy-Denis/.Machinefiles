#!/usr/bin/env bash
IMG="$(mktemp).png"
flameshot screen -p $IMG && askai "${1}" --image $IMG
