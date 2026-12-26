"""Release A2: shipped-migration integrity and fresh-boot compatibility.

Release A (deploy run 48237903920, 2026-12-09) was refused by the R6 overlap
gate before any database mutation: ``61e59cfd56b0: modified after it
shipped``. The Support store revision ran in production with the composed
release (serving revision 286a74dd, tree 664ed4b8) and was then edited for the
FD-4 fresh-boot path. CI's repository gate pins only pre-R6 history
(``HISTORICAL_BASELINE``) and reviewed DDL, so it could not see the edit.

``SHIPPED_AT_SERVING`` pins every migration file of the verified serving
revision (the deploy log's ``serving-revision`` and ``rollback-verified``
lines). The digests are ``migration_expand_contract.normalized_digest``, the
function the deploy-time overlap gate compares with. Extend the pins when a
later release becomes the serving revision; never edit one.

Fresh databases build current models first (app/db_init.py). The later FD-4
column is dropped from a table that boot just created (empty) before the
replay, so the shipped verify-or-create revision sees its own shape and
b4e32c7d9a61 adds the column again.
"""
import ast
import shutil
import sys
from pathlib import Path

import pytest
import sqlalchemy as sa

ROOT = Path(__file__).resolve().parents[1]
VERSIONS = ROOT / "migrations" / "versions"
sys.path.insert(0, str(ROOT / "scripts"))
import migration_expand_contract as mec  # noqa: E402
import r6_deploy_transaction as tx  # noqa: E402

SERVING_REVISION = "286a74dd2820b89c1202966f094f74eba7533eb2"
SERVING_TREE = "664ed4b80d51f25110bc99e0bfb948a9c8053def"
SUPPORT_STORE = "61e59cfd56b0"
FD4 = "b4e32c7d9a61"
V12_10 = "8cd4850fe042"  # V12-10 split preference (expand, after FD4)
REPEAT_KEY = "d4b7e19c5a26"  # mobile renewal repeat key (expand, after V12-10)
HEAD = REPEAT_KEY
COLUMN = "health_consent_version"

SHIPPED_AT_SERVING = {
    "19cb998acd2f": "815c0f47e9e1b4c081bfafa6dc209ee50ee03c62266355b33ea389f60c8d600b",
    "47742cf2ff11": "c4802936d5a685369a9a9dd6764d2fa8d6cc4f476ab0c216df299ac9e2dec835",
    "54f2eb195404": "2938eba4399ad5f97d76f366078a02672814fcc85b85884237293508248fa732",
    "5cc5aa7e47ba": "f4a57d4ce1ef734085d6137df89465f499e4ae5724e6063f50cf80bfec156d10",
    "61e59cfd56b0": "da9f2f9b21837240d9dbe37fff098554be13b8083485f2af11dfbcff58209987",
    "6e25ecb68c09": "100eba18b54c4d0d47d1cea08193ba2e6588eb5494a9109b34b40bf3a5c66b9c",
    "7c22e53a6fbc": "fc9aef630e89beca70ce4698497966ff6f289599aa44b7f874ff3494907d487d",
    "9be792c80008": "a03246bc17e14ad800ff14a687f734b91791d3e14204fdd9783c7b4bf97ac887",
    "a1b2c3d4e5f6": "663cc45a019cc6f01f96ff724adbf65fa22be05080fd6f189e24e15c3211c6c6",
    "a4d6f8b0c2e1": "2c30a8410679d5d3c9cb61a418ff98b90116d6cbc49dd37da329d74865b07376",
    "a6b7c8d9e0f1": "ed756a8090f1087e4c1c88b1941b3d08fc81f837bf7ca02576ee958795291f82",
    "a7b8c9d0e1f2": "421ed258835f05581ecde38c33b0cf78456f749e02ed98c8c2b204d9834b7cfa",
    "a7d3c9e1f2b4": "1ec89a9db7d027faa35cb274232bf34d74aea0fe9248c14cba02165e3a681a9f",
    "a994f9bed783": "a093dd15f9502cf30e5e867b6683df52fccc3d5995566f81e38e72a41682c858",
    "a9c1d2e3f4b5": "1785e36c4258d0cfa75b8424bce80d24d4127d3c80ce119d256e225f8cad0ff9",
    "aa11bb22cc33": "64fa2fbebd5c269969ed2c18df0fc1be53125c14c87eae6e9de7b8c3fe7c886d",
    "aa77bb88cc99": "4ea0401d1b9e468399d518125c74a9dc79947f252d1a4fc82ca99484e3d8068f",
    "ab12cd34ef56": "851226dcfdb68b238594fd8151753a45ba9e5a902db8cbb85c8f532c6dc4fd5f",
    "ad17de1e0001": "6b70dd4b51e1678d6e719ed5d3b05897195213ace5a788c74d4d6ecf58ffdb2c",
    "b0d3e4f5a6b7": "cac50a2b4c534638aabd2fba3084a42c17e8bbaedb74c82492c5a6506d56a4f8",
    "b1a8c9d0e1f2": "5944daa35bac0103ac67cbc9e0e407a8117207e0cdf171a690ae786d007a4722",
    "b1c2d3e4f5a6": "48224c8565dc5542c3bbbb19a8665efd98e27fadb64c47a0fc545ffa1dd010e8",
    "b1e4f5a6c7d8": "a3ec60ae51655f4703b540b38f55f5e1b918f2186384edd54102289c198334d4",
    "b2c3d4e5f6a7": "2a30227c4f57b9addfff4a21fcf1b751967592a04643c4e1dc5a9b148bfed3ee",
    "b3c4d5e6f7a8": "6fdf0a5ffbcbbf464302f43e51ac22488c9250f39e5c9844c55287a5004f7bbf",
    "b5e7a9c1d3f0": "1b58b22c220cae001d7f4d7300a41309ee167f1fa413617715ba0a5cfcb44ce6",
    "b7c8d9e0f1a2": "2de281e02d30651d3c939ce2a8c6bf8a06a417d1fc9d4ea6c7051ea1a3089965",
    "b7d2e9f4a1c3": "e363714301aa9e4e61d09bf672975066f61b1bba2bc8b93010c6cc73eee6abc8",
    "b8c9d0e1f2a3": "2e9dbbb6f1a44a6ca82563340d5fb73c6d5a30bfd99d8983ba876d8d74b1686e",
    "bb22cc33dd44": "8f45fc0782765a652dfe58177deef7996f1f3f2da0f90bb871181551ea6f1ce3",
    "bb88cc99dd00": "bbb28023d78cf202a8fe066aa8f58179de3f8690ceb0b68ee059e6b15d2eea25",
    "c1d2e3f4a5b6": "7644f76d3780939c263f67852c064ebc0ad86294959535d5d1d3dc24ae5fbaae",
    "c2b9d0e1f2a3": "2df0bb24e10faddecde8ebedd92eda270748f23699d023fe5d10952361781e41",
    "c2d3e4f5a6b7": "8a94968ab67d832d6eb7a0c28d32797f028e693b9bfce797f8d0b83bd8d0da89",
    "c3d4e5f6a7b8": "2ffa756b4d8b4c0ca0f3b44c11331cddf42e6a927f865b34608b5aab619c0a25",
    "c4d5e6f7a8b9": "1388c694cf7b4b991bf5a8a9c9be0657ec9581fbfd1751731b518e7e8b429ea6",
    "c4f8a2d61e93": "1fcac0761dbe8f9dd3e79d547486fdbc1cfa80cacea2e2f71ce6c7bcb4f7fbca",
    "c5d6e7f8a9b0": "94e9911b4ba5d92076147e75f8ab67ed8e93718ecfe38596f0a0a924d719be44",
    "c6f8b0d2e4a1": "511ebf20ee9ba2a3bd24bd585e6870580f75c7c5b688ecfadb0928625e20f7e8",
    "c7d8e9f0a1b2": "f38671a75077f7bc7053fbb500ca03110e3837595d2959c7972111352e01c6be",
    "c8d9e0f1a2b3": "e5e1cd4f467751087b8ac524227ad752aff37327e2fd10117502c1fd8edbf9a8",
    "c8e1f3a5b702": "db269045f6acd97e972c59d83e079337a56a2f05004a3f0ee3ead0e2ac60243b",
    "cc33dd44ee55": "960fbb50ce6c790c10530f750efaf6358af79ed336abed5ca8b2d7c67fde7638",
    "d0e1f2a3b4c5": "7d7cf4433b99afb52e62293092eab3005680a71b43135c5a5f5d02bcb7feced2",
    "d1c0a15e0001": "3dd45ec29310eb008e0f228dce334a868cc3312d12ac0aabbdd9202625e456b3",
    "d3e4f5a6b7c8": "2d876f0ceaa6574022008ef34958e67ed80639784b97cf2bb73121599021df0d",
    "d4e5f6a7b8c9": "d2ebecafa19ed9e596e5e8a6b3f94adf394e60aeb2e0f4a625ea9d2b8fe8117b",
    "d6e7f8a9b0c1": "6b04c618e38996696ddcf6e1d58f294c0b492c4778059f5d1958159e4f7e7850",
    "d7e3a9c1f5b8": "8f30fb09d35779af8c34a5bca1ed9fb6345bc23473f2eb235a50bcad0fede4c5",
    "d879a3276c53": "ce49679a4c6e26bfdd3d9070af3353acd32706b302a6ebec685de805a27e275e",
    "d8e9f0a1b2c3": "020174b2750d552ffa5ebe5d9135861a52f937428ed6cfd7adc9acb19d7a5459",
    "d8f1a3c5e7b9": "676b7a92ae8f49eef0c1e6b30b9ebfcefb16937d2696ea5f36a8247541eb89e9",
    "dd44ee55ff66": "33061d820fa30430337999b7aa718c63580ae4b8a55a953c7b7dcc71f0962812",
    "df0d08c0cd24": "4a38abceefa71e785db42b001f19a158f330c6c16c2369edab4250ed0ff51152",
    "e1a5f0c3d2b4": "7ef3aadb192015f354fb9b773a57cb8d616efa14c20ef2b57a5d006a64a7c9f6",
    "e1f2a3b4c5d6": "7fb530d15d57bdffff613c0a4790c0019f75ac6ed907513bfb5292819a8afa7b",
    "e2f3a4b5c6d7": "ab56ff43503537d89631ff5279a913cb79402ec90ad2ef262ffd64d9fbde78e2",
    "e3f4a5b6c7d8": "2899b7e39ea006739908dcb944743ad6df8d55b7e59fd4e95ab6eb3a12a7b09f",
    "e4f5a6b7c8d9": "e14da652adbfd593cf00bde68f2d7e53b463bd7cd15290e85bfd3a5e0cb80cb4",
    "e5b27aa4101c": "ce6008942f297f869a52b1c04bd25d0037fd0265267e96262b86628543b38c55",
    "e5f6a7b8c9d0": "7c1daca32c9b950141cd69e85468d5c1ffccb937eff7c969e4a40673515697e3",
    "e6a4b91d702c": "430ecf660a7e4dfa6b8091abcc8bbc8354f26c84494adad5df379c0513294705",
    "e7a1c3d5f9b2": "f56dd448d50ea8131c10b6df4d5f24444d63e16bc343cc29749eac785f2705d8",
    "e7f8a9b0c1d2": "ab28eca2a331aa43a84fc8a24d22a0cd7dee8390a448c41a39be09023781550d",
    "e9f0a1b2c3d4": "89ec0c564d949cd33ddbadb421bdeed2778482032c901b1544a3d064dd675beb",
    "ee55ff66aa77": "bc47ff8e10c9352d04aa885545ee5b3c2b8dbbd5c566ab3ac8f72850194cb668",
    "f01a4e000003": "d377c1529f761becdc021a3b07f4da6b993a78405846b0cff65a371ad34d39b2",
    "f01c0a1e0001": "121d424c10a34a7f262d8ff74a579e01156fc4ee5f7b9aa2b03f89b7dec00a7b",
    "f01e2a5e0002": "5f9a458fe579be81e32f72935cbdcff3fe7cac1555f7f093db37bcb4ef01d655",
    "f0a1b2c3d4e5": "e4bfa89e1519f286edccb66ba51d8fa89e0982c9813db94b53d7c87c10437c64",
    "f14209ba73c6": "a5588e8f4ba4484c7e9804d878ccdbd7cd6bf0570626bc66cbf3e74a2c5dd319",
    "f1a2b3c4d5e6": "25081b2df50a617df50e597d80af0ecb30ea0c2bca808697731cd460b49c4a61",
    "f2a3b4c5d6e7": "de953e36cfa0698c0fcec847c5a2f890cb575db847f07fe99d8dd51586a70f8a",
    "f5a6b7c8d9e0": "ae55e757b52405de2ca060a712d60b48b190e9817aa0b28a4a9e9ac8e262a1d1",
    "f6a7b8c9d0e1": "eccb79a11b0108664721e19ed8517cde486bb774e613568f2c8af8087885cb4b",
    "f8a9b0c1d2e3": "9331158aa0679095a246207ede82ce7d026ba4c5a77b0e08fe65151c0f77b662",
    "f8b2d4e6a0c3": "8bc024a18120aa7098602cc52d1ddbd75a40e0273710dc3559839349ece57746",
    "f9c6d0a1b2e3": "2eb466fc8f61f86c51e345d4103bee352cb781e0bd72f27ede242c8aa35a38c3",
    "fa1b2c3d4e5f": "467e14825af1d6fc58e80412029f9eeb3e35dac7048ad1cb533c9d2b2b1f029c",
    "ff66aa77bb88": "6c2a6dc1d14133725a0bb78dddcf5786b6d07d2f67978291738c3c5a48901897",
}


def _files(versions_dir):
    found = {}
    for path in sorted(Path(versions_dir).glob("*.py")):
        raw = path.read_bytes()
        revision = mec._module_literal(ast.parse(raw.decode("utf-8")), "revision")
        found[revision] = (path, mec.normalized_digest(raw))
    return found


def shipped_integrity_problems(versions_dir):
    found = _files(versions_dir)
    problems = []
    for revision, digest in sorted(SHIPPED_AT_SERVING.items()):
        if revision not in found:
            problems.append(f"{revision}: removed by the candidate")
        elif found[revision][1] != digest:
            problems.append(f"{revision}: modified after it shipped")
    return problems


def test_pins_cover_the_whole_serving_migration_set():
    assert len(SHIPPED_AT_SERVING) == 80
    assert SHIPPED_AT_SERVING[SUPPORT_STORE] == (
        "da9f2f9b21837240d9dbe37fff098554be13b8083485f2af11dfbcff58209987")
    assert FD4 not in SHIPPED_AT_SERVING


def test_every_migration_shipped_to_production_is_unchanged():
    assert shipped_integrity_problems(VERSIONS) == []


def test_the_integrity_check_detects_an_edit_and_a_removal(tmp_path):
    copy = tmp_path / "versions"
    shutil.copytree(VERSIONS, copy)
    store = _files(copy)[SUPPORT_STORE][0]
    store.write_bytes(store.read_bytes() + b"# edited\n")
    removed = _files(copy)["7c22e53a6fbc"][0]
    removed.unlink()
    assert shipped_integrity_problems(copy) == [
        "61e59cfd56b0: modified after it shipped",
        "7c22e53a6fbc: removed by the candidate",
    ]


def test_line_endings_alone_are_not_an_edit(tmp_path):
    copy = tmp_path / "versions"
    shutil.copytree(VERSIONS, copy)
    store = _files(copy)[SUPPORT_STORE][0]
    store.write_bytes(store.read_bytes().replace(b"\n", b"\r\n"))
    assert shipped_integrity_problems(copy) == []


def _serving_tree(tmp_path):
    previous = tmp_path / "previous"
    previous.mkdir()
    for revision, (path, digest) in _files(VERSIONS).items():
        if revision in SHIPPED_AT_SERVING:
            assert digest == SHIPPED_AT_SERVING[revision]
            shutil.copy2(path, previous / path.name)
    return previous


def test_the_deploy_overlap_gate_admits_this_candidate(tmp_path):
    delta, problems = tx.classify_migration_delta(_serving_tree(tmp_path), VERSIONS, mec)
    assert problems == []
    assert delta == {FD4: "expand", V12_10: "expand", REPEAT_KEY: "expand"}


def test_the_deploy_overlap_gate_still_refuses_the_release_a_edit(tmp_path):
    previous = _serving_tree(tmp_path)
    candidate = tmp_path / "candidate"
    shutil.copytree(VERSIONS, candidate)
    store = _files(candidate)[SUPPORT_STORE][0]
    store.write_bytes(store.read_bytes().replace(
        b"def _verify(inspector):\n",
        b"def _verify(inspector):\n    pass\n", 1))
    _, problems = tx.classify_migration_delta(previous, candidate, mec)
    assert problems == ["61e59cfd56b0: modified after it shipped"]


# -- fresh-boot compatibility (app/db_init.py) ---------------------------------

def test_the_later_column_is_registered_against_its_owning_revision():
    from app.db_init import SHIPPED_LATER_COLUMNS
    assert SHIPPED_LATER_COLUMNS == (("support_message", COLUMN, FD4),)
    owner = (VERSIONS / "b4e32c7d9a61_support_health_consent.py").read_text(encoding="utf-8")
    assert f'COLUMN = "{COLUMN}"' in owner and 'down_revision = "61e59cfd56b0"' in owner


def test_fresh_boot_path_drops_later_columns_before_the_stamp():
    source = (ROOT / "app/db_init.py").read_text(encoding="utf-8")
    absent, create_all = source.index("_absent = {"), source.index("db.create_all()")
    drop = source.index("drop_later_columns(conn, _absent | unstamped_empty_tables(conn))")
    stamp = source.index("stamp(revision=_FRESH_SCHEMA_STAMP)")
    assert absent < create_all < drop < stamp
    fresh = source.index("if _has_alembic is False:")
    assert fresh < drop
    assert "if not _has_alembic:" not in source


def _support_table(conn, *, rows):
    conn.execute(sa.text(
        f"CREATE TABLE support_message (id INTEGER PRIMARY KEY, {COLUMN} VARCHAR(40))"))
    for index in range(rows):
        conn.execute(sa.text(f"INSERT INTO support_message (id, {COLUMN}) VALUES (:i, 'v1')"),
                     {"i": index + 1})


def _columns(conn):
    return {column["name"] for column in sa.inspect(conn).get_columns("support_message")}


def test_drop_later_columns_refuses_a_table_holding_rows():
    from app.db_init import drop_later_columns
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        _support_table(conn, rows=1)
        with pytest.raises(RuntimeError, match="holds rows"):
            drop_later_columns(conn, {"support_message"})
        assert COLUMN in _columns(conn)
        assert conn.execute(sa.text(f"SELECT {COLUMN} FROM support_message")).scalar() == "v1"


def test_drop_later_columns_touches_only_tables_this_boot_created():
    from app.db_init import drop_later_columns, unstamped_empty_tables
    engine = sa.create_engine("sqlite://")
    with engine.begin() as conn:
        _support_table(conn, rows=0)
        drop_later_columns(conn, set())
        assert COLUMN in _columns(conn)
        assert "support_message" in unstamped_empty_tables(conn)
        drop_later_columns(conn, {"support_message"})
        assert COLUMN not in _columns(conn)
        drop_later_columns(conn, {"support_message"})   # idempotent
        assert _columns(conn) == {"id"}


@pytest.fixture
def boot_app(monkeypatch):
    monkeypatch.delenv("FITX_SKIP_DB_INIT", raising=False)
    from app import create_app
    from app.extensions import db
    flask_app = create_app()
    flask_app.config["TESTING"] = True
    with flask_app.app_context():
        yield flask_app
        db.session.remove()
        db.drop_all()
        with db.engine.begin() as conn:
            conn.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")


def _head_and_column(engine):
    with engine.connect() as conn:
        heads = conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalars().all()
        column = {c["name"]: c for c in sa.inspect(conn).get_columns("support_message")}[COLUMN]
    return heads, column


def test_fresh_boot_reaches_the_fd4_head_with_the_model_column(boot_app):
    from app.extensions import db
    heads, column = _head_and_column(db.engine)
    assert heads == [HEAD]
    assert column["nullable"] is True
    assert isinstance(column["type"], sa.VARCHAR) and column["type"].length == 40


def test_existing_database_boot_never_drops_the_column(boot_app, monkeypatch):
    from app import db_init
    from app.extensions import db

    def refuse(*_args, **_kwargs):
        raise AssertionError("existing-database boot reached the fresh-boot column drop")

    monkeypatch.setattr(db_init, "drop_later_columns", refuse)
    db_init.prepare_release(boot_app)
    db_init.prepare_release(boot_app)   # idempotent
    heads, column = _head_and_column(db.engine)
    assert heads == [HEAD] and column["nullable"] is True


def test_inspection_failure_on_an_existing_database_fails_closed(boot_app, monkeypatch):
    """A2-P2-01: a failed first history inspection is never 'no history'."""
    import flask_migrate
    import sqlalchemy
    from app import db_init
    from app.extensions import db

    with db.engine.begin() as conn:
        conn.exec_driver_sql("DELETE FROM support_message")   # empty: the drop would run
    before = {c["name"] for c in sa.inspect(db.engine).get_columns("support_message")}
    assert COLUMN in before

    events = []
    real_inspect = sqlalchemy.inspect
    state = {"first": True}

    class FlakyInspector:
        def __init__(self, inner):
            self._inner = inner

        def has_table(self, name, *args, **kwargs):
            if name == "alembic_version" and state["first"]:
                state["first"] = False
                events.append("initial inspect raises")
                raise sa.exc.OperationalError("SELECT 1", {}, Exception("transient"))
            return self._inner.has_table(name, *args, **kwargs)

        def __getattr__(self, attr):
            return getattr(self._inner, attr)

    monkeypatch.setattr(sqlalchemy, "inspect", lambda target: FlakyInspector(real_inspect(target)))
    monkeypatch.setattr(db_init, "drop_later_columns",
                        lambda *a, **k: events.append("drop_later_columns"))
    monkeypatch.setattr(db_init, "replay_shipped_predicates",
                        lambda *a, **k: events.append("replay_shipped_predicates"))
    monkeypatch.setattr(flask_migrate, "stamp", lambda **k: events.append(("stamp", k)))
    monkeypatch.setattr(flask_migrate, "upgrade", lambda **k: events.append(("upgrade", k)))
    monkeypatch.setenv("FITX_DB_UPGRADE_FAIL_OPEN", "1")   # does not open it

    with pytest.raises(sa.exc.OperationalError, match="transient"):
        db_init.prepare_release(boot_app)

    monkeypatch.setattr(sqlalchemy, "inspect", real_inspect)
    assert events == ["initial inspect raises"]
    assert {c["name"] for c in sa.inspect(db.engine).get_columns("support_message")} == before
    with db.engine.connect() as conn:
        assert conn.execute(sa.text("SELECT version_num FROM alembic_version")).scalars().all() == [HEAD]


def test_interrupted_fresh_boot_recovers_through_the_owning_revision(monkeypatch):
    from app import create_app, db_init
    from app.extensions import db
    monkeypatch.setenv("FITX_SKIP_DB_INIT", "1")
    flask_app = create_app()
    flask_app.config["TESTING"] = True
    with flask_app.app_context():
        try:
            db.create_all()     # a fresh boot that died before its stamp
            assert COLUMN in {c["name"] for c in sa.inspect(db.engine).get_columns("support_message")}
            monkeypatch.delenv("FITX_SKIP_DB_INIT")
            db_init.prepare_release(flask_app)
            heads, column = _head_and_column(db.engine)
            assert heads == [HEAD] and column["nullable"] is True
        finally:
            db.session.remove()
            db.drop_all()
            with db.engine.begin() as conn:
                conn.exec_driver_sql("DROP TABLE IF EXISTS alembic_version")
