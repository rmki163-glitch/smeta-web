"""
Единая точка импорта всех моделей.
Теперь `from app.models import Smeta` работает корректно.
"""

from app.models.smeta import Smeta
from app.models.smeta_item import SmetaItem
from app.models.dogovor import Dogovor
from app.models.work_type import WorkType
from app.models.zakazchik import Zakazchik
from app.models.nds_rate import NdsRate
from app.models.tarif import Tarif
from app.models.tarif_version import TarifVersion
from app.models.smeta_approval import SmetaApproval
from app.models.smeta_cost import SmetaCost
from app.models.responsible_person import ResponsiblePerson
from app.models.unit import Unit
from app.models.setting import Setting
from app.models.user import (
    User,
    UserSession,
    ROLE_ENGINEER,
    ROLE_MANAGER,
    ROLE_ADMIN,
    ROLE_CHOICES,
    ROLE_LABELS,
)
from app.models.user_store import UserStore
from app.models.catalog_group import CatalogGroup, ZakazchikCatalogGroup

__all__ = [
    "Smeta",
    "SmetaItem",
    "Dogovor",
    "WorkType",
    "Zakazchik",
    "NdsRate",
    "Tarif",
    "TarifVersion",
    "SmetaApproval",
    "SmetaCost",
    "ResponsiblePerson",
    "Unit",
    "Setting",
    "User",
    "UserSession",
    "UserStore",
    "CatalogGroup",
    "ZakazchikCatalogGroup",
    "ROLE_ENGINEER",
    "ROLE_MANAGER",
    "ROLE_ADMIN",
    "ROLE_CHOICES",
    "ROLE_LABELS",
]
