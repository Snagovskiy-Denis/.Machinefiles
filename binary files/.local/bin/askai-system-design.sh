#!/usr/bin/env bash
IMG="$(mktemp).png"
flameshot screen -p $IMG && askai system-design --image $IMG
