"""Default-suite regression gate for repeated reads of a fixed overlay."""

from statistics import median
from time import perf_counter_ns

from gyldan_core import HandleEnum

from gyldan_shared import Catalog


def _read_ns(instance):
    read = instance.get_property_or
    assert read("text").value == "fixed"  # Warm the same path on both handles.
    count = 32
    start = perf_counter_ns()
    for _ in range(count):
        value = read("text")
    elapsed = perf_counter_ns() - start
    assert value.value == "fixed"
    return elapsed / count


def test_fixed_overlay_read_cost(
    tmp_path, monkeypatch, record_testsuite_property, pytestconfig
):
    """Unrelated Main commits must not make a scalar overlay read orders slower."""
    monkeypatch.delenv("GYLDAN_ENABLE_LOGS", raising=False)
    catalog = Catalog(tmp_path / "fixed-reads")
    with catalog.create("probe", directory_durability="allow_best_effort") as db:
        main = db.get_handle()
        with main.transaction():
            main.define_concept("Note", {"text": "string"})
            control = main.create_record("Note", {"text": "fixed"})
            unrelated = main.create_record("Note", {"text": "initial"})
        child = main.create_handle(HandleEnum.OVERLAY)
        with child.transaction():
            target = child.create_record("Note", {"text": "fixed"})

        # Keep both views and their records unchanged throughout. A deletion
        # check that replays Main on every field read scales with this history.
        parent = main.snapshot(committed=True).get_instance(control)
        overlay = child.snapshot(committed=True).get_instance(target)
        baseline = median(_read_ns(overlay) for _ in range(5))
        for index in range(100):
            with main.transaction():
                main.set(unrelated, "text", f"{index}-" + "x" * 1024)

        # Pair batches on this machine to tolerate slow hosts and noisy CI.
        pairs = [(_read_ns(parent), _read_ns(overlay)) for _ in range(5)]
        main_ns = median(m for m, _ in pairs)
        overlay_ns = median(o for _, o in pairs)
        ratio = median(o / m for m, o in pairs)
        for key, value in (
            ("initial_overlay_ns", baseline),
            ("main_ns", main_ns),
            ("overlay_ns", overlay_ns),
            ("overlay_to_main", ratio),
        ):
            record_testsuite_property(f"fixed_read_{key}", round(value, 2))

        reference = pytestconfig.getoption("--fixed-read-baseline-ns")
        if reference is not None:
            assert reference > 0, "Expected a positive reference time in ns/read"
            change = (overlay_ns / reference - 1) * 100
            record_testsuite_property("fixed_read_change_percent", round(change, 2))
            assert overlay_ns <= 1.05 * reference, (
                f"Fixed overlay reads regressed by {change:.1f}% (budget 5%): "
                f"{reference:.1f} -> {overlay_ns:.1f} ns/read"
            )

        # Allow substantial overhead for layering and lifecycle checks while
        # catching the >100x regression even if it also affects small journals.
        assert ratio < 20, (
            f"Fixed overlay reads cost {ratio:.1f}x Main after 100 unrelated commits "
            f"(overlay {baseline / 1000:.2f} -> {overlay_ns / 1000:.2f} us, "
            f"Main {main_ns / 1000:.2f} us). Check for repeated Main journal scans."
        )
