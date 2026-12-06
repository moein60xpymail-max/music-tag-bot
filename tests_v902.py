import ast
from pathlib import Path

SOURCE = Path(__file__).with_name("bot.py").read_text(encoding="utf-8")
TREE = ast.parse(SOURCE)

def fn(name):
    return next(n for n in TREE.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) and n.name == name)

def test_auto_archive_uses_standard_and_other_album_filename_rules():
    src = ast.get_source_segment(SOURCE, fn("auto_archive_worker"))
    assert "generate_filename(" in src
    assert "generate_other_album_filename(" in src
    assert "filename=output_name" in src

def test_thumbnail_upload_stream_is_recreated_for_each_retry():
    src = ast.get_source_segment(SOURCE, fn("auto_archive_worker"))
    assert "telegram_thumb_bytes = prepared_thumb.getvalue()" in src
    assert "thumb_upload = BytesIO(telegram_thumb_bytes)" in src
    assert src.index("thumb_upload = BytesIO(telegram_thumb_bytes)") > src.index("while True:")

def test_start_from_beginning_resets_queue_and_forces_fresh_delivery():
    src = ast.get_source_segment(SOURCE, fn("button_handler"))
    assert 'queued_item["status"] = "pending"' in src
    assert 'archive_state["force_rearchive"] = True' in src
    worker = ast.get_source_segment(SOURCE, fn("auto_archive_worker"))
    assert "if not force_rearchive:" in worker
