"""
qq_send.py

通用的一次性 QQ 发送器：把命令行传进来的文字原样发给 qq_user_openid.txt
里记录的那个用户，发完就退出。

跟 qq_notify.py / qq_connection_lost_notify.py 的区别：
  - qq_notify.py           固定发"任务完成"汇总，自己查数据库、自己判阈值
  - qq_connection_lost_notify.py  固定发"SSH 断开"那一条写死的文案
  - qq_send.py（本文件）   不查任何东西、不判断任何条件，你给什么就发什么，
                           给 fir_daemon.py 发各种临时通知用（比如"Duo 没人
                           批准，守护进程已停机"）。

用法：
    python qq_send.py "要发送的文字"

退出码：0 = 发送成功，1 = 发送失败，2 = 参数不对。
"""

import os
import sys
from pathlib import Path

import botpy


BASE_DIR = Path(__file__).resolve().parent

OPENID_FILE = (
    BASE_DIR
    / "qq_user_openid.txt"
)

APPID = os.getenv("QQ_BOT_APPID")
SECRET = os.getenv("QQ_BOT_SECRET")


MESSAGE = " ".join(sys.argv[1:]).strip()

if not MESSAGE:
    print(
        "Usage: python qq_send.py \"message text\""
    )
    raise SystemExit(2)

if not APPID:
    raise RuntimeError(
        "QQ_BOT_APPID is not available."
    )

if not SECRET:
    raise RuntimeError(
        "QQ_BOT_SECRET is not available."
    )

if not OPENID_FILE.exists():
    raise RuntimeError(
        f"QQ OpenID file not found: "
        f"{OPENID_FILE}"
    )


USER_OPENID = OPENID_FILE.read_text(
    encoding="utf-8"
).strip()


class SendClient(botpy.Client):

    async def on_ready(self):

        print("Sending QQ message...")

        try:

            await self.api.post_c2c_message(
                openid=USER_OPENID,
                msg_type=0,
                content=MESSAGE,
                msg_seq=1,
            )

            print(
                "QQ message sent successfully."
            )

            sys.stdout.flush()
            sys.stderr.flush()

            # 一次性小工具，发完立刻退出，不用等 botpy
            # 那个常驻的 websocket 循环慢慢收尾。
            os._exit(0)

        except Exception as e:

            print(
                "QQ message failed: "
                f"{type(e).__name__}: {e}"
            )

            sys.stdout.flush()
            sys.stderr.flush()

            os._exit(1)


intents = botpy.Intents(
    public_messages=True
)

client = SendClient(
    intents=intents
)

client.run(
    appid=APPID,
    secret=SECRET
)
