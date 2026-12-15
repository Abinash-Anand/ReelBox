"""Find recordings in a watch folder that are ready to use (no longer being copied)."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from reelbox.stages.ingest import VIDEO_SUFFIXES

# (size in bytes, modification time in ns): a file that keeps both is no longer being written.
Snapshot = tuple[int, int]


@dataclass
class _Seen:
    snapshot: Snapshot
    since: float  # clock time when this snapshot was first seen


class FolderWatcher:
    """Hands out each video in `folder` once it has stayed unchanged for `settle_s`.

    Only the top level of the folder is looked at; hidden files and non-videos are ignored.
    A file handed out once is handed out again only if it changes (copied over again).
    """

    def __init__(
        self, folder: Path, settle_s: float, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.folder = folder
        self.settle_s = settle_s
        self._clock = clock
        self._seen: dict[Path, _Seen] = {}
        self._handed_out: dict[Path, Snapshot] = {}

    def _videos(self) -> dict[Path, Snapshot]:
        found: dict[Path, Snapshot] = {}
        for path in self.folder.iterdir():
            if path.name.startswith(".") or path.suffix.lower() not in VIDEO_SUFFIXES:
                continue
            try:
                if not path.is_file():
                    continue
                stat = path.stat()
            except OSError:  # removed or renamed while we looked
                continue
            found[path] = (stat.st_size, stat.st_mtime_ns)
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
    """Move `video` into `done_dir` and return its new path. Never overwrites a file there:
    a name already taken gets a number (talk.mp4 -> talk-2.mp4)."""
    done_dir.mkdir(exist_ok=True)
    target = done_dir / video.name
    n = 2
    while target.exists():
        target = done_dir / f"{video.stem}-{n}{video.suffix}"
        n += 1
    return video.rename(target)
