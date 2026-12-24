import re

import pytest

from src.bmkg_pipeline import views

FILES = views.view_files()
TABLES = ("earthquakes", "pipeline_runs", "quarantine")


def test_there_are_view_files():
    assert [path.stem for path in FILES] == ["v_data_health", "v_earthquakes", "v_pipeline_runs_daily"]


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_each_file_creates_the_view_it_is_named_after(path):
    sql = path.read_text(encoding="utf-8")
    assert f"CREATE OR REPLACE VIEW `{{dataset}}.{path.stem}`" in sql


@pytest.mark.parametrize("path", FILES, ids=lambda path: path.stem)
def test_tables_are_always_read_through_the_placeholder(path):
    """An unqualified table name would resolve against whatever project runs the query."""
    sql = path.read_text(encoding="utf-8")
    for table in TABLES:
        for match in re.finditer(rf"FROM\s+([^\s,)]*{table}[^\s,)]*)", sql):
            assert match.group(1) == f"`{{dataset}}.{table}`", match.group(0)


def test_render_fills_every_placeholder():
    sql = FILES[0].read_text(encoding="utf-8")
    rendered = views.render(sql, "my-project", "my_dataset")
    assert "{dataset}" not in rendered
    assert "`my-project.my_dataset.earthquakes`" in rendered


def test_create_views_runs_every_file_in_order(tmp_path):
    class FakeClient:
        def __init__(self):
            self.queries = []

        def query(self, sql):
            self.queries.append(sql)
            return self

        def result(self):
            return []

    (tmp_path / "b_view.sql").write_text("CREATE OR REPLACE VIEW `{dataset}.b_view` AS SELECT 2", encoding="utf-8")
    (tmp_path / "a_view.sql").write_text("CREATE OR REPLACE VIEW `{dataset}.a_view` AS SELECT 1", encoding="utf-8")
    client = FakeClient()
    created = views.create_views(client, "p", "d", views.view_files(tmp_path))
    assert created == ["a_view", "b_view"]
    assert client.queries[0] == "CREATE OR REPLACE VIEW `p.d.a_view` AS SELECT 1"


def test_dry_run_prints_sql_without_google_credentials(capsys):
    assert views.main(["--project", "p", "--dataset", "d", "--dry-run"]) == 0
    output = capsys.readouterr().out
    assert "CREATE OR REPLACE VIEW `p.d.v_earthquakes`" in output
    assert "{dataset}" not in output


def test_missing_project_is_a_usage_error(monkeypatch):
    monkeypatch.delenv("GCP_PROJECT", raising=False)
    monkeypatch.delenv("BQ_DATASET", raising=False)
    with pytest.raises(SystemExit):
        views.main(["--dry-run"])
