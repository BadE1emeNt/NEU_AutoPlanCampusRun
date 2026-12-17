import time
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import gui
import session_store
from neu.sports import SportsSession, SportsSessionExpired
from run_records import loadRunRecords


class CacheTests(unittest.TestCase):
    # 隔离真实会话、计划设置和网络，只用模拟账号测试本机加密和窗口流程。
    def setUp(self):
        self.path = Path(__file__).with_name(f"{uuid4().hex}.dat")
        self.addCleanup(self.path.unlink, missing_ok=True)
        self.addCleanup(self.path.with_suffix(".lock").unlink, missing_ok=True)
        self.session = SportsSession("test-token", "1", "2", "3", "4")
        self.records = [
            (datetime(2026, 12, 1, 7), 1.5, True),
            (datetime(2026, 12, 1, 8), 3.25, True),
            (datetime(2026, 12, 1, 9), 5.0, True),
            (datetime(2026, 12, 2, 8), 4.0, False),
        ]
        self.root = None
        self.addCleanup(self.closeWindow)
        self.mock("session_store.sessionPath", self.path)
        self.mock("gui.plan_settings.loadSettings").return_value = None
        self.login = self.mock("gui.network.login")
        self.login.return_value = self.session
        self.fetch = self.mock("gui.network.fetchCurrentRuns")
        self.fetch.return_value = ({"term_name": "Test semester"}, self.records)

    # 测试结束时自动还原被替换的函数和路径。
    def mock(self, *args):
        replacement = patch(*args)
        self.addCleanup(replacement.stop)
        return replacement.start()

    # 关闭上一个窗口，避免把内存中的成绩误当成从磁盘恢复的结果。
    def closeWindow(self):
        if self.root is not None:
            self.root.destroy()
            self.root = None

    # 重新创建窗口并等待自动刷新完成。
    def restart(self):
        self.closeWindow()
        self.root = gui.tk.Tk()
        self.root.withdraw()
        self.app = gui.CampusRunApp(self.root, today=date(2026, 12, 3))
        self.waitForQuery()

    # 让 Tk 处理后台查询的消息，超时后直接报告失败。
    def waitForQuery(self):
        self.root.update()
        deadline = time.monotonic() + 5
        while self.app.busy and time.monotonic() < deadline:
            self.root.update()
            time.sleep(0.01)
        self.assertFalse(self.app.busy)

    # 从真实的表单入口发起模拟登录，验证记住登录选项是否生效。
    def signIn(self, remember):
        self.app.studentEntry.insert(0, "dummy")
        self.app.passwordEntry.insert(0, "dummy")
        self.app.rememberLogin.set(remember)
        self.app.startLogin()
        self.waitForQuery()

    # 验证断网重启后可以重算和导出，联网后空学期也会覆盖旧记录。
    def test_offline_restart(self):
        self.restart()
        self.signIn(True)
        encrypted = self.path.read_bytes()
        self.assertNotIn(b"test-token", encrypted)
        self.assertNotIn(b"Test semester", encrypted)
        self.fetch.side_effect = OSError()
        self.restart()
        self.assertEqual(self.app.sourceName.get(), "成绩缓存")
        self.assertIn(self.app.updatedAt, self.app.connectionText.get())
        self.assertEqual(self.app.onlineRecords, self.records)
        self.assertEqual(self.path.read_bytes(), encrypted)
        self.app.targetText.set("10")
        self.app.calculate()
        self.assertEqual(self.app.lastResult["remainingKm"], 6.75)
        csv = self.path.with_suffix(".csv")
        self.addCleanup(csv.unlink, missing_ok=True)
        with patch("gui.filedialog.asksaveasfilename", return_value=str(csv)):
            self.app.exportRecords()
        self.assertEqual(loadRunRecords(csv), self.records)
        self.fetch.side_effect = None
        self.fetch.return_value = ({"term_name": "Next semester"}, [])
        self.app.refreshData()
        self.waitForQuery()
        self.assertEqual(self.app.sourceName.get(), "学校平台")
        self.fetch.side_effect = OSError()
        self.restart()
        self.assertEqual(self.app.sourceText.get(), "Next semester")
        self.assertEqual(self.app.onlineRecords, [])
        self.assertEqual(self.app.lastResult["completedKm"], 0)

    # 旧版会话第一次联网后补齐缓存，写入失败不破坏旧文件，过期时清除磁盘记录。
    def test_upgrade_and_expiry(self):
        session_store.saveSession(self.session)
        self.restart()
        self.assertEqual(session_store.loadSavedData()[1][2], self.records)
        previous = self.path.read_bytes()
        with patch.object(Path, "replace", side_effect=OSError()):
            self.app.refreshData()
            self.waitForQuery()
        self.assertEqual(self.path.read_bytes(), previous)
        self.assertIn("未保存", self.app.connectionText.get())
        self.fetch.side_effect = SportsSessionExpired()
        self.app.refreshData()
        self.waitForQuery()
        self.assertFalse(self.path.exists())
        self.assertIsNone(self.app.session)
        self.assertEqual(self.app.onlineRecords, self.records)

    # 未勾选时不落盘，换账号和切回本地时不保留旧账号的成绩。
    def test_account_switch_and_logout(self):
        self.restart()
        self.signIn(False)
        self.assertFalse(self.path.exists())
        self.signIn(True)
        self.assertTrue(self.path.exists())
        self.login.return_value = SportsSession("other-token", "5", "2", "6", "7")
        self.fetch.return_value = ({"term_name": "Other"}, [])
        self.signIn(False)
        self.assertFalse(self.path.exists())
        self.signIn(True)
        self.assertEqual(session_store.loadSavedData()[1][2], [])
        self.app.useLocal()
        self.assertFalse(self.path.exists())
        self.assertIsNone(self.app.onlineRecords)
        self.assertEqual(self.app.sourceName.get(), "本地 CSV")

    # 旧窗口刷新、过期和退出时都不应覆盖另一个账号的登录信息。
    def test_other_window(self):
        self.restart()
        self.signIn(True)
        other = SportsSession("other-token", "5", "2", "6", "7")
        session_store.saveSession(other)
        self.app.refreshData()
        self.waitForQuery()
        self.assertEqual(session_store.loadSession(), other)
        self.fetch.side_effect = SportsSessionExpired()
        self.app.refreshData()
        self.waitForQuery()
        self.assertEqual(session_store.loadSession(), other)
        self.app.useLocal()
        self.assertEqual(session_store.loadSession(), other)
