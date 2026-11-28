from datetime import (
    datetime,
    timedelta,
    timezone,
)

from app_logging import (
    capture_output,
)

from browser_fetch import (
    close_browser_session,
)

from collection_lock import (
    CollectionAlreadyRunning,
    collection_lock,
)

from database_backup import (
    backup_database,
)

from collector import (
    reset_ao3_transport_state,
)

from collection import (
    collect_all_stats,
    collect_work_stats,
)

from discovery import (
    discover_and_add_new_works,
)

from database import (
    initialize_database,
    get_collection_interval,
    get_last_scheduled_collection,
    set_last_scheduled_collection,
    get_collection_retry_after,
    set_collection_retry_after,
    clear_collection_retry_after,
    get_discovery_state,
)


FAILURE_RETRY_MINUTES = 60
DISCOVERY_INTERVAL_HOURS = 6


def parse_timestamp(value):
    if value is None:
        return None

    if isinstance(
        value,
        datetime,
    ):
        timestamp = value

    else:
        timestamp = (
            datetime.fromisoformat(
                value.replace(
                    "Z",
                    "+00:00",
                )
            )
        )

    if timestamp.tzinfo is None:
        timestamp = (
            timestamp.replace(
                tzinfo=timezone.utc
            )
        )

    return timestamp.astimezone(
        timezone.utc
    )


def get_next_collection_time():
    interval_hours = (
        get_collection_interval()
    )

    last_collection = (
        get_last_scheduled_collection()
    )

    if last_collection is None:
        return None

    last_collection = (
        parse_timestamp(
            last_collection
        )
    )

    return (
        last_collection
        + timedelta(
            hours=interval_hours
        )
    )


def get_next_discovery_time():
    state = get_discovery_state()

    retry_after = parse_timestamp(
        state["discovery_retry_after"]
    )

    if retry_after is not None:
        return retry_after

    last_success = parse_timestamp(
        state["last_successful_discovery"]
    )

    if last_success is None:
        return None

    return last_success + timedelta(
        hours=DISCOVERY_INTERVAL_HOURS
    )


def is_collection_due(now=None):
    if now is None:
        now = datetime.now(timezone.utc)

    retry_after = parse_timestamp(
        get_collection_retry_after()
    )

    if retry_after is not None:
        return now >= retry_after

    next_collection = get_next_collection_time()

    return (
        next_collection is None
        or now >= next_collection
    )


def is_discovery_due(now=None):
    if now is None:
        now = datetime.now(timezone.utc)

    next_discovery = get_next_discovery_time()

    return (
        next_discovery is None
        or now >= next_discovery
    )


def run_single_work_collection(
    work_id,
    ao3_work_id,
    title,
    url,
):
    initialize_database()

    with collection_lock():
        reset_ao3_transport_state()

        print(
            "Running manual single-work "
            "collection..."
        )
        print()

        try:
            result = collect_work_stats(
                work_id=work_id,
                ao3_work_id=ao3_work_id,
                title=title,
                url=url,
            )

            print(
                "Single-work collection "
                "complete."
            )
            print()

            return result

        finally:
            close_browser_session()


def run_collection_cycle(
    trigger="scheduled",
):
    initialize_database()

    with collection_lock():
        now = datetime.now(timezone.utc)

        if trigger == "scheduled":
            collection_due = is_collection_due(now)
            discovery_due = is_discovery_due(now)

        else:
            # Preserve existing manual collection
            # behavior. Discovery still enforces
            # its own failure cooldown.
            collection_due = True
            discovery_due = True

        collection_result = None
        discovery_result = None
        backup_result = None
        retry_after = None

        if not collection_due and not discovery_due:
            print(
                "Neither collection nor "
                "discovery is due."
            )

            return {
                "collection": None,
                "discovery": None,
                "backup": None,
                "retry_after": None,
            }

        reset_ao3_transport_state()

        try:
            print(
                f"Running {trigger} AO3 cycle..."
            )
            print()

            if collection_due:
                print(
                    "Collecting tracked works..."
                )
                print()

                try:
                    collection_result = (
                        collect_all_stats()
                    )

                except Exception as error:
                    print(
                        "Collection encountered "
                        "an unexpected error: "
                        f"{error}"
                    )
                    print()

                now = datetime.now(timezone.utc)

                total_failure = (
                    collection_result is None
                )

                if collection_result is not None:
                    saved = collection_result.get(
                        "saved", 0
                    )

                    failed = collection_result.get(
                        "failed", 0
                    )

                    total_failure = (
                        saved == 0 and failed > 0
                    )

                if total_failure:
                    retry_after = (
                        now + timedelta(
                            minutes=(
                                FAILURE_RETRY_MINUTES
                            )
                        )
                    )

                    set_collection_retry_after(
                        retry_after
                    )

                    print(
                        "No snapshots were saved."
                    )

                    print(
                        "Normal collection interval "
                        "was not reset."
                    )

                    print(
                        "Automatic collection retry "
                        "will become eligible at "
                        f"{retry_after.isoformat()}."
                    )

                else:
                    clear_collection_retry_after()

                    set_last_scheduled_collection(
                        now
                    )

                    print(
                        "Collection timestamp updated."
                    )

            else:
                print(
                    "Statistics collection "
                    "is not due."
                )

            print()

            # Collection may have taken long
            # enough for discovery to become due.
            if trigger == "scheduled":
                discovery_due = is_discovery_due()

            if discovery_due:
                print(
                    "Checking for new works..."
                )
                print()

                try:
                    discovery_result = (
                        discover_and_add_new_works()
                    )

                except Exception as error:
                    print(
                        "Work discovery encountered "
                        "an unexpected error: "
                        f"{error}"
                    )
                    print()

            else:
                print(
                    "Work discovery is not due."
                )

        finally:
            close_browser_session()

        print()
        print(
            f"{trigger.capitalize()} "
            "AO3 cycle complete."
        )
        print()

        print(
            "Checking daily database backup..."
        )

        try:
            backup_result = backup_database()

        except Exception as error:
            print(
                "Database backup failed: "
                f"{error}"
            )

        return {
            "collection": collection_result,
            "discovery": discovery_result,
            "backup": backup_result,
            "retry_after": (
                retry_after.isoformat()
                if retry_after is not None
                else None
            ),
        }
    

def run():
    initialize_database()

    try:
        return run_collection_cycle(
            trigger="scheduled"
        )

    except CollectionAlreadyRunning:
        print(
            "Scheduled cycle skipped "
            "because another AO3 operation "
            "is already in progress."
        )

        return None


def main():
    with capture_output():
        run()


if __name__ == "__main__":
    main()