# 奥德天然气（aode_gas）

Home Assistant 自定义集成，用于对接奥德燃气官方接口（`ranqi.odcmall.com/mobile_new/index.php`，与官方 H5 前端同一接口族），获取燃气余额、阶梯气价、年度累计气量、预计可用天数、缴费记录，并支持**按设备使用时长占比自动分配每日用气量**。

[![HACS Custom](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/hacs/integration)

> **免责声明**：本项目为非官方集成，与奥德燃气公司无任何关联。所用接口来自官方 H5 / 小程序，可能随时变更；登录令牌属于个人凭证，请自行评估账号安全风险，因使用本集成产生的任何后果由使用者自行承担。

- 域名：`aode_gas`
- IoT 类型：`cloud_polling`（云端轮询）
- 依赖集成：`recorder`（查询实体历史状态用于燃气分配）
- 当前版本：2.1.5

---

## 目录

- [功能特性](#功能特性)
- [安装](#安装)
- [配置](#配置)
- [燃气分配功能](#燃气分配功能)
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
2. **本地持久化**：原始数据与分配结果分别存储为 JSON 文件，重启不丢失，且数据自动增量合并（按日期/订单号去重）。
3. **燃气分配**：根据用户配置的设备实体（如燃气灶、热水器），通过 HA recorder 查询其开关历史，按 **on 状态时长占比** 将每日总用气量分配到各设备，生成每日分配记录。
4. **丰富的传感器实体**：余额、单价、本月/上月用量、今日用气量、缴费总额等，设备传感器按 JSON 中实际设备**动态创建**；年度逐月用气量以 `monthlist` **属性**形式挂在「燃气数据」传感器上（与国网电费实体的数据组织方式一致，不额外建实体）。
5. **手动刷新按钮**：一键完成「拉取 API 数据 → 执行燃气分配 → 立即刷新实体状态」，无需等待定时轮询。
6. **多用户支持**：存储文件名包含卡号（如 `gas_usage_0814832321.json`），可区分不同燃气账户（配置流为单实例，多账户可复制配置目录区分）。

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

> 提示：此集成依赖 `recorder` 组件，请确保 HA 已启用「历史数据」记录（默认开启）。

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

集成添加后可随时修改参数：**设备与服务 → 奥德天然气 → 选项**，分两步：

- **第一步「基础配置」**：修改登录令牌、燃气公司 ID、户号、刷新时间等。
- **第二步「燃气分配设备」**：配置参与燃气分配的设备列表（见下节）。

> 修改刷新时间后立即生效（会重建每日定时器），无需重启 HA。

---

## 燃气分配功能

### 功能原理

将每天的燃气总用气量，按各设备在统计周期内的 **on 状态总时长占比** 进行分配：

```
设备分配量 = 当日总用气量 × (该设备 on 总时长 / 所有设备 on 总时长之和)
```

- 设备状态历史通过 HA `recorder` 组件查询（不走 HTTP），支持 `switch.xxx` / `binary_sensor.xxx` 等实体。
- 分配结果写入 `gas_consumption_{卡号}.json`，按日期去重（同一日期只保留一条记录）。

### 统计周期

以配置的**刷新时刻**为分界点。例如刷新时间为 `18:30`，则：

- 统计周期 = **昨天 18:30 → 今天 18:30**
- 该周期内设备使用时长计入「今天」这条分配记录（记录 `date` 为周期结束日）

### 设备配置格式

在「选项 → 燃气分配设备」中填写 **JSON 数组**，每个元素包含：

| 字段 | 必填 | 说明 |
| --- | --- | --- |
| `entity` | 是 | 设备实体 ID（如 `switch.youyanji`） |
| `name` | 否 | 自定义名称（如「燃气灶」），用于传感器显示名与分配记录 |

示例（默认值）：

```json
[
  {"entity": "switch.youyanji", "name": "燃气灶"},
  {"entity": "switch.reshuiqi", "name": "热水器"}
]
```

兼容旧格式（仅实体 ID 字符串数组）：

```json
["switch.youyanji", "switch.reshuiqi"]
```

> 未配置设备（或列表为空）时，跳过分配步骤，仅保留原始燃气数据功能。

### 分配触发时机

1. **每日定时刷新**后自动执行（与数据拉取同步，按日期幂等去重）。
2. **手动刷新按钮**按下后执行。

---

## 实体清单

以下 `{卡号}` 为配置的 `card_id`，`{设备key}` 为分配配置中 `entity` 去掉域前缀（如 `switch.youyanji` → `youyanji`）。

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

### 传感器（分配设备，动态创建）

| 实体 ID | 名称 | 单位 | 状态值含义 |
| --- | --- | --- | --- |
| `sensor.gas_{卡号}_{设备key}` | 设备自定义名称 | m³ | 最新分配记录中该设备的分量（属性 `history` 为全部历史） |

- 设备传感器依据 `gas_consumption_{卡号}.json` 中的设备**自动创建**，JSON 新增设备后无需重启。
- 图标自动匹配：热水器类（`reshuiqi`/`heater`/`water`/`hot`）→ `mdi:water-boiler`；灶具类（`zao`/`stove`/`cook`/`youyanji`）→ `mdi:stove`；其他 → `mdi:fire`。

### 按钮

| 实体 ID | 名称 | 功能 |
| --- | --- | --- |
| `button.gas_{卡号}_refresh` | 手动刷新 | ① 拉取 API 数据 → ② 执行燃气分配 → ③ 立即刷新所有传感器状态 |

---

## 数据存储

数据保存在 HA 配置目录下 `.storage/aode_gas/` 文件夹中（按卡号区分文件）：

| 文件 | 内容 |
| --- | --- |
| `gas_usage_{卡号}.json` | 燃气原始数据（基础字段 + 日用量 + 月度用量 + 缴费记录） |
| `gas_consumption_{卡号}.json` | 燃气分配结果（每日记录，最新在前） |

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

### gas_consumption 结构示例

```json
[
  {
    "date": "2026-08-25",
    "gas_total": 0.52,
    "devices": [
      {
        "key": "youyanji",
        "entity": "switch.youyanji",
        "name": "燃气灶",
        "consumption": 0.31,
        "duration_seconds": 1860,
        "duration_formatted": "31分钟",
        "usage_count": 3,
        "percentage": "60.00%"
      },
      {
        "key": "reshuiqi",
        "entity": "switch.reshuiqi",
        "name": "热水器",
        "consumption": 0.21,
        "duration_seconds": 1240,
        "duration_formatted": "20分钟40秒",
        "usage_count": 2,
        "percentage": "40.00%"
      }
    ]
  }
]
```

> 兼容历史旧格式：旧嵌套格式（`devices` 为 dict）与旧扁平格式（`{设备key}_consumption` 字段）均可在读取时解析。

---

## 手动刷新按钮

1. 在仪表盘添加实体 `button.gas_{卡号}_refresh`（或直接在设备页操作）。
2. 点击后依次执行：
   - 立即调用 API 拉取最新燃气数据并合并入库；
   - 执行燃气分配（读取各设备在统计周期内的 on 时长，计算分量并写入 JSON）；
   - 立即刷新所有传感器实体的状态与属性（无需等待 30 秒轮询）。

---

## 常见问题

**Q1：数据不更新 / 传感器显示未知？**
- 检查 HA 日志中 `aode_gas` 相关错误，确认登录令牌是否过期（过期时会自动弹出重新认证）。
- 确认网络能访问 `ranqi.odcmall.com`，且令牌对应当前燃气公司（`company_id`）。
- 定时刷新由「刷新时间」控制（默认每天 18:30），也可点击「手动刷新」按钮立即触发。

**Q2：燃气分配没有结果？**
- 确认已在「选项 → 燃气分配设备」配置设备 JSON。
- 确认 `gas_usage` 中有当日日数据且用量 > 0。
- 确认统计周期内设备实体存在 on 状态历史（recorder 已记录）。
- 若总使用时长为 0（设备一直 off），无法分配（按 0 处理，日志有 warning）。

**Q3：今日用气量传感器显示的是昨天的值？**
- 这是设计行为：燃气公司 API 尚未返回今日数据时，自动回退显示**最近一条**日记录，避免显示「未知」。

**Q4：手动刷新按钮点击后卡住？**
- 按钮会串行执行 API 拉取 → 分配 → 实体刷新，通常数秒内完成。若长时间无响应，查看日志确认 API 是否超时（单接口超时 15 秒）。

**Q5：如何查看原始数据？**
- 传感器属性或直接查看 `.storage/aode_gas/gas_usage_{卡号}.json` 文件。

**Q6：为什么「今日用气量」不是今天的数据？**
- 燃气公司接口的日用量通常滞后 1–2 天发布。集成通过官方用气统计接口 `getPayeeInfoAndGasNum`
  拉取「当月 + 上月」每日用气量，最新一条即为最近可用的日数据；今日尚未出数时会自动回退显示最近一条，
  并用属性 `day` 标明实际日期。

**Q7：手机号登录提示「验证码发送失败」？**
- 确认该手机号已在对应燃气公司（`company_id`）开户并绑定了户号，未开户的号码无法登录。
- 短信有频率限制，短时间内重复提交会失败，请稍等 1 分钟再试。
- 若公司 ID 填错，也会表现为发送失败或找不到户号。
