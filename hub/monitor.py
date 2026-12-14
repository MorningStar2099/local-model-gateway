"""硬件资源采样（NVML + Windows PDH 兜底 + psutil）与模型状态合成。"""
from __future__ import annotations

import os
import shlex
import time
from pathlib import Path
from typing import Any

import psutil

try:
    import pynvml

    _HAS_NVML = True
except Exception:
    pynvml = None  # type: ignore[assignment]
    _HAS_NVML = False

try:
    import win32pdh  # type: ignore[import-untyped]

    _HAS_PDH = True
except Exception:
    win32pdh = None
    _HAS_PDH = False


class RuntimeTracker:
    """记录各进程/模型的实时状态、进行中请求数、最近请求时间、性能指标与最近错误。"""

    def __init__(self) -> None:
        self.in_flight_proc: dict[str, int] = {}
        self.in_flight_model: dict[str, int] = {}
        self.last_req_proc: dict[str, float] = {}
        self.last_req_model: dict[str, float] = {}
        self.starting_procs: set[str] = set()
        self.proc_errors: dict[str, str] = {}
        self.model_metrics: dict[str, str] = {}
        self.measured_vram_gb: dict[str, float] = {}

    def begin_request(self, proc_id: str, model_id: str) -> None:
        self.in_flight_proc[proc_id] = self.in_flight_proc.get(proc_id, 0) + 1
        self.in_flight_model[model_id] = self.in_flight_model.get(model_id, 0) + 1
        now = time.time()
        self.last_req_proc[proc_id] = now
        self.last_req_model[model_id] = now

    def end_request(self, proc_id: str, model_id: str, metric: str | None = None) -> None:
        self.in_flight_proc[proc_id] = max(0, self.in_flight_proc.get(proc_id, 0) - 1)
        self.in_flight_model[model_id] = max(0, self.in_flight_model.get(model_id, 0) - 1)
        now = time.time()
        self.last_req_proc[proc_id] = now
        self.last_req_model[model_id] = now
        if metric:
            self.model_metrics[model_id] = metric

    def mark_starting(self, proc_id: str) -> None:
        self.starting_procs.add(proc_id)
        self.proc_errors.pop(proc_id, None)

    def mark_started(self, proc_id: str) -> None:
        self.starting_procs.discard(proc_id)
        self.proc_errors.pop(proc_id, None)
        self.last_req_proc.setdefault(proc_id, time.time())

    def mark_error(self, proc_id: str, message: str) -> None:
        self.starting_procs.discard(proc_id)
        self.proc_errors[proc_id] = message

    def mark_stopped(self, proc_id: str) -> None:
        self.starting_procs.discard(proc_id)
        self.proc_errors.pop(proc_id, None)


class Monitor:
    def __init__(self, gpu_index: int = 0) -> None:
        self.gpu_index = gpu_index
        self._nvml_ok = False
        self._gpu_handle = None
        self._gpu_name = "NVIDIA GPU"
        self._init_nvml()
        # 预热 cpu_percent
        psutil.cpu_percent(interval=None)

    def _init_nvml(self) -> None:
        if not _HAS_NVML:
            return
        try:
            pynvml.nvmlInit()
            self._gpu_handle = pynvml.nvmlDeviceGetHandleByIndex(self.gpu_index)
            name = pynvml.nvmlDeviceGetName(self._gpu_handle)
            self._gpu_name = name.decode("utf-8") if isinstance(name, bytes) else str(name)
            self._nvml_ok = True
        except Exception:
            self._nvml_ok = False

    def shutdown(self) -> None:
        if self._nvml_ok and _HAS_NVML:
            try:
                pynvml.nvmlShutdown()
            except Exception:
                pass
            self._nvml_ok = False

    def get_gpu_memory(self) -> dict[str, Any]:
        if self._nvml_ok and self._gpu_handle is not None:
            try:
                mem = pynvml.nvmlDeviceGetMemoryInfo(self._gpu_handle)
                total = round(mem.total / (1024**3), 1)
                used = round(mem.used / (1024**3), 2)
                free = round(mem.free / (1024**3), 2)
                return {
                    "name": self._gpu_name,
                    "total_gb": total,
                    "used_gb": used,
                    "free_gb": free,
                }
            except Exception:
                pass
        return {"name": self._gpu_name, "total_gb": 0.0, "used_gb": 0.0, "free_gb": 0.0}

    def get_gpu_free_gb(self) -> float:
        return float(self.get_gpu_memory()["free_gb"])

    def _pids_for_port(self, port: int) -> set[int]:
        pids: set[int] = set()
        try:
            for conn in psutil.net_connections(kind="inet"):
                if conn.laddr and conn.laddr.port == port and conn.status == psutil.CONN_LISTEN and conn.pid:
                    pids.add(conn.pid)
                    try:
                        p = psutil.Process(conn.pid)
                        for child in p.children(recursive=True):
                            pids.add(child.pid)
                    except (psutil.NoSuchProcess, psutil.AccessDenied):
                        pass
        except Exception:
            pass
        return pids

    def _nvml_pid_vram_map(self) -> dict[int, float]:
        out: dict[int, float] = {}
        if not self._nvml_ok or self._gpu_handle is None:
            return out
        for fn_name in ("nvmlDeviceGetComputeRunningProcesses", "nvmlDeviceGetGraphicsRunningProcesses"):
            fn = getattr(pynvml, fn_name, None)
            if fn is None:
                continue
            try:
                for info in fn(self._gpu_handle):
                    mem = getattr(info, "usedGpuMemory", None)
                    if mem is not None and mem > 0 and mem < (1 << 60):
                        gb = mem / (1024**3)
                        out[info.pid] = max(out.get(info.pid, 0.0), gb)
            except Exception:
                pass
        return out

    def _pdh_pid_vram_gb(self, pids: set[int]) -> float | None:
        if not _HAS_PDH or not pids or os.name != "nt":
            return None
        try:
            _, instances = win32pdh.EnumObjectItems(None, None, "GPU Process Memory", win32pdh.PERF_DETAIL_WIZARD)
            prefixes = tuple(f"pid_{pid}_" for pid in pids)
            matched = [inst for inst in instances if inst.startswith(prefixes)]
            if not matched:
                return None
            hq = win32pdh.OpenQuery()
            counters = []
            try:
                for inst in matched:
                    path = win32pdh.MakeCounterPath((None, "GPU Process Memory", inst, None, 0, "Dedicated Usage"))
                    hc = win32pdh.AddCounter(hq, path)
                    counters.append(hc)
                win32pdh.CollectQueryData(hq)
                total_bytes = 0.0
                for hc in counters:
                    _, val = win32pdh.GetFormattedCounterValue(hc, win32pdh.PDH_FMT_DOUBLE)
                    total_bytes += float(val or 0.0)
                return round(total_bytes / (1024**3), 2) if total_bytes > 0 else 0.0
            finally:
                win32pdh.CloseQuery(hq)
        except Exception:
            return None

    def measure_process_vram_gb(self, port: int, nvml_map: dict[int, float]) -> float | None:
        pids = self._pids_for_port(port)
        if not pids:
            return None
        nvml_sum = sum(nvml_map.get(pid, 0.0) for pid in pids)
        if nvml_sum > 0:
            return round(nvml_sum, 2)
        return self._pdh_pid_vram_gb(pids)

    def get_system_stats(self) -> tuple[int, dict[str, float]]:
        cpu_pct = int(round(psutil.cpu_percent(interval=None)))
        vm = psutil.virtual_memory()
        ram = {
            "used_gb": round(vm.used / (1024**3), 1),
            "total_gb": round(vm.total / (1024**3), 1),
        }
        return cpu_pct, ram

    def check_process_config_error(self, proc: dict[str, Any], expanded_cmd: str | None) -> str | None:
        if not proc.get("enabled", True):
            return str(proc.get("note") or "该模型当前未启用，请在设置或 models.yaml 中完成配置。")
        if not expanded_cmd:
            return str(proc.get("note") or "缺少启动命令，尚未配置。")
        try:
            parts = shlex.split(expanded_cmd, posix=(os.name != "nt"))
            exe = parts[0].strip('"').strip("'") if parts else ""
        except Exception:
            exe = expanded_cmd.split(" ")[0].strip('"').strip("'")
        if exe and ("/" in exe or "\\" in exe) and not Path(exe).exists():
            return f"后端环境尚未就绪（找不到 {Path(exe).name}）：{exe}"
        proc_path = proc.get("path")
        if proc_path and proc_path != "—" and not Path(str(proc_path)).exists():
            return f"找不到模型路径：{proc_path}"
        return None

    def synthesize_models(
        self,
        registry: dict[str, Any],
        settings: dict[str, Any],
        running_map: dict[str, dict[str, Any]],
        tracker: RuntimeTracker,
        callers_map: dict[str, dict[str, int]],
        expand_cmd_fn: Any,
    ) -> tuple[list[dict[str, Any]], float]:
        """合成前端 /api/models 列表，同时返回所有已加载 GPU 进程的显存总和。"""
        now = time.time()
        env_map = registry.get("env") or {}
        defaults = registry.get("defaults") or {}
        default_ttl = int(settings.get("global_ttl_min", defaults.get("ttl_s", 600) // 60)) * 60
        processes = registry.get("processes") or {}
        models_cfg = registry.get("models") or []

        nvml_map = self._nvml_pid_vram_map()
        proc_vram_cache: dict[str, float] = {}
        proc_loaded_gpu_sum = 0.0

        # 先按进程计算实测显存与进程状态
        proc_state_map: dict[str, dict[str, Any]] = {}
        for proc_id, proc in processes.items():
            cmd_tpl = proc.get("cmd")
            expanded_cmd = expand_cmd_fn(str(cmd_tpl), env_map, proc) if cmd_tpl else None
            cfg_err = self.check_process_config_error(proc, expanded_cmd)
            port = int(proc.get("port", 0))
            device = str(proc.get("device", "gpu"))
            ttl_s = int(proc["ttl_s"]) if proc.get("ttl_s") is not None else default_ttl

            run_info = running_map.get(proc_id)
            run_state = str(run_info.get("state", "")).lower() if run_info else ""
            is_loading = (proc_id in tracker.starting_procs) or (run_state in ("starting", "loading"))
            is_ready = run_info is not None and run_state in ("ready", "running", "")

            if cfg_err and not is_ready and not is_loading:
                status = "unconfigured"
                error = cfg_err
            elif is_loading:
                status = "loading"
                error = None
            elif is_ready:
                tracker.starting_procs.discard(proc_id)
                tracker.proc_errors.pop(proc_id, None)
                in_flight = tracker.in_flight_proc.get(proc_id, 0)
                last_req = tracker.last_req_proc.get(proc_id, 0.0)
                if in_flight > 0 or (now - last_req) <= 5.0:
                    status = "running"
                else:
                    status = "idle"
                error = None
            elif proc_id in tracker.proc_errors:
                status = "error"
                error = tracker.proc_errors[proc_id]
            else:
                status = "stopped"
                error = None

            vram_gb = 0.0
            if device == "gpu" and status in ("running", "idle", "loading"):
                measured = self.measure_process_vram_gb(port, nvml_map)
                if measured is not None and measured > 0:
                    vram_gb = measured
                    tracker.measured_vram_gb[proc_id] = measured
                else:
                    # 找不到实测值时用估算值兜底
                    member_ests = [float(m.get("vram_est_gb") or 0.0) for m in models_cfg if m.get("process") == proc_id]
                    vram_gb = round(max(member_ests) if member_ests else 0.0, 2)
                proc_loaded_gpu_sum += vram_gb

            proc_vram_cache[proc_id] = vram_gb
            idle_unload_in_s = None
            if status == "idle" and ttl_s > 0:
                last_act = tracker.last_req_proc.get(proc_id, now)
                idle_unload_in_s = max(0, int(ttl_s - (now - last_act)))

            proc_state_map[proc_id] = {
                "status": status,
                "error": error,
                "vram_gb": vram_gb,
                "port": port,
                "device": device,
                "ttl_s": ttl_s,
                "autostart": bool(proc.get("autostart", False)),
                "idle_unload_in_s": idle_unload_in_s,
            }

        out_models: list[dict[str, Any]] = []
        for m in models_cfg:
            mid = m["id"]
            pid = m["process"]
            ps = proc_state_map.get(
                pid,
                {
                    "status": "unconfigured",
                    "error": f"未找到所属进程配置: {pid}",
                    "vram_gb": 0.0,
                    "port": 0,
                    "device": "gpu",
                    "ttl_s": default_ttl,
                    "autostart": False,
                    "idle_unload_in_s": None,
                },
            )
            device = ps["device"]
            item: dict[str, Any] = {
                "id": mid,
                "name": m.get("name", mid),
                "modality": m.get("modality", "llm"),
                "format": m.get("format", "—"),
                "summary": str(m.get("summary") or ""),
                "used_by": str(m.get("used_by") or ""),
                "backend": m.get("backend", "—"),
                "device": device,
                "process": pid,
                "status": ps["status"],
                "vram_gb": ps["vram_gb"] if device == "gpu" else 0,
                "vram_est_gb": float(m.get("vram_est_gb") or 0.0) if device == "gpu" else 0,
                "ram_est_gb": float(m["ram_est_gb"]) if m.get("ram_est_gb") is not None else None,
                "port": ps["port"],
                "disk_gb": round(float(m.get("disk_gb") or 0.0), 2),
                "path": str(m.get("path") or "—"),
                "ttl_s": ps["ttl_s"],
                "autostart": bool(m.get("autostart", ps["autostart"])),
                "callers": callers_map.get(mid, {}),
                "endpoints": list(m.get("endpoints") or []),
                "idle_unload_in_s": ps["idle_unload_in_s"],
                "error": ps["error"],
            }
            if mid in tracker.model_metrics:
                item["metric"] = tracker.model_metrics[mid]
            out_models.append(item)

        return out_models, round(proc_loaded_gpu_sum, 2)
