"""全局异常类型。"""


class BusinessError(Exception):
    """业务错误：页面结构不符、数据不合法等，不重试。"""


class LoginError(Exception):
    """登录失败（重试后仍未登录成功）。"""
