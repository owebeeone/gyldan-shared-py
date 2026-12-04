from errno import EIO, ENOSPC
from unittest.mock import Mock

import pytest

from gyldan_core import CommitOutcomeUnknown, StagingIOError
from gyldan_shared import Catalog, CoreHandle


HANDLE = "123a74cc-bad8-4dfe-bd75-d1024ff97464"
OTHER_HANDLE = "d20bf2a1-c8b9-40d9-af8c-8d44c2ac4d25"
ATTEMPT = "ff42d287-ebbc-4160-b9b2-e9c75ff4952e"
OTHER_ATTEMPT = "0f753569-7ba1-47af-b878-1118f878f418"


@pytest.fixture
def handle():
    result = CoreHandle(None, None)
    result.start_transaction = Mock()
    result.commit = Mock(side_effect=StagingIOError(OSError(ENOSPC, "journal full"), HANDLE, ATTEMPT))
    result._call = Mock()
    result.rollback = Mock()
    return result


def test_transaction_acknowledges_matching_staging_failure(handle):
    original = handle.commit.side_effect
    with pytest.raises(StagingIOError) as caught, handle.transaction() as current:
        assert current is handle

    assert caught.value is original
    assert not getattr(original, "__notes__", ())
    handle._call.assert_called_once_with("acknowledge_staging_failure", HANDLE, ATTEMPT)
    handle.rollback.assert_not_called()


def test_transaction_keeps_distinct_rollback_failure(handle):
    original = handle.commit.side_effect
    cleanup = OSError(EIO, "cleanup I/O failed")
    handle._call.side_effect = cleanup

    with pytest.raises(StagingIOError) as caught, handle.transaction():
        pass

    assert caught.value is original
    assert original.__notes__ == [f"rollback also failed: {cleanup}"]


def test_staging_acknowledgement_preserves_live_attempt(native_catalog):
    path, _, _, _ = native_catalog
    with Catalog(path).open() as database:
        handle = database.get_handle()
        handle.start_transaction()
        try:
            info = handle.transaction_info()
            handle_id = info.base.layers[0].handle_uuid
            for identity, attempt in ((OTHER_HANDLE, info.attempt), (handle_id, OTHER_ATTEMPT),
                                      (handle_id, info.attempt)):
                handle._call("acknowledge_staging_failure", identity, attempt)
                assert handle.transaction_info() == info
        finally:
            handle.rollback()


def test_transaction_does_not_acknowledge_unknown_commit_outcome(handle):
    original = CommitOutcomeUnknown("outcome_unknown", HANDLE, ATTEMPT)
    handle.commit.side_effect = original

    with pytest.raises(CommitOutcomeUnknown) as caught, handle.transaction():
        pass

    assert caught.value is original
    handle._call.assert_not_called()
    handle.rollback.assert_not_called()


def test_transaction_preserves_body_failure_and_rolls_back(handle):
    original = ValueError("body did not finish")

    with pytest.raises(ValueError) as caught, handle.transaction():
        raise original

    assert caught.value is original
    handle.commit.assert_not_called()
    handle.rollback.assert_called_once_with()
