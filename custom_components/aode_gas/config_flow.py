"""奥德天然气集成 - UI 配置流

支持两种凭证获取方式：
1. **手机号 + 短信验证码登录**：调用官方 `login.smsSend` / `login.smsLogin` 换回登录令牌，
   无需抓包（推荐普通用户使用）。
2. **直接填写登录令牌 token**：从已登录的小程序/H5 请求头中复制。

两种方式最终都保存同一个 `token`，后续使用完全一致。
"""

import json

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .allocation import normalize_device_configs
from .api import AodeApiAuthError, AodeGasAPI, AodeGasError
from .const import (
    CONF_ALLOCATION_DEVICES,
    CONF_CARD_ID,
    CONF_COMPANY_ID,
    CONF_GAS_CODE_ID,
    CONF_MOBILE,
    CONF_REFRESH_HOUR,
    CONF_REFRESH_MINUTE,
    CONF_SMS_CODE,
    CONF_TOKEN,
    CONF_USER_NAME,
    DEFAULT_COMPANY_ID,
    DEFAULT_REFRESH_HOUR,
    DEFAULT_REFRESH_MINUTE,
    DOMAIN,
)


def _mask_mobile(mobile: str) -> str:
    """手机号脱敏，用于提示文案。"""
    if len(mobile) >= 7:
        return f"{mobile[:3]}****{mobile[-4:]}"
    return mobile


def _is_mobile(mobile: str) -> bool:
    return mobile.isdigit() and len(mobile) == 11


class AodeGasConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """配置流程 - 单实例集成"""

    VERSION = 1

    def __init__(self):
        self._reauth_entry = None
        self._mobile = ""
        self._company_id: str = DEFAULT_COMPANY_ID

    # ---------------------------------------------------------------- 工具

    def _api(
        self,
        token: str = "",
        company_id: str | None = None,
        gas_code_id: str | None = None,
    ) -> AodeGasAPI:
        return AodeGasAPI(
            session=async_get_clientsession(self.hass),
            token=token,
            company_id=company_id or self._company_id,
            gas_code_id=gas_code_id or None,
        )

    async def _async_validate(
        self, token: str, company_id: str, gas_code_id: str
    ) -> dict:
        """校验令牌并定位燃气卡，返回卡片信息。"""
        api = self._api(token, company_id, gas_code_id)
        cards = await api.async_get_cards()
        if not cards:
            raise AodeGasError("该账号下没有已绑定的燃气户号")
        if gas_code_id:
            for card in cards:
                if str(card.get("gas_code_id")) == str(gas_code_id):
                    return card
            raise AodeGasError(f"账号下找不到户号 {gas_code_id}")
        return cards[0]

    async def _async_create_entry_from_card(
        self,
        token: str,
        company_id: str,
        card: dict,
        refresh_hour: int | None = None,
        refresh_minute: int | None = None,
    ) -> dict:
        """校验通过后创建配置条目。"""
        resolved = str(card.get("gas_code_id") or "")
        await self.async_set_unique_id(f"{DOMAIN}_{resolved}")
        self._abort_if_unique_id_configured()

        name = (
            card.get("gas_member_truename2") or card.get("gas_member_truename") or ""
        )
        title = f"奥德燃气 {resolved}"
        if name:
            title = f"{title} ({name})"

        return self.async_create_entry(
            title=title,
            data={
                CONF_TOKEN: token,
                CONF_COMPANY_ID: company_id,
                CONF_GAS_CODE_ID: resolved,
                CONF_CARD_ID: resolved,
                CONF_USER_NAME: name,
                CONF_REFRESH_HOUR: (
                    DEFAULT_REFRESH_HOUR if refresh_hour is None else int(refresh_hour)
                ),
                CONF_REFRESH_MINUTE: (
                    DEFAULT_REFRESH_MINUTE
                    if refresh_minute is None
                    else int(refresh_minute)
                ),
            },
        )

    def _token_schema(self, defaults: dict) -> vol.Schema:
        return vol.Schema(
            {
                vol.Required(CONF_TOKEN, default=defaults.get(CONF_TOKEN, "")): str,
                vol.Optional(
                    CONF_COMPANY_ID,
                    default=defaults.get(CONF_COMPANY_ID, DEFAULT_COMPANY_ID),
                ): str,
                vol.Optional(
                    CONF_GAS_CODE_ID, default=defaults.get(CONF_GAS_CODE_ID, "")
                ): str,
                vol.Required(
                    CONF_REFRESH_HOUR,
                    default=defaults.get(CONF_REFRESH_HOUR, DEFAULT_REFRESH_HOUR),
                ): vol.All(vol.Coerce(int), vol.Range(min=0, max=23)),
                vol.Required(
                    CONF_REFRESH_MINUTE,
                    default=defaults.get(CONF_REFRESH_MINUTE, DEFAULT_REFRESH_MINUTE),
                ): vol.All(vol.Coerce(int), vol.Range(min=0, max=59)),
            }
        )

    # ---------------------------------------------------------------- 用户流程

    async def async_step_user(self, user_input=None):
        """选择登录方式。"""
        return self.async_show_menu(step_id="user", menu_options=["token", "sms"])

    async def async_step_token(self, user_input=None):
        """方式一：直接填写登录令牌。"""
        errors: dict[str, str] = {}

        if user_input is not None:
            token = (user_input.get(CONF_TOKEN) or "").strip()
            company_id = str(user_input.get(CONF_COMPANY_ID) or DEFAULT_COMPANY_ID)
            gas_code_id = str(user_input.get(CONF_GAS_CODE_ID) or "").strip()

            try:
                card = await self._async_validate(token, company_id, gas_code_id)
            except AodeApiAuthError:
                errors["base"] = "invalid_auth"
            except AodeGasError as err:
                errors["base"] = (
                    "gas_code_not_found" if "找不到户号" in str(err) else "cannot_connect"
                )
            except Exception:  # noqa: BLE001 - 网络异常统一提示
                errors["base"] = "cannot_connect"
            else:
                return await self._async_create_entry_from_card(
                    token,
                    company_id,
                    card,
                    user_input.get(CONF_REFRESH_HOUR),
                    user_input.get(CONF_REFRESH_MINUTE),
                )

        return self.async_show_form(
            step_id="token",
            data_schema=self._token_schema(user_input or {}),
            errors=errors,
        )

    async def async_step_sms(self, user_input=None):
        """方式二：手机号登录，第一步输入手机号并发送验证码。"""
        errors: dict[str, str] = {}

        if user_input is not None:
            mobile = str(user_input.get(CONF_MOBILE) or "").strip()
            company_id = str(user_input.get(CONF_COMPANY_ID) or DEFAULT_COMPANY_ID)

            if not _is_mobile(mobile):
                errors["base"] = "invalid_mobile"
            else:
                try:
                    await self._api(company_id=company_id).async_send_sms_code(mobile)
                except AodeGasError:
                    errors["base"] = "sms_send_failed"
                except Exception:  # noqa: BLE001
                    errors["base"] = "cannot_connect"
                else:
                    self._mobile = mobile
                    self._company_id = company_id
                    return await self.async_step_sms_code()

        return self.async_show_form(
            step_id="sms",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_MOBILE, default=self._mobile or ""): str,
                    vol.Optional(
                        CONF_COMPANY_ID,
                        default=(user_input or {}).get(
                            CONF_COMPANY_ID, DEFAULT_COMPANY_ID
                        ),
                    ): str,
                }
            ),
            errors=errors,
        )

    async def async_step_sms_code(self, user_input=None):
        """方式二：第二步输入短信验证码，换取令牌并完成配置。"""
        errors: dict[str, str] = {}

        if user_input is not None:
            code = str(user_input.get(CONF_SMS_CODE) or "").strip()
            try:
                token = await self._api().async_sms_login(self._mobile, code)
            except AodeApiAuthError:
                errors["base"] = "invalid_code"
            except AodeGasError:
                errors["base"] = "invalid_code"
            except Exception:  # noqa: BLE001
                errors["base"] = "cannot_connect"
            else:
                try:
                    card = await self._async_validate(
                        token, self._company_id, ""
                    )
                except AodeGasError:
                    errors["base"] = "cannot_connect"
                except Exception:  # noqa: BLE001
                    errors["base"] = "cannot_connect"
                else:
                    return await self._async_create_entry_from_card(
                        token, self._company_id, card
                    )

        return self.async_show_form(
            step_id="sms_code",
            data_schema=vol.Schema({vol.Required(CONF_SMS_CODE, default=""): str}),
            errors=errors,
            description_placeholders={"mobile": _mask_mobile(self._mobile)},
        )

    # ---------------------------------------------------------------- 重新认证

    async def async_step_reauth(self, entry_data):
        """令牌失效时由 coordinator 触发，选择重新认证方式。"""
        self._reauth_entry = self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        return self.async_show_menu(
            step_id="reauth", menu_options=["reauth_token", "reauth_sms"]
        )

    def _update_token_and_reload(self, token: str):
        entry = self._reauth_entry or self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )
        self.hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_TOKEN: token}
        )
        self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_abort(reason="reauth_successful")

    async def async_step_reauth_token(self, user_input=None):
        """重新认证 - 填写新令牌。"""
        errors: dict[str, str] = {}
        entry = self._reauth_entry or self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )

        if user_input is not None:
            token = (user_input.get(CONF_TOKEN) or "").strip()
            company_id = str(entry.data.get(CONF_COMPANY_ID) or DEFAULT_COMPANY_ID)
            gas_code_id = str(entry.data.get(CONF_GAS_CODE_ID) or "")
            try:
                await self._async_validate(token, company_id, gas_code_id)
            except AodeApiAuthError:
                errors["base"] = "invalid_auth"
            except AodeGasError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                errors["base"] = "cannot_connect"
            else:
                return self._update_token_and_reload(token)

        return self.async_show_form(
            step_id="reauth_token",
            data_schema=vol.Schema({vol.Required(CONF_TOKEN, default=""): str}),
            errors=errors,
        )

    async def async_step_reauth_sms(self, user_input=None):
        """重新认证 - 手机号登录第一步。"""
        errors: dict[str, str] = {}
        entry = self._reauth_entry or self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )

        if user_input is not None:
            mobile = str(user_input.get(CONF_MOBILE) or "").strip()
            if not _is_mobile(mobile):
                errors["base"] = "invalid_mobile"
            else:
                company_id = str(entry.data.get(CONF_COMPANY_ID) or DEFAULT_COMPANY_ID)
                try:
                    await self._api(company_id=company_id).async_send_sms_code(mobile)
                except AodeGasError:
                    errors["base"] = "sms_send_failed"
                except Exception:  # noqa: BLE001
                    errors["base"] = "cannot_connect"
                else:
                    self._mobile = mobile
                    self._company_id = company_id
                    return await self.async_step_reauth_sms_code()

        return self.async_show_form(
            step_id="reauth_sms",
            data_schema=vol.Schema(
                {vol.Required(CONF_MOBILE, default=self._mobile or ""): str}
            ),
            errors=errors,
        )

    async def async_step_reauth_sms_code(self, user_input=None):
        """重新认证 - 手机号登录第二步。"""
        errors: dict[str, str] = {}
        entry = self._reauth_entry or self.hass.config_entries.async_get_entry(
            self.context["entry_id"]
        )

        if user_input is not None:
            code = str(user_input.get(CONF_SMS_CODE) or "").strip()
            try:
                token = await self._api().async_sms_login(self._mobile, code)
            except AodeGasError:
                errors["base"] = "invalid_code"
            except Exception:  # noqa: BLE001
                errors["base"] = "cannot_connect"
            else:
                gas_code_id = str(entry.data.get(CONF_GAS_CODE_ID) or "")
                try:
                    await self._async_validate(token, self._company_id, gas_code_id)
                except AodeGasError:
                    errors["base"] = "cannot_connect"
                except Exception:  # noqa: BLE001
                    errors["base"] = "cannot_connect"
                else:
                    return self._update_token_and_reload(token)

        return self.async_show_form(
            step_id="reauth_sms_code",
            data_schema=vol.Schema({vol.Required(CONF_SMS_CODE, default=""): str}),
            errors=errors,
            description_placeholders={"mobile": _mask_mobile(self._mobile)},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry):
        """选项流"""
        return AodeGasOptionsFlow(config_entry)


class AodeGasOptionsFlow(config_entries.OptionsFlow):
    """选项配置流 - 两步：基础参数 → 设备分配"""

    def __init__(self, config_entry):
        self._config_entry = config_entry
        self._base_data: dict | None = None

    async def async_step_init(self, user_input=None):
        """第一步：基础配置"""
        if user_input is not None:
            self._base_data = user_input
            return await self.async_step_devices()

        current = {**self._config_entry.data, **self._config_entry.options}

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_TOKEN, default=current.get(CONF_TOKEN, "")
                    ): str,
                    vol.Optional(
                        CONF_COMPANY_ID,
                        default=current.get(CONF_COMPANY_ID, DEFAULT_COMPANY_ID),
                    ): str,
                    vol.Optional(
                        CONF_GAS_CODE_ID, default=current.get(CONF_GAS_CODE_ID, "")
                    ): str,
                    vol.Required(
                        CONF_REFRESH_HOUR,
                        default=current.get(CONF_REFRESH_HOUR, DEFAULT_REFRESH_HOUR),
                    ): vol.All(vol.Coerce(int), vol.Range(min=0, max=23)),
                    vol.Required(
                        CONF_REFRESH_MINUTE,
                        default=current.get(CONF_REFRESH_MINUTE, DEFAULT_REFRESH_MINUTE),
                    ): vol.All(vol.Coerce(int), vol.Range(min=0, max=59)),
                }
            ),
        )

    async def async_step_devices(self, user_input=None):
        """第二步：设备分配配置"""
        if user_input is not None:
            result = dict(self._base_data or {})
            devices = user_input.get(CONF_ALLOCATION_DEVICES, "")
            # 用户在文本框输入的是 JSON 字符串，需要解析并规范化为列表
            result[CONF_ALLOCATION_DEVICES] = normalize_device_configs(devices)
            return self.async_create_entry(data=result)

        options = self._config_entry.options
        existing_devices = options.get(CONF_ALLOCATION_DEVICES, [])

        if existing_devices:
            default_text = json.dumps(existing_devices, ensure_ascii=False, indent=2)
        else:
            default_text = json.dumps(
                [
                    {"entity": "switch.youyanji", "name": "燃气灶"},
                    {"entity": "switch.reshuiqi", "name": "热水器"},
                ],
                ensure_ascii=False,
                indent=2,
            )

        return self.async_show_form(
            step_id="devices",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_ALLOCATION_DEVICES,
                        default=default_text,
                    ): str,
                }
            ),
        )
