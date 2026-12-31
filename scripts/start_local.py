#!/usr/bin/env python3
"""Start the local Personal Finance Tracker stack in the current terminal.

The folder watcher, Streamlit dashboard, and phone API run as child processes
of this launcher. They stay attached to the terminal: press Ctrl+C or close
the terminal window to stop all three. Works on Windows, Linux, and macOS and
uses only the Python standard library.
"""
from __future__ import annotations

import argparse
import ctypes
import ipaddress
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DATA_DIR = REPO_ROOT / "local_data"
DASHBOARD_PORT = 8501
DEFAULT_API_HOST = "0.0.0.0"
DEFAULT_API_PORT = 8502
READY_TIMEOUT_SECONDS = 20.0
SHUTDOWN_GRACE_SECONDS = 5.0
LOG_FILE_NAMES = {
    "Watcher": "watcher.log",
    "Dashboard": "dashboard.log",
    "Phone API": "api.log",
}
API_SERVICE_NAME = "personal-finance-tracker"
IS_WINDOWS = os.name == "nt"
IS_MACOS = sys.platform == "darwin"
IS_LINUX = sys.platform.startswith("linux")

_HTTP_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_cleaning_up = False
_job_warning_printed = False


class _ShutdownRequested(Exception):
    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


@dataclass
class Service:
    name: str
    process: subprocess.Popen
    log_path: Path


def _handle_signal(signum: int, _frame: object) -> None:
    if _cleaning_up:
        return
    raise _ShutdownRequested(signum)


def _install_signal_handlers() -> None:
    for name in ("SIGINT", "SIGTERM", "SIGHUP", "SIGBREAK"):
        sig = getattr(signal, name, None)
        if sig is None:
            continue
        try:
            signal.signal(sig, _handle_signal)
        except (OSError, ValueError):
            pass


def _stop_command() -> str:
    return r".\startup\stop-local.ps1" if IS_WINDOWS else "./startup/stop-local.sh"


def _missing_venv_message() -> str:
    if IS_WINDOWS:
        return r"Local environment not found. Run .\scripts\setup-local.ps1 first."
    return "Local environment not found. Run ./scripts/setup-local.sh first."


def _venv_python(repo_root: Path) -> Path:
    if IS_WINDOWS:
        return repo_root / ".venv-local" / "Scripts" / "python.exe"
    return repo_root / ".venv-local" / "bin" / "python"


def _utc_timestamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


# ---------------------------------------------------------------------------
# Process and port helpers
# ---------------------------------------------------------------------------


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    if IS_WINDOWS:
        try:
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
            kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
            kernel32.OpenProcess.restype = ctypes.c_void_p
            kernel32.GetExitCodeProcess.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_uint32),
            ]
            kernel32.GetExitCodeProcess.restype = ctypes.c_int
            kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
            kernel32.CloseHandle.restype = ctypes.c_int
            handle = kernel32.OpenProcess(0x1000, 0, int(pid))  # PROCESS_QUERY_LIMITED_INFORMATION
            if not handle:
                return False
            try:
                code = ctypes.c_uint32()
                if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                    return False
                return code.value == 259  # STILL_ACTIVE
            finally:
                kernel32.CloseHandle(handle)
        except Exception:
            return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def _read_process_file(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _running_stack_pids(path: Path) -> list[int]:
    """Return live PIDs recorded in the process file, removing a stale file."""
    if not path.exists():
        return []
    data = _read_process_file(path)
    pids: list[int] = []
    for key in ("supervisor_pid", "watcher_pid", "dashboard_pid", "api_pid"):
        value = data.get(key)
        if isinstance(value, int) and value > 0 and value not in pids and _pid_alive(value):
            pids.append(value)
    if not pids:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass
    return pids


def _write_process_file(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, indent=2) + "\n"
    temp = path.with_name(f".{path.name}.{os.urandom(4).hex()}.tmp")
    try:
        temp.write_text(text, encoding="utf-8")
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def _remove_process_file(path: Path, own_pids: set[int] | None = None) -> None:
    if own_pids is not None:
        data = _read_process_file(path)
        recorded = {
            data.get(key)
            for key in ("supervisor_pid", "watcher_pid", "dashboard_pid", "api_pid")
            if isinstance(data.get(key), int)
        }
        if recorded and recorded.isdisjoint(own_pids):
            return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


def _port_in_use(host: str, port: int) -> bool:
    probe_host = host
    if host in ("", "0.0.0.0"):
        probe_host = "127.0.0.1"
    elif host == "::":
        probe_host = "::1"
    if probe_host:
        try:
            with socket.create_connection((probe_host, port), timeout=0.3):
                return True
        except OSError:
            pass
    try:
        infos = socket.getaddrinfo(
            host or None,
            port,
            type=socket.SOCK_STREAM,
            flags=socket.AI_PASSIVE,
        )
    except OSError:
        return True
    for family, socktype, proto, _canonname, sockaddr in infos:
        try:
            sock = socket.socket(family, socktype, proto)
        except OSError:
            continue
        try:
            if IS_WINDOWS and hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
            elif not IS_WINDOWS and hasattr(socket, "SO_REUSEADDR"):
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(sockaddr)
            return False
        except OSError:
            return True
        finally:
            sock.close()
    return False


def _port_owners(port: int) -> list[str]:
    owners: list[str] = []
    if IS_WINDOWS:
        try:
            result = subprocess.run(
                ["netstat", "-ano"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            pids: list[str] = []
            for line in result.stdout.splitlines():
                parts = line.split()
                if (
                    len(parts) >= 5
                    and parts[0].upper() == "TCP"
                    and parts[3].upper() == "LISTENING"
                    and parts[1].endswith(f":{port}")
                    and parts[4].isdigit()
                    and parts[4] not in pids
                ):
                    pids.append(parts[4])
            for pid in pids:
                label = f"PID {pid}"
                try:
                    listing = subprocess.run(
                        ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                        capture_output=True,
                        text=True,
                        timeout=5,
                        check=False,
                    )
                    first_line = listing.stdout.strip().splitlines()[0] if listing.stdout.strip() else ""
                    if first_line.startswith('"'):
                        process_name = first_line.split('"')[1]
                        if process_name:
                            label = f"{process_name} (PID {pid})"
                except (OSError, subprocess.SubprocessError, IndexError):
                    pass
                owners.append(label)
        except (OSError, subprocess.SubprocessError):
            pass
        return owners

    lsof = shutil.which("lsof")
    if lsof:
        try:
            result = subprocess.run(
                [lsof, "-nP", f"-iTCP:{port}", "-sTCP:LISTEN"],
                capture_output=True,
                text=True,
                timeout=5,
                check=False,
            )
            for line in result.stdout.splitlines()[1:]:
                parts = line.split()
                if len(parts) >= 2:
                    entry = f"{parts[0]} (PID {parts[1]})"
                    if entry not in owners:
                        owners.append(entry)
        except (OSError, subprocess.SubprocessError):
            pass
    return owners


def _port_busy_message(purpose: str, port: int) -> str:
    owners = _port_owners(port)
    owner_text = f" by {', '.join(owners)}" if owners else ""
    return (
        f"{purpose} port {port} is already in use{owner_text}. Stop the process using it "
        f"(run {_stop_command()} to stop this project's stack) and try again."
    )


# ---------------------------------------------------------------------------
# Windows Job Object (best effort)
# ---------------------------------------------------------------------------


def _create_windows_job() -> int | None:
    """Create a Job Object that kills attached processes when its handle closes."""
    if not IS_WINDOWS:
        return None
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.SetInformationJobObject.argtypes = [
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_void_p,
            ctypes.c_uint32,
        ]
        kernel32.SetInformationJobObject.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int

        class BasicLimits(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", ctypes.c_int64),
                ("PerJobUserTimeLimit", ctypes.c_int64),
                ("LimitFlags", ctypes.c_uint32),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", ctypes.c_uint32),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", ctypes.c_uint32),
                ("SchedulingClass", ctypes.c_uint32),
            ]

        class IoCounters(ctypes.Structure):
            _fields_ = [
                (name, ctypes.c_uint64)
                for name in (
                    "ReadOperationCount",
                    "WriteOperationCount",
                    "OtherOperationCount",
                    "ReadTransferCount",
                    "WriteTransferCount",
                    "OtherTransferCount",
                )
            ]

        class ExtendedLimits(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", BasicLimits),
                ("IoInfo", IoCounters),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryUsed", ctypes.c_size_t),
                ("PeakJobMemoryUsed", ctypes.c_size_t),
            ]

        handle = kernel32.CreateJobObjectW(None, None)
        if not handle:
            return None
        info = ExtendedLimits()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(
            handle,
            9,  # JobObjectExtendedLimitInformation
            ctypes.cast(ctypes.byref(info), ctypes.c_void_p),
            ctypes.sizeof(info),
        ):
            kernel32.CloseHandle(handle)
            return None
        return int(handle)
    except Exception:
        return None


def _close_windows_job(handle: int | None) -> None:
    if not IS_WINDOWS or not handle:
        return
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        kernel32.CloseHandle(handle)
    except Exception:
        pass


def _attach_current_process_to_job(job_handle: int | None) -> bool:
    """Put the supervisor itself in the job so future descendants inherit it.

    Assigning the supervisor once is more reliable than chasing interpreter
    child processes after startup: Windows only adds processes created after
    their parent joins the job, and nested-job rules can reject later direct
    assignments of existing grandchildren.
    """
    if not IS_WINDOWS or not job_handle:
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.GetCurrentProcess.argtypes = []
        kernel32.GetCurrentProcess.restype = ctypes.c_void_p
        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.AssignProcessToJobObject.restype = ctypes.c_int
        return bool(
            kernel32.AssignProcessToJobObject(job_handle, kernel32.GetCurrentProcess())
        )
    except Exception:
        return False


def _pid_in_job(job_handle: int | None, pid: int) -> bool:
    if not IS_WINDOWS or not job_handle:
        return False
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.IsProcessInJob.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_int),
        ]
        kernel32.IsProcessInJob.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        process_handle = kernel32.OpenProcess(0x1000, 0, int(pid))  # query limited info
        if not process_handle:
            return False
        try:
            in_job = ctypes.c_int(0)
            ok = kernel32.IsProcessInJob(process_handle, job_handle, ctypes.byref(in_job))
            return bool(ok) and bool(in_job.value)
        finally:
            kernel32.CloseHandle(process_handle)
    except Exception:
        return False


def _windows_descendant_pids(root_pids: set[int]) -> list[int]:
    """Return root PIDs and descendants ordered deepest-first."""
    if not IS_WINDOWS or not root_pids:
        return sorted(root_pids)
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

        class ProcessEntry(ctypes.Structure):
            _fields_ = [
                ("dwSize", ctypes.c_uint32),
                ("cntUsage", ctypes.c_uint32),
                ("th32ProcessID", ctypes.c_uint32),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", ctypes.c_uint32),
                ("cntThreads", ctypes.c_uint32),
                ("th32ParentProcessID", ctypes.c_uint32),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", ctypes.c_uint32),
                ("szExeFile", ctypes.c_wchar * 260),
            ]

        kernel32.CreateToolhelp32Snapshot.argtypes = [ctypes.c_uint32, ctypes.c_uint32]
        kernel32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        kernel32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ProcessEntry)]
        kernel32.Process32FirstW.restype = ctypes.c_int
        kernel32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(ProcessEntry)]
        kernel32.Process32NextW.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int

        snapshot = kernel32.CreateToolhelp32Snapshot(0x00000002, 0)  # TH32CS_SNAPPROCESS
        if not snapshot or snapshot == ctypes.c_void_p(-1).value:
            return sorted(root_pids)
        parents: dict[int, int] = {}
        try:
            entry = ProcessEntry()
            entry.dwSize = ctypes.sizeof(ProcessEntry)
            ok = kernel32.Process32FirstW(snapshot, ctypes.byref(entry))
            while ok:
                parents[int(entry.th32ProcessID)] = int(entry.th32ParentProcessID)
                ok = kernel32.Process32NextW(snapshot, ctypes.byref(entry))
        finally:
            kernel32.CloseHandle(snapshot)

        descendants = set(root_pids)
        changed = True
        while changed:
            changed = False
            for pid, parent_pid in parents.items():
                if pid not in descendants and parent_pid in descendants:
                    descendants.add(pid)
                    changed = True

        depths: dict[int, int] = {}
        for pid in descendants:
            depth = 0
            current = pid
            seen: set[int] = set()
            while current in parents and parents[current] in descendants and current not in seen:
                seen.add(current)
                current = parents[current]
                depth += 1
            depths[pid] = depth
        return sorted(descendants, key=lambda pid: (-depths[pid], pid))
    except Exception:
        return sorted(root_pids)


def _assign_pid_to_job(job_handle: int, pid: int) -> bool:
    try:
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        kernel32.OpenProcess.restype = ctypes.c_void_p
        kernel32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        kernel32.AssignProcessToJobObject.restype = ctypes.c_int
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle.restype = ctypes.c_int
        process_handle = kernel32.OpenProcess(0x0100 | 0x0001, 0, int(pid))
        if not process_handle:
            return False
        try:
            return bool(kernel32.AssignProcessToJobObject(job_handle, process_handle))
        finally:
            kernel32.CloseHandle(process_handle)
    except Exception:
        return False


def _attach_services_to_job(job_handle: int | None, services: list[Service]) -> None:
    """Fallback when the supervisor could not join the Job Object itself.

    Attach launchers and their already-running descendants. Windows does not
    retroactively add existing children when a parent joins a job, and the
    Windows venv python.exe is a small launcher that starts the real Python
    interpreter as a child, so both levels need to be attached. Rescan briefly
    to catch interpreter children that spawn during startup, and only warn if
    something is still outside the job afterwards.
    """
    global _job_warning_printed
    if not IS_WINDOWS or not job_handle or not services:
        return
    root_pids = {service.process.pid for service in services if service.process.poll() is None}
    if not root_pids:
        return
    for _attempt in range(3):
        for pid in _windows_descendant_pids(root_pids):
            if pid == os.getpid() or not _pid_alive(pid):
                continue
            if _pid_in_job(job_handle, pid):
                continue
            _assign_pid_to_job(job_handle, pid)
        time.sleep(0.1)
    remaining = [
        pid
        for pid in _windows_descendant_pids(root_pids)
        if pid != os.getpid() and _pid_alive(pid) and not _pid_in_job(job_handle, pid)
    ]
    if remaining and not _job_warning_printed:
        _job_warning_printed = True
        print(
            "Warning: could not attach every service to a Windows Job Object. "
            "Closing this terminal still stops the services, but killing just this "
            "launcher process may leave them running.",
            file=sys.stderr,
        )


# ---------------------------------------------------------------------------
# Service startup
# ---------------------------------------------------------------------------


def _popen_platform_kwargs() -> dict:
    if not IS_LINUX:
        return {}
    try:
        libc = ctypes.CDLL(None, use_errno=True)
        prctl = libc.prctl
        prctl.argtypes = [
            ctypes.c_int,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_ulong,
            ctypes.c_ulong,
        ]
        prctl.restype = ctypes.c_int
    except Exception:
        return {}
    parent_pid = os.getpid()

    def _set_pdeathsig() -> None:
        try:
            prctl(1, int(signal.SIGTERM), 0, 0, 0)  # PR_SET_PDEATHSIG
        except Exception:
            pass
        if os.getppid() != parent_pid:
            os.kill(os.getpid(), signal.SIGTERM)

    return {"preexec_fn": _set_pdeathsig}


def _spawn_service(
    name: str,
    command: list[str],
    repo_root: Path,
    data_dir: Path,
    env: dict[str, str],
    platform_kwargs: dict,
) -> Service:
    log_dir = data_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / LOG_FILE_NAMES[name]
    header = f"\n=== {_utc_timestamp()} starting {name} ===\n".encode("utf-8")
    with open(log_path, "ab") as log_file:
        log_file.write(header)
        log_file.flush()
        process = subprocess.Popen(
            command,
            cwd=str(repo_root),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=subprocess.STDOUT,
            **platform_kwargs,
        )
    return Service(name=name, process=process, log_path=log_path)


def _http_ok(url: str) -> tuple[bool, str]:
    try:
        with _HTTP_OPENER.open(url, timeout=1.5) as response:
            body = response.read(4096).decode("utf-8", "replace")
            return response.status == 200, body
    except (OSError, urllib.error.URLError, ValueError):
        return False, ""


def _health_host(bind_host: str) -> str:
    host = bind_host.strip()
    if host in ("", "0.0.0.0", "127.0.0.1", "localhost"):
        return "127.0.0.1"
    if host in ("::", "::1"):
        return "::1"
    return host


def _url_host(host: str) -> str:
    return f"[{host}]" if ":" in host else host


def _stack_ready(dashboard_port: int, api_health_host: str, api_port: int) -> bool:
    ok, _body = _http_ok(f"http://127.0.0.1:{dashboard_port}/_stcore/health")
    if not ok:
        return False
    ok, body = _http_ok(f"http://{_url_host(api_health_host)}:{api_port}/api/ping")
    if not ok:
        return False
    try:
        payload = json.loads(body)
    except ValueError:
        return False
    return isinstance(payload, dict) and payload.get("service") == API_SERVICE_NAME


def _wait_until_ready(
    services: list[Service],
    dashboard_port: int,
    api_health_host: str,
    api_port: int,
) -> tuple[bool, str | None]:
    deadline = time.monotonic() + READY_TIMEOUT_SECONDS
    while time.monotonic() < deadline:
        for service in services:
            if service.process.poll() is not None:
                return False, service.name
        if _stack_ready(dashboard_port, api_health_host, api_port):
            for service in services:
                if service.process.poll() is not None:
                    return False, service.name
            return True, None
        time.sleep(0.5)
    for service in services:
        if service.process.poll() is not None:
            return False, service.name
    return False, None


def _print_log_tail(path: Path, lines: int = 10) -> None:
    try:
        with open(path, "rb") as handle:
            handle.seek(0, os.SEEK_END)
            size = handle.tell()
            handle.seek(max(0, size - 8192))
            text = handle.read().decode("utf-8", errors="replace")
    except OSError:
        return
    tail = [line.rstrip() for line in text.splitlines() if line.strip()]
    tail = tail[-lines:]
    if not tail:
        return
    print(f"Last lines of {path}:", file=sys.stderr)
    for line in tail:
        print(f"  {line}", file=sys.stderr)


def _stop_services(services: list[Service], job_handle: int | None) -> None:
    if not services:
        _close_windows_job(job_handle)
        return
    if IS_WINDOWS:
        for service in services:
            if service.process.poll() is None:
                try:
                    subprocess.run(
                        ["taskkill", "/PID", str(service.process.pid), "/T", "/F"],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=10,
                        check=False,
                    )
                except (OSError, subprocess.SubprocessError):
                    try:
                        service.process.kill()
                    except OSError:
                        pass
        deadline = time.monotonic() + SHUTDOWN_GRACE_SECONDS
        for service in services:
            remaining = max(0.0, deadline - time.monotonic())
            try:
                service.process.wait(timeout=remaining)
            except (subprocess.TimeoutExpired, OSError):
                pass
        if job_handle:
            _close_windows_job(job_handle)
            # Give the OS a brief moment to terminate job members before exit.
            deadline = time.monotonic() + 2.0
            for service in services:
                remaining = max(0.0, deadline - time.monotonic())
                try:
                    service.process.wait(timeout=remaining)
                except (subprocess.TimeoutExpired, OSError):
                    pass
        return

    for service in services:
        if service.process.poll() is None:
            try:
                service.process.terminate()
            except OSError:
                pass
    deadline = time.monotonic() + SHUTDOWN_GRACE_SECONDS
    for service in services:
        remaining = max(0.0, deadline - time.monotonic())
        try:
            service.process.wait(timeout=remaining)
        except (subprocess.TimeoutExpired, OSError):
            try:
                service.process.kill()
            except OSError:
                pass
    for service in services:
        try:
            service.process.wait(timeout=1.0)
        except (subprocess.TimeoutExpired, OSError):
            pass


# ---------------------------------------------------------------------------
# Messages and browser
# ---------------------------------------------------------------------------


def _phone_addresses() -> list[str]:
    """Best-effort list of non-loopback IPv4 addresses for connecting the phone."""
    candidates: set[str] = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            candidates.add(info[4][0])
    except OSError:
        pass
    for target in ("8.8.8.8", "100.100.100.100"):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
                sock.connect((target, 80))
                candidates.add(sock.getsockname()[0])
        except OSError:
            pass
    usable: set[ipaddress.IPv4Address] = set()
    for candidate in candidates:
        try:
            address = ipaddress.IPv4Address(candidate)
        except ValueError:
            continue
        if (
            address.is_loopback
            or address.is_link_local
            or address.is_unspecified
            or address.is_multicast
        ):
            continue
        usable.add(address)
    return [str(address) for address in sorted(usable)]


def _open_browser(url: str) -> None:
    try:
        if IS_WINDOWS:
            os.startfile(url)  # type: ignore[attr-defined]
        elif IS_MACOS:
            subprocess.Popen(
                ["open", url],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
        else:
            opener = shutil.which("xdg-open")
            if opener:
                subprocess.Popen(
                    [opener, url],
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                )
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Start the local Personal Finance Tracker stack (watcher, dashboard, phone API) "
            "in this terminal. Press Ctrl+C or close the terminal to stop all services."
        ),
    )
    parser.add_argument(
        "--no-browser",
        action="store_true",
        help="Do not open the dashboard in the default browser",
    )
    parser.add_argument(
        "--data-dir",
        type=Path,
        default=DEFAULT_DATA_DIR,
        help="Data directory (default: repository local_data folder)",
    )
    return parser.parse_args(argv)


def _run(args: argparse.Namespace) -> int:
    global _cleaning_up
    _cleaning_up = False

    repo_root = REPO_ROOT
    data_dir = Path(args.data_dir).expanduser().resolve()
    dashboard_port = DASHBOARD_PORT
    api_host = os.environ.get("FINANCE_API_HOST", DEFAULT_API_HOST).strip() or DEFAULT_API_HOST
    api_port_text = (os.environ.get("FINANCE_API_PORT") or str(DEFAULT_API_PORT)).strip()
    if not api_port_text.isdigit() or not (1 <= int(api_port_text) <= 65535):
        print(
            "FINANCE_API_PORT must be a numeric port between 1 and 65535 "
            f"(got '{api_port_text}').",
            file=sys.stderr,
        )
        return 1
    api_port = int(api_port_text)

    venv_python = _venv_python(repo_root)
    if not venv_python.is_file() or (not IS_WINDOWS and not os.access(venv_python, os.X_OK)):
        print(_missing_venv_message(), file=sys.stderr)
        return 1

    process_file = data_dir / "local-processes.json"
    running_pids = _running_stack_pids(process_file)
    if running_pids:
        print(
            f"A finance stack is already running (PIDs {', '.join(map(str, running_pids))}). "
            f"Run {_stop_command()} first, or keep using it. "
            f"Dashboard: http://127.0.0.1:{dashboard_port}, API: http://127.0.0.1:{api_port}",
            file=sys.stderr,
        )
        return 1
    if _port_in_use("127.0.0.1", dashboard_port):
        print(_port_busy_message("Dashboard", dashboard_port), file=sys.stderr)
        return 1
    if _port_in_use(api_host, api_port):
        print(_port_busy_message("Phone API", api_port), file=sys.stderr)
        return 1

    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "logs").mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env["FINANCE_DATA_DIR"] = str(data_dir)
    env["PYTHONUNBUFFERED"] = "1"
    platform_kwargs = _popen_platform_kwargs()

    commands = [
        (
            "Watcher",
            [
                str(venv_python),
                "-m",
                "scripts.local_ingestion",
                "--data-dir",
                str(data_dir),
                "--interval",
                "10",
            ],
        ),
        (
            "Dashboard",
            [
                str(venv_python),
                "-m",
                "streamlit",
                "run",
                "scripts/local_dashboard.py",
                "--server.headless=true",
                "--server.address=127.0.0.1",
                "--server.port",
                str(dashboard_port),
            ],
        ),
        (
            "Phone API",
            [
                str(venv_python),
                "-m",
                "scripts.mobile_api",
                "--data-dir",
                str(data_dir),
                "--host",
                api_host,
                "--port",
                str(api_port),
            ],
        ),
    ]

    services: list[Service] = []
    own_pids: set[int] = {os.getpid()}
    job_handle: int | None = None
    job_self_attached = False
    process_file_written = False
    try:
        job_handle = _create_windows_job()
        job_self_attached = _attach_current_process_to_job(job_handle)
        for name, command in commands:
            try:
                service = _spawn_service(
                    name, command, repo_root, data_dir, env, platform_kwargs
                )
            except OSError as exc:
                print(f"Failed to start {name}: {exc}", file=sys.stderr)
                return 1
            services.append(service)
            own_pids.add(service.process.pid)
        if IS_WINDOWS and job_handle and not job_self_attached:
            _attach_services_to_job(job_handle, services)

        api_health_host = _health_host(api_host)
        ready, exited_name = _wait_until_ready(
            services, dashboard_port, api_health_host, api_port
        )
        if not ready:
            if exited_name:
                log_path = next(
                    service.log_path for service in services if service.name == exited_name
                )
                print(
                    f"{exited_name} exited during startup. The partial stack was stopped; "
                    f"check {log_path} and try again.",
                    file=sys.stderr,
                )
                _print_log_tail(log_path)
            else:
                print(
                    "The local stack did not become ready "
                    f"(dashboard http://127.0.0.1:{dashboard_port}, "
                    f"API http://127.0.0.1:{api_port}). The partial stack was stopped; "
                    f"check the logs in {data_dir / 'logs'} and try again.",
                    file=sys.stderr,
                )
            return 1

        watcher, dashboard, api = services
        _write_process_file(
            process_file,
            {
                "supervisor_pid": os.getpid(),
                "watcher_pid": watcher.process.pid,
                "dashboard_pid": dashboard.process.pid,
                "api_pid": api.process.pid,
                "dashboard_port": dashboard_port,
                "api_host": api_host,
                "api_port": api_port,
                "started_at": _utc_timestamp(),
            },
        )
        process_file_written = True

        log_dir = data_dir / "logs"
        print(f"Watcher started (PID {watcher.process.pid}). Log: {watcher.log_path}")
        print(f"Dashboard started (PID {dashboard.process.pid}): http://127.0.0.1:{dashboard_port}")
        print(
            f"Phone API started (PID {api.process.pid}): http://127.0.0.1:{api_port} "
            f"(listening on {api_host})"
        )
        addresses = _phone_addresses()
        if addresses:
            urls = ", ".join(f"http://{address}:{api_port}" for address in addresses)
            print(f"Phone server address(es): {urls}")
        print(
            "Account: create a username and password on first launch in the dashboard or the "
            f"Android app (stored in {data_dir / 'account.json'})."
        )
        print(
            "On your phone, join the same Wi-Fi and open the Android app: it finds this "
            "desktop automatically. For Tailscale or other networks, enter the server "
            "address in the app Settings. See MOBILE_APP.md."
        )
        print(
            "Running in this terminal: press Ctrl+C or close this terminal to stop all "
            f"three services (or run {_stop_command()} from another terminal)."
        )
        print(f"Logs: {log_dir}")
        sys.stdout.flush()

        if not args.no_browser:
            _open_browser(f"http://127.0.0.1:{dashboard_port}")

        while True:
            for service in services:
                return_code = service.process.poll()
                if return_code is not None:
                    print(
                        f"{service.name} exited unexpectedly (exit code {return_code}). "
                        "Stopping the local stack.",
                        file=sys.stderr,
                    )
                    _print_log_tail(service.log_path)
                    return 1
            time.sleep(0.25)
    except _ShutdownRequested:
        print("\nStopping the local finance stack...", flush=True)
        return 0
    finally:
        _cleaning_up = True
        # If the supervisor is itself in the job, closing the job handle here
        # would terminate this process before the process file is removed (and
        # could change the exit code). Let process exit close the handle after
        # cleanup; any surviving job members are killed as the handle closes.
        _stop_services(services, None if job_self_attached else job_handle)
        if process_file_written:
            _remove_process_file(process_file, own_pids)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    _install_signal_handlers()
    try:
        return _run(args)
    except _ShutdownRequested:
        return 0
    except KeyboardInterrupt:
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
