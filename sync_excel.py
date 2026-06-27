import pandas as pd
import mysql.connector
import os
import time
import config
from watchdog.observers import Observer
from watchdog.events import FileSystemEventHandler

# ── DB connection ─────────────────────────────────────────────────────────────
def get_connection():
    return mysql.connector.connect(
        host     = config.MYSQL_HOST,
        user     = config.MYSQL_USER,
        password = config.MYSQL_PASSWORD,
        database = config.MYSQL_DB
    )


# ── Sync problems Excel file ──────────────────────────────────────────────────
def sync_problems(filepath):
    filename = os.path.basename(filepath)
    print(f"\n[SYNC] Problems file: {filename}")

    try:
        df = pd.read_excel(filepath)
    except Exception as e:
        print(f"  [ERROR] Could not read file: {e}")
        return

    required = {"title", "topic", "difficulty",
                "problem_statement", "explanation",
                "input_format", "output_format"}
    missing = required - set(df.columns)
    if missing:
        print(f"  [ERROR] Missing columns: {missing}")
        return

    valid_difficulties = {"Easy", "Medium", "Hard"}

    try:
        conn = get_connection()
        cur  = conn.cursor()

        inserted = 0
        updated  = 0
        skipped  = 0

        for _, row in df.iterrows():
            try:
                title             = str(row["title"]).strip()
                topic             = str(row["topic"]).strip()
                difficulty        = str(row["difficulty"]).strip().capitalize()
                problem_statement = str(row["problem_statement"]).strip()
                explanation       = str(row["explanation"]).strip()
                input_format      = str(row["input_format"]).strip()
                output_format     = str(row["output_format"]).strip()
                

                # Skip empty rows
                if not title or title == "nan":
                    skipped += 1
                    continue

                # Validate difficulty
                if difficulty not in valid_difficulties:
                    print(f"  [SKIP] Invalid difficulty '{difficulty}' for: {title}")
                    skipped += 1
                    continue

                cur.execute("SELECT id FROM problems WHERE title=%s", (title,))
                existing = cur.fetchone()

                if existing:
                    cur.execute(
                        """
                        UPDATE problems
                        SET topic=%s, difficulty=%s, problem_statement=%s,
                            explanation=%s, input_format=%s,
                            output_format=%s
                        WHERE id=%s
                        """,
                        (topic, difficulty, problem_statement, explanation,
                         input_format, output_format, existing[0])
                    )
                    updated += 1
                else:
                    cur.execute(
                        """
                        INSERT INTO problems
                            (title, topic, difficulty, problem_statement,
                             explanation, input_format, output_format)
                        VALUES (%s, %s, %s, %s, %s, %s, %s)
                        """,
                        (title, topic, difficulty, problem_statement,
                         explanation, input_format, output_format)
                    )
                    inserted += 1

            except Exception as e:
                print(f"  [SKIP] Row error: {e}")
                skipped += 1

        conn.commit()
        cur.close()
        conn.close()
        print(f"  [DONE] {filename}: {inserted} inserted, {updated} updated, {skipped} skipped")

    except Exception as e:
        print(f"  [ERROR] DB error: {e}")


# ── Sync test cases Excel file ────────────────────────────────────────────────
def sync_test_cases(filepath):
    filename = os.path.basename(filepath)
    print(f"\n[SYNC] Test cases file: {filename}")

    try:
        df = pd.read_excel(filepath)
    except Exception as e:
        print(f"  [ERROR] Could not read file: {e}")
        return

    required = {"Problem Title", "input_data", "expected_output",
                "is_sample", "is_hidden"}
    missing = required - set(df.columns)
    if missing:
        print(f"  [ERROR] Missing columns: {missing}")
        return

    try:
        conn = get_connection()
        cur  = conn.cursor()

        # ── Build title → real DB id map ─────────────────────────────────────
        titles = df["Problem Title"].dropna().unique().tolist()
        title_to_db_id = {}
        for title in titles:
            cur.execute(
                "SELECT id FROM problems WHERE title=%s",
                (str(title).strip(),)
            )
            row = cur.fetchone()
            if row:
                title_to_db_id[str(title).strip()] = row[0]
            else:
                print(f"  [WARN] Problem not found in DB: '{title}' — skipping its test cases")

        print(f"  [INFO] Mapped {len(title_to_db_id)} / {len(titles)} problems by title")

        # ── Delete existing test cases for these problems before re-inserting ─
        # This prevents duplicates and stale data completely
        for title, db_id in title_to_db_id.items():
            cur.execute(
                "DELETE FROM test_cases WHERE problem_id=%s",
                (db_id,)
            )

        conn.commit()
        print(f"  [INFO] Cleared old test cases for {len(title_to_db_id)} problems")

        inserted = 0
        skipped  = 0

        # ── Track counts per problem to enforce 3 visible + 2 hidden ─────────
        problem_counts = {}   # db_id → {"sample": 0, "hidden": 0}

        for _, row in df.iterrows():
            try:
                title_raw       = str(row["Problem Title"]).strip()
                input_data      = str(row["input_data"]).strip()
                expected_output = str(row["expected_output"]).strip()
                is_sample       = int(row["is_sample"])
                is_hidden       = int(row["is_hidden"])

                # Skip empty rows
                if not input_data or input_data == "nan":
                    skipped += 1
                    continue

                # Skip if problem not mapped
                if title_raw not in title_to_db_id:
                    skipped += 1
                    continue

                real_problem_id = title_to_db_id[title_raw]

                # Initialise counter
                if real_problem_id not in problem_counts:
                    problem_counts[real_problem_id] = {"sample": 0, "hidden": 0}

                # Enforce 3 visible + 2 hidden max per problem
                if is_sample == 1 and is_hidden == 0:
                    if problem_counts[real_problem_id]["sample"] >= 3:
                        print(f"  [SKIP] {title_raw}: already has 3 visible cases")
                        skipped += 1
                        continue
                    problem_counts[real_problem_id]["sample"] += 1

                elif is_hidden == 1 and is_sample == 0:
                    if problem_counts[real_problem_id]["hidden"] >= 2:
                        print(f"  [SKIP] {title_raw}: already has 2 hidden cases")
                        skipped += 1
                        continue
                    problem_counts[real_problem_id]["hidden"] += 1

                else:
                    # Invalid combination — fix it automatically
                    print(f"  [WARN] {title_raw}: invalid is_sample={is_sample} "
                          f"is_hidden={is_hidden} — auto-fixing")
                    if problem_counts[real_problem_id]["sample"] < 3:
                        is_sample = 1
                        is_hidden = 0
                        problem_counts[real_problem_id]["sample"] += 1
                    elif problem_counts[real_problem_id]["hidden"] < 2:
                        is_sample = 0
                        is_hidden = 1
                        problem_counts[real_problem_id]["hidden"] += 1
                    else:
                        skipped += 1
                        continue

                cur.execute(
                    """
                    INSERT INTO test_cases
                        (problem_id, input_data, expected_output,
                         is_sample, is_hidden)
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (real_problem_id, input_data,
                     expected_output, is_sample, is_hidden)
                )
                inserted += 1

            except Exception as e:
                print(f"  [SKIP] Row error: {e}")
                skipped += 1

        conn.commit()

        # ── Print per-problem summary ─────────────────────────────────────────
        print(f"\n  Per-problem breakdown:")
        for title, db_id in title_to_db_id.items():
            counts = problem_counts.get(db_id, {"sample": 0, "hidden": 0})
            sample_ok = "✓" if counts["sample"] == 3 else f"✗ ({counts['sample']}/3)"
            hidden_ok = "✓" if counts["hidden"] == 2 else f"✗ ({counts['hidden']}/2)"
            print(f"    [{db_id:3}] {title[:35]:<35} "
                  f"visible:{sample_ok}  hidden:{hidden_ok}")

        cur.close()
        conn.close()
        print(f"\n  [DONE] {filename}: {inserted} inserted, {skipped} skipped")

    except Exception as e:
        print(f"  [ERROR] DB error: {e}")


# ── Route file to correct sync function ───────────────────────────────────────
def sync_file(filepath):
    name = os.path.basename(filepath).lower()
    if name in ["arrays.xlsx", "strings.xlsx", "stack.xlsx", "tree.xlsx"]:
        sync_problems(filepath)
    else:
        sync_test_cases(filepath)


# ── File watcher ──────────────────────────────────────────────────────────────
class ExcelHandler(FileSystemEventHandler):
    def __init__(self, watched_files):
        self.watched_files = [os.path.abspath(f) for f in watched_files]
        self.last_synced   = {}

    def on_modified(self, event):
        self._handle(event.src_path)

    def on_created(self, event):
        self._handle(event.src_path)

    def _handle(self, path):
        abs_path = os.path.abspath(path)
        if abs_path not in self.watched_files:
            return
        if not abs_path.endswith(".xlsx"):
            return

        now = time.time()
        if abs_path in self.last_synced:
            if now - self.last_synced[abs_path] < 2:
                return

        self.last_synced[abs_path] = now
        time.sleep(0.5)
        sync_file(abs_path)


# ── File lists ────────────────────────────────────────────────────────────────
PROBLEMS_FILES = [
    "data/arrays.xlsx",
    "data/strings.xlsx",
    "data/stack.xlsx",
    "data/tree.xlsx",
]

TEST_CASE_FILES = [
    "data/arrays_test_cases.xlsx",
    "data/strings_test_cases.xlsx",
    "data/stack_test_cases.xlsx",
    "data/tree_test_cases.xlsx",
]

ALL_FILES = PROBLEMS_FILES + TEST_CASE_FILES


# ── Main ──────────────────────────────────────────────────────────────────────
if __name__ == "__main__":
    print("=" * 55)
    print("   Excel → MySQL Live Sync")
    print("=" * 55)

    print("\n[STARTUP] Syncing problem files...")
    for f in PROBLEMS_FILES:
        if os.path.exists(f):
            sync_problems(f)
        else:
            print(f"  [WARN] Not found, skipping: {f}")

    print("\n[STARTUP] Syncing test case files...")
    for f in TEST_CASE_FILES:
        if os.path.exists(f):
            sync_test_cases(f)
        else:
            print(f"  [WARN] Not found, skipping: {f}")

    handler  = ExcelHandler(ALL_FILES)
    observer = Observer()
    observer.schedule(handler, path="data", recursive=False)
    observer.start()

    print("\n" + "=" * 55)
    print("  [WATCHING] data/ folder for changes")
    print(f"  [INFO] {len(PROBLEMS_FILES)} problem files monitored")
    print(f"  [INFO] {len(TEST_CASE_FILES)} test case files monitored")
    print("  [INFO] Press Ctrl+C to stop")
    print("=" * 55 + "\n")

    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        observer.stop()
        print("\n[STOPPED] Sync stopped.")

    observer.join()