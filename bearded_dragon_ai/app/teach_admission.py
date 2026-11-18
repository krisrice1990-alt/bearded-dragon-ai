"""Shared, restart-safe Teach admission; never deletes pending pictures."""
import json
import logging
import os
import threading
import time
from pathlib import Path
from review_dedup import same_view
log = logging.getLogger(__name__)


def camera_key(source):
    return "secondary" if source in ("blink", "fallback_snapshot", "secondary") else "primary"


class TeachAdmission:
    def __init__(self, snapshot_dir, uncertain_dir, min_interval=300, hourly_limit=6):
        self.snapshot_dir = Path(snapshot_dir)
        self.uncertain_dir = Path(uncertain_dir)
        self.state_path = self.snapshot_dir / "teach-admission.json"
        self.min_interval = max(0, float(min_interval))
        self.hourly_limit = max(1, int(hourly_limit))
        self.lock = threading.RLock()
        self.records = []
        try:
            data = json.loads(self.state_path.read_text())
            self.records = data if isinstance(data, list) else []
        except (OSError, ValueError):
            pass
        self.records = [r for r in self.records if isinstance(r,dict) and
                        isinstance(r.get("at"),(int,float)) and r.get("source") in ("primary","secondary","unknown") and r.get("path")]
        known = {r["path"] for r in self.records}
        # Import existing pending captures without relabeling/deleting any.
        for directory in (self.snapshot_dir, self.uncertain_dir):
            for path in directory.glob("*.jpg"):
                if str(path) in known: continue
                try:
                    data = json.loads(path.with_suffix(".json").read_text())
                    if not isinstance(data,dict): data = {}
                except (OSError,ValueError): data = {}
                source = data.get("review_source") or data.get("candidate_source")
                if not source and directory == self.snapshot_dir: continue
                try: at = path.stat().st_mtime
                except OSError: continue
                self.records.append({"path":str(path),"source":camera_key(source) if source else "unknown","at":at})
        self.records.sort(key=lambda r:r["at"])
        self._last_log = {}

    def _reject(self, source, reason):
        key=(source,reason);now=time.time()
        if now-self._last_log.get(key,0)>=60:
            log.info("Teach admission skipped: camera=%s reason=%s",source,reason)
            self._last_log[key]=now
        return None

    def collect(self, jpeg, source, writer, now=None):
        from teach_collection import collection_guard
        with collection_guard() as enabled:
            if not enabled:
                return self._reject(camera_key(source), "collection_paused")
            return self._collect_enabled(jpeg, source, writer, now=now)

    def _collect_enabled(self, jpeg, source, writer, now=None):
        source=camera_key(source)
        now=time.time() if now is None else float(now)
        with self.lock:
            recent=[r for r in self.records if r["source"]==source and now-3600<r["at"]<=now]
            if len(recent)>=self.hourly_limit:
                return self._reject(source,"hourly_limit")
            if recent and now-max(r["at"] for r in recent)<self.min_interval:
                return self._reject(source,"minimum_interval")
            comparisons=0
            for record in reversed(self.records):
                if record["source"] not in (source,"unknown"): continue
                try:
                    previous=Path(record["path"]).read_bytes()
                    comparisons+=1
                    if same_view(previous,jpeg):
                        return self._reject(source,"noise_only_duplicate")
                except (OSError,ValueError):
                    continue
                if comparisons>=12: break
            path=writer()
            if not path: return None
            self.records.append({"path":str(path),"source":source,"at":now})
            # Only the small admission ledger is trimmed; image files are never deleted.
            self.records=self.records[-2000:]
            self.snapshot_dir.mkdir(parents=True,exist_ok=True)
            temporary=self.state_path.with_suffix(".tmp")
            try:
                with temporary.open("w") as stream:
                    json.dump(self.records,stream);stream.flush();os.fsync(stream.fileno())
                os.replace(temporary,self.state_path)
            except OSError:
                # The saved review is still valid. Restart bootstrap reconstructs
                # its admission from the files if the ledger could not be written.
                log.exception("Teach admission ledger could not be persisted")
            log.info("Teach admission accepted: camera=%s path=%s hourly=%d/%d",source,Path(path).name,len(recent)+1,self.hourly_limit)
            return path
