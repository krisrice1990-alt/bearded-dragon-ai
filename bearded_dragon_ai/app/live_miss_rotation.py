"""Display-only rotation of frame-paired snapshots when both cameras miss."""
import time
class LiveMissRotation:
    def __init__(self,hold_seconds=15):
        self.secondary_next=True
        self.secondary=None
        self.secondary_at=0.
        self.hold_seconds=hold_seconds
    def reset(self):
        self.secondary_next=True;self.secondary=None
    def choose(self,primary,secondary,threshold,now=None):
        now=time.monotonic() if now is None else now
        if primary['score']>=threshold or (secondary and secondary['score']>=threshold):
            self.reset()
            return None
        if secondary and secondary.get('jpeg'):
            chosen=secondary if self.secondary_next else primary
            self.secondary_next=not self.secondary_next
            self.secondary=secondary if chosen is secondary else None
            self.secondary_at=now
            return chosen
        # Primary capture completion must not immediately erase a just-selected
        # secondary still. Its original timestamp/boxes stay paired; it is held
        # for at most one normal 15-second display turn, never relabelled new.
        if self.secondary is not None:
            if now-self.secondary_at<self.hold_seconds:return self.secondary
            self.secondary=None;self.secondary_next=True
        return primary
