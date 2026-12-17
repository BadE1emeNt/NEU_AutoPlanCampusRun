import unittest
from datetime import date, datetime, timedelta
from io import StringIO
from pathlib import Path
from unittest.mock import patch

import analysis
import plan_settings
import run_records


class PlanningTests(unittest.TestCase):
    # 检查 2.00 到 5.00 公里所有档位，恰好整除时不能多安排一天。
    def test_exact_days(self):
        for daily in range(200, 501):
            for days in range(1, 31):
                self.assertEqual(
                    analysis.calculateEstimatedDays(daily * days / 100, daily / 100), days
                )
        start = date(2026, 12, 17)
        plan = analysis.buildPlan([], 6.03, start + timedelta(days=2), [], start, 2.01)
        self.assertEqual([km for _, km in plan["schedule"]], [2.01] * 3)

    # 单日选最早的有效记录，先排除短跑和无效成绩，再对超出上限的里程封顶。
    def test_credit(self):
        records = [
            (datetime(2026, 12, 17, 9), 5, True),
            (datetime(2026, 12, 17, 8), 2, True),
            (datetime(2026, 12, 17, 7), 4, False),
            (datetime(2026, 12, 17, 6), 1.99, True),
            (datetime(2026, 12, 18, 8), 6, True),
            (datetime(2026, 12, 19, 8), 5, True),
        ]
        self.assertEqual(analysis.summarizeRuns(records), 12)
        plan = analysis.buildPlan(records, 12, date(2026, 12, 21), [5, 6], date(2026, 12, 19))
        self.assertEqual(plan["progress"], 100)
        self.assertEqual(plan["schedule"], [])
        self.assertEqual(plan["availableRunDates"], [date(2026, 12, 21)])

    # 没有可跑日时不能除以零，日期到达系统最大值时也要正常结束。
    def test_dates(self):
        today = date(2026, 12, 17)
        for deadline, rest in [(today - timedelta(days=1), []), (today, range(7))]:
            plan = analysis.buildPlan([], 5, deadline, rest, today)
            self.assertIsNone(plan["averageKm"])
            self.assertEqual(plan["shortfallKm"], 5)
        self.assertEqual(analysis.calculateAvailableDates(date.max, date.max, []), [date.max])

    # 拒绝无效或超出支持精度的目标，避免完成率和剩余里程矛盾。
    def test_target(self):
        for target in [0, -1, 2.004, float("inf"), float("nan")]:
            with self.assertRaises(ValueError):
                plan_settings.parseSettings(target, "2026-12-31", [], 5, 6.5)

    # 用内存中的 CSV 测试解析器，不读取或改动个人文件。
    def readCsv(self, text):
        with patch.object(Path, "open", return_value=StringIO(text)):
            return run_records.loadRunRecords()

    # 表头缺失、列数不对和无效数值要明确报错，空学期可以只有正确的表头。
    def test_invalid_csv(self):
        header = "startTime,distanceKm,isValid\n"
        self.assertEqual(self.readCsv(header), [])
        with self.assertRaises(run_records.RecordError):
            self.readCsv("wrong,header\n")
        for row in ["2026-12-17", "2026-12-17,NaN,1", "2026-12-17,2,yes", "bad,2,1"]:
            with self.assertRaises(run_records.RecordError):
                self.readCsv(header + row)

    # UTC 和北京时间的同一天只计一次，允许有效标记两侧有空格。
    def test_csv_timezones(self):
        rows = self.readCsv(
            "startTime,distanceKm,isValid\n"
            "2026-12-17T17:00:00Z,3, 1 \n"
            "2026-12-18T09:00:00,4,1\n"
        )
        self.assertEqual(analysis.calculateCreditedKmByDate(rows), {date(2026, 12, 18): 3})
