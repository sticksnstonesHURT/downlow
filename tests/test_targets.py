import pytest

from downlow.targets import TargetKind, classify, parse_targets


@pytest.mark.parametrize("urls,expected", [
    (("https://youtu.be/x",), TargetKind.SINGLE),
    (("https://youtube.com/playlist?list=P",), TargetKind.PLAYLIST),
    (("https://youtu.be/x?list=P",), TargetKind.WATCH_WITH_LIST),
    (("https://youtu.be/x", "https://youtu.be/x?list=P"), TargetKind.BATCH),
])
def test_classification(urls, expected):
    assert classify(urls) is expected


def test_target_file_source_and_duplicates(tmp_path):
    path = tmp_path / "file with spaces"
    path.write_text("# comment\nhttps://one\nhttps://one\nignored", encoding="utf-8")
    assert parse_targets(f'"{path}"') == (("https://one", "https://one"), path)


@pytest.mark.parametrize("targets", [(), ("--exec",), ("https://a", "invalid")])
def test_reject_invalid_direct_requests(targets):
    with pytest.raises(ValueError):
        classify(targets)
