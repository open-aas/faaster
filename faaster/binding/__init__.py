"""
Declarative, read-only asset → AAS binding through the AID (IDTA 02017) and
AIMC (IDTA 02027) submodels. See binder.AssetBinder.
"""

from faaster.binding.binder import AssetBinder
from faaster.binding.drivers.base import IAssetDriver

__all__ = ["AssetBinder", "IAssetDriver"]
