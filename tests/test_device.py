"""Tests for the Apr16 device: connecting, volume, inputs, Dirac, tone and brightness."""

import asyncio

import pytest
from ucapi_framework.device import DeviceEvents

import device as device_module
from const import SLOT_NAMES_MAX_AGE
from fakes import make_rig, settle, slot_names_reply, wait_until
from volume import percent_to_db

# --------------------------------------------------------------------------- connecting


async def test_connecting_loads_the_processors_state(monkeypatch):
    rig = await make_rig(monkeypatch, vol=25)
    attrs = rig.device.get_media_player_attributes("dev1")

    assert rig.device.is_connected
    assert str(attrs.STATE.value) == "ON"
    assert attrs.SOURCE == "HDMI 2"
    assert attrs.SOUND_MODE == "2ch"
    assert rig.device.volume_pct == 25


async def test_connecting_announces_itself(monkeypatch):
    rig = await make_rig(monkeypatch, connect=False)
    events = []
    rig.device.events.on(DeviceEvents.CONNECTED, lambda *args: events.append(args))

    assert await rig.device.connect()
    await settle()

    assert events


async def test_a_processor_that_cannot_be_reached_does_not_connect(monkeypatch):
    rig = await make_rig(monkeypatch, connect=False)
    rig.apr.failing.add("/v1/power")

    assert not await rig.device.connect()
    assert not rig.device.is_connected


async def test_everything_shares_one_http_session(monkeypatch):
    rig = await make_rig(monkeypatch)
    for _ in range(5):
        await rig.device.step_volume(1)
        await rig.device.get_audio_mode()

    assert rig.apr.sessions_opened == 1


async def test_disconnecting_closes_the_session_and_reconnecting_reopens_it(monkeypatch):
    rig = await make_rig(monkeypatch)
    events = []
    rig.device.events.on(DeviceEvents.DISCONNECTED, lambda *args: events.append(args))

    await rig.device.disconnect()
    await settle()
    assert not rig.device.is_connected and events
    assert rig.device._api._session is None

    assert await rig.device.connect()
    await rig.device.step_volume(1)
    await rig.device.wait_volume_sent()
    assert rig.apr.state["vol"] == 26
    assert rig.apr.sessions_opened == 2


# --------------------------------------------------------------------------- volume


async def test_absolute_mode_steps_one_percent_and_shows_percent(monkeypatch):
    rig = await make_rig(monkeypatch, vol=25)

    for _ in range(10):
        await rig.device.step_volume(1)
        await rig.device.wait_volume_sent()

    assert rig.apr.volume_posts() == list(range(26, 36))
    assert rig.remote.last("media_player.dev1", "volume") == 35
    assert rig.apr.rejected == []


async def test_relative_mode_shows_db_but_always_sends_whole_percent(monkeypatch):
    rig = await make_rig(monkeypatch, volume_mode="relative", vol=42)
    assert rig.remote.last("media_player.dev1", "volume") == round(percent_to_db(42))

    for direction in (-1, -1, 1, 1, 1):
        await rig.device.step_volume(direction)
        await rig.device.wait_volume_sent()

    sent = rig.apr.volume_posts()
    assert all(isinstance(level, int) and 0 < level <= 100 for level in sent)
    assert sent[0] < 42, "volume down must lower the volume"
    assert rig.apr.rejected == []
    shown = rig.remote.last("media_player.dev1", "volume")
    assert shown == round(percent_to_db(rig.apr.state["vol"])) and shown < 0


async def test_relative_mode_always_moves_even_where_one_db_is_less_than_a_percent(monkeypatch):
    rig = await make_rig(monkeypatch, volume_mode="relative", vol=0)

    await rig.device.step_volume(1)
    await rig.device.wait_volume_sent()

    assert rig.apr.volume_posts() == [1]


async def test_the_remote_is_updated_before_the_processor_answers(monkeypatch):
    rig = await make_rig(monkeypatch, vol=25)
    shown_when_sent = []
    original_post = rig.device._api.post

    async def post(path, payload=None, **kwargs):
        await settle()  # the remote gets its update while the request is still on its way
        shown_when_sent.append(rig.remote.last("media_player.dev1", "volume"))
        return await original_post(path, payload, **kwargs)

    monkeypatch.setattr(rig.device._api, "post", post)
    await rig.device.step_volume(1)
    await rig.device.wait_volume_sent()

    assert shown_when_sent == [26]


async def test_a_burst_of_presses_ends_at_the_right_volume(monkeypatch):
    rig = await make_rig(monkeypatch, vol=25)

    for _ in range(6):
        await rig.device.step_volume(1)
    await rig.device.wait_volume_sent()

    assert rig.apr.volume_posts()[-1] == 31
    assert rig.apr.state["vol"] == 31
    posts = rig.apr.volume_posts()
    assert posts == sorted(posts), "the processor never sees an older volume after a newer one"


async def test_a_failed_change_puts_the_real_volume_back_on_the_remote(monkeypatch):
    rig = await make_rig(monkeypatch, vol=25)
    rig.apr.failing_posts.add("/v1/vol")  # the change is refused, but reading the volume still works

    await rig.device.step_volume(1)
    await rig.device.wait_volume_sent()
    await settle()

    assert rig.device.volume_pct == 25
    assert rig.remote.last("media_player.dev1", "volume") == 25


async def test_a_dropped_connection_does_not_lose_the_change(monkeypatch):
    rig = await make_rig(monkeypatch, vol=25)
    rig.apr.stale_connections["/v1/vol"] = 1

    await rig.device.step_volume(1)
    await rig.device.wait_volume_sent()

    assert rig.apr.state["vol"] == 26


@pytest.mark.parametrize(("start", "direction"), [(100, 1), (0, -1)])
async def test_nothing_is_sent_past_either_end_of_the_scale(monkeypatch, start, direction):
    rig = await make_rig(monkeypatch, vol=start)

    await rig.device.step_volume(direction)
    await rig.device.wait_volume_sent()

    assert rig.apr.volume_posts() == []


@pytest.mark.parametrize(("asked", "sent"), [(150, 100), (-5, 0), (41.6, 42), (30, 30)])
async def test_set_volume_pct_clamps_and_rounds_to_a_whole_percent(monkeypatch, asked, sent):
    rig = await make_rig(monkeypatch, vol=25)

    await rig.device.set_volume_pct(asked)
    await rig.device.wait_volume_sent()

    assert rig.apr.volume_posts() == [sent]
    assert rig.apr.rejected == []


async def test_resync_replaces_the_cached_volume(monkeypatch):
    rig = await make_rig(monkeypatch, vol=25)
    rig.apr.state["vol"] = 60  # changed on the front panel

    await rig.device.resync_volume()
    await settle()

    assert rig.device.volume_pct == 60
    assert rig.remote.last("media_player.dev1", "volume") == 60


async def test_mute_and_power_are_pushed_to_the_remote(monkeypatch):
    rig = await make_rig(monkeypatch)

    await rig.device.set_mute(True)
    await rig.device.power_off()
    await settle()

    assert rig.apr.state["mute"] is True and rig.apr.state["power"] == "0"
    assert rig.remote.last("media_player.dev1", "muted") is True
    assert rig.remote.last("media_player.dev1", "state") == "OFF"

    await rig.device.power_toggle()
    assert rig.apr.state["power"] == "1"


# --------------------------------------------------------------------------- inputs


async def test_custom_input_names_reach_the_remote_after_connecting(monkeypatch):
    rig = await make_rig(monkeypatch)

    assert rig.remote.last("media_player.dev1", "source_list")[:4] == ["Apple TV", "HDMI 2", "PS5", "HDMI 4"]


async def test_choosing_a_custom_name_sends_the_hardware_input(monkeypatch):
    rig = await make_rig(monkeypatch)

    await rig.device.set_active_input("apple tv")

    assert ("/api/atlas/input/active", {"input": "HDMI 1"}) in rig.apr.posts


async def test_choosing_a_default_name_in_any_case_sends_the_hardware_input(monkeypatch):
    rig = await make_rig(monkeypatch)

    await rig.device.set_active_input("hdmi 3")

    assert ("/api/atlas/input/active", {"input": "HDMI 3"}) in rig.apr.posts


async def test_the_active_input_is_reported_by_its_custom_name(monkeypatch):
    rig = await make_rig(monkeypatch, source="HDMI 1")

    assert await rig.device.get_active_input_name() == "Apple TV"


async def test_the_media_player_source_uses_the_same_name_as_the_source_list(monkeypatch):
    rig = await make_rig(monkeypatch, source="HDMI 1")  # input 1 is named "Apple TV" on the fake device

    assert rig.remote.last("media_player.dev1", "source") == "Apple TV"
    assert rig.remote.last("media_player.dev1", "source") in rig.remote.last("media_player.dev1", "source_list")


async def test_an_input_changed_on_the_device_is_shown_by_its_custom_name(monkeypatch, fast_polling):
    rig = await make_rig(monkeypatch, source="HDMI 1")

    rig.apr.state["source"] = "HDMI 3"  # named "PS5" on the fake device

    await wait_until(lambda: rig.remote.last("media_player.dev1", "source") == "PS5")

async def test_a_non_json_host_ip_is_still_understood(monkeypatch):
    rig = await make_rig(monkeypatch)
    rig.apr.overrides["/v1/hostip"] = (200, b"10.0.0.9\n")

    assert await rig.device.get_host_ip() == "10.0.0.9"


# --------------------------------------------------------------------------- Dirac


async def test_dirac_slot_names_are_read_from_the_processor(monkeypatch):
    rig = await make_rig(monkeypatch)
    rig.apr.atlas_replies["GetDiracFilterSlots"] = (200, slot_names_reply(["Movies", "Music"]))

    assert await rig.device.async_fetch_dirac_slot_names() == {0: "Movies", 1: "Music"}
    assert rig.device.dirac_slot_names == {0: "Movies", 1: "Music"}


@pytest.mark.parametrize("reply", [(200, b""), (500, b""), (200, b"\x00\x01")])
async def test_an_unusable_dirac_reply_keeps_the_existing_names(monkeypatch, reply):
    rig = await make_rig(monkeypatch)
    before = dict(rig.device.dirac_slot_names)
    rig.apr.atlas_replies["GetDiracFilterSlots"] = reply

    await rig.device.async_fetch_dirac_slot_names()

    assert rig.device.dirac_slot_names == before
    assert 0 in before


@pytest.mark.parametrize(("reply", "slot"), [((200, b"\x08\x02"), 2), ((200, b"\x08\x01"), 1), ((200, b""), 0)])
async def test_the_active_dirac_slot_is_read(monkeypatch, reply, slot):
    rig = await make_rig(monkeypatch)
    rig.apr.atlas_replies["GetDiracActiveSlot"] = reply

    assert await rig.device.async_get_dirac_active_slot() == slot


async def test_an_unreadable_active_slot_is_an_error_not_slot_0(monkeypatch):
    rig = await make_rig(monkeypatch, slot=2)
    rig.apr.atlas_replies["GetDiracActiveSlot"] = (500, b"")

    with pytest.raises(RuntimeError):
        await rig.device.async_get_dirac_active_slot()

    await rig.device.refresh_state()  # a failed read must not reset what we know
    assert rig.device.dirac_slot == 2


@pytest.mark.parametrize(("slot", "payload"), [(0, "1001"), (1, "08011001"), (2, "08021001"), (3, "08031001"), (7, "08071001")])
async def test_switching_dirac_slot_sends_the_captured_payload(monkeypatch, slot, payload):
    rig = await make_rig(monkeypatch)

    assert await rig.device.async_set_dirac_filter_slot(slot) is True

    assert rig.apr.rpcs[-1] == ("SetDiracFilterSlot", bytes.fromhex(payload))


async def test_dirac_filtering_can_be_switched_and_failures_are_reported(monkeypatch):
    rig = await make_rig(monkeypatch)

    assert await rig.device.async_set_dirac_filtering(True) is True
    assert rig.apr.rpcs[-1] == ("SetDiracFiltering", bytes.fromhex("080110011801"))
    assert await rig.device.async_set_dirac_filtering(False) is True
    assert rig.apr.rpcs[-1] == ("SetDiracFiltering", bytes.fromhex("10011801"))

    rig.apr.atlas_replies["SetDiracFiltering"] = (500, b"")
    assert await rig.device.async_set_dirac_filtering(True) is False


# --------------------------------------------------------------------------- tone and brightness


async def test_bass_steps_on_the_active_input_and_stops_at_the_limit(monkeypatch):
    rig = await make_rig(monkeypatch)  # bass starts at 11

    assert await rig.device.step_input_tone("bass", +1) == 12
    assert await rig.device.step_input_tone("bass", +1) == 12
    assert ("/api/atlas/input/HDMI 2/bass/12", {"inputId": 0}) in rig.apr.posts


async def test_treble_stops_at_the_lower_limit(monkeypatch):
    rig = await make_rig(monkeypatch, treble=-12)

    assert await rig.device.step_input_tone("treble", -1) == -12


@pytest.mark.parametrize(("start", "delta", "expected"), [(5, -10, 0), (95, +10, 100), (50, +10, 60), (0, -10, 0)])
async def test_brightness_steps_stay_between_0_and_100(monkeypatch, start, delta, expected):
    rig = await make_rig(monkeypatch, brightness=start)

    assert await rig.device.step_display_brightness(delta) == expected
    assert rig.apr.state["brightness"] == expected


# --------------------------------------------------------------------------- polling


async def wait_until(condition, timeout: float = 2.0) -> None:
    """Wait for something that happens in the background (the poll loop)."""
    async with asyncio.timeout(timeout):
        while not condition():
            await asyncio.sleep(0.01)


@pytest.fixture
def fast_polling(monkeypatch):
    monkeypatch.setattr(device_module, "POLL_INTERVAL", 0.02)
    monkeypatch.setattr(device_module, "FULL_REFRESH_INTERVAL", 3600)


async def test_changes_made_on_the_device_reach_the_remote(monkeypatch, fast_polling):
    rig = await make_rig(monkeypatch, vol=25)

    rig.apr.state.update(vol=60, mute=True, source="HDMI 4", mode="multich", power="0")

    await wait_until(lambda: rig.remote.last("media_player.dev1", "state") == "OFF")
    await settle()
    assert rig.remote.last("media_player.dev1", "volume") == 60
    assert rig.remote.last("media_player.dev1", "muted") is True
    assert rig.remote.last("media_player.dev1", "source") == "HDMI 4"
    assert rig.device.volume_pct == 60


async def test_relative_mode_shows_a_front_panel_change_in_db(monkeypatch, fast_polling):
    rig = await make_rig(monkeypatch, volume_mode="relative", vol=25)

    rig.apr.state["vol"] = 70

    await wait_until(lambda: rig.device.volume_pct == 70)
    await settle()
    assert rig.remote.last("media_player.dev1", "volume") == round(percent_to_db(70))


async def test_sensors_follow_a_change_made_on_the_device(monkeypatch, fast_polling):
    rig = await make_rig(monkeypatch, vol=25)

    rig.apr.state["vol"] = 40

    await wait_until(lambda: rig.remote.last("sensor.dev1.volume_absolute", "value") == "40.0")


async def test_dirac_filtering_changed_in_the_web_ui_reaches_the_remote(monkeypatch, fast_polling):
    rig = await make_rig(monkeypatch, dirac=False)

    rig.apr.state["dirac"] = True

    await wait_until(lambda: rig.remote.last("switch.dev1.dirac_filtering", "state") == "ON")
    await wait_until(lambda: rig.remote.last("sensor.dev1.dirac_filtering", "value") == "Active")


async def test_a_dirac_slot_changed_in_the_web_ui_reaches_the_remote(monkeypatch, fast_polling):
    rig = await make_rig(monkeypatch, slot=0)
    rig.device._dirac_slot_names_map = {0: "4dB current", 1: "2dB current", 2: "6dB current"}

    rig.apr.state["slot"] = 1

    await wait_until(lambda: rig.remote.last("sensor.dev1.dirac_active_slot", "value") == "2dB current")
    await wait_until(lambda: rig.remote.last("select.dev1.dirac_slot", "current_option") == "2dB current")


async def test_a_new_audio_signal_reaches_the_sensors_without_waiting_for_the_full_refresh(monkeypatch, fast_polling):
    rig = await make_rig(monkeypatch, bit=0, sample=0, format="PCM")
    assert rig.remote.last("sensor.dev1.audio_sample_rate", "value") == "No Signal"

    rig.apr.state.update(bit=24, sample=96000, format="Dolby TrueHD")

    await wait_until(lambda: rig.remote.last("sensor.dev1.audio_sample_rate", "value") == "96 kHz")
    await wait_until(lambda: rig.remote.last("sensor.dev1.audio_bit_depth", "value") == "24-bit")
    await wait_until(lambda: rig.remote.last("sensor.dev1.audio_format", "value") == "Dolby TrueHD")


async def test_a_failed_signal_read_keeps_the_last_known_signal(monkeypatch):
    rig = await make_rig(monkeypatch, sample=48000)
    rig.apr.failing.add("/v1/sample")

    await rig.device.refresh_state()

    assert rig.device.audio_signal.sample_rate == 48000


async def test_one_unreadable_signal_value_does_not_freeze_the_others(monkeypatch):
    rig = await make_rig(monkeypatch, format="PCM", sample=48000)
    rig.apr.failing.add("/v1/bit")
    rig.apr.state.update(format="Dolby TrueHD", sample=96000)

    await rig.device.refresh_state()

    assert rig.device.audio_signal == ("Dolby TrueHD", 24, 96000)
    

async def test_nothing_is_pushed_while_nothing_changes(monkeypatch, fast_polling):
    rig = await make_rig(monkeypatch)
    pushed = len(rig.remote.updates)
    requests = rig.apr.requests

    await wait_until(lambda: rig.apr.requests > requests + 15)  # many polls have happened
    await settle()

    assert len(rig.remote.updates) == pushed


async def test_the_slow_sensors_are_refreshed_on_the_slower_schedule(monkeypatch):
    monkeypatch.setattr(device_module, "POLL_INTERVAL", 0.02)
    monkeypatch.setattr(device_module, "FULL_REFRESH_INTERVAL", 0.1)
    monkeypatch.setattr(device_module, "SENSOR_CACHE_TTL", 0.05)
    rig = await make_rig(monkeypatch)

    rig.apr.state["brightness"] = 80  # not part of the core state that is watched

    await wait_until(lambda: rig.remote.last("sensor.dev1.display_brightness", "value") == "80")


async def test_a_volume_change_made_while_polling_is_not_overwritten(monkeypatch):
    rig = await make_rig(monkeypatch, vol=25)
    original_get = rig.device.get_volume

    async def get_volume_then_the_user_presses_a_button():
        old = await original_get()
        await rig.device.set_volume_pct(40)  # happens while the poll is still reading
        return old

    monkeypatch.setattr(rig.device, "get_volume", get_volume_then_the_user_presses_a_button)

    await rig.device.refresh_state()

    assert rig.device.volume_pct == 40


async def test_polling_survives_an_outage_and_catches_up(monkeypatch, fast_polling):
    rig = await make_rig(monkeypatch, vol=25)
    rig.apr.failing.add("/v1/power")
    await asyncio.sleep(0.1)  # several failed polls

    rig.apr.failing.clear()
    rig.apr.state["vol"] = 55

    await wait_until(lambda: rig.device.volume_pct == 55)


async def test_polling_stops_when_the_device_disconnects(monkeypatch, fast_polling):
    rig = await make_rig(monkeypatch)
    task = rig.device._poll_task
    assert task and not task.done()

    await rig.device.disconnect()
    requests = rig.apr.requests
    await asyncio.sleep(0.1)

    assert task.done() and rig.apr.requests == requests


async def test_reconnecting_does_not_start_a_second_poll_loop(monkeypatch, fast_polling):
    rig = await make_rig(monkeypatch)
    await rig.device.disconnect()

    assert await rig.device.connect()
    task = rig.device._poll_task
    assert await rig.device.connect()

    assert rig.device._poll_task is task


# --------------------------------------------------------------------------- reading the slot names again


def slot_name_reads(rig) -> int:
    return sum(1 for method, _ in rig.apr.rpcs if method == "GetDiracFilterSlots")


async def test_the_slot_names_are_read_again_when_they_are_old_enough(monkeypatch):
    rig = await make_rig(monkeypatch)
    rig.apr.atlas_replies["GetDiracFilterSlots"] = (200, slot_names_reply(["Movies", "Music"]))
    await rig.device.async_fetch_dirac_slot_names()
    reads = slot_name_reads(rig)

    await rig.device.refresh_state()
    assert slot_name_reads(rig) == reads  # just read: no need to ask again

    rig.apr.atlas_replies["GetDiracFilterSlots"] = (200, slot_names_reply(["Movies", "Music", "Late night"]))
    rig.device._slot_names_read_at -= SLOT_NAMES_MAX_AGE
    await rig.device.refresh_state()

    assert rig.device.dirac_slot_names == {0: "Movies", 1: "Music", 2: "Late night"}


async def test_a_change_in_the_slot_names_is_pushed_to_the_remote(monkeypatch):
    rig = await make_rig(monkeypatch)
    rig.apr.atlas_replies["GetDiracFilterSlots"] = (200, slot_names_reply(["Movies", "Music"]))
    await rig.device.async_fetch_dirac_slot_names()
    rig.device.push_update()
    await settle()

    rig.apr.atlas_replies["GetDiracFilterSlots"] = (200, slot_names_reply(["Movies", "Concert"]))
    rig.device._slot_names_read_at = float("-inf")
    assert await rig.device.refresh_state() is True  # something the entities show has changed


async def test_the_slot_names_are_read_again_when_the_processor_says_a_calibration_changed(monkeypatch):
    rig = await make_rig(monkeypatch, streams=True)
    await wait_until(lambda: rig.device.streams_live)
    await settle()
    rig.apr.atlas_replies["GetDiracFilterSlots"] = (200, slot_names_reply(["Movies", "Music"]))
    await rig.device.async_fetch_dirac_slot_names()
    assert rig.device._slot_names_read_at > float("-inf")

    rig.apr.stream("dirac", dsp2_lifecycle="UPDATING")
    await settle()

    assert rig.device._slot_names_read_at == float("-inf")


async def test_a_slot_with_no_name_makes_the_device_read_the_names_again(monkeypatch):
    rig = await make_rig(monkeypatch, streams=True)
    await wait_until(lambda: rig.device.streams_live)
    await settle()
    await rig.device.async_fetch_dirac_slot_names()

    rig.apr.stream("dirac", active_slot=9)
    await settle()

    assert rig.device.dirac_slot == 9
    assert rig.device._slot_names_read_at == float("-inf")
