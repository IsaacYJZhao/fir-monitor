"""
fir_commander.py

一个常驻的"遥控器"进程：自己**绝对不碰 SSH / Duo**，只做两件事——

    1. 监听 QQ 私聊消息，收到「重启」之类的指令时，把 fir_daemon.py 拉起来；
    2. 顺带监听一个触发文件（restart.trigger），作为 QQ 那条路万一走不通时的
       兜底手段。

为什么要单独拆一个进程：fir_daemon.py 现在的规矩是"一次连接尝试只推送一条
Duo，没人批准就发 QQ 通知然后停机"，绝不自己反复重试（半夜反复推送、人在睡觉
批不了，正是把账号锁死的原因）。既然守护进程会主动停下来，就需要有个东西能在
你醒着的时候、一句话把它叫起来 —— 就是这个文件。

因为它从不发起 SSH 登录，所以它长期挂着也永远不会触发任何 Duo 验证。

启动（隐藏后台运行）：
    Start-Process "C:\\Users\\<你>\\anaconda3\\pythonw.exe" `
        -ArgumentList 'fir_commander.py','--background-log' `
        -WorkingDirectory 'D:\\paper\\fir_monitor'

支持的指令（QQ 私聊发给机器人，或写进 restart.trigger 文件）：
    重启 / restart / start / 启动 / 连接   -> 拉起 fir_daemon.py
    状态 / status                          -> 回报守护进程当前在不在跑
"""

import logging
import msvcrt
import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

import botpy


BASE_DIR = Path(__file__).resolve().parent

FIR_DAEMON = BASE_DIR / "fir_daemon.py"

DAEMON_LOCK_FILE = BASE_DIR / "fir_daemon.lock"

# 遥控器自己的单实例锁。
# 加了开机自启之后，很容易出现"自启起了一个、手动又起一个"的情况，
# 两个遥控器会对同一条 QQ 指令各回一次、各拉一次守护进程，所以这里挡住。
COMMANDER_LOCK_FILE = BASE_DIR / "fir_commander.lock"

COMMANDER_LOG_FILE = BASE_DIR / "commander.log"

# 兜底触发文件：往里写任何内容（或者建个空文件）都会被当成一次重启指令，
# 处理完之后会被自动清掉。QQ 那条路不通时用这个。
TRIGGER_FILE = BASE_DIR / "restart.trigger"

TRIGGER_POLL_SECONDS = 10

OPENID_FILE = BASE_DIR / "qq_user_openid.txt"

APPID = os.getenv("QQ_BOT_APPID")
SECRET = os.getenv("QQ_BOT_SECRET")


# 认哪些词算"重启"。
# fir_daemon.py 的停机通知里提示用户回复「重启」，保持一致。
RESTART_KEYWORDS = (
    "重启",
    "启动",
    "连接",
    "restart",
    "start",
)

STATUS_KEYWORDS = (
    "状态",
    "status",
)

# 两次重启之间至少间隔这么久。
# 纯粹是保险：万一手滑连发几条，也不会连着发起好几次 Duo 验证。
MIN_RESTART_INTERVAL_SECONDS = 5 * 60

_last_restart_at = 0.0
_restart_lock = threading.Lock()


def now_text():
    return datetime.now().strftime(
        "%Y-%m-%d %H:%M:%S"
    )


def log(message):
    print(f"[{now_text()}] {message}")
    sys.stdout.flush()


def setup_background_logging():
    """把 stdout/stderr 重定向到 commander.log（给 pythonw.exe 用，没有控制台）。"""

    log_file = open(
        COMMANDER_LOG_FILE,
        "a",
        encoding="utf-8",
        buffering=1,
    )

    sys.stdout = log_file
    sys.stderr = log_file

    return log_file


def quiet_noisy_logging():
    """掐掉 botpy 日志在无控制台环境下产生的噪音。

    用 pythonw.exe 启动时进程没有控制台，botpy 自己那套日志处理器写不出去，
    于是每次心跳 Python 的 logging 都会往 stderr 吐一整段
    "--- Logging error ---" 加堆栈。功能没事，但会把 commander.log 撑爆。

    两道保险：
      1. logging.raiseExceptions = False —— 处理器出错就安静地忽略，
         不再打印堆栈；
      2. 把 botpy 相关 logger 提到 WARNING —— 心跳那类 INFO 记录压根不产生。
    """

    logging.raiseExceptions = False

    for name in (
            "botpy",
            "botpy.client",
            "botpy.gateway",
            "botpy.api",
            "botpy.http",
    ):
        try:
            logging.getLogger(name).setLevel(logging.WARNING)
        except Exception:
            pass


def python_launcher():
    """返回用来启动守护进程的解释器路径，优先用无窗口的 pythonw.exe。"""

    current = Path(sys.executable)

    if current.name.lower() == "python.exe":
        candidate = current.with_name("pythonw.exe")

        if candidate.exists():
            return str(candidate)

    return str(current)


def is_daemon_running():
    """靠 fir_daemon.lock 的文件锁判断守护进程在不在跑。

    做法是"试着加锁"：加得上说明没人占着（守护进程没在跑），
    加上之后立刻解开，不影响别人。加不上就说明守护进程活着。
    """

    try:
        lock_file = open(DAEMON_LOCK_FILE, "a+b")

    except OSError:
        # 锁文件都打不开，保守起见当作"在跑"，免得重复拉起
        return True

    try:
        if lock_file.tell() == 0:
            lock_file.write(b"0")
            lock_file.flush()

        lock_file.seek(0)

        try:
            msvcrt.locking(
                lock_file.fileno(),
                msvcrt.LK_NBLCK,
                1,
            )

        except OSError:
            # 锁不上 -> 守护进程正持有它
            return True

        # 锁上了 -> 没人在跑；马上还回去
        try:
            lock_file.seek(0)

            msvcrt.locking(
                lock_file.fileno(),
                msvcrt.LK_UNLCK,
                1,
            )

        except OSError:
            pass

        return False

    finally:
        try:
            lock_file.close()
        except OSError:
            pass


def acquire_commander_lock():
    """占住遥控器的单实例锁；已经有一个在跑就返回 None。

    锁必须在进程整个生命周期内一直握着，所以返回打开的文件对象，
    调用方要留住这个引用（不能让它被垃圾回收关掉）。
    """

    try:
        lock_file = open(COMMANDER_LOCK_FILE, "a+b")

    except OSError as e:
        log(
            "Could not open commander lock file: "
            f"{type(e).__name__}: {e}"
        )
        return None

    if lock_file.tell() == 0:
        lock_file.write(b"0")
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


def start_daemon():
    """拉起 fir_daemon.py（后台、无窗口、脱离本进程独立存活）。

    返回 (是否已启动, 给用户看的一句话)。
    """

    global _last_restart_at

    with _restart_lock:

        if is_daemon_running():
            return (
                False,
                "Fir Monitor 已经在运行中，这次就不重复启动了。",
            )

        elapsed = time.monotonic() - _last_restart_at

        if _last_restart_at and elapsed < MIN_RESTART_INTERVAL_SECONDS:

            wait = int(
                MIN_RESTART_INTERVAL_SECONDS - elapsed
            )

            return (
                False,
                f"刚刚才启动过一次，请等 {wait} 秒再试"
                "（避免短时间内重复触发 Duo 验证）。",
            )

        try:

            subprocess.Popen(
                [
                    python_launcher(),
                    str(FIR_DAEMON),
                    "--background-log",
                ],
                cwd=str(BASE_DIR),
                creationflags=(
                    subprocess.DETACHED_PROCESS
                    | subprocess.CREATE_NEW_PROCESS_GROUP
                ),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                close_fds=True,
            )

        except Exception as e:

            log(
                "Failed to start daemon: "
                f"{type(e).__name__}: {e}"
            )

            return (
                False,
                f"启动失败：{type(e).__name__}: {e}",
            )

        _last_restart_at = time.monotonic()

        log("Daemon start requested.")

        return (
            True,
            "已经把 Fir Monitor 拉起来了。\n"
            "马上会有一条 Duo 推送发到你的主力手机，"
            "请尽快批准。\n"
            "只推送这一条，没批准的话它会再发消息告诉你，"
            "不会反复骚扰。",
        )


def describe_status():
    if is_daemon_running():
        return "Fir Monitor 正在运行中。"

    return (
        "Fir Monitor 当前没有运行。\n"
        f"回复「{RESTART_KEYWORDS[0]}」可以把它启动起来。"
    )


def handle_command(text):
    """把一句话解析成动作，返回要回复的内容；不认识的指令返回 None。"""

    lowered = text.strip().lower()

    if not lowered:
        return None

    for word in STATUS_KEYWORDS:
        if word in lowered:
            return describe_status()

    for word in RESTART_KEYWORDS:
        if word in lowered:
            started, message = start_daemon()

            log(
                f"Restart command handled "
                f"(started={started})."
            )

            return message

    return None


# =========================================
# 兜底：文件触发
# =========================================

def trigger_file_watcher():
    """后台线程：盯着 restart.trigger，出现就当成一次重启指令。"""

    log(
        "Trigger-file watcher started: "
        f"{TRIGGER_FILE}"
    )

    while True:

        try:

            # botpy 在 run() 里可能会重新配置日志，这里每轮都重新压一次，
            # 成本可以忽略不计
            quiet_noisy_logging()

            if TRIGGER_FILE.exists():

                log("Trigger file detected.")

                try:
                    TRIGGER_FILE.unlink()
                except OSError:
                    pass

                started, message = start_daemon()

                log(
                    f"Trigger file handled "
                    f"(started={started}): {message}"
                )

        except Exception as e:

            log(
                "Trigger watcher error: "
                f"{type(e).__name__}: {e}"
            )

        time.sleep(TRIGGER_POLL_SECONDS)


# =========================================
# QQ 监听
# =========================================

class CommanderClient(botpy.Client):

    async def on_ready(self):
        log(
            "QQ commander is online and listening "
            "for commands."
        )

    async def on_c2c_message_create(self, message):

        try:
            content = (
                getattr(message, "content", "")
                or ""
            ).strip()

            author = getattr(message, "author", None)

            openid = (
                getattr(author, "user_openid", None)
                or getattr(author, "openid", None)
                or DEFAULT_OPENID
            )

            log(f"QQ message received: {content!r}")

            reply = handle_command(content)

            if reply is None:
                reply = (
                    "看不懂这条指令。\n"
                    f"回复「{RESTART_KEYWORDS[0]}」启动 "
                    "Fir Monitor，回复「状态」查看它在不在跑。"
                )

            await self.api.post_c2c_message(
                openid=openid,
                msg_type=0,
                content=reply,
                msg_id=getattr(message, "id", None),
                msg_seq=1,
            )

            log("Reply sent.")

        except Exception as e:
            log(
                "Failed to handle QQ message: "
                f"{type(e).__name__}: {e}"
            )


def main():

    if "--background-log" in sys.argv:
        setup_background_logging()

    quiet_noisy_logging()

    # 必须用一个变量把锁文件留住，否则被回收关闭时锁就没了
    commander_lock = acquire_commander_lock()

    if commander_lock is None:
        log(
            "Another Fir Monitor commander is already "
            "running. Exiting."
        )
        return 10

    log("=" * 50)
    log("Fir Monitor Commander starting")
    log(f"Daemon script : {FIR_DAEMON}")
    log(f"Trigger file  : {TRIGGER_FILE}")
    log(
        "Daemon currently running: "
        f"{is_daemon_running()}"
    )
    log("=" * 50)

    # 文件兜底这条路不依赖 QQ，先开起来
    watcher = threading.Thread(
        target=trigger_file_watcher,
        daemon=True,
    )

    watcher.start()

    if not APPID or not SECRET:
        log(
            "QQ_BOT_APPID / QQ_BOT_SECRET not set. "
            "QQ listening disabled; the trigger file "
            "still works."
        )

        while True:
            time.sleep(3600)

    intents = botpy.Intents(
        public_messages=True
    )

    client = CommanderClient(intents=intents)

    while True:

        try:
            client.run(appid=APPID, secret=SECRET)

        except KeyboardInterrupt:
            log("Commander stopped by user.")
            return 0

        except Exception as e:
            # 掉线就重连，这里不碰 SSH，重试没有任何副作用
            log(
                "QQ client crashed: "
                f"{type(e).__name__}: {e}"
            )

            log("Reconnecting in 60 seconds...")

            time.sleep(60)


DEFAULT_OPENID = (
    OPENID_FILE.read_text(encoding="utf-8").strip()
    if OPENID_FILE.exists()
    else ""
)


if __name__ == "__main__":
    raise SystemExit(main())
