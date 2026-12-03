import tempfile
from pathlib import Path
import album_media_group
import archive_roulette


def test_partition_small_and_existing_examples():
    assert album_media_group.partition_album_sizes(2) == [2]
    assert album_media_group.partition_album_sizes(3) == [3]
    assert album_media_group.partition_album_sizes(11) == [4, 7]
    assert album_media_group.partition_album_sizes(12) == [8, 4]
    assert album_media_group.partition_album_sizes(13) == [9, 4]
    assert album_media_group.partition_album_sizes(14) == [10, 4]
    assert album_media_group.partition_album_sizes(15) == [10, 5]
    assert album_media_group.verify_partition_examples() == []


def test_existing_active_and_removed_can_be_archived():
    with tempfile.TemporaryDirectory() as td:
        store = archive_roulette.ArchiveRouletteStore(Path(td))
        active = store.add_artist(42, "Artist Active")
        removed = store.add_artist(42, "Artist Removed")
        store.set_status(42, removed["id"], "removed")
        assert store.set_status(42, active["id"], "archived")["status"] == "archived"
        assert store.set_status(42, removed["id"], "archived")["status"] == "archived"
        data = store.load(42)
        assert all(a["status"] == "archived" for a in data["artists"])


def test_result_options_are_preserved():
    source = Path(__file__).with_name("bot.py").read_text(encoding="utf-8")
    start = source.index("def roulette_result_keyboard")
    end = source.index("def roulette_list_keyboard", start)
    block = source[start:end]
    assert 'callback_data=f"arou:status:removed:{artist_id}"' in block
    assert 'callback_data=f"arou:status:archived:{artist_id}"' in block
    assert 'callback_data=f"arou:status:active:{artist_id}"' in block
    assert 'callback_data="arou:spin"' in block
    assert 'callback_data="arou:menu"' in block


def test_media_group_gate_allows_two_tracks():
    source = Path(__file__).with_name("bot.py").read_text(encoding="utf-8")
    assert "if len(targets) < 2:" in source
    assert "برای Media Group حداقل ۲ ترک لازم است" in source
