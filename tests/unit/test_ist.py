from spendnudge.domain.ist import ist_day_bounds, ist_month, ist_month_bounds


def test_late_night_ist_belongs_to_that_ist_day():
    # 23:58 IST on 28 Nov is 18:28 UTC on 28 Nov.
    assert ist_day_bounds("2026-11-28T18:28:00Z") == ("2026-11-27T18:30:00Z", "2026-11-28T18:30:00Z")


def test_just_after_ist_midnight_is_the_next_day():
    # 00:05 IST on 29 Nov is 18:35 UTC on 28 Nov.
    assert ist_day_bounds("2026-11-28T18:35:00Z") == ("2026-11-28T18:30:00Z", "2026-11-29T18:30:00Z")


def test_month_bounds_start_and_end_at_ist_midnight():
    assert ist_month_bounds("2026-11-29T10:00:00Z") == ("2026-10-31T18:30:00Z", "2026-11-30T18:30:00Z")


def test_first_minutes_of_an_ist_month_belong_to_that_month():
    # 00:15 IST on 1 Dec is 18:45 UTC on 30 Nov.
    assert ist_month_bounds("2026-11-30T18:45:00Z") == ("2026-11-30T18:30:00Z", "2026-12-31T18:30:00Z")


def test_december_rolls_over_to_january():
    assert ist_month_bounds("2026-12-15T06:00:00Z") == ("2026-11-30T18:30:00Z", "2026-12-31T18:30:00Z")


def test_ist_month_key():
    assert ist_month("2026-11-29T10:00:00Z") == "2026-11"
    assert ist_month("2026-11-30T18:45:00Z") == "2026-12"
