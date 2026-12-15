from pathlib import Path

from reelbox.watch import FolderWatcher


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


def _watcher(folder: Path, settle_s: float = 5.0) -> tuple[FolderWatcher, Clock]:
    clock = Clock()
    return FolderWatcher(folder, settle_s, clock), clock


def test_video_is_ready_only_after_it_stops_changing(tmp_path: Path) -> None:
    watcher, clock = _watcher(tmp_path)
    video = tmp_path / "talk.mp4"
    video.write_bytes(b"x" * 10)
    assert watcher.poll() == [] and watcher.settling == [video]
    clock.now += 3
    with video.open("ab") as f:  # still being copied
        f.write(b"x" * 10)
    assert watcher.poll() == []
    clock.now += 4  # 4 s unchanged: not yet
    assert watcher.poll() == []
    clock.now += 1
    assert watcher.poll() == [video] and watcher.settling == []


def test_each_file_is_handed_out_once_until_it_changes(tmp_path: Path) -> None:
    watcher, clock = _watcher(tmp_path, settle_s=0)
    video = tmp_path / "talk.MOV"
    video.write_bytes(b"x" * 10)
    assert watcher.poll() == [video]
    clock.now += 60
    assert watcher.poll() == []
    video.write_bytes(b"y" * 20)  # copied over again
    assert watcher.poll() == [video]


def test_removed_and_readded_file_is_handed_out_again(tmp_path: Path) -> None:
    watcher, _ = _watcher(tmp_path, settle_s=0)
    video = tmp_path / "talk.mp4"
    video.write_bytes(b"x" * 10)
    assert watcher.poll() == [video]
    video.unlink()
    assert watcher.poll() == []
    video.write_bytes(b"x" * 10)
    assert watcher.poll() == [video]


def test_ignores_hidden_files_non_videos_folders_and_empty_files(tmp_path: Path) -> None:
    watcher, _ = _watcher(tmp_path, settle_s=0)
    (tmp_path / ".talk.mp4").write_bytes(b"x")  # e.g. a hidden partial copy
    (tmp_path / "notes.txt").write_text("hi")
    (tmp_path / "talk.mp4.part").write_bytes(b"x")
    (tmp_path / "sub.mp4").mkdir()
    (tmp_path / "sub.mp4" / "inner.mp4").write_bytes(b"x")  # only the top level is watched
    (tmp_path / "empty.mp4").write_bytes(b"")  # a copy that has only just started
    assert watcher.poll() == []
    assert watcher.settling == [tmp_path / "empty.mp4"]


def test_ready_files_come_in_name_order(tmp_path: Path) -> None:
    watcher, _ = _watcher(tmp_path, settle_s=0)
    for name in ["b.mp4", "a.mkv", "c.webm"]:
        (tmp_path / name).write_bytes(b"x")
    assert [p.name for p in watcher.poll()] == ["a.mkv", "b.mp4", "c.webm"]
