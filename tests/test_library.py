"""One library layout for every grade, and moving the first version's Grade 9 folders into it."""

from ai_tutor import db, ingest


def test_migrate_moves_grade_9_folders_and_keeps_book_ids(tmp_path):
    db.init()
    for folder in ("math", "science", "advanced/math"):
        (tmp_path / folder).mkdir(parents=True)
        (tmp_path / folder / "iemh101.pdf").write_bytes(b"%PDF")
    (tmp_path / "Class4" / "evs").mkdir(parents=True)
    with db.tx() as conn:
        conn.execute("DELETE FROM books WHERE path LIKE ?", (f"{tmp_path}%",))
        ids = [conn.execute("INSERT INTO books (path, sha256, subject, track, title, ingested_at) VALUES (?, '', ?, ?, '', '')",
                            (path, subject, track)).lastrowid
               for path, subject, track in ((f"{tmp_path}/math/iemh101.pdf", "math", "standard"),
                                            (f"{tmp_path}/advanced/math/MathsAd.pdf#1", "math", "advanced"),
                                            (f"{tmp_path}/mathematics/other.pdf", "math", "standard"))]

    assert {d.name for d in ingest.legacy_folders(tmp_path)} == {"math", "science", "advanced"}
    moved = ingest.migrate_library(tmp_path)

    assert len(moved) == 3 and not ingest.legacy_folders(tmp_path)
    assert (tmp_path / "Class9" / "math" / "iemh101.pdf").exists()
    assert (tmp_path / "Class9" / "advanced" / "math" / "iemh101.pdf").exists()
    with db.tx() as conn:
        paths = [conn.execute("SELECT path FROM books WHERE id = ?", (i,)).fetchone()[0] for i in ids]
    assert paths == [f"{tmp_path}/Class9/math/iemh101.pdf", f"{tmp_path}/Class9/advanced/math/MathsAd.pdf#1",
                     f"{tmp_path}/mathematics/other.pdf"]  # a folder that merely starts with "math" is left alone
    assert ingest.migrate_library(tmp_path) == []  # running it again does nothing
