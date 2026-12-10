"""Event-driven, one-shot external UE dependency analysis. No idle polling."""
import json
import os
from pathlib import Path
import tempfile

import PySide6
from PySide6 import QtCore

_LIVE_JOBS = set()  # Own cancelled children until their exit signal arrives.


def _path_key(path):
    return os.path.normcase(os.path.abspath(str(path)))


def validate_result(result, request):
    """Validate the returned context and Content-relative destinations without I/O."""
    if result.get("error"):
        raise RuntimeError(result["error"])
    if result.get("request") != request:
        raise RuntimeError("蓝图依赖结果与当前请求不匹配")
    plan = result.get("plan") or {}
    for field, key in (("source_content_root", "content_root"), ("target_root", "target_root")):
        if _path_key(plan.get(field) or "") != _path_key(request[key]):
            raise RuntimeError("蓝图依赖结果的工程目录不匹配")
    if not plan.get("dependency_resolved") or not plan.get("files"):
        raise RuntimeError("未完成蓝图依赖解析，已停止加载")
    seen = set()
    for entry in plan["files"]:
        relative = entry["relative"].replace("\\", "/")
        if (relative.startswith("/") or ":" in relative
                or any(part in ("..", ".", "") for part in relative.split("/"))
                or os.path.splitext(relative)[1].lower() not in
                (".uasset", ".umap", ".uexp", ".ubulk", ".uptnl")):
            raise RuntimeError("蓝图依赖清单含有不安全的相对路径")
        if relative.lower() in seen or not entry.get("source_signature"):
            raise RuntimeError("蓝图依赖清单重复或缺少源文件校验")
        seen.add(relative.lower())
        for field, root in (("source", "content_root"), ("target", "target_root")):
            if _path_key(entry[field]) != _path_key(os.path.join(request[root], relative)):
                raise RuntimeError("蓝图依赖清单的文件路径不匹配")
    return plan


class BlueprintDependencyJob(QtCore.QObject):
    finished = QtCore.Signal(object)
    failed = QtCore.Signal(str)

    def __init__(self, engine_dir, folder, content_root, target_root):
        super().__init__()
        self.engine_dir = Path(engine_dir)
        self.request = dict(folder=str(folder), content_root=str(content_root),
                            target_root=str(target_root),
                            # PySide may live on a share. Do not resolve/stat it
                            # on the UI thread; Python accepts the existing path.
                            qt_site=str(Path(PySide6.__file__).parent.parent))
        self.process = None
        self.job = None
        self.cancelled = False
        self.timer = QtCore.QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self._timeout)
        self._failure = ""

    def start(self):
        try:
            executable = self.engine_dir / "Binaries/Win64/UnrealEditor-Cmd.exe"
            if not executable.is_file():
                raise RuntimeError("找不到蓝图依赖后台程序")
            root = Path(tempfile.gettempdir()).resolve() / "AssetsManagerBlueprintDependencies"
            root.mkdir(parents=True, exist_ok=True)
            self.job = Path(tempfile.mkdtemp(prefix="job_", dir=str(root)))
            (self.job / "Content").mkdir()
            (self.job / "request.json").write_text(
                json.dumps(self.request, ensure_ascii=False), encoding="utf-8")
            project = self.job / "DependencyWorker.uproject"
            project.write_text(json.dumps({
                "FileVersion": 3, "EngineAssociation": "5.7",
                "DisableEnginePluginsByDefault": True,
                "Plugins": [{"Name": name, "Enabled": True} for name in
                            # Standard skeletal mesh / animation serializers.
                            ("PythonScriptPlugin", "CGToolsAssetBridge", "ChaosCloth", "ACLPlugin",
                             "ControlRig")],
            }), encoding="utf-8")
            process = QtCore.QProcess(self)
            self.process = process
            env = QtCore.QProcessEnvironment.systemEnvironment()
            env.insert("CGTOOLS_BLUEPRINT_DEPENDENCY_JOB", str(self.job))
            process.setProcessEnvironment(env)
            process.setProcessChannelMode(QtCore.QProcess.MergedChannels)
            process.setStandardOutputFile(str(self.job / "worker.log"))
            process.finished.connect(self._finished)
            process.errorOccurred.connect(self._error)
            process.started.connect(self._lower_priority)
            _LIVE_JOBS.add(self)
            script = Path(__file__).with_name("blueprint_dependency_worker.py")
            process.start(str(executable), [str(project), "-run=pythonscript",
                "-script=" + script.as_posix(), "-CGToolsDependencyWorker",
                "-unattended", "-NullRHI", "-NoSound", "-NoSplash", "-NoCrashDialog",
                "-nosourcecontrol", "-stdout", "-FullStdOutLogOutput"])
            self.timer.start(600000)
        except (OSError, RuntimeError) as exc:
            self.failed.emit(str(exc))

    def _lower_priority(self):
        # This PID belongs to this request, never the user's editor.
        if os.name == "nt" and self.process is not None:
            try:
                import ctypes
                from ctypes import wintypes
                kernel = ctypes.WinDLL("kernel32", use_last_error=True)
                kernel.OpenProcess.restype = wintypes.HANDLE
                kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
                kernel.SetPriorityClass.argtypes = [wintypes.HANDLE, wintypes.DWORD]
                kernel.CloseHandle.argtypes = [wintypes.HANDLE]
                handle = kernel.OpenProcess(0x0200, False, int(self.process.processId()))
                if handle:
                    try:
                        kernel.SetPriorityClass(handle, 0x4000)
                    finally:
                        kernel.CloseHandle(handle)
            except (OSError, AttributeError):
                pass

    def _error(self, error):
        if error == QtCore.QProcess.FailedToStart:
            self._failure = "蓝图依赖后台程序启动失败"
            self._finished(-1, QtCore.QProcess.CrashExit)

    def _timeout(self):
        self._failure = "蓝图依赖解析超时，请检查网络后重试"
        if self.process is not None:
            self.process.kill()

    def _finished(self, exit_code, exit_status):
        if self.process is None:
            return
        process, self.process = self.process, None
        self.timer.stop()
        process.deleteLater()
        _LIVE_JOBS.discard(self)
        try:
            if self.cancelled:
                return
            if self._failure or exit_code != 0 or exit_status != QtCore.QProcess.NormalExit:
                raise RuntimeError(self._failure or "蓝图依赖后台程序异常退出（{0}）".format(exit_code))
            result = json.loads((self.job / "result.json").read_text(encoding="utf-8"))
            plan = validate_result(result, self.request)
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            self.failed.emit("{0}\n诊断日志：{1}".format(exc, self.job / "worker.log"))
        else:
            self.finished.emit(plan)

    def cancel(self):
        self.cancelled = True
        self.timer.stop()
        if self.process is not None:
            self.process.kill()  # async: no waitForFinished on the UI thread
