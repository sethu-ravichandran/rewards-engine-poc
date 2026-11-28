"""Offer validity windows: valid_from / valid_until are inclusive India (Asia/Kolkata) calendar days."""
from datetime import date, datetime, timedelta, timezone

import pytest

from rewards_engine.models import Channel, Transaction
from rewards_engine.offers import IST, OfferBook, OfferError, offer_day
from tests.conftest import body

W = ["amazon_icici", "hdfc_swiggy", "hdfc_infinia", "sbi_cashback"]
CROMA = dict(amount=15000, mcc="5732", channel="online", merchant="croma", wallet=["sbi_cashback"], include_offers=True)


def book(valid_from="2026-11-01", valid_until="2026-11-30", cycle_cap_paise=None):
    o = {"id": "t", "label": "Test offer", "kind": "bank_offer", "merchants": ["amazon"], "cards": ["*"],
         "channels": ["online"], "discount_bps": 1000, "cap_paise": 50000, "min_txn_paise": 0,
         "valid_from": valid_from, "valid_until": valid_until}
    if cycle_cap_paise is not None:
        o["cycle_cap_paise"] = cycle_cap_paise
    return OfferBook.from_data({"offers": [o]})


def croma(on, **kw):
    b = body(**{**CROMA, **kw})
    b["transaction"]["on"] = on
    return b


TXN = Transaction(100_000, "5311", Channel.ONLINE, "amazon")   # Rs 1,000 -> Rs 100 at 10%


# --- which India day a moment falls on -----------------------------------------------------------------------------

def test_offer_day_uses_india_time_not_utc():
    # 19:00 UTC on 30 Nov is already 00:30 on 1 Dec in India
    assert offer_day(datetime(2026, 11, 30, 19, 0, tzinfo=timezone.utc)) == date(2026, 12, 1)
    assert offer_day(datetime(2026, 11, 30, 18, 29, tzinfo=timezone.utc)) == date(2026, 11, 30)


def test_naive_datetime_is_taken_as_utc_and_plain_date_as_is():
    assert offer_day(datetime(2026, 11, 30, 19, 0)) == date(2026, 12, 1)
    assert offer_day(date(2026, 11, 30)) == date(2026, 11, 30)


# --- window boundaries ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("day, active", [
    (date(2026, 10, 31), False),   # day before start
    (date(2026, 11, 1), True),     # start day is inclusive
    (date(2026, 11, 30), True),    # end day is inclusive
    (date(2026, 12, 1), False),    # day after end
])
def test_window_is_inclusive_on_both_ends(day, active):
    assert (book().best_for("any", TXN, at=day) is not None) is active


def test_last_second_of_end_day_in_india_still_counts():
    last = datetime(2026, 11, 30, 23, 59, 59, tzinfo=IST)
    assert book().best_for("any", TXN, at=last).paise == 10_000
    assert book().best_for("any", TXN, at=last + timedelta(seconds=1)) is None


def test_null_dates_mean_open_ended():
    b = book(valid_from=None, valid_until=None)
    assert b.best_for("any", TXN, at=date(2000, 1, 1)) and b.best_for("any", TXN, at=date(2100, 1, 1))


def test_inactive_reason_says_ended_or_starts():
    o = book().offers[0]
    assert o.inactive_reason(date(2026, 12, 1)) == "Offer not applied: Test offer ended on 30 Nov 2026"
    assert o.inactive_reason(date(2026, 10, 31)) == "Offer not applied: Test offer starts on 01 Nov 2026"
    assert o.inactive_reason(date(2026, 11, 15)) is None


def test_cycle_limit_still_applies_inside_the_window_and_expiry_beats_it():
    b = book(cycle_cap_paise=15_000)
    assert b.best_for("any", TXN, {"t": 10_000}, at=date(2026, 11, 30)).paise == 5_000   # half-used limit
    assert b.best_for("any", TXN, {"t": 10_000}, at=date(2026, 12, 1)) is None           # expired, nothing left


# --- parsing -------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("vf, vu, msg", [
    ("2026-11-31", "2026-12-01", "valid_from"),     # not a real day
    ("2026/11/01", "2026-12-01", "valid_from"),     # wrong format
    ("2026-11-01", 20261201, "valid_until"),        # not a string
    ("2026-12-02", "2026-12-01", "after"),          # inverted window
])
def test_bad_dates_are_rejected(vf, vu, msg):
    with pytest.raises(OfferError, match=msg):
        book(vf, vu)


# --- through the API, priced on the payment's own date --------------------------------------------------------------

def test_api_applies_offer_inside_window_and_explains_it_after(make_client):
    c = make_client()
    inside = c.post("/api/optimize", json=croma("2026-11-10")).json()["best"]
    after = c.post("/api/optimize", json=croma("2026-11-28")).json()["best"]
    assert inside["offer"]["id"] == "croma_sbi_7" and inside["offer"]["valid_until"] == "2026-11-15"
    assert after["offer"] is None and after["offer_paise"] == 0
    assert "Offer not applied: SBI card: 7.5% off on Croma ended on 15 Nov 2026" in after["why"]


def test_api_last_day_counts_and_next_day_does_not(make_client):
    c = make_client()
    assert c.post("/api/optimize", json=croma("2026-11-15")).json()["best"]["offer"]["id"] == "croma_sbi_7"
    assert c.post("/api/optimize", json=croma("2026-11-16")).json()["best"]["offer"] is None


def test_no_skip_reason_when_offers_are_off(make_client):
    c = make_client()
    r = c.post("/api/optimize", json=croma("2026-11-28", include_offers=False)).json()["best"]
    assert not any(w.startswith("Offer not applied") for w in r["why"])
