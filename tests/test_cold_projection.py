"""Cold paged projection of a small active population among expired rows."""

from time import perf_counter

from gyldan_core import Condition, HandleEnum, PropertyType, PropertyValue
from gyldan_core import Test as Predicate
from gyldan_shared import Catalog


def test_cold_projection(tmp_path, pytestconfig, record_testsuite_property):
    catalog = Catalog(tmp_path / "cold")
    fields = tuple(f"value{i}" for i in range(13))
    with catalog.create("cold", directory_durability="allow_best_effort") as db:
        main = db.get_handle()
        with main.transaction():
            main.define_concept("Metric", {"active": "boolean", **dict.fromkeys(fields, "number")})
        child = main.create_handle(HandleEnum.OVERLAY)
        child_id = child.get_id()
        start_write = perf_counter()
        with child.transaction():
            for index in range(521 * 3):
                active = index % 3 == 0
                values = dict.fromkeys(fields, index) if active else {}
                child.create_record("Metric", {"active": active, **values})
        write_time = perf_counter() - start_write
    condition = Condition.leaf("active", Predicate.equals(PropertyValue(True, PropertyType.BOOLEAN)))
    with catalog.open(name="cold") as db:
        fixed = db.get_handle().child_by_id(child_id).snapshot(committed=True)
        concept = fixed.concept_id("Metric")

        def project():
            rows = []
            after = None
            start = perf_counter()
            while True:
                page = fixed.read_committed_page(
                    concept, condition, fields=fields, order=(), after=after,
                )
                rows.extend(page["rows"])
                after = page["next_after"]
                if after is None:
                    break
            elapsed = perf_counter() - start
            return rows, elapsed

        rows, elapsed = project()
        repeated, warm = project()
        assert repeated == rows
        record_testsuite_property("warm_projection_seconds", warm)
    assert len(rows) == len({identity for identity, _ in rows}) == 521
    assert sorted(row[fields[0]] for _, row in rows) == list(range(0, 521 * 3, 3))
    assert all(len(set(row.values())) == 1 and len(row) == len(fields) for _, row in rows)
    record_testsuite_property("cold_projection_seconds", elapsed)
    record_testsuite_property("projection_fixture_seconds", write_time)
    # A repeated admission scan slows both reads and evades the warm ratio.
    # Use an independent same-host operation to catch that failure as well.
    assert elapsed + warm <= 1.5 * write_time, (
        f"Two projections took {elapsed + warm:.3f}s vs {write_time:.3f}s to create the fixture"
    )
    # The repeat pays for the same cursor scans, projections and Python
    # conversions. Bound the additional cost of cold storage lookups.
    assert elapsed <= 10 * warm, f"Cold projection {elapsed:.3f}s vs warm {warm:.3f}s"
    reference = pytestconfig.getoption("--cold-projection-baseline")
    if reference is not None:
        assert reference > 0
        assert elapsed <= reference * 1.05, f"{elapsed:.3f}s exceeds 5% over {reference:.3f}s"
