"""奥德天然气集成 - 常量定义"""

DOMAIN = "aode_gas"

# 奥德燃气新版接口：https://ranqi.odcmall.com/mobile_new/index.php?act=<模块>&op=<方法>
# 该接口族与官方 H5 前端（https://ranqi.odcmall.com/h5/）完全一致。
API_BASE_URL = "https://ranqi.odcmall.com/mobile_new/index.php"
API_ORIGIN = "https://ranqi.odcmall.com"

# 报文加密（与官方 H5 前端一致）：
#   data = base64( iv[16] + AES-256-CBC(PKCS7, JSON) + HMAC-SHA256(iv+ct) )
API_AES_KEY = "5fwecbhi79ery687tyn5r789ugtyh97u"
API_ENCRYPTION_FLAG = (
    "MTczNDA3NzY4MjQ2NzM1N5o0XuER5Lvi9J86i2ZCgRcWC4BSIq0myl2CJJ1+NYFjXpeEZgQrfo5B"
    "Gc4Wbvu168mxRkFxAVceF1uj2S+XA3E="
)

# 接口模块与操作
ACT_GAS = "gas_recharge"
OP_USER_CARD_LIST = "gasUserCardList2"
OP_MEMBER_GAS_INFO = "getMemberGasInfo"
OP_AF_INFO = "getAfInfo"
OP_FORECAST_DAYS = "forecastGasNum"
OP_RECHARGE_RECORDS = "gasRechargeRecordListAll2"
OP_SALES_LIMIT = "gasSalesLimit"
# 用气统计：type=month 返回当月每日用气量，type=year 返回全年每月用气量
OP_USAGE_STAT = "getPayeeInfoAndGasNum"

# 默认燃气公司（莒县奥德燃气）
DEFAULT_COMPANY_ID = "14"

# 存储
STORAGE_DIR = ".storage/aode_gas"
STORAGE_FILE_GAS_USAGE = "gas_usage"       # 不含扩展名，后面加卡号
STORAGE_FILE_GAS_CONSUMPTION = "gas_consumption"  # 同上

# 配置键
CONF_CARD_ID = "card_id"            # 户号，同时用作存储文件名与实体 ID 前缀
CONF_GAS_CODE_ID = "gas_code_id"    # 燃气户号（API 的 gas_code_id）
CONF_TOKEN = "token"                # 登录令牌（32 位 hex）
CONF_COMPANY_ID = "company_id"
CONF_USER_NAME = "user_name"
CONF_MOBILE = "mobile"              # 手机号（短信登录）
CONF_SMS_CODE = "code"              # 短信验证码
CONF_REFRESH_HOUR = "refresh_hour"
CONF_REFRESH_MINUTE = "refresh_minute"
CONF_ALLOCATION_DEVICES = "allocation_devices"

# 默认值
DEFAULT_REFRESH_HOUR = 18
DEFAULT_REFRESH_MINUTE = 30

# 传感器（基础传感器始终存在，分配设备传感器动态创建）
SENSOR_GAS_BALANCE = "gas_balance"           # 余额
SENSOR_GAS_DATA = "gas_data"                 # 数据（基础+日数据）
SENSOR_GAS_JIAOFEI = "gas_jiaofei"           # 缴费记录（状态为总额）
SENSOR_GAS_PRICE = "gas_price"               # 单价
SENSOR_GAS_TOTAL = "gas_total"               # 合计用量（累计）
SENSOR_GAS_BENYUE = "gas_benyue"             # 本月用量
SENSOR_GAS_SHANGYUE = "gas_shangyue"         # 上月用量
SENSOR_GAS_TODAY_USAGE = "gas_today_usage"   # 今日用气量
SENSOR_GAS_FORECAST_DAYS = "gas_forecast_days"  # 预计可用天数

# 按钮
BUTTON_REFRESH = "refresh"

# 设备名称
DEVICE_NAME = "奥德天然气"
