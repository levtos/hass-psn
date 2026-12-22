"""PSN failure regressions using the real HA coordinator and pinned PSNAWP."""

import asyncio
import json
import logging
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import pytest_asyncio
from conftest import NPSSO, USERNAME
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed
from psnawp_api.core.psnawp_exceptions import (
    PSNAWPAuthenticationError,
    PSNAWPBadRequestError,
    PSNAWPForbiddenError,
    PSNAWPInvalidTokenError,
    PSNAWPNotFoundError,
    PSNAWPServerError,
    PSNAWPTooManyRequestsError,
    PSNAWPUnauthorizedError,
)
from psnawp_api.core.request_builder import RequestBuilder, response_checker
from psnawp_api.models.trophies import TrophySet
from requests import Response, Session
from requests.exceptions import ChunkedEncodingError, ConnectionError, SSLError, Timeout

from custom_components.playstation_network import coordinator as coordinator_module
from custom_components.playstation_network.api import PsnApi
from custom_components.playstation_network.cache import CacheData
from custom_components.playstation_network.coordinator import (
    AccountCoordinator,
    GameCoordinator,
    PresenceCoordinator,
    TrophyLog,
)
from custom_components.playstation_network.models import ActiveTitle
from custom_components.playstation_network.sensor import (
    STATUS_SENSOR,
    PsnStatusSensor,
)

pytestmark = pytest.mark.asyncio


def presence(title_id="TEST00001"):
    """Return synthetic PSN data without private account or media information."""
    return {
        "basicPresence": {
            "availability": "availableToPlay" if title_id else "unavailable",
            "primaryPlatformInfo": {"onlineStatus": "online", "platform": "PS5"},
            "gameTitleInfoList": (
                [{"npTitleId": title_id, "format": "PS5", "titleName": title_id}]
                if title_id
                else []
            ),
        }
    }


def play_stats(title_id="TEST00001", count=1):
    return SimpleNamespace(
        title_id=title_id,
        name=title_id,
        image_url=None,
        category=None,
        play_count=count,
        play_duration=timedelta(hours=2),
        first_played_date_time=None,
        last_played_date_time=None,
    )


def trophy_title(progress=10):
    """Return a title without a trophy set, so no trophy list is read."""
    return SimpleNamespace(
        np_communication_id=None,
        np_service_name="trophy2",
        np_title_id="TEST00001",
        title_name="TEST00001",
        progress=progress,
        earned_trophies=TrophySet(bronze=1),
        defined_trophies=TrophySet(bronze=10),
        last_updated_datetime=None,
    )


@pytest_asyncio.fixture
async def psn(tmp_path, monkeypatch):
    """Provide all stages with a real PsnApi and synthetic PSNAWP objects."""
    hass = HomeAssistant(str(tmp_path))
    hass.config.country = "DE"
    hass.config.language = "de"
    user = SimpleNamespace(
        profile=Mock(return_value={"aboutMe": "test profile"}),
        get_presence=Mock(return_value=presence()),
    )
    title = SimpleNamespace(get_details=Mock(return_value=[{"name": "Test title"}]))
    client = SimpleNamespace(
        trophy_summary=Mock(
            return_value=SimpleNamespace(
                trophy_level=5, progress=6, earned_trophies=TrophySet(gold=7)
            )
        ),
        trophy_titles_for_title=Mock(return_value=[trophy_title()]),
        title_stats=Mock(return_value=[play_stats()]),
    )
    session = SimpleNamespace(
        authenticator=SimpleNamespace(token_response=None),
        game_title=Mock(return_value=title),
    )
    api = PsnApi(hass, "test-only", "1")
    api.psn = session
    api._client = client
    api._own_user = lambda: user
    backoff = AsyncMock()
    monkeypatch.setattr(coordinator_module, "asyncio", SimpleNamespace(sleep=backoff))
    cache = SimpleNamespace(data=CacheData(), async_request_save=Mock())
    monitor = SimpleNamespace(current_title=ActiveTitle("TEST00001", "TEST00001"))
    game = GameCoordinator(hass, api, cache, monitor, TrophyLog(cache))
    game._async_handle_title()
    stages = SimpleNamespace(
        hass=hass,
        api=api,
        cache=cache,
        monitor=monitor,
        presence=PresenceCoordinator(hass, api, cache),
        account=AccountCoordinator(hass, api, cache),
        game=game,
        user=user,
        client=client,
        session=session,
        title=title,
        backoff=backoff,
    )
    try:
        yield stages
    finally:
        for stage in (stages.presence, stages.account, stages.game):
            await stage.async_shutdown()
        await hass.async_stop(force=True)


def errors(caplog):
    return [record for record in caplog.records if record.levelno >= logging.ERROR]


@pytest.mark.parametrize(
    "failure",
    [
        ConnectionResetError(104, "Connection reset by peer"),
        ConnectionError("wrapped connection reset"),
        Timeout("read timeout"),
        TimeoutError(),
        ChunkedEncodingError("interrupted body"),
        PSNAWPServerError("Internal Server error"),
    ],
)
async def test_transient_retry_recovers_without_error_log(psn, caplog, failure):
    psn.user.get_presence.side_effect = [failure, presence()]
    await psn.presence.async_refresh()

    assert psn.presence.last_update_success
    assert psn.user.get_presence.call_count == 2
    psn.backoff.assert_awaited_once_with(2)
    assert psn.presence.data.title.title_id == "TEST00001"
    assert not errors(caplog)


async def test_retry_does_not_repeat_the_whole_refresh(psn, caplog):
    psn.client.trophy_summary.side_effect = [
        PSNAWPServerError("temporary"),
        psn.client.trophy_summary.return_value,
    ]
    await psn.account.async_refresh()
    assert psn.account.last_update_success
    assert psn.user.profile.call_count == 1
    assert psn.client.trophy_summary.call_count == 2
    psn.backoff.assert_awaited_once_with(2)
    assert not errors(caplog)


@pytest.mark.parametrize("failure", [ConnectionResetError, PSNAWPServerError])
async def test_outage_is_atomic_deduplicated_and_recovers_on_poll(psn, caplog, failure):
    coordinator = psn.presence
    caplog.set_level(logging.INFO, logger=coordinator.logger.name)
    notifications = Mock()
    remove_listener = coordinator.async_add_listener(notifications)
    await coordinator.async_refresh()
    previous = coordinator.data
    previous_contents = deepcopy(previous)
    psn.user.get_presence.side_effect = failure("temporary failure")
    caplog.clear()

    for _ in range(5):
        coordinator._async_unsub_refresh()
        await coordinator._handle_refresh_interval()
        assert coordinator.data is previous
        assert coordinator.data == previous_contents
        assert not coordinator.last_update_success
        assert isinstance(coordinator.last_exception, UpdateFailed)
        assert "user.get_presence" in str(coordinator.last_exception)
        assert coordinator._unsub_refresh is not None  # normal polling still armed

    assert len(errors(caplog)) == 1
    assert psn.backoff.await_count == 5
    assert psn.user.get_presence.call_count == 11  # success, then two per poll

    psn.user.get_presence.side_effect = None
    psn.user.get_presence.return_value = presence("TEST00002")
    coordinator._async_unsub_refresh()
    await coordinator._handle_refresh_interval()
    assert coordinator.last_update_success
    # HA retains last_exception as history; last_update_success defines freshness.
    assert isinstance(coordinator.last_exception, UpdateFailed)
    assert coordinator.data is not previous
    assert coordinator.data.title.title_id == "TEST00002"
    assert previous == previous_contents
    assert len(errors(caplog)) == 1
    # HA notifies on success, the first failure and recovery, not repeated failures.
    assert notifications.call_count == 3
    assert sum("data recovered" in record.message for record in caplog.records) == 1
    remove_listener()


async def test_only_one_retry_budget_for_entire_poll(psn):
    psn.user.profile.side_effect = [PSNAWPServerError("temporary"), {}]
    psn.client.trophy_summary.side_effect = ConnectionResetError(104, "reset")
    await psn.account.async_refresh()
    assert psn.user.profile.call_count == 2
    assert psn.client.trophy_summary.call_count == 1
    psn.backoff.assert_awaited_once_with(2)
    assert not psn.account.last_update_success


@pytest.mark.parametrize(
    "stage,owner,operation,interval",
    [
        ("account", "client", "trophy_summary", 900),
        ("game", "client", "trophy_titles_for_title", 300),
        ("game", "session", "game_title", 300),
    ],
)
async def test_reported_server_operations_back_off_and_recover(
    psn, stage, owner, operation, interval
):
    coordinator = getattr(psn, stage)
    method = getattr(getattr(psn, owner), operation)
    await coordinator.async_refresh()
    psn.cache.data.details.clear()

    def content():
        data = coordinator.data
        return replace(data, observed_at=None) if stage == "game" else data

    previous = content()
    method.side_effect = PSNAWPServerError("Internal Server error")
    for delay in (30, 60, 120, 240, 300, 300):
        await coordinator.async_refresh()
        assert coordinator.last_exception.retry_after == delay
        assert content() == previous
        assert not coordinator.last_update_success
    method.side_effect = None
    await coordinator.async_refresh()
    assert coordinator.last_update_success
    assert coordinator._server_failures == 0
    assert coordinator.update_interval.total_seconds() == interval


async def test_config_flow_uses_manifest_and_returned_snapshot(ha, caplog):
    from pathlib import Path

    from custom_components.playstation_network import config_flow

    result = await config_flow.validate_input(ha.hass, {"npsso": NPSSO})
    assert result["username"] == USERNAME
    manifest = json.loads(
        (Path(config_flow.__file__).with_name("manifest.json")).read_text()
    )
    assert manifest["iot_class"] == "cloud_polling"
    assert "deprecated constant" not in caplog.text


async def test_real_sqlite_limiter_enforces_capacity(tmp_path):
    from pyrate_limiter import Duration, Limiter, Rate
    from pyrate_limiter.buckets.sqlite_bucket import SQLiteBucket

    bucket = SQLiteBucket.init_from_file(
        [Rate(1, Duration.MINUTE)], db_path=str(tmp_path / "rate.db")
    )
    limiter = Limiter(bucket)
    try:
        assert limiter.try_acquire("test", blocking=False)
        assert not limiter.try_acquire("test", blocking=False)
    finally:
        limiter.close()


@pytest.mark.parametrize("operation", ["trophy_titles_for_title", "title_stats"])
async def test_lazy_iterator_is_recreated_and_partial_result_discarded(psn, operation):
    partial, complete = (
        (trophy_title(1), trophy_title(2))
        if operation == "trophy_titles_for_title"
        else (play_stats(count=1), play_stats(count=2))
    )

    def interrupted():
        yield partial
        raise ConnectionResetError(104, "reset during iteration")

    method = getattr(psn.client, operation)
    method.side_effect = [interrupted(), iter([complete])]
    await psn.game.async_refresh()
    assert psn.game.last_update_success
    assert method.call_count == 2
    game = psn.game.data
    if operation == "trophy_titles_for_title":
        assert game.trophy_progress.progress == 2
    else:
        assert game.stats.play_count == 2


@pytest.mark.parametrize(
    "failure",
    [
        PSNAWPAuthenticationError("expired npsso"),
        PSNAWPInvalidTokenError("invalid token"),
        PSNAWPUnauthorizedError("unauthorized"),
    ],
)
async def test_authentication_starts_reauth_without_transient_retry(psn, failure):
    entry = Mock()
    psn.presence.config_entry = entry
    psn.user.get_presence.side_effect = failure
    await psn.presence.async_refresh()
    assert isinstance(psn.presence.last_exception, ConfigEntryAuthFailed)
    entry.async_start_reauth_if_available.assert_called_once_with(psn.hass)
    psn.backoff.assert_not_awaited()
    assert psn.user.get_presence.call_count == 1


@pytest.mark.parametrize(
    "failure, diagnostic",
    [
        (PSNAWPForbiddenError("private resource"), "HTTP 403"),
        (PSNAWPBadRequestError("bad request"), "PSNAWPBadRequestError"),
        (PSNAWPNotFoundError("missing"), "PSNAWPNotFoundError"),
        (SSLError("certificate invalid"), "SSLError"),
        (ValueError("malformed response"), "ValueError"),
    ],
)
async def test_permanent_errors_do_not_retry_or_reauth(psn, failure, diagnostic):
    entry = Mock()
    psn.presence.config_entry = entry
    psn.user.get_presence.side_effect = failure
    await psn.presence.async_refresh()
    assert isinstance(psn.presence.last_exception, UpdateFailed)
    assert diagnostic in str(psn.presence.last_exception)
    assert psn.user.get_presence.call_count == 1
    entry.async_start_reauth_if_available.assert_not_called()
    psn.backoff.assert_not_awaited()


async def test_rate_limit_defers_normal_polling_without_retry_or_reauth(psn):
    remove_listener = psn.presence.async_add_listener(Mock())
    psn.user.get_presence.side_effect = PSNAWPTooManyRequestsError("slow down")
    await psn.presence.async_refresh()
    assert isinstance(psn.presence.last_exception, UpdateFailed)
    assert psn.presence.last_exception.retry_after == 900
    assert psn.presence._unsub_refresh is not None
    timer = psn.presence._unsub_refresh.__self__
    assert 898 < timer.when() - psn.hass.loop.time() < 901
    assert psn.user.get_presence.call_count == 1
    psn.backoff.assert_not_awaited()
    psn.user.get_presence.side_effect = None
    # Until the pause has passed, no stage sends a request.
    await psn.account.async_refresh()
    assert psn.user.profile.call_count == 0
    assert 890 < psn.account.last_exception.retry_after <= 900
    psn.api._blocked_until = 0
    psn.presence._async_unsub_refresh()
    await psn.presence._handle_refresh_interval()
    assert psn.presence.last_update_success
    assert psn.presence._retry_after is None
    remove_listener()


async def test_sensors_and_media_player_follow_snapshot_and_failure_state(ha):
    ha.psn.title = "TEST00001_00"
    await ha.add_entry()
    status, attribute = "psn_status", "psn_title_name_attr"
    assert ha.value(status) == "Playing"
    assert ha.value(attribute) == "First test game"
    assert ha.player.attributes["media_title"] == "First test game"

    ha.psn.failures = {"basicPresences": 500}
    await ha.advance(64)
    assert ha.value(status) == "unavailable"
    assert ha.player.state == "unavailable"  # no local or power evidence
    # Since 1.0.0 game values are held during an outage.
    assert ha.value(attribute) == "First test game"

    ha.psn.failures = {}
    ha.psn.title = "TEST00002_00"
    await ha.advance(64)
    assert ha.value(status) == "Playing"
    assert ha.value(attribute) == "Second test game"
    assert ha.player.attributes["media_title"] == "Second test game"


async def test_statistics_replace_previous_snapshot_and_stay_without_game(psn):
    await psn.game.async_refresh()
    psn.client.title_stats.return_value = [play_stats(count=2)]
    await psn.game.async_refresh()
    assert psn.game.data.stats.play_count == 2
    psn.monitor.current_title = None
    psn.game._async_handle_title()
    psn.game._async_cancel_end_refresh()
    psn.client.title_stats.return_value = []
    await psn.game.async_refresh()
    # Since 1.0.0 the last game is held instead of cleared.
    assert psn.game.data.stats.play_count == 2
    assert psn.game.data.details.name == "Test title"
    assert psn.game.update_interval is None


async def test_localized_details_fallback_uses_same_retry_budget(psn):
    psn.title.get_details.side_effect = [
        [{"errorCode": "locale missing"}],
        PSNAWPServerError("Internal Server error"),
        [{"errorCode": "locale missing"}],
        [{"name": "Default locale"}],
    ]
    await psn.game.async_refresh()
    assert psn.game.last_update_success
    assert psn.game.data.details.name == "Default locale"
    assert psn.title.get_details.call_count == 4
    psn.backoff.assert_awaited_once_with(2)


async def test_cancellation_does_not_retry_or_publish_partial_data(psn):
    previous = psn.presence.data
    psn.user.get_presence.side_effect = asyncio.CancelledError()
    with pytest.raises(asyncio.CancelledError):
        await psn.presence._async_update_data()
    assert psn.presence.data is previous
    psn.backoff.assert_not_awaited()


async def test_error_diagnostic_names_operation_without_response_body(psn, caplog):
    psn.user.get_presence.side_effect = PSNAWPServerError("private-response-marker")
    await psn.presence.async_refresh()
    assert "user.get_presence" in str(psn.presence.last_exception)
    assert "PSNAWPServerError" in str(psn.presence.last_exception)
    assert "private-response-marker" not in str(psn.presence.last_exception)
    assert "private-response-marker" not in caplog.text


@pytest.mark.parametrize(
    "status, exception",
    [
        (401, PSNAWPUnauthorizedError),
        (403, PSNAWPForbiddenError),
        (429, PSNAWPTooManyRequestsError),
        (500, PSNAWPServerError),
        (502, PSNAWPServerError),
        (503, PSNAWPServerError),
        (504, PSNAWPServerError),
    ],
)
async def test_pinned_psnawp_response_error_mapping(status, exception):
    response = Response()
    response.status_code = status
    response._content = b"Internal Server error"
    with pytest.raises(exception):
        response_checker(response)


async def test_pinned_request_builder_has_one_attempt_and_accounts_for_it():
    # Bypass SQLite initialization: exercise the installed PSNAWP request method.
    builder = object.__new__(RequestBuilder)
    builder.limiter = Mock()
    builder.session = Mock()
    builder.session.request.side_effect = ConnectionResetError(104, "reset")
    with pytest.raises(ConnectionResetError):
        builder.get(url="https://example.invalid/test")
    builder.session.request.assert_called_once()
    builder.limiter.try_acquire.assert_called_once()
    with Session() as session:
        assert session.get_adapter("https://example.invalid").max_retries.total == 0


@pytest.mark.parametrize("status", [None, 500, 502, 503, 504])
async def test_request_builder_to_coordinator_recovery(psn, caplog, status):
    """Run both incident paths through PSNAWP's actual response checker."""
    builder = object.__new__(RequestBuilder)
    builder.limiter = Mock()
    builder.session = Mock()
    success = Response()
    success.status_code = 200
    success._content = json.dumps(presence()).encode()
    if status is None:
        failure = ConnectionResetError(104, "Connection reset by peer")
    else:
        failure = Response()
        failure.status_code = status
        failure._content = b"Internal Server error"
    builder.session.request.side_effect = [failure, success]
    psn.user.get_presence = lambda: builder.get(
        url="https://example.invalid/test"
    ).json()
    await psn.presence.async_refresh()
    assert psn.presence.last_update_success
    assert builder.session.request.call_count == 2
    assert builder.limiter.try_acquire.call_count == 2
    psn.backoff.assert_awaited_once_with(2)
    assert not errors(caplog)


@pytest.mark.parametrize("failure", [ConnectionResetError, PSNAWPServerError])
async def test_short_outage_keeps_entities_available_during_retry(psn, caplog, failure):
    await psn.presence.async_refresh()
    runtime = SimpleNamespace(
        username="Test", presence=psn.presence, game=psn.game, account=psn.account
    )
    sensor = PsnStatusSensor(runtime, STATUS_SENSOR)
    previous = psn.presence.data

    async def check_backoff(delay):
        assert delay == 2
        assert sensor.available
        assert psn.presence.last_update_success
        assert psn.presence.data is previous

    psn.backoff.side_effect = check_backoff
    psn.user.get_presence.side_effect = [failure("temporary failure"), presence()]
    await psn.presence.async_refresh()
    assert sensor.available
    assert psn.presence.data is not previous
    assert not errors(caplog)


@pytest.mark.parametrize(
    "failure, expected",
    [
        (401, ConfigEntryState.SETUP_ERROR),
        (403, ConfigEntryState.SETUP_RETRY),
        (500, ConfigEntryState.SETUP_RETRY),
        (ConnectionResetError(104, "reset"), ConfigEntryState.SETUP_RETRY),
    ],
)
async def test_setup_keeps_auth_and_temporary_failures_separate(ha, failure, expected):
    ha.psn.failures = {"basicPresences": failure}
    await ha.add_entry()
    assert ha.entry.state is expected
