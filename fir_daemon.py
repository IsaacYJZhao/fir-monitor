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

# 通用 QQ 发送器（内容由调用方给，不查库不判条件）
QQ_SEND = (
    BASE_DIR
    / "qq_send.py"
)

# 停机通知里告诉用户回复什么词可以重启。
# fir_commander.py 里认的关键词列表包含这个词（改动时记得两边对齐）。
RESTART_KEYWORD_HINT = "重启"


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

# 自动选择哪一个 Duo 因子。
#
# 登录时服务器会列出已注册的若干个因子，这里回答的是它们的菜单序号。
#
# 注意：别按设备名去猜。Duo 显示的是注册当时设定的名字，后注册的新设备很可能
# 反而只显示成笼统的 "Android"，而带自定义名字的那个是早年的旧设备。
# 想确认的话，手动 ssh 登录一次看菜单，或者在 Duo Mobile 里核对。
#
# 另外：以前"收不到推送"跟选哪个设备无关 —— 断线常发生在半夜、人在睡觉批不了
# 才是真正原因，那个问题由"一次尝试只推一条、没人批就停机等 QQ 指令"来解决。
#
# 需要临时改的话设环境变量 FIR_DUO_OPTION 即可，不用动代码。
DUO_OPTION = (
    os.environ.get("FIR_DUO_OPTION", "2").strip()
    or "2"
)

# 本次连接尝试是否已经推送过一次 Duo。
# connect_fir() 每次开始前会把它清零 —— 也就是"一次连接尝试最多推送一次"。
_duo_challenge_sent = False

# 防止服务器异常地反复追问导致这里空转
_duo_prompt_count = 0


def reset_duo_state():
    """每次发起新的连接尝试前调用，允许这一次尝试推送一条 Duo。"""

    global _duo_challenge_sent
    global _duo_prompt_count

    _duo_challenge_sent = False
    _duo_prompt_count = 0


def duo_handler(
        title,
        instructions,
        prompts,
):
    """回答 Duo 的交互式询问，但**一次连接尝试只推送一条**。

    背景：Duo 那边超时没人批准之后，服务器会把同一个问题再问一遍。
    之前的写法是"见到问题就回答"，于是一次连接会连推两条；再叠加上守护进程
    自己的反复重连（断线常发生在半夜，人在睡觉根本批不了），失败次数迅速累积，
    最后账号被 Duo 直接锁掉。

    所以这里只回答第一次询问：后续的追问一律回空字符串，让这次认证干脆利落地
    失败掉，绝不再触发第二条推送。
    """

    global _duo_challenge_sent
    global _duo_prompt_count

    responses = []

    for prompt, echo in prompts:

        print(prompt)

        if (
                "passcode or option"
                not in prompt.lower()
        ):
            responses.append("")
            continue

        _duo_prompt_count += 1

        if _duo_prompt_count > 5:
            # 正常流程最多问两次；到这一步说明服务器行为异常，
            # 直接抛异常中断，免得在这里空转。
            raise RuntimeError(
                "Duo prompted too many times; "
                "aborting to avoid a loop."
            )

        if _duo_challenge_sent:

            print(
                "Duo challenge was already sent once "
                "for this attempt. Refusing to answer "
                "again (a second answer would push "
                "another request and is exactly what "
                "got the account locked)."
            )

            responses.append("")

            continue

        print(
            "Automatically selecting "
            f"Duo option {DUO_OPTION}."
        )

        responses.append(DUO_OPTION)

        _duo_challenge_sent = True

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

        # 允许这一次尝试推送一条 Duo（且只有一条）
        reset_duo_state()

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


def notify_daemon_halted(reason):
    """
    Tell the user over QQ that the daemon has
    stopped and will NOT try to
    log in again on its own.

    This is the counterpart of the "one Duo challenge
    per attempt" rule: once a challenge goes
    unanswered, the daemon deliberately gives up
    instead of hammering Duo (which is what locked
    the account). The user restarts it explicitly by
    sending the restart command over QQ, which
    fir_commander.py listens for.
    """

    text = (
        "Fir Monitor：已停机，等待你的重启指令\n\n"
        f"原因：{reason}\n\n"
        "已经推送过一次 Duo 验证，但没有收到批准，"
        "所以守护进程主动停下来了。\n"
        "为避免重复验证把账号锁掉，它不会自己重试。\n\n"
        f"想重新连接时，直接回复「{RESTART_KEYWORD_HINT}」即可。"
    )

    print()
    print(
        "Notifying user that the daemon halted..."
    )

    result = subprocess.run(
        [
            PYTHON_EXE,
            str(QQ_SEND),
            text,
        ],
        creationflags=subprocess.CREATE_NO_WINDOW,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )

    if result.stdout:
        print(
            result.stdout.decode(
                "utf-8",
                errors="replace",
            ).rstrip()
        )

    print(
        "QQ halt notifier "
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
        # SSH + Duo happens ONCE here -- and it
        # really is only once.
        #
        # If the Duo push goes unanswered (typically
        # because the disconnect happened in the
        # middle of the night), we do NOT retry.
        # Repeated unanswered challenges are what got
        # the account locked out of Duo. Instead we
        # tell the user over QQ and stop; they send
        # the restart command when they are actually
        # awake and holding their phone.
        # =====================================

        try:
            sock, transport = connect_fir()

        except Exception as e:

            print()
            print(
                "Initial SSH/Duo connection failed."
            )

            print(
                f"{type(e).__name__}: {e}"
            )

            print(
                "Only ONE Duo challenge is sent per "
                "run, and it was not approved."
            )

            print(
                "The daemon will NOT retry on its own."
            )

            notify_daemon_halted(
                "启动时的 Duo 验证没有获得批准"
            )

            print()
            print(
                "Daemon halted. Waiting for a restart "
                "command over QQ."
            )

            return 3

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

                    # 这一次重连已经推送过一条 Duo 了，没人批准。
                    # 绝不在这里循环重试：断线多半发生在半夜，
                    # 反复推送只会把账号再锁一次。
                    print(
                        "One Duo challenge was sent for "
                        "this reconnect and was not "
                        "approved."
                    )

                    print(
                        "The daemon will NOT retry on "
                        "its own."
                    )

                    notify_daemon_halted(
                        "SSH 断线后重连时，Duo 验证没有获得批准"
                    )

                    print()
                    print(
                        "Daemon halted. Waiting for a "
                        "restart command over QQ."
                    )

                    return 3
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