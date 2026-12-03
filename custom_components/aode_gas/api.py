"""奥德天然气集成 - API 封装

接口族：https://ranqi.odcmall.com/mobile_new/index.php?act=<模块>&op=<方法>
与官方 H5 前端（https://ranqi.odcmall.com/h5/）一致：

- 请求头携带 ``token``（32 位 hex 登录令牌）与 ``company``（燃气公司 ID）
- 需要参数的接口，请求体为 ``{"data": "<base64>", "encryption": "<固定标识>"}``
- ``data`` = base64( iv[16] + AES-256-CBC(PKCS7, JSON) + HMAC-SHA256(iv+ct) )
- 响应中 ``datas`` 为字符串时按同一算法解密为 JSON
"""

import base64
import hashlib
import hmac
import json
import logging
import random
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode

import aiohttp
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from .const import (
    API_AES_KEY,
    API_BASE_URL,
    API_ENCRYPTION_FLAG,
    API_ORIGIN,
    ACT_GAS,
    DEFAULT_COMPANY_ID,
    OP_AF_INFO,
    OP_FORECAST_DAYS,
    OP_MEMBER_GAS_INFO,
    OP_RECHARGE_RECORDS,
    OP_SALES_LIMIT,
    OP_USAGE_STAT,
    OP_USER_CARD_LIST,
)

_LOGGER = logging.getLogger(__name__)

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/120.0.0.0 Safari/537.36"
    ),
    "Content-Type": "application/json",
    "Accept": "application/json, text/plain, */*",
    "Origin": API_ORIGIN,
    "Referer": f"{API_ORIGIN}/h5/",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

_TIMEOUT = aiohttp.ClientTimeout(total=20)

# 登录接口（login.smsSend / login.smsLogin）与官方 H5 一致：
# 不加密，参数以 application/x-www-form-urlencoded 同时放在 query 与 body 中。
_LOGIN_CLIENT = "android"
_LOGIN_ACT = "login"


class AodeGasError(Exception):
    """奥德接口异常基类。"""


class AodeApiAuthError(AodeGasError):
    """token 失效或无权限，需要重新认证。"""


class AodeApiError(AodeGasError):
    """接口返回业务错误。"""


def _pkcs7_pad(data: bytes) -> bytes:
    pad = 16 - len(data) % 16
    return data + bytes([pad]) * pad


def _pkcs7_unpad(data: bytes) -> bytes:
    if not data:
        return data
    pad = data[-1]
    if 1 <= pad <= 16 and data[-pad:] == bytes([pad]) * pad:
        return data[:-pad]
    return data


class AodeCrypto:
    """报文加解密（AES-256-CBC + HMAC-SHA256）。"""

    def __init__(self, key: str):
        key_bytes = key.encode("utf-8")
        if len(key_bytes) != 32:
            raise ValueError("加密密钥必须是 32 字节")
        self._key = key_bytes

    @staticmethod
    def _new_iv() -> bytes:
        """按官方前端的方式生成 16 字节 ASCII IV（毫秒时间戳 + 随机数）。"""
        raw = f"{int(time.time() * 1000)}{random.randint(0, 10**12)}"
        return raw[:16].ljust(16, "0").encode("utf-8")

    def encrypt(self, payload) -> str:
        """把 dict/str 加密成 base64(iv + ciphertext + hmac)。"""
        if isinstance(payload, str):
            plain = payload
        else:
            plain = json.dumps(
                payload or {}, ensure_ascii=False, separators=(",", ":")
            )
        iv = self._new_iv()
        encryptor = Cipher(algorithms.AES(self._key), modes.CBC(iv)).encryptor()
        ciphertext = encryptor.update(_pkcs7_pad(plain.encode("utf-8")))
        ciphertext += encryptor.finalize()
        mac = hmac.new(self._key, iv + ciphertext, hashlib.sha256).digest()
        return base64.b64encode(iv + ciphertext + mac).decode("ascii")

    def decrypt(self, text: str):
        """解密服务端返回的 base64 密文，返回解析后的对象。"""
        try:
            raw = base64.b64decode(text, validate=False)
        except Exception as err:  # noqa: BLE001 - 非法 base64
            raise AodeApiError(f"响应不是合法 base64: {err}") from err
        if len(raw) < 48 or (len(raw) - 48) % 16:
            raise AodeApiError(f"响应密文长度异常: {len(raw)}")
        iv, ciphertext, mac = raw[:16], raw[16:-32], raw[-32:]
        expect = hmac.new(self._key, iv + ciphertext, hashlib.sha256).digest()
        if not hmac.compare_digest(expect, mac):
            raise AodeApiError("响应校验失败（HMAC 不匹配）")
        decryptor = Cipher(algorithms.AES(self._key), modes.CBC(iv)).decryptor()
        plain = decryptor.update(ciphertext) + decryptor.finalize()
        text_out = _pkcs7_unpad(plain).decode("utf-8", "replace")
        try:
            return json.loads(text_out)
        except ValueError:
            return text_out


def _to_float(value, default=None):
    try:
        if value is None or value == "":
            return default
        return float(value)
    except (TypeError, ValueError):
        return default


def _extract_token(datas) -> str:
    """从登录接口返回中取出令牌（字段名与官方 H5 的兜底顺序一致）。"""
    if isinstance(datas, str):
        return datas.strip()
    if not isinstance(datas, dict):
        return ""
    for key in ("token", "key", "user_token", "access_token"):
        value = datas.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    for holder in ("userInfo", "userinfo", "user"):
        inner = datas.get(holder)
        if isinstance(inner, dict):
            for key in ("token", "key"):
                value = inner.get(key)
                if isinstance(value, str) and value.strip():
                    return value.strip()
    return ""


def _as_list(datas) -> list[dict]:
    """把接口返回统一成 dict 列表。"""
    if isinstance(datas, list):
        return [item for item in datas if isinstance(item, dict)]
    if isinstance(datas, dict):
        items = datas.get("list") or datas.get("data") or []
        if isinstance(items, list):
            return [item for item in items if isinstance(item, dict)]
    return []


class AodeGasAPI:
    """奥德燃气 API 客户端。"""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        token: str,
        company_id: str = DEFAULT_COMPANY_ID,
        gas_code_id: str | None = None,
    ):
        self._session = session
        self._token = (token or "").strip()
        self._company_id = str(company_id or DEFAULT_COMPANY_ID).strip()
        self._gas_code_id = str(gas_code_id).strip() if gas_code_id else None
        self._crypto = AodeCrypto(API_AES_KEY)

    @property
    def token(self) -> str:
        return self._token

    @property
    def company_id(self) -> str:
        return self._company_id

    def update_token(self, token: str) -> None:
        self._token = (token or "").strip()

    # ------------------------------------------------------------------ 底层

    async def _request(
        self,
        act: str,
        op: str,
        payload: dict | None = None,
        encrypted: bool = True,
        method: str = "POST",
    ):
        """调用一个 act.op 接口并返回解密后的 ``datas``。"""
        url = f"{API_BASE_URL}?act={act}&op={op}"
        headers = dict(_HEADERS)
        headers["token"] = self._token
        headers["company"] = self._company_id

        kwargs: dict = {"headers": headers, "timeout": _TIMEOUT}
        if method == "POST":
            if encrypted:
                body = {
                    "data": self._crypto.encrypt(payload or {}),
                    "encryption": API_ENCRYPTION_FLAG,
                }
            else:
                body = payload or {}
            kwargs["data"] = json.dumps(body, ensure_ascii=False, separators=(",", ":"))

        _LOGGER.debug("%s %s", method, url.split("?")[-1])
        try:
            async with self._session.request(method, url, **kwargs) as resp:
                text = await resp.text()
                status = resp.status
        except aiohttp.ClientError as err:
            raise AodeApiError(f"网络请求失败: {err}") from err
        except TimeoutError as err:
            raise AodeApiError("请求超时") from err

        if status in (401, 403):
            raise AodeApiAuthError(f"{op} 返回 HTTP {status}")
        if status != 200:
            raise AodeApiError(f"{op} 返回 HTTP {status}")

        try:
            data = json.loads(text)
        except ValueError as err:
            raise AodeApiError(f"{op} 响应不是 JSON: {text[:120]}") from err

        code = int(data.get("code") or 0)
        datas = data.get("datas")

        if isinstance(datas, str) and datas.strip():
            try:
                datas = self._crypto.decrypt(datas)
            except AodeGasError as err:
                # 业务错误时服务端可能返回明文提示，保留原文更利于排查
                _LOGGER.debug("%s 响应解密失败: %s", op, err)
                if code == 200:
                    raise

        if code == 403:
            raise AodeApiAuthError(f"{op} 登录已失效")
        if code not in (200, 201):
            message = ""
            if isinstance(datas, dict):
                message = datas.get("error") or datas.get("message") or ""
            elif isinstance(datas, str):
                message = datas[:80]
            raise AodeApiError(message or f"{op} 返回 code={code}")

        return datas

    async def _request_form(self, act: str, op: str, fields: dict):
        """登录类接口：不加密，参数以表单形式同时放进 query 与 body。"""
        query = urlencode({"act": act, "op": op, **fields})
        url = f"{API_BASE_URL}?{query}"
        headers = dict(_HEADERS)
        headers["Content-Type"] = "application/x-www-form-urlencoded"
        headers["token"] = ""
        headers["company"] = self._company_id

        _LOGGER.debug("POST %s/%s", act, op)
        try:
            async with self._session.request(
                "POST",
                url,
                headers=headers,
                data=urlencode(fields),
                timeout=_TIMEOUT,
            ) as resp:
                text = await resp.text()
                status = resp.status
        except aiohttp.ClientError as err:
            raise AodeApiError(f"网络请求失败: {err}") from err
        except TimeoutError as err:
            raise AodeApiError("请求超时") from err

        if status in (401, 403):
            raise AodeApiAuthError(f"{op} 返回 HTTP {status}")
        if status != 200:
            raise AodeApiError(f"{op} 返回 HTTP {status}")

        try:
            data = json.loads(text)
        except ValueError as err:
            raise AodeApiError(f"{op} 响应不是 JSON: {text[:120]}") from err

        code = int(data.get("code") or 0)
        datas = data.get("datas")
        if code not in (200, 201):
            message = ""
            if isinstance(datas, dict):
                message = datas.get("error") or datas.get("message") or ""
            elif isinstance(datas, str):
                message = datas[:80]
            raise AodeApiError(message or f"{op} 返回 code={code}")
        return datas

    # ------------------------------------------------------------------ 登录

    async def async_send_sms_code(self, mobile: str) -> None:
        """向手机号发送登录验证码。"""
        await self._request_form(
            _LOGIN_ACT, "smsSend", {"mobile": mobile, "client": _LOGIN_CLIENT}
        )

    async def async_sms_login(self, mobile: str, code: str) -> str:
        """用手机号 + 短信验证码换取登录令牌。"""
        datas = await self._request_form(
            _LOGIN_ACT,
            "smsLogin",
            {"mobile": mobile, "code": code, "client": _LOGIN_CLIENT},
        )
        token = _extract_token(datas)
        if not token:
            raise AodeApiError("登录成功但未返回令牌")
        return token

    async def async_get_cards(self) -> list[dict]:
        """获取账号下已绑定的燃气卡列表。"""
        datas = await self._request(
            ACT_GAS,
            OP_USER_CARD_LIST,
            {
                "gas_member_type": "0",
                "gas_member_type_other": "全部",
                "limit": "200",
            },
        )
        if isinstance(datas, list):
            return [item for item in datas if isinstance(item, dict)]
        if isinstance(datas, dict):
            items = datas.get("list") or []
            return [item for item in items if isinstance(item, dict)]
        return []

    async def async_resolve_card(self) -> dict:
        """定位要查询的燃气卡：优先使用用户指定的户号。"""
        cards = await self.async_get_cards()
        if not cards:
            raise AodeApiError("该账号下没有已绑定的燃气户号")
        if self._gas_code_id:
            for card in cards:
                if str(card.get("gas_code_id")) == self._gas_code_id:
                    return card
            raise AodeApiError(f"账号下找不到户号 {self._gas_code_id}")
        return cards[0]

    async def async_get_member_info(self, gas_code_id: str) -> dict:
        """户号详情：余额、单价阶梯、表具信息。"""
        datas = await self._request(
            ACT_GAS, OP_MEMBER_GAS_INFO, {"gas_code_id": gas_code_id}
        )
        return datas if isinstance(datas, dict) else {}

    async def async_get_af_info(self, gas_code_id: str) -> dict:
        """用气档案：年度累计气量、阶梯余量、用户与表具档案。"""
        datas = await self._request(
            ACT_GAS, OP_AF_INFO, {"gas_code_id": gas_code_id}
        )
        return datas if isinstance(datas, dict) else {}

    async def async_get_forecast_days(self, gas_code_id: str) -> float | None:
        """预计可用天数。"""
        datas = await self._request(
            ACT_GAS, OP_FORECAST_DAYS, {"f_userinfo_code": gas_code_id}
        )
        if isinstance(datas, dict):
            return _to_float(datas.get("days"))
        return None

    async def async_get_recharge_records(self, card: dict) -> list[dict]:
        """缴费（购气）记录。"""
        datas = await self._request(
            ACT_GAS,
            OP_RECHARGE_RECORDS,
            {
                "gas_meter_id": str(card.get("gas_meter_id") or ""),
                "gas_code_id": str(card.get("gas_code_id") or ""),
                "gas_type": str(card.get("gas_type") or ""),
            },
        )
        if isinstance(datas, list):
            return [item for item in datas if isinstance(item, dict)]
        if isinstance(datas, dict):
            items = datas.get("list") or []
            return [item for item in items if isinstance(item, dict)]
        return []

    async def async_get_sales_limit(self, gas_code_id: str) -> dict:
        """购气限额信息。"""
        datas = await self._request(
            ACT_GAS, OP_SALES_LIMIT, {"gas_code_id": gas_code_id}
        )
        return datas if isinstance(datas, dict) else {}

    async def async_get_usage_daily(
        self, gas_code_id: str, year: int, month: int
    ) -> list[dict]:
        """某月每日用气量（``[{yearMonthDay, gasNum, fPreamount}]``）。"""
        datas = await self._request(
            ACT_GAS,
            OP_USAGE_STAT,
            {
                "f_userinfo_code": gas_code_id,
                "type": "month",
                "year": year,
                "month": month,
            },
        )
        return _as_list(datas)

    async def async_get_usage_monthly(self, gas_code_id: str, year: int) -> list[dict]:
        """某年每月用气量（``[{yearMonth, month, gasNum, fPreamount}]``）。"""
        datas = await self._request(
            ACT_GAS,
            OP_USAGE_STAT,
            {"f_userinfo_code": gas_code_id, "type": "year", "year": year},
        )
        return _as_list(datas)

    async def async_fetch_snapshot(self) -> dict:
        """一次拉取集成所需的全部数据。

        子接口失败（如限额接口不可用）不会中断整体刷新，仅记录 debug 日志。
        """

        card = await self.async_resolve_card()
        gas_code_id = str(card.get("gas_code_id") or "")
        if not gas_code_id:
            raise AodeApiError("燃气卡缺少 gas_code_id")

        info = await self.async_get_member_info(gas_code_id)

        snapshot: dict = {"card": card, "info": info}

        # 用气统计按"当前自然月 + 上一自然月"查询（北京时间），
        # 这样本月/上月/今日用量都能直接从每日明细得出。
        now = datetime.now(timezone(timedelta(hours=8)))
        prev_month_day = now.replace(day=1) - timedelta(days=1)

        tasks = (
            ("af", lambda: self.async_get_af_info(gas_code_id)),
            ("forecast_days", lambda: self.async_get_forecast_days(gas_code_id)),
            ("records", lambda: self.async_get_recharge_records(card)),
            ("sales_limit", lambda: self.async_get_sales_limit(gas_code_id)),
            (
                "usage_daily",
                lambda: self.async_get_usage_daily(gas_code_id, now.year, now.month),
            ),
            (
                "usage_prev_daily",
                lambda: self.async_get_usage_daily(
                    gas_code_id, prev_month_day.year, prev_month_day.month
                ),
            ),
            (
                "usage_monthly",
                lambda: self.async_get_usage_monthly(gas_code_id, now.year),
            ),
            (
                "usage_monthly_prev",
                lambda: self.async_get_usage_monthly(gas_code_id, now.year - 1),
            ),
        )
        for key, factory in tasks:
            try:
                snapshot[key] = await factory()
            except AodeApiAuthError:
                raise
            except AodeGasError as err:
                _LOGGER.debug("子接口 %s 获取失败: %s", key, err)
                snapshot[key] = None

        return snapshot
