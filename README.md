
# Installation

1. Install pre-requirements:

`pacman -S git stow make`

2. Clone this repository and cd into it.

3. Run `make help` to get commands explanations

Before pushing, run `make test-install` to check that staged and committed files install on a clean machine.


# Systemd services

Enable these after the packages and dotfiles are installed. The order of the
commands does not matter: systemd orders units by their dependencies. The
exception is rex, see below.

## System

```bash
sudo systemctl enable --now iwd NetworkManager systemd-resolved chronyd
sudo systemctl enable --now cronie sshd bluetooth avahi-daemon "syncthing@${USER}"
sudo systemctl enable --now reflector.timer man-db.timer
sudo systemctl enable --now lm_sensors  # run `sudo sensors-detect` first
```

- `iwd` manages Wi-Fi.
- `systemd-resolved` needs `/etc/resolv.conf` to link to `/run/systemd/resolve/stub-resolv.conf`.
- `cronie` runs jobs from [crontab](#crontab).
- `AmneziaVPN` and `outline_proxy_controller` belong to the VPN clients. The
  latter is not from a package: Outline puts it into `/etc/systemd/system`.

## User

```bash
systemctl --user disable rex.service
systemctl --user enable rex.socket
```

Enable `rex.socket`, **not** `rex.service`. Rex terminals inherit the
environment of the rex server, so the server must start after X:

1. login on tty1 starts `systemd --user`, which starts all enabled user units
2. `.bash_profile` runs `startx`
3. `xinitrc` runs `/etc/X11/xinit/xinitrc.d/50-systemd-user.sh`, which passes
   `DISPLAY` and `XAUTHORITY` to `systemd --user`
4. the first `rex` command connects to the socket and starts the server

An enabled `rex.service` starts at step 1, so its terminals have no `DISPLAY`:
GUI programs and `xclip` fail, and `keyboard.sh` takes them for a bare TTY.
The same happens if `rex` is first used before X starts, e.g. over SSH.

To check, run `echo $DISPLAY` in a rex terminal. If it is empty, restart the
server from outside of rex (this ends programs running in it):
`systemctl --user restart rex.service`.


# Misc

## Crontab

Run `crontab ./crontab` to replace your current crontab with ./crontab contents, or use `crontab -e` to alter your crontab manually.


## bin

Runnable scripts are stored in `binary files` directory.


## Next steps

1. enable [systemd services](#systemd-services)
2. edit system-level config files on demand
3. enable synchronization of passwords, tasks, music, etc. using syncthing


# TODO

1. Add stow targets for each directory individually (add --ignore option or create .stow-local-ignore)
2. .stowrc for packages
