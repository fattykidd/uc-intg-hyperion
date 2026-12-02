"""
Tests for the number entities: the volume limits and the tone of the active input.

Commands are sent through each entity's public command() method, the same path the Remote uses.
"""

import asyncio

import pytest
from ucapi import StatusCodes
from ucapi.button import Commands as ButtonCommands
from ucapi.number import Attributes, Commands, DeviceClasses, DisplayMode, Options, States

from fakes import make_rig, settle, wait_until

MAX_VOLUME = "max_volume"
POWER_ON_VOLUME = "power_on_volume"
BASS = "input_bass"
TREBLE = "input_treble"


def posts_to(rig, prefix):
    """The payloads or paths of every REST POST whose path starts with prefix."""
    return [(path, payload) for path, payload in rig.apr.posts if path.startswith(prefix)]


def shown(rig, name):
    return rig.remote.last(f"number.dev1.{name}", Attributes.VALUE)


def state_of(rig, name):
    return rig.remote.last(f"number.dev1.{name}", Attributes.STATE)


# --------------------------------------------------------------------------- the definitions


@pytest.mark.parametrize(
    ("name", "minimum", "maximum"),
    [(MAX_VOLUME, 0, 100), (POWER_ON_VOLUME, 0, 100), (BASS, -12, 12), (TREBLE, -12, 12)],
)
async def test_the_sliders_have_whole_number_steps_in_their_range(monkeypatch, name, minimum, maximum):
    rig = await make_rig(monkeypatch, connect=False)

    options = rig.entity("number", name).options

    assert options[Options.MIN] == minimum
    assert options[Options.MAX] == maximum
    assert options[Options.STEP] == 1
    assert options[Options.DECIMALS] == 0
    assert options[Options.DISPLAY_MODE] == DisplayMode.SLIDER


async def test_the_volume_limits_are_percentages_and_the_tone_controls_are_audio_levels(monkeypatch):
    rig = await make_rig(monkeypatch, connect=False)

    for name in (MAX_VOLUME, POWER_ON_VOLUME):
        assert rig.entity("number", name).options[Options.UNIT] == "%"
        assert rig.entity("number", name).device_class is None
    for name in (BASS, TREBLE):
        assert Options.UNIT not in rig.entity("number", name).options  # the audio level class already means dB
        assert rig.entity("number", name).device_class == DeviceClasses.AUDIO_LEVEL


# --------------------------------------------------------------------------- what they show


async def test_they_show_what_the_device_has(monkeypatch):
    rig = await make_rig(monkeypatch, maxvol=80, onvol=20, bass=4, treble=-3)

    assert [shown(rig, name) for name in (MAX_VOLUME, POWER_ON_VOLUME, BASS, TREBLE)] == [80, 20, 4, -3]
    assert state_of(rig, MAX_VOLUME) == States.ON


async def test_they_are_unavailable_while_the_device_is_not_connected(monkeypatch):
    rig = await make_rig(monkeypatch, connect=False)

    for name in (MAX_VOLUME, POWER_ON_VOLUME, BASS, TREBLE):
        await rig.entity("number", name).sync_state()
        assert state_of(rig, name) == States.UNAVAILABLE
        assert shown(rig, name) is None


async def test_the_tone_controls_are_unavailable_without_an_active_input(monkeypatch):
    rig = await make_rig(monkeypatch, source="")

    assert state_of(rig, BASS) == States.UNAVAILABLE
    assert state_of(rig, TREBLE) == States.UNAVAILABLE
    assert state_of(rig, MAX_VOLUME) == States.ON  # the limits don't depend on the input


async def test_a_limit_changed_on_the_processor_reaches_the_remote(monkeypatch):
    rig = await make_rig(monkeypatch, streams=True, maxvol=80)
    await wait_until(lambda: rig.device.streams_live)

    rig.apr.state["maxvol"] = 65
    rig.apr.stream("audio")
    await settle()

    assert shown(rig, MAX_VOLUME) == 65


# --------------------------------------------------------------------------- commands


async def test_set_value_sends_the_value_and_shows_it_at_once(monkeypatch):
    rig = await make_rig(monkeypatch)

    status = await rig.command(rig.entity("number", MAX_VOLUME), Commands.SET_VALUE, {"value": 70})

    assert status == StatusCodes.OK
    assert shown(rig, MAX_VOLUME) == 70  # before the device has been told
    await wait_until(lambda: posts_to(rig, "/v1/maxvol"))
    assert posts_to(rig, "/v1/maxvol") == [("/v1/maxvol", {"level": 70})]
    await settle()
    assert shown(rig, MAX_VOLUME) == 70


async def test_power_on_volume_goes_to_its_own_endpoint(monkeypatch):
    rig = await make_rig(monkeypatch)

    await rig.command(rig.entity("number", POWER_ON_VOLUME), Commands.SET_VALUE, {"value": 15})

    await wait_until(lambda: posts_to(rig, "/v1/onvol"))
    assert posts_to(rig, "/v1/onvol") == [("/v1/onvol", {"level": 15})]
    assert rig.apr.rejected == []


@pytest.mark.parametrize(
    ("name", "asked", "sent"),
    [(MAX_VOLUME, 150, 100), (MAX_VOLUME, -5, 0), (BASS, 20, 12), (TREBLE, -20, -12), (BASS, 3.6, 4)],
)
async def test_values_are_rounded_and_kept_inside_the_range(monkeypatch, name, asked, sent):
    rig = await make_rig(monkeypatch)

    await rig.command(rig.entity("number", name), Commands.SET_VALUE, {"value": asked})

    assert shown(rig, name) == sent
    await wait_until(lambda: rig.apr.posts)
    assert rig.apr.rejected == []
    value = rig.apr.posts[-1][1]["level"] if name == MAX_VOLUME else int(rig.apr.posts[-1][0].rsplit("/", 1)[1])
    assert value == sent


@pytest.mark.parametrize(
    ("command", "params", "expected"),
    [
        (Commands.INCREMENT, None, 81),
        (Commands.DECREMENT, None, 79),
        (Commands.INCREMENT, {"step": 5}, 85),
        (Commands.DECREMENT, {"step": 10}, 70),
        (Commands.INCREMENT, {"step": 50}, 100),
    ],
)
async def test_increment_and_decrement_move_the_shown_value(monkeypatch, command, params, expected):
    rig = await make_rig(monkeypatch, maxvol=80)

    assert await rig.command(rig.entity("number", MAX_VOLUME), command, params) == StatusCodes.OK

    assert shown(rig, MAX_VOLUME) == expected
    await wait_until(lambda: posts_to(rig, "/v1/maxvol"))
    assert posts_to(rig, "/v1/maxvol")[-1][1] == {"level": expected}


async def test_pressing_increment_quickly_adds_up(monkeypatch):
    rig = await make_rig(monkeypatch, maxvol=50)
    entity = rig.entity("number", MAX_VOLUME)

    for _ in range(5):
        await rig.command(entity, Commands.INCREMENT)

    assert shown(rig, MAX_VOLUME) == 55
    await wait_until(lambda: posts_to(rig, "/v1/maxvol")[-1:] == [("/v1/maxvol", {"level": 55})])


async def test_a_dragged_slider_sends_fewer_writes_than_values_and_ends_on_the_last(monkeypatch):
    rig = await make_rig(monkeypatch)
    entity = rig.entity("number", MAX_VOLUME)

    for value in range(30, 61):
        await rig.command(entity, Commands.SET_VALUE, {"value": value})

    await wait_until(lambda: posts_to(rig, "/v1/maxvol")[-1:] == [("/v1/maxvol", {"level": 60})])
    await settle()
    assert len(posts_to(rig, "/v1/maxvol")) < 31
    assert shown(rig, MAX_VOLUME) == 60
    assert rig.apr.state["maxvol"] == 60


async def test_the_old_value_does_not_come_back_while_a_change_is_on_its_way(monkeypatch):
    rig = await make_rig(monkeypatch, maxvol=80)
    entity = rig.entity("number", MAX_VOLUME)
    release = asyncio.Event()
    write = rig.device.set_max_volume

    async def slow_write(level):  # the device takes a while to accept the change
        await release.wait()
        await write(level)

    monkeypatch.setattr(rig.device, "set_max_volume", slow_write)

    await rig.command(entity, Commands.SET_VALUE, {"value": 40})
    rig.device.push_update()  # something else changed, so every entity refreshes from what the device says
    await settle()
    assert shown(rig, MAX_VOLUME) == 40  # the device still says 80

    release.set()
    await wait_until(lambda: rig.apr.state["maxvol"] == 40)
    await settle()
    assert shown(rig, MAX_VOLUME) == 40


async def test_a_bad_command_is_refused(monkeypatch):
    rig = await make_rig(monkeypatch)
    entity = rig.entity("number", MAX_VOLUME)

    assert await rig.command(entity, Commands.SET_VALUE, {}) == StatusCodes.BAD_REQUEST
    assert await rig.command(entity, Commands.SET_VALUE, {"value": "loud"}) == StatusCodes.BAD_REQUEST
    assert await rig.command(entity, Commands.SET_VALUE, {"value": True}) == StatusCodes.BAD_REQUEST
    assert await rig.command(entity, Commands.INCREMENT, {"step": "a lot"}) == StatusCodes.BAD_REQUEST
    assert await rig.command(entity, "explode") == StatusCodes.NOT_IMPLEMENTED
    assert posts_to(rig, "/v1/maxvol") == []


async def test_a_command_while_disconnected_is_refused(monkeypatch):
    rig = await make_rig(monkeypatch, connect=False)

    status = await rig.command(rig.entity("number", MAX_VOLUME), Commands.SET_VALUE, {"value": 50})

    assert status == StatusCodes.SERVICE_UNAVAILABLE


async def test_a_refused_write_goes_back_to_what_the_device_has(monkeypatch):
    rig = await make_rig(monkeypatch, maxvol=80)
    rig.apr.failing_posts.add("/v1/maxvol")

    await rig.command(rig.entity("number", MAX_VOLUME), Commands.SET_VALUE, {"value": 40})
    await wait_until(lambda: shown(rig, MAX_VOLUME) == 80)

    assert rig.apr.state["maxvol"] == 80


# --------------------------------------------------------------------------- tone follows the input


async def test_a_tone_change_goes_to_the_active_input(monkeypatch):
    rig = await make_rig(monkeypatch, streams=True, source="HDMI 2")
    await wait_until(lambda: rig.device.streams_live)

    await rig.command(rig.entity("number", BASS), Commands.SET_VALUE, {"value": 5})
    await wait_until(lambda: posts_to(rig, "/api/atlas/input/"))
    first = posts_to(rig, "/api/atlas/input/")[-1][0]

    rig.apr.state["source"] = "HDMI 3"
    rig.apr.stream("inputs", active_audio_name="HDMI 3", active_input="HDMI 3")
    await settle()
    await rig.command(rig.entity("number", BASS), Commands.SET_VALUE, {"value": -2})
    await wait_until(lambda: posts_to(rig, "/api/atlas/input/")[-1][0] != first)
    second = posts_to(rig, "/api/atlas/input/")[-1][0]

    assert first.endswith("/bass/5")
    assert second.endswith("/bass/-2")
    assert first.rsplit("/bass/", 1)[0] != second.rsplit("/bass/", 1)[0]  # a different input's address


async def test_the_tone_controls_show_the_new_input_after_a_switch(monkeypatch):
    rig = await make_rig(monkeypatch, streams=True, source="HDMI 2", bass=4)
    await wait_until(lambda: rig.device.streams_live)
    assert shown(rig, BASS) == 4

    rig.apr.state.update(source="HDMI 3", bass=-6)  # the other input has its own tone
    rig.apr.stream("inputs", active_audio_name="HDMI 3", active_input="HDMI 3")
    await settle()

    assert shown(rig, BASS) == -6
    reads = [url for method, url, _ in rig.apr.log if method == "GET" and url.endswith("/bass")]
    assert reads[-1] != reads[0]  # it asked the new input, not the old one


@pytest.mark.parametrize(
    ("button", "name", "expected"), [("bass_up", BASS, 5), ("bass_down", BASS, 3), ("treble_up", TREBLE, -2)]
)
async def test_the_tone_buttons_move_the_sliders_at_once(monkeypatch, button, name, expected):
    rig = await make_rig(monkeypatch, bass=4, treble=-3)

    await rig.command(rig.entity("button", button), ButtonCommands.PUSH)
    await settle()

    assert shown(rig, name) == expected
    assert rig.remote.last(f"sensor.dev1.input_{name.removeprefix('input_')}", "value") == str(expected)
