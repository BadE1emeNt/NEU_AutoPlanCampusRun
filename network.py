from getpass import getpass

import analysis
import run_records
from neu.errors import CampusRunError

# 登录和只读查询由同目录的 neu 包提供，移动整个项目后仍能直接导入。
from neu.cas import CasLoginClient
from neu.sports import SportsClient


# 学校要求短信验证时，等待用户输入收到的验证码。
def getSmsCode(challenge):
    return input("SMS code: ").strip()


# 登录学校统一身份认证系统，获取体育平台会话。
def login(username=None, password=None, smsProvider=getSmsCode, trustDevice=True):
    # 命令行需要交互输入，窗口则直接传入表单内容。
    if username is None:
        username = input("Student ID: ").strip()
    if password is None:
        password = getpass("Password: ")
    loginClient = CasLoginClient()

    result = loginClient.login(
        username,
        password,
        sms_provider=smsProvider,
        trust_device=trustDevice,
    )

    return result.session


# 使用登录得到的会话，查询体育平台学期信息。
def getTerms(session):
    client = SportsClient(session)
    terms = client.get_term_list()

    return terms


# 根据平台的当前学期标记筛选，避免学期列表顺序变化时选错学期。
def getCurrentTerm(terms):
    for term in terms:
        # 平台可能返回数字 1 或字符串 "1"，统一转成字符串再判断。
        if str(term.get("status")) == "1":
            if not term.get("term_id"):
                raise ValueError("Current term ID is missing.")
            return term

    raise ValueError("Current term not found.")


# 把同一学期的记录收齐后再统计，避免同一天的两次跑步分在不同页时重复计分。
def getRunRecords(session, termId):
    client = SportsClient(session)
    records = []
    previousItems = None

    # 沿用原工程每页 10 条的规则，限制请求次数以防平台反复返回满页。
    for page in range(1, 101):
        pageData = client.get_records(str(termId), page)
        items = pageData.get("list")
        if not isinstance(items, list):
            raise ValueError(f"Missing record list on page {page}.")
        if items == previousItems:
            raise ValueError(f"Repeated record page: {page}.")

        # 网络数据和 CSV 使用相同格式，后面可以直接复用原来的计分规则。
        pageRecords = run_records.parseSportsPage(pageData)
        if len(pageRecords) != len(items):
            raise ValueError(f"Cannot read all records on page {page}.")
        records.extend(pageRecords)

        # 满页时还可能有下一页，最后一页也可能刚好为空。
        if len(items) < 10:
            return records
        previousItems = items

    raise ValueError("Too many pages to confirm the semester total.")


# 只在整学期查询成功后交给窗口，防止新学期的标题配上旧成绩。
def fetchCurrentRuns(session):
    term = getCurrentTerm(getTerms(session))
    records = getRunRecords(session, term["term_id"])
    return term, records


# 在终端登录学校平台，查询当前学期的记录并打印计分结果。
def main():
    session = login()
    print("Login successful.")

    terms = getTerms(session)
    currentTerm = getCurrentTerm(terms)
    print(f"Current term: {currentTerm.get('term_name')}")
    print(f"Term ID: {currentTerm['term_id']}")

    # 分开显示平台记录数和实际计分天数，方便核对同日多跑或无效成绩。
    records = getRunRecords(session, currentTerm["term_id"])
    creditedKmByDate = analysis.calculateCreditedKmByDate(records)
    print(f"Records: {len(records)}")
    print(f"Credited days: {len(creditedKmByDate)}")
    print(f"Completed: {sum(creditedKmByDate.values()):.2f} km")


if __name__ == "__main__":
    try:
        main()
    except (CampusRunError, ValueError) as error:
        # 查询不完整时直接提示原因，避免把部分成绩当成学期总里程。
        raise SystemExit(str(error))
