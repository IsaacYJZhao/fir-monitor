# Fir Monitor

A lightweight Windows background monitor for Slurm jobs on the Alliance Fir cluster.

Fir Monitor keeps a persistent SSH connection to Fir, periodically checks Slurm jobs, parses completed training logs, stores results in a local SQLite database, and sends QQ notifications when enough new jobs have completed.

## Features

- Persistent SSH connection to Fir
- Duo authentication only when a new SSH connection is required
- SSH keepalive and periodic heartbeat checks
- Automatic reconnect after connection loss
- Slurm job monitoring every 3 hours
- SSH heartbeat every 5 minutes
- Completed-job deduplication using SQLite
- Training log parsing for multiple historical log formats
- Final model `.pth` existence and metadata checks
- QQ notification after 3 or more unnotified completed jobs
- QQ notification when the persistent SSH connection is lost
- Hidden background execution on Windows using `pythonw.exe`
- Single-instance protection to prevent duplicate daemons
- Interactive local job-history query tool

## Requirements

- Windows
- Python 3.11+
- An Alliance / Fir account
- SSH key authentication configured for Fir
- Duo authentication enabled
- A configured QQ bot

Install Python dependencies:

```powershell
pip install -r requirements.txt
```

## Main Files

```text
fir_daemon.py
    Persistent SSH daemon and scheduling logic.

monitor_core.py
    Slurm query, completed-job parsing, log parsing,
    PTH inspection, and SQLite update logic.

qq_notify.py
    Sends completed-job QQ notifications.

qq_connection_lost_notify.py
    Sends an SSH connection-loss QQ notification.

query_jobs.py
    Interactive local history/query utility.

init_db.py
    Initializes the SQLite database.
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

The following local runtime files should not be committed to GitHub:

```text
fir_monitor.db
qq_user_openid.txt
*.log
*.lock
.env
local_archive/
```

## Run Manually

Foreground mode:

```powershell
python fir_daemon.py
```

Background mode on Windows:

```powershell
pythonw fir_daemon.py --background-log
```

Background output is written to:

```text
daemon.log
```
