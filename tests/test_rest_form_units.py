"""Portable form conversion regressions; no network, state or Rules dependency."""
import pytest

from rpg_characters.api.frontend_state import rest_body


def one(form, key):
    values = form.get(key, [])
    if len(values) != 1:
        raise ValueError('single field required')
    return values[0]


@pytest.fixture
def form():
    return {key: [value] for key, value in dict(
        operation_id='00000000-0000-4000-8000-000000000001', expected_version='1',
        kind='long', resumed='true', start_day='2', start_hour='23', start_minute='59',
        duration_hours='8', duration_minutes='30', sleep_hours='6', sleep_minutes='15',
        light_hours='2', light_minutes='15', initial_hp='7').items()}


def test_campaign_time_crosses_midnight_and_converts_duration_units(form):
    result = rest_body(form | {'interruptions': ['combat', 'walking']}, one)
    assert result['started_at'] == 259140
    assert result['ended_at'] == 289740
    assert result['sleep_seconds'] == 22500
    assert result['light_activity_seconds'] == 8100
    assert result['interruptions'] == ['combat', 'walking']


@pytest.mark.parametrize(('key', 'value'), [
    ('start_day', '-1'), ('start_hour', '24'), ('start_minute', '60'),
    ('duration_minutes', '60'), ('sleep_minutes', '-1'), ('duration_hours', '1.5'),
    ('light_hours', '1000001'), ('resumed', 'yes'),
])
def test_invalid_durations_and_flags_are_rejected(form, key, value):
    with pytest.raises(ValueError):
        rest_body(form | {key: [value]}, one)


@pytest.mark.parametrize('extra', [
    {'started_at': ['0']}, {'duration_minutes': ['0', '5']}, {'owner_sub': ['user/other']},
])
def test_mixed_legacy_duplicate_and_injected_fields_are_rejected(form, extra):
    with pytest.raises(ValueError):
        rest_body(form | extra, one)


def test_unchecked_interruptions_mean_empty_list(form):
    assert rest_body(form, one)['interruptions'] == []
