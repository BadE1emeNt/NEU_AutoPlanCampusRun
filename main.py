from datetime import date, datetime

import analysis
from run_records import SCHOOL_TIME, RecordError, loadRunRecords


# 读取本地成绩和命令行输入，计算并打印跑步进度和剩余计划。
def main(today=None):
    # 先把文本转成数字和日期。格式错误时结束本次计算，避免带着无效数据继续。
    try:
        targetRunningKm = float(input("Target km: "))
        # 通过共享函数读取记录，让命令行和图形界面能使用同一份数据。
        records = loadRunRecords()

        deadline = date.fromisoformat(input("Deadline (YYYY-MM-DD): ").strip())
    except RecordError as error:
        print(error)
        return
    except ValueError:
        print("Enter numbers for distances and a date in YYYY-MM-DD format.")
        return
    except FileNotFoundError:
        print("Can NOT find runs.csv.")
        return
    except OSError:
        print("Cannot read runs.csv. Check file permissions.")
        return

    # 目标为 0 会导致进度计算除以零。无穷大和 NaN 也无法用来算天数。
    try:
        analysis.validateTarget(targetRunningKm)
    except ValueError:
        print("Target distance must be positive with at most two decimal places.")
        return

    # 去掉输入两端的空格，让直接回车或只输入空格都表示没有休息日。
    restText = input("Rest days (0=Mon, 6=Sun, comma-separated): ").strip()
    restWeekdays = []

    if restText:
        # 按逗号拆开，例如把 "5,6" 拆成 "5" 和 "6"，再转成星期编号。
        try:
            for weekdayText in restText.split(","):
                weekday = int(weekdayText)

                # weekday() 只会返回 0 到 6。先检查范围，避免错误编号被悄悄忽略。
                if not 0 <= weekday <= 6:
                    print("Rest days must be between 0 and 6.")
                    return

                restWeekdays.append(weekday)
        except ValueError:
            # 输入字母或多打一个逗号时，给出正确格式并结束这次计算。
            print("Enter rest days as comma-separated numbers, for example 5,6.")
            return

    # 正常运行读取系统日期，测试时可以传固定日期复现同一组结果。
    if today is None:
        today = datetime.now(SCHOOL_TIME).date()

    # 让两个入口共用相同的规划规则。命令行省略每日档位，默认生成最快方案。
    plan = analysis.buildPlan(records, targetRunningKm, deadline, restWeekdays, today)
    completedKm = plan["completedKm"]
    remainingKm = plan["remainingKm"]
    completionPercent = plan["progress"]
    availableRunDates = plan["availableRunDates"]
    availableDays = len(availableRunDates)

    print(f"Target: {targetRunningKm:g} km")
    print(f"Completed: {completedKm:g} km")
    print(f"Remaining: {remainingKm:g} km")
    print(f"Progress: {completionPercent:.2f}%")
    print(f"Available days: {availableDays}")

    # 已完成时无需再跑。仍有剩余但没有可跑日时，无法计算每天的平均值。
    if remainingKm == 0:
        print("Already complete")
    elif availableDays == 0:
        print("No available running days")
    else:
        averageKm = plan["averageKm"]
        print(f"Required average: {averageKm:.2f} km per day")

    print("Available run dates:")
    for runDate in availableRunDates:
        print(runDate)

    # 每档的天数和完成日都由 analysis.py 算好，这里只决定怎么打印。
    for dailyRunningKm, estimatedDays, finishDate in plan["scenarios"]:
        print(f"At {dailyRunningKm} km per run: {estimatedDays} day(s)")
        if estimatedDays == 0:
            print("Already complete")
        elif finishDate is None:
            print("Not enough days")
        else:
            print(f"Finish date: {finishDate}")

    if plan["schedule"]:
        print("Fastest plan:")
        for runDate, plannedKm in plan["schedule"]:
            print(f"{runDate}: {plannedKm:.2f} km")


# 直接运行文件时才开始询问输入，测试可以先导入 main 再调用。
if __name__ == "__main__":
    main()
