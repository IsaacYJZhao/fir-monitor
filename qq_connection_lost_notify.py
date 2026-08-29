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


MESSAGE = (
    "Fir Monitor：SSH 长连接已断开\n\n"
    "Fir Monitor 检测到与 Fir 的持续 SSH "
    "连接已经失效。\n\n"
    "训练任务记录没有被修改。\n"
    "系统之后将尝试重新连接 Fir；"
    "届时如果收到 Duo Push，请批准验证。"
)


class ConnectionLostNotifyClient(
    botpy.Client
):

    async def on_ready(self):

        print(
            "Sending SSH connection "
            "lost notification..."
        )

        try:

            await self.api.post_c2c_message(
                openid=USER_OPENID,
                msg_type=0,
                content=MESSAGE,
                msg_seq=1,
            )

            print(
                "SSH connection lost QQ "
                "notification sent successfully."
            )

            sys.stdout.flush()
            sys.stderr.flush()

            # This is a one-shot helper process.
            # Exit immediately after sending.
            os._exit(0)

        except Exception as e:

            print(
                "QQ notification failed: "
                f"{type(e).__name__}: {e}"
            )

            sys.stdout.flush()
            sys.stderr.flush()

            os._exit(1)


intents = botpy.Intents(
    public_messages=True
)

client = ConnectionLostNotifyClient(
    intents=intents
)

client.run(
    appid=APPID,
    secret=SECRET
)