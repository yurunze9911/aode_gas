"""奥德天然气集成 - 传感器实体

传感器数据全部来自本地 JSON 文件，每 30 秒轮询检测变化。
- 基础传感器：余额、数据、缴费记录、单价、合计、本月、上月（始终存在）
- 月度数据：以 ``monthlist`` 属性挂在「燃气数据」传感器上（不单独建实体）
- 阶梯数据：以 ``计费标准`` 属性输出，供卡片阶梯指示器直接读取年度累计用量
"""

import logging
from datetime import timedelta, datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorEntity,
    SensorDeviceClass,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfVolume
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.helpers import entity_registry as er

from .const import (
    DOMAIN,
    DEVICE_NAME,
    SENSOR_GAS_BALANCE,
    SENSOR_GAS_DATA,
    SENSOR_GAS_JIAOFEI,
    SENSOR_GAS_PRICE,
    SENSOR_GAS_TOTAL,
    SENSOR_GAS_BENYUE,
    SENSOR_GAS_SHANGYUE,
)
from .coordinator import AodeGasCoordinator
from .store import GasStore

_LOGGER = logging.getLogger(__name__)

_POLL_INTERVAL = timedelta(seconds=30)

_ALL_SENSORS: list = []  # 所有传感器，供手动刷新时主动更新状态

# ---- 内存缓存 ----
_cached_gas_usage: dict | None = None
_cached_usage_hash: int = 0
_device_info: dict = {}
_card_id: str = ""  # 用于生成 entity_id 前缀


def _compute_hash(data) -> int:
    try:
        return hash(str(data))
    except Exception:
        return 0


def _pick_latest_day_item() -> dict | None:
    """挑选「今日用气量」使用的日记录。

    燃气公司的日用量通常滞后发布，当天往往先落一条 0 值占位。
    优先取今天且用量大于 0 的记录；否则取最近一条用量大于 0 的记录；
    都没有时退回今天/最近一条记录（可能为 0）。
    """
    daylist = (_cached_gas_usage or {}).get("daylist") or []
    today = datetime.now().strftime("%Y-%m-%d")

    def _usage(item: dict) -> float:
        try:
            return float(item.get("usage") or 0)
        except (ValueError, TypeError):
            return 0.0

    today_item = next((i for i in daylist if i.get("day") == today), None)
    if today_item is not None and _usage(today_item) > 0:
        return today_item

    dated = [i for i in daylist if i.get("day")]
    usable = [i for i in dated if _usage(i) > 0]
    if usable:
        return max(usable, key=lambda i: i["day"])
    if today_item is not None:
        return today_item
    return max(dated, key=lambda i: i["day"]) if dated else None


def _monthlist_attr(data: dict) -> list[dict]:
    """月度用量列表 ``[{month, usage, amount}]``，兼容旧版 month_usage 字典。"""
    monthlist = data.get("monthlist")
    if isinstance(monthlist, list) and monthlist:
        return monthlist
    month_usage = data.get("month_usage") or {}
    if not isinstance(month_usage, dict):
        return []
    return [
        {"month": key, "usage": usage, "amount": 0.0}
        for key, usage in sorted(month_usage.items(), reverse=True)
        if isinstance(usage, (int, float))
    ]


def _billing_standard_attr(data: dict) -> dict | None:
    """按国网电费实体的「计费标准」结构输出燃气阶梯信息。

    卡片（electricity-info-card）在非电力类型下，如果实体带 ``计费标准`` 节点，
    会直接使用其中的「当前档位 + 阶梯累计用量」，而不是拿 daylist 求和
    （daylist 只有当月 + 上月，会让阶梯指示器显示偏小的用量）。
    """
    ladder = data.get("ladder") or []
    if len(ladder) < 2:
        return None

    tier2_start = ladder[0].get("end")
    tier3_start = ladder[1].get("end")
    prices = [tier.get("price") for tier in ladder]

    total = data.get("tablebase")
    try:
        total = float(total) if total is not None else None
    except (TypeError, ValueError):
        total = None

    tier = 1
    if total is not None and tier2_start is not None and total > float(tier2_start):
        tier = 2
        if tier3_start is not None and total > float(tier3_start):
            tier = 3

    def _dot_date(value) -> str:
        parts = str(value or "").split("-")
        if len(parts) != 3:
            return ""
        try:
            return f"{int(parts[0])}.{int(parts[1])}.{int(parts[2])}"
        except (TypeError, ValueError):
            return ""

    standard: dict = {"计费标准": "年阶梯", "当前年阶梯档": f"第{tier}档"}
    if total is not None:
        standard["年阶梯累计用气量"] = round(total, 3)
    if tier2_start is not None:
        standard["年阶梯第2档起始用气量"] = float(tier2_start)
    if tier3_start is not None:
        standard["年阶梯第3档起始用气量"] = float(tier3_start)
    for index, value in enumerate(prices[:3], start=1):
        if value is not None:
            standard[f"年阶梯第{index}档气价"] = float(value)

    start = _dot_date(data.get("year_start"))
    end = _dot_date(data.get("year_end"))
    if start:
        standard["当前年阶梯起始日期"] = start
    if end:
        standard["当前年阶梯结束日期"] = end
    return standard


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
):
    """设置传感器平台"""
    entry_data = hass.data[DOMAIN][config_entry.entry_id]
    coordinator: AodeGasCoordinator = entry_data["coordinator"]
    store: GasStore = entry_data["store"]
    global _device_info, _card_id
    _card_id = entry_data["card_id"]
    _device_info = {
        "identifiers": entry_data["device_identifiers"],
        "name": entry_data["device_name"],
        "manufacturer": "奥德天然气",
        "model": "燃气表",
    }

    # ---- 首次加载缓存 ----
    global _cached_gas_usage, _cached_usage_hash, _ALL_SENSORS
    _cached_gas_usage = await hass.async_add_executor_job(store.read_gas_usage)
    _cached_usage_hash = _compute_hash(_cached_gas_usage)
    # 重新加载时清空旧实体列表，避免重复创建
    _ALL_SENSORS = []

    # ---- 基础传感器 ----
    all_sensors = [
        AodeGasBalanceSensor(coordinator),
        AodeGasDataSensor(coordinator),
        AodeGasJiaofeiSensor(coordinator),
        AodeGasPriceSensor(coordinator),
        AodeGasTotalSensor(coordinator),
        AodeGasBenyueSensor(coordinator),
        AodeGasShangyueSensor(coordinator),
        AodeGasTodayUsageSensor(coordinator),
        AodeGasForecastDaysSensor(coordinator),
    ]

    async_add_entities(all_sensors)
    _ALL_SENSORS = all_sensors

    # 清理 2.1.3 遗留的「每月用气量」实体（2.1.4 起改为 monthlist 属性）
    _purge_month_entities(hass, config_entry)

    # 清理旧版「燃气分配」遗留的设备传感器实体
    _purge_allocation_entities(hass, config_entry)

    # 强制修正 entity_id（通过 unique_id 查找实体，设为指定 ID）
    reg = er.async_get(hass)
    for sensor in all_sensors:
        target_id = f"sensor.gas_{_card_id}_{sensor._entity_key}"
        entry = reg.async_get_entity_id("sensor", DOMAIN, sensor._attr_unique_id)
        if entry and entry != target_id:
            reg.async_update_entity(entry, new_entity_id=target_id)

    # ---- 定期轮询 ----
    async def _poll_json(_now=None):
        await async_refresh_entities(hass, store)

    async_track_time_interval(hass, _poll_json, _POLL_INTERVAL)


async def async_refresh_entities(
    hass: HomeAssistant,
    store: GasStore,
) -> None:
    """重新读取本地 JSON 并强制刷新所有传感器实体。

    供手动刷新按钮调用：立即刷新实体状态与属性，无需等待 30 秒轮询。
    """
    global _cached_gas_usage, _cached_usage_hash

    # 通过 executor 读取 JSON，避免阻塞事件循环
    new_usage = await hass.async_add_executor_job(store.read_gas_usage)
    new_usage_hash = _compute_hash(new_usage)

    if new_usage_hash == _cached_usage_hash:
        return

    _cached_gas_usage = new_usage
    _cached_usage_hash = new_usage_hash

    for entity in _ALL_SENSORS:
        if entity.hass:
            entity.async_write_ha_state()


def _purge_month_entities(hass: HomeAssistant, config_entry: ConfigEntry) -> None:
    """删除旧版按月份单独创建的用气量实体。

    2.1.3 每个月都会建一个传感器；2.1.4 起数据统一放在「燃气数据」
    传感器的 ``monthlist`` 属性里，这里清理残留的实体注册项。
    """
    registry = er.async_get(hass)
    prefix = f"gas_{_card_id}_month_"
    for entry in list(er.async_entries_for_config_entry(registry, config_entry.entry_id)):
        if entry.unique_id.startswith(prefix):
            registry.async_remove(entry.entity_id)


_BASE_SENSOR_KEYS = {
    "balance",
    "day_data",
    "payment_record",
    "price",
    "total",
    "this_month_usage",
    "last_month_usage",
    "today_usage",
    "forecast_days",
}


def _purge_allocation_entities(hass: HomeAssistant, config_entry: ConfigEntry) -> None:
    """删除旧版「燃气分配」遗留的设备传感器实体。

    分配功能已移除，之前按设备动态创建的传感器（如
    ``sensor.gas_<卡号>_youyanji``）会变成孤儿实体，这里清理注册项。
    """
    registry = er.async_get(hass)
    prefix = f"gas_{_card_id}_"
    for entry in list(er.async_entries_for_config_entry(registry, config_entry.entry_id)):
        if entry.domain != "sensor":
            continue
        unique_id = entry.unique_id or ""
        if not unique_id.startswith(prefix):
            continue
        if unique_id[len(prefix):] in _BASE_SENSOR_KEYS:
            continue
        registry.async_remove(entry.entity_id)


# ==================== 基类 ====================


class AodeGasBaseSensor(CoordinatorEntity, SensorEntity):
    """传感器基类"""

    _attr_has_entity_name = True

    def __init__(self, coordinator: AodeGasCoordinator):
        self._attr_device_info = _device_info
        self._attr_unique_id = f"gas_{_card_id}_{self._entity_key}"
        super().__init__(coordinator)


# ==================== 基础传感器 ====================


class AodeGasBalanceSensor(AodeGasBaseSensor):
    """余额传感器"""

    _entity_key = "balance"
    _attr_translation_key = "gas_balance"
    _attr_native_unit_of_measurement = "CNY"
    _attr_icon = "mdi:cash"

    def __init__(self, coordinator):
        super().__init__(coordinator)

    @property
    def native_value(self):
        data = _cached_gas_usage
        if not data:
            return None
        jval = data.get("jval")
        if jval is not None:
            try:
                return float(jval)
            except (ValueError, TypeError):
                pass
        return None

    @property
    def extra_state_attributes(self):
        data = _cached_gas_usage
        if not data:
            return {}
        return {
            "date": data.get("date"),
            "tablebase": data.get("tablebase"),
            "price": data.get("price"),
            "forecast_days": data.get("forecast_days"),
            "gas_code_id": data.get("gas_code_id"),
            "member_name": data.get("member_name"),
            "address": data.get("address"),
            "meter_number": data.get("meter_number"),
            "meter_state": data.get("meter_state"),
            "user_state": data.get("user_state"),
            "company": data.get("company"),
            "company_phone": data.get("company_phone"),
            "last_check_date": data.get("last_check_date"),
            "open_date": data.get("open_date"),
            "last_updated": data.get("last_updated"),
        }


class AodeGasDataSensor(AodeGasBaseSensor):
    """燃气数据传感器 - 基础数据 + daylist + monthlist + 计费标准

    注意：state 值取的是余额 jval（元），因此单位是 CNY 而非 m³。
    """

    _entity_key = "day_data"
    _attr_translation_key = "gas_data"
    _attr_native_unit_of_measurement = "CNY"
    _attr_icon = "mdi:cash"
    _attr_state_class = SensorStateClass.TOTAL

    def __init__(self, coordinator):
        super().__init__(coordinator)

    @property
    def native_value(self):
        data = _cached_gas_usage
        if not data:
            return None
        jval = data.get("jval")
        if jval is not None:
            try:
                return float(jval)
            except (ValueError, TypeError):
                pass
        return None

    @property
    def extra_state_attributes(self):
        data = _cached_gas_usage
        if not data:
            return {}
        attributes = {
            "date": data.get("date"),
            "tablebase": data.get("tablebase"),
            "price": data.get("price"),
            "benyue": data.get("benyue"),
            "shangyue": data.get("shangyue"),
            "month_usage": data.get("month_usage", {}),
            "monthlist": _monthlist_attr(data),
            "yearlist": data.get("yearlist", []),
            "daylist": data.get("daylist", []),
            "last_updated": data.get("last_updated"),
        }
        # 供 electricity-info-card 读取的阶梯信息（缺失时不要给空对象，
        # 否则卡片会误判为「有计费标准但字段不全」而停止渲染阶梯区间）
        standard = _billing_standard_attr(data)
        if standard:
            attributes["计费标准"] = standard
        return attributes


class AodeGasJiaofeiSensor(AodeGasBaseSensor):
    """缴费记录传感器 - state 为缴费总额"""

    _entity_key = "payment_record"
    _attr_translation_key = "gas_jiaofei"
    _attr_icon = "mdi:receipt"
    _attr_native_unit_of_measurement = "CNY"

    def __init__(self, coordinator):
        super().__init__(coordinator)

    @property
    def native_value(self):
        data = _cached_gas_usage
        if not data:
            return 0.0
        jiaofei_list = data.get("jiaofei", [])
        total = 0.0
        for item in jiaofei_list:
            money = item.get("orderMoney")
            if money is not None:
                try:
                    total += float(money)
                except (ValueError, TypeError):
                    pass
        return round(total, 2) if total > 0 else 0.0

    @property
    def extra_state_attributes(self):
        data = _cached_gas_usage
        if not data:
            return {}
        jiaofei_list = data.get("jiaofei", [])
        return {
            "jiaofei": jiaofei_list,
            "count": len(jiaofei_list),
            "total": self.native_value,
        }


class AodeGasPriceSensor(AodeGasBaseSensor):
    """单价传感器"""

    _entity_key = "price"
    _attr_translation_key = "gas_price"
    _attr_native_unit_of_measurement = "CNY/m³"
    _attr_icon = "mdi:tag"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator):
        super().__init__(coordinator)

    @property
    def native_value(self):
        data = _cached_gas_usage
        if not data:
            return None
        price = data.get("price")
        if price is not None:
            try:
                return float(price)
            except (ValueError, TypeError):
                pass
        return None

    @property
    def extra_state_attributes(self):
        data = _cached_gas_usage
        if not data:
            return {}
        return {
            "gas_price_type": data.get("gas_price_type"),
            "ladder": data.get("ladder") or [],
            "year_start": data.get("year_start"),
            "year_end": data.get("year_end"),
            "sales_limit": data.get("sales_limit"),
            "last_updated": data.get("last_updated"),
        }


class AodeGasTotalSensor(AodeGasBaseSensor):
    """合计用量（本计费年度累计用气量 tablebase）

    奥德的累计气量按计费年度（gas_cycle）重置，因此使用 TOTAL 而非
    TOTAL_INCREASING，否则每年 1 月 1 日会被统计模块判定为异常回落。
    """

    _entity_key = "total"
    _attr_translation_key = "gas_total"
    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS
    _attr_icon = "mdi:counter"
    _attr_device_class = SensorDeviceClass.GAS
    _attr_state_class = SensorStateClass.TOTAL

    def __init__(self, coordinator):
        super().__init__(coordinator)

    @property
    def native_value(self):
        data = _cached_gas_usage
        if not data:
            return None
        tablebase = data.get("tablebase")
        if tablebase is not None:
            try:
                return float(tablebase)
            except (ValueError, TypeError):
                pass
        return None


class AodeGasBenyueSensor(AodeGasBaseSensor):
    """本月用量（daylist 中当月 usage 求和）"""

    _entity_key = "this_month_usage"
    _attr_translation_key = "gas_benyue"
    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS
    _attr_icon = "mdi:calendar-month"
    _attr_device_class = SensorDeviceClass.GAS
    _attr_state_class = SensorStateClass.TOTAL

    def __init__(self, coordinator):
        super().__init__(coordinator)

    @property
    def native_value(self):
        data = _cached_gas_usage
        if not data:
            return 0.0
        daylist = data.get("daylist", [])
        current_month = datetime.now().strftime("%Y-%m")
        total = 0.0
        for item in daylist:
            day = item.get("day", "")
            if day and day.startswith(current_month):
                try:
                    total += float(item.get("usage", item.get("gas_usage", item.get("f_gas", 0))))
                except (ValueError, TypeError):
                    pass
        return round(total, 3) if total > 0 else 0.0


class AodeGasShangyueSensor(AodeGasBaseSensor):
    """上月用量（daylist 中上月 usage 求和）"""

    _entity_key = "last_month_usage"
    _attr_translation_key = "gas_shangyue"
    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS
    _attr_icon = "mdi:calendar-arrow-left"
    _attr_device_class = SensorDeviceClass.GAS
    _attr_state_class = SensorStateClass.TOTAL

    def __init__(self, coordinator):
        super().__init__(coordinator)

    @property
    def native_value(self):
        data = _cached_gas_usage
        if not data:
            return 0.0
        daylist = data.get("daylist", [])
        now = datetime.now()
        if now.month == 1:
            last_month = f"{now.year - 1}-12"
        else:
            last_month = f"{now.year}-{now.month - 1:02d}"
        total = 0.0
        for item in daylist:
            day = item.get("day", "")
            if day and day.startswith(last_month):
                try:
                    total += float(item.get("usage", item.get("gas_usage", item.get("f_gas", 0))))
                except (ValueError, TypeError):
                    pass
        return round(total, 3) if total > 0 else 0.0


class AodeGasTodayUsageSensor(AodeGasBaseSensor):
    """今日用气量（daylist 中当天 usage）"""

    _entity_key = "today_usage"
    _attr_translation_key = "gas_today_usage"
    _attr_native_unit_of_measurement = UnitOfVolume.CUBIC_METERS
    _attr_icon = "mdi:calendar-today"
    _attr_device_class = SensorDeviceClass.GAS
    _attr_state_class = SensorStateClass.TOTAL

    def __init__(self, coordinator):
        super().__init__(coordinator)

    @property
    def native_value(self):
        item = _pick_latest_day_item()
        if item is None:
            return None
        try:
            return float(item.get("usage", item.get("gas_usage", item.get("f_gas", 0))))
        except (ValueError, TypeError):
            return None

    @property
    def extra_state_attributes(self):
        data = _cached_gas_usage
        if not data:
            return {}
        today = datetime.now().strftime("%Y-%m-%d")
        item = _pick_latest_day_item()
        if item is None:
            return {"day": today, "last_updated": data.get("last_updated")}
        return {
            "day": item.get("day", today),
            "cost": item.get("cost"),
            "price": data.get("price"),
            "last_updated": data.get("last_updated"),
        }


class AodeGasForecastDaysSensor(AodeGasBaseSensor):
    """预计可用天数（燃气公司按近期用气量估算）"""

    _entity_key = "forecast_days"
    _attr_translation_key = "gas_forecast_days"
    _attr_native_unit_of_measurement = "d"
    _attr_icon = "mdi:calendar-clock"
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator):
        super().__init__(coordinator)

    @property
    def native_value(self):
        data = _cached_gas_usage
        if not data:
            return None
        days = data.get("forecast_days")
        if days is not None:
            try:
                return round(float(days), 1)
            except (ValueError, TypeError):
                pass
        return None
