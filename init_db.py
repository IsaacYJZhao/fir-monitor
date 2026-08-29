import sqlite3
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

DB_PATH = (
    BASE_DIR
    / "fir_monitor.db"
)

conn = sqlite3.connect(DB_PATH)
cursor = conn.cursor()

cursor.execute("""
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    job_name TEXT,
    state TEXT,

    submit_time TEXT,
    start_time TEXT,
    end_time TEXT,
    elapsed TEXT,
    exit_code TEXT,

    log_path TEXT,

    last_epoch INTEGER,
    total_epochs INTEGER,
    final_train_loss REAL,
    final_val_loss REAL,

    best_epoch INTEGER,
    best_val_loss REAL,
    last_completed_epoch INTEGER,
    source_epochs TEXT,

    final_pth TEXT,
    pth_exists INTEGER,
    pth_size_bytes INTEGER,
    pth_modified TEXT,

    training_complete INTEGER,

    first_seen TEXT,
    last_checked TEXT,

    notified INTEGER DEFAULT 0,
    processed INTEGER DEFAULT 0
)
""")

conn.commit()
conn.close()

print(f"Database created successfully:")
print(DB_PATH)