"""The dimensions as rows, and the question the packed strings could not answer.

`row_dimensions` holds `A=x; B=y`. Asking which datapoints are fixed on two members at
once means a LIKE per constraint against a string whose order is incidental, and a third
constraint means rewriting the predicate. Normalised it is a join and a count, and the
tests hold the two against each other: the same six datapoints, from both forms.
"""

import csv

import pytest

from conftest import PAY42_DB, REPO, needs_store

# The query that motivated this: the amount of fraudulent credit transfers initiated by a
# payment initiation services provider. Verified three ways now - a LIKE over the CSV,
# SPARQL over the RDF projection, and this.
WANT = [
    ("Form of payment", "Credit transfers"),
    ("Type of payment transaction", "Fraudulent payment transaction"),
    ("Payment related parties", "Payment initiation services provider"),
    ("Metric", "Amount of payment"),
]
EXPECTED = ["437504", "437525", "437546", "437762", "437763", "437764"]


@pytest.fixture(scope="module")
def con():
    import duckdb

    c = duckdb.connect(str(PAY42_DB), read_only=True)
    yield c
    c.close()


@needs_store
def test_a_conjunctive_search_is_a_join_and_a_count(con):
    placeholders = ", ".join(["(?, ?)"] * len(WANT))
    params = [v for pair in WANT for v in pair]
    rows = con.execute(
        f"""WITH want(axis, member) AS (VALUES {placeholders})
            SELECT CAST(datapoint_id AS VARCHAR) FROM datapoint_dimension JOIN want USING (axis, member)
            GROUP BY datapoint_id HAVING count(*) = ?
            ORDER BY datapoint_id""",  # noqa: S608 - placeholders only
        [*params, len(WANT)],
    ).fetchall()
    assert [r[0] for r in rows] == EXPECTED


@needs_store
def test_it_agrees_with_the_packed_strings_it_replaces(con):
    """The guard that matters: a pair lost in the split would never be missed otherwise."""
    with (REPO / "05-datapoints.csv").open(encoding="utf-8", newline="") as handle:
        from_csv = {
            str(row["datapoint_id"]): sum(
                1
                for cell in (row["row_dimensions"], row["column_dimensions"])
                for part in cell.split(";")
                if "=" in part
            )
            + 1  # the metric, which the layout carries as a column of its own
            + (0 if row["geography"] == "not broken down" else 1)
            for row in csv.DictReader(handle)
        }
    from_db = dict(
        con.execute("SELECT CAST(datapoint_id AS VARCHAR), count(*) FROM datapoint_dimension GROUP BY 1").fetchall()
    )
    assert from_db == from_csv


@needs_store
def test_absence_is_absence(con):
    """The loss templates have no geographical breakdown, so they have no row for it -
    rather than a 'not broken down' member that would look like a value."""
    rows = con.execute(
        """SELECT DISTINCT substr(CAST(template AS VARCHAR), 1, 7)
           FROM datapoints d
           WHERE NOT EXISTS (SELECT 1 FROM datapoint_dimension x
                             WHERE x.datapoint_id = d.datapoint_id
                               AND x.axis = 'Payment transactions geographical breakdown')
           ORDER BY 1"""
    ).fetchall()
    assert [r[0] for r in rows] == ["Y_01.02", "Y_02.02", "Y_03.02", "Y_04.02", "Y_05.02", "Y_06.02"]


@needs_store
def test_every_datapoint_carries_exactly_one_metric(con):
    bad = con.execute(
        """SELECT count(*) FROM (
             SELECT datapoint_id FROM datapoint_dimension WHERE axis = 'Metric'
             GROUP BY datapoint_id HAVING count(*) <> 1)"""
    ).fetchone()
    assert bad and bad[0] == 0
    total = con.execute("SELECT count(DISTINCT datapoint_id) FROM datapoint_dimension WHERE axis = 'Metric'").fetchone()
    assert total and total[0] == 1830
