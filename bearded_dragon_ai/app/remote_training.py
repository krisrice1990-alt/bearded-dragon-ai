"""Fixed-purpose control for training PC's existing trainer.

Commands travel directly to Kris over its existing SSH service.  The client
only ever sends status, start, or cancel; it accepts no caller-supplied shell
text, paths, or arguments.
"""
from __future__ import annotations

import json
import base64
import logging
import os
import sys
import threading
import time
import socket
import urllib.error
import urllib.parse
import urllib.request


# The dashboard fetches its status repeatedly.  Rundeck may retain megabytes
# of native Robocopy/Ultralytics output, so putting its entire history in that
# response freezes the browser.  The dedicated SSE endpoint remains the
# line-by-line live-output path; status only carries enough recent context to
# restore the terminal after a tab switch or reload.
# Status is polled by the whole panel.  It must never be the transport for a
# running terminal; SSE below carries incremental lines.  Retain only a small
# terminal result for a completed/failed/cancelled run.
_STATUS_LOG_TAIL_CHARS = 8 * 1024
from pathlib import Path

_DEPENDENCY_DIR = "/data/kris-training-deps"
if _DEPENDENCY_DIR not in sys.path:
    sys.path.insert(0, _DEPENDENCY_DIR)

try:
    import paramiko
except ImportError:
    paramiko = None

logging.getLogger("paramiko").setLevel(logging.WARNING)


class KrisTrainingClient:
    def __init__(self, config: dict):
        self._config = config
        self._rundeck = bool(config.get("rundeck_url") and config.get("rundeck_token"))
        self._rundeck_url = str(config.get("rundeck_url") or "").rstrip("/")
        self._rundeck_token = str(config.get("rundeck_token") or "")
        self._rundeck_project = str(config.get("rundeck_project") or "BeardedDragonTrainer")
        self._rundeck_train_job = str(config.get("rundeck_train_job_id") or "")
        self._rundeck_preflight_job = str(config.get("rundeck_preflight_job_id") or "")
        self._rundeck_execution_id = None
        self._rundeck_log_offset = 0
        self._rundeck_output_execution = None
        self._rundeck_output_tail = ""
        self._rundeck_power_after_execution = None
        self._rundeck_refreshing = False
        self._rundeck_availability_refreshing = False
        self._rundeck_started = False
        self._rundeck_kind = None
        self._rundeck_state_path = Path(str(
            config.get("rundeck_state_path") or "/data/kris-training-rundeck.json"))
        self._lock = threading.Lock()
        # The status poll and the SSE stream can both ask Rundeck for output.
        # Serialize them so neither can consume the other's byte cursor.
        self._rundeck_output_lock = threading.Lock()
        self._cached = ({"ok": True, "available": False, "state": "idle",
                         "message": "Checking whether training PC's Rundeck API is reachable."}
                        if self._rundeck else
                        {"available": False, "state": "unavailable",
                         "message": "training PC training is unavailable."})
        self._checked_at = 0.0
        self._wake_cancel = threading.Event()
        self._wake_thread = None
        self._launch_generation = 0
        self._launch_lock = threading.Lock()
        self._rundeck_readiness_error = ""
        self._power_down_for = None
        self._stage_log: list[str] = []
        self._rundeck_final_path = self._rundeck_state_path.with_name("kris-training-last-result.json")
        try:
            final = json.loads(self._rundeck_final_path.read_text())
            if isinstance(final, dict) and (final.get("state") in {"complete", "failed", "cancelled"} or (final.get("state") == "idle" and "sleep_attempts" in final)):
                self._cached = final
        except (OSError, ValueError):
            pass
        self._restore_rundeck_execution()

    @classmethod
    def from_file(cls, path: str):
        try:
            config = json.loads(Path(path).read_text(encoding="utf-8"))
            rundeck_required = ("rundeck_url", "rundeck_token", "rundeck_train_job_id", "rundeck_preflight_job_id")
            legacy_required = ("host", "username", "password", "host_key")
            return cls(config) if (all(config.get(key) for key in rundeck_required) or
                                   (paramiko is not None and all(config.get(key) for key in legacy_required))) else None
        except (OSError, ValueError):
            return None

    def _restore_rundeck_execution(self) -> None:
        """Recover an active Rundeck job after a detector-app restart.

        Rundeck is the source of truth for the actual Windows process.  This
        small persistent marker only lets the panel reconnect to its existing
        execution rather than forgetting it when the add-on process restarts.
        """
        if not self._rundeck:
            return
        try:
            saved = json.loads(self._rundeck_state_path.read_text(encoding="utf-8"))
            execution_id = str(saved.get("execution_id") or "").strip()
            kind = str(saved.get("kind") or "training")
            # A wake has no Rundeck execution yet.  Keep a tiny marker so an
            # app restart cannot silently turn a visible wake attempt into an
            # idle panel.  It is deliberately terminal on restore: the
            # process never reached Rundeck, so there is nothing to resume.
            if kind == "waking" and not execution_id:
                self._clear_rundeck_execution()
                self._cached = {
                    "ok": False, "available": False, "state": "failed",
                    "message": "The detector app restarted while waiting for training PC; no trainer was launched.",
                    "log_tail": "[interrupted] Detector app restarted during the training PC wake wait. No Rundeck job was started.\n",
                }
                return
            if not execution_id or kind not in {"training", "preflight"}:
                return
        except (OSError, ValueError, AttributeError):
            return
        self._rundeck_execution_id = execution_id
        self._rundeck_power_after_execution = execution_id
        self._rundeck_kind = kind
        self._rundeck_started = True
        self._cached = {
            "ok": True, "available": True, "state": "preparing",
            "message": "Reconnecting to the existing training PC training job.",
            "execution_id": execution_id, "log_tail": "",
        }

    def _save_rundeck_execution(self) -> None:
        if not self._rundeck_execution_id:
            return
        payload = {
            "execution_id": self._rundeck_execution_id,
            "kind": self._rundeck_kind or "training",
        }
        try:
            temporary = self._rundeck_state_path.with_suffix(".tmp")
            temporary.write_text(json.dumps(payload), encoding="utf-8")
            os.replace(temporary, self._rundeck_state_path)
        except OSError:
            logging.getLogger(__name__).warning("Could not persist Rundeck execution state", exc_info=True)

    def _save_wake_pending(self) -> None:
        """Persist only enough state to explain an app restart during wake."""
        try:
            temporary = self._rundeck_state_path.with_suffix(".tmp")
            temporary.write_text(json.dumps({"kind": "waking"}), encoding="utf-8")
            os.replace(temporary, self._rundeck_state_path)
        except OSError:
            logging.getLogger(__name__).warning("Could not persist Kris wake state", exc_info=True)

    def _clear_rundeck_execution(self) -> None:
        try:
            self._rundeck_state_path.unlink(missing_ok=True)
        except OSError:
            logging.getLogger(__name__).warning("Could not clear Rundeck execution state", exc_info=True)

    def _begin_new_rundeck_launch(self) -> dict | None:
        """Discard a terminal recovery marker before a new user launch.

        A recovered ID is only for reconnecting after an app restart.  It must
        never let the status refresher query Rundeck while a *new* Train/Test
        action is still waiting for Kris to boot and publish a fresh sensor
        update.  An actually active job remains protected from duplicate taps.
        """
        with self._lock:
            if self._cached.get("state") in {
                    "waking", "preparing", "training", "installing", "powering_off"}:
                return dict(self._cached)
            self._launch_generation += 1
            self._wake_cancel = threading.Event()
            self._rundeck_execution_id = None
            self._rundeck_log_offset = 0
            self._rundeck_power_after_execution = None
            self._rundeck_started = False
            self._rundeck_kind = None
            self._stage_log = []
            # Claim the launch *before* the first power webhook.  The handler
            # can receive a second POST while that webhook is in flight (for
            # example a delayed browser retry).  Until this claim existed,
            # both requests observed ``idle`` and each woke training PC.
            self._cached = {
                "ok": True, "available": False, "state": "waking",
                "message": "Preparing training PC wake request.", "log_tail": "",
            }
            self._checked_at = time.monotonic()
        self._clear_rundeck_execution()
        return None

    def _request(self, action: str) -> dict:
        if action not in {"status", "start", "cancel"}:
            return {"available": False, "state": "unavailable",
                    "message": "Invalid Kris training action."}
        client = paramiko.SSHClient()
        try:
            host_key = paramiko.PKey.from_type_string(
                self._config["host_key_type"],
                base64.b64decode(self._config["host_key"]))
            client.get_host_keys().add(self._config["host"], host_key.get_name(), host_key)
            client.set_missing_host_key_policy(paramiko.RejectPolicy())
            client.connect(
                self._config["host"], port=int(self._config.get("port", 22)),
                username=self._config["username"], password=self._config["password"],
                timeout=8, banner_timeout=8, auth_timeout=8,
                look_for_keys=False, allow_agent=False,
            )
            base = r"C:\Users\media\AppData\Local\BeardedDragonTrainer"
            state = base + r"\remote-status.json"
            runner = base + r"\run-remote-training.cmd"
            if action == "status":
                log = base + r"\training.log"
                script = (
                    "$p='" + state + "';$l='" + log + "';"
                    "if(Test-Path -LiteralPath $p){$s=Get-Content -LiteralPath $p -Raw|ConvertFrom-Json}"
                    "else{$s=@{state='idle';message='Ready to train on training PC.'}};"
                    "$running=$false;if($s.pid -and [int]$s.pid -gt 0){try{Get-Process -Id ([int]$s.pid) -ErrorAction Stop|Out-Null;$running=$true}catch{}};"
                    "$age=[DateTimeOffset]::UtcNow.ToUnixTimeSeconds()-[int64]$s.updated_at;"
                    "if($s.state -in @('preparing','training','installing') -and !$running -and $age -gt 20)"
                    "{$s.state='failed';$s.pid=$null;$s.message='The Kris trainer process stopped before completing. See the output below.';"
                    "$s.updated_at=[DateTimeOffset]::UtcNow.ToUnixTimeSeconds();$s|ConvertTo-Json|Set-Content -LiteralPath $p -Encoding utf8};"
                    # Read the log as a plain .NET string.  Get-Content can
                    # serialize its extended filesystem properties here,
                    # which makes the browser render "[object Object]".
                    "$tail=if($s.state -eq 'cancelled'){''}elseif(Test-Path -LiteralPath $l){try{[System.IO.File]::ReadAllText($l)}catch{''}}else{''};"
                    "$s|Add-Member -NotePropertyName log_tail -NotePropertyValue $tail -Force;"
                    "$s|ConvertTo-Json -Depth 3"
                )
            elif action == "start":
                log = base + r"\training.log"
                script = ("$ErrorActionPreference='Stop';$p='" + state + "';$l='" + log + "';"
                          "Set-Content -LiteralPath $l -Value '' -NoNewline;"
                          "@{state='preparing';pid=$null;message='training PC is preparing the training dataset.';"
                          "updated_at=[DateTimeOffset]::UtcNow.ToUnixTimeSeconds()}"
                          "|ConvertTo-Json|Set-Content -LiteralPath $p -Encoding utf8;"
                          "schtasks.exe /Run /TN BeardedDragonTrainerRemote|Out-Null;"
                          "$s=Get-Content -LiteralPath $p -Raw|ConvertFrom-Json;"
                          "if($s.state -eq 'preparing'){$s.pid=$null;$s|ConvertTo-Json|Set-Content -LiteralPath $p -Encoding utf8};"
                          "Get-Content -LiteralPath $p -Raw")
            else:  # action == "cancel"
                script = ("$p='" + state + "';$s=Get-Content -LiteralPath $p -Raw|ConvertFrom-Json;"
                          "schtasks.exe /End /TN BeardedDragonTrainerRemote 2>$null|Out-Null;"
                          "if($s.pid){taskkill /pid $s.pid /t /f 2>$null|Out-Null};"
                          "@{state='cancelled';pid=$null;message='Training was cancelled on training PC.'}"
                          "|ConvertTo-Json|Set-Content -LiteralPath $p -Encoding utf8;"
                          "Get-Content -LiteralPath $p -Raw")
            encoded = base64.b64encode(script.encode("utf-16le")).decode()
            command = "powershell.exe -NoProfile -EncodedCommand " + encoded
            _stdin, stdout, stderr = client.exec_command(command, timeout=15)
            body = stdout.read().decode("utf-8", "replace")
            error = stderr.read().decode("utf-8", "replace").strip()
            if stdout.channel.recv_exit_status() != 0:
                raise RuntimeError(error or "Kris trainer command failed.")
            result = json.loads(body)
            result["available"] = True
            # The panel's POST handlers use this to choose 200 versus 400.
            # Availability alone is not a success response contract.
            result["ok"] = True
        except Exception as exc:
            result = {"available": False, "state": "unavailable",
                      "message": "training PC training control is unavailable: " + str(exc)}
        finally:
            client.close()
        return self._set_cached(result)

    def _press_home_assistant_button(self, entity_id: str) -> None:
        """Press the dedicated HASS.Agent command through the Supervisor API.

        Training output remains read from Kris's dedicated log, but starting and
        force-cancelling are routed through Home Assistant rather than a second
        SSH command path.
        """
        token = os.environ.get("SUPERVISOR_TOKEN")
        if not token:
            raise RuntimeError("The add-on has no Supervisor API token.")
        request = urllib.request.Request(
            "http://supervisor/core/api/services/button/press",
            data=json.dumps({"entity_id": entity_id}).encode("utf-8"),
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(request, timeout=12) as response:
                if response.status not in (200, 201):
                    raise RuntimeError(f"Home Assistant returned HTTP {response.status}.")
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Home Assistant button call failed: {exc.reason}") from exc

    def _call_power_webhook(self, key: str) -> None:
        """Call one fixed, private webhook on the separate local HA instance."""
        url = str(self._config.get(key) or "").strip()
        if not url:
            raise RuntimeError("The local Home Assistant power webhook is not configured.")
        request = urllib.request.Request(
            url, data=b"", headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(request, timeout=12) as response:
                if response.status not in (200, 201):
                    raise RuntimeError(f"Local Home Assistant returned HTTP {response.status}.")
        except urllib.error.URLError as exc:
            raise RuntimeError(f"Local Home Assistant power call failed: {exc.reason}") from exc

    def _set_cached(self, result: dict) -> dict:
        result["power_control"] = self._has_power_control()
        with self._lock:
            stage_log = "".join(self._stage_log)
            # Refreshes can reuse a cached tail already containing stages.
            if stage_log and not str(result.get("log_tail") or "").startswith(stage_log):
                result["log_tail"] = stage_log + str(result.get("log_tail") or "")
            self._cached = dict(result)
            self._checked_at = time.monotonic()
        return result

    def _log_stage(self, message: str) -> None:
        """Keep non-trainer stages in the same panel terminal as trainer output."""
        with self._lock:
            self._stage_log.append(message.rstrip() + "\n")
            self._stage_log = self._stage_log[-40:]

    def _has_power_control(self) -> bool:
        return bool(self._config.get("power_on_webhook_url") and
                    self._config.get("power_off_webhook_url"))

    def _wake_then_start(self) -> None:
        deadline = time.monotonic() + int(
            self._config.get("hass_agent_online_timeout_seconds", 300))
        try:
            while self._hass_agent_online() is not True:
                if self._wake_cancel.wait(3):
                    return
                if time.monotonic() >= deadline:
                    self._set_cached({"ok": False, "available": False, "state": "failed",
                                      "message": "training PC did not report online through HASS.Agent within 5 minutes; it was left powered on."})
                    return
                self._set_cached({"ok": True, "available": False, "state": "waking",
                                  "message": "training PC is powered on — waiting for HASS.Agent to report online.",
                                  "log_tail": ""})
            self._log_stage("[ready] HASS.Agent liveness sensor is online.")
            if self._hass_agent_available() is False:
                self._set_cached({"ok": False, "available": False, "state": "failed",
                                  "message": "training PC reported online, but its HASS.Agent run button is still unavailable; it was left powered on."})
                return
            self._log_stage("[launch] Pressing HASS.Agent Run Bearded Dragon Training.")
            self._press_home_assistant_button(str(self._config.get("hass_agent_run_entity") or ""))
            self._wait_for_state({"preparing", "training", "installing"})
        except Exception as exc:
            self._set_cached({"ok": False, "available": False, "state": "failed",
                              "message": "training PC was powered on, but training did not start: " + str(exc)})

    def _hass_agent_available(self):
        """Return False when the command entity proves Kris is offline.

        ``unknown`` is a normal state for a button entity, so only the
        explicit ``unavailable`` state blocks a run.  A Supervisor read error
        returns None and lets the SSH check provide the real diagnostic.
        """
        token = os.environ.get("SUPERVISOR_TOKEN")
        if not token:
            return None
        request = urllib.request.Request(
            "http://supervisor/core/api/states/" +
            str(self._config.get("hass_agent_run_entity") or ""),
            headers={"Authorization": f"Bearer {token}"},
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                state = str(json.load(response).get("state") or "")
                return state != "unavailable"
        except (urllib.error.URLError, ValueError, OSError):
            return None

    def _hass_agent_liveness(self):
        """Read HASS.Agent liveness directly from Home Assistant each time.

        CPU usage is a native HASS.Agent measurement.  Home Assistant marks it
        unavailable when the agent disconnects (Kris asleep/offline), and it
        becomes available again when the agent returns.  That is the liveness
        signal the wake gate needs.  This method deliberately has no cache:
        callers receive the current state plus Home Assistant's update revision.
        """
        token = os.environ.get("SUPERVISOR_TOKEN")
        entity_id = str(self._config.get("hass_agent_liveness_entity") or "")
        if not token:
            return None, None
        request = urllib.request.Request(
            "http://supervisor/core/api/states/" + entity_id,
            headers={"Authorization": f"Bearer {token}", "Cache-Control": "no-cache"},
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                payload = json.load(response)
                state = str(payload.get("state") or "")
                revision = str(payload.get("last_updated") or "")
                if state in {"", "unavailable", "unknown"}:
                    return False, revision
                return True, revision
        except (urllib.error.URLError, ValueError, OSError):
            return None, None

    def _hass_agent_online(self):
        """Return only the current result of a fresh HASS.Agent state read."""
        online, _revision = self._hass_agent_liveness()
        return online

    def _wait_for_state(self, expected: set[str], timeout: float = 10.0) -> dict:
        """Wait briefly for HASS.Agent's asynchronous command to update Kris."""
        deadline = time.monotonic() + timeout
        result = self._request("status")
        while result.get("state") not in expected and time.monotonic() < deadline:
            time.sleep(0.5)
            result = self._request("status")
        return result

    def _rundeck_api(self, method: str, path: str) -> dict:
        request = urllib.request.Request(
            self._rundeck_url + path, method=method,
            headers={"X-Rundeck-Auth-Token": self._rundeck_token,
                     "Accept": "application/json"})
        try:
            # The Teach page asks for status while it renders.  Kris can be
            # powered off at that point, so a long TCP timeout freezes the
            # whole panel.  Launch will wake it separately after this short
            # availability check fails.
            with urllib.request.urlopen(request, timeout=3) as response:
                raw = response.read().decode("utf-8")
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"Rundeck returned HTTP {exc.code}.") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            detail = getattr(exc, "reason", None) or str(exc) or type(exc).__name__
            raise RuntimeError(f"Rundeck did not answer: {detail}") from exc

    def _read_rundeck_output(self, execution_id: str, initial=None) -> dict:
        """Consume every available page; retain a bounded tail, not a first page."""
        if self._rundeck_output_execution != execution_id:
            self._rundeck_output_execution = execution_id
            self._rundeck_log_offset = 0
            self._rundeck_output_tail = ""
        page = initial
        while True:
            before = self._rundeck_log_offset
            if page is None:
                page = self._rundeck_api("GET", f"/api/45/execution/{execution_id}/output"
                    f"?offset={before}&maxlines=200")
            lines = [str(item.get("log") or "") for item in page.get("entries", [])]
            chunk = "\n".join(lines)
            if chunk:
                self._rundeck_output_tail = (self._rundeck_output_tail +
                    ("\n" if self._rundeck_output_tail else "") + chunk)[-_STATUS_LOG_TAIL_CHARS:]
            try:
                after = int(page.get("dataoffset", page.get("offset", before)))
            except (TypeError, ValueError):
                after = before
            self._rundeck_log_offset = max(before, after)
            complete = page.get("completed") in (True, "true")
            if complete:
                return {**page, "_drained": True}
            if after <= before:
                logging.getLogger(__name__).warning(
                    "Rundeck output cursor stalled: execution=%s offset=%s; retaining log for retry",
                    execution_id, before)
                return {**page, "_drained": False}
            page = None

    def _rundeck_result(self, execution: dict | None,
                        output: dict | None = None) -> dict:
        if not execution:
            return {"ok": True, "available": True, "state": "idle",
                    "message": "Rundeck is ready to train on training PC.", "log_tail": ""}
        execution_id = str(execution.get("id") or "")
        if execution_id:
            self._rundeck_execution_id = execution_id
        state = str(execution.get("status") or execution.get("execState") or "").lower()
        state_map = {"running": "training", "scheduled": "preparing", "succeeded": "complete",
                     "failed": "failed", "aborted": "cancelled", "timedout": "failed"}
        app_state = state_map.get(state, "idle")
        terminal = app_state in {"complete", "failed", "cancelled", "idle"}
        if execution_id:
            output = self._read_rundeck_output(execution_id, output)
            # Execution completion and log completion are separate Rundeck flags.
            if terminal and not output.get("_drained"):
                return {"ok": True, "available": True, "state": "training",
                        "message": "Run finished; collecting the remaining log output.",
                        "execution_id": execution_id, "log_tail": self._rundeck_output_tail}
        power_off_after = (execution_id and
                           execution_id == self._rundeck_power_after_execution and
                           app_state in {"complete", "failed"})
        if terminal:
            self._clear_rundeck_execution()
            self._rundeck_execution_id = None
            self._rundeck_started = False
        lines = self._rundeck_output_tail.splitlines()
        is_preflight = self._rundeck_kind == "preflight"
        message = {"training": "training PC is running the full pipeline test." if is_preflight else "training PC is training through Rundeck.",
                   "preparing": "Rundeck is preparing the training PC job.",
                   "complete": "Full pipeline test passed; the detector running model was not changed." if is_preflight else "Rundeck training completed on training PC.",
                   "failed": "Full pipeline test failed. See the native output below." if is_preflight else "Rundeck training failed. See the native output below.",
                   "cancelled": "Full pipeline test was cancelled." if is_preflight else "Rundeck training was cancelled."}.get(app_state,
                       "Rundeck is ready to train on training PC.")
        log_tail = "\n".join(lines)
        if len(log_tail) > _STATUS_LOG_TAIL_CHARS:
            log_tail = ("[Earlier output is retained by Rundeck; showing the latest "
                        f"{_STATUS_LOG_TAIL_CHARS // 1024} KiB here.]\n" +
                        log_tail[-_STATUS_LOG_TAIL_CHARS:])
        result = {"ok": app_state != "failed", "available": True, "state": app_state,
                  "message": message, "execution_id": execution_id, "log_tail": log_tail}
        if power_off_after:
            result = self._power_off_after_execution(execution_id, result)
        if terminal:
            try:
                temporary = self._rundeck_final_path.with_suffix(".tmp")
                temporary.write_text(json.dumps(result), encoding="utf-8")
                os.replace(temporary, self._rundeck_final_path)
            except OSError:
                logging.getLogger(__name__).exception("Could not retain final Kris training log")
        return result

    def _power_off_after_execution(self, execution_id: str, result: dict) -> dict:
        """Finish every Rundeck run by requesting training PC power-off once.

        A full-pipeline test is not complete merely because its local
        validation succeeded: it also owns the PC wake it requested.  The
        same rule applies to normal training and completed failed/rejected runs.
        Cancelled work stays awake. Clear the one-shot marker before the request
        so status/SSE refreshes can never send a second shutdown webhook.
        """
        if execution_id != self._rundeck_power_after_execution:
            return result
        self._rundeck_power_after_execution = None
        try:
            self._call_power_webhook("power_off_webhook_url")
        except Exception as exc:
            result["ok"] = False
            result["available"] = True
            result["state"] = "failed"
            result["message"] = (str(result.get("message") or "Rundeck run ended.") +
                                 " training PC power-off request failed: " + str(exc))
            result["log_tail"] = (str(result.get("log_tail") or "") +
                                  "\n[power error] training PC power-off request failed: " + str(exc) + "\n")
            return result
        result["available"] = False
        result["message"] = (str(result.get("message") or "Rundeck run ended.") +
                             " training PC power-off request accepted.")
        result["log_tail"] = (str(result.get("log_tail") or "") +
                              "\n[power] training PC power-off request accepted.\n")
        return result

    def _rundeck_status(self) -> dict:
        """Refresh one execution's output without racing its byte cursor."""
        if not self._rundeck_output_lock.acquire(blocking=False):
            with self._lock:
                return dict(self._cached)
        try:
            return self._rundeck_status_locked()
        finally:
            self._rundeck_output_lock.release()

    def _rundeck_status_locked(self) -> dict:
        try:
            if self._rundeck_execution_id:
                output = self._rundeck_api(
                    "GET", f"/api/45/execution/{self._rundeck_execution_id}/output"
                    f"?offset={self._rundeck_log_offset}&maxlines=200")
                result = self._set_cached(self._rundeck_result({
                    "id": self._rundeck_execution_id,
                    "execState": output.get("execState"),
                }, output))
                return result
            project = urllib.parse.quote(self._rundeck_project, safe="")
            data = self._rundeck_api("GET", f"/api/45/project/{project}/executions?max=1")
            executions = data.get("executions", []) if isinstance(data, dict) else data
            result = self._set_cached(self._rundeck_result(executions[0] if executions else None))
            return result
        except RuntimeError as exc:
            if self._rundeck_execution_id:
                return self._set_cached({"ok": True, "available": False,
                    "state": "training", "execution_id": self._rundeck_execution_id,
                    "message": "Waiting to resume reading Rundeck output: " + str(exc),
                    "log_tail": self._rundeck_output_tail})
            return self._set_cached({"ok": False, "available": False, "state": "offline", "message": str(exc)})

    def _rundeck_run(self, job_id: str) -> dict:
        self._rundeck_kind = "preflight" if job_id == self._rundeck_preflight_job else "training"
        data = self._rundeck_api("POST", f"/api/45/job/{job_id}/run")
        self._rundeck_execution_id = str(data.get("id") or "") or None
        self._rundeck_log_offset = 0
        self._rundeck_power_after_execution = self._rundeck_execution_id
        self._rundeck_started = True
        self._save_rundeck_execution()
        result = self._set_cached({"ok": True, "available": True, "state": "preparing",
            "message": "Rundeck accepted the training PC job.", "execution_id": self._rundeck_execution_id,
            "log_tail": ""})
        # The wake-stage lines are now safely captured in the first cached
        # response.  Do not prepend them to every later incremental Rundeck
        # chunk, which made the live terminal repeat "Rundeck is running".
        with self._lock:
            self._stage_log = []
        return result

    def _rundeck_available(self) -> bool:
        """Return whether Kris's actual job runner can answer right now.

        HASS.Agent's MQTT-discovered entities are useful telemetry, but they
        are not the training transport.  Rundeck is.  Do not block a wake on
        a cached/unavailable Agent entity when the authenticated Rundeck API
        itself is already accepting requests.
        """
        try:
            project = urllib.parse.quote(self._rundeck_project, safe="")
            self._rundeck_api("GET", f"/api/45/project/{project}/executions?max=1")
            return True
        except RuntimeError as exc:
            self._rundeck_readiness_error = str(exc)
            return False

    def _rundeck_start_after_sensor(self, job_id: str, label: str) -> dict:
        """User-triggered wake/readiness, isolated from cancelled launch attempts."""
        with self._lock:
            generation = self._launch_generation
            cancelled = self._wake_cancel
        def current():
            return generation == self._launch_generation and not cancelled.is_set()
        def publish(result):
            # The cancellation check and cache update must be one operation.
            with self._lock:
                if not current():
                    return dict(self._cached)
                result['power_control'] = self._has_power_control()
                result['log_tail'] = ''.join(self._stage_log)
                self._cached = dict(result)
                self._checked_at = time.monotonic()
                return dict(result)
        def log(message):
            with self._lock:
                if current():self._stage_log.append(message.rstrip()+'\n')
        def launch_when_ready():
            try:
                # No status rendering or previous execution can launch this.
                available = self._rundeck_available()
                if not current():return
                if not available:
                    with self._launch_lock:
                        if not current():return
                        log('[power] Requesting training PC power-on.')
                        self._call_power_webhook('power_on_webhook_url')
                        if not current():return
                        log('[power] Power-on webhook accepted; waiting for Rundeck readiness.')
                deadline=time.monotonic()+int(self._config.get('hass_agent_online_timeout_seconds',300))
                last_error=None
                while current() and time.monotonic()<deadline:
                    if available:
                        with self._launch_lock:
                            if not current():return
                            log('[ready] Rundeck is online and accepting requests.')
                            self._rundeck_run(job_id)
                        return
                    error=self._rundeck_readiness_error or 'Rundeck is not reachable yet.'
                    if error!=last_error:
                        log('[rundeck] Waiting for readiness: '+error)
                        last_error=error
                    publish({'ok':True,'available':False,'state':'waking',
                             'message':'Waiting for training PC and its Rundeck service to become ready.'})
                    if cancelled.wait(2):return
                    available=self._rundeck_available()
                    # A readiness response may arrive after Cancel or a newer launch.
                    if not current():return
                if current():
                    publish({'ok':False,'available':False,'state':'failed',
                             'message':'training PC readiness timed out: '+str(last_error)})
                    self._clear_rundeck_execution()
            except Exception as exc:
                if current():
                    log('[launch error] '+str(exc))
                    publish({'ok':False,'available':False,'state':'failed',
                             'message':'training PC launch failed: '+str(exc)})
                    self._clear_rundeck_execution()
        result=publish({'ok':True,'available':False,'state':'waking',
                        'message':'Checking training PC readiness to '+label+'.'})
        with self._launch_lock:
            if not current():return dict(self._cached)
            self._save_wake_pending()
        self._wake_thread=threading.Thread(target=launch_when_ready,name='rundeck-wake',daemon=True)
        self._wake_thread.start()
        return result

    def status(self) -> dict:
        if self._rundeck:
            # Never make the Teach-page render wait for a network request.
            # Kris is commonly asleep, and the action buttons handle wake-up.
            with self._lock:
                cached = dict(self._cached)
                # Do not contact Rundeck at all until the user explicitly
                # starts Train or Test. Only an actively-running job needs
                # background state/output refreshes. A completed run must
                # retain its output while Kris is intentionally powered off.
                active = cached.get("state") in {
                    "waking", "preparing", "training", "installing", "powering_off"}
                if self._rundeck_started and active and not self._rundeck_refreshing:
                    self._rundeck_refreshing = True
                    def refresh():
                        try:
                            self._rundeck_status()
                        finally:
                            with self._lock:
                                self._rundeck_refreshing = False
                    threading.Thread(target=refresh, name="rundeck-status", daemon=True).start()
                # Idle rendering must remain fast, but the Sleep button needs
                # real Rundeck reachability rather than the optimistic value
                # left over from a previous run. Refresh it in the background
                # and let the next ordinary panel tick render the result.
                if (not active and not self._rundeck_availability_refreshing and
                        time.monotonic() - self._checked_at >= 2):
                    self._rundeck_availability_refreshing = True
                    def refresh_idle_availability():
                        try:
                            online = self._rundeck_available()
                            with self._lock:
                                current = dict(self._cached)
                                if current.get("state") not in {
                                        "waking", "preparing", "training", "installing", "powering_off"}:
                                    current["available"] = online
                                    if current.get("state") == "idle":
                                        current["message"] = (
                                            "training PC is online — ready to train."
                                            if online else
                                            "training PC is offline — Train or Test will wake it.")
                                    current['power_control']=self._has_power_control()
                                    self._cached=current
                                    self._checked_at=time.monotonic()
                        finally:
                            with self._lock:
                                self._rundeck_availability_refreshing = False
                    threading.Thread(target=refresh_idle_availability,
                                     name="rundeck-idle-availability", daemon=True).start()
            return cached
        with self._lock:
            cached = dict(self._cached)
            # Kris availability is only a convenience indicator while idle;
            # do not open an SSH session on every 3-second panel refresh.
            # Once a run has started, keep the short interval so its actual
            # Robocopy/training output remains responsive in the panel.
            active = cached.get("state") in {
                "waking", "preparing", "training", "installing", "powering_off"}
            interval = 3 if active else 15
            fresh = time.monotonic() - self._checked_at < interval
        if fresh:
            return cached
        if cached.get("state") == "complete":
            return cached
        if cached.get("state") in {"failed", "cancelled"} and fresh:
            return cached
        if cached.get("state") == "waking":
            return cached
        if self._hass_agent_available() is False:
            return self._set_cached({
                "available": False, "state": "offline",
                "message": "training PC is offline — waiting for HASS.Agent.NET10 to reconnect."})
        result = self._request("status")
        return result

    def start(self) -> dict:
        if self._rundeck:
            existing = self._begin_new_rundeck_launch()
            if existing is not None:
                return existing
            return self._rundeck_start_after_sensor(self._rundeck_train_job, "start training")
        if self._has_power_control():
            with self._lock:
                if self._cached.get("state") in {"waking", "preparing", "training", "installing"}:
                    return dict(self._cached)
                self._wake_cancel.clear()
                self._power_down_for = None
            try:
                with self._lock:
                    self._stage_log = []
                self._log_stage("[power] Requesting local Home Assistant to turn training PC on.")
                self._call_power_webhook("power_on_webhook_url")
                self._log_stage("[power] Local Home Assistant accepted the power-on request.")
                self._log_stage("[ready] Waiting for HASS.Agent liveness sensor to report online.")
            except Exception as exc:
                return self._set_cached({"ok": False, "available": False, "state": "failed",
                                         "message": "training PC was not powered on: " + str(exc)})
            result = self._set_cached({"ok": True, "available": False, "state": "waking",
                                       "message": "training PC is powering on — waiting for HASS.Agent to report online.",
                                       "log_tail": ""})
            self._wake_thread = threading.Thread(target=self._wake_then_start,
                                                 name="kris-wake", daemon=True)
            self._wake_thread.start()
            return result
        if self._hass_agent_available() is False:
            return {"ok": False, "available": False, "state": "offline",
                    "message": "training PC is offline — training was not started."}
        self._press_home_assistant_button(str(self._config.get("hass_agent_run_entity") or ""))
        return self._wait_for_state({"preparing", "training", "installing"})

    def cancel(self) -> dict:
        if self._rundeck:
            with self._lock:
                waking = self._cached.get('state') == 'waking'
                if waking:
                    self._wake_cancel.set()
                    self._launch_generation += 1
            if waking:
                # Wait for a launch already submitted in the critical section;
                # if it obtained an execution ID, abort it through the normal path.
                with self._launch_lock:
                    execution_id = self._rundeck_execution_id
                if not execution_id:
                    self._clear_rundeck_execution()
                    result=self._set_cached({'ok':True,'available':False,'state':'cancelled',
                        'message':'Wake cancelled. No training job was launched.'})
                    try:
                        self._call_power_webhook('power_off_webhook_url')
                        result['message']+=' Sleep webhook accepted.'
                    except Exception as exc:
                        result['ok']=False
                        result['message']+=' Sleep webhook failed: '+str(exc)
                    result=self._set_cached(result)
                    temporary=self._rundeck_final_path.with_suffix('.tmp')
                    temporary.write_text(json.dumps(result));os.replace(temporary,self._rundeck_final_path)
                    return result
            execution_id = self._rundeck_execution_id
            if execution_id:
                self._rundeck_api("POST", f"/api/45/execution/{execution_id}/abort")
                # Sending Rundeck an abort request is not proof that the
                # Windows task tree has stopped.  Hold this request until
                # Rundeck reports its terminal aborted state, so the panel
                # never falsely says "cancelled" while Robocopy or YOLO may
                # still be running on Kris.
                deadline = time.monotonic() + 20
                while time.monotonic() < deadline:
                    output = self._rundeck_api(
                        "GET", f"/api/45/execution/{execution_id}/output")
                    state = str(output.get("execState") or "").lower()
                    if state == "aborted":
                        lines = [str(item.get("log") or "")
                                 for item in output.get("entries", [])]
                        self._clear_rundeck_execution()
                        self._rundeck_execution_id = None
                        self._rundeck_started = False
                        return self._set_cached({
                            "ok": True, "available": True,
                            "state": "cancelled", "execution_id": execution_id,
                            "message": "Rundeck confirmed the training PC training task was aborted.",
                            "log_tail": "\n".join(lines)[-_STATUS_LOG_TAIL_CHARS:],
                        })
                    if state in {"succeeded", "failed", "timedout"}:
                        return self._set_cached({
                            "ok": False, "available": True, "state": "failed",
                            "execution_id": execution_id,
                            "message": "Rundeck did not confirm cancellation; it ended as " + state + ".",
                        })
                    time.sleep(0.5)
                return self._set_cached({
                    "ok": False, "available": True, "state": "failed",
                    "execution_id": execution_id,
                    "message": "Rundeck did not confirm that the training PC task stopped within 20 seconds.",
                })
            with self._lock:
                if self._cached.get('state')=='cancelled':return dict(self._cached)
            return self._set_cached({"ok": True, "available": False, "state": "cancelled", "message": "No training PC training execution was active."})
        with self._lock:
            waking = self._cached.get("state") == "waking"
        if waking:
            self._wake_cancel.set()
            try:
                self._call_power_webhook("power_off_webhook_url")
                return self._set_cached({"ok": True, "available": False, "state": "cancelled",
                                         "message": "Wake was cancelled — training PC was powered off."})
            except Exception as exc:
                return self._set_cached({"ok": False, "available": False, "state": "failed",
                                         "message": "Wake was cancelled, but training PC was not powered off: " + str(exc)})
        self._press_home_assistant_button(str(self._config.get("hass_agent_cancel_entity") or ""))
        return self._wait_for_state({"cancelled"})

    def _confirm_sleep(self, initial: dict, *, clock=time.monotonic,
                       wait=time.sleep, connect=socket.create_connection) -> None:
        """Verify actual network disappearance; retry only a still-awake PC."""
        logger=logging.getLogger(__name__)
        host=urllib.parse.urlparse(self._rundeck_url).hostname
        port=urllib.parse.urlparse(self._rundeck_url).port or 4440
        began=clock();deadline=began+90;next_retry=began+20
        attempts=1;misses=0;awake_checks=0;result=dict(initial)
        def publish(message,line,*,ok=True,done=False):
            result.update(ok=ok,state='idle' if done else 'powering_off',
                          available=not (done and ok),message=message,
                          sleep_attempts=attempts,offline_confirmed=bool(done and ok))
            result['log_tail']=(str(result.get('log_tail') or '')+line+'\n')[-_STATUS_LOG_TAIL_CHARS:]
            self._set_cached(dict(result))
            if done:
                try:
                    temporary=self._rundeck_final_path.with_suffix('.tmp')
                    temporary.write_text(json.dumps(result));os.replace(temporary,self._rundeck_final_path)
                except OSError:
                    logger.exception('Could not retain Kris sleep result')
        while clock()<deadline:
            reachable=[]
            for current_port in (22,port):
                try:
                    with connect((host,current_port),timeout=2):reachable.append(True)
                except OSError:reachable.append(False)
            misses=0 if any(reachable) else misses+1
            awake_checks=awake_checks+1 if any(reachable) else 0
            if misses>=3:
                logger.info('Kris sleep: offline confirmed after %s webhook request(s)',attempts)
                publish('training PC is offline after the sleep request.',
                        '[power] training PC offline confirmed by three consecutive checks.',done=True)
                return
            # At least one actual service must still answer consistently.
            # Rundeck may be stopped; SSH alone also proves the PC is awake.
            if clock()>=next_retry and attempts<3 and awake_checks>=3:
                attempts+=1;elapsed=int(clock()-began)
                publish('training PC is still awake; retrying the sleep request.',
                        f'[power] PC still responds after {elapsed}s; sleep webhook attempt {attempts}/3.')
                try:self._call_power_webhook('power_off_webhook_url')
                except Exception as exc:
                    publish('Sleep retry failed; continuing to check the PC.',
                            '[power error] Sleep webhook retry failed: '+str(exc))
                next_retry=clock()+20;awake_checks=0
            wait(2)
        logger.warning('Kris sleep: still reachable after %s attempts and 90 seconds',attempts)
        publish('Sleep was requested, but training PC is still reachable after '+str(attempts)+' attempts.',
                '[power error] Sleep could not be confirmed; PC services are still reachable.',ok=False,done=True)

    def sleep(self) -> dict:
        """Send the LAN webhook directly, then verify/retry independently of Rundeck."""
        if not self._rundeck:
            return {'ok':False,'available':False,'state':'unavailable',
                    'message':'Sleep training PC requires configured power control.'}
        with self._lock:
            if self._cached.get('state') in {'waking','preparing','training','installing','powering_off'}:
                return dict(self._cached)
            previous_log=str(self._cached.get('log_tail') or '')
            self._rundeck_started=False
            self._cached={'ok':True,'available':True,'state':'powering_off',
                          'message':'Sending training PC sleep request.', 'log_tail':previous_log}
        logger=logging.getLogger(__name__)
        logger.info('Kris sleep: sending configured power-off webhook (attempt 1/3)')
        try:self._call_power_webhook('power_off_webhook_url')
        except Exception as exc:
            return self._set_cached({'ok':False,'available':True,'state':'idle',
                'message':'training PC sleep webhook failed: '+str(exc),'log_tail':previous_log+'\n[power error] '+str(exc)+'\n'})
        initial=self._set_cached({'ok':True,'available':True,'state':'powering_off',
            'message':'Sleep requested — confirming training PC goes offline.',
            'sleep_attempts':1,'offline_confirmed':False,
            'log_tail':previous_log+'\n[power] Sleep webhook attempt 1/3 accepted; checking actual PC reachability.\n'})
        threading.Thread(target=self._confirm_sleep,args=(dict(initial),),name='kris-sleep-confirm',daemon=True).start()
        return initial

    def self_test(self) -> dict:
        if self._rundeck:
            existing = self._begin_new_rundeck_launch()
            if existing is not None:
                return existing
            with self._lock:
                self._stage_log = []
            return self._rundeck_start_after_sensor(self._rundeck_preflight_job, "run the full pipeline test")
        """Run the five-stage no-training preflight through HASS.Agent.

        The preflight uses the normal output launcher, but checks each real
        pipeline dependency instead of training, exporting, or deploying.
        """
        with self._lock:
            active = self._cached.get("state") in {
                "waking", "preparing", "training", "installing"}
            if active:
                return {"ok": False, "available": True, "state": self._cached.get("state"),
                        "message": "A Kris training run is active; the safe log test was not started."}
            self._stage_log = []
        self._press_home_assistant_button(
            str(self._config.get("hass_agent_preflight_entity") or ""))
        return self._wait_for_state({"preparing", "training", "installing"})

    def stream_log(self, skip_initial: bool = False):
        if self._rundeck:
            # Keep the SSE response open for the full active Rundeck run.
            # Returning one cached snapshot here meant the Teach console went
            # quiet after the first status poll even though Robocopy/YOLO were
            # still writing native output on Kris.
            # A button POST has already placed its initial stage tail in the
            # browser terminal.  Let that particular SSE connection begin
            # after it, while a normal page load still receives the full tail.
            with self._lock:
                emitted = (str(self._cached.get("log_tail") or "")
                           if skip_initial else "")
            while True:
                with self._lock:
                    result = dict(self._cached)
                current = str(result.get("log_tail") or "")
                if current.startswith(emitted):
                    delta = current[len(emitted):]
                else:
                    # Rundeck may rotate/truncate an execution output page.
                    # Send the current text in that unusual case rather than
                    # silently losing the new native diagnostics.
                    # A bounded tail can roll over while output continues.
                    # Send only its new suffix, not the overlapping 8 KiB again.
                    prefix = "".join(self._stage_log)
                    old_body = emitted[len(prefix):] if prefix and emitted.startswith(prefix) else emitted
                    new_body = current[len(prefix):] if prefix and current.startswith(prefix) else current
                    overlap = next((n for n in range(min(len(old_body), len(new_body)), 0, -1)
                                    if old_body.endswith(new_body[:n])), 0)
                    delta = new_body[overlap:]
                if delta:
                    for line in delta.splitlines():
                        # Rundeck commonly prefixes the newly-appended chunk
                        # with its separator newline.  It is not a real log
                        # line and should not create blank console updates.
                        if line:
                            yield line + "\n"
                    emitted = current
                if result.get("state") not in {
                    "waking", "preparing", "training", "installing", "powering_off"}:
                    return
                # The browser opens this stream immediately so it can show
                # local wake-stage messages.  Before Rundeck has accepted an
                # execution, it must not turn that harmless SSE connection
                # into a Rundeck request while Kris is still booting.
                with self._lock:
                    started = self._rundeck_started
                if result.get("state") == "waking" or not started:
                    time.sleep(1)
                    continue
                time.sleep(1)
                self._rundeck_status()
            return
        """Yield Kris's training log as it is written over one SSH session.

        This is deliberately separate from ``status()``: status is a small
        availability check, while the panel terminal needs a persistent
        connection so every Robocopy and YOLO line appears immediately.
        """
        client = paramiko.SSHClient()
        try:
            host_key = paramiko.PKey.from_type_string(
                self._config["host_key_type"],
                base64.b64decode(self._config["host_key"]))
            client.get_host_keys().add(
                self._config["host"], host_key.get_name(), host_key)
            client.set_missing_host_key_policy(paramiko.RejectPolicy())
            client.connect(
                self._config["host"], port=int(self._config.get("port", 22)),
                username=self._config["username"], password=self._config["password"],
                timeout=8, banner_timeout=8, auth_timeout=8,
                look_for_keys=False, allow_agent=False,
            )
            log_path = r"C:\Users\media\AppData\Local\BeardedDragonTrainer\training.log"
            script = (
                "$l='" + log_path + "';"
                "if(!(Test-Path -LiteralPath $l)){New-Item -ItemType File -Path $l -Force|Out-Null};"
                # Replay the current log before following it.  A browser can
                # connect after Kris has already printed Robocopy's first
                # lines; Tail 0 silently lost those lines forever.
                "Get-Content -LiteralPath $l -Tail 500;"
                "Get-Content -LiteralPath $l -Tail 0 -Wait"
            )
            encoded = base64.b64encode(script.encode("utf-16le")).decode()
            command = "powershell.exe -NoProfile -EncodedCommand " + encoded
            _stdin, stdout, _stderr = client.exec_command(command, timeout=15)
            while True:
                raw = stdout.readline()
                if not raw:
                    break
                yield raw.decode("utf-8", "replace")
        finally:
            client.close()
