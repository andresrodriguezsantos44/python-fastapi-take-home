import hashlib
import os
import subprocess
import sys
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psycopg
import pytest
from psycopg import sql

from app.config import settings
from app.ingest.cleaning import HEADER, Record
from app.ingest.loader import LoadError, Staged, Summary, load, stage
from tests.rows import Db, StagedLine, audit, records, staged_lines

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


# --- Merging ------------------------------------------------------------------

NOT_LOADED = ["blank", "duplicate", "invalid", "superseded"]


def events(db: Db) -> list[tuple[int, str, str]]:
    return [(r.source_line, r.event, r.reason) for r in audit(db)]


def test_load_whole_dataset(db: Db) -> None:
    summary = load(db, DATASET)

    assert summary.lines == 10_015
    assert summary.outcomes == {
        "clean": 9_919,
        "corrected": 56,
        "invalid": 25,
        "superseded": 4,
        "duplicate": 8,
        "blank": 3,
    }
    assert summary.loaded == summary.inserted == summary.table_rows == len(records(db)) == 9_975
    assert summary.updated == 0

    # Every line is either a record or an audited exception, and never both.
    loaded_lines = {r.source_line for r in records(db)}
    missing_lines = {r.source_line for r in audit(db) if r.event in NOT_LOADED}
    assert loaded_lines | missing_lines == set(range(2, 10_017))
    assert loaded_lines & missing_lines == set()


def test_every_problem_is_listed_in_the_summary(db: Db) -> None:
    issues = load(db, DATASET).issues
    assert len(issues) == 40
    assert issues == sorted(issues)
    assert (107, "invalid", "Sleep_Hours: -1 is outside 1 to 20") in issues
    assert (3339, "superseded", "Same ID as line 3516, with different values") in issues
    assert (556, "duplicate", "Identical to line 9362") in issues


def test_loading_twice_changes_nothing(db: Db) -> None:
    load(db, DATASET)
    before = records(db), audit(db)

    summary = load(db, DATASET)

    assert (records(db), audit(db)) == before
    assert (summary.inserted, summary.updated, summary.loaded) == (0, 0, 9_975)


def test_audit_keeps_the_original_line(db: Db, tmp_path: Path) -> None:
    lines = [row(1, TAIL.replace(b"Female", b" FEMALE")), b"2,caf\xe9\x00", b""]
    load(db, write(tmp_path, *lines))
    assert [(r.event, r.raw_line) for r in audit(db)] == [
        ("corrected", lines[0]),
        ("invalid", lines[1]),
        ("blank", None),
    ]


def test_last_version_wins(db: Db, tmp_path: Path) -> None:
    older = TAIL.replace(b"40,Female", b"41,Female")
    load(db, write(tmp_path, row(1), row(1, older), row(1)))
    (record,) = records(db)
    assert (record.age, record.source_line) == (40, 4)
    assert events(db) == [
        (2, "duplicate", "Identical to line 4"),
        (3, "superseded", "Same ID as line 4, with different values"),
    ]


def test_rows_that_differ_only_in_format_are_duplicates(db: Db, tmp_path: Path) -> None:
    load(db, write(tmp_path, row(1, TAIL.replace(b"2.5", b" 2.50")), row(1)))
    assert events(db) == [(2, "duplicate", "Identical to line 3")]


def test_invalid_repeat_does_not_replace_a_valid_row(db: Db, tmp_path: Path) -> None:
    load(db, write(tmp_path, row(1), row(1, TAIL.replace(b"40,Female", b"212,Female"))))
    (record,) = records(db)
    assert record.age == 40
    assert [(line, event) for line, event, _ in events(db)] == [(3, "invalid")]


def test_another_file_updates_and_keeps_previous_values(db: Db, tmp_path: Path) -> None:
    load(db, write(tmp_path, row(1), row(2), row(3)))
    old = {r.id: r for r in records(db)}

    # 1 is absent, 2 is unchanged, 3 changes and 4 is new.
    file = write(tmp_path, row(4), row(3, TAIL.replace(b"23.4", b"23.45")), row(2))
    summary = load(db, file)

    assert (summary.inserted, summary.updated, summary.loaded) == (1, 1, 3)
    assert summary.table_rows == 4
    new = {r.id: r for r in records(db)}
    assert (new[1], new[2]) == (old[1], old[2])
    assert str(new[3].bmi) == "23.45"
    assert new[3].source_hash == hashlib.sha256(file.read_bytes()).hexdigest()

    (replaced,) = audit(db)
    assert replaced.event == "replaced"
    assert (replaced.source_hash, replaced.source_line) == (old[3].source_hash, 4)
    assert replaced.previous_values is not None
    assert replaced.previous_values["bmi"] == 23.4


def test_alternating_files_does_not_grow_the_audit(db: Db, tmp_path: Path) -> None:
    for age in (40, 41, 40, 41, 40):
        load(db, write(tmp_path, row(1, TAIL.replace(b"40,Female", b"%d,Female" % age))))
    assert records(db)[0].age == 40
    entries = [r.previous_values for r in audit(db)]
    assert len(entries) == 2
    assert {values["age"] for values in entries if values} == {40, 41}


def test_second_previous_version_is_never_lost(db: Db, tmp_path: Path) -> None:
    """One line has one `replaced` entry, so a different version of it cannot be overwritten."""
    older = row(1, TAIL.replace(b"40,Female", b"41,Female"))
    for line in (row(1), older, row(1)):
        load(db, write(tmp_path, line))
    db.execute("update coffee_records set age = 99")  # same file and line, other values
    before = records(db), audit(db)

    with pytest.raises(LoadError, match="1 record"):
        load(db, write(tmp_path, older))

    assert (records(db), audit(db)) == before


def test_update_is_cancelled_if_the_previous_version_is_not_saved(db: Db, tmp_path: Path) -> None:
    load(db, write(tmp_path, row(1)))
    before = records(db)
    db.execute(
        "create function lose() returns trigger language plpgsql as 'begin return null; end'"
    )
    db.execute(
        "create trigger lose before insert on ingest_audit "
        "for each row when (new.event = 'replaced') execute function lose()"
    )

    with pytest.raises(LoadError, match="1 record"):
        load(db, write(tmp_path, row(1, TAIL.replace(b"40,Female", b"41,Female"))))

    assert records(db) == before


@pytest.mark.parametrize(
    ("table", "body", "error"),
    [
        ("coffee_records", "return null", LoadError),
        ("ingest_audit", "return null", LoadError),
        ("coffee_records", "raise 'disk full'", psycopg.Error),
    ],
    ids=["record-lost", "audit-lost", "database-error"],
)
def test_incomplete_load_is_rolled_back(
    db: Db, tmp_path: Path, table: str, body: str, error: type[Exception]
) -> None:
    # A trigger that drops (or refuses) one row stands for any way of losing data.
    db.execute(
        sql.SQL("create function lose() returns trigger language plpgsql as {}").format(
            sql.Literal(f"begin if new.source_line = 3 then {body}; end if; return new; end")
        )
    )
    db.execute(
        sql.SQL(
            "create trigger lose before insert on {} for each row execute function lose()"
        ).format(sql.Identifier(table))
    )
    second = row(2) if table == "coffee_records" else b"not,valid"

    with pytest.raises(error):
        load(db, write(tmp_path, row(1), second))

    assert records(db) == []
    assert audit(db) == []


def test_simultaneous_loads_wait_for_each_other(committed_db: str, tmp_path: Path) -> None:
    file = write(tmp_path, row(1))

    def run() -> Summary:
        with psycopg.connect(committed_db) as conn:
            return load(conn, file)

    with ThreadPoolExecutor() as executor, psycopg.connect(committed_db) as monitor:
        # The outer transaction keeps the first load uncommitted, and so its lock held.
        with psycopg.connect(committed_db) as first, first.transaction():
            load(first, file)
            second = executor.submit(run)
            waiting = "select 1 from pg_locks where locktype = 'advisory' and not granted"
            for _ in range(100):
                if monitor.execute(waiting).fetchone():
                    break
                monitor.rollback()
                time.sleep(0.05)
            else:
                pytest.fail("the second load did not wait for the first one")
            assert not second.done()
        assert second.result(timeout=10).inserted == 0


# --- Command line -------------------------------------------------------------


def run_cli(
    path: Path, database_url: str = settings.database_url, encoding: str = "utf-8"
) -> subprocess.CompletedProcess[str]:
    # The same command as `make load`, so its imports are tested too.
    return subprocess.run(
        [sys.executable, "scripts/load_data.py", str(path)],
        cwd=ROOT,
        env=os.environ | {"DATABASE_URL": database_url, "PYTHONIOENCODING": encoding},
        capture_output=True,
        text=True,
        timeout=60,
    )


@pytest.mark.parametrize("kind", ["missing", "wrong-header"])
def test_cli_fails_and_changes_nothing(committed_db: str, tmp_path: Path, kind: str) -> None:
    file = tmp_path / "nope.csv"
    if kind == "wrong-header":
        file = write(tmp_path, row(1), header=b"a,b,c")

    result = run_cli(file, committed_db)

    assert result.returncode == 1
    assert result.stderr.startswith("Error: ")
    assert "Traceback" not in result.stderr
    with psycopg.connect(committed_db) as conn:
        assert conn.execute("select 1 from coffee_records").fetchall() == []
        assert conn.execute("select 1 from ingest_audit").fetchall() == []


def test_cli_loads_and_prints_the_summary(committed_db: str) -> None:
    result = run_cli(DATASET, committed_db)

    assert result.returncode == 0, result.stderr
    output = " ".join(result.stdout.split())
    for expected in (
        "Lines read 10,015",
        "Loaded 9,975 (9,975 new, 0 updated, 0 unchanged; 56 after a format fix)",
        "Invalid 25",
        "Superseded 4",
        "Duplicate 8",
        "Blank 3",
        "Rows in coffee_records: 9,975",
        "Line 107 invalid Sleep_Hours: -1 is outside 1 to 20",
    ):
        assert expected in output
    with psycopg.connect(committed_db) as conn:
        assert conn.execute("select count(*) from coffee_records").fetchone() == (9_975,)


def test_cli_summary_survives_a_terminal_without_unicode(committed_db: str, tmp_path: Path) -> None:
    file = write(tmp_path, row(1), row(2, TAIL.replace(b"Female", "Señora".encode())))

    result = run_cli(file, committed_db, encoding="ascii")

    assert result.returncode == 0, result.stderr
    assert r"'Se\xf1ora' is not one of" in result.stdout


def test_cli_reports_an_unreachable_database(tmp_path: Path) -> None:
    result = run_cli(write(tmp_path, row(1)), "postgresql://postgres@localhost:1/coffee")
    assert result.returncode == 1
    assert result.stderr.startswith("Error: ")
    assert "Traceback" not in result.stderr
