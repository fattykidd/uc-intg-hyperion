"""
Number entities for the AudioControl Hyperion APR-16 integration.

Sliders for the volume limits (maximum volume and power-on volume) and for the bass and treble of whichever
input is active. Each entity only says what it is called, its range, and how to read and write its value;
Apr16Number does the rest.

A slider can send many values in a second, so a command returns at once and the entity shows the new value
straight away. One write at a time goes to the device, and it is always the newest value asked for.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from ucapi import StatusCodes
from ucapi.number import Attributes, Commands, DeviceClasses, DisplayMode, Options, States
from ucapi_framework import NumberEntity

from const import TONE_MAX_DB, TONE_MIN_DB
from device import Apr16

_LOG = logging.getLogger(__name__)


class Apr16Number(NumberEntity):
    """
    Base class for APR-16 number entities.

    Subclasses set ``suffix``, ``label``, ``minimum`` and ``maximum`` (together with the optional ``unit`` or
    ``device_class`` they describe the slider), and implement ``read()`` and ``write()``.
    """

    suffix: str
    """Last part of the entity id, e.g. "max_volume" gives "number.<device>.max_volume"."""

    label: str
    """Name shown on the remote, after the device name."""

    minimum: int
    maximum: int

    unit: str | None = None
    """Unit shown next to the value. Left out when the device class already gives one."""

    device_class: DeviceClasses | None = None

    def __init__(self, device_config, device: Apr16) -> None:
        options: dict[str, Any] = {
            Options.MIN: self.minimum,
            Options.MAX: self.maximum,
            Options.STEP: 1,
            Options.DECIMALS: 0,
            Options.DISPLAY_MODE: DisplayMode.SLIDER,
        }
        if self.unit:
            options[Options.UNIT] = self.unit

        super().__init__(
            f"number.{device_config.identifier}.{self.suffix}",
            f"{device_config.name} {self.label}",
            [],  # the value feature is always there
            {Attributes.STATE: States.UNAVAILABLE, Attributes.VALUE: None},
            device_class=self.device_class,
            options=options,
            cmd_handler=self._handle_command,
        )
        self._device = device
        self._device_config = device_config
        self._pending: int | None = None  # the newest value asked for that the device has not been sent yet
        self._sender: asyncio.Task | None = None  # sends _pending; one write at a time
        self.subscribe_to_device(device)

    async def read(self) -> int | None:
        """Return the value on the device, or None if there isn't one to show."""
        raise NotImplementedError

    async def write(self, value: int) -> None:
        """Send a value to the device."""
        raise NotImplementedError

    @property
    def _writing(self) -> bool:
        """True while a value the user chose is waiting to be sent or on its way."""
        return self._pending is not None or (self._sender is not None and not self._sender.done())

    def _show(self, value: int | None) -> None:
        """Show a value, or mark the entity unavailable if there is none."""
        if value is None:
            self.update({Attributes.STATE: States.UNAVAILABLE, Attributes.VALUE: None})
        else:
            self.update({Attributes.STATE: States.ON, Attributes.VALUE: value})

    async def sync_state(self) -> None:
        """Show what the device has, unless the user is in the middle of changing it."""
        if self._writing:
            return  # what the device still says is older than what was just chosen

        value = None
        if self._device.is_connected:
            try:
                value = await self.read()
            except Exception as err:
                _LOG.debug("[%s] Could not read %s: %s", self._device.log_id, self.label, err)

        if not self._writing:  # the user may have started a change while the device was read
            self._show(value)

    async def _handle_command(self, entity: Any, cmd_id: str, params: dict[str, Any] | None) -> StatusCodes:
        """Handle set_value, increment and decrement from the remote."""
        params = params or {}

        if cmd_id == Commands.SET_VALUE:
            target = params.get("value")
        elif cmd_id in (Commands.INCREMENT, Commands.DECREMENT):
            step = params.get("step", 1)
            shown = self.value
            if shown is None or not _is_number(step):
                return StatusCodes.BAD_REQUEST
            target = shown + step if cmd_id == Commands.INCREMENT else shown - step
        else:
            return StatusCodes.NOT_IMPLEMENTED

        if not _is_number(target):
            return StatusCodes.BAD_REQUEST
        if not self._device.is_connected:
            return StatusCodes.SERVICE_UNAVAILABLE

        value = max(self.minimum, min(self.maximum, round(target)))
        self._show(value)
        self._pending = value
        if self._sender is None or self._sender.done():
            self._sender = asyncio.get_running_loop().create_task(self._send_pending())
        return StatusCodes.OK

    async def _send_pending(self) -> None:
        """Send the newest value asked for, and again if another one was asked for meanwhile."""
        while self._pending is not None:
            value, self._pending = self._pending, None
            try:
                await self.write(value)
            except Exception as err:
                _LOG.error("[%s] Failed to set %s to %s: %s", self._device.log_id, self.label, value, err)
                self._pending = None
                break

        # Whether it worked or not, show what the device has now.
        self._sender = None
        await self.sync_state()


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class Apr16MaxVolumeNumber(Apr16Number):
    """The highest volume the device allows, in percent."""

    suffix = "max_volume"
    label = "Maximum Volume"
    minimum, maximum = 0, 100
    unit = "%"

    async def read(self) -> int | None:
        return self._device.max_volume

    async def write(self, value: int) -> None:
        await self._device.set_max_volume(value)


class Apr16PowerOnVolumeNumber(Apr16Number):
    """The volume the device starts at when it is switched on, in percent."""

    suffix = "power_on_volume"
    label = "Power-On Volume"
    minimum, maximum = 0, 100
    unit = "%"

    async def read(self) -> int | None:
        return self._device.power_on_volume

    async def write(self, value: int) -> None:
        await self._device.set_power_on_volume(value)


class Apr16ToneNumber(Apr16Number):
    """
    Base class for the bass and treble of the active input.

    Tone is stored per input, so these follow the input that is active: they show its tone, and a change goes
    to it. Without an active input there is nothing to show or change.
    """

    minimum, maximum = TONE_MIN_DB, TONE_MAX_DB
    device_class = DeviceClasses.AUDIO_LEVEL

    band: str
    """"bass" or "treble"."""

    async def _active_input(self) -> str | None:
        return await self._device.cached("active_input", self._device.get_active_input) or None

    async def read(self) -> int | None:
        if (active_input := await self._active_input()) is None:
            return None
        read = self._device.get_input_bass if self.band == "bass" else self._device.get_input_treble
        return await self._device.cached(f"{self.band}:{active_input}", lambda: read(active_input))

    async def write(self, value: int) -> None:
        if (active_input := await self._active_input()) is None:
            raise RuntimeError("no input is active")
        write = self._device.set_input_bass if self.band == "bass" else self._device.set_input_treble
        await write(active_input, value)


class Apr16BassNumber(Apr16ToneNumber):
    """Bass of the active input (-12 to +12 dB)."""

    suffix = "input_bass"
    label = "Input Bass"
    band = "bass"


class Apr16TrebleNumber(Apr16ToneNumber):
    """Treble of the active input (-12 to +12 dB)."""

    suffix = "input_treble"
    label = "Input Treble"
    band = "treble"
