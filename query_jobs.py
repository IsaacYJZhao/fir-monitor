import sqlite3
from pathlib import Path


BASE_DIR = Path(__file__).resolve().parent

DB_PATH = (
    BASE_DIR
    / "fir_monitor.db"
)


conn = sqlite3.connect(DB_PATH)
cursor = conn.cursor()

print("===== Query Mode =====")
print("1. Show all jobs")
print("2. Show unprocessed jobs")
print("3. Search by JobID")
print("4. Search by job name")
print("5. Rank by Best Val Loss")
print("6. Mark a job as processed")
print("7. Mark a job as unprocessed")
print("8. Show latest N completed jobs")

choice = input(
    "Select option [1/2/3/4/5/6/7/8]: "
).strip()

query_params = []
limit_clause = ""

if choice == "2":

    where_clause = "WHERE processed = 0"

elif choice == "3":

    job_id_input = input(
        "Enter JobID: "
    ).strip()

    where_clause = "WHERE job_id = ?"

    query_params.append(
        job_id_input
    )

elif choice == "4":

    job_name_input = input(
        "Enter part of job name: "
    ).strip()

    where_clause = "WHERE job_name LIKE ?"

    query_params.append(
        f"%{job_name_input}%"
    )

elif choice == "5":

    where_clause = (
        "WHERE best_val_loss IS NOT NULL"
    )

elif choice == "8":

    while True:

        n_input = input(
            "How many recent completed jobs? "
        ).strip()

        try:
            recent_n = int(n_input)

            if recent_n < 1:
                raise ValueError

            break

        except ValueError:
            print("Please enter a positive integer.")

    where_clause = (
        "WHERE state = 'COMPLETED'"
    )

    limit_clause = (
        f"LIMIT {recent_n}"
    )

else:

    where_clause = ""

if choice == "6":

    job_id_input = input(
        "Enter JobID to mark as processed: "
    ).strip()

    cursor.execute(
        """
        SELECT job_id, job_name, processed
        FROM jobs
        WHERE job_id = ?
        """,
        (job_id_input,)
    )

    job = cursor.fetchone()

    if job is None:

        print("JobID not found.")

    else:

        print("\n===== Job Found =====")
        print(f"JobID     : {job[0]}")
        print(f"Job Name  : {job[1]}")
        print(f"Processed : {bool(job[2])}")

        confirm = input(
            "Mark this job as processed? [y/N]: "
        ).strip().lower()

        if confirm == "y":

            cursor.execute(
                """
                UPDATE jobs
                SET processed = 1
                WHERE job_id = ?
                """,
                (job_id_input,)
            )

            conn.commit()

            print("Job marked as processed successfully.")

        else:

            print("No changes made.")

    conn.close()

    raise SystemExit(0)

if choice == "7":

    job_id_input = input(
        "Enter JobID to mark as unprocessed: "
    ).strip()

    cursor.execute(
        """
        SELECT job_id, job_name, processed
        FROM jobs
        WHERE job_id = ?
        """,
        (job_id_input,)
    )

    job = cursor.fetchone()

    if job is None:

        print("JobID not found.")

    else:

        print("\n===== Job Found =====")
        print(f"JobID     : {job[0]}")
        print(f"Job Name  : {job[1]}")
        print(f"Processed : {bool(job[2])}")

        confirm = input(
            "Mark this job as unprocessed? [y/N]: "
        ).strip().lower()

        if confirm == "y":

            cursor.execute(
                """
                UPDATE jobs
                SET processed = 0
                WHERE job_id = ?
                """,
                (job_id_input,)
            )

            conn.commit()

            print("Job marked as unprocessed successfully.")

        else:

            print("No changes made.")

    conn.close()

    raise SystemExit(0)

if choice == "5":
    order_clause = "ORDER BY best_val_loss ASC"
else:
    order_clause = "ORDER BY end_time DESC"

query = f"""
SELECT
    job_id,
    job_name,
    state,

    end_time,
    elapsed,

    last_epoch,
    total_epochs,
    final_train_loss,
    final_val_loss,

    best_epoch,
    best_val_loss,

    source_epochs,

    final_pth,
    pth_exists,
    pth_size_bytes,

    training_complete,

    notified,
    processed

FROM jobs

{where_clause}

{order_clause}

{limit_clause}
"""

cursor.execute(
    query,
    query_params
)


rows = cursor.fetchall()

conn.close()


print("=" * 80)
print("Fir Monitor - Training History")
print("=" * 80)

print(f"Total records: {len(rows)}")


for index, row in enumerate(rows, start=1):

    (
        job_id,
        job_name,
        state,

        end_time,
        elapsed,

        last_epoch,
        total_epochs,
        final_train_loss,
        final_val_loss,

        best_epoch,
        best_val_loss,

        source_epochs,

        final_pth,
        pth_exists,
        pth_size_bytes,

        training_complete,

        notified,
        processed,

    ) = row

    print()
    print("-" * 80)
    print(f"[{index}] {job_name}")
    print("-" * 80)

    print(f"Job ID             : {job_id}")
    print(f"State              : {state}")

    print(f"End Time           : {end_time}")
    print(f"Elapsed            : {elapsed}")

    print(
        f"Last Epoch         : "
        f"{last_epoch}/{total_epochs}"
    )

    print(f"Final Train Loss   : {final_train_loss}")
    print(f"Final Val Loss     : {final_val_loss}")

    print(f"Best Epoch         : {best_epoch}")
    print(f"Best Val Loss      : {best_val_loss}")

    print(f"Source Epochs      : {source_epochs}")

    print(f"Training Complete  : {bool(training_complete)}")

    print(f"PTH Exists         : {bool(pth_exists)}")

    if pth_size_bytes:
        size_mb = pth_size_bytes / (1024 * 1024)

        print(
            f"PTH Size           : "
            f"{size_mb:.2f} MB"
        )

    print(f"Final PTH          : {final_pth}")

    print(f"QQ Notified        : {bool(notified)}")
    print(f"Processed          : {bool(processed)}")


print()
print("=" * 80)