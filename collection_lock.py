import errno
import os

from contextlib import contextmanager
from pathlib import Path


if os.name == "nt":
    import msvcrt
else:
    import fcntl


PROJECT_DIR = (
    Path(__file__).resolve().parent
)

LOCK_PATH = (
    PROJECT_DIR
    / ".ao3_collection.lock"
)


class CollectionAlreadyRunning(
    RuntimeError
):
    pass


def acquire_file_lock(handle):
    handle.seek(0)

    try:
        if os.name == "nt":
            msvcrt.locking(
                handle.fileno(),
                msvcrt.LK_NBLCK,
                1,
            )

        else:
            fcntl.flock(
                handle.fileno(),
                fcntl.LOCK_EX | fcntl.LOCK_NB,
            )

    except OSError as error:
        if error.errno in (
            errno.EACCES,
            errno.EAGAIN,
        ):
            raise CollectionAlreadyRunning(
                "An AO3 operation is already "
                "in progress."
            ) from error

        raise


def release_file_lock(handle):
    handle.seek(0)

    if os.name == "nt":
        msvcrt.locking(
            handle.fileno(),
            msvcrt.LK_UNLCK,
            1,
        )

    else:
        fcntl.flock(
            handle.fileno(),
            fcntl.LOCK_UN,
        )


@contextmanager
def collection_lock():
    with LOCK_PATH.open("a+b") as handle:

        acquire_file_lock(handle)

        try:
            yield

        finally:
            release_file_lock(handle)