import os
from pathlib import Path

from report_retention import cleanup_expired_reports


def test_cleanup_removes_only_expired_report_files(tmp_path):
    reports = tmp_path / "reports"
    reports.mkdir()
    old_report = reports / "old_snapshot.json"
    fresh_report = reports / "latest.json"
    old_state = reports / "scan_state.json"
    old_journal = reports / "signal_journal.json"

    for path in (old_report, fresh_report, old_state, old_journal):
        path.write_text("{}", encoding="utf-8")

    old_time = 1_000
    os.utime(old_report, (old_time, old_time))
    os.utime(old_state, (old_time, old_time))
    os.utime(old_journal, (old_time, old_time))
    os.utime(fresh_report, (86_000, 86_000))

    removed = cleanup_expired_reports(now=86_401, reports_dir=reports)

    assert removed == [str(old_report)]
    assert not old_report.exists()
    assert fresh_report.exists()
    assert old_state.exists()
    assert old_journal.exists()


def test_cleanup_handles_missing_reports_directory(tmp_path):
    assert cleanup_expired_reports(now=100_000, reports_dir=tmp_path / "missing") == []
