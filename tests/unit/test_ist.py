from spendnudge.domain.ist import ist_day_bounds


def test_late_night_ist_belongs_to_that_ist_day():
    # 23:58 IST on 28 Nov is 18:28 UTC on 28 Nov.
    assert ist_day_bounds("2026-11-28T18:28:00Z") == ("2026-11-27T18:30:00Z", "2026-11-28T18:30:00Z")


def test_just_after_ist_midnight_is_the_next_day():
    # 00:05 IST on 29 Nov is 18:35 UTC on 28 Nov.
    assert ist_day_bounds("2026-11-28T18:35:00Z") == ("2026-11-28T18:30:00Z", "2026-11-29T18:30:00Z")
