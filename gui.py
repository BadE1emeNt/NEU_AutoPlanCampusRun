import tkinter as tk
from datetime import date, datetime, timedelta
from pathlib import Path
from queue import Empty, Queue
from threading import Thread
from tkinter import filedialog, messagebox, simpledialog, ttk

import analysis
import network
import plan_settings
import session_store
from neu.cas import CasError, CasGuideRequired, CasLoginError
from neu.sports import SportsError, SportsSessionExpired
from run_records import DEFAULT_CSV, SCHOOL_TIME, RecordError, exportRunRecords, loadRunRecords, saveRunRecords
from ui_theme import (
    ACCENT,
    ACCENT_SOFT,
    BG,
    BORDER,
    CARD,
    CARD_ALT,
    MUTED,
    PALETTE,
    SUCCESS,
    TEXT,
    configure_styles,
    enable_dpi_awareness,
    font,
)
from ui_widgets import (
    Card,
    NavItem,
    PageHeader,
    Pill,
    ProgressRing,
    ScrollFrame,
    StatCard,
    hline,
    section_title,
)

WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")


# 把共用计划里的日期、数字转成窗口需要的中文提示和表格文字。
def buildPlanView(records, targetKm, deadline, restWeekdays, dailyKm, pace, today):
    plan = analysis.buildPlan(records, targetKm, deadline, restWeekdays, today, dailyKm)
    availableDays = len(plan["availableRunDates"])
    creditedKmByDate = plan["creditedKmByDate"]

    # 表格要区分已达标和日期不足，这两种情况都没有预计完成日。
    scenarios = []
    for km, days, finishDate in plan["scenarios"]:
        if days == 0:
            finishText = "已达标"
        elif finishDate is None:
            finishText = "来不及"
        else:
            finishText = finishDate.isoformat()
        scenarios.append((f"{km} km", days, finishText))

    # 界面按用户填写的配速显示预计用时，日期和里程直接取自共用计划。
    planRows = []
    for runDate, km in plan["schedule"]:
        weekday = WEEKDAYS[runDate.weekday()]
        planRows.append((runDate.isoformat(), weekday, f"{km:.2f}", f"{km * pace:.1f}"))

    if plan["remainingKm"] == 0:
        planMessage = "目标已达成。"
    elif deadline < today:
        planMessage = "截止日期已过。"
    elif availableDays == 0:
        planMessage = "截止前没有可跑日。"
    elif plan["shortfallKm"] > 0:
        gap = plan["shortfallKm"]
        planMessage = f"即使每次跑满 {analysis.MAX_RUN_KM} km，仍差 {gap:.2f} km。"
    elif not planRows:
        planMessage = (
            f"{dailyKm:g} km 档需要 {plan['plannedDays']} 天，请提高计划档位。"
        )
    else:
        planMessage = f"{dailyKm:g} km 档 · 预计 {planRows[-1][0]} 完成"

    # 保留来源提供的有效标记，实际计入里程以按天汇总的结果为准。
    recordRows = []
    for startTime, km, valid in sorted(
        records, key=lambda record: record[0], reverse=True
    ):
        timeText = startTime.isoformat(sep=" ", timespec="minutes")
        statusText = "有效" if valid else "无效"
        recordRows.append((timeText, f"{km:g}", statusText))

    return {
        "completedKm": plan["completedKm"],
        "remainingKm": plan["remainingKm"],
        "progress": plan["progress"],
        "averageKm": plan["averageKm"],
        "availableDays": availableDays,
        "ranToday": plan["ranToday"],
        "feasible": plan["shortfallKm"] == 0,
        "scenarios": scenarios,
        "planRows": planRows,
        "recordRows": recordRows,
        "creditedDays": len(creditedKmByDate),
        "lastCreditedDate": (
            max(creditedKmByDate).isoformat() if creditedKmByDate else "—"
        ),
        "planMessage": planMessage,
    }


# 网络请求会等待服务器响应。工作线程只传递数据，所有窗口操作留给主线程。
def querySchool(messages, session, username, password):
    # 请主线程弹出短信输入框，并把用户填写的验证码交回登录流程。
    def requestCode(challenge):
        reply = Queue()
        messages.put(("sms", reply))
        return reply.get()

    try:
        if session is None:
            session = network.login(username, password, requestCode, trustDevice=False)
            password = None
        term, records = network.fetchCurrentRuns(session)
        messages.put(("done", (session, term, records)))
    except SportsSessionExpired:
        messages.put(("expired", "登录已过期，请在连接设置中重新登录。"))
    except CasGuideRequired:
        messages.put(("error", "请先在浏览器中完成学校首次登录引导。"))
    except CasLoginError as error:
        if "短信" in str(error):
            messages.put(("error", "短信验证未完成，请重新登录并核对验证码。"))
        else:
            messages.put(("error", "学校认证失败，请检查学号、密码或认证页面。"))
    except (CasError, OSError):
        messages.put(("error", "连接学校失败，请检查网络后重试。"))
    except SportsError:
        messages.put(("error", "体育平台查询失败，请检查网络或稍后重试。"))
    except ValueError:
        messages.put(("error", "学期或记录数据不完整，请稍后刷新。"))
    except Exception:
        # 服务器错误可能包含个人信息，窗口只显示操作提示。
        messages.put(("error", "处理查询结果时发生异常。"))


class CampusRunApp:
    # 准备窗口需要的数据和控件，等界面就绪后再尝试恢复登录。
    def __init__(self, window, today=None):
        self.window = window
        self.today = today
        self.csvPath = DEFAULT_CSV
        self.session = None
        self.rememberLogin = tk.BooleanVar(window, value=False)
        self.onlineRecords = None
        self.updatedAt = None
        self.keepSession = False
        self.unreadableSession = False
        self.busy = False
        self.sourceName = tk.StringVar(window, value="本地 CSV")
        self.connectionText = tk.StringVar(window, value="正在使用本地 CSV")
        self.planRows = []
        self.lastResult = None
        self.targetText = tk.StringVar(window, value="96")
        self.deadlineText = tk.StringVar(
            window, value=(self.currentDate() + timedelta(days=30)).isoformat()
        )
        self.dailyText = tk.StringVar(window, value=str(analysis.MAX_RUN_KM))
        self.paceText = tk.StringVar(window, value="6.5")
        self.restChoices = [tk.BooleanVar(window) for _ in WEEKDAYS]
        self.sourceText = tk.StringVar(window, value=self.csvPath.name)
        self.statusText = tk.StringVar(window)
        self.planText = tk.StringVar(window)
        self.recordText = tk.StringVar(window)
        self.planDialog = None

        window.title("CampusRun · 校园乐跑")
        configure_styles(window)
        self.scale = max(1, window.winfo_fpixels("1i") / 96)
        # 跟原项目一样按显示缩放设置窗口尺寸，较小屏幕则限制在可用范围内。
        width = min(round(1180 * self.scale), window.winfo_screenwidth() - 40)
        height = min(round(860 * self.scale), window.winfo_screenheight() - 92)
        window.geometry(f"{width}x{height}")
        window.minsize(
            min(width, round(900 * self.scale)), min(height, round(620 * self.scale))
        )
        ttk.Style(window).configure("Treeview", rowheight=round(26 * self.scale))
        self.buildWindow()
        self.restoreSettings()
        window.bind_all("<MouseWheel>", self.scrollPage, add="+")
        window.after_idle(self.restoreLogin)

    # 启动时先还原上次的成绩，再联网核对，等待期间也能查看和调整计划。
    def restoreLogin(self):
        try:
            saved, cache = session_store.loadSavedData()
        except (OSError, ValueError, TypeError, OverflowError):
            self.unreadableSession = True
            self.calculate()
            self.connectionText.set("无法读取保存的登录信息，请重新登录或清除会话。")
            self.localButton.configure(text="清除会话并使用本地文件")
            return
        if cache is not None:
            termName, self.updatedAt, self.onlineRecords = cache
            self.sourceName.set("成绩缓存")
            self.sourceText.set(termName)
        self.calculate()
        if saved is not None:
            self.session = saved
            self.keepSession = True
            self.localButton.configure(text="退出登录并使用本地文件")
            self.startQuery(saved)

    # 统一提供计算计划用的日期，测试时可以指定某一天。
    def currentDate(self):
        return self.today if self.today is not None else datetime.now(SCHOOL_TIME).date()

    # 搭建主窗口，把左侧导航和右侧的三个页面连接起来。
    def buildWindow(self):
        self.window.columnconfigure(1, weight=1)
        self.window.rowconfigure(0, weight=1)
        sidebar = tk.Frame(
            self.window, bg=PALETTE["sidebar"], width=round(178 * self.scale)
        )
        sidebar.grid(row=0, column=0, sticky="ns")
        sidebar.grid_propagate(False)
        brand = tk.Frame(sidebar, bg=PALETTE["sidebar"])
        brand.pack(fill="x", padx=20, pady=(23, 17))
        wordmark = tk.Frame(brand, bg=PALETTE["sidebar"])
        wordmark.pack(fill="x")
        tk.Label(
            wordmark,
            text="CampusRun",
            font=(font("h1")[0], 15, "bold"),
            fg=CARD,
            bg=PALETTE["sidebar"],
        ).pack(side="left")
        tk.Label(
            wordmark, text="●", font=font("tiny"), fg=ACCENT, bg=PALETTE["sidebar"]
        ).pack(side="left", padx=5)
        tk.Label(
            brand,
            text="东北大学 · 校园乐跑",
            fg=PALETTE["sidebar_text"],
            bg=PALETTE["sidebar"],
            font=font("small"),
        ).pack(anchor="w", pady=(4, 0))

        # 复用原工程的侧栏组件，切换页面时只更新显示，不重新读取 CSV。
        self.navItems = {}
        for name, label in (
            ("dashboard", "概览"),
            ("records", "跑步记录"),
            ("source", "连接设置"),
        ):
            item = NavItem(sidebar, name, label, self.showPage)
            item.pack(fill="x", pady=1)
            self.navItems[name] = item
        footer = tk.Frame(sidebar, bg=PALETTE["sidebar"])
        footer.pack(side="bottom", fill="x", padx=18, pady=18)
        hline(footer, bg=PALETTE["sidebar_active"])
        self.sideLabel(footer, "数据状态", PALETTE["sidebar_muted"]).pack(
            anchor="w", pady=(8, 3)
        )
        tk.Label(
            footer,
            textvariable=self.sourceName,
            bg=PALETTE["sidebar"],
            fg="#93C5FD",
            font=font("small"),
        ).pack(anchor="w")
        tk.Label(
            footer,
            textvariable=self.sourceText,
            fg=PALETTE["sidebar_text"],
            bg=PALETTE["sidebar"],
            font=font("tiny"),
            justify="left",
            wraplength=round(162 * self.scale),
        ).pack(anchor="w", pady=(2, 8))
        self.sideLabel(footer, "校园乐跑 · 只读工具", PALETTE["sidebar_muted"]).pack(
            anchor="w"
        )

        self.content = tk.Frame(self.window, bg=BG)
        self.content.grid(row=0, column=1, sticky="nsew")
        self.content.columnconfigure(0, weight=1)
        self.content.rowconfigure(0, weight=1)
        self.pages = {
            "dashboard": self.buildDashboard(self.content),
            "records": self.buildRecords(self.content),
            "source": self.buildSource(self.content),
        }
        for page in self.pages.values():
            page.grid(row=0, column=0, sticky="nsew")
        self.showPage("dashboard")

    # 创建与深色侧栏配色一致的文字标签。
    def sideLabel(self, parent, text, color):
        return tk.Label(
            parent, text=text, fg=color, bg=PALETTE["sidebar"], font=font("small")
        )

    # 将指定页面切到最前面，并高亮对应的导航项。
    def showPage(self, name):
        self.currentPage = name
        self.pages[name].tkraise()
        for key, item in self.navItems.items():
            item.set_active(key == name)

    # 让鼠标滚轮只滚动指针所在的区域，避免表格和页面一起滚动。
    def scrollPage(self, event):
        widget = event.widget
        while widget is not None:
            if isinstance(widget, ttk.Treeview):
                return None
            if isinstance(widget, ScrollFrame):
                widget.canvas.yview_scroll(-int(event.delta / 120), "units")
                return "break"
            widget = getattr(widget, "master", None)
        return None

    # 搭建概览页，集中显示跑步进度、完成日期和逐日计划。
    def buildDashboard(self, parent):
        scroll = ScrollFrame(parent, bg=BG)
        body = scroll.inner
        header = PageHeader(body, "概览")
        header.pack(fill="x", padx=24, pady=(20, 10))
        self.dashboardHeader = header
        ttk.Button(
            header, text="刷新数据", style="Accent.TButton", command=self.refreshData
        ).pack(side="right")
        self.statusPill = Pill(header, "正在读取数据", "muted")
        self.statusPill.pack(side="right", padx=(0, 8))

        banner = tk.Frame(
            body, bg=ACCENT_SOFT, highlightthickness=1, highlightbackground="#D6E4FF"
        )
        banner.pack(fill="x", padx=24, pady=(0, 10))
        tk.Label(
            banner,
            textvariable=self.connectionText,
            bg=ACCENT_SOFT,
            fg=ACCENT,
            font=font("small"),
        ).pack(side="left", padx=12, pady=7)
        ttk.Button(
            banner, text="连接设置", command=lambda: self.showPage("source")
        ).pack(side="right", padx=6, pady=3)

        stats = tk.Frame(body, bg=BG)
        stats.pack(fill="x", padx=20, pady=(0, 7))
        self.statCards = []
        for index, (title, color) in enumerate(
            (
                ("已完成里程", ACCENT),
                ("剩余里程", PALETTE["warn"]),
                ("每日摊平", SUCCESS),
                ("可跑天数", PALETTE["accent_dark"]),
            )
        ):
            stats.columnconfigure(index, weight=1, uniform="stats")
            card = StatCard(stats, title, accent=color)
            card.grid(row=0, column=index, sticky="nsew", padx=4)
            self.statCards.append(card)

        middle = tk.Frame(body, bg=BG)
        middle.pack(fill="x", padx=20, pady=4)
        middle.columnconfigure(0, weight=5, uniform="middle")
        middle.columnconfigure(1, weight=4, uniform="middle")
        progress = Card(middle, padding=16)
        progress.grid(row=0, column=0, sticky="nsew", padx=4)
        section_title(
            progress.body, "本学期进度", "按有效记录累计，每天最多计 1 次"
        ).pack(anchor="w")
        progressBody = tk.Frame(progress.body, bg=CARD)
        progressBody.pack(fill="x", pady=(8, 0))
        self.ring = ProgressRing(progressBody, size=round(118 * self.scale))
        self.ring.pack(side="left")
        progressInfo = tk.Frame(progressBody, bg=CARD)
        progressInfo.pack(side="left", fill="x", expand=True, padx=(10, 0))
        tk.Label(
            progressInfo, text="还需完成", bg=CARD, fg=MUTED, font=font("small")
        ).pack(anchor="w")
        self.remainLabel = tk.Label(
            progressInfo, text="—", bg=CARD, fg=TEXT, font=font("stat_small")
        )
        self.remainLabel.pack(anchor="w")
        tk.Label(
            progressInfo,
            textvariable=self.statusText,
            bg=CARD,
            fg=MUTED,
            font=font("small"),
            justify="left",
            wraplength=round(165 * self.scale),
        ).pack(anchor="w", pady=(5, 0))
        self.planMessageLabel = tk.Label(
            progress.body,
            bg=CARD,
            fg=SUCCESS,
            font=font("small"),
            anchor="w",
            justify="left",
        )
        self.planMessageLabel.pack(fill="x", pady=(4, 0))
        self.planMessageLabel.bind(
            "<Configure>",
            lambda event: self.planMessageLabel.configure(wraplength=event.width),
        )

        settings = Card(middle, padding=16)
        settings.grid(row=0, column=1, sticky="nsew", padx=4)
        self.buildSettings(settings.body)

        scenarios = Card(body, padding=16)
        scenarios.pack(fill="x", padx=24, pady=(8, 4))
        section_title(
            scenarios.body, "每天跑多少，几天完成", "按剩余里程计算 · 每天最多计 1 次"
        ).pack(anchor="w")
        self.scenarioTable = self.createTable(
            scenarios.body,
            ("每天跑", "需要天数", "完成日期", "余量", "状态"),
            (85, 85, 110, 85, 70),
            height=4,
            showScroll=False,
        )
        custom = tk.Frame(
            scenarios.body,
            bg=CARD_ALT,
            highlightbackground=BORDER,
            highlightthickness=1,
        )
        custom.pack(fill="x", pady=(8, 0))
        customInput = tk.Frame(custom, bg=CARD_ALT)
        customInput.pack(fill="x", padx=9, pady=(3, 0))
        tk.Label(
            customInput,
            text="自定义：每天跑",
            bg=CARD_ALT,
            fg=MUTED,
            font=font("small"),
        ).pack(side="left", padx=(0, 5))
        dailyEntry = ttk.Entry(customInput, textvariable=self.dailyText, width=6)
        dailyEntry.pack(side="left", pady=5)
        dailyEntry.bind("<Return>", lambda _event: self.calculate())
        tk.Label(
            customInput, text="km", bg=CARD_ALT, fg=MUTED, font=font("small")
        ).pack(side="left", padx=5)
        ttk.Button(customInput, text="计算", command=self.calculate).pack(
            side="left", padx=5
        )
        tk.Label(
            custom, textvariable=self.planText, bg=CARD_ALT, fg=TEXT, font=font("small")
        ).pack(anchor="w", padx=9, pady=(3, 8))

        preview = Card(body, padding=16)
        preview.pack(fill="x", padx=24, pady=(8, 20))
        previewHeader = tk.Frame(preview.body, bg=CARD)
        previewHeader.pack(fill="x")
        section_title(previewHeader, "逐日计划", "按所选档位分配里程").pack(side="left")
        self.openPlanButton = ttk.Button(
            previewHeader, text="查看完整计划", command=self.openPlan, state="disabled"
        )
        self.openPlanButton.pack(side="right")
        self.planTable = self.createTable(
            preview.body,
            ("日期", "星期", "里程（km）", "用时（分钟）"),
            (115, 75, 90, 110),
            height=3,
            showScroll=False,
        )
        return scroll

    # 创建目标里程、截止日期、配速和休息日等输入控件。
    def buildSettings(self, parent):
        section_title(parent, "目标与截止", "修改后点击应用设置").pack(
            anchor="w", pady=(0, 8)
        )
        fields = tk.Frame(parent, bg=CARD)
        fields.pack(fill="x")
        for index in range(2):
            fields.columnconfigure(index, weight=1)
        for index, (label, variable) in enumerate(
            (
                ("目标里程（km）", self.targetText),
                ("截止日期", self.deadlineText),
                ("估算配速（分钟/km）", self.paceText),
            )
        ):
            box = tk.Frame(fields, bg=CARD)
            box.grid(
                row=index // 2, column=index % 2, sticky="ew", padx=(0, 6), pady=(0, 6)
            )
            tk.Label(box, text=label, bg=CARD, fg=MUTED, font=font("small")).pack(
                anchor="w"
            )
            if index == 0:
                entry = ttk.Spinbox(
                    box, from_=1, to=9999, increment=1, textvariable=variable, width=11
                )
            elif index == 2:
                entry = ttk.Spinbox(
                    box, from_=1, to=60, increment=0.1, textvariable=variable, width=11
                )
            else:
                entry = ttk.Entry(box, textvariable=variable, width=11)
            entry.pack(fill="x", pady=(2, 0))
            entry.bind("<Return>", lambda _event: self.calculate())

        tk.Label(parent, text="每周休息", bg=CARD, fg=MUTED, font=font("small")).pack(
            anchor="w"
        )
        restBar = tk.Frame(parent, bg=CARD)
        restBar.pack(anchor="w")
        for index, day in enumerate(WEEKDAYS):
            ttk.Checkbutton(
                restBar,
                text=day[-1],
                variable=self.restChoices[index],
                style="Rest.TCheckbutton",
            ).grid(row=index // 4, column=index % 4, sticky="w", padx=(0, 6))
        ttk.Button(parent, text="应用设置", command=self.applySettings).pack(
            anchor="e", pady=(4, 0)
        )

    # 搭建跑步记录页，方便对照原始记录和实际计分结果。
    def buildRecords(self, parent):
        page = tk.Frame(parent, bg=BG)
        header = PageHeader(page, "跑步记录", "按时间倒序显示 · 每天只计最早的有效成绩")
        header.pack(fill="x", padx=24, pady=(20, 10))
        ttk.Button(
            header, text="导出 CSV", style="Accent.TButton", command=self.exportRecords
        ).pack(side="right")
        ttk.Button(header, text="刷新", command=self.refreshData).pack(
            side="right", padx=(0, 8)
        )

        summary = Card(page, padding=13)
        summary.pack(fill="x", padx=24, pady=(0, 10))
        self.recordSummary = []
        for index, name in enumerate(
            ("有效次数", "累计里程", "最近一次计入", "数据来源")
        ):
            summary.body.columnconfigure(index, weight=1, uniform="record")
            box = tk.Frame(summary.body, bg=CARD)
            box.grid(row=0, column=index, sticky="nsew", padx=3)
            tk.Label(
                box, text=name, bg=CARD, fg=MUTED, font=font("small"), anchor="w"
            ).pack(fill="x")
            value = tk.Label(
                box, text="—", bg=CARD, fg=TEXT, font=font("h2"), anchor="w"
            )
            value.pack(fill="x", pady=(3, 0))
            self.recordSummary.append(value)

        tableCard = Card(page, padding=8)
        tableCard.pack(fill="both", expand=True, padx=24, pady=(0, 18))
        tk.Label(
            tableCard.body,
            textvariable=self.recordText,
            bg=CARD,
            fg=MUTED,
            font=font("small"),
            anchor="w",
        ).pack(side="bottom", fill="x", padx=6, pady=7)
        self.recordTable = self.createTable(
            tableCard.body,
            ("开始时间", "原始里程（km）", "原始有效标记"),
            (155, 130, 90),
            expand=True,
        )
        return page

    # 搭建连接设置页，让用户选择登录学校平台或读取本地文件。
    def buildSource(self, parent):
        page = tk.Frame(parent, bg=BG)
        PageHeader(page, "连接设置", "选择学校平台或本地 CSV，两种来源单独计算。").pack(
            fill="x", padx=24, pady=(20, 10)
        )
        school = Card(page, padding=18)
        school.pack(fill="x", padx=24, pady=(0, 14))
        section_title(
            school.body, "东北大学统一身份认证", "只读取当前学期成绩，不保存密码。"
        ).pack(anchor="w")
        fields = tk.Frame(school.body, bg=CARD)
        fields.pack(fill="x", pady=14)
        self.studentEntry = ttk.Entry(fields, width=16)
        self.passwordEntry = ttk.Entry(fields, width=18, show="●")
        for label, entry in (("学号", self.studentEntry), ("密码", self.passwordEntry)):
            tk.Label(fields, text=label, bg=CARD, fg=MUTED, font=font("small")).pack(
                side="left"
            )
            entry.pack(side="left", padx=(6, 14))
        self.passwordEntry.bind("<Return>", lambda event: self.startLogin())
        self.loginButton = ttk.Button(
            fields, text="登录并读取", style="Accent.TButton", command=self.startLogin
        )
        self.loginButton.pack(side="left")
        self.rememberBox = ttk.Checkbutton(
            school.body,
            variable=self.rememberLogin,
            text="记住本次登录",
            style="Remember.TCheckbutton",
        )
        self.rememberBox.pack(anchor="w")
        tk.Label(
            school.body,
            text="Windows 加密保存会话和上次成绩，下次启动时自动连接。",
            bg=CARD,
            fg=MUTED,
            font=font("small"),
        ).pack(anchor="w", padx=(round(22 * self.scale), 0), pady=(2, 8))
        tk.Label(
            school.body,
            textvariable=self.connectionText,
            bg=CARD,
            fg=ACCENT,
            font=font("small"),
        ).pack(anchor="w")
        card = Card(page, padding=18)
        card.pack(fill="x", padx=24)
        section_title(
            card.body, "本地跑步记录", "选择包含开始时间、里程和有效状态的 CSV 文件。"
        ).pack(anchor="w")
        self.csvLabel = tk.Label(
            card.body,
            text=self.csvPath.name,
            bg=CARD,
            fg=MUTED,
            font=font("small"),
            anchor="w",
        )
        self.csvLabel.pack(fill="x", pady=(10, 8))
        self.csvButton = ttk.Button(card.body, text="选择 CSV…", command=self.selectCsv)
        self.csvButton.pack(side="left")
        self.localButton = ttk.Button(
            card.body, text="使用本地文件", command=self.useLocal
        )
        self.localButton.pack(side="left", padx=8)
        tk.Label(
            page, textvariable=self.statusText, bg=BG, fg=MUTED, font=font("small")
        ).pack(anchor="w", padx=24, pady=9)
        return page

    # 按指定的列名和宽度创建表格，供不同页面复用。
    def createTable(
        self, parent, headings, widths, height=8, expand=False, showScroll=True
    ):
        box = tk.Frame(parent, bg=CARD)
        box.pack(fill="both" if expand else "x", expand=expand, pady=(7, 0))
        box.columnconfigure(0, weight=1)
        box.rowconfigure(0, weight=1)
        table = ttk.Treeview(
            box, columns=tuple(range(len(headings))), show="headings", height=height
        )
        for index, (heading, width) in enumerate(zip(headings, widths)):
            table.heading(index, text=heading, anchor="w")
            table.column(
                index,
                width=round(width * self.scale),
                minwidth=54,
                anchor="w",
                stretch=True,
            )
        table.grid(row=0, column=0, sticky="nsew")
        if showScroll:
            scroll = ttk.Scrollbar(box, orient="vertical", command=table.yview)
            table.configure(yscrollcommand=scroll.set)
            scroll.grid(row=0, column=1, sticky="ns")
        table.tag_configure("alternate", background=CARD_ALT)
        return table

    # 用新数据替换表格中的旧行，避免刷新后重复显示。
    def replaceRows(self, table, rows):
        items = table.get_children()
        if items:
            table.delete(*items)
        for index, row in enumerate(rows):
            table.insert(
                "", "end", values=row, tags=("alternate",) if index % 2 else ()
            )

    # 检查学号和密码是否填齐，再启动一次新的登录查询。
    def startLogin(self):
        if self.busy:
            return
        username = self.studentEntry.get().strip()
        password = self.passwordEntry.get()
        if not username or not password:
            self.connectionText.set("请填写学号和密码。")
            return
        self.passwordEntry.delete(0, tk.END)
        self.startQuery(None, username, password)

    # 刷新复用本次登录，修改计划设置时只重新计算，不重复请求学校平台。
    def refreshData(self):
        if self.busy:
            return
        if self.session is None and self.onlineRecords is not None:
            self.showPage("source")
            return
        if self.session is None:
            self.calculate()
        else:
            self.startQuery(self.session)

    # 查询期间暂时禁用登录和切换数据来源的控件，防止重复操作。
    def setBusy(self, busy):
        self.busy = busy
        for widget in (
            self.loginButton,
            self.csvButton,
            self.localButton,
            self.studentEntry,
            self.passwordEntry,
            self.rememberBox,
        ):
            widget.configure(state="disabled" if busy else "normal")

    # 启动工作线程查询学校成绩，并安排主线程接收查询结果。
    def startQuery(self, session, username=None, password=None):
        self.newLogin = session is None
        self.setBusy(True)
        message = "正在查询本学期成绩…"
        if self.updatedAt:
            message += f" 上次更新 {self.updatedAt}"
        self.connectionText.set(message)
        self.recordText.set(self.connectionText.get())
        self.messages = Queue()
        worker = Thread(
            target=querySchool,
            args=(self.messages, session, username, password),
            daemon=True,
        )
        worker.start()
        self.window.after(100, self.checkQuery)

    # 仅在请求期间检查消息，让窗口等待验证码或网络时仍能响应操作。
    def checkQuery(self):
        try:
            kind, data = self.messages.get_nowait()
        except Empty:
            self.window.after(100, self.checkQuery)
            return
        if kind == "sms":
            code = simpledialog.askstring(
                "短信验证", "请输入学校发送的短信验证码", parent=self.window
            )
            data.put(code or "")
            self.window.after(100, self.checkQuery)
            return

        self.setBusy(False)
        if kind == "expired":
            # 只有服务端明确报告过期时才移除原会话，临时断网不会导致退出。
            if not self.newLogin:
                data += self.forgetLogin()
                self.session = None
                self.keepSession = False
                if self.onlineRecords is not None:
                    self.sourceName.set("成绩缓存")
                    self.calculate()
                    data += f" 上次更新 {self.updatedAt}"
                self.showPage("source")
            self.connectionText.set(data)
            self.recordText.set(data)
            return
        if kind == "error":
            if self.onlineRecords is not None:
                self.sourceName.set("成绩缓存")
                self.calculate()
                data += f" 上次成绩 · {self.updatedAt}"
            else:
                data += " 当前来源为本地 CSV。"
            self.connectionText.set(data)
            self.recordText.set(data)
            return

        # 收到完整结果后才切换来源，登录失败不会覆盖上一次的计划。
        warning = self.forgetLogin() if self.newLogin and not self.rememberLogin.get() else ""
        self.session, term, self.onlineRecords = data
        self.updatedAt = datetime.now().isoformat(" ", timespec="minutes")
        self.studentEntry.delete(0, tk.END)
        self.sourceName.set("学校平台")
        self.sourceText.set(term.get("term_name") or str(term["term_id"]))
        message = f"已读取 {len(self.onlineRecords)} 条记录 · 更新于 {self.updatedAt}"
        if self.newLogin:
            # 切换账号后不应在下次启动时自动进入旧账号。
            message += warning
            self.keepSession = self.rememberLogin.get()
            self.rememberLogin.set(False)
        # 只有用户选择记住登录后，才在每次完整查询成功时更新磁盘缓存。
        if self.keepSession:
            try:
                saved = session_store.saveSession(
                    self.session, self.sourceText.get(), self.onlineRecords, self.updatedAt,
                    refresh=not self.newLogin,
                )
                if not saved:
                    self.keepSession = False
                    message += " · 登录已变更，未覆盖缓存"
                elif self.newLogin:
                    self.unreadableSession = False
                    message += " · 已记住登录"
            except (OSError, ValueError, TypeError, OverflowError):
                message += " · 本次成绩未保存到本机"
        self.connectionText.set(message)
        self.localButton.configure(text="退出登录并使用本地文件")
        self.calculate()
        if self.currentPage == "source":
            self.showPage("dashboard")

    # 清除本窗口的会话和缓存，未记住登录的窗口不能删除其他窗口的成绩。
    def forgetLogin(self):
        try:
            if self.unreadableSession:
                session_store.clearSession(unreadableOnly=True)
                self.unreadableSession = False
            elif self.session is not None:
                session_store.clearSession(self.session)
        except (OSError, ValueError, TypeError, OverflowError):
            return " 保存的会话未能删除，下次启动仍可能自动连接。"
        return ""

    # 退出学校账号并用本地 CSV 重新计算计划。
    def useLocal(self):
        warning = self.forgetLogin()
        self.keepSession = False
        self.updatedAt = None
        self.rememberLogin.set(False)
        self.session = None
        self.onlineRecords = None
        self.sourceName.set("本地 CSV")
        self.sourceText.set(self.csvPath.name)
        self.csvLabel.configure(text=self.csvPath.name)
        self.localButton.configure(text="使用本地文件")
        self.connectionText.set("正在使用本地 CSV" + warning)
        self.calculate()

    # 让用户选择新的 CSV 文件，确认后切换到本地模式。
    def selectCsv(self):
        selected = filedialog.askopenfilename(
            parent=self.window,
            title="选择校园跑记录",
            initialdir=self.csvPath.parent,
            filetypes=(("CSV 文件", "*.csv"),),
        )
        if selected:
            self.csvPath = Path(selected)
            self.useLocal()

    # 根据当前数据来源导出原始记录，保留未计分的跑步数据。
    def exportRecords(self):
        if self.lastResult is None or self.busy:
            return
        filename = (
            self.csvPath.name if self.onlineRecords is None else "school_runs.csv"
        )
        destination = filedialog.asksaveasfilename(
            parent=self.window,
            title="导出当前 CSV",
            defaultextension=".csv",
            initialfile=filename,
            filetypes=(("CSV 文件", "*.csv"),),
        )
        if destination:
            try:
                if self.onlineRecords is None:
                    exported = exportRunRecords(self.csvPath, destination)
                else:
                    saveRunRecords(self.onlineRecords, destination)
                    exported = True
            except OSError:
                self.recordText.set("无法导出 CSV，请检查目标目录权限。")
                return
            if exported:
                self.recordText.set(f"已导出 {Path(destination).name}。")

    # 首次计算前恢复上次的计划，避免截止日期随着启动日期向后移动。
    def restoreSettings(self):
        try:
            saved = plan_settings.loadSettings()
        except (OSError, ValueError, KeyError, OverflowError):
            messagebox.showwarning("计划设置", "读取设置失败，本次使用默认值。", parent=self.window)
            return
        if saved is None:
            return
        targetKm, deadline, restWeekdays, dailyKm, pace = saved
        self.targetText.set(str(targetKm))
        self.deadlineText.set(deadline.isoformat())
        self.dailyText.set(str(dailyKm))
        self.paceText.set(str(pace))
        for index, choice in enumerate(self.restChoices):
            choice.set(index in restWeekdays)

    # 把输入框的文字转换成计算所需的数值和日期，并检查设置是否合理。
    def readSettings(self):
        restWeekdays = [
            index for index, choice in enumerate(self.restChoices) if choice.get()
        ]
        return plan_settings.parseSettings(
            self.targetText.get(), self.deadlineText.get(), restWeekdays,
            self.dailyText.get(), self.paceText.get()
        )

    # 只有点击应用设置才保存，临时试算和联网刷新不会覆盖上次的选择。
    def applySettings(self):
        try:
            targetKm, deadline, restWeekdays, dailyKm, pace = self.readSettings()
        except ValueError as error:
            self.clearResults(str(error))
            return
        try:
            plan_settings.saveSettings(targetKm, deadline, restWeekdays, dailyKm, pace)
        except OSError:
            messagebox.showwarning("计划设置", "无法保存设置，本次仍可计算。", parent=self.window)
        self.calculate()

    # 把当前成绩和用户设置交给规划函数，再将结果送到界面。
    def calculate(self):
        # 界面只读取输入和文件，再交给共用的分析函数；布局的变化无需改计入规则。
        try:
            targetKm, deadline, restWeekdays, dailyKm, pace = self.readSettings()
        except ValueError as error:
            self.clearResults(str(error))
            return
        try:
            # 空列表也可能是成功查询到的空学期，只有 None 才读取本地文件。
            records = (
                self.onlineRecords
                if self.onlineRecords is not None
                else loadRunRecords(self.csvPath)
            )
            result = buildPlanView(
                records,
                targetKm,
                deadline,
                restWeekdays,
                dailyKm,
                pace,
                self.currentDate(),
            )
        except RecordError as error:
            self.clearResults(str(error))
            return
        except FileNotFoundError:
            self.clearResults(f"找不到 {self.csvPath.name}，请选择记录文件。")
            return
        except OSError:
            self.clearResults(f"无法读取 {self.csvPath.name}，请检查文件权限。")
            return
        except (ValueError, KeyError, TypeError, OverflowError):
            self.clearResults("计划计算失败，请检查记录时间、里程和计划设置。")
            return
        self.showResults(result, targetKm, deadline)

    # 用同一份计算结果更新概览、跑步记录和逐日计划。
    def showResults(self, result, targetKm, deadline):
        self.lastResult = result
        today = self.currentDate()
        calendarDays = max(0, (deadline - today).days + 1)
        availableDays = result["availableDays"]
        averageKm = result["averageKm"]
        hints = (
            (f'{result["completedKm"]:g} km', f'{result["creditedDays"]} 次有效记录'),
            (f'{result["remainingKm"]:g} km', f"目标 {targetKm:g} km"),
            (
                f"{averageKm:.2f} km" if averageKm is not None else "—",
                f"按 {availableDays} 个可跑日摊平",
            ),
            (f"{availableDays} 天", f"截止 {deadline}"),
        )
        for card, (value, hint) in zip(self.statCards, hints):
            card.set(value, hint)

        self.dashboardHeader.set_subtitle(
            f"{today} · {WEEKDAYS[today.weekday()]} · 距截止 {calendarDays} 天 · 数据来源：{self.sourceName.get()}"
        )
        self.ring.set(result["progress"] / 100, f'{result["progress"]:.0f}%')
        self.remainLabel.configure(text=f'{result["remainingKm"]:g} km')
        self.statusText.set(
            "今天已有计入成绩，从明天开始排"
            if result["ranToday"]
            else "今天没有计入成绩"
        )
        feasible = result["feasible"]
        self.statusPill.set(
            (
                "目标已达成"
                if result["remainingKm"] == 0
                else "计划可行" if feasible else "时间不足"
            ),
            "success" if feasible else "warn",
        )
        _, fastestDays, fastestFinish = result["scenarios"][-1]
        if 0 < fastestDays <= availableDays:
            self.planMessageLabel.configure(
                text=f"最快 {fastestDays} 天 · {fastestFinish} 完成 · 余 {availableDays - fastestDays} 天"
            )
        else:
            self.planMessageLabel.configure(text=result["planMessage"])
        self.planText.set(result["planMessage"])
        self.planRows = result["planRows"]
        self.openPlanButton.configure(state="normal" if self.planRows else "disabled")
        scenarios = []
        for km, days, finish in result["scenarios"]:
            canFinish = 0 < days <= availableDays
            scenarios.append(
                (
                    km,
                    f"{days} 天",
                    finish if canFinish else "—",
                    f"余 {availableDays - days} 天" if canFinish else "—",
                    "可行" if canFinish else finish,
                )
            )
        self.replaceRows(self.scenarioTable, scenarios)
        self.replaceRows(self.planTable, self.planRows[:3])
        self.replaceRows(self.recordTable, result["recordRows"])
        for label, value in zip(
            self.recordSummary,
            (
                f'{result["creditedDays"]} 次',
                f'{result["completedKm"]:g} km',
                result["lastCreditedDate"],
                self.sourceName.get(),
            ),
        ):
            label.configure(text=value)
        self.recordText.set(
            f'原始记录 {len(result["recordRows"])} 条 · 实际计入 {result["creditedDays"]} 天'
        )
        self.refreshPlanDialog()

    # 输入或数据出错时清空旧结果，让用户知道需要修正什么。
    def clearResults(self, message):
        self.lastResult = None
        self.statusText.set(message)
        self.recordText.set(message)
        self.planText.set("")
        self.planRows = []
        self.openPlanButton.configure(state="disabled")
        self.statusPill.set("需要检查", "warn")
        self.ring.set(0, "—")
        self.remainLabel.configure(text="—")
        self.planMessageLabel.configure(text="")
        for card in self.statCards:
            card.set("—", "")
        for label in self.recordSummary:
            label.configure(text="—")
        for table in (self.scenarioTable, self.planTable, self.recordTable):
            self.replaceRows(table, [])
        self.refreshPlanDialog()

    # 打开完整的逐日计划，窗口已存在时直接将它移到前面。
    def openPlan(self):
        if self.planDialog is not None and self.planDialog.winfo_exists():
            self.planDialog.lift()
            return
        dialog = tk.Toplevel(self.window)
        self.planDialog = dialog
        dialog.title("CampusRun · 逐日计划")
        dialog.geometry(f"{round(590 * self.scale)}x{round(420 * self.scale)}")
        dialog.configure(bg=BG)
        dialog.transient(self.window)
        card = Card(dialog, padding=14)
        card.pack(fill="both", expand=True, padx=12, pady=12)
        header = tk.Frame(card.body, bg=CARD)
        header.pack(fill="x")
        section_title(header, "完整逐日计划").pack(side="left")
        self.copyButton = ttk.Button(
            header, text="复制计划", style="Accent.TButton", command=self.copyPlan
        )
        self.copyButton.pack(side="right")
        self.dialogTable = self.createTable(
            card.body,
            ("日期", "星期", "里程（km）", "用时（分钟）"),
            (125, 80, 100, 120),
            expand=True,
        )
        self.refreshPlanDialog()

    # 同步更新已打开的计划窗口，让它与概览中的结果一致。
    def refreshPlanDialog(self):
        if self.planDialog is not None and self.planDialog.winfo_exists():
            self.replaceRows(self.dialogTable, self.planRows)
            self.copyButton.configure(state="normal" if self.planRows else "disabled")

    # 把逐日计划按列复制到剪贴板，方便粘贴到电子表格。
    def copyPlan(self):
        if not self.planRows:
            return
        separator = chr(9)
        lines = [separator.join(("日期", "星期", "里程（km）", "用时（分钟）"))]
        lines.extend(separator.join(row) for row in self.planRows)
        self.window.clipboard_clear()
        self.window.clipboard_append(chr(10).join(lines))
        self.statusText.set(f"已复制 {len(self.planRows)} 天的计划。")


# 创建应用窗口并启动 Tkinter 事件循环，让界面响应用户操作。
def main():
    enable_dpi_awareness()
    window = tk.Tk()
    CampusRunApp(window)
    window.mainloop()


# 直接启动时才创建 Tk 窗口，测试可以先导入界面和计算函数。
if __name__ == "__main__":
    main()
