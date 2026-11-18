"""Refresh only unreviewed proposals; never alter images or filed lessons."""
import hashlib,json,os,shutil,time
from pathlib import Path
import numpy as np
from PIL import Image
from detector import OnnxDetector
import feedback

ROOT=Path("/share/animal_detector")

def taught():
    result=set()
    for line in (ROOT/"feedback/verdicts.jsonl").read_text().splitlines():
        try:r=json.loads(line)
        except ValueError:continue
        if isinstance(r,dict) and r.get("verdict") in ("yes","no","boxed"):
            result.add(Path(r.get("source_frame") or "").name)
    return result

def main():
    config=json.loads(Path("/data/options.json").read_text())
    model=OnnxDetector(config["model_path"],confidence_threshold=float(config.get("confidence_threshold",0.4)))
    backup=ROOT/"backups"/("review-proposals-"+time.strftime("%Y%m%d-%H%M%S"))
    backup.mkdir(parents=True,exist_ok=True)
    paths=[]
    for p in (ROOT/"snapshots").glob("*.jpg"):
        try:meta=json.loads(p.with_suffix(".json").read_text())
        except (ValueError,OSError):continue
        if isinstance(meta,dict) and meta.get("candidate_source"):paths.append(p)
    paths.extend(Path(r["path"]) for r in feedback.list_unanswered("/data/uncertain"))
    paths=sorted(set(paths))
    counts=dict(boxed=0,no_detection=0,reviewed_skipped=0,errors=0)
    for i,p in enumerate(paths):
        if p.name in taught() or not p.exists():
            counts["reviewed_skipped"]+=1;continue
        side=p.with_suffix(".json")
        try:
            meta=json.loads(side.read_text()) if side.exists() else {}
            if not isinstance(meta,dict):meta={}
            with Image.open(p) as image:
                image=image.convert("RGB")
                width=int(config.get("analysis_width",640))
                if width and image.width>width:
                    image=image.resize((width,round(image.height*width/image.width)))
                rows=[r for r in model.detect(np.asarray(image)) if r.label=="bearded_dragon"]
            best=max(rows,key=lambda r:r.confidence) if rows else None
            if side.exists():shutil.copy2(side,backup/(p.stem+".json"))
            meta.pop("box",None)
            meta.update(ai_checked=True,confidence=float(best.confidence) if best else 0.0,
                        proposal_model_sha256=model.model_sha256,
                        proposal_refreshed_at=time.time())
            if best:
                meta["box"]=dict(x=best.x1,y=best.y1,w=best.x2-best.x1,h=best.y2-best.y1)
            if p.name in taught() or not p.exists():
                counts["reviewed_skipped"]+=1;continue
            temporary=side.with_suffix(".reprocess.tmp")
            temporary.write_text(json.dumps(meta,separators=(",",":")))
            os.replace(temporary,side)
            counts["boxed" if best else "no_detection"]+=1
        except Exception as exc:
            counts["errors"]+=1;print("ERROR",p.name,str(exc),flush=True)
        if (i+1)%10==0:print("Progress",i+1,"/",len(paths),counts,flush=True)
    print("COMPLETE",json.dumps(counts),"model",model.model_sha256,flush=True)

if __name__=="__main__":main()
