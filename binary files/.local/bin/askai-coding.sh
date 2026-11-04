#!/usr/bin/env bash
IMG="$(mktemp).png"
flameshot screen -p $IMG && askai coding --image $IMG
