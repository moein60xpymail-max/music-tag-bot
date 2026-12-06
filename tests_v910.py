import ast
import io
import re
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

ROOT = Path(__file__).parent
SOURCE = (ROOT / "bot.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)


def function(name):
    return next(
        node for node in TREE.body
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name
    )


def function_source(name):
    return ast.get_source_segment(SOURCE, function(name))


def test_version_is_consistent_in_runtime_config_and_release_notes():
    config = (ROOT / "config.py").read_text(encoding="utf-8")
    assert 'VERSION = "v9.1.0"' in SOURCE
    assert 'VERSION = "9.1.0"' in config
    assert 'CommandHandler("poster", poster_command)' in SOURCE
    assert 'BotCommand("poster", "🖼️ ساخت پوستر آرتیست")' in SOURCE
    assert "VERSION_CHANGES = [" in SOURCE
    assert (ROOT / "CHANGELOG_v9.1.0.md").exists()


def test_artist_mapping_runs_only_in_auto_archive_before_defaults_and_filenames():
    worker = function_source("auto_archive_worker")
    assert "load_artist_mappings(user_id)" in worker
    assert "map_artist_value(" in worker
    assert worker.index("map_artist_value(") < worker.index("apply_defaults_to_file(")
    assert worker.index("apply_defaults_to_file(") < worker.index("generate_filename(")
    assert "Artist Mapping" not in function_source("receive_audio")


def test_artist_mapping_matches_case_insensitively_and_preserves_unmatched_collaborators():
    wanted = {"split_artists", "_mapping_key", "map_artist_value"}
    namespace = {"re": re, "List": list}
    for node in TREE.body:
        if isinstance(node, ast.FunctionDef) and node.name in wanted:
            exec(compile(ast.Module(body=[node], type_ignores=[]), "<mapping-test>", "exec"), namespace)
    rules = [{"alias": "saretan", "canonical": "Saretan Official"}]
    mapped, count = namespace["map_artist_value"]("SARETAN & Hichkas", rules)
    assert mapped == "Saretan Official , Hichkas"
    assert count == 1
    mapped2, count2 = namespace["map_artist_value"]("Saretan", rules)
    assert mapped2 == "Saretan Official"
    assert count2 == 1


def test_artist_mapping_storage_is_per_user_and_conflicts_are_checked():
    assert "store[str(user_id)] = rows" in function_source("save_artist_mappings")
    text_flow = function_source("receive_text")
    assert "conflicts = []" in text_flow
    assert "artistmap:delete:" in function_source("button_handler")
    assert "artistmap:edit:" in function_source("button_handler")


def test_mapping_is_separate_from_album_mode_convert_artist():
    text_flow = function_source("receive_text")
    assert 'if waiting == "cvartist_replace":' in text_flow
    assert 'new_artist = artist.replace(find_text, replace_text)' in text_flow
    assert "map_artist_value" not in text_flow


def test_poster_outputs_two_distinct_4_by_5_images():
    wanted = {"_poster_font", "_draw_centered", "create_artist_poster"}
    namespace = {
        "re": re, "Image": Image, "ImageDraw": ImageDraw,
        "ImageFont": ImageFont, "ImageOps": ImageOps, "__file__": str(ROOT / "bot.py"),
        "Path": Path,
    }
    for node in TREE.body:
        if isinstance(node, ast.FunctionDef) and node.name in wanted:
            exec(compile(ast.Module(body=[node], type_ignores=[]), "<poster-test>", "exec"), namespace)
    photo = Image.new("RGB", (800, 800), (80, 60, 120))
    source = io.BytesIO()
    photo.save(source, format="JPEG")
    full = namespace["create_artist_poster"](source.getvalue(), "آرش سرطان", False)
    playnist = namespace["create_artist_poster"](source.getvalue(), "آرش سرطان", True)
    assert Image.open(io.BytesIO(full)).size == (1080, 1350)
    assert Image.open(io.BytesIO(playnist)).size == (1080, 1350)
    assert full != playnist


def test_poster_uses_current_user_destination_and_fixed_playnist_link():
    assert 'channel_repo.get_repo_channel(DATA_DIR, uid, "dest")' in function_source("receive_text")
    assert 'PLAYNIST_URL = "https://t.me/Nistplay"' in SOURCE
    assert "create_chat_invite_link" in function_source("get_destination_join_url")
    assert "invite_cache" in function_source("get_destination_join_url")
    assert "poster:close" in function_source("button_handler")


def test_archive_menu_has_artist_mapping_and_poster_is_slash_only():
    assert 'callback_data="artistmap:menu"' in function_source("archive_keyboard")
    assert 'CommandHandler("poster", poster_command)' in SOURCE
    assert 'callback_data="poster:menu"' not in SOURCE


def test_version_command_displays_version_changes():
    version_fn = function_source("version_command")
    assert "{VERSION}" in version_fn
    assert "VERSION_CHANGES" in version_fn
