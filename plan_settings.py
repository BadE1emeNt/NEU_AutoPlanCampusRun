import json
import os
from datetime import date
from math import isfinite
from pathlib import Path

import analysis


# 计划偏好与登录会话分开保存，退出账号后仍可用原来的设置计算本地成绩。
dataFolder = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "CampusRunHandMD"
settingsPath = dataFolder / "plan_settings.json"


# 表单输入和磁盘文件共用一套检查，避免重启后读入无法计算的设置。
def parseSettings(target, deadline, restWeekdays, daily, pace):
    try:
        targetKm = float(target)
        dailyKm = float(daily)
        pace = float(pace)
    except (TypeError, ValueError):
        raise ValueError("目标、档位和配速请填写数字。") from None
    analysis.validateTarget(targetKm)
    if not analysis.MIN_RUN_KM <= dailyKm <= analysis.MAX_RUN_KM:
        raise ValueError("计划档位须在 2–5 km 之间。")
    if not isfinite(pace) or pace <= 0:
        raise ValueError("配速须大于 0。")
    try:
        deadline = date.fromisoformat(deadline.strip())
    except (AttributeError, ValueError):
        raise ValueError("请输入有效的截止日期，例如 2026-12-31。") from None
    if not isinstance(restWeekdays, list) or any(
        type(day) is not int or day not in range(7) for day in restWeekdays
    ):
        raise ValueError("休息日应为 0 到 6 的星期编号。")
    return targetKm, deadline, restWeekdays, analysis.hundredths(dailyKm) / 100, pace


# 只记录用户主动应用的五项计划设置，日期用文本保存，方便下次还原。
def saveSettings(targetKm, deadline, restWeekdays, dailyKm, pace):
    settings = {
        "targetKm": targetKm,
        "deadline": deadline.isoformat(),
        "restWeekdays": restWeekdays,
        "dailyKm": dailyKm,
        "pace": pace,
    }
    settingsPath.parent.mkdir(parents=True, exist_ok=True)
    temporary = settingsPath.with_suffix(".tmp")
    temporary.write_text(json.dumps(settings, indent=4), encoding="utf-8")
    temporary.replace(settingsPath)


# 第一次启动没有设置文件时，让窗口继续使用初始值。
def loadSettings():
    try:
        data = json.loads(settingsPath.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    if not isinstance(data, dict):
        raise ValueError("设置文件格式错误。")
    return parseSettings(
        data["targetKm"], data["deadline"], data["restWeekdays"], data["dailyKm"], data["pace"]
    )
