"""The notes for the next model have one section for the last saved step, also in older files."""

from pathlib import Path

from harnass.engine.archive import ChunkArchiver
from harnass.storage import WorkspaceLayout
from harnass.models import ArchiveChunkRecord


def test_a_file_of_an_earlier_version_gets_the_new_heading_once(tmp_path: Path) -> None:
    layout = WorkspaceLayout(tmp_path, global_config_dir=tmp_path / "global")
    layout.ensure_initialized()
    layout.handoff_path.write_text("# Notes\n\nKeep me.\n\n## Latest Subtask Checkpoint\n- old\n")
    record = ArchiveChunkRecord.model_construct(
        file_path="a.md", turn_start=1, turn_end=2, line_count=3, summary="Done", metadata={}
    )
    ChunkArchiver._update_handoff_for_checkpoint(None, layout, record, "")  # type: ignore[arg-type]
    text = layout.handoff_path.read_text()
    assert "Keep me." in text and "- old" not in text
    assert text.count("## Last saved step") == 1 and "Latest Subtask" not in text
