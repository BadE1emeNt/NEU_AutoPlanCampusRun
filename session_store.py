import json
import os
from contextlib import contextmanager
from datetime import datetime
from math import isfinite
from pathlib import Path
from tempfile import NamedTemporaryFile

from neu.dpapi import protect_bytes, unprotect_bytes
from neu.sports import SportsSession


# 和原工程分开存放，避免两个程序互相覆盖登录信息。
dataFolder = Path(os.environ.get("LOCALAPPDATA") or Path.home()) / "CampusRunHandMD"
sessionPath = dataFolder / "sports_session.dat"


# 让不同窗口依次核对和更新同一个会话文件，防止检查通过后被别的窗口换号。
@contextmanager
def sessionLock():
    import msvcrt

    sessionPath.parent.mkdir(parents=True, exist_ok=True)
    with sessionPath.with_suffix(".lock").open("a+b") as lock:
        lock.seek(0)
        msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), msvcrt.LK_UNLCK, 1)


# 会话和成绩一起加密、一起替换，避免切换账号时读到另一个人的成绩。
def saveSession(session, termName=None, records=None, updatedAt=None, refresh=False):
    if not session.is_complete():
        raise ValueError("Incomplete session")
    data = session.to_dict()
    # 保存原始记录，离线时仍能按当天日期和新设置重新计算计划。
    if records is not None:
        data["cache"] = {
            "termName": termName,
            "updatedAt": updatedAt,
            "records": [(start.isoformat(), km, valid) for start, km, valid in records],
        }
    encrypted = protect_bytes(json.dumps(data, allow_nan=False).encode("utf-8"))
    sessionPath.parent.mkdir(parents=True, exist_ok=True)
    # 先写完临时文件再替换，刷新时写入失败也能保留上次完整的缓存。
    file = NamedTemporaryFile(dir=sessionPath.parent, delete=False)
    temporary = Path(file.name)
    try:
        with file:
            file.write(encrypted)
        with sessionLock():
            if refresh and loadSession() != session:
                return False
            temporary.replace(sessionPath)
            return True
    finally:
        temporary.unlink(missing_ok=True)


# 还原上次查询的学期、更新时间和成绩，空列表表示该学期确实没有记录。
def parseCache(cache):
    termName = cache["termName"]
    updatedAt = datetime.fromisoformat(cache["updatedAt"])
    if not isinstance(termName, str) or not isinstance(cache["records"], list):
        raise ValueError("Invalid cache")
    records = []
    for start, km, valid in cache["records"]:
        if type(km) not in (int, float) or not isfinite(km) or type(valid) is not bool:
            raise ValueError("Invalid record")
        records.append((datetime.fromisoformat(start), km, valid))
    return termName, updatedAt.isoformat(" ", timespec="minutes"), records


# 同时读取会话和成绩，旧版文件只有会话时仍可自动联网刷新。
def loadSavedData():
    # 第一次启动或主动退出后没有文件，正常进入离线模式。
    try:
        encrypted = sessionPath.read_bytes()
    except FileNotFoundError:
        return None, None

    data = json.loads(unprotect_bytes(encrypted))
    if not isinstance(data, dict):
        raise ValueError("Invalid session")
    session = SportsSession.from_dict(data)
    if not session.is_complete():
        raise ValueError("Incomplete session")
    try:
        cache = parseCache(data["cache"])
    except (KeyError, TypeError, ValueError, OverflowError):
        # 成绩缺失或格式不完整时，仍可用有效的会话重新查询。
        cache = None
    return session, cache


# 只需要登录凭据的调用方可以继续沿用原来的接口。
def loadSession():
    session, _ = loadSavedData()
    return session


# 仅清除当前窗口的会话和成绩缓存，保留其他窗口后来保存的登录。
def clearSession(expected=None, unreadableOnly=False):
    if not sessionPath.exists():
        return
    with sessionLock():
        if unreadableOnly:
            # 其他窗口可能已经修复了损坏的文件，先确认它仍无法读取。
            try:
                loadSession()
            except (OSError, ValueError, TypeError, OverflowError):
                pass
            else:
                return
        if expected is not None and loadSession() != expected:
            return
        sessionPath.unlink(missing_ok=True)
