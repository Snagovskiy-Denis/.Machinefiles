#!/usr/bin/env python
"""
Parses org.isoron.uhabits app backup and syncs habits into the vault db.

Habits are matched by Loop's `uuid`, not by `Habits.id`: the integer id is not
stable, the app renumbers habits when a backup is restored onto another phone.
Matching by id silently poured foreign history into 20 rows once already, see
`ai/scratch/2026-12-19-миграция-привычек.md` in the vault.

Habit name, unit, color, archived flag and the current phone id are refreshed on
every run, so vault labels cannot drift away from the tracker.

Rows whose habit is absent from the backup get `deleted_at` stamped once, at the
moment the absence is first observed.

`ai/data/habits.toml` holds SLO targets and track assignment. This script only
projects it into the db for reporting queries; sections are authored by an agent
together with the human and are never written here.

Loop tracker data anomaly: timestamps and values of numeric habits are
multiplied by 1000.
"""

import logging
import sqlite3
import sys
import time
import tomllib

from pathlib import Path


__datasource__ = "org.isoron.uhabits"
__datasourcetype__ = "android:package"


ANOMALY_TYPE = 1
ANOMALY_MULTIPLIER = 1000

HABITS_DECLARATION = Path("ai/data/habits.toml")

# Loop color index -> track in the weekly review
TRACKS = {13: "основной", 17: "дополнительный"}

REQUIRED_COLUMNS = {
    "external_uuid": "TEXT",
    "archived": "INTEGER NOT NULL DEFAULT 0",
    "color": "INTEGER",
    "deleted_at": "INTEGER",
    "track": "TEXT",
    "slo_freq_num": "INTEGER",
    "slo_freq_den": "INTEGER",
    "slo_target": "REAL",
    "slo_direction": "TEXT",
    # What the phone itself says, kept apart from the `slo_*` projection of
    # `habits.toml`: without it nothing can tell whether a threshold in the
    # declaration has drifted away from the tracker. The backup file is
    # unlinked once processed, so the db is the only durable copy.
    "loop_freq_num": "INTEGER",
    "loop_freq_den": "INTEGER",
    "loop_type": "INTEGER",
    "loop_target_type": "INTEGER",
    "loop_target_value": "REAL",
    "loop_position": "INTEGER",
}

UUID_INDEX = "habits_external_uuid_index"


logger = logging.root


def migrate_schema(cursor: sqlite3.Cursor) -> None:
    """Adds missing columns and the uuid index. Idempotent, runs every time.

    A migration file applied by hand would be forgotten on another machine; this
    script is the only thing that touches these tables anyway.
    """
    present = {row[1] for row in cursor.execute("PRAGMA table_info(habits)")}
    for column, declaration in REQUIRED_COLUMNS.items():
        if column not in present:
            cursor.execute(f"ALTER TABLE habits ADD COLUMN {column} {declaration}")
            logger.warning(f"added column habits.{column}")

    indexes = {row[1] for row in cursor.execute("PRAGMA index_list(habits)")}
    if UUID_INDEX not in indexes:
        cursor.execute(f"CREATE UNIQUE INDEX {UUID_INDEX} ON habits (external_uuid)")
        logger.warning(f"added index {UUID_INDEX}")


def sync_habits(cursor: sqlite3.Cursor) -> None:
    """Upserts habit rows matched by uuid and stamps the ones gone from Loop."""
    known = {
        uuid: habit_id
        for habit_id, uuid in cursor.execute(
            "SELECT id, external_uuid FROM habits WHERE external_uuid IS NOT NULL"
        )
    }

    backup = cursor.execute(
        "SELECT uuid, id, name, unit, color, archived, freq_num, freq_den, "
        "type, target_type, target_value, position FROM outer_db.Habits"
    ).fetchall()

    added = renamed = 0
    for (uuid, external_id, name, unit, color, archived, freq_num, freq_den,
         habit_type, target_type, target_value, position) in backup:
        if uuid in known:
            (previous,) = cursor.execute(
                "SELECT name FROM habits WHERE id = ?", (known[uuid],)
            ).fetchone()
            if previous != name:
                logger.warning(f"habit renamed: '{previous}' -> '{name}'")
                renamed += 1
            cursor.execute(
                """
                UPDATE habits
                SET external_id = ?, name = ?, unit = ?, color = ?, archived = ?,
                    loop_freq_num = ?, loop_freq_den = ?, loop_type = ?,
                    loop_target_type = ?, loop_target_value = ?,
                    loop_position = ?, deleted_at = NULL
                WHERE id = ?
                """,
                (external_id, name, unit, color, archived, freq_num, freq_den,
                 habit_type, target_type, target_value, position,
                 known[uuid]),
            )
        else:
            cursor.execute(
                """
                INSERT INTO habits (
                    external_id, external_uuid, name, unit, color, archived,
                    loop_freq_num, loop_freq_den, loop_type,
                    loop_target_type, loop_target_value, loop_position
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (external_id, uuid, name, unit, color, archived, freq_num,
                 freq_den, habit_type, target_type, target_value, position),
            )
            logger.warning(f"new habit: '{name}'")
            added += 1

    # Everything the backup no longer knows about: either never matched (uuid is
    # NULL) or its habit was deleted in Loop. Stamped once, on first observation.
    cursor.execute(
        """
        UPDATE habits
        SET deleted_at = ?
        WHERE deleted_at IS NULL
          AND (
            external_uuid IS NULL
            OR external_uuid NOT IN (SELECT uuid FROM outer_db.Habits)
          )
        """,
        (int(time.time()),),
    )
    if cursor.rowcount:
        logger.warning(f"{cursor.rowcount} habits gone from Loop, deleted_at stamped")

    logger.info(f"habits: {len(backup)} in backup, {added} added, {renamed} renamed")


def changed_values(cursor: sqlite3.Cursor) -> list[tuple[str, int]]:
    """Repetitions whose value the backup is about to overwrite.

    The phone wins on dates it has, otherwise corrections made there after the
    fact (a day marked as skipped, a target lowered) never arrive. The price is
    real — a later coarse step count overwrites a precise one — so every such
    change is reported instead of happening quietly.
    """
    return cursor.execute(
        f"""
        SELECT vault_habits.name, COUNT(*)
        FROM outer_db.Repetitions AS outer_reps
            INNER JOIN outer_db.Habits AS outer_habits
            ON outer_reps.habit = outer_habits.id
            INNER JOIN habits AS vault_habits
            ON outer_habits.uuid = vault_habits.external_uuid
            INNER JOIN habits_repetitions AS existing
            ON existing.habit_id = vault_habits.id
            AND existing.timestamp = outer_reps.timestamp / {ANOMALY_MULTIPLIER}
        WHERE existing.value != CASE
            WHEN outer_habits.type != {ANOMALY_TYPE} THEN outer_reps.value
            ELSE outer_reps.value / {ANOMALY_MULTIPLIER}
        END
        GROUP BY vault_habits.id
        ORDER BY COUNT(*) DESC
        """
    ).fetchall()


def sync_repetitions(cursor: sqlite3.Cursor) -> int:
    for name, count in changed_values(cursor):
        logger.warning(f"'{name}': {count} values overwritten by the backup")

    (before,) = cursor.execute("SELECT COUNT(*) FROM habits_repetitions").fetchone()

    cursor.execute(
        f"""
        INSERT INTO habits_repetitions (habit_id, timestamp, value, notes)
        SELECT
            vault_habits.id AS habit_id,
            timestamp / {ANOMALY_MULTIPLIER},
            CASE
                WHEN outer_habits.type != {ANOMALY_TYPE} THEN value
                ELSE value / {ANOMALY_MULTIPLIER}
            END AS value,
            notes
        FROM
            outer_db.Repetitions
            INNER JOIN outer_db.Habits AS outer_habits
            ON habit = outer_habits.id
            INNER JOIN habits AS vault_habits
            ON outer_habits.uuid = vault_habits.external_uuid
        WHERE TRUE
        ON CONFLICT (habit_id, timestamp) DO UPDATE SET value = excluded.value
        """
    )

    (after,) = cursor.execute("SELECT COUNT(*) FROM habits_repetitions").fetchone()
    return after - before


def project_declaration(cursor: sqlite3.Cursor, vault_db: Path) -> None:
    """Copies track and SLO targets from habits.toml into the db.

    Reporting queries are plain SQL and cannot read toml. A habit without a
    section keeps empty `track` and `slo_*`: it shows up in the weekly export
    without a verdict, which reads as "no section yet" rather than as a pass.
    """
    declaration = vault_db.parent / HABITS_DECLARATION
    if not declaration.exists():
        logger.info(f"no {HABITS_DECLARATION}, track and slo left untouched")
        return

    habits = tomllib.loads(declaration.read_text()).get("habits", {})
    for uuid, section in habits.items():
        cursor.execute(
            """
            UPDATE habits
            SET track = ?, slo_freq_num = ?, slo_freq_den = ?, slo_target = ?,
                slo_direction = ?
            WHERE external_uuid = ?
            """,
            (
                section.get("track"),
                section.get("slo_freq_num"),
                section.get("slo_freq_den"),
                section.get("slo_target"),
                section.get("slo_direction"),
                uuid,
            ),
        )
    logger.info(f"projected {len(habits)} sections from {HABITS_DECLARATION}")


def main(vault_db: Path, outer_db: Path) -> int:
    connection = sqlite3.connect(vault_db, timeout=10)
    connection.isolation_level = None  # transactions are driven explicitly below
    cursor = connection.cursor()

    cursor.execute(f"ATTACH DATABASE '{outer_db}' AS outer_db")
    cursor.execute("BEGIN EXCLUSIVE")
    try:
        migrate_schema(cursor)
        sync_habits(cursor)
        inserted_rows = sync_repetitions(cursor)
        project_declaration(cursor, Path(vault_db))
    except Exception:
        cursor.execute("ROLLBACK")
        logger.error("error during sync, rolled back")
        raise

    connection.commit()
    cursor.execute("DETACH DATABASE outer_db")
    connection.close()

    return inserted_rows


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(f"Usage: {Path(sys.argv[0]).name} <vault_db> <loop_backup>", file=sys.stderr)
        sys.exit(1)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s: %(message)s")
    print(main(Path(sys.argv[1]), Path(sys.argv[2])))
