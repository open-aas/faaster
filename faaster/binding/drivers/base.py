from abc import ABC, abstractmethod
from typing import Any, Awaitable, Callable, Dict, List, Optional, Type

from faaster.binding.model import AssetInterface, PropertyAffordance
from faaster.log import get_logger


logger = get_logger(__name__)

#: entry point group for third-party drivers:
#:   [project.entry-points."faaster.bindings"]
#:   "modbus+tcp" = "my_package.modbus:ModbusDriver"
ENTRY_POINT_GROUP = "faaster.bindings"

ValueCallback = Callable[[PropertyAffordance, Any], Awaitable[None]]


class IAssetDriver(ABC):
    """
    Read-only connection to an asset interface described in the AID.

    The driver owns the connection: it reconnects by itself and, on every
    (re)connection, delivers the observed values again, so the binder does
    not need to know whether the link dropped.
    """

    #: URI schemes served by the driver (EndpointMetadata base)
    schemes: List[str] = []

    def __init__(self, interface: AssetInterface) -> None:
        self.interface = interface

    @abstractmethod
    async def start(
        self,
        observe: List[PropertyAffordance],
        on_value: ValueCallback,
        poll: Optional[Dict[str, float]] = None,
    ) -> None:
        """
        Connects and starts delivering on_value(affordance, value) for each
        point in observe. Points with an interval in poll (seconds, by name)
        are read periodically instead of subscribed.
        """
        ...

    @abstractmethod
    async def stop(self) -> None:
        ...

    @property
    @abstractmethod
    def connected(self) -> bool:
        ...


def _builtin_drivers() -> Dict[str, Type[IAssetDriver]]:
    from faaster.binding.drivers.opcua import OpcUaDriver
    return {scheme: OpcUaDriver for scheme in OpcUaDriver.schemes}


def load_drivers() -> Dict[str, Type[IAssetDriver]]:
    """Built-in drivers plus those registered by entry point (these take priority)."""
    from importlib.metadata import entry_points

    drivers = _builtin_drivers()
    for ep in entry_points(group=ENTRY_POINT_GROUP):
        try:
            drivers[ep.name] = ep.load()
            logger.info("binding.driver.registered", scheme=ep.name, driver=ep.value)
        except Exception as exc:
            logger.error("binding.driver.load_failed", scheme=ep.name, error=str(exc))
    return drivers
