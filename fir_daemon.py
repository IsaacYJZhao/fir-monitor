import msvcrt
import socket
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path
import os

import paramiko
from monitor_core import run_monitor_cycle

# =========================================
# Configuration
# =========================================

HOST = "fir.alliancecan.ca"
PORT = 22
USERNAME = os.environ.get("FIR_USERNAME")

if not USERNAME:
    raise RuntimeError(
        "FIR_USERNAME environment variable is not set."
    )

# Project directory
BASE_DIR = Path(__file__).resolve().parent


# SSH private key
KEY_PATH = (
    Path.home()
    / ".ssh"
    / "fir_monitor_ed25519"
)


CHECK_INTERVAL_SECONDS = 3 * 60 * 60

HEARTBEAT_CHECK_SECONDS = 5 * 60

# Local test interval
TEST_INTERVAL_SECONDS = 5

# Send SSH keepalive every 60 seconds
KEEPALIVE_SECONDS = 60


# Python interpreter used for helper scripts.
#
# When the daemon itself is launched with pythonw.exe,
# use python.exe for helper processes so stdout/stderr
# can still be captured normally.
_CURRENT_PYTHON = Path(sys.executable)

if _CURRENT_PYTHON.name.lower() == "pythonw.exe":
    PYTHON_EXE = str(
        _CURRENT_PYTHON.with_name("python.exe")
    )
else:
    PYTHON_EXE = str(_CURRENT_PYTHON)


# Local helper scripts
CONNECTION_LOST_NOTIFY = (
    BASE_DIR
    / "qq_connection_lost_notify.py"
)

COMPLETED_JOBS_NOTIFY = (
    BASE_DIR
    / "qq_notify.py"
)


# Runtime files
DAEMON_LOCK_FILE = (
    BASE_DIR
    / "fir_daemon.lock"
)

DAEMON_LOG_FILE = (
    BASE_DIR
    / "daemon.log"
)


def now_text():
    return datetime.now().strftime(
        "%Y-%m-%d %H:%M:%S"
    )

def setup_background_logging():
    """
    Redirect stdout and stderr to daemon.log.

    Used when the daemon is launched by pythonw.exe,
    which has no visible console window.
    """

    log_file = open(
        DAEMON_LOG_FILE,
        "a",
        encoding="utf-8",
        buffering=1,
    )

    sys.stdout = log_file
    sys.stderr = log_file

    print()
    print("=" * 60)
    print(
        f"Background daemon start: {now_text()}"
    )
    print("=" * 60)

    return log_file

def acquire_daemon_lock():
    """
    Hold an exclusive Windows file lock for the
    entire lifetime of this daemon process.

    If another daemon already owns the lock,
    return None.
    """

    lock_file = open(
        DAEMON_LOCK_FILE,
        "a+b",
    )

    # Make sure the lock file contains at least
    # one byte, without reading the locked byte.
    lock_file.seek(
        0,
        2,
    )

    if lock_file.tell() == 0:

        lock_file.write(
            b"0"
        )

        lock_file.flush()

    lock_file.seek(0)

    try:

        msvcrt.locking(
            lock_file.fileno(),
            msvcrt.LK_NBLCK,
            1,
        )

    except OSError:

        lock_file.close()

        return None

    return lock_file

# =========================================
# Duo authentication
# =========================================

def duo_handler(
        title,
        instructions,
        prompts,
):
    responses = []

    for prompt, echo in prompts:

        print(prompt)

        if (
                "passcode or option"
                in prompt.lower()
        ):

            print(
                "Automatically selecting "
                "Duo option 2."
            )

            responses.append("2")

        else:

            responses.append("")

    return responses


def verify_fir_host_key(transport):
    """
    Verify the remote SSH host key against the user's OpenSSH known_hosts.

    Authentication must not continue if the host key is unknown
    or does not match the trusted key stored for fir.alliancecan.ca.
    """
    known_hosts_path = (
        Path.home()
        / ".ssh"
        / "known_hosts"
    )

    if not known_hosts_path.exists():
        raise RuntimeError(
            f"SSH known_hosts file not found: {known_hosts_path}"
        )

    host_keys = paramiko.HostKeys()
    host_keys.load(str(known_hosts_path))

    trusted_keys = host_keys.lookup(HOST)

    if trusted_keys is None:
        raise RuntimeError(
            f"No trusted host key found for {HOST} "
            f"in {known_hosts_path}"
        )

    remote_key = transport.get_remote_server_key()
    key_type = remote_key.get_name()

    if key_type not in trusted_keys:
        raise RuntimeError(
            f"No trusted {key_type} host key "
            f"is stored for {HOST}"
        )

    trusted_key = trusted_keys[key_type]

    if remote_key != trusted_key:
        raise RuntimeError(
            f"SSH host key mismatch for {HOST}. "
            "Connection refused before authentication."
        )

    print(
        f"SSH host key verified: {HOST} "
        f"({key_type})"
    )

# =========================================
# Create ONE persistent SSH connection
# =========================================

def connect_fir():
    print()
    print("=" * 60)
    print("Connecting to Fir...")
    print("=" * 60)

    sock = socket.create_connection(
        (HOST, PORT),
        timeout=30,
    )

    transport = paramiko.Transport(
        sock
    )

    transport.start_client(
        timeout=30
    )

    try:
        verify_fir_host_key(transport)
    except Exception:
        transport.close()
        sock.close()
        raise

    transport.auth_timeout = 120

    key = (
        paramiko.Ed25519Key
        .from_private_key_file(
            str(KEY_PATH)
        )
    )

    # First try the SSH key
    transport.auth_publickey(
        USERNAME,
        key,
    )

    # Fir then asks for Duo
    if not transport.is_authenticated():
        print()
        print(
            "Starting Duo authentication..."
        )

        transport.auth_interactive(
            USERNAME,
            duo_handler,
        )

    if not transport.is_authenticated():
        transport.close()
        sock.close()

        raise RuntimeError(
            "SSH / Duo authentication failed."
        )

    # Keep the same SSH transport alive
    transport.set_keepalive(
        KEEPALIVE_SECONDS
    )

    print()
    print(
        "Authentication successful."
    )

    print(
        f"SSH keepalive     : "
        f"{KEEPALIVE_SECONDS} seconds"
    )

    return sock, transport


# =========================================
# Run command using EXISTING SSH transport
# =========================================

def run_remote_command(
        transport,
        command,
):
    channel = transport.open_session()

    channel.exec_command(
        command
    )

    stdout = channel.makefile(
        "r"
    ).read()

    stderr = channel.makefile_stderr(
        "r"
    ).read()

    channel.close()

    if isinstance(stdout, bytes):
        stdout = stdout.decode(
            "utf-8",
            errors="replace",
        )

    if isinstance(stderr, bytes):
        stderr = stderr.decode(
            "utf-8",
            errors="replace",
        )

    return (
        stdout.strip(),
        stderr.strip(),
    )


def query_slurm_snapshot(transport):
    """
    Query recent Slurm jobs using the existing
    persistent SSH connection.

    This function is read-only.
    It does NOT modify SQLite.
    """

    start_date = (
            datetime.now() - timedelta(days=30)
    ).strftime("%Y-%m-%d")

    command = (
        f"sacct -u {USERNAME} "
        f"-S {start_date} "
        "-X -n -P "
        "--format="
        "JobIDRaw,JobName,State,"
        "Submit,Start,End,Elapsed,ExitCode"
    )

    output, error = run_remote_command(
        transport,
        command,
    )

    if error:
        print(
            "Slurm query stderr:"
        )
        print(error)

    rows = [
        line
        for line in output.splitlines()
        if line.strip()
    ]

    print(
        f"Slurm snapshot rows: {len(rows)}"
    )

    return rows


def check_ssh_health(
        transport,
        force_fail=False,
):
    """
    Verify that the SSH connection can actually
    open a channel and execute a remote command.

    transport.is_active() alone is not enough
    for detecting every stale connection.
    """

    if transport is None:
        return False

    if not transport.is_active():
        return False

    channel = None

    try:

        channel = transport.open_session(
            timeout=15
        )

        channel.settimeout(15)

        if force_fail:

            print(
                "[TEST] Forcing heartbeat "
                "response mismatch."
            )

            channel.exec_command(
                "printf FIR_MONITOR_BAD_HEARTBEAT"
            )

        else:

            channel.exec_command(
                "printf FIR_MONITOR_HEARTBEAT"
            )

        stdout = channel.makefile(
            "r"
        ).read()

        if isinstance(stdout, bytes):
            stdout = stdout.decode(
                "utf-8",
                errors="replace",
            )

        healthy = (
                stdout.strip()
                == "FIR_MONITOR_HEARTBEAT"
        )

        if healthy:

            print(
                "SSH heartbeat: OK"
            )

        else:

            print(
                "SSH heartbeat: INVALID RESPONSE"
            )

        return healthy

    except Exception as e:

        print(
            "SSH heartbeat failed: "
            f"{type(e).__name__}: {e}"
        )

        return False

    finally:

        if channel is not None:

            try:
                channel.close()
            except Exception:
                pass


def wait_with_heartbeat(
    transport,
    total_seconds,
):
    """
    Wait for the next full monitoring cycle while
    periodically checking the persistent SSH session.

    Returns:
        True  -> full waiting period completed
        False -> SSH heartbeat failed during waiting
    """

    remaining = total_seconds

    print()
    print(
        f"Waiting {total_seconds} seconds..."
    )

    while remaining > 0:

        sleep_seconds = min(
            HEARTBEAT_CHECK_SECONDS,
            remaining,
        )

        time.sleep(
            sleep_seconds
        )

        remaining -= sleep_seconds

        print()
        print(
            f"[{now_text()}] "
            "Periodic SSH heartbeat check..."
        )

        if not check_ssh_health(
            transport
        ):

            print(
                "SSH connection became unavailable "
                "during the waiting period."
            )

            return False

        if remaining > 0:

            print(
                f"Next full monitoring cycle in "
                f"{remaining} seconds."
            )

    return True

def notify_connection_lost():
    """
    Send one SSH-disconnection QQ notification.

    Returns:
        True  -> notification helper exited normally
        False -> notification helper failed
    """

    print()
    print(
        "Sending SSH connection lost "
        "notification..."
    )

    result = subprocess.run(
        [
            PYTHON_EXE,
            str(CONNECTION_LOST_NOTIFY),
        ],
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )

    if result.stdout:
        output = result.stdout.decode(
            "utf-8",
            errors="replace",
        )

        print(
            output.rstrip()
        )

    print(
        "Connection lost notifier "
        f"exit code: {result.returncode}"
    )

    return result.returncode == 0


def run_completed_jobs_notifier():
    """
    Run the normal completed-job QQ notifier.

    qq_notify.py itself decides whether the
    notification threshold has been reached.
    """

    print()
    print(
        "Checking completed-job "
        "QQ notification..."
    )

    result = subprocess.run(
        [
            PYTHON_EXE,
            str(COMPLETED_JOBS_NOTIFY),
        ],
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )

    if result.stdout:
        output = result.stdout.decode(
            "utf-8",
            errors="replace",
        )

        print(
            output.rstrip()
        )

    print(
        "Completed-job notifier "
        f"exit code: {result.returncode}"
    )

    return result.returncode == 0

def run_full_monitor_workflow(transport):
    """
    Run one complete Fir monitoring workflow
    using the existing persistent SSH session.

    Flow:
        monitor_core
        -> SQLite update
        -> completed-job QQ threshold check
    """

    print()
    print("=" * 60)
    print("Running full Fir monitoring workflow...")
    print("=" * 60)

    try:

        core_result = run_monitor_cycle(
            transport
        )

    except Exception as e:

        print()
        print(
            "monitor_core raised an exception:"
        )

        print(
            f"{type(e).__name__}: {e}"
        )

        return False

    print()
    print(
        "monitor_core result:",
        core_result
    )

    if not core_result:

        print(
            "monitor_core did not complete "
            "successfully."
        )

        print(
            "Completed-job QQ notification "
            "will be skipped."
        )

        return False

    notify_result = (
        run_completed_jobs_notifier()
    )

    print(
        "Completed-job notifier result:",
        notify_result
    )

    if not notify_result:

        print(
            "Completed-job QQ notifier failed."
        )

        return False

    print()
    print(
        "Full monitoring workflow "
        "completed successfully."
    )

    return True

# =========================================
# Daemon
# =========================================

def run_daemon(
    test_mode=False,
    test_drop=False,
    test_heartbeat_fail=False,
    test_monitor_once=False,
):
    interval = (
        TEST_INTERVAL_SECONDS
        if test_mode
        else CHECK_INTERVAL_SECONDS
    )

    print("=" * 60)
    print("Fir Monitor Daemon")
    print("=" * 60)

    print(
        f"Started at      : {now_text()}"
    )

    print(
        f"Check interval : {interval} seconds"
    )

    print(
        "Mode           : "
        + (
            "TEST"
            if test_mode
            else "NORMAL"
        )
    )

    sock = None
    transport = None

    try:

        # =====================================
        # IMPORTANT:
        # SSH + Duo happens ONCE here
        # =====================================

        sock, transport = connect_fir()

        cycle = 0

        connection_lost_notified = False

        while True:

            cycle += 1

            print()
            print("-" * 60)

            # =====================================
            # Check whether the persistent
            # SSH connection is still alive
            # =====================================

            force_heartbeat_fail = (
                    test_heartbeat_fail
                    and cycle == 3
            )

            if force_heartbeat_fail:
                print(
                    "[TEST] Simulating stale SSH state:"
                )

                print(
                    "Transport active before "
                    "heartbeat failure:",
                    transport.is_active(),
                )

            if not check_ssh_health(
                    transport,
                    force_fail=force_heartbeat_fail,
            ):

                print(
                    f"[{now_text()}] "
                    "SSH CONNECTION LOST."
                )

                print(
                    "Daemon state: DISCONNECTED"
                )

                # =====================================
                # Send only ONE QQ notification
                # for this disconnection event
                # =====================================

                if not connection_lost_notified:

                    notify_connection_lost()

                    connection_lost_notified = True

                else:

                    print(
                        "Connection-loss notification "
                        "already sent. No duplicate QQ."
                    )

                # =====================================
                # Close old connection objects
                # =====================================

                try:
                    transport.close()
                except Exception:
                    pass

                try:
                    sock.close()
                except Exception:
                    pass

                # =====================================
                # Try to reconnect.
                # A NEW SSH login means Duo will
                # be requested here.
                # =====================================

                print()
                print(
                    "Attempting to reconnect to Fir..."
                )

                try:

                    sock, transport = connect_fir()

                    print()
                    print("=" * 60)

                    print(
                        f"[{now_text()}] "
                        "SSH RECONNECTED SUCCESSFULLY."
                    )

                    print(
                        "Daemon state: CONNECTED"
                    )

                    print("=" * 60)

                    # Reset this flag so that if a
                    # DIFFERENT disconnection happens
                    # later, the user can be notified
                    # again.
                    connection_lost_notified = False

                except Exception as e:

                    print()
                    print(
                        "SSH reconnect attempt failed."
                    )

                    print(
                        f"{type(e).__name__}: {e}"
                    )

                    print(
                        "Daemon remains DISCONNECTED."
                    )

                    print(
                        f"Will retry after "
                        f"{interval} seconds."
                    )

                    time.sleep(interval)

                    continue
            print(
                f"[{now_text()}] "
                f"Daemon cycle #{cycle}"
            )

            print(
                "SSH transport active:",
                transport.is_active(),
            )

            # =====================================
            # TEST MODE:
            # lightweight SSH / Slurm diagnostics
            # =====================================

            if test_mode:

                stdout, stderr = (
                    run_remote_command(
                        transport,
                        "hostname; whoami",
                    )
                )

                print(
                    "Remote output:"
                )

                print(stdout)

                if stderr:
                    print(
                        "Remote stderr:"
                    )

                    print(stderr)

                print()
                print(
                    "Querying Slurm through "
                    "persistent SSH..."
                )

                slurm_rows = query_slurm_snapshot(
                    transport
                )

                print(
                    "Persistent Slurm query: OK"
                )


            # =====================================
            # NORMAL MODE:
            # real monitoring workflow
            # =====================================

            else:

                workflow_result = (
                    run_full_monitor_workflow(
                        transport
                    )
                )

                print()
                print(
                    "Scheduled workflow result:",
                    workflow_result
                )

            # =====================================
            # TEST:
            # run the REAL monitoring core once
            # using the SAME persistent SSH session
            # =====================================

            if (
                    test_monitor_once
                    and cycle == 1
            ):
                print()
                print("=" * 60)
                print(
                    "Running real monitor_core "
                    "single-cycle test..."
                )
                print("=" * 60)

                workflow_result = (
                    run_full_monitor_workflow(
                        transport
                    )
                )

                print()
                print(
                    "Full workflow result:",
                    workflow_result
                )

                print(
                    "Single-cycle full workflow "
                    "test completed."
                )

                break

            # =====================================
            # TEST ONLY:
            # simulate an SSH connection loss
            # after cycle #2
            # =====================================

            if (
                    test_drop
                    and cycle == 2
            ):
                print()
                print(
                    "[TEST] Simulating SSH "
                    "connection loss..."
                )

                transport.close()

            wait_completed = (
                wait_with_heartbeat(
                    transport,
                    interval,
                )
            )

            if not wait_completed:
                print(
                    "Waiting period interrupted because "
                    "SSH heartbeat failed."
                )

                # Return immediately to the top of the
                # daemon loop. The existing connection-loss
                # logic will notify the user and reconnect.
                continue

    except KeyboardInterrupt:

        print()
        print()
        print("=" * 60)

        print(
            "Stopping daemon..."
        )

    finally:

        if transport is not None:
            print(
                "Closing SSH transport..."
            )

            transport.close()

        if sock is not None:
            sock.close()

        print(
            f"Daemon stopped safely at "
            f"{now_text()}"
        )

        print("=" * 60)

    return 0


def main():

    background_log = None

    if "--background-log" in sys.argv:

        background_log = (
            setup_background_logging()
        )

    daemon_lock = acquire_daemon_lock()

    if daemon_lock is None:

        print(
            "Another Fir Monitor daemon "
            "is already running."
        )

        return 10

    test_mode = (
            "--test-loop"
            in sys.argv
    )

    test_drop = (
            "--test-drop"
            in sys.argv
    )

    test_heartbeat_fail = (
            "--test-heartbeat-fail"
            in sys.argv
    )

    test_monitor_once = (
            "--test-monitor-once"
            in sys.argv
    )

    try:

        return run_daemon(
            test_mode=test_mode,
            test_drop=test_drop,
            test_heartbeat_fail=test_heartbeat_fail,
            test_monitor_once=test_monitor_once,
        )

    finally:

        try:

            daemon_lock.seek(0)

            msvcrt.locking(
                daemon_lock.fileno(),
                msvcrt.LK_UNLCK,
                1,
            )

        finally:

            daemon_lock.close()

if __name__ == "__main__":
    raise SystemExit(
        main()
    )