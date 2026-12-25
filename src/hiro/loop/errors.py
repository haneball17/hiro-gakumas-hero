"""主循环 / 续跑共用的异常（不依赖 KAA，防空转等轻量模块也能 import）。"""


class ResumeBlocked(RuntimeError):
    """需要用户处理才能继续（例如培育在其他端末进行中）。停机报警，不重试。"""


class DriveTimeoutError(ResumeBlocked):
    """等待指定界面步骤超时，区别于必须保留现场的停机。"""


class HandBack(RuntimeError):
    """执行层（处理器里跑的考试循环等）放下手上的流程，交回主循环重新判页：不是程序出错，主循环不按异常计数停机。
    kind：同一类交回本局累计 limit 次就停机（一直交回 = 真卡住了）；category：写进 trace 的 recover 类别。
    12-04 千奈选拔①：考试里开着「所持スキルカード」一览，考试循环自己不认识，内层循环空转 13 分钟。"""

    def __init__(self, message: str, *, kind: str = "handback", limit: int = 10, category: str = "unhandled"):
        super().__init__(message)
        self.kind, self.limit, self.category = kind, limit, category
