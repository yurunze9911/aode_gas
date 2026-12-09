# 奥德天然气（aode_gas）

Home Assistant 自定义集成，用于对接奥德燃气官方接口（`ranqi.odcmall.com/mobile_new/index.php`，与官方 H5 前端同一接口族），获取燃气余额、阶梯气价、年度累计气量、预计可用天数、缴费记录。

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/hacs/integration)

> **免责声明**：本项目为非官方集成，与奥德燃气公司无任何关联。所用接口来自官方 H5 / 小程序，可能随时变更；登录令牌属于个人凭证，请自行评估账号安全风险，因使用本集成产生的任何后果由使用者自行承担。

- 域名：`aode_gas`
- IoT 类型：`cloud_polling`（云端轮询）
- 当前版本：2.2.1

---

## 目录

- [功能特性](#功能特性)
- [安装](#安装)
- [配置](#配置)
- [实体清单](#实体清单)
- [数据存储](#数据存储)
- [手动刷新按钮](#手动刷新按钮)
- [常见问题](#常见问题)

---

## 功能特性

1. **自动获取燃气数据**：每天在配置的时刻自动从奥德燃气接口拉取数据：
   - 燃气余额、本计费年度累计气量、当前阶梯单价与各档余量
   - 预计可用天数、购气限额状态
   - 缴费（购气）记录（jiaofei）
   - 日用量明细（daylist）：来自官方用气统计接口 `getPayeeInfoAndGasNum`，一次取回「当月 + 上月」每日用气量
   - 月度用气量（monthlist）：同一接口 `type=year`，取回当年 1 月至当前月每月用量与费用
   - 年度汇总（yearlist）：同一接口再取一次去年（`year=今年-1`），今年与去年各年合计
2. **本地持久化**：原始数据存储为 JSON 文件，重启不丢失，且数据自动增量合并（按日期/订单号去重）。
3. **丰富的传感器实体**：余额、单价、本月/上月用量、今日用气量、缴费总额等；年度逐月用气量以 `monthlist` **属性**形式挂在「燃气数据」传感器上（与国网电费实体的数据组织方式一致，不额外建实体）。
4. **手动刷新按钮**：一键完成「拉取 API 数据 → 立即刷新实体状态」，无需等待定时轮询。
5. **多用户支持**：存储文件名包含卡号（如 `gas_usage_0814832321.json`），可区分不同燃气账户（配置流为单实例，多账户可复制配置目录区分）。

---

## 安装

### 方式一：手动复制

1. 将 `custom_components/aode_gas` 目录复制到 Home Assistant 配置目录下的 `custom_components/` 中：
   ```
   <HA配置目录>/custom_components/aode_gas/
   ```
2. 重启 Home Assistant。

### 方式二：HACS

1. 打开 **HACS → 集成**，点右上角 **⋮ → 自定义存储库**。
2. 仓库地址填 `https://github.com/yurunze9911/aode_gas`，类别选 **Integration**，点击添加。
3. 在 HACS 中搜索 **奥德天然气** 安装，然后重启 Home Assistant。

---

## 配置

### 1. 添加集成

打开 **设置 → 设备与服务 → 添加集成**，搜索 **奥德天然气**（aode_gas），添加后先选择登录方式：

**方式 A：手机号验证码登录（推荐，无需抓包）**

1. 选择「手机号验证码登录」。
2. 输入**已在燃气公司绑定户号的手机号**（默认公司 ID `14` = 莒县奥德燃气），提交后收到短信验证码。
3. 输入验证码，集成自动换取登录令牌、解析户号并保存。

> 该方式调用官方 `login.smsSend` / `login.smsLogin`，与「奥德悦生活」小程序的登录完全相同。

**方式 B：直接填写登录令牌**

需要填写以下参数：

| 配置项 | 键名 | 必填 | 说明 |
| --- | --- | --- | --- |
| 登录令牌 | `token` | 是 | 32 位十六进制登录令牌，从奥德悦生活小程序/H5 请求头 `token` 获取 |
| 燃气公司 ID | `company_id` | 否 | 请求头 `company`，默认 `14`（莒县奥德燃气） |
| 燃气户号 | `gas_code_id` | 否 | 户号（`gas_code_id`）。留空时自动取账号下第一个绑定户号 |
| 刷新时间 - 小时 | `refresh_hour` | 否 | 每日刷新时刻（小时 0-23），默认 `18` |
| 刷新时间 - 分钟 | `refresh_minute` | 否 | 每日刷新时刻（分钟 0-59），默认 `30` |

> **令牌获取方式**：打开「奥德悦生活」小程序（或 H5 页面 `https://ranqi.odcmall.com/h5/`）并登录，
> 在浏览器/抓包工具中找到对 `https://ranqi.odcmall.com/mobile_new/index.php?act=...&op=...` 的请求，
> 复制请求头里的 `token`（32 位十六进制）即可。保存配置时会实时校验并自动填入户号。
>
> 令牌是会话级凭证，过期后集成会提示「重新认证」，此时可以**重新选择手机号登录**或直接粘贴新令牌，
> 两种方式都只需一步，无需重配其他参数。

### 接口与报文加密（维护参考）

- 接口形式：`POST https://ranqi.odcmall.com/mobile_new/index.php?act=<模块>&op=<方法>`
- 请求头：`token`（登录令牌）、`company`（燃气公司 ID）
- 需要参数的接口，请求体为 `{"data": "<base64>", "encryption": "<固定标识>"}`
- `data` = `base64( iv[16] + AES-256-CBC(PKCS7, JSON) + HMAC-SHA256(iv+ct) )`，密钥 32 字节
- 响应中 `datas` 为字符串时用同一算法解密为 JSON

用到的接口：`gasUserCardList2`（绑定卡片）、`getMemberGasInfo`（余额/阶梯价/表具）、`getAfInfo`（年度累计/阶梯余量/档案）、`getPayeeInfoAndGasNum`（日/月用气量，`type=month|year`）、`forecastGasNum`（预计可用天数）、`gasRechargeRecordListAll2`（缴费记录）、`gasSalesLimit`（购气限额）、`login.smsSend` / `login.smsLogin`（短信登录）。

> 登录接口与业务接口不同：`login.smsSend` / `login.smsLogin` **不加密**，参数以
> `application/x-www-form-urlencoded` 同时放在 query 与 body 中，返回的 `datas` 里取 `token`。

### 2. 修改配置（选项）

集成添加后可随时修改参数：**设备与服务 → 奥德天然气 → 选项**，可修改登录令牌、燃气公司 ID、户号、刷新时间等。

> 修改刷新时间后立即生效（会重建每日定时器），无需重启 HA。

---

## 实体清单

以下 `{卡号}` 为配置的 `card_id`。

### 传感器（基础，始终存在）

| 实体 ID | 名称 | 单位 | 状态值含义 |
| --- | --- | --- | --- |
| `sensor.gas_{卡号}_balance` | 燃气余额 | 元（CNY） | 当前余额（属性含户号/地址/表号/公司/预计天数等） |
| `sensor.gas_{卡号}_day_data` | 燃气数据 | 元（CNY） | 余额（属性含 date/tablebase/price/daylist/monthlist/yearlist 完整数据） |
| `sensor.gas_{卡号}_payment_record` | 燃气缴费记录 | 元（CNY） | 缴费总额（属性含 jiaofei 明细/count） |
| `sensor.gas_{卡号}_price` | 燃气单价 | CNY/m³ | 当前气价（属性含 `ladder` 阶梯价与各档余量、计费周期） |
| `sensor.gas_{卡号}_total` | 燃气合计用量 | m³ | 本计费年度累计用气量（按年度重置，故为 TOTAL） |
| `sensor.gas_{卡号}_this_month_usage` | 燃气本月用量 | m³ | 官方用气统计的当月每日用量合计 |
| `sensor.gas_{卡号}_last_month_usage` | 燃气上月用量 | m³ | 官方用气统计的上月每日用量合计 |
| `sensor.gas_{卡号}_today_usage` | 今日用气量 | m³ | 当天 usage；**今日无数据时自动回退显示最近一条记录** |
| `sensor.gas_{卡号}_forecast_days` | 预计可用天数 | 天 | 燃气公司按近期用气量估算的剩余可用天数 |

### 传感器（月度用气量，以属性提供）

不再逐月创建实体。`sensor.gas_{卡号}_day_data`（燃气数据）的属性中包含：

| 属性 | 结构 | 说明 |
| --- | --- | --- |
| `monthlist` | `[{month, usage, amount}]` | 当年 1 月至当前月的逐月用量与费用，按月降序；`month` 形如 `2026-01` |
| `yearlist` | `[{year, yearEleNum, yearEleCost, source_updated_at}]` | 今年 + 去年的年度合计（`yearEleNum` 用量、`yearEleCost` 金额），按年份降序 |
| `month_usage` | `{"YYYY-MM": usage}` | 同上数据的字典形式，便于模板直接取值 |
| `daylist` | `[{day, usage, cost, recharge}]` | 当月 + 上月每日明细（`recharge` 为该日充值额） |

- `monthlist` 与国网电费实体（`sensor.state_grid_xxxx`）的 `monthlist` 结构对齐，可直接喂给 `electricity-info-card` 绘制全年月度趋势。
- `yearlist` 同样对齐国网电费的 `yearlist` 字段名（`yearEleNum`/`yearEleCost`），年视图可直接复用；去年的数据来自 `type=year&year=去年` 的同一接口，小程序能查到多久的历史，这里就能拿到多久。
- 接口每月只提供用量，`amount`（费用）按「用量 × 当期单价」计算，与官方 App 的费用曲线口径一致。
- 只含截至当前月份的数据，未来月份不写 0；跨月后下一次刷新自动补上。

### 按钮

| 实体 ID | 名称 | 功能 |
| --- | --- | --- |
| `button.gas_{卡号}_refresh` | 手动刷新 | ① 拉取 API 数据 → ② 立即刷新所有传感器状态 |

---

## 数据存储

数据保存在 HA 配置目录下 `.storage/aode_gas/` 文件夹中（按卡号区分文件）：

| 文件 | 内容 |
| --- | --- |
| `gas_usage_{卡号}.json` | 燃气原始数据（基础字段 + 日用量 + 月度用量 + 缴费记录） |

### gas_usage 结构示例

```json
{
  "date": "2026-05-12 17:24:44",
  "jval": 24.775,
  "tablebase": 164.6,
  "price": 2.92,
  "gas_code_id": "6033****",
  "meter_number": "JAQ21200*****",
  "member_name": "王**",
  "address": "莒县××街道××小区3号楼3单元101室",
  "company": "莒县奥德燃气有限公司",
  "forecast_days": 10.9,
  "year_start": "2026-01-01",
  "year_end": "2026-12-31",
  "ladder": [
    {"start": 0, "end": 300.0, "price": 2.92, "surplus": 135.4},
    {"start": 300.0, "end": 360.0, "price": 3.504, "surplus": 60.0},
    {"start": 360.0, "end": null, "price": 4.38}
  ],
  "benyue": 22.7,
  "shangyue": 20.8,
  "monthlist": [
    {"month": "2026-11", "usage": 22.7, "amount": 66.28},
    {"month": "2026-10", "usage": 20.8, "amount": 60.74},
    {"month": "2026-01", "usage": 26.0, "amount": 75.92}
  ],
  "yearlist": [
    {"year": "2026", "yearEleNum": 164.6, "yearEleCost": 480.63, "source_updated_at": "2026-12-01T15:08:31+08:00"},
    {"year": "2025", "yearEleNum": 379.0, "yearEleCost": 1106.68, "source_updated_at": "2026-12-01T15:08:31+08:00"}
  ],
  "month_usage": {
    "2026-11": 22.7,
    "2026-10": 20.8,
    "2026-01": 26.0
  },
  "daylist": [
    {"day": "2026-11-27", "usage": 1.1, "cost": 3.21, "recharge": 0.0},
    {"day": "2026-11-26", "usage": 1.6, "cost": 4.67, "recharge": 0.0}
  ],
  "jiaofei": [
    {
      "orderNo": "4500000539202611114010247213",
      "orderDate": "2026-11-11 18:35:53",
      "orderMoney": 50.0,
      "volume": 17.1233,
      "state": "已支付"
    }
  ],
  "last_updated": "2026-11-29T18:30:01+08:00"
}
```

> 日数据字段已统一为 `usage`（用量，m³）与 `cost`（费用，元），历史旧字段（`f_gas`/`gas_usage`/`e_gas`/`gas_cost`）在读取与合并时自动兼容/规范化。

---

## 手动刷新按钮

1. 在仪表盘添加实体 `button.gas_{卡号}_refresh`（或直接在设备页操作）。
2. 点击后依次执行：
   - 立即调用 API 拉取最新燃气数据并合并入库；
   - 立即刷新所有传感器实体的状态与属性（无需等待 30 秒轮询）。

---

## 常见问题

**Q1：数据不更新 / 传感器显示未知？**
- 检查 HA 日志中 `aode_gas` 相关错误，确认登录令牌是否过期（过期时会自动弹出重新认证）。
- 确认网络能访问 `ranqi.odcmall.com`，且令牌对应当前燃气公司（`company_id`）。
- 定时刷新由「刷新时间」控制（默认每天 18:30），也可点击「手动刷新」按钮立即触发。

**Q2：今日用气量传感器显示的是昨天的值？**
- 这是设计行为：燃气公司 API 尚未返回今日数据时，自动回退显示**最近一条**日记录，避免显示「未知」。

**Q3：手动刷新按钮点击后卡住？**
- 按钮会串行执行 API 拉取 → 实体刷新，通常数秒内完成。若长时间无响应，查看日志确认 API 是否超时（单接口超时 15 秒）。

**Q4：如何查看原始数据？**
- 传感器属性或直接查看 `.storage/aode_gas/gas_usage_{卡号}.json` 文件。

**Q5：为什么「今日用气量」不是今天的数据？**
- 燃气公司接口的日用量通常滞后 1–2 天发布。集成通过官方用气统计接口 `getPayeeInfoAndGasNum`
  拉取「当月 + 上月」每日用气量，最新一条即为最近可用的日数据；今日尚未出数时会自动回退显示最近一条，
  并用属性 `day` 标明实际日期。

**Q6：手机号登录提示「验证码发送失败」？**
- 确认该手机号已在对应燃气公司（`company_id`）开户并绑定了户号，未开户的号码无法登录。
- 短信有频率限制，短时间内重复提交会失败，请稍等 1 分钟再试。
- 若公司 ID 填错，也会表现为发送失败或找不到户号。
