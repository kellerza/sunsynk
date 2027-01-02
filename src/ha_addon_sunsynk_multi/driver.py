#!/usr/bin/env python3
"""Run the addon."""

import logging
from typing import cast

from sunsynk import Sensor, Sunsynk, ValType
from sunsynk.connection import ModbusConnection, open_connection
from sunsynk.elinter import ELINTER_SCHEME, ElinterUnit
from sunsynk.helpers import slug
from sunsynk.solarman import SolarmanUnit
from sunsynk.sunsynk import HoldingUnit

from .a_inverter import STATE, AInverter
from .options import InverterOptions, Options, is_solarman_port
from .sensor_options import SOPT

_LOG = logging.getLogger(":")


async def callback_discovery_info(now: int) -> None:
    """Publish inverter callback statistics."""
    if now % 120 == 0:
        for ist in STATE:
            await ist.publish_stats(120)


def sensor_on_update(sen: Sensor, _new: ValType, _old: ValType) -> None:
    """React to sensor updates."""
    if sen not in SOPT or not SOPT[sen].affects:
        return
    _LOG.debug(
        "%s changed: Rebuild discovery for %s",
        sen.name,
        ", ".join(s.id for s in SOPT[sen].affects),
    )
    for ist in STATE:
        if ist.mqtt_dev.id == "":
            continue
        ist.hass_create_discovery_info()
        ist.mqtt_dev.flag_discovery()


def _shared_modbus_connection(opt: Options, *, port: str) -> ModbusConnection:
    """One ``ModbusConnection`` per port; reused across MODBUS_IDs."""
    conn = AInverter.connections.get(port)
    if conn is None:
        conn = open_connection(
            port, timeout=opt.timeout, message_spacing=opt.read_message_spacing
        )
        AInverter.connections[port] = conn
        _LOG.debug("Opened Modbus connection for %s", port)
    else:
        _LOG.debug("Reusing Modbus connection for %s", port)
    return conn


def create_sunsynk(opt: Options, iopt: InverterOptions) -> Sunsynk:
    """Build a per-inverter ``Sunsynk`` (shared connection when Modbus)."""
    port = iopt.port or opt.debug_device

    if port.startswith(ELINTER_SCHEME):
        write_serial = ""
        if iopt.elinter_allow_writes is True:
            write_serial = iopt.serial_nr.replace("_", "")
            if (
                opt.sensor_definitions != "single-phase"
                or not write_serial.isalnum()
                or not write_serial.isascii()
                or not 5 <= len(write_serial) <= 10
            ):
                raise ValueError(
                    "E-Linter writes require single-phase and the inverter serial number"
                )
        names = list(opt.sensors)
        if opt.inverters and opt.inverters[0] is iopt:
            names.extend(opt.sensors_first_inverter)
        logger = ElinterUnit(
            read_attempts=opt.read_attempts,
            write_serial=write_serial,
            named_settings=frozenset(slug(name) for name in names),
            port=port,
            server_id=iopt.modbus_id,
            timeout=opt.timeout,
            message_spacing=opt.read_message_spacing,
        )
        ss = Sunsynk(
            unit=logger,
            port=port,
            timeout=opt.timeout,
            read_attempts=opt.read_attempts,
            read_sensors_batch_size=min(opt.read_sensors_batch_size, 20),
            allow_gap=opt.read_allow_gap,
        )
    elif is_solarman_port(port):
        if port in AInverter.solarman_ports:
            _LOG.warning("Reusing a Solarman port is not supported (%s)", port)
        AInverter.solarman_ports.add(port)
        unit = SolarmanUnit(
            port=port,
            dongle_serial_number=iopt.dongle_serial_number,
            server_id=iopt.modbus_id,
            timeout=opt.timeout,
        )
        ss = Sunsynk(
            unit=unit,
            port=port,
            timeout=opt.timeout,
            read_attempts=opt.read_attempts,
            read_sensors_batch_size=opt.read_sensors_batch_size,
            allow_gap=opt.read_allow_gap,
        )
    else:
        conn = _shared_modbus_connection(opt, port=port)
        ss = Sunsynk(
            # ponytail: see Sunsynk.from_url — TmodbusUnit vs HoldingUnit Coroutine typing
            unit=cast(HoldingUnit, conn.for_unit(iopt.modbus_id)),
            connection=conn,
            port=port,
            timeout=opt.timeout,
            read_attempts=opt.read_attempts,
            read_sensors_batch_size=opt.read_sensors_batch_size,
            allow_gap=opt.read_allow_gap,
        )

    _LOG.debug("Sunsynk: %s - inv:%s", ss, iopt)
    return ss


def init_driver(opt: Options) -> None:
    """Init Sunsynk driver for each inverter."""
    STATE.clear()
    AInverter.connections.clear()
    AInverter.solarman_ports.clear()
    loggers: set[str] = set()
    for idx, inv in enumerate(opt.inverters):
        port = inv.port or opt.debug_device
        if port.startswith(ELINTER_SCHEME):
            if port in loggers:
                raise ValueError("Use only one inverter per E-Linter logger")
            loggers.add(port)
        ss = create_sunsynk(opt, inv)
        ist = AInverter(opt=inv, index=idx, inv=ss)
        ss.state = ist.state
        ist.state.onchange = sensor_on_update
        STATE.append(ist)
