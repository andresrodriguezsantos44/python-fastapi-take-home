import hashlib
from collections import Counter
from pathlib import Path

import pytest

from app.ingest.cleaning import HEADER, Record
from app.ingest.loader import LoadError, Staged, stage
from tests.rows import Db, StagedLine, staged_lines

ROOT = Path(__file__).parent.parent
DATASET = ROOT / "data" / "coffee_health_raw.csv"

HEADER_LINE = ",".join(HEADER).encode()
TAIL = b"40,Female,Germany,2.5,240.1,7.5,Good,23.4,70,Low,3.5,None,Office,0,1"


def row(id: int, tail: bytes = TAIL) -> bytes:
    return f"{id},".encode() + tail


def write(path: Path, *lines: bytes, header: bytes = HEADER_LINE) -> Path:
    file = path / "input.csv"
    file.write_bytes(b"\n".join([header, *lines, b""]))
    return file


def test_stages_one_row_per_line(db: Db, tmp_path: Path) -> None:
    italy = TAIL.replace(b"Germany", b" Italy ")
    invalid = TAIL.replace(b"40,Female", b"212,Female")
    file = write(tmp_path, row(1), row(2, italy), row(3, invalid), b"")

    staged = stage(db, file)

    assert staged == Staged(source_hash=hashlib.sha256(file.read_bytes()).hexdigest(), lines=4)
    assert staged_lines(db) == [
        StagedLine(2, "clean", None, row(1), 1, "Germany"),
        StagedLine(3, "corrected", "Country: ' Italy ' -> 'Italy'", row(2, italy), 2, "Italy"),
        StagedLine(4, "invalid", "Age: 212 is outside 18 to 110", row(3, invalid), None, None),
        StagedLine(5, "blank", "Empty line", None, None, None),
    ]
    columns = [column.name for column in db.execute("select * from staging").description or []]
    assert columns[-len(Record._fields) :] == list(Record._fields)


def test_several_reasons_are_kept(db: Db, tmp_path: Path) -> None:
    stage(db, write(tmp_path, b"x," + TAIL.replace(b"40,Female", b",Female")))
    (staged,) = staged_lines(db)
    assert staged.reason == "ID: 'x' is not a whole number; Age: missing"


@pytest.mark.parametrize(
    "damaged",
    [
        row(2).replace(b"Germany", b'"Germany'),
        row(2).replace(b"Germany", b"Ger\x00many"),
        row(2).replace(b"Germany", b"Espa\xf1a"),
        b"2,40",
        b"\\.",  # COPY's own end-of-data marker
        b"2\t\\N\t\\x",
    ],
    ids=["unclosed-quote", "null-byte", "latin-1", "truncated", "copy-marker", "copy-escapes"],
)
def test_damaged_line_does_not_stop_the_next_ones(db: Db, tmp_path: Path, damaged: bytes) -> None:
    stage(db, write(tmp_path, row(1), damaged, row(3)))
    rows = staged_lines(db)
    assert [r.outcome for r in rows] == ["clean", "invalid", "clean"]
    assert rows[1].raw_line == damaged


@pytest.mark.parametrize("bom", [b"", b"\xef\xbb\xbf"], ids=["no-bom", "bom"])
@pytest.mark.parametrize("ending", [b"\n", b"\r\n"], ids=["lf", "crlf"])
@pytest.mark.parametrize("last", [True, False], ids=["final-newline", "no-final-newline"])
def test_file_variants(db: Db, tmp_path: Path, bom: bytes, ending: bytes, last: bool) -> None:
    file = tmp_path / "input.csv"
    file.write_bytes(bom + ending.join([HEADER_LINE, row(1), row(2)]) + (ending if last else b""))
    assert stage(db, file).lines == 2
    assert [(r.id, r.raw_line) for r in staged_lines(db)] == [(1, row(1)), (2, row(2))]


def test_header_only_file_has_no_rows(db: Db, tmp_path: Path) -> None:
    assert stage(db, write(tmp_path)).lines == 0


def test_whole_dataset(db: Db) -> None:
    assert stage(db, DATASET).lines == 10_015
    # 12 repeated rows are still here: they are resolved when merging.
    assert Counter(line.outcome for line in staged_lines(db)) == {
        "clean": 9_931,
        "corrected": 56,
        "invalid": 25,
        "blank": 3,
    }


# --- Files that cannot be loaded at all ---------------------------------------

BAD_HEADERS = {
    "empty": b"",
    "missing-column": b",".join(HEADER_LINE.split(b",")[:-1]),
    "reordered": b",".join(reversed(HEADER_LINE.split(b","))),
    "data-first": row(1),
    "binary": b"\x89PNG\xff\x00",
    "unclosed-quote": b'"' + HEADER_LINE,
    "huge": b"x" * 5_000_000,
}


@pytest.mark.parametrize("header", BAD_HEADERS.values(), ids=BAD_HEADERS)
def test_wrong_header(db: Db, tmp_path: Path, header: bytes) -> None:
    with pytest.raises(LoadError, match="header") as error:
        stage(db, write(tmp_path, row(1), header=header))
    assert len(str(error.value)) < 1000


def test_empty_file(db: Db, tmp_path: Path) -> None:
    file = tmp_path / "input.csv"
    file.touch()
    with pytest.raises(LoadError, match="header"):
        stage(db, file)


def test_missing_file(db: Db, tmp_path: Path) -> None:
    with pytest.raises(LoadError, match=r"nope\.csv"):
        stage(db, tmp_path / "nope.csv")
    with pytest.raises(LoadError):
        stage(db, tmp_path)  # a directory
