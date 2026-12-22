"""GUI 任务进程管理：QProcess 独立子进程、UTF-8 日志流、真实退出码与协作式停止。"""

from __future__ import annotations

import codecs
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from PySide6.QtCore import (
    QCoreApplication,
    QElapsedTimer,
    QObject,
    QProcess,
    QProcessEnvironment,
    QThread,
    QTimer,
    Signal,
)

from app.core.cancel import request_cancel
from app.scheduler.service import build_task_argv

_GUI_LINE_RE = re.compile(r"^(\d{2}:\d{2}:\d{2}) \[(信息|成功|警告|错误)\] (.*)$")
_FILE_LINE_RE = re.compile(
    r"^\d{4}-\d{2}-\d{2} (\d{2}:\d{2}:\d{2}) \[(\w+)\] [^:]+: (.*)$"
)
_FILE_LEVELS = {
    "DEBUG": "信息",
    "INFO": "信息",
    "WARNING": "警告",
    "ERROR": "错误",
    "CRITICAL": "错误",
}


@dataclass(frozen=True)
class LogEntry:
    time: str
    level: str
    message: str


def parse_log_line(line: str) -> LogEntry | None:
    """解析 GUI 子进程输出或日志文件行；无法识别时作为普通信息行保留。"""
    text = line.rstrip("\r\n")
    if not text.strip():
        return None
    gui_match = _GUI_LINE_RE.match(text)
    if gui_match:
        return LogEntry(gui_match.group(1), gui_match.group(2), gui_match.group(3))
    file_match = _FILE_LINE_RE.match(text)
    if file_match:
        stamp, raw_level, message = file_match.groups()
        level = _FILE_LEVELS.get(raw_level.upper(), "信息")
        # 去掉日志末尾的结构化上下文，界面只显示用户可读内容
        message = re.sub(
            r"\s\[(?:run_id|task_name|record_id|standard_no|event|stage|status|duration_ms|retry_count|error_type|error_code)=.*\]$",
            "",
            message,
        )
        if (
            level == "信息"
            and ("成功" in message or "完成" in message)
            and not any(word in message for word in ("失败", "异常", "取消", "未"))
        ):
            level = "成功"
        return LogEntry(stamp, level, message)
    return LogEntry("", "信息", text)


def exit_code_message(code: int) -> str:
    """把真实退出码转换为界面状态文案。"""
    if code == 0:
        return "执行完成"
    if code == 130:
        return "任务已停止"
    if code == 5:
        return "已有相同任务在运行"
    if code == 4:
        return "登录失败"
    if code == 3:
        return "配置错误"
    if code == 2:
        return "参数错误"
    if code == 1:
        return "执行结束，存在失败或待核验项"
    if code < 0:
        return "任务进程异常退出"
    return f"任务异常退出（退出码 {code}）"


def lock_is_held(state_dir: Path, task_name: str) -> bool:
    """通过现有 filelock 任务锁做非阻塞探测，判断任务进程是否仍在运行。"""
    from filelock import FileLock, Timeout

    lock_path = state_dir / f"{task_name}.lock"
    if not lock_path.exists():
        return False
    probe = FileLock(str(lock_path))
    try:
        probe.acquire(timeout=0)
    except Timeout:
        return True
    except OSError:
        return True
    else:
        probe.release()
        return False


def read_new_log_lines(path: Path, position: int) -> tuple[list[str], int]:
    """增量读取日志文件；文件被截断/轮转时从头读取。"""
    if not path.is_file():
        return [], 0
    size = path.stat().st_size
    if size < position:
        position = 0
    if size == position:
        return [], position
    with path.open("rb") as handle:
        handle.seek(position)
        data = handle.read()
    text = data.decode("utf-8", errors="replace")
    # 只消费完整行，末行不完整时留到下次（按字节位置回退）
    if not text.endswith("\n"):
        last_newline = text.rfind("\n")
        if last_newline < 0:
            return [], position
        consumed = text[: last_newline + 1]
        position += len(consumed.encode("utf-8"))
        return consumed.splitlines(), position
    return text.splitlines(), size


class TaskProcessManager(QObject):
    """管理单个 GUI 子进程；任务在独立进程中执行，GUI 主线程保持响应。"""

    log_received = Signal(str)
    task_started = Signal(str)
    task_finished = Signal(str, int, str)  # 任务名、退出码、状态说明

    def __init__(
        self,
        parent: QObject | None = None,
        *,
        command_builder: Callable[[str, dict[str, Any]], list[str]] | None = None,
        cancel_dir: Path | None = None,
        kill_tree: bool = True,
    ) -> None:
        super().__init__(parent)
        self._command_builder = command_builder or (
            lambda task_name, params: build_task_argv(task_name, params)
        )
        self._cancel_dir = cancel_dir
        self._kill_tree = kill_tree
        self._process: QProcess | None = None
        self._task_name = ""
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._buffer = ""
        self._finished_emitted = True
        self._stop_timer: QTimer | None = None
        self._kill_timer: QTimer | None = None

    @property
    def running_task(self) -> str:
        return self._task_name if self.is_running else ""

    @property
    def is_running(self) -> bool:
        return (
            self._process is not None
            and self._process.state() != QProcess.ProcessState.NotRunning
        )

    def start_task(self, task_name: str, params: dict[str, Any] | None = None) -> bool:
        """启动任务子进程；已有任务运行时拒绝重复启动。"""
        if self.is_running:
            return False
        argv = self._command_builder(task_name, dict(params or {}))
        if not argv:
            return False
        self._task_name = task_name
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._buffer = ""
        self._finished_emitted = False
        process = QProcess(self)
        self._process = process
        process.setProgram(argv[0])
        process.setArguments(argv[1:])
        env = QProcessEnvironment.systemEnvironment()
        env.insert("PYTHONUTF8", "1")
        env.insert("PYTHONIOENCODING", "utf-8")
        env.insert("PYTHONUNBUFFERED", "1")
        env.insert("STANDARD_RPA_GUI_CONSOLE", "1")
        process.setProcessEnvironment(env)
        from app.core.config import ROOT

        process.setWorkingDirectory(str(ROOT))
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        process.readyReadStandardOutput.connect(self._on_ready_read)
        process.finished.connect(self._on_finished)
        process.errorOccurred.connect(self._on_error)
        process.start()
        self.task_started.emit(task_name)
        return True

    def _on_ready_read(self) -> None:
        if self._process is None:
            return
        data = bytes(self._process.readAllStandardOutput())
        if not data:
            return
        self._buffer += self._decoder.decode(data, final=False)
        while "\n" in self._buffer:
            line, self._buffer = self._buffer.split("\n", 1)
            self.log_received.emit(line.rstrip("\r"))

    def _flush(self) -> None:
        self._buffer += self._decoder.decode(b"", final=True)
        if self._buffer:
            for line in self._buffer.splitlines():
                if line.strip():
                    self.log_received.emit(line)
        self._buffer = ""

    def _on_error(self, error: QProcess.ProcessError) -> None:
        if error == QProcess.ProcessError.FailedToStart:
            self._finalize(-1, "任务进程启动失败")

    def _on_finished(self, exit_code: int, exit_status: QProcess.ExitStatus) -> None:
        if exit_status == QProcess.ExitStatus.CrashExit and exit_code == 0:
            exit_code = -1
        self._finalize(exit_code, exit_code_message(exit_code))

    def _finalize(self, exit_code: int, message: str) -> None:
        if self._finished_emitted:
            return
        self._cancel_timers()
        self._on_ready_read()
        self._flush()
        self._finished_emitted = True
        task_name = self._task_name
        process = self._process
        self._process = None
        if process is not None:
            try:
                if process.state() != QProcess.ProcessState.NotRunning:
                    process.terminate()
            except Exception:
                pass
            process.deleteLater()
        self.task_finished.emit(task_name, int(exit_code), message)

    def stop_task(self, grace_ms: int = 5000, kill_after_ms: int = 3000) -> None:
        """协作式取消：先写取消标记，超时后终止进程，再超时终止进程树。"""
        if not self.is_running or self._process is None:
            return
        try:
            request_cancel(self._task_name, self._cancel_dir)
        except OSError:
            pass
        self._stop_timer = QTimer(self)
        self._stop_timer.setSingleShot(True)
        self._stop_timer.timeout.connect(self._terminate_if_running)
        self._stop_timer.start(max(0, grace_ms))
        self._kill_after_ms = kill_after_ms

    def _cancel_timers(self) -> None:
        for timer in (self._stop_timer, self._kill_timer):
            if timer is not None:
                timer.stop()
                timer.deleteLater()
        self._stop_timer = None
        self._kill_timer = None

    def _terminate_if_running(self) -> None:
        if not self.is_running or self._process is None:
            return
        self._process.terminate()
        self._kill_timer = QTimer(self)
        self._kill_timer.setSingleShot(True)
        self._kill_timer.timeout.connect(self._kill_tree_if_running)
        self._kill_timer.start(max(0, getattr(self, "_kill_after_ms", 3000)))

    def _kill_tree_if_running(self) -> None:
        if not self.is_running or self._process is None:
            return
        pid = int(self._process.processId() or 0)
        if sys.platform == "win32" and self._kill_tree and pid > 0:
            try:
                subprocess.run(
                    ["taskkill", "/PID", str(pid), "/T", "/F"],
                    capture_output=True,
                    timeout=10,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    check=False,
                )
                return
            except (OSError, subprocess.SubprocessError):
                pass
        self._process.kill()

    def stop_and_wait(self, timeout_ms: int = 8000) -> bool:
        """关闭窗口时使用：发起协作式取消并驱动事件循环等待，超时后终止进程树。"""
        if not self.is_running:
            return True
        self.stop_task(grace_ms=0, kill_after_ms=0)
        elapsed = QElapsedTimer()
        elapsed.start()
        while self.is_running and elapsed.elapsed() < timeout_ms:
            QCoreApplication.processEvents()
            QThread.msleep(30)
        if self.is_running and self._process is not None:
            self._kill_tree_if_running()
            deadline = QElapsedTimer()
            deadline.start()
            while self.is_running and deadline.elapsed() < 2000:
                QCoreApplication.processEvents()
                QThread.msleep(30)
        return not self.is_running
