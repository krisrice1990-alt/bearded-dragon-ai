# How to label dragon photos — the short guide

The AI learns from photos YOU label. This takes a few minutes here and there,
and it's the single biggest thing that makes the detector accurate on YOUR
dragon in YOUR enclosure.

## What you need

- Photos from the enclosure camera (the normal JPG snapshots are perfect).
- The label tool page open on your phone or computer — always use the **same
  device and browser**, because your progress auto-saves there.

## The job, one photo at a time

1. Tap **📷 Load photos** and pick a batch of camera photos.
2. For each photo:
   - **Dragon visible?** Drag a box around him with your finger (or mouse).
     Box the **whole visible body, tail included**, snug — not loose, not
     cutting parts off.
   - **Only part of him visible** (behind a rock, half in the hide)? Box the
     part you can see.
   - **No dragon in the photo?** Tap **No dragon here**. This matters just as
     much — it teaches the AI what an empty enclosure looks like.
3. Made a mistake? **Undo box** removes the last box.
4. Move through the batch with **Prev / Next**. The top line tells you if the
   photo is done: *✓ labeled*, *✓ checked, no dragon*, or *not done yet*.
5. When the batch is done, tap **💾 Save ALL labels**. One small .txt file
   downloads per photo — send those back together with the photos.

## How many photos?

- **Start with 30–50.** That gets a first real model.
- More over time makes it better — especially the photos where it later gets
  one wrong.
- **Variety beats quantity.** Catch him in different spots and states:
  basking under the lamp, on the floor, eating, up high, down low, lights
  on, lights dim, morning, evening.
- Include **plenty of empty-enclosure photos** too (he's out, or hidden
  completely) — roughly 1 in 4 photos can be empty ones.

## Rules of thumb

- If you can see it's him, box him — even through a bit of glass glare.
- If you honestly can't tell whether it's him or a shadow, **skip the photo**
  (just go Next without marking it). A skipped photo does no harm; a wrong
  box teaches the AI the wrong lesson.
- One dragon = one box. There's only one of him in there.

## Sending them back

Photos go in `dataset/images/`, the .txt files in `dataset/labels/` — each
.txt must have the **same name** as its photo (photo `000123.jpg` ↔ label
`000123.txt`). The tool names the files for you, so just keep them paired.
