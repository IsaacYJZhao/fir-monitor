import os
import sys
import sqlite3
from pathlib import Path

import botpy


BASE_DIR = Path(__file__).resolve().parent

DB_PATH = (
    BASE_DIR
    / "fir_monitor.db"
)

OPENID_FILE = (
    BASE_DIR
    / "qq_user_openid.txt"
)

NOTIFY_THRESHOLD = 3

APPID = os.getenv("QQ_BOT_APPID")
SECRET = os.getenv("QQ_BOT_SECRET")


if not APPID:
    raise RuntimeError("QQ_BOT_APPID is not available.")

if not SECRET:
    raise RuntimeError("QQ_BOT_SECRET is not available.")

if not OPENID_FILE.exists():
    raise RuntimeError(
        f"QQ OpenID file not found: {OPENID_FILE}"
    )


USER_OPENID = OPENID_FILE.read_text(
    encoding="utf-8"
).strip()


# =========================================
# Read unnotified completed jobs
# =========================================

conn = sqlite3.connect(DB_PATH)
cursor = conn.cursor()

cursor.execute(
    """
    SELECT
        job_id,
        job_name,
        end_time,
        final_val_loss,
        best_epoch,
        best_val_loss
    FROM jobs
    WHERE state = 'COMPLETED'
      AND notified = 0
    ORDER BY end_time ASC
    """
)

jobs = cursor.fetchall()

conn.close()


print("===== QQ Notification =====")
print(f"Threshold            : {NOTIFY_THRESHOLD}")
print(f"Unnotified completed : {len(jobs)}")


if len(jobs) < NOTIFY_THRESHOLD:
    print("Notification required : NO")
    raise SystemExit(0)


print("Notification required : YES")


# =========================================
# Build QQ message
# =========================================

lines = [
    "Fir Monitor：训练任务提醒",
    "",
    f"目前已有 {len(jobs)} 个任务完成，可以开始处理工作。",
    "",
]

for index, job in enumerate(jobs, start=1):
    (
        job_id,
        job_name,
        end_time,
        final_val_loss,
        best_epoch,
        best_val_loss,
    ) = job

    best_epoch_text = (
        str(best_epoch)
        if best_epoch is not None
        else "N/A"
    )

    best_val_loss_text = (
        f"{best_val_loss:.6f}"
        if best_val_loss is not None
        else "N/A"
    )

    lines.append(
        f"{index}. {job_name}"
        f" | BestEpoch={best_epoch_text}"
        f" | BestValLoss={best_val_loss_text}"
    )

lines.extend(
    [
        "",
        "详细 LOSS、模型路径及任务记录"
        "已保存至本地 Fir Monitor 数据库。"
    ]
)

MESSAGE = "\n".join(lines)


print("\n===== Message Preview =====")
print(MESSAGE)


# =========================================
# QQ Bot
# =========================================

class NotifyClient(botpy.Client):

    async def on_ready(self):
        print("\nSending QQ notification...")

        try:
            await self.api.post_c2c_message(
                openid=USER_OPENID,
                msg_type=0,
                content=MESSAGE,
                msg_seq=1,
            )

            print(
                "QQ notification sent successfully."
            )

            # =========================================
            # Mark jobs as notified ONLY after
            # QQ API succeeds
            # =========================================

            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()

            job_ids = [
                job[0]
                for job in jobs
            ]

            cursor.executemany(
                """
                UPDATE jobs
                SET notified = 1
                WHERE job_id = ?
                """,
                [
                    (job_id,)
                    for job_id in job_ids
                ],
            )

            conn.commit()
            conn.close()

            print(
                f"Database updated: "
                f"{len(job_ids)} job(s) marked notified."
            )

            # Make sure all output is written
            # before this one-shot process exits.
            sys.stdout.flush()
            sys.stderr.flush()

            os._exit(0)

        except Exception as e:

            print(
                "\n===== Notification Failed ====="
            )

            print(
                f"{type(e).__name__}: {e}"
            )

            print(
                "Database NOT modified. "
                "These jobs remain unnotified."
            )

            sys.stdout.flush()
            sys.stderr.flush()

            os._exit(1)

intents = botpy.Intents(
    public_messages=True
)

client = NotifyClient(
    intents=intents
)

client.run(
    appid=APPID,
    secret=SECRET
)