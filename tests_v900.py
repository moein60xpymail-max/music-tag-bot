import ast
import re
from pathlib import Path

SOURCE = Path(__file__).with_name("bot.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)


def function_node(name):
    return next(n for n in TREE.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)


def test_other_album_protects_only_three_fields():
    node = function_node("apply_other_album_defaults")
    source = ast.get_source_segment(SOURCE, node)
    assert 'protected = {"album", "track", "albumartist"}' in source
    assert '"disc"' not in source.split("protected =", 1)[1].splitlines()[0]
    assert '"year"' not in source.split("protected =", 1)[1].splitlines()[0]


def test_scanner_uses_user_threshold():
    resolver = function_node("resolve_archive_with_priority")
    assert any(arg.arg == "threshold" for arg in resolver.args.args)
    assert "_is_exact_match(analysis, kept_an, threshold)" in ast.get_source_segment(SOURCE, resolver)
    worker = function_node("audio_scanner_worker")
    assert "threshold=load_scanner_threshold(user_id)" in ast.get_source_segment(SOURCE, worker)


def test_auto_archive_has_manual_and_automatic_modes():
    keyboard = ast.get_source_segment(SOURCE, function_node("archive_intake_mode_keyboard"))
    assert "arch:mode:auto" in keyboard
    assert "arch:mode:manual" in keyboard
    worker = ast.get_source_segment(SOURCE, function_node("auto_archive_worker"))
    assert "send_audio" in worker
    assert "save_queue_state" in worker
    assert "outcomes[\"failed\"]" in worker


def test_other_album_classification_rules_are_present():
    node = function_node("_archive_other_album")
    src = ast.get_source_segment(SOURCE, node)
    assert "normalize_name(album) != normalize_name(title)" in src
    assert "2 <= track_no <= 30" in src
    assert "target_names & album_names" in src
