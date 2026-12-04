"""领域服务注册表：通用资源路由按模块 key 分派到独立业务服务。"""
from __future__ import annotations

from app.services.base import BaseModuleService
from app.services.project import ProjectService
from app.services.protocol import ProtocolService
from app.services.reagent import ReagentService
from app.services.sample import SampleService
from app.services.observation import ObservationService
from app.services.instrument import InstrumentService
from app.services.conclusion import ConclusionService
from app.services.deviation import DeviationService
from app.services.temperature import TemperatureService
from app.services.consumable import ConsumableService
from app.services.specimen import SpecimenService
from app.services.handover import HandoverVoucherModuleService, handover_service
from app.services.culture import CultureService
from app.services.sterilization import SterilizationService
from app.services.solution import SolutionService
from app.services.method import MethodService
from app.services.validation import ValidationService
from app.services.waste import WasteService
from app.services.safety import SafetyService
from app.services.reference import ReferenceService
from app.services.review import ReviewService

SERVICES: dict[str, BaseModuleService] = {
    "project": ProjectService(),
    "protocol": ProtocolService(),
    "reagent": ReagentService(),
    "sample": SampleService(),
    "observation": ObservationService(),
    "instrument": InstrumentService(),
    "conclusion": ConclusionService(),
    "deviation": DeviationService(),
    "temperature": TemperatureService(),
    "consumable": ConsumableService(),
    "specimen": SpecimenService(),
    # 交接补录凭证的统一资源契约；handover_voucher / supplement 为路径别名。
    "handover": HandoverVoucherModuleService(),
    "handover_voucher": HandoverVoucherModuleService(),
    "supplement": HandoverVoucherModuleService(),
    "culture": CultureService(),
    "sterilization": SterilizationService(),
    "solution": SolutionService(),
    "method": MethodService(),
    "validation": ValidationService(),
    "waste": WasteService(),
    "safety": SafetyService(),
    "reference": ReferenceService(),
    "review": ReviewService(),
}


def service_for(module: str) -> BaseModuleService | None:
    return SERVICES.get(module)
