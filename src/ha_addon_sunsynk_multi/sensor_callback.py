"""Sensor callback."""

import asyncio
import logging
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Self

from sunsynk import WATT, RWSensor, Sensor, ValType
from sunsynk.utils import pretty_table, table_data

from .a_inverter import AInverter
from .a_sensor import ASensor, SensorOption
from .near_realtime import NEAR_REALTIME
from .options import OPT
from .sensor_options import SOPT
from .timer_callback import AsyncCallback

_LOG = logging.getLogger(__name__)


@dataclass(slots=True)
class SensorRun:
    """Sensor run schedule."""

    next_run: int = 0
    sensors: set[SensorOption] = field(default_factory=set)


@dataclass(slots=True)
class SensorSchedule:
    """Sensor run schedule."""

    read: dict[int, SensorRun] = field(default_factory=lambda: defaultdict(SensorRun))
    report: dict[int, SensorRun] = field(default_factory=lambda: defaultdict(SensorRun))

    def build_schedules(self, idx: int) -> Self:
        """Build schedules."""
        self.read.clear()
        self.report.clear()
        first = idx == 0

        for sopt in SOPT.values():
            if not first and sopt.first:
                continue
            if sopt.schedule.read_every:
                self.read[sopt.schedule.read_every].sensors.add(sopt)
            if not sopt.visible:
                continue
            if sopt.schedule.report_every:
                self.report[sopt.schedule.report_every].sensors.add(sopt)

        if idx < 2:
            self.print_schedule("Read every", idx, self.read)
            self.print_schedule("Report every", idx, self.report)

        return self

    def print_schedule(self, title: str, idx: int, sch: dict[int, SensorRun]) -> None:
        """Print the sensor schedule."""
        data = [
            {"s": e, "Sensors": ", ".join(s.sensor.id for s in r.sensors)}
            for e, r in sch.items()
        ]
        tab = pretty_table(*table_data(data))
        inv_ref = ">1" if idx > 1 else "1"
        _LOG.debug("%s (inverter %s)\n%s", title, inv_ref, tab.get_string())


def build_callback_schedule(ist: AInverter) -> None:  # noqa: PLR0915
    """Build the callback schedule."""
    ist.sched = SensorSchedule().build_schedules(ist.index)  # type: ignore[assignment]
    atsk = None

    async def callback_sensor(now: int) -> None:  # noqa: PLR0915 PLR0912
        """Read or write sensors."""
        sensors_to_read: set[Sensor] = set()
        sensors_to_publish: set[ASensor] = set()

        if ist.lifecycle != "running":
            await ist.lifecycle_attempt_recovery()
            if ist.lifecycle != "running":
                return

        await ist.inv.connect()  # Check that we are connected #395

        # Flush pending writes
        while ist.write_queue:
            sensor, value = ist.write_queue.popitem(last=False)
            if not isinstance(sensor, RWSensor):
                continue
            for attempt in range(1, OPT.write_verify_attempts + 1):
                delay_multiplier = 2 ** (attempt - 1)
                await asyncio.sleep(OPT.write_spacing * delay_multiplier)
                try:
                    expected_value = sensor.reg_to_value(
                        sensor.value_to_reg(value, ist.state)
                    )
                    await ist.write_sensor(sensor, value)
                    await asyncio.sleep(OPT.write_read_delay * delay_multiplier)
                    read_ok = await ist.read_sensors(sensors=[sensor], msg=sensor.name)
                except Exception as err:
                    _LOG.error("Failed to write %s=%s: %s", sensor.id, value, err)
                    break

                actual_value = ist.state[sensor]
                if read_ok and actual_value == expected_value:
                    sensors_to_publish.add(ist.ss[sensor.id])
                    break

                reason = "read failed" if not read_ok else "read value mismatch"
                if attempt < OPT.write_verify_attempts:
                    _LOG.warning(
                        "Could not verify write for %s: requested %s, read %s "
                        "(%s, attempt %s/%s); retrying",
                        sensor.id,
                        expected_value,
                        actual_value,
                        reason,
                        attempt,
                        OPT.write_verify_attempts,
                    )
                else:
                    _LOG.error(
                        "Write verification failed for %s: requested %s, read %s "
                        "(%s) after %s attempts",
                        sensor.id,
                        expected_value,
                        actual_value,
                        reason,
                        OPT.write_verify_attempts,
                    )

        # add all read items
        for sec, srun in ist.sched.read.items():
            if now % sec == 0 or srun.next_run <= now:
                sensors_to_read.update(s.sensor for s in srun.sensors)
                srun.next_run = now + sec
        # perform the read
        if sensors_to_read:
            _LOG.debug("Read: %s", len(sensors_to_read))
            await ist.read_sensors(
                sensors=sensors_to_read,
                msg="poll_need_to_read",
            )
            sensors_to_publish.update(ist.ss[s.id] for s in sensors_to_read)

        # Publish to MQTT
        pub: dict[ASensor, ValType] = {}
        # Check significant change reporting
        for asen in sensors_to_publish:
            sensor = asen.opt.sensor
            # Near realtime (#401): publish last W sample after every read
            if (
                NEAR_REALTIME.enabled
                and sensor.unit == WATT
                and sensor in ist.state.history
            ):
                pub[asen] = ist.state.history[sensor][-1]
                continue
            if sensor in ist.state.historynn:
                hist = ist.state.historynn[sensor]
                chg = hist[0] != hist[-1]
                if chg and asen.opt.schedule.change_any:
                    pub[asen] = hist[-1]
            elif asen.opt.schedule.change_any:
                # make sure it is part of historynn
                last = (
                    ist.state.history.pop(sensor)[-1]
                    if sensor in ist.state.history
                    else None
                )
                if last is not None:
                    pub[asen] = last
                ist.state.historynn[sensor] = [None, last]
            elif sensor in ist.state.history:
                last = ist.state.history[sensor][-1]
                if asen.opt.schedule.significant_change(
                    history=ist.state.history[sensor][:-1],
                    last=last,
                ):
                    ist.state.history[sensor].clear()
                    ist.state.history[sensor].append(last)
                    pub[asen] = last

        # check fixed reporting
        for sec, srun in ist.sched.report.items():
            if now % sec == 0 or srun.next_run <= now:
                # get list of ASensor from SensorOption
                sens = [a for a in ist.ss.values() if a.opt in srun.sensors]
                for asen in sens:
                    if asen in pub:
                        continue
                    sensor = asen.opt.sensor
                    if NEAR_REALTIME.enabled and sensor.unit == WATT:
                        continue
                    # Non-numeric value
                    if sensor in ist.state.historynn:
                        pub[asen] = ist.state.historynn[sensor][-1]
                        continue
                    # average value is n
                    try:
                        pub[asen] = ist.state.history_average(sensor)
                    except ValueError:
                        _LOG.warning("No history for %s", sensor)
                srun.next_run = now + sec

        if pub:
            nonlocal atsk
            atsk = asyncio.create_task(ist.publish_sensors(states=pub))

    ist.cb = AsyncCallback(
        name=f"read {ist.opt.ha_prefix}",
        every=1,
        callback=callback_sensor,
        keep_stats=True,
        offset_ms=ist.index * 250,
    )
