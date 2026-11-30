"""Best time to post: UTC -> US Eastern (with DST) and per-slot median views."""
from clipper import sources as S


def test_eastern_dst_boundaries_2026():
    # 2026: DST starts Sun Mar 8 07:00 UTC, ends Sun Nov 1 06:00 UTC
    assert S.to_eastern("2026-03-08T06:59:00Z").hour == 1      # still EST (-5)
    assert S.to_eastern("2026-03-08T07:00:00Z").hour == 3      # jumps to EDT (-4)
    assert S.to_eastern("2026-07-01T20:00:00Z").hour == 16     # summer: 4 PM EDT
    assert S.to_eastern("2026-11-01T05:59:00Z").hour == 1      # 1:59 AM EDT
    assert S.to_eastern("2026-11-01T06:00:00Z").hour == 1      # back to EST 1:00 AM
    assert S.to_eastern("2026-12-04T21:30:00Z").hour == 16     # winter: 4:30 PM EST


def _row(at, views):
    return {"posted_url": "https://youtube.com/shorts/x", "posted_at": at, "views": str(views)}


def test_default_until_enough_posts():
    out = S.post_times([_row("2026-12-04T21:30:00Z", 900)])
    assert out["posted_with_time"] == 1 and "Friday 4 to 7 PM ET" in out["best"]


def test_best_slot_from_own_data():
    rows = [_row("2026-12-04T21:30:00Z", v) for v in (900, 1100, 1000)]     # Fri 4:30 PM ET
    rows += [_row("2026-12-01T13:00:00Z", v) for v in (100, 120, 90, 80)]    # Tue 8 AM ET
    rows += [_row("2026-12-06T02:00:00Z", v) for v in (300, 5000, 50)]       # Sat 9 PM ET (one viral, median low)
    out = S.post_times(rows)
    assert out["posted_with_time"] == 10
    assert out["slots"][0]["slot"] == "Friday 3 PM to 6 PM ET"
    assert "Friday 3 PM to 6 PM ET" in out["best"] and "1000" in out["best"]


def test_rows_without_time_or_views_are_ignored():
    rows = [{"posted_url": "u", "posted_at": "", "views": "10"}, {"posted_url": "u", "posted_at": "2026-12-04T21:30:00Z", "views": ""}]
    assert S.post_times(rows)["posted_with_time"] == 0
