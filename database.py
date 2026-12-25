import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from contextlib import closing


DATABASE_NAME = Path(__file__).resolve().parent / "ao3_stats.db"


def initialize_database():
    connection = sqlite3.connect(DATABASE_NAME)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS works (
            id INTEGER PRIMARY KEY,
            ao3_work_id INTEGER UNIQUE NOT NULL,
            title TEXT NOT NULL,
            url TEXT NOT NULL,
            discovery_backfill_pending INTEGER
                NOT NULL DEFAULT 0
        )
    """)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS snapshots (
            id INTEGER PRIMARY KEY,
            work_id INTEGER NOT NULL,
            collected_at TEXT NOT NULL,

            hits INTEGER,
            kudos INTEGER,
            comments INTEGER,
            public_bookmarks INTEGER,
            word_count INTEGER,
            chapters_published INTEGER,
            chapters_total INTEGER,

            subscriptions INTEGER,
            total_bookmarks INTEGER,
            comment_threads INTEGER,

            source TEXT NOT NULL,

            FOREIGN KEY (work_id) REFERENCES works(id)
        )
    """)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS settings (
            key TEXT PRIMARY KEY,
            value TEXT NOT NULL
        )
    """)

    connection.execute("""
        CREATE TABLE IF NOT EXISTS events (
            id INTEGER PRIMARY KEY,
            work_id INTEGER NOT NULL,
            occurred_at TEXT NOT NULL,
            event_type TEXT NOT NULL,
            chapter_number INTEGER,
            description TEXT,

            source TEXT NOT NULL DEFAULT 'manual',
            date_source TEXT NOT NULL DEFAULT 'manual',
            date_precision TEXT NOT NULL DEFAULT 'datetime',
            detected_at TEXT,

            FOREIGN KEY (work_id) REFERENCES works(id)
        )
    """)

    work_cursor = connection.execute(
        "PRAGMA table_info(works)"
    )

    work_columns = [
        row[1]
        for row in work_cursor.fetchall()
    ]

    if "discovery_backfill_pending" not in work_columns:
        connection.execute("""
            ALTER TABLE works
            ADD COLUMN discovery_backfill_pending
            INTEGER NOT NULL DEFAULT 0
        """)

    snapshot_cursor = connection.execute(
        "PRAGMA table_info(snapshots)"
    )

    snapshot_columns = [
        row[1]
        for row in snapshot_cursor.fetchall()
    ]

    if "chapters_total" not in snapshot_columns:
        connection.execute(
            "ALTER TABLE snapshots "
            "ADD COLUMN chapters_total INTEGER"
        )

    event_cursor = connection.execute(
        "PRAGMA table_info(events)"
    )

    event_columns = [
        row[1]
        for row in event_cursor.fetchall()
    ]

    if "source" not in event_columns:
        connection.execute("""
            ALTER TABLE events
            ADD COLUMN source TEXT
            NOT NULL DEFAULT 'manual'
        """)

    if "date_source" not in event_columns:
        connection.execute("""
            ALTER TABLE events
            ADD COLUMN date_source TEXT
            NOT NULL DEFAULT 'manual'
        """)

    if "date_precision" not in event_columns:
        connection.execute("""
            ALTER TABLE events
            ADD COLUMN date_precision TEXT
            NOT NULL DEFAULT 'datetime'
        """)

    if "detected_at" not in event_columns:
        connection.execute("""
            ALTER TABLE events
            ADD COLUMN detected_at TEXT
        """)

    connection.execute("""
        INSERT OR IGNORE INTO settings (
            key,
            value
        )
        VALUES (
            'collection_interval_hours',
            '6'
        )
    """)

    connection.commit()
    connection.close()


def add_work(ao3_work_id, title):
    url = f"https://archiveofourown.org/works/{ao3_work_id}"

    connection = sqlite3.connect(DATABASE_NAME)

    connection.execute("""
        INSERT INTO works (ao3_work_id, title, url)
        VALUES (?, ?, ?)
    """, (ao3_work_id, title, url))

    connection.commit()
    connection.close()


def get_all_works():
    connection = sqlite3.connect(DATABASE_NAME)

    cursor = connection.execute(
        "SELECT id, ao3_work_id, title, url "
        "FROM works "
        "ORDER BY title"
    )

    works = cursor.fetchall()

    connection.close()

    return works


def get_works_for_collection():
    with closing(
        sqlite3.connect(DATABASE_NAME)
    ) as connection:

        cursor = connection.execute("""
            WITH latest_live AS (
                SELECT
                    work_id,
                    MAX(
                        julianday(collected_at)
                    ) AS last_live
                FROM snapshots
                WHERE source = 'ao3_public'
                GROUP BY work_id
            )
            SELECT
                works.id,
                works.ao3_work_id,
                works.title,
                works.url
            FROM works
            LEFT JOIN latest_live
                ON works.id = latest_live.work_id
            ORDER BY
                CASE
                    WHEN latest_live.last_live IS NULL
                    THEN 0
                    ELSE 1
                END,
                latest_live.last_live ASC,
                works.title COLLATE NOCASE ASC,
                works.ao3_work_id ASC
        """)

        return cursor.fetchall()


def update_work(work_id, ao3_work_id, title):
    url = f"https://archiveofourown.org/works/{ao3_work_id}"

    connection = sqlite3.connect(DATABASE_NAME)

    connection.execute("""
        UPDATE works
        SET ao3_work_id = ?, title = ?, url = ?
        WHERE id = ?
    """, (ao3_work_id, title, url, work_id))

    connection.commit()
    connection.close()


def _insert_snapshot(
    connection,
    work_id,
    stats,
    source="ao3_public",
    collected_at=None,
):
    if collected_at is None:
        collected_at = datetime.now(
            timezone.utc
        )

    if isinstance(collected_at, datetime):
        collected_at = collected_at.isoformat()

    cursor = connection.execute("""
        INSERT INTO snapshots (
            work_id,
            collected_at,
            hits,
            kudos,
            comments,
            public_bookmarks,
            word_count,
            chapters_published,
            chapters_total,
            subscriptions,
            total_bookmarks,
            comment_threads,
            source
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        work_id,
        collected_at,
        stats.get("hits"),
        stats.get("kudos"),
        stats.get("comments"),
        stats.get("public_bookmarks"),
        stats.get("word_count"),
        stats.get("chapters_published"),
        stats.get("chapters_total"),
        stats.get("subscriptions"),
        stats.get("total_bookmarks"),
        stats.get("comment_threads"),
        source,
    ))

    return cursor.lastrowid


def save_snapshot(
    work_id,
    stats,
    source="ao3_public",
    collected_at=None,
):
    with closing(
        sqlite3.connect(DATABASE_NAME)
    ) as connection, connection:

        _insert_snapshot(
            connection=connection,
            work_id=work_id,
            stats=stats,
            source=source,
            collected_at=collected_at,
        )


def register_work_with_snapshot(
    ao3_work_id,
    title,
    stats,
    source="ao3_public",
    collected_at=None,
):
    url = (
        "https://archiveofourown.org"
        f"/works/{ao3_work_id}"
    )

    with closing(
        sqlite3.connect(DATABASE_NAME)
    ) as connection, connection:

        connection.execute(
            "BEGIN IMMEDIATE"
        )

        cursor = connection.execute("""
            INSERT INTO works (
                ao3_work_id,
                title,
                url
            )
            VALUES (?, ?, ?)
        """, (
            ao3_work_id,
            title,
            url,
        ))

        work_id = cursor.lastrowid

        _insert_snapshot(
            connection=connection,
            work_id=work_id,
            stats=stats,
            source=source,
            collected_at=collected_at,
        )

    return work_id


def register_discovered_works(works):
    added = 0

    with closing(
        sqlite3.connect(DATABASE_NAME)
    ) as connection, connection:

        connection.execute("BEGIN IMMEDIATE")

        for work in works:
            ao3_work_id = work["ao3_work_id"]
            title = work["title"]

            url = (
                "https://archiveofourown.org"
                f"/works/{ao3_work_id}"
            )

            cursor = connection.execute("""
                INSERT INTO works (
                    ao3_work_id,
                    title,
                    url,
                    discovery_backfill_pending
                )
                VALUES (?, ?, ?, 1)
                ON CONFLICT(ao3_work_id)
                DO NOTHING
            """, (
                ao3_work_id,
                title,
                url,
            ))

            added += cursor.rowcount

    return added


def is_discovery_backfill_pending(work_id):
    with closing(
        sqlite3.connect(DATABASE_NAME)
    ) as connection:

        cursor = connection.execute("""
            SELECT discovery_backfill_pending
            FROM works
            WHERE id = ?
        """, (work_id,))

        row = cursor.fetchone()

    return row is not None and bool(row[0])


def get_discovery_backfill_retry_after(work_id):
    key = f"discovery_backfill_retry_after:{work_id}"

    with closing(
        sqlite3.connect(DATABASE_NAME)
    ) as connection:

        cursor = connection.execute("""
            SELECT value
            FROM settings
            WHERE key = ?
        """, (key,))

        row = cursor.fetchone()

    if row is None:
        return None

    return datetime.fromisoformat(row[0])


def set_discovery_backfill_retry_after(
    work_id,
    timestamp,
):
    key = f"discovery_backfill_retry_after:{work_id}"

    with closing(
        sqlite3.connect(DATABASE_NAME)
    ) as connection, connection:

        connection.execute("""
            INSERT INTO settings (key, value)
            VALUES (?, ?)
            ON CONFLICT(key)
            DO UPDATE SET value = excluded.value
        """, (
            key,
            timestamp.isoformat(),
        ))


def mark_discovery_backfill_complete(work_id):
    key = f"discovery_backfill_retry_after:{work_id}"

    with closing(
        sqlite3.connect(DATABASE_NAME)
    ) as connection, connection:

        connection.execute("""
            UPDATE works
            SET discovery_backfill_pending = 0
            WHERE id = ?
        """, (work_id,))

        connection.execute("""
            DELETE FROM settings
            WHERE key = ?
        """, (key,))


def get_snapshots_for_work(work_id):
    connection = sqlite3.connect(DATABASE_NAME)

    cursor = connection.execute("""
        SELECT
            collected_at,
            hits,
            kudos,
            comments,
            public_bookmarks,
            word_count,
            chapters_published,
            chapters_total,
            subscriptions,
            total_bookmarks,
            comment_threads,
            source
        FROM snapshots
        WHERE work_id = ?
        ORDER BY collected_at DESC
    """, (work_id,))

    snapshots = cursor.fetchall()

    connection.close()

    return snapshots


def get_collection_interval():
    connection = sqlite3.connect(DATABASE_NAME)

    cursor = connection.execute("""
        SELECT value
        FROM settings
        WHERE key = 'collection_interval_hours'
    """)

    row = cursor.fetchone()

    connection.close()

    if row is None:
        return 6

    return float(row[0])


def set_collection_interval(hours):
    connection = sqlite3.connect(DATABASE_NAME)

    connection.execute("""
        INSERT INTO settings (key, value)
        VALUES ('collection_interval_hours', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
    """, (str(hours),))

    connection.commit()
    connection.close()


def get_last_scheduled_collection():
    connection = sqlite3.connect(DATABASE_NAME)

    cursor = connection.execute("""
        SELECT value
        FROM settings
        WHERE key = 'last_scheduled_collection'
    """)

    row = cursor.fetchone()

    connection.close()

    if row is None:
        return None

    return datetime.fromisoformat(row[0])


def set_last_scheduled_collection(timestamp=None):
    if timestamp is None:
        timestamp = datetime.now(timezone.utc)

    connection = sqlite3.connect(DATABASE_NAME)

    connection.execute("""
        INSERT INTO settings (key, value)
        VALUES ('last_scheduled_collection', ?)
        ON CONFLICT(key) DO UPDATE SET value = excluded.value
    """, (timestamp.isoformat(),))

    connection.commit()
    connection.close()


def get_collection_retry_after():
    connection = sqlite3.connect(
        DATABASE_NAME
    )

    cursor = connection.execute("""
        SELECT value
        FROM settings
        WHERE key = 'collection_retry_after'
    """)

    row = cursor.fetchone()

    connection.close()

    if row is None:
        return None

    return datetime.fromisoformat(
        row[0]
    )


def set_collection_retry_after(
    timestamp,
):
    connection = sqlite3.connect(
        DATABASE_NAME
    )

    connection.execute("""
        INSERT INTO settings (key, value)
        VALUES (
            'collection_retry_after',
            ?
        )
        ON CONFLICT(key)
        DO UPDATE
        SET value = excluded.value
    """, (
        timestamp.isoformat(),
    ))

    connection.commit()
    connection.close()


def clear_collection_retry_after():
    connection = sqlite3.connect(
        DATABASE_NAME
    )

    connection.execute("""
        DELETE FROM settings
        WHERE key = 'collection_retry_after'
    """)

    connection.commit()
    connection.close()


def get_work_by_ao3_id(ao3_work_id):
    connection = sqlite3.connect(DATABASE_NAME)

    cursor = connection.execute("""
        SELECT id, ao3_work_id, title, url
        FROM works
        WHERE ao3_work_id = ?
    """, (ao3_work_id,))

    work = cursor.fetchone()

    connection.close()

    return work


def snapshot_exists(work_id, collected_at):
    if isinstance(collected_at, datetime):
        collected_at = collected_at.isoformat()

    connection = sqlite3.connect(DATABASE_NAME)

    cursor = connection.execute("""
        SELECT 1
        FROM snapshots
        WHERE work_id = ?
          AND collected_at = ?
        LIMIT 1
    """, (
        work_id,
        collected_at,
    ))

    exists = cursor.fetchone() is not None

    connection.close()

    return exists


def find_redundant_snapshots():
    connection = sqlite3.connect(DATABASE_NAME)
    connection.row_factory = sqlite3.Row

    cursor = connection.execute("""
        SELECT
            snapshots.id AS snapshot_id,
            snapshots.work_id,
            works.title,
            snapshots.collected_at,
            snapshots.hits,
            snapshots.kudos,
            snapshots.comments,
            snapshots.public_bookmarks,
            snapshots.word_count,
            snapshots.chapters_published,
            snapshots.chapters_total,
            snapshots.subscriptions,
            snapshots.total_bookmarks,
            snapshots.comment_threads,
            snapshots.source
        FROM snapshots
        JOIN works
            ON works.id = snapshots.work_id
        ORDER BY
            snapshots.work_id,
            snapshots.collected_at,
            snapshots.id
    """)

    rows = cursor.fetchall()
    connection.close()

    stat_fields = (
        "hits",
        "kudos",
        "comments",
        "public_bookmarks",
        "word_count",
        "chapters_published",
        "chapters_total",
        "subscriptions",
        "total_bookmarks",
        "comment_threads",
    )

    redundant = []

    previous_stats = {}
    previous_keeper = {}

    for row in rows:
        work_id = row["work_id"]

        current_stats = tuple(
            row[field]
            for field in stat_fields
        )

        if (
            work_id not in previous_stats
            or current_stats != previous_stats[work_id]
        ):
            previous_stats[work_id] = current_stats
            previous_keeper[work_id] = row
            continue

        keeper = previous_keeper[work_id]

        redundant.append({
            "snapshot_id": row["snapshot_id"],
            "work_id": work_id,
            "title": row["title"],
            "keep_collected_at": keeper["collected_at"],
            "keep_source": keeper["source"],
            "remove_collected_at": row["collected_at"],
            "remove_source": row["source"],
        })

    return redundant


def delete_snapshots(snapshot_ids):
    if not snapshot_ids:
        return 0

    connection = sqlite3.connect(DATABASE_NAME)

    connection.executemany(
        "DELETE FROM snapshots WHERE id = ?",
        [(snapshot_id,) for snapshot_id in snapshot_ids],
    )

    connection.commit()
    connection.close()

    return len(snapshot_ids)


def get_null_stat_counts():
    connection = sqlite3.connect(DATABASE_NAME)

    stat_fields = (
        "hits",
        "kudos",
        "comments",
        "public_bookmarks",
        "word_count",
        "chapters_published",
        "chapters_total",
        "subscriptions",
        "total_bookmarks",
        "comment_threads",
    )

    counts = {}

    for field in stat_fields:
        cursor = connection.execute(
            f"SELECT COUNT(*) FROM snapshots "
            f"WHERE {field} IS NULL"
        )

        counts[field] = cursor.fetchone()[0]

    connection.close()

    return counts


def replace_null_stats_with_zero():
    counts = get_null_stat_counts()
    values_replaced = sum(counts.values())

    connection = sqlite3.connect(DATABASE_NAME)

    cursor = connection.execute("""
        SELECT COUNT(*)
        FROM snapshots
        WHERE
            hits IS NULL
            OR kudos IS NULL
            OR comments IS NULL
            OR public_bookmarks IS NULL
            OR word_count IS NULL
            OR chapters_published IS NULL
            OR chapters_total IS NULL
            OR subscriptions IS NULL
            OR total_bookmarks IS NULL
            OR comment_threads IS NULL
    """)

    rows_updated = cursor.fetchone()[0]

    connection.execute("""
        UPDATE snapshots
        SET
            hits = COALESCE(hits, 0),
            kudos = COALESCE(kudos, 0),
            comments = COALESCE(comments, 0),
            public_bookmarks = COALESCE(public_bookmarks, 0),
            word_count = COALESCE(word_count, 0),
            chapters_published = COALESCE(chapters_published, 0),
            chapters_total = COALESCE(chapters_total, 0),
            subscriptions = COALESCE(subscriptions, 0),
            total_bookmarks = COALESCE(total_bookmarks, 0),
            comment_threads = COALESCE(comment_threads, 0)
    """)

    connection.commit()
    connection.close()

    return {
        "rows_updated": rows_updated,
        "values_replaced": values_replaced,
    }


def add_event(
    work_id,
    occurred_at,
    event_type,
    chapter_number=None,
    description=None,
    source="manual",
    date_source="manual",
    date_precision="datetime",
    detected_at=None,
):
    if isinstance(occurred_at, datetime):
        occurred_at = occurred_at.isoformat()

    if isinstance(detected_at, datetime):
        detected_at = detected_at.isoformat()

    connection = sqlite3.connect(DATABASE_NAME)

    connection.execute("""
        INSERT INTO events (
            work_id,
            occurred_at,
            event_type,
            chapter_number,
            description,
            source,
            date_source,
            date_precision,
            detected_at
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        work_id,
        occurred_at,
        event_type,
        chapter_number,
        description,
        source,
        date_source,
        date_precision,
        detected_at,
    ))

    connection.commit()
    connection.close()


def get_events_for_work(work_id):
    connection = sqlite3.connect(DATABASE_NAME)

    cursor = connection.execute("""
        SELECT
            id,
            occurred_at,
            event_type,
            chapter_number,
            description
        FROM events
        WHERE work_id = ?
        ORDER BY occurred_at, id
    """, (work_id,))

    events = cursor.fetchall()

    connection.close()

    return events


def update_event(
    event_id,
    occurred_at,
    event_type,
    chapter_number=None,
    description=None,
):
    if isinstance(occurred_at, datetime):
        occurred_at = occurred_at.isoformat()

    connection = sqlite3.connect(DATABASE_NAME)

    connection.execute("""
        UPDATE events
        SET
            occurred_at = ?,
            event_type = ?,
            chapter_number = ?,
            description = ?
        WHERE id = ?
    """, (
        occurred_at,
        event_type,
        chapter_number,
        description,
        event_id,
    ))

    connection.commit()
    connection.close()


def delete_event(event_id):
    connection = sqlite3.connect(DATABASE_NAME)

    connection.execute(
        "DELETE FROM events WHERE id = ?",
        (event_id,),
    )

    connection.commit()
    connection.close()


def get_latest_public_chapter_count(work_id):
    connection = sqlite3.connect(DATABASE_NAME)

    cursor = connection.execute("""
        SELECT chapters_published
        FROM snapshots
        WHERE work_id = ?
          AND source = 'ao3_public'
        ORDER BY collected_at DESC, id DESC
        LIMIT 1
    """, (work_id,))

    row = cursor.fetchone()

    connection.close()

    if row is None:
        return None

    return row[0]


def chapter_event_exists(
    work_id,
    chapter_number,
):
    connection = sqlite3.connect(DATABASE_NAME)

    cursor = connection.execute("""
        SELECT 1
        FROM events
        WHERE work_id = ?
          AND event_type = 'chapter_published'
          AND chapter_number = ?
        LIMIT 1
    """, (
        work_id,
        chapter_number,
    ))

    exists = cursor.fetchone() is not None

    connection.close()

    return exists


def event_type_exists(
    work_id,
    event_type,
):
    connection = sqlite3.connect(DATABASE_NAME)

    cursor = connection.execute("""
        SELECT 1
        FROM events
        WHERE work_id = ?
          AND event_type = ?
        LIMIT 1
    """, (
        work_id,
        event_type,
    ))

    exists = cursor.fetchone() is not None

    connection.close()

    return exists


def get_latest_public_chapter_state(work_id):
    connection = sqlite3.connect(DATABASE_NAME)

    cursor = connection.execute("""
        SELECT
            chapters_published,
            chapters_total
        FROM snapshots
        WHERE work_id = ?
          AND source = 'ao3_public'
        ORDER BY collected_at DESC, id DESC
        LIMIT 1
    """, (work_id,))

    row = cursor.fetchone()

    connection.close()

    if row is None:
        return None, None

    return row[0], row[1]


def get_daily_summary_recipient():
    connection = sqlite3.connect(DATABASE_NAME)

    cursor = connection.execute("""
        SELECT value
        FROM settings
        WHERE key = 'daily_summary_recipient'
    """)

    row = cursor.fetchone()

    connection.close()

    if row is None:
        return None

    value = row[0].strip()

    return value if value else None


def set_daily_summary_recipient(recipient):
    connection = sqlite3.connect(DATABASE_NAME)

    connection.execute("""
        INSERT INTO settings (
            key,
            value
        )
        VALUES (
            'daily_summary_recipient',
            ?
        )
        ON CONFLICT(key)
        DO UPDATE SET
            value = excluded.value
    """, (recipient,))

    connection.commit()
    connection.close()


def get_daily_summary_time():
    connection = sqlite3.connect(DATABASE_NAME)

    cursor = connection.execute("""
        SELECT value
        FROM settings
        WHERE key = 'daily_summary_time'
    """)

    row = cursor.fetchone()

    connection.close()

    if row is None:
        return None

    value = row[0].strip()

    return value if value else None


def set_daily_summary_time(summary_time):
    connection = sqlite3.connect(DATABASE_NAME)

    connection.execute("""
        INSERT INTO settings (
            key,
            value
        )
        VALUES (
            'daily_summary_time',
            ?
        )
        ON CONFLICT(key)
        DO UPDATE SET
            value = excluded.value
    """, (summary_time,))

    connection.commit()
    connection.close()


def get_last_daily_summary():
    connection = sqlite3.connect(DATABASE_NAME)

    cursor = connection.execute("""
        SELECT value
        FROM settings
        WHERE key = 'last_daily_summary'
    """)

    row = cursor.fetchone()

    connection.close()

    if row is None:
        return None

    value = row[0].strip()

    return value if value else None


def set_last_daily_summary(timestamp=None):
    if timestamp is None:
        timestamp = datetime.now(
            timezone.utc
        )

    if isinstance(timestamp, datetime):
        timestamp = timestamp.isoformat()

    connection = sqlite3.connect(DATABASE_NAME)

    connection.execute("""
        INSERT INTO settings (
            key,
            value
        )
        VALUES (
            'last_daily_summary',
            ?
        )
        ON CONFLICT(key)
        DO UPDATE SET
            value = excluded.value
    """, (timestamp,))

    connection.commit()
    connection.close()


def get_daily_summary_sender():
    connection = sqlite3.connect(DATABASE_NAME)

    cursor = connection.execute("""
        SELECT value
        FROM settings
        WHERE key = 'daily_summary_sender'
    """)

    row = cursor.fetchone()

    connection.close()

    if row is None:
        return None

    value = row[0].strip()

    return value if value else None


def set_daily_summary_sender(sender):
    connection = sqlite3.connect(DATABASE_NAME)

    connection.execute("""
        INSERT INTO settings (
            key,
            value
        )
        VALUES (
            'daily_summary_sender',
            ?
        )
        ON CONFLICT(key)
        DO UPDATE SET
            value = excluded.value
    """, (sender,))

    connection.commit()
    connection.close()

# ------------------------------------------------------------------
# Discovery health and retry state
# ------------------------------------------------------------------

DISCOVERY_DEFAULTS = {
    "last_discovery_attempt": None,
    "last_successful_discovery": None,
    "last_discovery_error": None,
    "last_discovery_failure": None,
    "discovery_retry_after": None,
    "discovery_failure_count": 0,
}


def get_discovery_state():
    state = DISCOVERY_DEFAULTS.copy()

    with closing(sqlite3.connect(DATABASE_NAME)) as connection, connection:
        rows = connection.execute("""
            SELECT key, value
            FROM settings
            WHERE key IN (
                'last_discovery_attempt',
                'last_successful_discovery',
                'last_discovery_error',
                'last_discovery_failure',
                'discovery_retry_after',
                'discovery_failure_count'
            )
        """).fetchall()

    for key, value in rows:
        state[key] = value

    state["discovery_failure_count"] = int(
        state["discovery_failure_count"]
    )

    return state


def _write_discovery_settings(connection, settings):
    for key, value in settings.items():
        if key not in DISCOVERY_DEFAULTS:
            raise ValueError(
                f"Unknown discovery setting: {key}"
            )

        if value is None:
            connection.execute("""
                DELETE FROM settings
                WHERE key = ?
            """, (key,))

        else:
            if isinstance(value, datetime):
                value = value.isoformat()

            connection.execute("""
                INSERT INTO settings (key, value)
                VALUES (?, ?)
                ON CONFLICT(key)
                DO UPDATE SET value = excluded.value
            """, (key, str(value)))


def record_discovery_attempt(timestamp=None):
    if timestamp is None:
        timestamp = datetime.now(timezone.utc)

    with closing(sqlite3.connect(DATABASE_NAME)) as connection, connection:
        _write_discovery_settings(
            connection,
            {
                "last_discovery_attempt": timestamp,
            },
        )


def record_discovery_success(timestamp=None):
    if timestamp is None:
        timestamp = datetime.now(timezone.utc)

    with closing(sqlite3.connect(DATABASE_NAME)) as connection, connection:
        _write_discovery_settings(
            connection,
            {
                "last_successful_discovery": timestamp,
                "discovery_failure_count": 0,
                "discovery_retry_after": None,
            },
        )


def record_discovery_failure(
    error,
    retry_after,
    timestamp=None,
):
    if timestamp is None:
        timestamp = datetime.now(timezone.utc)

    with closing(sqlite3.connect(DATABASE_NAME)) as connection, connection:
        connection.execute("BEGIN IMMEDIATE")

        row = connection.execute("""
            SELECT value
            FROM settings
            WHERE key = 'discovery_failure_count'
        """).fetchone()

        failure_count = int(row[0]) if row else 0
        failure_count += 1

        _write_discovery_settings(
            connection,
            {
                "last_discovery_error": str(error),
                "last_discovery_failure": timestamp,
                "discovery_failure_count": failure_count,
                "discovery_retry_after": retry_after,
            },
        )

    return failure_count