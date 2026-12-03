"""奥德天然气集成 - 本地 JSON 存储

存储到 .storage/aode_gas/ 目录。
文件操作是同步的，在 async 上下文中通过 async_add_executor_job 调用。
"""

import json
import logging
import os
from datetime import datetime, timezone, timedelta

_LOGGER = logging.getLogger(__name__)

# 北京时间时区
BEIJING_TZ = timezone(timedelta(hours=8))


def _to_beijing_iso() -> str:
    """返回北京时间 ISO 字符串"""
    now = datetime.now(BEIJING_TZ)
    return now.isoformat()


class GasStore:
    """燃气数据本地存储（同步文件 I/O，在 executor 中调用）"""

    def __init__(self, storage_dir: str, card_id: str = ""):
        self._storage_dir = storage_dir
        self._card_id = card_id
        self._usage_file = f"gas_usage_{card_id}.json" if card_id else "gas_usage.json"
        self._consumption_file = f"gas_consumption_{card_id}.json" if card_id else "gas_consumption.json"

    def init(self):
        """同步初始化，创建目录"""
        os.makedirs(self._storage_dir, exist_ok=True)

    def _file_path(self, filename: str) -> str:
        return os.path.join(self._storage_dir, filename)

    def _read_json(self, filename: str) -> dict | list | None:
        """同步读取 JSON 文件"""
        path = self._file_path(filename)
        if not os.path.exists(path):
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            _LOGGER.error("读取文件 %s 失败: %s", path, e)
            return None

    def _write_json(self, filename: str, data: dict | list) -> bool:
        """同步写入 JSON 文件（先写临时文件再原子替换，避免写一半损坏）。"""
        path = self._file_path(filename)
        tmp_path = f"{path}.tmp"
        try:
            with open(tmp_path, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp_path, path)
            return True
        except Exception as e:
            _LOGGER.error("写入文件 %s 失败: %s", path, e)
            try:
                if os.path.exists(tmp_path):
                    os.remove(tmp_path)
            except OSError:
                pass
            return False

    # ==================== gas_usage.json ====================

    def get_default_gas_usage(self) -> dict:
        return {
            "date": None,
            "jval": None,
            "tablebase": None,
            "price": None,
            "daylist": [],
            "monthlist": [],
            "yearlist": [],
            "month_usage": {},
            "benyue": None,
            "shangyue": None,
            "jiaofei": [],
            "last_updated": None,
        }

    def read_gas_usage(self) -> dict:
        """读取燃气使用数据，兼容旧格式"""
        data = self._read_json(self._usage_file)
        if data is None:
            return self.get_default_gas_usage()
        if not isinstance(data, dict):
            return self.get_default_gas_usage()

        # 兼容最早期的列表形式 benyue/shangyue，合并进 daylist
        if isinstance(data.get("benyue"), list) or isinstance(data.get("shangyue"), list):
            daylist = []
            if isinstance(data.get("benyue"), list):
                daylist.extend(data["benyue"])
            if isinstance(data.get("shangyue"), list):
                daylist.extend(data["shangyue"])
            # 去重
            seen = set()
            unique = []
            for item in daylist:
                if isinstance(item, dict) and item.get("day") not in seen:
                    seen.add(item.get("day"))
                    unique.append(item)
            unique.sort(key=lambda x: x.get("day", ""), reverse=True)
            data["daylist"] = unique
            data.pop("benyue", None)
            data.pop("shangyue", None)

        # 确保字段存在
        if not isinstance(data.get("daylist"), list):
            data["daylist"] = []
        if not isinstance(data.get("month_usage"), dict):
            data["month_usage"] = {}
        if not isinstance(data.get("monthlist"), list):
            data["monthlist"] = []
        if not isinstance(data.get("yearlist"), list):
            data["yearlist"] = []
        if not isinstance(data.get("jiaofei"), list):
            data["jiaofei"] = []

        return data

    def write_gas_usage(self, data: dict) -> bool:
        """写入燃气使用数据"""
        data["last_updated"] = _to_beijing_iso()
        return self._write_json(self._usage_file, data)

    # ==================== gas_consumption.json ====================

    def read_gas_consumption(self) -> list:
        """读取燃气分配数据"""
        data = self._read_json(self._consumption_file)
        return data if isinstance(data, list) else []

    def write_gas_consumption(self, data: list) -> bool:
        """写入燃气分配数据"""
        return self._write_json(self._consumption_file, data)

    def add_consumption_record(self, record: dict) -> bool:
        """添加一条燃气分配记录（按日期去重）"""
        existing = self.read_gas_consumption()
        date = record.get("date")

        # 去重
        if any(r.get("date") == date for r in existing):
            _LOGGER.info("日期 %s 的记录已存在，跳过", date)
            return False

        existing.insert(0, record)  # 最新记录放最前面
        return self.write_gas_consumption(existing)
