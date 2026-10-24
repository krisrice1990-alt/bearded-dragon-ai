---
name: Bug report
about: Something crashed or doesn't work as expected
title: ""
labels: bug
assignees: ""
---

**What happened?**
A clear description of the problem.

**What did you expect to happen?**

**Versions**
- Add-on version (add-on page in Home Assistant):
- Home Assistant version (Settings → About):
- Install type (Raspberry Pi / x86 / other) and architecture if known:

**Camera**
- Camera make/model:
- How it reaches Home Assistant (integration name):

**Logs — this is what makes a fix possible**
1. The newest crash report, if one exists: attach the newest
   `crash_*.log` file from `/share/animal_detector/logs/`
   (in Home Assistant: File editor or Samba share).
2. The add-on **Log** tab: paste the lines around the problem
   (especially any `detector mode:` line and errors).

**Before you submit — privacy check**
This add-on never logs passwords or tokens, but give your pasted
logs a quick look and remove anything personal you don't want in a
public issue (camera names are fine to leave).

**Anything else?**
What were you doing when it happened? Did it ever work before?
