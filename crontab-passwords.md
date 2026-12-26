# Passwords in crontab

Cron runs without a human, so it cannot use `pass`: the gpg key has to be unlocked by hand first. Passwords for cron jobs are stored with `systemd-creds` instead. The encrypted file is tied to this machine and this user, so a copy of it is useless elsewhere. It does not protect against someone already logged in as this user.

Never put a password into `./crontab` itself: this repository is public.


## Save a password

From `pass`, one line of an entry per run. An existing file is never overwritten: to change a password, delete its file first.

```sh
make setup-credstore entry=cronometer.com line=1  # password -> cronometer-pass
make setup-credstore entry=cronometer.com line=2  # email -> cronometer-login
```

The file name and `--name` come from the entry name without its last extension. Any other line N is saved as `cronometer-lineN`.

`make` returns 2 on any error. For the real exit code run `./setup-credstore.sh cronometer.com 1`:

| Code | Meaning |
|---|---|
| 0 | created |
| 1 | general error, including wrong arguments |
| 2 | the file already exists, it was not touched |
| 3 | `pass` did not return the entry |
| 4 | the line is empty or ends with whitespace |
| 5 | encryption failed |
| 6 | a dependency is not installed |

### Without pass

Run in a terminal and type the value when asked. Check that there is no trailing space: it is saved as part of the password.

```sh
mkdir -p ~/.config/credstore.encrypted
systemd-ask-password -n | systemd-creds --user encrypt --name=cronometer - ~/.config/credstore.encrypted/cronometer-login
systemd-ask-password -n | systemd-creds --user encrypt --name=cronometer - ~/.config/credstore.encrypted/cronometer-pass
```


## Use it in crontab

```sh
-p "$(systemd-creds --user decrypt --name=cronometer $HOME/.config/credstore.encrypted/cronometer-pass -)"
```

`--name` must match the name given to `encrypt`, not the file name. On a mismatch the command prints nothing to stdout, and the program gets an empty password.

`cronometer_export` accepts the password only as an argument, so it is visible in the process list while the job runs.


## Check

Prints only the length, not the value:

```sh
systemd-creds --user decrypt --name=cronometer ~/.config/credstore.encrypted/cronometer-pass - | wc -c
```

- `Name in credential doesn't match expectations`: wrong `--name`.
- `Invalid email or password`: empty value or a trailing space, compare the length.
- `429`: login works, but there were too many requests. Wait before trying again.


## New machine

The encrypted files cannot be moved. Save the passwords again with the commands above.
