"""奥德天然气集成 - DataUpdateCoordinator

负责定时拉取奥德 API 数据并更新本地存储。

数据模型（写入 gas_usage_<户号>.json，兼容旧传感器字段）：
- ``jval``        余额（元）
- ``tablebase``   本计费年度累计用气量（m³，用于 TOTAL 传感器）
- ``price``       当前阶梯单价（元/m³）
- ``daylist``     日用量列表 ``[{day, usage, cost, recharge}]``（当月 + 上月每日明细，来自官方用气统计接口）
- ``monthlist``   全年每月用量 ``[{month, usage, amount}]``（截至当前月份，按月降序）
- ``month_usage`` 全年每月用气量 ``{"YYYY-MM": usage}``（由 monthlist 派生，兼容旧模板）
- ``yearlist``    年度汇总 ``[{year, yearEleNum, yearEleCost, source_updated_at}]``（今年 + 去年）
- ``benyue``      本月用量（m³）
- ``shangyue``    上月用量（m³）
- ``jiaofei``     缴费记录 ``[{orderNo, orderDate, orderMoney, volume, state}]``
- ``date``        最近抄表/安检时间
"""

import logging
import re
from datetime import datetime, timedelta

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.event import async_track_time_change
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import AodeApiAuthError, AodeGasAPI, AodeGasError
from .const import (
    DEFAULT_REFRESH_HOUR,
    DEFAULT_REFRESH_MINUTE,
    DOMAIN,
)
from .store import BEIJING_TZ, GasStore

_LOGGER = logging.getLogger(__name__)


def _to_float(value, default=None):
    """尽力把接口返回的字符串/数字转成 float。"""
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _build_ladder(info: dict, af: dict) -> list[dict]:
    """合并价格阶梯（单价）与阶梯余量（来自用气档案）。"""
    ladder_raw = info.get("gas_price_ladder") or {}
    tiers = ladder_raw.get("gas_ladder") or []

    surplus: list[float | None] = []
    stair = ((af.get("gas_info") or {}).get("stairUsage") or {})
    for item in stair.get("chargeprice") or []:
        keys = sorted(k for k in item if k.endswith("surplus"))
        surplus.append(_to_float(item.get(keys[0])) if keys else None)

    ladder: list[dict] = []
    for index, tier in enumerate(tiers):
        if not isinstance(tier, dict):
            continue
        entry = {
            "start": _to_float(tier.get("start")),
            "end": _to_float(tier.get("end")),
            "price": _to_float(tier.get("price")),
        }
        if index < len(surplus) and surplus[index] is not None:
            entry["surplus"] = surplus[index]
        ladder.append(entry)
    return ladder


def _parse_cycle(cycle: str) -> tuple[str, str]:
    """解析 ``2026-01-01 ~ 2026-12-31`` 形式的计费周期。"""
    if not cycle or "~" not in cycle:
        return "", ""
    start, _, end = cycle.partition("~")
    return start.strip(), end.strip()


def _build_daylist(
    current_items: list[dict] | None,
    prev_items: list[dict] | None,
    price: float | None,
) -> list[dict]:
    """合并「当月 + 上月」每日用气量，按日期降序返回 daylist。"""
    daylist: list[dict] = []
    seen: set[str] = set()
    for item in list(current_items or []) + list(prev_items or []):
        day = str(item.get("yearMonthDay") or item.get("date") or "").strip()[:10]
        if not day or day in seen:
            continue
        seen.add(day)
        usage = _to_float(item.get("gasNum"))
        if usage is None:
            usage = _to_float(item.get("gas_num"), 0.0)
        usage = usage or 0.0
        daylist.append(
            {
                "day": day,
                "usage": round(usage, 3),
                "cost": round(usage * price, 2) if price is not None else 0.0,
                "recharge": _to_float(item.get("fPreamount"), 0.0) or 0.0,
            }
        )
    daylist.sort(key=lambda entry: entry["day"], reverse=True)
    return daylist


def _build_monthlist(
    items: list[dict] | None,
    price: float | None,
    current_month: str,
) -> list[dict]:
    """把接口的「全年每月用气量」整理成 ``[{month, usage, amount}]``（按月降序）。

    只保留截至当前月份的记录，避免把未到的月份写成 0。
    接口每月只返回用量（``gasNum``）与当月充值额（``fPreamount``，不是消费），
    费用因此按「用量 × 当期单价」估算，与官方 App 的费用曲线口径一致。
    """
    monthlist: list[dict] = []
    for item in items or []:
        digits = re.findall(r"\d+", str(item.get("yearMonth") or ""))
        if len(digits) < 2:
            continue
        key = f"{digits[0]}-{int(digits[1]):02d}"
        if key > current_month:
            continue
        usage = _to_float(item.get("gasNum"))
        if usage is None:
            usage = _to_float(item.get("gas_num"), 0.0)
        usage = round(usage or 0.0, 3)
        amount = round(usage * price, 2) if price is not None else 0.0
        monthlist.append({"month": key, "usage": usage, "amount": amount})
    monthlist.sort(key=lambda entry: entry["month"], reverse=True)
    return monthlist


def _has_positive_usage(items: list[dict] | None, field: str = "usage") -> bool:
    """判断用量列表中是否存在正数，用于识别接口返回的全零脏数据。"""
    for item in items or []:
        if not isinstance(item, dict):
            continue
        if (_to_float(item.get(field)) or 0.0) > 0:
            return True
    return False


def _build_yearlist(
    current_items: list[dict] | None,
    prev_items: list[dict] | None,
    price: float | None,
    current_month: str,
    updated_at: str,
) -> list[dict]:
    """把「今年 + 去年」的每月用气量汇总成 ``[{year, yearEleNum, yearEleCost}]``。

    字段名对齐国网电费实体的 ``yearlist``（``yearEleNum`` 用量、``yearEleCost`` 金额），
    这样同一张 ``electricity-info-card`` 的年视图可以直接复用。
    接口每年只返回用量，金额仍按「用量 × 当期单价」估算；只统计不晚于当前月份的记录。
    """
    buckets: dict[str, float] = {}
    for item in list(current_items or []) + list(prev_items or []):
        digits = re.findall(r"\d+", str(item.get("yearMonth") or ""))
        if len(digits) < 2:
            continue
        year = digits[0]
        if f"{year}-{int(digits[1]):02d}" > current_month:
            continue
        usage = _to_float(item.get("gasNum"))
        if usage is None:
            usage = _to_float(item.get("gas_num"), 0.0)
        buckets[year] = buckets.get(year, 0.0) + (usage or 0.0)

    yearlist: list[dict] = []
    for year in sorted(buckets, reverse=True):
        usage = round(buckets[year], 3)
        if usage <= 0:
            continue
        yearlist.append(
            {
                "year": year,
                "yearEleNum": usage,
                "yearEleCost": round(usage * price, 2) if price is not None else 0.0,
                "source_updated_at": updated_at,
            }
        )
    return yearlist


def _normalize_records(records: list[dict]) -> list[dict]:
    """把接口缴费记录规范化为内部格式。"""
    normalized: list[dict] = []
    for item in records:
        order_no = str(item.get("gas_trade_sn") or item.get("gas_sn") or "")
        if not order_no:
            continue
        normalized.append(
            {
                "orderNo": order_no,
                "orderDate": item.get("gas_recharge_date") or "",
                "orderMoney": _to_float(item.get("gas_amount"), 0.0),
                "volume": _to_float(item.get("gas_volume"), 0.0),
                "state": item.get("gas_payment_state") or item.get("gas_state") or "",
            }
        )
    return normalized


class AodeGasCoordinator(DataUpdateCoordinator):
    """奥德燃气数据协调器

    每天在用户配置的时间拉取一次数据。
    """

    def __init__(
        self,
        hass: HomeAssistant,
        api: AodeGasAPI,
        store: GasStore,
        refresh_hour: int = DEFAULT_REFRESH_HOUR,
        refresh_minute: int = DEFAULT_REFRESH_MINUTE,
        config_entry=None,
    ):
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=timedelta(hours=12),
            config_entry=config_entry,
        )
        self._api = api
        self._store = store
        self._refresh_hour = refresh_hour
        self._refresh_minute = refresh_minute
        self._remove_timer = None

    @property
    def api(self) -> AodeGasAPI:
        return self._api

    def update_schedule(self, hour: int, minute: int):
        """更新定时时间"""
        self._refresh_hour = hour
        self._refresh_minute = minute
        self._setup_timer()

    def _setup_timer(self):
        """设置定时器：使用 async_track_time_change 在指定时分精确触发每日刷新。

        相比监听 time_changed 事件，async_track_time_change 是 HA 官方推荐的
        每日定时方式，每天在指定时分可靠地触发一次，不会重复触发。
        """
        if self._remove_timer is not None:
            self._remove_timer()
            self._remove_timer = None

        async def _daily_refresh(now):
            """每日定时刷新"""
            _LOGGER.info("定时刷新触发 (%02d:%02d)", self._refresh_hour, self._refresh_minute)
            await self.async_refresh()

        # 注册每日定时（hour/minute 精确匹配）
        self._remove_timer = async_track_time_change(
            self.hass,
            _daily_refresh,
            hour=self._refresh_hour,
            minute=self._refresh_minute,
            second=0,
        )

    async def async_config_entry_first_refresh(self):
        """集成首次加载时执行一次刷新。

        走父类实现：首次失败会按 HA 规范抛 ConfigEntryNotReady（自动重试）或
        ConfigEntryAuthFailed（自动进入重新认证），并正确设置 coordinator.data。
        """
        await super().async_config_entry_first_refresh()
        self._setup_timer()

    async def _async_update_data(self):
        """拉取数据并存储"""
        try:
            snapshot = await self._api.async_fetch_snapshot()
        except AodeApiAuthError as err:
            _LOGGER.error("登录令牌失效: %s", err)
            raise ConfigEntryAuthFailed("登录令牌已失效，请重新认证") from err
        except AodeGasError as err:
            raise UpdateFailed(f"获取奥德燃气数据失败: {err}") from err

        try:
            return await self._merge_snapshot(snapshot)
        except Exception as err:  # noqa: BLE001 - 解析异常统一转为 UpdateFailed
            _LOGGER.exception("解析奥德燃气数据失败: %s", err)
            raise UpdateFailed(f"解析数据失败: {err}") from err

    async def _merge_snapshot(self, snapshot: dict) -> dict:
        """把接口快照合并进本地存储。"""
        card = snapshot.get("card") or {}
        info = snapshot.get("info") or {}
        af = snapshot.get("af") or {}
        af_info = af.get("gas_info") or {}
        userinfo = af_info.get("userinfo") or {}
        files = userinfo.get("userfiles") or []
        uf = files[0] if files and isinstance(files[0], dict) else {}
        stair = af_info.get("stairUsage") or {}
        ladder_raw = info.get("gas_price_ladder") or {}

        # ---- 关键指标 ----
        balance = _to_float(info.get("user_balance"))
        if balance is None:
            balance = _to_float(uf.get("f_balance_amount"))
        if balance is None:
            balance = _to_float(card.get("user_balance"))

        price = _to_float(ladder_raw.get("current_gas_price"))
        ladder = _build_ladder(info, af)
        if price is None:
            for tier in ladder:
                if tier.get("price") is not None:
                    price = tier["price"]
                    break

        total = _to_float(stair.get("sumamount"))
        if total is None:
            total = _to_float(ladder_raw.get("gas_sumamount"))

        year_start, year_end = _parse_cycle(ladder_raw.get("gas_cycle") or "")

        # ---- 读取现有数据 ----
        existing = await self.hass.async_add_executor_job(self._store.read_gas_usage)

        new_values = {
            "date": userinfo.get("f_last_check_date") or "",
            "jval": balance,
            "tablebase": total,
            "price": price,
            "gas_code_id": str(card.get("gas_code_id") or ""),
            "meter_id": str(card.get("gas_meter_id") or ""),
            "meter_number": uf.get("f_meternumber") or "",
            "meter_state": uf.get("f_table_state") or "",
            "meter_brand": uf.get("f_meter_brand") or "",
            "member_name": card.get("gas_member_truename2")
            or card.get("gas_member_truename")
            or "",
            "member_code": card.get("gas_member_code2") or card.get("gas_member_code") or "",
            "phone": card.get("gas_member_phone2") or card.get("gas_member_phone") or "",
            "address": userinfo.get("f_address_str")
            or card.get("gas_address2")
            or card.get("gas_address")
            or "",
            "company": card.get("gas_company") or "",
            "company_phone": info.get("gas_company_phone") or [],
            "user_state": userinfo.get("f_user_state") or "",
            "user_type": uf.get("f_user_type") or "",
            "collection_type": uf.get("f_collection_type") or "",
            "last_check_date": userinfo.get("f_last_check_date") or "",
            "last_check_result": userinfo.get("f_last_check_result") or "",
            "open_date": uf.get("f_open_date") or "",
            "total_fee": _to_float(uf.get("f_total_fee")),
            "forecast_days": _to_float(snapshot.get("forecast_days")),
            "ladder": ladder,
            "gas_price_type": ladder_raw.get("gas_price_type") or "",
            "year_start": year_start,
            "year_end": year_end,
            "sales_limit": bool((snapshot.get("sales_limit") or {}).get("hasLimit")),
        }

        has_updates = False
        for key, value in new_values.items():
            if value is None or value == "" or value == []:
                continue
            if existing.get(key) != value:
                existing[key] = value
                has_updates = True

        # ---- 日/月用量（官方用气统计接口：当月 + 上月每日明细 + 全年月度）----
        daylist = _build_daylist(
            snapshot.get("usage_daily"), snapshot.get("usage_prev_daily"), price
        )
        now = datetime.now(BEIJING_TZ)
        current_month = f"{now.year}-{now.month:02d}"
        last_month = (
            f"{now.year - 1}-12" if now.month == 1 else f"{now.year}-{now.month - 1:02d}"
        )

        if daylist:
            prev_daylist = existing.get("daylist")
            if _has_positive_usage(prev_daylist) and not _has_positive_usage(daylist):
                _LOGGER.warning(
                    "接口返回的日用量全部为 0，保留本地已有的 %d 条日用量记录",
                    len(prev_daylist or []),
                )
            else:
                existing["daylist"] = daylist
                existing["benyue"] = round(
                    sum(i["usage"] for i in daylist if i["day"].startswith(current_month)), 3
                )
                existing["shangyue"] = round(
                    sum(i["usage"] for i in daylist if i["day"].startswith(last_month)), 3
                )
                has_updates = True

        # 全年月度：只保留截至当前月份的记录，避免把未来月份写成 0
        monthlist = _build_monthlist(
            snapshot.get("usage_monthly"), price, current_month
        )
        month_usage = {item["month"]: item["usage"] for item in monthlist}
        if monthlist:
            prev_monthlist = existing.get("monthlist")
            if _has_positive_usage(prev_monthlist) and not _has_positive_usage(monthlist):
                _LOGGER.warning(
                    "接口返回的月度用量全部为 0，保留本地已有的 %d 条月度记录",
                    len(prev_monthlist or []),
                )
            else:
                existing["monthlist"] = monthlist
                existing["month_usage"] = month_usage
                if current_month in month_usage:
                    existing["benyue"] = month_usage[current_month]
                if last_month in month_usage:
                    existing["shangyue"] = month_usage[last_month]
                has_updates = True

        # 年度汇总：今年 + 去年（小程序可查历史年份），字段名对齐国网电费 yearlist
        yearlist = _build_yearlist(
            snapshot.get("usage_monthly"),
            snapshot.get("usage_monthly_prev"),
            price,
            current_month,
            datetime.now(BEIJING_TZ).isoformat(),
        )
        if yearlist:
            existing["yearlist"] = yearlist
            has_updates = True

        if daylist or month_usage:
            _LOGGER.info(
                "用气统计: 日用量 %d 条, 月度 %d 个月, 年度 %d 个, 本月 %s m³, 上月 %s m³",
                len(daylist),
                len(month_usage),
                len(yearlist),
                existing.get("benyue"),
                existing.get("shangyue"),
            )

        # ---- 缴费记录 ----
        records = _normalize_records(snapshot.get("records") or [])
        if records:
            jiaofei = existing.get("jiaofei")
            if not isinstance(jiaofei, list):
                jiaofei = []
            known = {item.get("orderNo") for item in jiaofei if isinstance(item, dict)}
            added = 0
            for item in records:
                if item["orderNo"] not in known:
                    jiaofei.append(item)
                    known.add(item["orderNo"])
                    added += 1
            if added:
                jiaofei.sort(key=lambda x: x.get("orderDate", ""), reverse=True)
                for item in jiaofei:
                    item.setdefault("volume", 0.0)
                    item.setdefault("state", "")
                existing["jiaofei"] = jiaofei
                has_updates = True
                _LOGGER.info("缴费记录新增 %d 条", added)

        if has_updates:
            await self.hass.async_add_executor_job(self._store.write_gas_usage, existing)
            _LOGGER.info(
                "数据已更新: 余额 %s 元, 年累计 %s m³, 日用量 %d 条, 缴费 %d 条",
                existing.get("jval"),
                existing.get("tablebase"),
                len(existing.get("daylist") or []),
                len(existing.get("jiaofei") or []),
            )
        else:
            _LOGGER.info("没有新数据需要更新")

        return existing
