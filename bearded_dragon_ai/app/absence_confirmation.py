"""Fresh evidence required before automatic habitat shutdown."""
class AbsenceConfirmation:
    def __init__(self, checks=3, window=300):
        self.checks = checks
        self.window = window
        self.reset()

    def reset(self):
        self.samples = {"primary": [], "secondary": []}
        self.last_tokens = {}

    def observe(self, camera, *, detected, fresh, token, now):
        if detected:
            self.reset()
            return
        for key in self.samples:
            self.samples[key] = [t for t in self.samples[key]
                                 if now - t <= self.window]
        if fresh and token != self.last_tokens.get(camera):
            self.samples[camera].append(now)
            self.samples[camera] = self.samples[camera][-self.checks:]
            self.last_tokens[camera] = token

    def confirmed(self, now):
        return all(len([t for t in times if now - t <= self.window])
                   >= self.checks for times in self.samples.values())


def published_presence(*, seen_now, previously_present, waiting_for_dual_absence,
                       last_hit, hold_seconds, now):
    """Decide presence from a sighting and the existing absence safeguards."""
    return bool(seen_now or (previously_present and (
        waiting_for_dual_absence or (
            hold_seconds > 0 and last_hit is not None
            and now - last_hit < hold_seconds))))
