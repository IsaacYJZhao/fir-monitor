import re
import shlex
import sqlite3
from datetime import datetime, timedelta
from pathlib import Path
import os


BASE_DIR = Path(__file__).resolve().parent

DB_PATH = (
    BASE_DIR
    / "fir_monitor.db"
)


def run_monitor_cycle(transport):
    """
    Run one Fir / Slurm monitoring cycle using
    an already-authenticated Paramiko Transport.

    Important:
    - Does NOT create the SSH connection.
    - Does NOT perform Duo authentication.
    - Does NOT close the persistent SSH transport.
    - May read Slurm/log/PTH information.
    - May update the local SQLite database.
    """
    username = os.environ.get("FIR_USERNAME")

    if not username:
        raise RuntimeError(
            "FIR_USERNAME environment variable is not set."
        )

    username_q = shlex.quote(username)
    scratch_dir_q = shlex.quote(
        f"/scratch/{username}"
    )

    channel = transport.open_session()

    sacct_start_date = (
            datetime.now() - timedelta(days=30)
    ).strftime("%Y-%m-%d")

    channel.exec_command(
        f"sacct -u {username_q} -S {sacct_start_date} -X -n -P "
        "--format=JobIDRaw,JobName,State,Submit,Start,End,Elapsed,ExitCode "
    )

    stdout = channel.makefile("r")
    stderr = channel.makefile_stderr("r")

    output = stdout.read().decode("utf-8", errors="replace")
    error = stderr.read().decode("utf-8", errors="replace")

    channel.close()

    print("===== Parsed Slurm Jobs =====")

    jobs = []

    for line in output.splitlines():
        line = line.strip()

        if not line:
            continue

        parts = line.split("|")

        if len(parts) != 8:
            print(f"Skipping unexpected line: {line}")
            continue

        job = {
            "job_id": parts[0],
            "job_name": parts[1],
            "state": parts[2],
            "submit_time": parts[3],
            "start_time": parts[4],
            "end_time": parts[5],
            "elapsed": parts[6],
            "exit_code": parts[7],
        }

        jobs.append(job)

    state_groups = {
        "RUNNING": [],
        "PENDING": [],
        "COMPLETED": [],
        "FAILED": [],
        "CANCELLED": [],
        "OTHER": [],
    }

    for job in jobs:
        state = job["state"].upper()

        # Slurm 有时会返回 CANCELLED+ 之类的状态
        if state.startswith("CANCELLED"):
            state_groups["CANCELLED"].append(job)

        elif state == "RUNNING":
            state_groups["RUNNING"].append(job)

        elif state == "PENDING":
            state_groups["PENDING"].append(job)

        elif state == "COMPLETED":
            state_groups["COMPLETED"].append(job)

        elif state == "FAILED":
            state_groups["FAILED"].append(job)

        else:
            state_groups["OTHER"].append(job)

    print("\n===== Job State Summary =====")

    for state_name, state_jobs in state_groups.items():
        print(f"{state_name}: {len(state_jobs)}")

    print("\n===== Job Details =====")

    for state_name, state_jobs in state_groups.items():

        if not state_jobs:
            continue

        print(f"\n[{state_name}]")

        for job in state_jobs:
            print(
                f"{job['job_id']} | "
                f"{job['job_name']} | "
                f"Elapsed={job['elapsed']} | "
                f"Exit={job['exit_code']}"
            )

    print(f"\nTotal jobs parsed: {len(jobs)}")

    completed_jobs = state_groups["COMPLETED"]

    print("\n===== All Completed Jobs =====")

    for index, job in enumerate(completed_jobs, start=1):
        print(
            f"{index:02d}. "
            f"JobID={job['job_id']} | "
            f"Name={job['job_name']} | "
            f"End={job['end_time']} | "
            f"Exit={job['exit_code']}"
        )

    print(f"Completed jobs available: {len(completed_jobs)}")

    # =========================================
    # Find completed jobs not yet in database
    # =========================================

    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

    cursor.execute(
        """
        SELECT job_id
        FROM jobs
        """
    )

    known_job_ids = {
        row[0]
        for row in cursor.fetchall()
    }

    conn.close()

    new_completed_jobs = [
        job
        for job in completed_jobs
        if job["job_id"] not in known_job_ids
    ]

    print("\n===== New Completed Jobs =====")

    for index, job in enumerate(new_completed_jobs, start=1):
        print(
            f"{index:02d}. "
            f"JobID={job['job_id']} | "
            f"Name={job['job_name']} | "
            f"End={job['end_time']}"
        )

    print(f"New completed jobs: {len(new_completed_jobs)}")
    print(f"Already recorded : {len(completed_jobs) - len(new_completed_jobs)}")

    # =========================================
    # Process all NEW completed jobs
    # =========================================

    print("\n===== Processing New Completed Jobs =====")

    processed_count = 0
    failed_count = 0

    for index, job in enumerate(new_completed_jobs, start=1):

        job_id = job["job_id"]
        job_name = job["job_name"]

        print("\n" + "=" * 70)
        print(
            f"[{index}/{len(new_completed_jobs)}] "
            f"Processing JobID={job_id} | Name={job_name}"
        )

        try:
            # -------------------------------------------------
            # 1. Find Slurm .out file
            # -------------------------------------------------
            log_channel = transport.open_session()

            log_command = (
                f"find {scratch_dir_q} -maxdepth 1 -type f "
                f'-name "*-{job_id}.out" -print -quit'
            )

            log_channel.exec_command(log_command)

            log_stdout = log_channel.makefile("r")
            log_stderr = log_channel.makefile_stderr("r")

            log_path = log_stdout.read().decode(
                "utf-8", errors="replace"
            ).strip()

            log_error = log_stderr.read().decode(
                "utf-8", errors="replace"
            ).strip()

            log_channel.close()

            if not log_path:
                print("  [FAILED] Log file not found.")
                if log_error:
                    print(f"  Log error: {log_error}")

                failed_count += 1
                continue

            print(f"  Log: {log_path}")

            # -------------------------------------------------
            # 2. Read useful training lines
            # -------------------------------------------------
            detail_channel = transport.open_session()

            detail_command = (
                f"grep -E "
                f"'==> Epoch|\\[VAL\\]|\\[BEST\\]|\\[EARLY STOP\\]|"
                f"\\[EarlyStop\\]|\\[FINAL\\]|Extra save at epoch|"
                f"Training complete' "
                f"{shlex.quote(log_path)}"
            )

            detail_channel.exec_command(detail_command)

            detail_stdout = detail_channel.makefile("r")
            detail_stderr = detail_channel.makefile_stderr("r")

            detail_output = detail_stdout.read().decode(
                "utf-8", errors="replace"
            ).strip()

            detail_error = detail_stderr.read().decode(
                "utf-8", errors="replace"
            ).strip()

            detail_channel.close()

            if not detail_output:
                print("  [FAILED] Training summary not found.")

                if detail_error:
                    print(f"  Log read error: {detail_error}")

                failed_count += 1
                continue

            # -------------------------------------------------
            # 3. Last epoch + final train/val loss
            # -------------------------------------------------
            # New log format:
            # ==> Epoch 74/80 done. Train Loss: ... | Val Loss: ...
            epoch_matches = re.findall(
                r"==>\s*Epoch\s+(\d+)/(\d+)\s+done\.\s+"
                r"Train Loss:\s*([0-9.eE+-]+)\s*\|\s*"
                r"Val Loss:\s*([0-9.eE+-]+)",
                detail_output
            )

            # Alternate log format:
            # ==> Epoch 80/80 done | Train Avg Loss: 0.00189 | ...
            # [VAL] Avg Loss: 0.002024 | ...
            alternate_epoch_matches = re.findall(
                r"==>\s*Epoch\s+(\d+)/(\d+)\s+done\s*\|\s*"
                r"Train Avg Loss:\s*([0-9.eE+-]+)",
                detail_output
            )

            alternate_val_matches = re.findall(
                r"\[VAL\]\s*Avg Loss:\s*([0-9.eE+-]+)",
                detail_output
            )

            # Legacy log format:
            # ==> Epoch 80/80 done. Avg Loss: 0.00045 | Time: ...
            legacy_epoch_matches = re.findall(
                r"==>\s*Epoch\s+(\d+)/(\d+)\s+done\.\s+"
                r"Avg Loss:\s*([0-9.eE+-]+)",
                detail_output
            )

            if epoch_matches:

                (
                    last_epoch,
                    total_epochs,
                    train_loss,
                    val_loss,
                ) = epoch_matches[-1]

            elif alternate_epoch_matches:

                (
                    last_epoch,
                    total_epochs,
                    train_loss,
                ) = alternate_epoch_matches[-1]

                if alternate_val_matches:
                    val_loss = alternate_val_matches[-1]
                else:
                    val_loss = None

                print("  [INFO] Alternate training log format detected.")

            elif legacy_epoch_matches:

                (
                    last_epoch,
                    total_epochs,
                    train_loss,
                ) = legacy_epoch_matches[-1]

                val_loss = None

                print("  [INFO] Legacy training log format detected.")

            else:

                print("  [FAILED] Epoch/Loss information not found.")
                failed_count += 1
                continue

            # -------------------------------------------------
            # 4. Best epoch + best validation loss
            # -------------------------------------------------
            best_epoch = None
            best_val_loss = None
            last_completed_epoch = int(last_epoch)

            early_match = re.search(
                r"\[EARLY STOP\]\s*"
                r"best_epoch=(\d+),\s*"
                r"best_val_loss=([0-9.eE+-]+),\s*"
                r"last_completed_epoch=(\d+)",
                detail_output
            )

            alternate_early_match = re.search(
                r"\[EarlyStop\].*?"
                r"best_epoch=(\d+)\s*\|\s*"
                r"best_val_loss=([0-9.eE+-]+)",
                detail_output
            )

            if early_match:

                best_epoch = int(early_match.group(1))
                best_val_loss = float(early_match.group(2))
                last_completed_epoch = int(early_match.group(3))

            elif alternate_early_match:

                best_epoch = int(
                    alternate_early_match.group(1)
                )

                best_val_loss = float(
                    alternate_early_match.group(2)
                )

                # This alternate format does not explicitly
                # store last_completed_epoch.
                # Keep the value initialized from last_epoch.
                print(
                    "  [INFO] Alternate EarlyStop format detected."
                )

            else:

                best_matches = re.findall(
                    r"\[BEST\]\s*"
                    r"epoch=(\d+)\s+"
                    r"val_loss=([0-9.eE+-]+)",
                    detail_output
                )

                if best_matches:
                    best_epoch = int(best_matches[-1][0])
                    best_val_loss = float(best_matches[-1][1])

            # -------------------------------------------------
            # 5. Final PTH
            # -------------------------------------------------
            # New log format
            # New log format
            pth_match = re.search(
                r"\[FINAL\]\s*"
                r"saved early-stop local-avg model:\s*(.+?\.pth)",
                detail_output
            )

            # Alternate log format:
            # [FINAL] ... | saved averaged model: /scratch/...pth
            alternate_pth_match = re.search(
                r"\[FINAL\].*?"
                r"saved averaged model:\s*(.+?\.pth)",
                detail_output
            )

            if pth_match:

                final_pth = pth_match.group(1).strip()

            elif alternate_pth_match:

                final_pth = (
                    alternate_pth_match.group(1).strip()
                )

                print(
                    "  [INFO] Alternate FINAL PTH format detected."
                )

            else:

                # Legacy log format:
                # [INFO] Extra save at epoch 80 => /scratch/...pth
                legacy_pth_matches = re.findall(
                    r"Extra save at epoch\s+\d+\s*(?:->|=>)\s*(.+?\.pth)",
                    detail_output
                )

                if legacy_pth_matches:

                    final_pth = legacy_pth_matches[-1].strip()

                    print(
                        "  [INFO] Legacy PTH path detected."
                    )

                else:

                    print(
                        "  [FAILED] Final PTH path not found."
                    )

                    failed_count += 1
                    continue

            # -------------------------------------------------
            # 6. Source epochs
            # -------------------------------------------------
            source_epochs = None

            source_match = re.search(
                r"\[FINAL\]\s*"
                r"best_epoch=(\d+),\s*"
                r"source_epochs=\[([^\]]*)\]",
                detail_output
            )

            alternate_source_match = re.search(
                r"\[FINAL\].*?"
                r"best_epoch=(\d+)\s*\|\s*"
                r"source raw epochs=\[([^\]]*)\]",
                detail_output
            )

            if source_match:

                source_epochs = (
                        "[" + source_match.group(2).strip() + "]"
                )

                if best_epoch is None:
                    best_epoch = int(source_match.group(1))

            elif alternate_source_match:

                source_epochs = (
                        "["
                        + alternate_source_match.group(2).strip()
                        + "]"
                )

                if best_epoch is None:
                    best_epoch = int(
                        alternate_source_match.group(1)
                    )

                print(
                    "  [INFO] Alternate source epochs format detected."
                )

            # -------------------------------------------------
            # 7. Completion marker
            # -------------------------------------------------
            training_complete = (
                    "Training complete." in detail_output
            )

            # -------------------------------------------------
            # 8. Check PTH metadata
            # -------------------------------------------------
            pth_exists = 0
            pth_size_bytes = None
            pth_modified = None

            pth_channel = transport.open_session()

            quoted_pth = shlex.quote(final_pth)

            pth_command = (
                f"if [ -f {quoted_pth} ]; then "
                f"stat -c '%s|%y' {quoted_pth}; "
                f"else echo '__NOT_FOUND__'; fi"
            )

            pth_channel.exec_command(pth_command)

            pth_stdout = pth_channel.makefile("r")
            pth_stderr = pth_channel.makefile_stderr("r")

            pth_output = pth_stdout.read().decode(
                "utf-8", errors="replace"
            ).strip()

            pth_error = pth_stderr.read().decode(
                "utf-8", errors="replace"
            ).strip()

            pth_channel.close()

            if "|" in pth_output:
                size_text, modified_time = pth_output.split("|", 1)

                pth_exists = 1
                pth_size_bytes = int(size_text)
                pth_modified = modified_time

            # -------------------------------------------------
            # 9. Print parsed result
            # -------------------------------------------------
            print(f"  Last Epoch       : {last_epoch}/{total_epochs}")
            print(f"  Final Train Loss : {train_loss}")
            print(f"  Final Val Loss   : {val_loss}")
            print(f"  Best Epoch       : {best_epoch}")
            print(f"  Best Val Loss    : {best_val_loss}")
            print(f"  Source Epochs    : {source_epochs}")
            print(f"  Training Complete: {training_complete}")
            print(f"  Final PTH        : {final_pth}")
            print(f"  PTH Exists       : {bool(pth_exists)}")

            if pth_size_bytes is not None:
                print(
                    f"  PTH Size         : "
                    f"{pth_size_bytes / (1024 * 1024):.2f} MB"
                )

            if pth_modified:
                print(f"  PTH Modified     : {pth_modified}")

            if pth_error:
                print(f"  PTH warning      : {pth_error}")

            # -------------------------------------------------
            # 10. Save to SQLite
            # -------------------------------------------------
            now = datetime.now().isoformat(timespec="seconds")

            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()

            cursor.execute(
                """
                INSERT INTO jobs (
                    job_id,
                    job_name,
                    state,

                    submit_time,
                    start_time,
                    end_time,
                    elapsed,
                    exit_code,

                    log_path,

                    last_epoch,
                    total_epochs,
                    final_train_loss,
                    final_val_loss,

                    best_epoch,
                    best_val_loss,
                    last_completed_epoch,
                    source_epochs,

                    final_pth,
                    pth_exists,
                    pth_size_bytes,
                    pth_modified,

                    training_complete,

                    first_seen,
                    last_checked
                )
                VALUES (
                    ?, ?, ?,
                    ?, ?, ?, ?, ?,
                    ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?, ?, ?, ?,
                    ?,
                    ?, ?
                )

                ON CONFLICT(job_id) DO UPDATE SET
                    job_name=excluded.job_name,
                    state=excluded.state,

                    submit_time=excluded.submit_time,
                    start_time=excluded.start_time,
                    end_time=excluded.end_time,
                    elapsed=excluded.elapsed,
                    exit_code=excluded.exit_code,

                    log_path=excluded.log_path,

                    last_epoch=excluded.last_epoch,
                    total_epochs=excluded.total_epochs,
                    final_train_loss=excluded.final_train_loss,
                    final_val_loss=excluded.final_val_loss,

                    best_epoch=excluded.best_epoch,
                    best_val_loss=excluded.best_val_loss,
                    last_completed_epoch=excluded.last_completed_epoch,
                    source_epochs=excluded.source_epochs,

                    final_pth=excluded.final_pth,
                    pth_exists=excluded.pth_exists,
                    pth_size_bytes=excluded.pth_size_bytes,
                    pth_modified=excluded.pth_modified,

                    training_complete=excluded.training_complete,
                    last_checked=excluded.last_checked
                """,
                (
                    job_id,
                    job_name,
                    job["state"],

                    job["submit_time"],
                    job["start_time"],
                    job["end_time"],
                    job["elapsed"],
                    job["exit_code"],

                    log_path,

                    int(last_epoch),
                    int(total_epochs),
                    float(train_loss) if train_loss is not None else None,
                    float(val_loss) if val_loss is not None else None,

                    best_epoch,
                    best_val_loss,
                    last_completed_epoch,
                    source_epochs,

                    final_pth,
                    pth_exists,
                    pth_size_bytes,
                    pth_modified,

                    1 if training_complete else 0,

                    now,
                    now,
                ),
            )

            conn.commit()
            conn.close()

            processed_count += 1

            print("  [SAVED] Database record created.")

        except Exception as e:
            failed_count += 1
            print(f"  [FAILED] {type(e).__name__}: {e}")

    print("\n===== Batch Processing Summary =====")
    print(f"New completed jobs : {len(new_completed_jobs)}")
    print(f"Successfully saved : {processed_count}")
    print(f"Failed / retry     : {failed_count}")


    return True
