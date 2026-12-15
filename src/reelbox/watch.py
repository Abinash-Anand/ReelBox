"""Find recordings in a watch folder that are ready to use (no longer being copied)."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from reelbox.stages.ingest import VIDEO_SUFFIXES

# (size in bytes, newest modification time in ns, number of files): something that keeps all
# three is no longer being written. A subfolder sums its videos.
Snapshot = tuple[int, int, int]


@dataclass
class _Seen:
    snapshot: Snapshot
    since: float  # clock time when this snapshot was first seen


def videos_in(folder: Path) -> list[Path]:
    """The videos directly inside `folder`, in name order (hidden files left out)."""
    return sorted(
        p for p in folder.iterdir()
        if not p.name.startswith(".") and p.suffix.lower() in VIDEO_SUFFIXES and p.is_file()
    )


class FolderWatcher:
    """Hands out each video in `folder`, and each subfolder of videos (one Reel from all its
    clips), once it has stayed unchanged for `settle_s`.

    Hidden entries, non-videos and the `skip` folders (e.g. done/) are ignored. Something
    handed out once is handed out again only if it changes (copied over again).
    """

    def __init__(
        self, folder: Path, settle_s: float, clock: Callable[[], float] = time.monotonic,
        skip: tuple[str, ...] = (),
    ) -> None:
        self.folder = folder
        self.settle_s = settle_s
        self.skip = set(skip)
        self._clock = clock
        self._seen: dict[Path, _Seen] = {}
        self._handed_out: dict[Path, Snapshot] = {}

    def _videos(self) -> dict[Path, Snapshot]:
        found: dict[Path, Snapshot] = {}
        for path in self.folder.iterdir():
            if path.name.startswith("."):
                continue
            try:
                if path.is_dir():
                    if path.name in self.skip:
                        continue
                    stats = [v.stat() for v in videos_in(path)]
                    if stats:
                        found[path] = (sum(st.st_size for st in stats),
                                       max(st.st_mtime_ns for st in stats), len(stats))
                elif path.suffix.lower() in VIDEO_SUFFIXES and path.is_file():
                    stat = path.stat()
                    found[path] = (stat.st_size, stat.st_mtime_ns, 1)
            except OSError:  # removed or renamed while we looked
                continue
        return found

    def poll(self) -> list[Path]:
        """Videos that became ready since the last poll, in name order."""
        now = self._clock()
        current = self._videos()
        for gone in set(self._seen) - set(current):
            del self._seen[gone]
        for gone in set(self._handed_out) - set(current):
            del self._handed_out[gone]
        ready: list[Path] = []
        for path, snapshot in sorted(current.items()):
            if self._handed_out.get(path) == snapshot:
                continue
            seen = self._seen.get(path)
            if seen is None or seen.snapshot != snapshot:
                self._seen[path] = seen = _Seen(snapshot, now)
            if snapshot[0] > 0 and now - seen.since >= self.settle_s:
                ready.append(path)
                self._handed_out[path] = snapshot
                del self._seen[path]
        return ready

    @property
    def settling(self) -> list[Path]:
        """Videos seen but not yet ready (still changing, or not unchanged long enough)."""
        return sorted(self._seen)


def move_to_done(video: Path, done_dir: Path) -> Path:
    """Move `video` (a file or a folder of clips) into `done_dir` and return its new path.
    Never overwrites anything there: a name already taken gets a number (talk-2.mp4)."""
    done_dir.mkdir(exist_ok=True)
    target = done_dir / video.name
    n = 2
    while target.exists():
        target = done_dir / f"{video.stem}-{n}{video.suffix}"
        n += 1
    return video.rename(target)
