# Fir Monitor

A lightweight Windows background monitor for Slurm jobs on the Alliance Fir cluster.

Fir Monitor keeps a persistent SSH connection to Fir, periodically checks Slurm jobs, parses completed training logs, stores results in a local SQLite database, and notifies you over QQ when jobs finish.

## Design note: why it never retries Duo on its own

Fir requires Duo two-factor authentication for every new SSH connection. An earlier version of this project reconnected automatically and answered every Duo prompt it saw. That behaviour is dangerous in practice:

- SSH connections tend to drop in the middle of the night.
- Each reconnect pushed a Duo request, and Duo re-prompts once after a timeout, so a single reconnect could push twice.
- Nobody is awake to approve at 3 a.m., so every push failed.
- Enough consecutive failures and Duo locks the account, which requires a support ticket to undo.

The current design makes that impossible:

1. **One push per connection attempt.** The Duo handler answers only the first prompt of an attempt. If the server re-prompts after a timeout, it refuses to answer again.
2. **No automatic retries.** If a Duo challenge is not approved, the daemon sends a QQ notification and exits cleanly. It never tries again on its own.
3. **Restart is explicit.** `fir_commander.py` stays running and listens on QQ. You send it a restart command when you are awake with your phone in hand, and only then does a new login (and a single Duo push) happen.

The commander never opens an SSH connection itself, so it can run permanently — including at boot — without ever triggering Duo.

## Features

- Persistent SSH connection to Fir with keepalive and periodic heartbeat checks
- Slurm job monitoring every 3 hours; SSH heartbeat every 5 minutes
- Exactly one Duo push per connection attempt, and no automatic retries
- QQ-controlled restart (`重启` / `restart`) plus a trigger-file fallback
- Optional autostart of the commander at Windows login
- Completed-job deduplication using SQLite
- Training log parsing for multiple historical log formats
- Final model `.pth` existence and metadata checks
- QQ notification once enough new jobs have completed (threshold: 3)
- QQ notification when the persistent SSH connection is lost
- Hidden background execution on Windows using `pythonw.exe`
- Single-instance protection for both the daemon and the commander
- Interactive local job-history query tool

## Requirements

- Windows
- Python 3.11+
- An Alliance / Fir account with SSH key authentication and Duo enabled
- A configured QQ bot (the commander additionally needs permission to *receive* messages)

Install Python dependencies:

```powershell
pip install -r requirements.txt
```

## Main Files

```text
fir_daemon.py
    Persistent SSH daemon and scheduling logic.
    One Duo challenge per attempt; halts instead of retrying.

fir_commander.py
    Always-on QQ listener that starts the daemon on command.
    Never touches SSH, so it never triggers Duo.

monitor_core.py
    Slurm query, completed-job parsing, log parsing,
    PTH inspection, and SQLite update logic.

qq_notify.py
    Sends completed-job QQ notifications (threshold-based).

qq_connection_lost_notify.py
    Sends an SSH connection-loss QQ notification.

qq_send.py
    Generic one-shot QQ sender; the message is passed on the
    command line. Used for ad-hoc notices such as "daemon halted".

query_jobs.py
    Interactive local history/query utility.

init_db.py
    Initializes the SQLite database.

setup_autostart.ps1
    Installs/removes the commander's Windows login autostart.
```

## Local Configuration

### Fir Account

Set your Alliance / Fir username as a Windows environment variable:

```text
FIR_USERNAME
```

The SSH private key is expected at:

```text
~/.ssh/fir_monitor_ed25519
```

### Duo Factor Selection

When Fir asks which factor to use, the daemon answers with a fixed menu number, controlled by an optional environment variable:

```text
FIR_DUO_OPTION      (default: 2)
```

Set this to the menu number of the device you actually carry. Do not assume the
named entry is your everyday phone — Duo shows whatever name was set at
enrollment, so a newer device may well appear under a generic label. Check the
menu once during a manual `ssh` login and set the variable accordingly.

### QQ Bot

QQ Bot credentials are read from Windows environment variables:

```text
QQ_BOT_APPID
QQ_BOT_SECRET
```

The QQ user OpenID is stored locally in:

```text
qq_user_openid.txt
```

### Local Runtime Files

The following local runtime files are git-ignored and should not be committed:

```text
fir_monitor.db
qq_user_openid.txt
*.log
*.lock
.env
local_archive/
```

## Running

### Normal operation

Start the commander once (or let it autostart) and drive everything from QQ:

```powershell
Start-Process "<path>\pythonw.exe" -ArgumentList 'fir_commander.py','--background-log' -WorkingDirectory "<repo path>"
```

Then send the bot:

```text
重启 / restart / start   ->  start the monitoring daemon (triggers one Duo push)
状态 / status            ->  report whether the daemon is running
```

The commander refuses to start a second daemon while one is running, and rate-limits restarts to one per 5 minutes so a stray message cannot fire several Duo pushes.

If the QQ bot cannot receive messages, the same effect is available through a trigger file, which the commander polls every 10 seconds and deletes once handled:

```powershell
New-Item -ItemType File .\restart.trigger
```

### Autostart at login

```powershell
powershell -ExecutionPolicy Bypass -File .\setup_autostart.ps1
```

This creates a shortcut in the current user's Startup folder that launches the
**commander** (not the daemon) silently via `pythonw.exe`. The daemon is still
only ever started on an explicit command, so Duo pushes only happen when you ask
for them. To undo:

```powershell
powershell -ExecutionPolicy Bypass -File .\setup_autostart.ps1 -Remove
```

### Running the daemon directly

Foreground:

```powershell
python fir_daemon.py
```

Hidden background:

```powershell
pythonw fir_daemon.py --background-log
```

Background output is written to `daemon.log`; the commander writes `commander.log`.

## Exit Codes

```text
fir_daemon.py
    0   normal shutdown
    3   halted after an unapproved Duo challenge (restart via QQ)
    10  another daemon instance is already running

fir_commander.py
    10  another commander instance is already running
```
