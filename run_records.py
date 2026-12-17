import csv
import json
import shutil
from datetime import datetime, timedelta, timezone
from math import isfinite
from pathlib import Path

DEFAULT_CSV = Path(__file__).with_name("runs.csv")
SCHOOL_TIME = timezone(timedelta(hours=8))


class RecordError(ValueError):
    """记录文件格式有误时，向用户指出具体位置。"""


# 带时区的记录统一换成北京时间，无时区的时间按学校当地时间处理。
def schoolTime(start):
    if start.tzinfo is not None:
        return start.astimezone(SCHOOL_TIME).replace(tzinfo=None)
    return start


# 将 CSV 转换成统一的跑步记录，让命令行和图形界面可以复用同一套读取逻辑。
def loadRunRecords(csvPath=None):
    # 从本模块所在目录找 CSV，避免从其他目录启动时找错文件。
    if csvPath is None:
        csvPath = DEFAULT_CSV
    csvPath = Path(csvPath)
    records = []

    # DictReader 用表头给每列命名，后面可以按列名取值。
    try:
        with csvPath.open(encoding="utf-8-sig", newline="") as file:
            reader = csv.DictReader(file, strict=True)
            required = ("startTime", "distanceKm", "isValid")
            if any((reader.fieldnames or []).count(key) != 1 for key in required):
                raise RecordError("CSV 表头应各有一列 startTime、distanceKm、isValid。")
            for row in reader:
                # 遇到坏行时指出行号，避免把缺失的成绩当成零公里。
                try:
                    stamp = (row["startTime"] or "").strip()
                    if stamp.endswith("Z"):
                        stamp = stamp[:-1] + "+00:00"
                    startTime = schoolTime(datetime.fromisoformat(stamp))
                    distanceKm = float(row["distanceKm"])
                    flag = (row["isValid"] or "").strip()
                    if None in row or not isfinite(distanceKm) or distanceKm < 0 or flag not in ("0", "1"):
                        raise ValueError
                except (ValueError, TypeError, OverflowError) as error:
                    raise RecordError(
                        f"CSV 第 {reader.line_num} 行有误，请检查时间、非负里程和有效标记（0 或 1）。"
                    ) from error
                records.append((startTime, distanceKm, flag == "1"))
    except (csv.Error, UnicodeError) as error:
        raise RecordError("请使用 UTF-8 编码并检查 CSV 的引号与分隔符。") from error

    # 把原始记录交给调用者，哪些里程能计入由 analysis.py 统一判断。
    return records


# 导出原始记录时直接复制文件，保留同一天的多条记录和原来的有效标记。
def exportRunRecords(csvPath, destination):
    try:
        shutil.copyfile(csvPath, destination)
    except shutil.SameFileError:
        return False
    return True


# 保留平台返回的所有原始成绩，导出后可以用本地模式重新计算。
def saveRunRecords(records, destination):
    with open(destination, "w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(["startTime", "distanceKm", "isValid"])
        for startTime, distanceKm, isValid in records:
            writer.writerow([startTime.isoformat(), distanceKm, int(isValid)])


# 将体育平台返回的单条记录转换成规划算法能够处理的数据格式。
def parseSportsRecord(item):
    try:
        # 体育平台使用 Unix 时间戳，需要转换成日期和时间。
        startTimestamp = int(item["start_time"])
        startTime = schoolTime(datetime.fromtimestamp(startTimestamp, SCHOOL_TIME))

        # 接口返回的里程是字符串，转换成浮点数才能参与计算。
        distanceKm = float(item["distance"])
        if not isfinite(distanceKm) or distanceKm < 0:
            return None

        # 平台用 1 表示有效成绩，转换成布尔值供后续筛选。
        isValid = str(item["record_status"]) == "1"

    except (KeyError, ValueError, TypeError, OverflowError, OSError):
        # 字段缺失或格式异常时，跳过这条无法解析的记录。
        return None

    # 与 CSV 读取函数使用相同的记录格式，方便复用已有算法。
    return startTime, distanceKm, isValid


# 解析体育平台返回的一整页跑步记录，
# 将每条记录转换成规划算法能够直接使用的格式。
def parseSportsPage(pageData):
    records = []

    # 从页面数据中取出跑步记录列表，逐条进行解析。
    for item in pageData["list"]:
        record = parseSportsRecord(item)

        # 解析失败时会返回 None，跳过它，避免影响其他正常记录。
        if record is not None:
            records.append(record)

    # 将整页解析成功的记录交给后续的成绩统计函数。
    return records


# 将解密后的 JSON 文本转换成 Python 字典，
# 再交给已有的整页解析函数处理，避免重复编写记录解析逻辑。
def parseSportsJson(jsonText):
    # JSON 文本需要先转换成 Python 数据，才能通过键名访问内容。
    pageData = json.loads(jsonText)

    # 确认返回的数据中包含跑步记录列表，避免接口格式变化导致错误。
    if not isinstance(pageData, dict):
        raise ValueError("Invalid response format.")

    if not isinstance(pageData.get("list"), list):
        raise ValueError("Missing run record list.")

    # 复用之前实现的整页记录解析函数。
    records = parseSportsPage(pageData)

    return records
