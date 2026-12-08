"""Run the fixed standalone training pipeline for a paired detector."""
import argparse
import re
import shutil
import tempfile
import zipfile
import hmac
import json
import os
import secrets
import subprocess
import sys
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

CONFIG = Path(os.environ["LOCALAPPDATA"]) / "DragonTrainer" / "runner.json"


def ask_input_size(label, default):
    while True:
        value = input(f"{label} input size, 640 or 960 [{default}]: ").strip() or str(default)
        if value in {"640", "960"}:
            return int(value)
        print("Enter 640 or 960.")


def edit_settings():
    cfg = json.loads(CONFIG.read_text(encoding="utf-8"))
    default = cfg["output"]
    value = input(f"Model output folder [{default}]: ").strip().strip('"')
    output = Path(value).resolve() if value else Path(default)
    output.mkdir(parents=True, exist_ok=True)
    cfg["output"] = str(output)
    sizes = cfg.setdefault("camera_sizes", {})
    slots = sorted(sizes) if cfg.get("datasets") else ("primary", "secondary")
    for slot in slots:
        sizes[slot] = ask_input_size(slot, sizes.get(slot, cfg["size"]))
    temporary = CONFIG.with_suffix(".tmp")
    temporary.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    os.replace(temporary, CONFIG)
    print(f"New models and evaluation reports will be saved in {output}.")


def setup(device):
    if CONFIG.exists():
        raise SystemExit(f"Edit the existing setup at {CONFIG}.")
    suggestion = ""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
            probe.connect(("192.0.2.1", 9))
            suggestion = probe.getsockname()[0]
    except OSError:
        pass
    prompt = f"Training PC LAN address [{suggestion}]: " if suggestion else "Training PC LAN address: "
    bind = input(prompt).strip() or suggestion
    import ipaddress
    address = ipaddress.ip_address(bind)
    if address.version != 4 or address.is_unspecified or not address.is_private:
        raise SystemExit("Enter this PC's private IPv4 address.")
    print("Press Enter at the dataset prompt to receive reviewed lessons from Home Assistant.")
    if device == "cuda":
        import torch
        if not torch.version.cuda or not torch.cuda.is_available():
            raise SystemExit("CUDA is unavailable. Check the NVIDIA driver or choose CPU.")
    folders = []
    sizes = {}
    while folder := input("Camera dataset folder (blank when done): ").strip().strip('"'):
        path = Path(folder).resolve(strict=True)
        if not path.is_dir():
            raise SystemExit(f"Expected a folder: {path}")
        if path.name.casefold() in {name.casefold() for name in sizes}:
            raise SystemExit("Use a distinct folder name for each camera.")
        folders.append(str(path))
        sizes[path.name] = ask_input_size(path.name, 640)
    if not folders:
        sizes["primary"] = ask_input_size("Primary Teach camera", 640)
        sizes["secondary"] = ask_input_size("Secondary Teach camera", 640)
    from trainer import validate
    seen = {}
    try:
        for folder in folders:
            validate(Path(folder), seen)
    except (OSError, ValueError) as exc:
        raise SystemExit(str(exc)) from exc
    default_output = CONFIG.parent / "runs"
    output = input(f"Model output folder [{default_output}]: ").strip().strip('"')
    output = Path(output).resolve() if output else default_output
    output.mkdir(parents=True, exist_ok=True)
    cfg = {"bind": bind, "port": 8792, "token": secrets.token_hex(32),
           "datasets": folders, "output": str(output),
           "device": device, "epochs": 100, "size": 640, "camera_sizes": sizes, "batch": 4}
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    with CONFIG.open("x", encoding="utf-8") as handle:
        json.dump(cfg, handle, indent=2)
    print(f'In Home Assistant use http://{bind}:{cfg["port"]} and this pairing token:')
    print(cfg["token"])
    serve(cfg)


class Runner:
    def __init__(self, cfg):
        self.cfg = cfg
        self.lock = threading.Lock()
        self.job = None
        self.log_path = None
        self.child = None
        self.cancelled = False
        self.teach_job = False
        self.result_file = Path(cfg["output"]) / ".teach-result.json"
        self.result_jobs = self.load_results()

    def result_available(self, job, slot="primary"):
        if not isinstance(job, str) or not re.fullmatch(r"[0-9a-f]{20}", job):
            return False
        folder = self.result_file.parent / job / slot
        return all((folder / name).is_file() for name in
                   ("evaluation.json", "bearded_dragon.onnx"))

    def load_results(self):
        try:
            stored = json.loads(self.result_file.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if isinstance(stored, str):
            stored = dict.fromkeys(("primary", "secondary"), stored)
        if not isinstance(stored, dict):
            return {}
        return {slot: stored[slot] for slot in ("primary", "secondary")
                if self.result_available(stored.get(slot), slot)}

    def remember_result(self):
        if not self.teach_job or self.cancelled:
            return
        completed = {slot: self.job for slot in ("primary", "secondary")
                     if self.result_available(self.job, slot)}
        results = {**self.result_jobs, **completed}
        if results == self.result_jobs:
            return
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8",
                                         dir=self.result_file.parent, delete=False) as handle:
            try:
                json.dump(results, handle)
                handle.close()
                os.replace(handle.name, self.result_file)
            finally:
                Path(handle.name).unlink(missing_ok=True)
        self.result_jobs = results

    def watch_completion(self, child):
        child.wait()
        with self.lock:
            if child is self.child:
                self.remember_result()

    def start(self, kind="train", bundle=None):
        with self.lock:
            if self.child is not None and self.child.poll() is None:
                if bundle is not None:
                    return {"ok": False, "state": "training", "message": "Windows trainer is already running."}
                return self.status()
            if self.child is not None:
                self.remember_result()
            job = secrets.token_hex(10)
            datasets = []
            if bundle is not None:
                datasets = unpack_teach_bundle(bundle, CONFIG.parent / "datasets" / job)
            self.job = job
            self.teach_job = bool(datasets)
            self.cancelled = False
            self.child = None
            root = Path(self.cfg["output"])
            root.mkdir(parents=True, exist_ok=True)
            self.log_path = root / (self.job + ".log")
            profile = self.cfg.get("jobs")
            if profile:
                cmd = profile.get(kind)
                if not cmd:
                    return {"ok": False, "state": "failed", "message": "Job is not configured."}
            elif datasets:
                cmd = self.training_command(root) + ["--", *map(str, datasets)]
            elif not self.cfg["datasets"]:
                return {"ok": False, "state": "idle", "message": "Start Learn from Home Assistant to send reviewed images."}
            elif kind == "preflight":
                cmd = self.training_command(root) + ["--preflight", "--", *self.cfg["datasets"]]
            else:
                cmd = self.training_command(root) + ["--", *self.cfg["datasets"]]
            with self.log_path.open("xb") as log:
                self.child = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=log,
                    stderr=subprocess.STDOUT, cwd=root, env={**os.environ, "YOLO_AUTOINSTALL": "false", "PYTHONUTF8": "1", **self.cfg.get("environment", {})})
            if self.teach_job:
                threading.Thread(target=self.watch_completion, args=(self.child,),
                                 daemon=True).start()
            return self.status()

    def training_command(self, root):
        command = [sys.executable, "-u", str(Path(__file__).with_name("trainer.py")),
                "--device", self.cfg["device"], "--output", str(root / self.job),
                "--epochs", str(self.cfg["epochs"]), "--size", str(self.cfg["size"]),
                "--batch", str(self.cfg["batch"])]
        for name, size in self.cfg.get("camera_sizes", {}).items():
            command.extend(["--camera-size", f"{name}={size}"])
        return command

    def status(self):
        code = self.child.poll() if self.child else None
        if self.child is None:
            state = "idle"
        elif code is None:
            state = "training"
        elif self.cancelled:
            state = "cancelled"
        else:
            state = "complete" if code == 0 else "failed"
        if state in ("complete", "failed"):
            self.remember_result()
        jobs = {slot: job for slot, job in self.result_jobs.items()
                if self.result_available(job, slot)}
        latest = self.job if self.job in jobs.values() else (jobs.get("primary") or jobs.get("secondary"))
        tail = ""
        log_path = self.log_path
        if state == "idle" and latest:
            state = "complete"
            code = 0
            log_path = self.result_file.parent / (latest + ".log")
        if log_path is not None and log_path.is_file():
            with log_path.open("rb") as log:
                log.seek(max(0, os.fstat(log.fileno()).st_size - 8192))
                tail = log.read(8192).decode("utf-8", errors="replace")
        return {"model_ready": "primary" in jobs, "model_slots": list(jobs),
                "model_jobs": jobs, "model_job": jobs.get("primary") or latest,
                "ok": state != "failed", "state": state,
                "execution_id": self.job or latest,
                "exit_code": code, "log_tail": tail}

    def cancel(self):
        with self.lock:
            if self.child and self.child.poll() is None:
                subprocess.run(["taskkill", "/PID", str(self.child.pid), "/T", "/F"],
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
                self.child.wait(timeout=10)
                self.cancelled = True
            return self.status()


MAX_UPLOAD = 4 * 1024**3


def unpack_teach_bundle(bundle, dataset):
    with zipfile.ZipFile(bundle) as archive:
        entries = archive.infolist()
        names = {entry.filename for entry in entries}
        if (not entries or len(names) != len(entries) or len(entries) > 30000 or
                sum(entry.file_size for entry in entries) > MAX_UPLOAD or
                any(entry.compress_type != zipfile.ZIP_STORED or not re.fullmatch(
                    r"(?:secondary/source-key\.txt|(?:primary|secondary)/(?:images/(?:train|val|test)/[a-f0-9]{64}\.(?:jpg|jpeg|png)|"
                    r"labels/(?:train|val|test)/[a-f0-9]{64}\.txt))", entry.filename)
                    for entry in entries)):
            raise ValueError("Invalid Teach dataset archive.")
        dataset.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=dataset.parent) as temp:
            staged = Path(temp) / "cameras"
            slots = sorted({entry.filename.split("/", 1)[0] for entry in entries})
            for entry in entries:
                path = staged / entry.filename
                path.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(entry) as source, path.open("xb") as target:
                    shutil.copyfileobj(source, target)
            from trainer import validate
            source_key = staged / "secondary" / "source-key.txt"
            if source_key.exists() and (source_key.stat().st_size != 16 or
                    not re.fullmatch(r"[0-9a-f]{16}", source_key.read_text(encoding="ascii"))):
                raise ValueError("Invalid secondary camera source key.")
            seen = {}
            for slot in slots:
                validate(staged / slot, seen)
            staged.rename(dataset)
            return [dataset / slot for slot in slots]


def serve(cfg):
    runner = Runner(cfg)
    allowed = {("GET", "/status"), ("POST", "/start"), ("POST", "/preflight"), ("POST", "/cancel")}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            # The scheduled Windows runner can run under pythonw without stderr.
            if sys.stderr is not None:
                super().log_message(format, *args)

        def reply(self):
            auth = self.headers.get("Authorization", "")
            if not hmac.compare_digest(auth, "Bearer " + cfg["token"]):
                self.send_error(401)
                return
            model_request = self.command == "GET" and re.fullmatch(
                r"/result/([0-9a-f]{20})/(?:(primary|secondary)/)?(evaluation|model)", self.path)
            if (self.command, self.path) not in allowed and not model_request:
                self.send_error(404)
                return
            length = self.headers.get("Content-Length", "0")
            if (self.headers.get("Transfer-Encoding") or not re.fullmatch(r"[0-9]{1,10}", length)
                    or (length != "0" and (self.path != "/start" or cfg.get("jobs")
                        or self.headers.get("Content-Type") != "application/zip"))):
                self.send_error(400)
                return
            length = int(length)
            if length > MAX_UPLOAD:
                self.send_error(413)
                return
            try:
                if model_request:
                    self.send_model_result(*model_request.groups())
                    return
                if length:
                    self.connection.settimeout(60)
                    with tempfile.TemporaryFile() as bundle:
                        remaining = length
                        while remaining:
                            chunk = self.rfile.read(min(remaining, 1024**2))
                            if not chunk:
                                raise ValueError("Teach dataset upload ended early.")
                            bundle.write(chunk)
                            remaining -= len(chunk)
                        bundle.seek(0)
                        result = runner.start(bundle=bundle)
                elif self.path == "/status":
                    with runner.lock:
                        result = runner.status()
                else:
                    result = runner.cancel() if self.path == "/cancel" else runner.start(
                        "preflight" if self.path == "/preflight" else "train")
            except (OSError, ValueError, zipfile.BadZipFile, subprocess.SubprocessError) as exc:
                result = {"ok": False, "state": "failed", "message": str(exc)}
            body = json.dumps(result).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def send_model_result(self, job, slot, artifact):
            slot = slot or "primary"
            name = "evaluation.json" if artifact == "evaluation" else "bearded_dragon.onnx"
            with runner.lock:
                status = runner.status()
                path = Path(cfg["output"]) / job / slot / name
                if job != status["model_jobs"].get(slot) or not path.is_file():
                    self.send_error(404)
                    return
                handle = path.open("rb")
            with handle:
                self.send_response(200)
                self.send_header("Content-Length", str(os.fstat(handle.fileno()).st_size))
                self.send_header("Content-Type", "application/json" if artifact == "evaluation"
                                 else "application/octet-stream")
                self.end_headers()
                shutil.copyfileobj(handle, self.wfile)

        do_GET = do_POST = reply

    if len(cfg["token"]) < 32:
        raise ValueError("Use a generated pairing token.")
    with ThreadingHTTPServer((cfg["bind"], cfg["port"]), Handler) as http:
        print(f'Trainer listening at http://{cfg["bind"]}:{cfg["port"]}', flush=True)
        try:
            http.serve_forever()
        finally:
            runner.cancel()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--setup", action="store_true")
    parser.add_argument("--show-device", action="store_true")
    parser.add_argument("--edit-settings", "--edit-output", dest="edit_settings", action="store_true")
    parser.add_argument("--device", choices=("cpu", "cuda"), default="cpu")
    parser.add_argument("--config", type=Path, default=CONFIG)
    args = parser.parse_args()
    if args.edit_settings:
        edit_settings()
    elif args.setup:
        setup(args.device)
    else:
        cfg = json.loads(args.config.read_text(encoding="utf-8"))
        if args.show_device:
            print(cfg["device"])
        else:
            serve(cfg)
