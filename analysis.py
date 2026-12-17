import math
from datetime import timedelta
from decimal import Decimal, ROUND_HALF_UP

MIN_RUN_KM = 2
MAX_RUN_KM = 5


# 用十进制四舍五入到百分之一公里，避免 6.03 除以 2.01 时多算一天。
def hundredths(km):
    return int((Decimal(str(km)) * 100).to_integral_value(rounding=ROUND_HALF_UP))


# 目标必须能用两位小数准确表示，避免显示已达标但完成率还不到 100%。
def validateTarget(targetKm):
    if not math.isfinite(targetKm) or targetKm <= 0 or round(targetKm, 2) != targetKm:
        raise ValueError("目标里程须大于 0，最多保留两位小数。")


# 计算剩余里程，供后面判断是否达标和安排每天跑多少。
def calculateRemainingKm(targetRunningKm, completedKm):
    # 超出目标的里程不会产生负的剩余里程，否则规划会出现负天数。
    return max(hundredths(targetRunningKm) - hundredths(completedKm), 0) / 100


# 计算完成百分比，供进度总览显示。
def calculateCompletionPercent(completedKm, targetRunningKm):
    # 完成进度最多显示 100%，即使实际里程超过目标。
    completionPercent = min(hundredths(completedKm) / hundredths(targetRunningKm) * 100, 100)
    return completionPercent


# 计算剩余天数，用来判断某一档跑量能不能在截止前完成。
def calculateEstimatedDays(remainingKm, dailyRunningKm):
    # 只要还有一点里程，就需要额外一天。例如 9 公里按每天 4 公里算要跑 3 天。
    days, extra = divmod(hundredths(remainingKm), hundredths(dailyRunningKm))
    return days + (1 if extra else 0)


# 分配逐日里程，让每一天都有明确的跑步目标，合计也能覆盖剩余里程。
def calculatePlannedDistances(remainingKm, plannedDays):
    # 先以 0.01 公里为单位分配整数，再转回公里，确保打印出的里程加起来够跑。
    totalHundredths = max(hundredths(remainingKm), plannedDays * MIN_RUN_KM * 100)
    dailyHundredths, extraDays = divmod(totalHundredths, plannedDays)
    plannedDistances = []
    for dayIndex in range(plannedDays):
        # 平均分配后剩下的每个 0.01 公里，依次补给前几天。
        distanceHundredths = dailyHundredths
        if dayIndex < extraDays:
            distanceHundredths += 1
        plannedDistances.append(distanceHundredths / 100)
    return plannedDistances


# 计算可用天数所依据的日期列表，方便进一步查完成日和安排逐日计划。
def calculateAvailableDates(startDate, deadline, restWeekdays):
    availableDates = []
    currentDate = startDate
    # 截止当天也可以跑，所以用小于等于。
    while currentDate <= deadline:
        if currentDate.weekday() not in restWeekdays:
            availableDates.append(currentDate)
        # 截止日已检查完毕，不再向后计算可能超出日期范围的下一天。
        if currentDate == deadline:
            break
        currentDate += timedelta(days=1)
    # 后续用同一个列表算可跑天数、完成日期和逐日计划，三处的日期规则才一致。
    return availableDates


# 按每天最早的有效成绩建立日期明细，供查询当天是否已有成绩。
def calculateCreditedKmByDate(records):
    firstKmByDate = {}

    # 第一项是包含日期和时刻的 datetime。先按开始时间排好，避免把输入顺序当成跑步顺序。
    orderedRecords = sorted(records, key=lambda record: record[0])
    for startTime, distanceKm, isValid in orderedRecords:
        # 无效标记、异常数值和不足最低里程的记录都不占当天名额。
        if not isValid or not math.isfinite(distanceKm) or distanceKm < MIN_RUN_KM:
            continue

        runDate = startTime.date()
        # 记录已经从早到晚排列，同一天第一次存进去的就是最早的有效成绩。
        if runDate not in firstKmByDate:
            # 超过 5 公里的有效记录仍占当天名额，计入里程最多为 5 公里。
            firstKmByDate[runDate] = hundredths(min(distanceKm, MAX_RUN_KM)) / 100

    return firstKmByDate


# 汇总已经计入的里程，按每天最早的有效成绩计算学期进度。
def summarizeRuns(records):
    firstKmByDate = calculateCreditedKmByDate(records)
    # 每天只保留一条，再把不同日期的里程加总。
    return round(math.fsum(firstKmByDate.values()), 2)


# 计算某一档需要跑几天，以及能否在截止前完成。
def calculateFinishDate(remainingKm, dailyKm, availableRunDates):
    estimatedDays = calculateEstimatedDays(remainingKm, dailyKm)
    finishDate = None
    # 已达标或日期不够时没有预计完成日，避免取到错误的列表下标。
    if 0 < estimatedDays <= len(availableRunDates):
        finishDate = availableRunDates[estimatedDays - 1]
    return estimatedDays, finishDate


# 把记录和用户设置算成一份计划，供命令行和窗口分别显示。
def buildPlan(records, targetKm, deadline, restWeekdays, today, dailyKm=MAX_RUN_KM):
    validateTarget(targetKm)
    # 总里程和今天是否已有成绩共用同一份日期明细，确保两处采用相同的计入规则。
    creditedKmByDate = calculateCreditedKmByDate(records)
    completedKm = round(math.fsum(creditedKmByDate.values()), 2)
    remainingKm = calculateRemainingKm(targetKm, completedKm)
    ranToday = today in creditedKmByDate

    # 一天最多计一次。只有今天已有计入的有效成绩才从明天开始排。
    if ranToday and today >= deadline:
        availableRunDates = []
    else:
        startDate = today + timedelta(days=1) if ranToday else today
        availableRunDates = calculateAvailableDates(startDate, deadline, restWeekdays)
    availableDays = len(availableRunDates)

    # 每日摊平用所有可跑日计算，日期为零时无法求平均值。
    averageKm = None
    if availableDays > 0:
        averageKm = remainingKm / availableDays

    # 先比较固定的四档，再按用户选的档位生成逐日计划。
    scenarios = []
    for km in range(MIN_RUN_KM, MAX_RUN_KM + 1):
        estimatedDays, finishDate = calculateFinishDate(remainingKm, km, availableRunDates)
        scenarios.append((km, estimatedDays, finishDate))

    # 命令行默认按单次上限排最快方案，窗口还允许输入自定义里程。
    plannedDays, plannedFinish = calculateFinishDate(remainingKm, dailyKm, availableRunDates)
    schedule = []
    if plannedFinish is not None:
        plannedDates = availableRunDates[:plannedDays]
        plannedDistances = calculatePlannedDistances(remainingKm, plannedDays)
        # zip 将每个日期和同一位置的计划里程配成一对。
        for runDate, plannedKm in zip(plannedDates, plannedDistances):
            schedule.append((runDate, plannedKm))

    # 即使按单次上限也跑不完时，算出到截止日还差多少公里。
    shortfallKm = max(remainingKm - availableDays * MAX_RUN_KM, 0)
    return {
        "completedKm": completedKm,
        "remainingKm": remainingKm,
        "progress": calculateCompletionPercent(completedKm, targetKm),
        "creditedKmByDate": creditedKmByDate,
        "ranToday": ranToday,
        "availableRunDates": availableRunDates,
        "averageKm": averageKm,
        "shortfallKm": shortfallKm,
        "scenarios": scenarios,
        "plannedDays": plannedDays,
        "schedule": schedule,
    }
