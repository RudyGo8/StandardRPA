"""全局异常类型。"""


class AppError(Exception):
    """应用异常基类。"""


class BusinessError(AppError):
    """业务错误：页面结构不符、数据不合法等，不重试。"""


class RecordNotFoundError(BusinessError):
    """索取记录中未找到目标标准（下单后等待记录超时）。"""


class NoDownloadableFileError(RecordNotFoundError):
    """已找到索取记录，但标准页数为 0 或下载文件暂不可用。"""


class LoginError(AppError):
    """登录失败（重试后仍未登录成功）。"""


class OutcomeUnknownError(AppError):
    """有副作用的远端操作结果未知：请求已发出，但无法确认是否执行成功。

    例如非幂等写请求在收到响应前网络中断/超时，或收到可重试的 5xx。
    调用方不得盲目重试，必须先核验远端结果或转入待人工核验状态。
    """
