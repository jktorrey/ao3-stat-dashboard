from datetime import datetime, timedelta, timezone

from collector import (
    fetch_user_works,
    fetch_chapter_metadata,
)

from database import (
    initialize_database,
    get_all_works,
    register_discovered_works,
    add_event,
    event_type_exists,
    chapter_event_exists,
    get_discovery_state,
    record_discovery_attempt,
    record_discovery_success,
    record_discovery_failure,
    is_discovery_backfill_pending,
    mark_discovery_backfill_complete,
    get_discovery_backfill_retry_after,
    set_discovery_backfill_retry_after,
)

from collection_lock import (
    CollectionAlreadyRunning,
    collection_lock,
)

from collector import reset_ao3_transport_state
from browser_fetch import close_browser_session

AO3_USERNAME = "like_a_ghoulboss"


DISCOVERY_INITIAL_BACKOFF_SECONDS = 3600
DISCOVERY_MAX_BACKOFF_SECONDS = 86400


def calculate_discovery_retry_after(
    failure_count,
    server_retry_after=None,
    now=None,
):
    if now is None:
        now = datetime.now(timezone.utc)

    exponent = min(
        max(failure_count - 1, 0),
        5,
    )

    delay = min(
        DISCOVERY_INITIAL_BACKOFF_SECONDS
        * (2 ** exponent),
        DISCOVERY_MAX_BACKOFF_SECONDS,
    )

    if server_retry_after is not None:
        delay = max(
            delay,
            server_retry_after,
        )

    return now + timedelta(seconds=delay)


def discovery_result(
    status,
    found=0,
    new=0,
    added=0,
    failed=0,
    error=None,
    retry_after=None,
):
    if isinstance(retry_after, datetime):
        retry_after = retry_after.isoformat()

    return {
        "status": status,
        "found": found,
        "new": new,
        "added": added,
        "failed": failed,
        "error": error,
        "retry_after": retry_after,
    }


def handle_discovery_failure(
    error,
    status="failed",
    found=0,
    new=0,
    added=0,
    failed=0,
):
    state = get_discovery_state()

    failure_count = (
        state["discovery_failure_count"] + 1
    )

    server_retry_after = getattr(
        error,
        "retry_after",
        None,
    )

    now = datetime.now(timezone.utc)

    retry_after = calculate_discovery_retry_after(
        failure_count,
        server_retry_after=server_retry_after,
        now=now,
    )

    record_discovery_failure(
        error=error,
        retry_after=retry_after,
        timestamp=now,
    )

    print()
    print(f"Discovery {status}: {error}")
    print(f"Consecutive failures: {failure_count}")
    print(
        "Next eligible discovery attempt: "
        f"{retry_after.isoformat()}"
    )
    print()

    return discovery_result(
        status=status,
        found=found,
        new=new,
        added=added,
        failed=failed,
        error=str(error),
        retry_after=retry_after,
    )

def backfill_discovered_events(
    work_id,
    stats,
    chapters,
):
    events_created = 0

    published_date = stats.get("published_date")

    if (
        published_date
        and not event_type_exists(
            work_id,
            "work_published",
        )
    ):
        add_event(
            work_id=work_id,
            occurred_at=published_date,
            event_type="work_published",
            description=(
                "Publication date retrieved "
                "from AO3 during historical "
                "event backfill."
            ),
            source="ao3_backfill",
            date_source="ao3_published",
            date_precision="date",
        )

        events_created += 1

        print(
            f"    Publication event: "
            f"{published_date}"
        )

    for chapter in chapters:
        chapter_number = chapter.get(
            "chapter_number"
        )

        if chapter_number is None or chapter_number == 1:
            continue

        if chapter_event_exists(
            work_id,
            chapter_number,
        ):
            continue

        chapter_date = chapter.get("published_date")

        if not chapter_date:
            continue

        chapter_title = chapter.get("title")

        description = (
            "Publication date retrieved from AO3 "
            "during historical event backfill."
        )

        if chapter_title:
            description = (
                f"{chapter_title} — {description}"
            )

        add_event(
            work_id=work_id,
            occurred_at=chapter_date,
            event_type="chapter_published",
            chapter_number=chapter_number,
            description=description,
            source="ao3_backfill",
            date_source="ao3_chapter_date",
            date_precision="date",
        )

        events_created += 1

        print(
            f"    Chapter {chapter_number}: "
            f"{chapter_date}"
        )

    chapters_published = stats.get(
        "chapters_published"
    )

    chapters_total = stats.get("chapters_total")

    work_is_complete = (
        chapters_published is not None
        and chapters_total is not None
        and chapters_published == chapters_total
    )

    should_add_completion = (
        work_is_complete
        and chapters_published > 1
        and not event_type_exists(
            work_id,
            "work_completed",
        )
    )

    if should_add_completion:
        completion_date = stats.get(
            "completed_date"
        )

        date_source = "ao3_completed"

        if not completion_date:
            for chapter in chapters:
                if (
                    chapter.get("chapter_number")
                    == chapters_published
                    and chapter.get("published_date")
                ):
                    completion_date = chapter[
                        "published_date"
                    ]

                    date_source = "ao3_chapter_date"
                    break

        if completion_date:
            add_event(
                work_id=work_id,
                occurred_at=completion_date,
                event_type="work_completed",
                description=(
                    "Completion date retrieved "
                    "from AO3 during historical "
                    "event backfill."
                ),
                source="ao3_backfill",
                date_source=date_source,
                date_precision="date",
            )

            events_created += 1

            print(
                "    Completion event: "
                f"{completion_date}"
            )

    return events_created


def backfill_pending_discovery_events(
    work_id,
    url,
    stats,
):
    if not is_discovery_backfill_pending(work_id):
        return 0

    print("  Processing deferred historical events...")

    chapters_published = stats.get(
        "chapters_published"
    )

    chapters_total = stats.get("chapters_total")

    valid_chapter_count = (
        isinstance(chapters_published, int)
        and chapters_published >= 1
    )

    expected_chapters = (
        range(2, chapters_published + 1)
        if valid_chapter_count
        else range(0)
    )

    completion_required = (
        valid_chapter_count
        and chapters_published > 1
        and chapters_total is not None
        and chapters_published == chapters_total
    )

    missing_chapter_events = any(
        not chapter_event_exists(
            work_id,
            chapter_number,
        )
        for chapter_number in expected_chapters
    )

    completion_needs_metadata = (
        completion_required
        and not event_type_exists(
            work_id,
            "work_completed",
        )
        and not stats.get("completed_date")
    )

    metadata_required = (
        missing_chapter_events
        or completion_needs_metadata
    )

    chapters = []

    if metadata_required:
        retry_after = (
            get_discovery_backfill_retry_after(
                work_id
            )
        )

        now = datetime.now(timezone.utc)

        if retry_after is not None and now < retry_after:
            print(
                "    Chapter metadata retry "
                "cooldown is active."
            )

            print(
                "    Next eligible attempt: "
                f"{retry_after.isoformat()}"
            )

        else:
            try:
                chapters = fetch_chapter_metadata(
                    url,
                    max_attempts=1,
                )

                chapters = [
                    chapter
                    for chapter in chapters
                    if chapter.get("chapter_number")
                    in expected_chapters
                ]

            except Exception as error:
                print(
                    "    Historical chapter metadata "
                    f"unavailable: {error}"
                )

                chapters = []

                server_retry_after = getattr(
                    error,
                    "retry_after",
                    None,
                )

                if (
                    server_retry_after is not None
                    and server_retry_after > 0
                ):
                    retry_after = (
                        datetime.now(timezone.utc)
                        + timedelta(
                            seconds=server_retry_after
                        )
                    )

                    set_discovery_backfill_retry_after(
                        work_id,
                        retry_after,
                    )

    events_created = backfill_discovered_events(
        work_id,
        stats,
        chapters,
    )

    publication_exists = event_type_exists(
        work_id,
        "work_published",
    )

    all_chapter_events_exist = all(
        chapter_event_exists(
            work_id,
            chapter_number,
        )
        for chapter_number in expected_chapters
    )

    completion_exists = (
        not completion_required
        or event_type_exists(
            work_id,
            "work_completed",
        )
    )

    if (
        valid_chapter_count
        and publication_exists
        and all_chapter_events_exist
        and completion_exists
    ):
        mark_discovery_backfill_complete(
            work_id
        )

        print(
            "    Historical event "
            "initialization complete."
        )

    else:
        print(
            "    Historical event "
            "initialization remains pending."
        )

    return events_created


def discover_and_add_new_works():
    initialize_database()

    state = get_discovery_state()
    now = datetime.now(timezone.utc)

    retry_after = state["discovery_retry_after"]

    if retry_after is not None:
        retry_time = datetime.fromisoformat(
            retry_after
        )

        if now < retry_time:
            print(
                "Discovery skipped: "
                "failure cooldown is active."
            )

            print(
                "Next eligible discovery attempt: "
                f"{retry_time.isoformat()}"
            )

            return discovery_result(
                status="skipped",
                retry_after=retry_time,
            )

    record_discovery_attempt(now)

    print(
        f"Checking AO3 works for "
        f"{AO3_USERNAME}..."
    )
    print()

    try:
        ao3_works = fetch_user_works(
            AO3_USERNAME
        )

        tracked_works = get_all_works()

        tracked_ids = {
            int(work[1])
            for work in tracked_works
        }

        new_works = [
            work
            for work in ao3_works
            if work["ao3_work_id"]
            not in tracked_ids
        ]

        already_tracked = [
            work
            for work in ao3_works
            if work["ao3_work_id"]
            in tracked_ids
        ]

        if not ao3_works and tracked_works:
            raise RuntimeError(
                "AO3 returned zero parsed works "
                "despite existing tracked works."
            )

    except Exception as error:
        return handle_discovery_failure(error)

    print(
        f"AO3 works found: "
        f"{len(ao3_works)}"
    )

    print(
        f"Already tracked: "
        f"{len(already_tracked)}"
    )

    print(
        f"New works: "
        f"{len(new_works)}"
    )

    if not new_works:
        print()
        print("No new works found.")
        print()

        record_discovery_success()

        return discovery_result(
            status="success",
            found=len(ao3_works),
        )

    print()
    print("NEW:")
    print()

    for work in new_works:
        print(f"  {work['title']}")
        print(f"    Work ID: {work['ao3_work_id']}")

    print()
    print("Registering new works...")

    try:
        added = register_discovered_works(
            new_works
        )

    except Exception as error:
        return handle_discovery_failure(
            error,
            status="partial",
            found=len(ao3_works),
            new=len(new_works),
            added=0,
            failed=len(new_works),
        )

    record_discovery_success()

    print()
    print("Discovery complete.")
    print(f"  New works found: {len(new_works)}")
    print(f"  Added: {added}")
    print("  Failed: 0")
    print(
        "  Initial statistics and historical events "
        "will be retrieved during collection."
    )
    print()

    return discovery_result(
        status="success",
        found=len(ao3_works),
        new=len(new_works),
        added=added,
    )


def main():
    try:
        with collection_lock():
            reset_ao3_transport_state()

            try:
                return discover_and_add_new_works()

            finally:
                close_browser_session()

    except CollectionAlreadyRunning:
        print(
            "Discovery skipped because "
            "another AO3 operation "
            "is already in progress."
        )

        return None


if __name__ == "__main__":
    main()