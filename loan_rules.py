"""示例贷款规则，金额单位为万元。平台只接受显式金额，缺口估算仅供离线使用。"""

MIN_LOAN = 10


def valid_principal(amount):
    return type(amount) is int and amount >= MIN_LOAN


def loan_for_gap(gap, credit=None):
    """模拟缺口融资。剩余额度不足最低金额时不借款。"""
    if gap <= 0 or (credit is not None and credit < MIN_LOAN):
        return 0
    amount = max(MIN_LOAN, gap)
    return amount if credit is None else min(amount, credit)


def loan_interest(principal, *, long=False):
    """同一期应付的同类本金先合计，再四舍五入到万元。"""
    return (principal * (10 if long else 5) + 50) // 100
