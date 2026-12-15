from pathlib import Path

import pytest
from pydantic import ValidationError

from reelbox.contracts import WatchStyle
from reelbox.watch import FolderWatcher, move_to_done, videos_in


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
    (tmp_path / "notes").mkdir()
    (tmp_path / "notes" / "todo.txt").write_text("a folder without videos")
    (tmp_path / "empty.mp4").write_bytes(b"")  # a copy that has only just started
    assert watcher.poll() == []
    assert watcher.settling == [tmp_path / "empty.mp4"]


def test_a_subfolder_of_clips_is_one_item_once_all_clips_settle(tmp_path: Path) -> None:
    watcher, clock = _watcher(tmp_path, settle_s=5)
    walk = tmp_path / "winter-walk"
    walk.mkdir()
    (walk / "a.mp4").write_bytes(b"x" * 10)
    assert watcher.poll() == []
    clock.now += 3
    (walk / "b.mp4").write_bytes(b"y" * 10)  # still copying clips: starts settling again
    assert watcher.poll() == []
    clock.now += 4
    assert watcher.poll() == []
    clock.now += 2
    assert watcher.poll() == [walk]
    assert videos_in(walk) == [walk / "a.mp4", walk / "b.mp4"]


def test_done_folder_is_not_watched(tmp_path: Path) -> None:
    watcher = FolderWatcher(tmp_path, 0, clock=lambda: 0.0, skip=("done",))
    (tmp_path / "done").mkdir()
    (tmp_path / "done" / "old.mp4").write_bytes(b"x")
    assert watcher.poll() == []


def test_ready_files_come_in_name_order(tmp_path: Path) -> None:
    watcher, _ = _watcher(tmp_path, settle_s=0)
    for name in ["b.mp4", "a.mkv", "c.webm"]:
        (tmp_path / name).write_bytes(b"x")
    assert [p.name for p in watcher.poll()] == ["a.mkv", "b.mp4", "c.webm"]


def test_move_to_done_never_overwrites(tmp_path: Path) -> None:
    done = tmp_path / "done"
    first, second, third = (tmp_path / "talk.mp4", tmp_path / "x" / "talk.mp4",
                            tmp_path / "y" / "talk.mp4")
    for path, data in [(first, b"1"), (second, b"2"), (third, b"3")]:
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(data)
    assert move_to_done(first, done) == done / "talk.mp4"
    assert move_to_done(second, done) == done / "talk-2.mp4"
    assert move_to_done(third, done) == done / "talk-3.mp4"
    assert [(done / n).read_bytes() for n in ["talk.mp4", "talk-2.mp4", "talk-3.mp4"]] == [
        b"1", b"2", b"3"]
    assert not first.exists()


@pytest.mark.parametrize("name", ["../elsewhere", "a/b", "..", "C:"])
def test_done_folder_must_be_a_plain_name(name: str) -> None:
    with pytest.raises(ValidationError, match="plain folder name"):
        WatchStyle(poll_interval_s=2, settle_s=5, done_folder=name)
